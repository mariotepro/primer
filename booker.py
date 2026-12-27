"""Books each pending request as soon as AimHarder opens the class."""

import json
import logging
import sqlite3
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests
from cryptography.fernet import InvalidToken

import aimharder
from aimharder import AimHarder, LoginError, Recorder, SessionExpired, explain, plain, quote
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
# A class that does not open on time may take days, so the insistence does not last for ever.
INSIST_FOR = timedelta(minutes=10)
# AimHarder may reject a good password by mistake. Trying more times could make it block the account.
MAX_REJECTIONS = 3
REJECTION_WAIT = timedelta(seconds=10)
# More than the classes of three days, so that those that keep failing never leave another one without its turn.
MAX_PARALLEL_CLASSES = 200

WEEKDAYS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
# What happens just after pressing a button is seen on the screen, so it needs no notice.
JUST_ASKED = timedelta(minutes=1)
# Title and text of the notice of each result.
RESULT_NOTICES = {
    BOOKED: ("Clase reservada", ""),
    WAITLISTED: ("Estás en la lista de espera", "La clase estaba llena."),
    FAILED: ("No hemos podido reservar", "Entra en Prímer para ver el motivo."),
}
PENALTY_NOTICE = (
    "Tienes una penalización en AimHarder",
    "No podemos reservar tus clases hasta que acabe. Entra en Prímer para verlas.",
)

RESULTS = {aimharder.BOOKED: BOOKED, aimharder.WAITLISTED: WAITLISTED}
REASONS = {
    aimharder.FULL: "La clase está llena y su lista de espera también. Elige otra clase",
    -2: "Tu tarifa no incluye esta clase. Elige otra o pregunta en el box",
    -5: "Tienes un pago pendiente en el box. Cuando lo resuelvas, pulsa «Reintentar»",
    -7: "El plazo para reservar esta clase ya ha terminado",
    -8: "Ya tienes el máximo de reservas de esta clase para ese día",
    -9: "Ya has usado todas las clases de tu tarifa. Si crees que es un error, pregunta en el box",
}

# AimHarder has no code of its own for penalties, so they are told by the text.
PENALTY = "penalización"
# What the users read, as the text of AimHarder is hard to understand.
PENALIZED = "AimHarder no te deja reservar porque tienes una penalización"
SIGN_IN_REJECTED = (
    "AimHarder no ha aceptado tu contraseña. Cierra la sesión, entra con la correcta y pulsa «Reintentar»"
)
STARTED = "Lo hemos intentado hasta que ha empezado la clase, pero no hemos conseguido plaza"

LOGGER = logging.getLogger(__name__)
STACK_TRACE = "Stack trace"

ClassKey = tuple[int, datetime]


def box_now() -> datetime:
    """Return the current box local time, without time zone, like the class times."""
    return datetime.now(BOX_TIMEZONE).replace(tzinfo=None)


def recorder(store: Store, username: str) -> Recorder:
    """Return how to save the answers to a user. It never fails, as a booking matters more than its record."""

    def record(action: str, sent: str, answer: str) -> None:
        """Save an answer."""
        try:
            store.save_answer(username, box_now(), action, sent, answer)
        except sqlite3.Error as error:
            LOGGER.warning("Could not save an answer: %s", error)
            LOGGER.debug(STACK_TRACE, exc_info=True)

    return record


def note(store: Store, username: str, source: str, action: str, detail: object) -> None:
    """Keep a step to find out later what went wrong. It never fails, as what is being done matters more."""
    try:
        store.save_step(username, box_now(), source, action, json.dumps(detail, ensure_ascii=False, default=str))
    except sqlite3.Error as error:
        LOGGER.warning("Could not save a step: %s", error)
        LOGGER.debug(STACK_TRACE, exc_info=True)


def notify(store: Store, username: str, title: str, body: str, page: str = "/mis-clases") -> None:
    """Send a notice to the devices of a user. It never fails, as what is being done matters more."""
    try:
        store.add_notice(username, box_now(), title, body, page)
    except sqlite3.Error as error:
        LOGGER.warning("Could not save a notice: %s", error)
        LOGGER.debug(STACK_TRACE, exc_info=True)


def notify_class(store: Store, username: str, title: str, class_name: str, starts_at: datetime, text: str = "") -> None:
    """Send a notice about a class."""
    moment = f"{WEEKDAYS[starts_at.weekday()]} {starts_at:%d/%m} a las {starts_at.hour}:{starts_at:%M}"
    notify(store, username, title, f"{class_name}, {moment}. {text}".strip())


def sign_in(store: Store, username: str, encrypted_password: bytes) -> AimHarder:
    """Open a session with the stored password, raising LoginError if it no longer works."""
    try:
        password = store.fernet.decrypt(encrypted_password).decode()
    except InvalidToken:
        raise LoginError("La clave de cifrado ha cambiado: vuelve a entrar") from None
    return AimHarder(username, password, recorder(store, username))


@dataclass
class Round:
    """What has happened so far while booking a class."""

    # Until when to retry quickly.
    insist_until: datetime
    # The class was already open, so the places may have been got before, for example if the app has just restarted.
    is_late: bool
    sessions: dict[str, AimHarder] = field(default_factory=dict)
    # Errors in a row of each request.
    errors: dict[int, int] = field(default_factory=dict)
    # When AimHarder rejected the password of each user.
    rejections: dict[str, list[datetime]] = field(default_factory=dict)

    def ready(self, waiting: list[Request]) -> list[Request]:
        """Leave out the users whose password has just been rejected, so that the others do not wait for them."""
        latest = box_now() - REJECTION_WAIT
        return [r for r in waiting if r.username not in self.rejections or self.rejections[r.username][-1] <= latest]


class Booker:
    """Watches the pending requests and books them."""

    def __init__(self, store: Store, round_over: Callable[[set[str]], None]):
        """Take the requests from the given store, and tell round_over who has been served after each class."""
        self.store = store
        self.round_over = round_over

    def run(self) -> None:
        """Book forever. Each class has its own thread, so classes opening together do not wait for each other."""
        running: dict[ClassKey, Future] = {}
        # Without "with", which would wait for the classes being booked before letting an error out.
        pool = ThreadPoolExecutor(max_workers=MAX_PARALLEL_CLASSES)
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
        now, opens = box_now(), starts_at - OPENS_BEFORE
        progress = Round(insist_until=max(now, opens) + INSIST_FOR, is_late=now > opens)
        served: set[str] = set()
        while waiting := [r for r in self._due() if (r.class_id, r.starts_at) == (class_id, starts_at)]:
            served.update(r.username for r in waiting)
            opens_in = (opens - box_now()).total_seconds()
            if box_now() >= starts_at:
                for request in waiting:
                    self._finish(request, FAILED, STARTED)
            elif opens_in > 0:
                self._prepare(progress.ready(waiting), progress)
                time.sleep(min(POLL_SECONDS, opens_in))
            elif ready := progress.ready(waiting):
                self._serve_next(ready, progress)
            else:
                time.sleep(POLL_SECONDS)
        self.round_over(served)

    def _due(self) -> list[Request]:
        """Return the pending requests whose class is open or about to open."""
        now = box_now()
        return self.store.pending(now + OPENS_BEFORE + PREPARE_BEFORE, now)

    def _prepare(self, waiting: list[Request], progress: Round) -> None:
        """Sign in the users ahead of the opening time."""
        for request in waiting:
            try:
                self._session(request, progress)
            except LoginError as error:
                self._reject_sign_in(request, progress, error)
            except (requests.RequestException, ConnectionError) as error:
                LOGGER.warning("Could not prepare request %s: %s", request.id, type(error).__name__)
                LOGGER.debug(STACK_TRACE, exc_info=True)

    def _session(self, request: Request, progress: Round) -> AimHarder:
        """Return the user's session, signing in if there is none."""
        if request.username not in progress.sessions:
            client = sign_in(self.store, request.username, request.encrypted_password)
            progress.sessions[request.username] = client
            progress.rejections.pop(request.username, None)
        return progress.sessions[request.username]

    def _serve_next(self, waiting: list[Request], progress: Round) -> None:
        """Try the first request that is not stuck in errors, and wait if it has to be repeated."""
        errors = progress.errors
        ready = [r for r in waiting if errors.get(r.id, 0) < MAX_ERRORS]
        # When all are stuck, the one with fewest errors goes first, so that they take turns.
        request = ready[0] if ready else min(waiting, key=lambda r: errors[r.id])
        try:
            finished = self._attempt(request, progress, check_first=progress.is_late or request.id in errors)
            # Only errors in a row count.
            errors.pop(request.id, None)
        except LoginError as error:
            self._reject_sign_in(request, progress, error)
            finished = True
        except (SessionExpired, requests.RequestException, ConnectionError) as error:
            progress.sessions.pop(request.username, None)
            errors[request.id] = errors.get(request.id, 0) + 1
            LOGGER.warning("Error %s in request %s: %s", errors[request.id], request.id, type(error).__name__)
            LOGGER.debug(STACK_TRACE, exc_info=True)
            self.store.log_booking(box_now(), request, PENDING, explain(error))
            finished = False
        if not finished:
            insist = ready and box_now() < progress.insist_until
            time.sleep(RETRY_SECONDS if insist else SLOW_RETRY_SECONDS)

    def _attempt(self, request: Request, progress: Round, check_first: bool) -> bool:
        """Try to book and record the result. Return False if the class is not open yet."""
        client = self._session(request, progress)
        day = request.starts_at.date()
        state = None
        if check_first:
            # The booking may have been made before, so look before repeating it.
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
            message = answer.get("errorMssg")
            reason = REASONS.get(code) or quote(message)
            if not reason:
                # It may be a passing failure, so the class is not given up.
                raise ConnectionError(f"Respuesta desconocida: {code}")
            self._reject(request, reason, plain(message or reason))
        return True

    def _reject(self, request: Request, reason: str, technical: str) -> None:
        """Record why a class was not booked. If it is a penalty, try again when it ends."""
        if PENALTY not in reason.lower():
            self._finish(request, FAILED, reason, technical)
            return
        if self.store.start_penalty(request.username, box_now()):
            notify(self.store, request.username, *PENALTY_NOTICE)
        if self.store.postpone(request, PENALIZED):
            self.store.log_booking(box_now(), request, PENDING, technical)
        else:
            self._finish(request, FAILED, f"{PENALIZED}, y no acaba antes de esta clase", technical)

    def _reject_sign_in(self, request: Request, progress: Round, error: LoginError) -> None:
        """Record that a user could not sign in, and give up when it has happened several times."""
        rejections = progress.rejections.setdefault(request.username, [])
        rejections.append(box_now())
        LOGGER.warning("Rejection %s in request %s: %s", len(rejections), request.id, error)
        LOGGER.debug(STACK_TRACE, exc_info=True)
        if len(rejections) >= MAX_REJECTIONS:
            self._finish(request, FAILED, SIGN_IN_REJECTED, str(error))
        else:
            self.store.log_booking(box_now(), request, PENDING, str(error))

    def _finish(self, request: Request, status: str, detail: str = "", technical: str = "") -> None:
        """Record the result of a request, also in the log. The admin reads there the technical reason, if any."""
        just_asked = request.asked_at and box_now() - request.asked_at < JUST_ASKED
        if self.store.finish(request, status, detail) and not just_asked:
            title, text = RESULT_NOTICES[status]
            notify_class(self.store, request.username, title, request.class_name, request.starts_at, text)
        self.store.log_booking(box_now(), request, status, technical or detail)
