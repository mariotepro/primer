"""Minimal AimHarder client: sign in, read the schedule, book and cancel."""

import logging
import re
import secrets
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import date, datetime
from operator import itemgetter

import requests

LOGIN_URL = "https://aimharder.com"
BOX_URL = "https://themonkeybox.aimharder.com"
BOX_ID = 9824
TIMEOUT = 15
# Enough for any answer to a booking. A whole web page is not worth keeping.
MAX_RECORDED = 2000
NO_ANSWER = "no answer"
DAY_FORMAT = "%Y%m%d"
POST = "POST"

# bookState values, as handled by the AimHarder website itself.
BOOKED = 1
WAITLISTED = 0
# The waiting list is full too: while it has room, the same call joins it and the answer is WAITLISTED.
FULL = -1
TOO_EARLY = -4

# cancelState values, also from the website.
CANCELLED = 1
TOO_LATE = 2

# Checked in every class, so that the rest of the app can rely on them.
CLASS_FIELDS = (
    "id",
    "timeid",
    "time",
    "className",
    "boxName",
    "ocupation",
    "limit",
    "bookState",
    "cancelledId",
)

# Receives what was done, with which class or day, and what AimHarder answered.
Recorder = Callable[[str, str, str], None]

LOGGER = logging.getLogger(__name__)


class LoginError(Exception):
    """AimHarder rejected the username or the password."""


class SessionExpired(Exception):
    """The session, which lasts about 30 minutes, is over and a new sign-in is needed."""


def explain(error: Exception) -> str:
    """Tell the admin what went wrong. Network errors are summed up, because their text is long and shows addresses."""
    if isinstance(error, requests.RequestException):
        reason = type(error).__name__ if error.response is None else error.response.status_code
        return f"AimHarder no ha respondido bien ({reason})"
    return str(error)


def plain(message: str) -> str:
    """Return a text of AimHarder without its line breaks and other HTML tags, which would be read as they are."""
    return " ".join(re.sub("<[^>]*>", " ", message).split())


def quote(message: str | None) -> str:
    """Show the user a text written by AimHarder, making clear that it is not ours. It is empty if there is none."""
    return f"AimHarder dice: «{plain(message)}»" if message else ""


def start_time(item: dict, day: date) -> datetime:
    """Return when a class starts. Its timeid is the start time and the length in minutes, like 0730_60."""
    timeid = item["timeid"]
    # Every page works out the time of all the classes, and strptime is ten times slower.
    return datetime(day.year, day.month, day.day, int(timeid[:2]), int(timeid[2:4]))


class AimHarder:
    """Signed-in session of one user."""

    def __init__(self, username: str, password: str, record: Recorder):
        """Sign in, raising LoginError if the credentials are wrong."""
        self.record = record
        self.answer = ""
        self.http = requests.Session()
        self.http.headers["X-Requested-With"] = "XMLHttpRequest"
        fingerprint = secrets.token_hex(25)
        with self._recording("login", only_errors=True):
            token = self._request_token(username, password, fingerprint)
            self._open_session(token, fingerprint)

    @contextmanager
    def _recording(self, action: str, sent: str = "", only_errors: bool = False) -> Iterator[None]:
        """Record the answer to a call, to study later how AimHarder behaves."""
        self.answer = NO_ANSWER
        failure = ""
        try:
            yield
        except Exception as error:
            failure = f"{type(error).__name__}: "
            raise
        finally:
            if failure or not only_errors:
                self.record(action, sent, failure + self.answer)

    def _request_token(self, username: str, password: str, fingerprint: str) -> str:
        """Exchange the credentials for the token that opens the session."""
        response = self.http.post(
            f"{LOGIN_URL}/api/login",
            json={"username": username, "password": password, "fingerprint": fingerprint, "iniframe": 0},
            timeout=TIMEOUT,
            # A redirection would send the password to another address.
            allow_redirects=False,
        )
        # The text is left out because it may carry the token.
        self.answer = str(response.status_code)
        if response.status_code == requests.codes.unauthorized:
            raise LoginError("Usuario o contraseña incorrectos")
        response.raise_for_status()
        try:
            return response.json()["data"]["auth"]["refreshToken"]
        except (KeyError, TypeError, ValueError):
            raise ConnectionError("AimHarder ha cambiado la respuesta del acceso") from None

    def _open_session(self, token: str, fingerprint: str) -> None:
        """Store the session in the cookies. Errors never show the URL, because it carries the token."""
        # Or a failure here would be recorded with the answer to the previous step.
        self.answer = NO_ANSWER
        try:
            response = self.http.get(
                f"{LOGIN_URL}/setrefresh",
                params={"redirect": f"{BOX_URL}/schedule", "token": token, "fingerprint": fingerprint},
                timeout=TIMEOUT,
            )
        except requests.RequestException:
            raise ConnectionError("AimHarder no responde al abrir la sesión") from None
        self.answer = str(response.status_code)
        if not response.ok:
            raise ConnectionError(f"AimHarder no ha abierto la sesión ({response.status_code})")
        LOGGER.debug("Session opened")

    def classes(self, day: date) -> list[dict]:
        """Return the classes of a day. A class id is a weekly slot, so it only identifies a class with its day."""
        params = {"day": day.strftime(DAY_FORMAT), "box": BOX_ID}
        with self._recording("classes", params["day"], only_errors=True):
            answer = self._request("GET", "bookings", params=params)
            try:
                classes = answer["bookings"]
                for item in classes:
                    itemgetter(*CLASS_FIELDS)(item)
                    start_time(item, day)
            except (KeyError, TypeError, ValueError):
                raise ConnectionError("AimHarder ha cambiado la respuesta del horario") from None
        return classes

    def book(self, class_id: int, day: date) -> dict:
        """Ask for a place and return the answer, whose bookState tells the result."""
        # insist=0: when the plan is used up, AimHarder warns instead of charging the class separately.
        data = {"id": class_id, "day": day.strftime(DAY_FORMAT), "insist": 0, "familyId": ""}
        with self._recording("book", f"{class_id} {data['day']}"):
            answer = self._request(POST, "book", data=data)
            state, message = answer.get("bookState"), answer.get("errorMssg")
            if not isinstance(state, int | None) or not isinstance(message, str | None):
                raise ConnectionError("AimHarder ha cambiado la respuesta de la reserva")
        return answer

    def cancel(self, booking_id: int, accept_loss: bool) -> dict:
        """Give up a place and return the answer, whose cancelState tells the result.

        When it is too late to cancel for free, AimHarder only does it if the loss of the credit is accepted.
        """
        data = {"id": booking_id, "late": int(accept_loss), "familyId": ""}
        with self._recording("cancel", f"{booking_id} {data['late']}"):
            return self._request(POST, "cancelBook", data=data)

    def _request(self, method: str, action: str, **kwargs) -> dict:
        """Call the box API, raising SessionExpired when AimHarder reports it inside a 200 answer."""
        response = self.http.request(method, f"{BOX_URL}/api/{action}", timeout=TIMEOUT, **kwargs)
        self.answer = f"{response.status_code} {response.text[:MAX_RECORDED]}"
        response.raise_for_status()
        result = response.json()
        if not isinstance(result, dict):
            raise ConnectionError("AimHarder ha cambiado sus respuestas")
        if result.get("sessionLost") == 1 or "logout" in result:
            LOGGER.debug("Session expired on %s", action)
            raise SessionExpired("La sesión de AimHarder ha caducado")
        return result
