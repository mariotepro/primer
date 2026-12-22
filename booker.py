"""Hace cada reserva pendiente en cuanto AimHarder abre la clase."""

import logging
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

import aimharder
from aimharder import AimHarder, LoginError, SessionExpired
from store import Request, Store

BOX_TIMEZONE = ZoneInfo("Europe/Madrid")
OPENS_BEFORE = timedelta(days=3)
# Margen para tener la sesión iniciada cuando se abra la clase.
PREPARE_BEFORE = timedelta(minutes=1)
RETRY_SECONDS = 2
MAX_ERRORS = 5

BOOKED = "booked"
WAITLISTED = "waitlisted"
FAILED = "failed"

RESULTS = {aimharder.BOOKED: BOOKED, aimharder.WAITLISTED: WAITLISTED}
REASONS = {
    aimharder.FULL: "La clase está llena",
    -2: "Tu tarifa no incluye esta clase",
    -5: "Tienes un pago pendiente",
    -7: "Ya es tarde para reservar esta clase",
    -8: "Has llegado al máximo de reservas de esta clase en un día",
    -9: "Has llegado al límite de clases de tu tarifa",
}

log = logging.getLogger(__name__)


def box_now() -> datetime:
    return datetime.now(BOX_TIMEZONE).replace(tzinfo=None)


class Booker:
    def __init__(
        self,
        store: Store,
        login: Callable[[str, str], AimHarder] = AimHarder,
        now: Callable[[], datetime] = box_now,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.store = store
        self.login = login
        self.now = now
        self.sleep = sleep

    def run(self) -> None:
        # Una clase por hilo: las que abren a la vez no se esperan entre sí.
        running = {}
        with ThreadPoolExecutor(max_workers=8) as pool:
            while True:
                for key in {(r.class_id, r.starts_at) for r in self._due()}:
                    if key not in running or running[key].done():
                        running[key] = pool.submit(self._book_class_safely, *key)
                self.sleep(1)

    def book_class(self, class_id: int, starts_at: datetime) -> None:
        """Atiende las peticiones de una clase de una en una, para que nadie se adelante al admin."""
        sessions: dict[str, AimHarder] = {}
        errors: dict[int, int] = {}
        while waiting := [r for r in self._due() if (r.class_id, r.starts_at) == (class_id, starts_at)]:
            if self.now() >= starts_at:
                for request in waiting:
                    self.store.finish(request.id, FAILED, "La clase ha empezado sin poder reservarla")
                return
            opens_in = (starts_at - OPENS_BEFORE - self.now()).total_seconds()
            if opens_in > 0:
                for request in waiting:
                    self._prepare(request, sessions)
                self.sleep(min(1, opens_in))
                continue
            if not self._attempt(waiting[0], sessions, errors):
                self.sleep(RETRY_SECONDS)

    def _due(self) -> list[Request]:
        return self.store.pending(self.now() + OPENS_BEFORE + PREPARE_BEFORE)

    def _book_class_safely(self, class_id: int, starts_at: datetime) -> None:
        try:
            self.book_class(class_id, starts_at)
        except Exception:
            # run() lo vuelve a intentar en la siguiente vuelta.
            log.exception("Error al reservar la clase %s de %s", class_id, starts_at)

    def _prepare(self, request: Request, sessions: dict[str, AimHarder]) -> None:
        if request.username in sessions:
            return
        try:
            sessions[request.username] = self.login(request.username, request.password)
        except LoginError as error:
            self.store.finish(request.id, FAILED, str(error))
        except (requests.RequestException, ConnectionError):
            log.warning("No se ha podido preparar la sesión de la petición %s", request.id)

    def _attempt(self, request: Request, sessions: dict[str, AimHarder], errors: dict[int, int]) -> bool:
        """Intenta reservar y devuelve False si hay que esperar y repetir."""
        try:
            if request.username not in sessions:
                sessions[request.username] = self.login(request.username, request.password)
            client = sessions[request.username]
            # Tras un error no se sabe si la reserva llegó a hacerse: se mira antes de repetirla.
            state = _current_state(client, request) if request.id in errors else None
            answer = {"bookState": state} if state is not None else client.book(request.class_id, request.day)
        except LoginError as error:
            self.store.finish(request.id, FAILED, str(error))
            return True
        except (SessionExpired, requests.RequestException, ConnectionError) as error:
            sessions.pop(request.username, None)
            errors[request.id] = errors.get(request.id, 0) + 1
            log.warning("Error %s en la petición %s: %s", errors[request.id], request.id, type(error).__name__)
            if errors[request.id] < MAX_ERRORS:
                return False
            self.store.finish(request.id, FAILED, "AimHarder no responde")
            return True

        code = answer.get("bookState")
        if code == aimharder.TOO_EARLY:
            return False
        status = RESULTS.get(code, FAILED)
        detail = "" if status != FAILED else REASONS.get(code) or answer.get("errorMssg") or f"Respuesta {code}"
        self.store.finish(request.id, status, detail)
        log.info("Petición %s: %s %s", request.id, status, detail)
        return True


def _current_state(client: AimHarder, request: Request) -> int | None:
    return next((c["bookState"] for c in client.classes(request.day) if c["id"] == request.class_id), None)
