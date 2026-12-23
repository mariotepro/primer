"""Keeps the shared schedule up to date and checks that the bookings are still in place."""

import logging
import sqlite3
import time
from datetime import timedelta
from threading import Event

import requests

from aimharder import AimHarder, LoginError, SessionExpired, explain, start_time
from booker import RESULTS, box_now, sign_in
from store import DOWNLOADED, FAILED, PENDING, Store, UserRequest

DAYS_AHEAD = 15
REFRESH_SECONDS = 30 * 60
# Lets AimHarder settle after a booking, and joins classes that open together in one check.
SETTLE_SECONDS = 5
# What is common to all users: bookState is left out because it belongs to who asks.
SHARED_FIELDS = ("id", "timeid", "time", "className", "boxName", "ocupation", "limit", "cancelledId")

CHANGED = "La clase se ha anulado o ha cambiado de hora"
LOST = "Ya no tienes plaza en AimHarder"

LOGGER = logging.getLogger(__name__)
STACK_TRACE = "Stack trace"


class Watcher:
    """Reads AimHarder from time to time, so that the website only has to read the database."""

    def __init__(self, store: Store):
        """Work on the given store."""
        self.store = store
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
            self.wake.wait(REFRESH_SECONDS)
            self.wake.clear()
            time.sleep(SETTLE_SECONDS)

    def refresh(self) -> None:
        """Update the schedule with the first user that can sign in, and check the requests of everyone."""
        active = self.store.active_requests(since=box_now())
        schedule_saved = False
        for user in (u for u in self.store.users() if not u["blocked"]):
            mine = [r for r in active if r.user_id == user["id"]]
            if schedule_saved and not mine:
                continue
            schedule_saved = self._check_user(user, mine, schedule_saved)
        self._drop_changed([r for r in active if r.status == PENDING])

    def _check_user(self, user: sqlite3.Row, mine: list[UserRequest], schedule_saved: bool) -> bool:
        """Check the requests of a user, saving the schedule first if needed. Return whether it is saved."""
        try:
            client = sign_in(self.store, user["username"], user["password"])
            self.rejected.discard(user["id"])
            if not schedule_saved:
                self._save_schedule(client)
                schedule_saved = True
                self.store.log_download(box_now(), user["username"], DOWNLOADED, "")
            self._check_bookings(client, [r for r in mine if r.status != PENDING])
        except (LoginError, SessionExpired, requests.RequestException, ConnectionError) as error:
            LOGGER.warning("Could not check user %s: %s", user["id"], type(error).__name__)
            LOGGER.debug(STACK_TRACE, exc_info=True)
            # Without the schedule, the error belongs to the attempt to read it.
            if not schedule_saved:
                self.store.log_download(box_now(), user["username"], FAILED, explain(error))
            if isinstance(error, LoginError):
                self._reject(user)
        return schedule_saved

    def _reject(self, user: sqlite3.Row) -> None:
        """Ask the user to sign in again, unless they have a new password or have been deleted meanwhile."""
        current = self.store.user(user["username"])
        if current and current["password"] == user["password"]:
            self.rejected.add(user["id"])

    def _save_schedule(self, client: AimHarder) -> None:
        """Store the days shown on the website and one more, so that it is ready at midnight."""
        now = box_now()
        for offset in range(DAYS_AHEAD + 1):
            day = now.date() + timedelta(days=offset)
            classes = [{field: c[field] for field in SHARED_FIELDS} for c in client.classes(day)]
            self.store.save_schedule(day, classes, now)
        LOGGER.debug("Schedule saved")

    def _check_bookings(self, client: AimHarder, bookings: list[UserRequest]) -> None:
        """Record the places that the user has lost, or has got from the waiting list."""
        for day in sorted({r.starts_at.date() for r in bookings}):
            classes = client.classes(day)
            cancelled = {c["id"] for c in classes if c["cancelledId"] is not None}
            states = {c["id"]: c["bookState"] for c in classes if c["id"] not in cancelled}
            # An empty day is more likely a failed answer than every class being cancelled.
            for request in (r for r in bookings if classes and r.starts_at.date() == day):
                status = RESULTS.get(states.get(request.class_id), FAILED)
                if status != request.status:
                    LOGGER.info("Request %s: %s -> %s", request.id, request.status, status)
                    reason = CHANGED if request.class_id in cancelled else LOST
                    self.store.change_status(request, status, reason if status == FAILED else "")

    def _drop_changed(self, pending: list[UserRequest]) -> None:
        """Fail the requests whose class was cancelled or moved, so that another time is not booked."""
        for request in pending:
            day = request.starts_at.date()
            classes, _ = self.store.schedule(day) or ([], None)
            # A missing class is left alone: AimHarder will tell when booking it.
            found = next((c for c in classes if c["id"] == request.class_id), None)
            if found and (found["cancelledId"] is not None or start_time(found, day) != request.starts_at):
                LOGGER.info("Request %s: the class has changed", request.id)
                self.store.change_status(request, FAILED, CHANGED)
