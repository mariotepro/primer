"""Books each pending request as soon as AimHarder opens the class."""

import logging
import sqlite3
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Event
from zoneinfo import ZoneInfo

import requests
from cryptography.fernet import InvalidToken

import aimharder
from aimharder import AimHarder, LoginError, SessionExpired, explain
from store import BOOKED, FAILED, PENDING, WAITLISTED, Request, Store

BOX_TIMEZONE = ZoneInfo("Europe/Madrid")
OPENS_BEFORE = timedelta(days=3)
# Time to have the sessions ready when the class opens.
PREPARE_BEFORE = timedelta(minutes=1)
POLL_SECONDS = 1
RETRY_SECONDS = 2
# After this many errors a request lets the others go ahead and is retried more slowly.
MAX_ERRORS = 5
SLOW_RETRY_SECONDS = 30
MAX_PARALLEL_CLASSES = 8

RESULTS = {aimharder.BOOKED: BOOKED, aimharder.WAITLISTED: WAITLISTED}
REASONS = {
    aimharder.FULL: "La clase está llena",
    -2: "Tu tarifa no incluye esta clase",
    -5: "Tienes un pago pendiente",
    -7: "Ya es tarde para reservar esta clase",
    -8: "Has llegado al máximo de reservas de esta clase en un día",
    -9: "Has llegado al límite de clases de tu tarifa",
}

# AimHarder has no code of its own for penalties, so they are told by the text.
PENALTY = "penalización"

LOGGER = logging.getLogger(__name__)
STACK_TRACE = "Stack trace"

ClassKey = tuple[int, datetime]


def box_now() -> datetime:
    """Return the current box local time, without time zone, like the class times."""
    return datetime.now(BOX_TIMEZONE).replace(tzinfo=None)


def sign_in(store: Store, username: str, encrypted_password: bytes) -> AimHarder:
    """Open a session with the stored password, raising LoginError if it no longer works."""
    try:
        password = store.fernet.decrypt(encrypted_password).decode()
    except InvalidToken:
        raise LoginError("La clave de cifrado ha cambiado: vuelve a entrar") from None
    return AimHarder(username, password)


class Booker:
    """Watches the pending requests and books them."""

    def __init__(self, store: Store, round_over: Event):
        """Take the requests from the given store, and set round_over after booking each class."""
        self.store = store
        self.round_over = round_over

    def run(self) -> None:
        """Book forever. Each class has its own thread, so classes opening together do not wait for each other."""
        running: dict[ClassKey, Future] = {}
        with ThreadPoolExecutor(max_workers=MAX_PARALLEL_CLASSES) as pool:
            while True:
                self._start_due_classes(pool, running)
                time.sleep(POLL_SECONDS)

    def _start_due_classes(self, pool: ThreadPoolExecutor, running: dict[ClassKey, Future]) -> None:
        """Start the classes about to open that are not already being booked."""
        try:
            due = {(r.class_id, r.starts_at) for r in self._due()}
        except sqlite3.Error as error:
            LOGGER.warning("Could not read the requests: %s", error)
            LOGGER.debug(STACK_TRACE, exc_info=True)
            return
        for key in due:
            if key not in running or running[key].done():
                LOGGER.debug("Starting class %s", key)
                running[key] = pool.submit(self._book_class_safely, *key)

    def _book_class_safely(self, class_id: int, starts_at: datetime) -> None:
        """Book a class, logging unexpected errors: run() starts it again on its next turn."""
        try:
            self.book_class(class_id, starts_at)
        except Exception as error:
            LOGGER.warning("Could not book class %s at %s: %s", class_id, starts_at, error)
            LOGGER.debug(STACK_TRACE, exc_info=True)

    def book_class(self, class_id: int, starts_at: datetime) -> None:
        """Serve the requests of a class one at a time, so that nobody gets ahead of the admin."""
        sessions: dict[str, AimHarder] = {}
        errors: dict[int, int] = {}
        while waiting := [r for r in self._due() if (r.class_id, r.starts_at) == (class_id, starts_at)]:
            opens_in = (starts_at - OPENS_BEFORE - box_now()).total_seconds()
            if box_now() >= starts_at:
                for request in waiting:
                    self._finish(request, FAILED, "La clase ha empezado sin poder reservarla")
            elif opens_in > 0:
                self._prepare(waiting, sessions)
                time.sleep(min(POLL_SECONDS, opens_in))
            else:
                self._serve_next(waiting, sessions, errors)
        self.round_over.set()

    def _due(self) -> list[Request]:
        """Return the pending requests whose class is open or about to open."""
        now = box_now()
        return self.store.pending(now + OPENS_BEFORE + PREPARE_BEFORE, now)

    def _prepare(self, waiting: list[Request], sessions: dict[str, AimHarder]) -> None:
        """Sign in the users ahead of the opening time."""
        for request in waiting:
            try:
                self._session(request, sessions)
            except LoginError as error:
                self._fail(request, error)
            except (requests.RequestException, ConnectionError) as error:
                LOGGER.warning("Could not prepare request %s: %s", request.id, type(error).__name__)
                LOGGER.debug(STACK_TRACE, exc_info=True)

    def _session(self, request: Request, sessions: dict[str, AimHarder]) -> AimHarder:
        """Return the user's session, signing in if there is none."""
        if request.username not in sessions:
            sessions[request.username] = sign_in(self.store, request.username, request.encrypted_password)
        return sessions[request.username]

    def _serve_next(self, waiting: list[Request], sessions: dict[str, AimHarder], errors: dict[int, int]) -> None:
        """Try the first request that is not stuck in errors, and wait if it has to be repeated."""
        ready = [r for r in waiting if errors.get(r.id, 0) < MAX_ERRORS]
        # When all are stuck, the one with fewest errors goes first, so that they take turns.
        request = ready[0] if ready else min(waiting, key=lambda r: errors[r.id])
        try:
            finished = self._attempt(request, sessions, check_first=request.id in errors)
            # Only errors in a row count.
            errors.pop(request.id, None)
        except LoginError as error:
            self._fail(request, error)
            finished = True
        except (SessionExpired, requests.RequestException, ConnectionError) as error:
            sessions.pop(request.username, None)
            errors[request.id] = errors.get(request.id, 0) + 1
            LOGGER.warning("Error %s in request %s: %s", errors[request.id], request.id, type(error).__name__)
            LOGGER.debug(STACK_TRACE, exc_info=True)
            self.store.log_booking(box_now(), request, PENDING, explain(error))
            finished = False
        if not finished:
            time.sleep(RETRY_SECONDS if ready else SLOW_RETRY_SECONDS)

    def _attempt(self, request: Request, sessions: dict[str, AimHarder], check_first: bool) -> bool:
        """Try to book and record the result. Return False if the class is not open yet."""
        client = self._session(request, sessions)
        day = request.starts_at.date()
        state = None
        if check_first:
            # After an error the booking may have been made, so look before repeating it.
            state = next((c["bookState"] for c in client.classes(day) if c["id"] == request.class_id), None)
        answer = {"bookState": state} if state in RESULTS else client.book(request.class_id, day)
        code = answer.get("bookState")
        LOGGER.debug("Request %s: bookState %s", request.id, code)
        if code == aimharder.TOO_EARLY:
            self.store.log_booking(box_now(), request, PENDING, "Todavía no estaba abierta")
            return False
        if code in RESULTS:
            self._finish(request, RESULTS[code])
            # A place in the waiting list does not prove that the penalty is over.
            if code == aimharder.BOOKED:
                self.store.end_penalty(request.username)
        else:
            reason = REASONS.get(code) or answer.get("errorMssg") or f"Respuesta desconocida: {code}"
            self._reject(request, reason.replace("<br>", " "))
        return True

    def _reject(self, request: Request, reason: str) -> None:
        """Record why a class was not booked. If it is a penalty, try again when it ends."""
        if PENALTY not in reason.lower():
            self._finish(request, FAILED, reason)
        elif self.store.penalize(request, box_now(), reason):
            self.store.log_booking(box_now(), request, PENDING, reason)
        else:
            self._finish(request, FAILED, f"{reason}. La penalización acaba después de la clase")

    def _fail(self, request: Request, error: LoginError) -> None:
        """Record a request that cannot go on without the user signing in again."""
        LOGGER.warning("Request %s failed: %s", request.id, error)
        LOGGER.debug(STACK_TRACE, exc_info=True)
        self._finish(request, FAILED, str(error))

    def _finish(self, request: Request, status: str, detail: str = "") -> None:
        """Record the result of a request, also in the log."""
        self.store.finish(request.id, status, detail)
        self.store.log_booking(box_now(), request, status, detail)
