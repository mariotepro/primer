"""Keeps the shared schedule and the places of every user up to date."""

import logging
import time
from datetime import date, datetime, timedelta
from datetime import time as clock
from threading import Event

import requests

from aimharder import LoginError, SessionExpired, explain, start_time
from booker import RESULTS, box_now, sign_in
from notifier import Notifier
from store import DOWNLOADED, FAILED, PENDING, Store, UserRequest

DAYS_AHEAD = 15
REFRESH_EVERY = timedelta(minutes=30)
# At night AimHarder is only read when something happens here, like a booking or a sign-in.
NIGHT_STARTS = clock(21, 0)
NIGHT_ENDS = clock(6, 30)
# Lets AimHarder settle after a booking, and joins classes that open together in one check.
SETTLE_SECONDS = 5
# What is common to all users: bookState is left out because it belongs to who asks.
SHARED_FIELDS = ("id", "timeid", "time", "className", "boxName", "ocupation", "limit", "cancelledId")

# About an hour and a half, so that a short failure does not bother the admin.
FAILURES_TO_WARN = 3

CHANGED = "La clase se ha anulado o ha cambiado de hora"
LOST = "Ya no tienes plaza en AimHarder"

LOGGER = logging.getLogger(__name__)
STACK_TRACE = "Stack trace"


def place_status(item: dict) -> str | None:
    """Return the status of the place that a user has in a class, or None if they have no place or it is cancelled."""
    return RESULTS.get(item["bookState"]) if item["cancelledId"] is None else None


def next_turn(now: datetime) -> datetime:
    """Return when to read AimHarder again, leaving the turns of the night for the morning."""
    turn = now + REFRESH_EVERY
    if turn.time() >= NIGHT_STARTS:
        return datetime.combine(turn.date() + timedelta(days=1), NIGHT_ENDS)
    return max(turn, datetime.combine(turn.date(), NIGHT_ENDS))


class Watcher:
    """Reads AimHarder from time to time, so that the website only has to read the database."""

    def __init__(self, store: Store, notifier: Notifier):
        """Work on the given store."""
        self.store = store
        self.notifier = notifier
        # Turns in a row in which nobody could read the schedule.
        self.failures = 0
        # Set it to read AimHarder now instead of waiting for the next turn.
        self.wake = Event()
        # Users whose stored password no longer works.
        self.rejected: set[int] = set()

    def run(self) -> None:
        """Refresh forever, surviving unexpected errors."""
        while True:
            try:
                self.refresh()
            except Exception as error:
                LOGGER.warning("Could not refresh: %s", error)
                LOGGER.debug(STACK_TRACE, exc_info=True)
            now = box_now()
            self.wake.wait((next_turn(now) - now).total_seconds())
            self.wake.clear()
            time.sleep(SETTLE_SECONDS)

    def refresh(self) -> None:
        """Update the schedule with the first user that can sign in, and the places of everyone."""
        active = self.store.active_requests(since=box_now())
        schedule_saved = False
        users = [u for u in self.store.users() if not u["blocked"]]
        for user in users:
            placed = [r for r in active if r.user_id == user["id"] and r.status != PENDING]
            schedule_saved = self._check_user(user, placed, schedule_saved)
        self._count_failures(failed=bool(users) and not schedule_saved)
        self._drop_changed([r for r in active if r.status == PENDING])

    def _count_failures(self, failed: bool) -> None:
        """Tell the admin, only once, when AimHarder has not been read for several turns in a row."""
        self.failures = self.failures + 1 if failed else 0
        if self.failures == FAILURES_TO_WARN:
            text = "Nadie ha podido leer el horario las últimas veces. El motivo está en el Registro de actividad."
            self.notifier.send(self.store.admin, "no se puede leer AimHarder", text)

    def _check_user(self, user: dict, placed: list[UserRequest], schedule_saved: bool) -> bool:
        """Check the places of a user, saving the schedule first if needed. Return whether it is saved."""
        try:
            client = sign_in(self.store, user["username"], user["password"])
            self.rejected.discard(user["id"])
            today = box_now().date()
            # One more day than the website shows, so that it is ready at midnight.
            days = [today + timedelta(days=offset) for offset in range(DAYS_AHEAD + 1)]
            classes_by_day = {day: client.classes(day) for day in days}
            if not schedule_saved:
                self._save_schedule(classes_by_day)
                schedule_saved = True
                self.store.log_download(box_now(), user["username"], DOWNLOADED, "")
            self._check_places(user["username"], classes_by_day, placed)
        except (LoginError, SessionExpired, requests.RequestException, ConnectionError) as error:
            LOGGER.warning("Could not check user %s: %s", user["id"], type(error).__name__)
            LOGGER.debug(STACK_TRACE, exc_info=True)
            if isinstance(error, LoginError):
                self._reject(user)
            # Without the schedule, the error belongs to the attempt to read it.
            if not schedule_saved:
                self.store.log_download(box_now(), user["username"], FAILED, explain(error))
        return schedule_saved

    def _reject(self, user: dict) -> None:
        """Ask the user to sign in again, unless they have a new password or have been deleted meanwhile."""
        is_known = user["id"] in self.rejected
        current = self.store.user(user["username"])
        if current and current["password"] == user["password"]:
            self.rejected.add(user["id"])
            if not is_known:
                text = "AimHarder ha rechazado tu contraseña guardada. Entra otra vez en Prímer para poder reservar."
                self.notifier.send(user["username"], "vuelve a entrar", text)

    def _save_schedule(self, classes_by_day: dict[date, list[dict]]) -> None:
        """Store the classes of each day, without what belongs to the user who read them."""
        now = box_now()
        for day, classes in classes_by_day.items():
            self.store.save_schedule(day, [{field: c[field] for field in SHARED_FIELDS} for c in classes], now)
        LOGGER.debug("Schedule saved")

    def _check_places(self, username: str, classes_by_day: dict[date, list[dict]], placed: list[UserRequest]) -> None:
        """Record the places that the user has in AimHarder, also those got without this app, and the lost ones."""
        found = {(c["id"], start_time(c, day)): c for day, classes in classes_by_day.items() for c in classes}
        now = box_now()
        for (class_id, starts_at), item in found.items():
            status = place_status(item)
            if status and starts_at > now:
                self.store.record_place(username, class_id, item["className"], starts_at, status)
        for request in placed:
            # An empty day is more likely a failed answer than every class being cancelled.
            if classes_by_day.get(request.starts_at.date()):
                self._check_place(request, found)

    def _check_place(self, request: UserRequest, found: dict[tuple[int, datetime], dict]) -> None:
        """Record that a place has been lost, if it has."""
        item = found.get((request.class_id, request.starts_at))
        if item and place_status(item):
            return
        LOGGER.info("Request %s: the place is lost", request.id)
        cancelled = item is not None and item["cancelledId"] is not None
        if request.imported and not cancelled:
            # The user left the class in AimHarder, or it is now recorded at another time.
            self.store.forget_place(request)
            return
        day = request.starts_at.date()
        moved = item is None and any(key[0] == request.class_id and key[1].date() == day for key in found)
        self._fail(request, CHANGED if cancelled or moved else LOST)

    def _fail(self, request: UserRequest, reason: str) -> None:
        """Record that a user will not have a place and tell the user, unless it has changed meanwhile."""
        if self.store.change_status(request, FAILED, reason):
            self.notifier.class_failed(request.username, request.class_name, request.starts_at, reason)

    def _drop_changed(self, pending: list[UserRequest]) -> None:
        """Fail the requests whose class was cancelled or moved, so that another time is not booked."""
        for request in pending:
            day = request.starts_at.date()
            classes, _ = self.store.schedule(day) or ([], None)
            # A missing class is left alone: AimHarder will tell when booking it.
            found = next((c for c in classes if c["id"] == request.class_id), None)
            if found and (found["cancelledId"] is not None or start_time(found, day) != request.starts_at):
                LOGGER.info("Request %s: the class has changed", request.id)
                self._fail(request, CHANGED)
