"""Keeps the schedule and the places of every user up to date."""

import logging
import time
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from datetime import time as clock
from threading import Event

import requests

from aimharder import LoginError, SessionExpired, explain, start_time
from booker import RESULTS, box_now, note, notify, notify_class, sign_in
from store import BOOKED, DOWNLOADED, FAILED, FROM_PRIMER, PENDING, WAITLISTED, Store, UserRequest
from weekly import missing_days, plan_fixed

DAYS_AHEAD = 15
REFRESH_EVERY = timedelta(minutes=30)
# At night AimHarder is only read when something happens here, like a booking or a sign-in.
NIGHT_STARTS = clock(21, 0)
NIGHT_ENDS = clock(6, 30)
# Lets AimHarder settle after a booking, and joins classes that open together in one check.
SETTLE_SECONDS = 5
# The places are left out because they are saved with the classes that the user has asked for.
SCHEDULE_FIELDS = ("id", "timeid", "time", "className", "boxName", "ocupation", "limit", "cancelledId")

CHANGED = "El box ha anulado la clase o la ha cambiado de hora. Mira el horario"
LOST = "Tenías plaza, pero ya no aparece en AimHarder. Si la quieres, pulsa «Reintentar»"
LOST_WAITING = "Estabas en la lista de espera, pero ya no apareces en AimHarder. Si la quieres, pulsa «Reintentar»"
GONE = (
    "Tu reserva se ha cancelado en AimHarder, pero no podemos saber si has sido tú o el box. Compruébalo en AimHarder"
)
GONE_WAITING = (
    "Ya no estás en la lista de espera en AimHarder, pero no podemos saber si has sido tú o el box. "
    "Compruébalo en AimHarder"
)

GONE_NOTICE = ("Se ha cancelado tu reserva", "No sabemos si has sido tú o el box. Compruébalo en AimHarder.")
GONE_WAITING_NOTICE = ("Ya no estás en la lista de espera", GONE_NOTICE[1])
# AimHarder may take a while to show what the user has cancelled here, and it is no news for them.
JUST_CANCELLED = timedelta(hours=1)
# How long before a fixed class its absence is told, so that there is a day left to ask for another one.
TELL_MISSING_BEFORE = timedelta(days=4)
# Turns in a row without reaching AimHarder with any account before telling the admin.
OUTAGE_TURNS = 2
REJECTED_NOTICE = (
    "Prímer no puede entrar en tu cuenta",
    "AimHarder no ha aceptado tu contraseña y no podemos reservar por ti. Entra en Prímer con la correcta.",
    "/",
)
OUTAGE_NOTICE = (
    "Prímer no puede conectar con AimHarder",
    "Llevamos al menos media hora intentándolo con todas las cuentas. Mira el registro de actividad.",
    "/admin/registro?ver=horario",
)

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


def has_place(item: dict) -> bool:
    """Tell whether a user has a booking in a class, even if its status is one that we do not know."""
    has_booking = item["bookState"] is not None and item.get("idres") is not None
    return item["cancelledId"] is None and (has_booking or item["bookState"] in RESULTS)


def is_free(item: dict | None) -> bool:
    """Tell whether AimHarder shows a class without any trace of a booking of the user."""
    return item is not None and item["bookState"] is None and item.get("idres") is None


class Watcher:
    """Reads AimHarder from time to time, so that the website only has to read the database."""

    def __init__(self, store: Store):
        """Work on the given store."""
        self.store = store
        # Tells that someone has to be checked without waiting for the next turn, and who.
        self.wake = Event()
        self.asked: set[str] = set()
        # Who has opened the schedule before it was read.
        self.waiting: set[str] = set()
        # Users whose stored password no longer works.
        self.rejected: set[int] = set()
        self.failed_turns = 0

    def run(self) -> None:
        """Refresh forever, surviving unexpected errors: everyone at each turn, and between turns who needs it."""
        turn = box_now()
        while True:
            now = box_now()
            asked = set(self.asked)
            self.asked -= asked
            asked |= self._without_schedule(now.date())
            only = asked if now < turn else None
            if only is None:
                turn = next_turn(now)
            try:
                self.refresh(only)
            except Exception as error:
                LOGGER.warning("Could not refresh: %s", error)
                LOGGER.debug(STACK_TRACE, exc_info=True)
            self.wake.wait(max(0.0, (turn - box_now()).total_seconds()))
            self.wake.clear()
            time.sleep(SETTLE_SECONDS)

    def check_soon(self, usernames: Iterable[str]) -> None:
        """Ask to read AimHarder now for some users. Reading it for everyone would let one user cause too many calls."""
        self.asked.update(usernames)
        self.wake.set()

    def check_if_missing(self, username: str) -> None:
        """Ask to read the schedule of a user, unless the reading that may be going on now gets it."""
        self.waiting.add(username)
        self.wake.set()

    def _without_schedule(self, today: date) -> set[str]:
        """Return who was waiting for their schedule and still does not have all the days, and forget the others."""
        waiting = set(self.waiting)
        self.waiting -= waiting
        last_day = today + timedelta(days=DAYS_AHEAD - 1)
        return {username for username in waiting if not self.store.schedule(username, last_day)}

    def refresh(self, only: set[str] | None = None) -> None:
        """Update the schedule and the places of everyone, the admin first, or only of some."""
        self.store.forget_planned(before=box_now())
        active = self.store.active_requests(since=box_now())
        is_down = True
        for user in (u for u in self.store.users() if not u["blocked"] and (only is None or u["username"] in only)):
            if self._check_user(user, [r for r in active if r.user_id == user["id"]]):
                is_down = False
        if only is None:
            self._watch_outage(is_down)

    def _watch_outage(self, is_down: bool) -> None:
        """Tell the admin, once, that AimHarder cannot be reached with any account for several turns."""
        self.failed_turns = self.failed_turns + 1 if is_down else 0
        if self.failed_turns == OUTAGE_TURNS:
            notify(self.store, self.store.admin, *OUTAGE_NOTICE)

    def _check_user(self, user: dict, active: list[UserRequest]) -> bool:
        """Save the schedule that a user sees in AimHarder, and check their classes with it.

        Return False if AimHarder could not be reached.
        """
        try:
            classes_by_day = self._read_classes(user)
        except (LoginError, SessionExpired, requests.RequestException, ConnectionError) as error:
            LOGGER.warning("Could not check user %s: %s", user["id"], type(error).__name__)
            LOGGER.debug(STACK_TRACE, exc_info=True)
            if isinstance(error, LoginError):
                self._reject(user)
            self.store.log_download(box_now(), user["username"], FAILED, explain(error))
            return isinstance(error, LoginError)
        missing_before = self._missing(user, classes_by_day)
        self._save_schedule(user["username"], classes_by_day)
        self._check_places(user["username"], classes_by_day, [r for r in active if r.status != PENDING])
        self._drop_changed(user["username"], classes_by_day, [r for r in active if r.status == PENDING])
        plan_fixed(self.store, user, classes_by_day, box_now())
        # A single empty answer may be a failure, so only what was also missing in the previous reading counts.
        self._tell_missing(user, [c for c in self._missing(user, classes_by_day) if c in missing_before])
        return True

    def _missing(self, user: dict, days: Iterable[date]) -> list[dict]:
        """Return the days without a fixed class, with the schedule that is saved now."""
        now = box_now()
        return missing_days(self.store, user, days, self.store.user_requests(user["id"], since=now), now)

    def _tell_missing(self, user: dict, missing: list[dict]) -> None:
        """Tell the user, once, which of their fixed classes will not be booked because there is no class."""
        until = box_now() + TELL_MISSING_BEFORE
        for item in missing:
            name, starts_at = item["class_name"], item["starts_at"]
            if starts_at <= until and self.store.tell_missing(user["id"], name, starts_at):
                title, text = "Tu clase fija no está en el horario", "Si quieres, elige otra."
                notify_class(self.store, user["username"], title, name, starts_at, text)

    def _read_classes(self, user: dict) -> dict[date, list[dict]]:
        """Read the classes of the next days with the account of a user."""
        client = sign_in(self.store, user["username"], user["password"])
        self.rejected.discard(user["id"])
        today = box_now().date()
        # One more day than the website shows, so that it is ready at midnight.
        days = [today + timedelta(days=offset) for offset in range(DAYS_AHEAD + 1)]
        return {day: client.classes(day) for day in days}

    def _reject(self, user: dict) -> None:
        """Ask the user to sign in again, unless they have a new password or have been deleted meanwhile."""
        current = self.store.user(user["username"])
        if current and current["password"] == user["password"] and user["id"] not in self.rejected:
            self.rejected.add(user["id"])
            notify(self.store, user["username"], *REJECTED_NOTICE)

    def _save_schedule(self, username: str, classes_by_day: dict[date, list[dict]]) -> None:
        """Store the classes that a user sees, and record that they have been read."""
        now = box_now()
        schedule = {
            day: [{field: c[field] for field in SCHEDULE_FIELDS} for c in classes]
            for day, classes in classes_by_day.items()
        }
        self.store.save_schedule(username, schedule, now)
        self.store.log_download(now, username, DOWNLOADED, "")

    def _check_places(self, username: str, classes_by_day: dict[date, list[dict]], placed: list[UserRequest]) -> None:
        """Record the places that the user has in AimHarder, also those got without this app, and the lost ones."""
        found = {(c["id"], start_time(c, day)): c for day, classes in classes_by_day.items() for c in classes}
        now = box_now()
        for (class_id, starts_at), item in found.items():
            status = place_status(item)
            if status and starts_at > now:
                before = self.store.record_place(username, class_id, item["className"], starts_at, status)
                if before == WAITLISTED and status == BOOKED:
                    title, text = "Ya tienes plaza", "Se ha liberado un sitio."
                    notify_class(self.store, username, title, item["className"], starts_at, text)
        for request in placed:
            # An empty day is more likely a failed answer than every class being cancelled.
            if classes_by_day.get(request.starts_at.date()):
                self._check_place(username, request, found)

    def _check_place(self, username: str, request: UserRequest, found: dict[tuple[int, datetime], dict]) -> None:
        """Tell the user that a place has been lost, if it has."""
        item = found.get((request.class_id, request.starts_at))
        if item and has_place(item):
            return
        LOGGER.info("Request %s: the place is lost", request.id)
        note(self.store, username, FROM_PRIMER, "place lost", {"starts_at": request.starts_at, "shown": item})
        if item is None:
            slot = (request.class_id, request.starts_at.date())
            moved = [c for (class_id, starts_at), c in found.items() if (class_id, starts_at.date()) == slot]
            if request.imported and any(has_place(c) for c in moved):
                # The place is already recorded at its new time.
                self.store.forget_place(request)
                return
            changed = bool(moved)
        else:
            changed = item["cancelledId"] is not None
        if changed:
            self._fail(username, request, CHANGED)
        elif is_free(item):
            self._drop(username, request)
        else:
            self._fail(username, request, LOST_WAITING if request.status == WAITLISTED else LOST)

    def _drop(self, username: str, request: UserRequest) -> None:
        """Take out of the list a place cancelled in AimHarder, and tell the user unless they cancelled it here."""
        waiting = request.status == WAITLISTED
        if self.store.is_cancelled_here(request, since=box_now() - JUST_CANCELLED):
            self.store.forget_place(request)
        elif self.store.drop_place(request, GONE_WAITING if waiting else GONE):
            title, text = GONE_WAITING_NOTICE if waiting else GONE_NOTICE
            notify_class(self.store, username, title, request.class_name, request.starts_at, text)

    def _fail(self, username: str, request: UserRequest, detail: str) -> None:
        """Record that the user will not have a class, and tell them, unless it has changed meanwhile."""
        if self.store.change_status(request, FAILED, detail):
            text = "Entra en Prímer para ver qué ha pasado."
            notify_class(self.store, username, "Revisa tu clase", request.class_name, request.starts_at, text)

    def _drop_changed(self, username: str, classes_by_day: dict[date, list[dict]], pending: list[UserRequest]) -> None:
        """Fail the requests whose class was cancelled or moved, so that another time is not booked."""
        for request in pending:
            day = request.starts_at.date()
            # A missing class is left alone: AimHarder will tell when booking it.
            found = next((c for c in classes_by_day.get(day, []) if c["id"] == request.class_id), None)
            if found and (found["cancelledId"] is not None or start_time(found, day) != request.starts_at):
                LOGGER.info("Request %s: the class has changed", request.id)
                self._fail(username, request, CHANGED)
