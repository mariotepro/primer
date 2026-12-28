"""Website to choose the classes that will be booked when they open."""

import hashlib
import json
import logging
import os
import sqlite3
import time
import zlib
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict
from datetime import date, datetime, timedelta
from ipaddress import ip_address, ip_network
from itertools import groupby
from pathlib import Path
from threading import BoundedSemaphore, Thread

import requests
import waitress
from flask import (
    Blueprint,
    Flask,
    Request,
    abort,
    current_app,
    flash,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask.sessions import SecureCookieSession, SecureCookieSessionInterface
from flask_wtf import CSRFProtect
from flask_wtf.csrf import CSRFError
from itsdangerous import BadSignature
from werkzeug.wrappers import Response

from aimharder import TOO_LATE, AimHarder, LoginError, SessionExpired, quote, start_time
from booker import OPENS_BEFORE, WEEKDAYS, Booker, box_now, note, notify, recorder
from booker import sign_in as open_session
from limits import WINDOW_MINUTES, Limiter
from push import Sender, is_device, public_key, signer
from store import (
    BOOKED,
    FAILED,
    FROM_AIMHARDER,
    FROM_USER,
    LOG_KEPT,
    LOG_SHOWN,
    PENDING,
    SESSION_LASTS,
    SESSION_UNUSED,
    WAITLISTED,
    Slot,
    Store,
    token_hash,
)
from watcher import CHANGED, DAYS_AHEAD, GONE, GONE_WAITING, LOST, LOST_WAITING, Watcher, has_place
from weekly import missing_days, plan_fixed, typical_classes, unopened

# A test checks that compose.yaml installs this same version.
VERSION = "2.3"
PORT = 8000
STATIC_FOLDER = Path(__file__).parent / "static"
MAX_NAME_LENGTH = 40
# The forms of the app are much smaller. Without a limit, anyone could fill the disk.
MAX_BODY_BYTES = 64 * 1024
THREADS = 8
# Calls to AimHarder may take long, so they never use all the threads: the other pages keep working.
MAX_WAITING_FOR_AIMHARDER = 4
# In the last minutes. Several people of the box may share an address.
MAX_SIGN_INS = 10
MAX_SIGN_INS_BY_ADDRESS = 30
MAX_ASKS = 100
MAX_CANCELS = 30
MAX_ACTIVATIONS = 30
# After cancelling, the place is looked for in AimHarder, which may take a moment to remove it.
CONFIRM_ATTEMPTS = 3
CONFIRM_SECONDS = 1
# AimHarder has not answered, or its answer is not valid.
NO_ANSWER = (requests.RequestException, ConnectionError, SessionExpired)
# Two a day in all the days of the schedule.
MAX_PENDING = 30
# Two a day, too.
MAX_FIXED = 14
# The prefix makes browsers reject the cookies that other websites of the same domain could set.
COOKIE = "__Host-primer"
# Name until version 1.18. The sessions end after a year, so from January 2028 this can go.
OLD_COOKIE = "session"
# Browsers only load what comes from the app itself. The color of each class is written in its style attribute.
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
    "style-src-attr 'unsafe-inline'; img-src 'self'; connect-src 'self'; manifest-src 'self'; "
    "form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    "Strict-Transport-Security": "max-age=31536000; includeSubDomains",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Cross-Origin-Opener-Policy": "same-origin",
}
# Writing to the disk is slow, so the visits closer than this are not recorded.
VISIT_INTERVAL = timedelta(minutes=1)
# Color of each class type, as a hue in degrees, chosen so that the current types of the box do not look alike.
HUES = {
    "HALTEROFILIA": 0,
    "FITBOXING": 25,
    "CORE": 50,
    "OPEN LLAVE": 85,
    "OPEN": 140,
    "ENDURANCE": 175,
    "WOD": 210,
    "HYBRID": 270,
    "OPEN FITBOX": 320,
}

MONTHS = (
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "septiembre",
    "octubre",
    "noviembre",
    "diciembre",
)
AFTERNOON = "14:00"

# When a day has several requests, its dot shows the first of these.
STATUS_PRIORITY = (FAILED, PENDING, WAITLISTED, BOOKED)

USERNAME = "username"
# Category of the flashed data with which the button "Deshacer" undoes what the message tells.
UNDO = "undo"
# Token of each account with an open session in this browser.
TOKENS = "tokens"
CLASS_TYPES = "class_types"
SCHEDULE = "site.schedule"
MY_CLASSES = "site.my_classes"
FIXED_CLASSES = "site.fixed_classes"
FIX_CLASS = "site.fix_class"
SIGN_IN = "site.sign_in"
PROFILE = "site.profile"
SIGN_IN_PAGE = "sign_in.html"
ERROR_PAGE = "error.html"
# The buttons of the classes. What the user does with them is kept, to find out later what went wrong.
NOTED = {
    "site.add_request",
    "site.confirm_cancel",
    "site.cancel_place",
    "site.confirm_remove",
    "site.remove_request",
    FIX_CLASS,
    "site.unfix_class",
}
MAX_NOTED = 200
PUBLIC = (SIGN_IN, "site.submit_sign_in", "site.info", "site.worker")
USERS = "site.panel.users"

# What is lost when cancelling, and what is kept if it is not possible.
LATE = {
    BOOKED: "Ya ha pasado el plazo para cancelar. Si cancelas ahora, perderás tu plaza y la clase contará como usada.",
    WAITLISTED: "Ya ha pasado el plazo para cancelar. Si cancelas ahora, perderás tu sitio en la lista de espera "
    "y la clase contará como usada.",
}
NOT_CANCELLED = {
    BOOKED: "AimHarder no ha cancelado la clase, así que sigues teniendo tu plaza. "
    "Vuelve a probar o cancela en AimHarder.",
    WAITLISTED: "AimHarder no ha cancelado la clase, así que sigues en la lista de espera. "
    "Vuelve a probar o cancela en AimHarder.",
}
NOT_CONFIRMED = (
    "No sabemos si AimHarder ha cancelado la clase, así que sigue en tus clases. Entra en AimHarder para comprobarlo."
)
ALREADY_GONE = (
    "AimHarder ya no tenía esta clase a tu nombre, así que no había nada que cancelar. La hemos quitado de tus clases."
)
ALREADY_BOOKED = {
    BOOKED: "Prímer ya ha reservado esta clase. Si no vas a ir, cancélala.",
    WAITLISTED: "Prímer ya te ha apuntado en la lista de espera de esta clase. Si no vas a ir, cancélala.",
}
STILL_YOURS = "Ese día todavía tienes a tu nombre {}. Si no vas a ir, cancela también."
BLOCKED = "Tu cuenta está bloqueada y no puedes entrar. Habla con el administrador."
SESSION_OVER = "Tu sesión se ha cerrado. Vuelve a entrar."
TOO_MANY_SIGN_INS = f"Ha habido demasiados intentos de entrar. Espera {WINDOW_MINUTES} minutos y vuelve a probar."
TOO_MANY_ASKS = f"Has pedido demasiadas clases en poco tiempo. Espera {WINDOW_MINUTES} minutos y vuelve a probar."
TOO_MANY_CANCELS = (
    f"Has intentado cancelar demasiadas veces. Espera {WINDOW_MINUTES} minutos y vuelve a probar, "
    "o cancela en AimHarder."
)
TOO_MANY_PENDING = f"Ya tienes {MAX_PENDING} clases programadas, que es el máximo. Quita alguna para programar otra."
TOO_MANY_FIXED = f"Ya tienes {MAX_FIXED} clases fijas, que es el máximo. Quita alguna para fijar otra."
WRONG_SIGN_IN = "El correo o la contraseña no son correctos. Revísalos y vuelve a probar."
CANNOT_SIGN_IN = "No podemos usar tu contraseña guardada. Cierra la sesión y vuelve a entrar."
# Titles of the notice when all its classes were lost for the same reason.
LOST_TITLES = {
    LOST: "Has perdido tu plaza en",
    LOST_WAITING: "Has perdido tu sitio en la lista de espera de",
    GONE: "Se ha cancelado tu reserva de",
    GONE_WAITING: "Ya no estás en la lista de espera de",
}

LOGGER = logging.getLogger(__name__)
STACK_TRACE = "Stack trace"

site = Blueprint("site", __name__)
# It is nested in the site, so the checks of require_user also apply to it.
panel = Blueprint("panel", __name__, url_prefix="/admin")

site.add_app_template_filter(json.loads, "from_json")


class Busy(Exception):
    """Too many people are waiting for AimHarder at the same time."""


class CookieSessions(SecureCookieSessionInterface):
    """Sessions of Flask that also read the cookie with the old name, so that nobody has to sign in again."""

    def open_session(self, app: Flask, request: Request) -> SecureCookieSession | None:
        """Return the content of the cookie. That of the old one is saved with the new name."""
        old_cookie = request.cookies.get(OLD_COOKIE)
        if not old_cookie or self.get_cookie_name(app) in request.cookies:
            return super().open_session(app, request)
        try:
            content = self.get_signing_serializer(app).loads(old_cookie, max_age=SESSION_LASTS.total_seconds())
        except BadSignature:
            content = {}
        opened = self.session_class(content)
        opened.modified = True
        return opened


def create_app(store: Store, watcher: Watcher, secret_key: str, old_keys: Sequence[str] = ()) -> Flask:
    """Build the website on top of the given store, which the watcher keeps up to date.

    The cookies signed with the old keys are still valid.
    """
    app = Flask(__name__)
    app.session_interface = CookieSessions()
    app.config.update(
        SECRET_KEY=secret_key,
        SECRET_KEY_FALLBACKS=list(old_keys),
        SESSION_COOKIE_NAME=COOKIE,
        # With Strict, following a link from another website looked like a visitor and closed the session.
        # Changes are still safe: they are only made by POST and with a form token.
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=True,
        PERMANENT_SESSION_LIFETIME=SESSION_LASTS,
        # The pages ask for changes all the time, and an answer on its way would bring back the cookie from before
        # choosing another filter or account.
        SESSION_REFRESH_EACH_REQUEST=False,
        # The form tokens last as long as the session, so a page left open keeps working.
        WTF_CSRF_TIME_LIMIT=None,
        STORE=store,
        WATCHER=watcher,
        SIGN_INS=Limiter(MAX_SIGN_INS),
        SIGN_INS_BY_ADDRESS=Limiter(MAX_SIGN_INS_BY_ADDRESS),
        ASKS=Limiter(MAX_ASKS),
        CANCELS=Limiter(MAX_CANCELS),
        ACTIVATIONS=Limiter(MAX_ACTIVATIONS),
        NOTICE_KEY=public_key(signer(store)),
        WAITING_FOR_AIMHARDER=BoundedSemaphore(MAX_WAITING_FOR_AIMHARDER),
    )
    CSRFProtect(app)
    # The proxies keep static files for a while, so their address has to change with their content.
    content = b"".join(file.read_bytes() for file in sorted(STATIC_FOLDER.iterdir()))
    version = hashlib.sha256(content).hexdigest()[:8]

    @app.url_defaults
    def add_version(endpoint: str, values: dict) -> None:
        """Add the version of the static files to their addresses."""
        if endpoint == "static":
            values["v"] = version

    @app.after_request
    def protect(answer: Response) -> Response:
        """Tell the browser what it must not do with the answer."""
        answer.headers.update(SECURITY_HEADERS)
        if request.endpoint != "static":
            # The pages have private data, which would stay in the device after signing out.
            answer.headers["Cache-Control"] = "no-store"
        if OLD_COOKIE in request.cookies:
            answer.delete_cookie(OLD_COOKIE, secure=True, httponly=True)
        return answer

    app.register_blueprint(site)
    return app


@site.app_template_filter("weekday")
def weekday(moment: date) -> str:
    """Return the Spanish name of the weekday."""
    return WEEKDAYS[moment.weekday()]


@site.app_template_filter("every")
def every(weekday_number: int) -> str:
    """Return in Spanish that something happens on a weekday of every week."""
    name = WEEKDAYS[weekday_number]
    return f"todos los {name}{'' if name.endswith('s') else 's'}"


@site.app_template_filter("day_name")
def day_name(day: date) -> str:
    """Return a day in Spanish, saying whether it is today or tomorrow."""
    name = f"{WEEKDAYS[day.weekday()]} {day.day} de {MONTHS[day.month - 1]}"
    near = {0: "Hoy", 1: "Mañana"}.get(day.toordinal() - box_now().toordinal())
    return f"{near}, {name}" if near else name.capitalize()


@site.app_template_filter("by_part")
def by_part(classes: list[dict]) -> list[tuple[str, list[dict]]]:
    """Split the classes, which are in order, into those of the morning and those of the afternoon."""
    parts = {"Por la mañana": [], "Por la tarde": []}
    for item in classes:
        hour = item["slot"].hour if "slot" in item else f"{item['starts_at']:%H:%M}"
        parts["Por la mañana" if hour < AFTERNOON else "Por la tarde"].append(item)
    return [(name, items) for name, items in parts.items() if items]


@site.app_template_filter("by_day")
def by_day(entries: list[dict]) -> list[tuple[date, list[dict]]]:
    """Split the entries of the log, which are in order, into those of each day."""
    return [(day, list(items)) for day, items in groupby(entries, key=lambda entry: entry["happened_at"].date())]


@site.app_template_filter("free_places")
def free_places(item: dict) -> int | None:
    """Return how many places are left in a class, or None if AimHarder does not say it with numbers."""
    try:
        return max(int(item["limit"]) - int(item["ocupation"]), 0)
    except (TypeError, ValueError):
        return None


@site.app_template_filter("hue")
def hue(class_type: str) -> int:
    """Return the color of a class type. An unknown one gets a color from its name, so it is always the same."""
    return HUES.get(class_type, zlib.crc32(class_type.encode()) % 360)


@site.app_context_processor
def failures() -> dict:
    """Let every page tell the user which classes they have not got, until they say that they know."""
    unseen = current_app.config["STORE"].unseen_failures(g.user["id"]) if "user" in g else []
    title = failures_title({item["detail"] for item in unseen})
    return {"unseen_failures": unseen, "failures_title": title, "now": box_now()}


@site.app_context_processor
def device() -> dict:
    """Let every page check that the notices still arrive to this device, as browsers may change its address."""
    if "user" not in g:
        return {}
    username = g.user["username"]
    return {
        "notice_key": current_app.config["NOTICE_KEY"],
        "endpoint": current_app.config["STORE"].device(session[TOKENS].get(username, "")),
        # The browser remembers with it which accounts have the notices on, without keeping their email.
        "account": hashlib.sha256(username.encode()).hexdigest()[:16],
    }


@site.before_request
def require_user() -> Response | None:
    """Send to the sign-in page who has no open session or has a stored password that no longer works."""
    store, username = current_app.config["STORE"], session.get(USERNAME, "")
    if username and TOKENS not in session:
        renew_old_cookie()
    user = signed_in_user(username)
    if user and user["id"] not in current_app.config["WATCHER"].rejected:
        record_visit(dict(user))
        g.user = user
        g.is_admin = username == store.admin
        g.accounts = [account for name in session[TOKENS] if (account := signed_in_user(name))]
        return None
    if request.endpoint in PUBLIC:
        return None
    answer = close_account()
    if username:
        known = store.user(username)
        reason = SESSION_OVER
        if user:
            reason = "AimHarder ya no acepta tu contraseña guardada. Entra con la nueva."
        elif known and known["blocked"]:
            reason = BLOCKED
        # There may be several accounts open, so it has to say which one.
        flash(f"{username}: {reason}")
    return answer


@site.before_request
def remember_class() -> None:
    """Remember which class a button is about, as it may no longer be known after the button has done its work."""
    if request.endpoint in NOTED and "request_id" in request.view_args:
        try:
            asked = current_app.config["STORE"].user_requests(g.user["id"], since=box_now())
        except sqlite3.Error as error:
            # The button matters more than its record.
            LOGGER.warning("Could not remember a class: %s", error)
            LOGGER.debug(STACK_TRACE, exc_info=True)
            return
        g.asked = next((r for r in asked if r["id"] == request.view_args["request_id"]), None)


@site.after_request
def note_button(answer: Response) -> Response:
    """Keep which button the user has pressed and what the app has told them."""
    if request.endpoint in NOTED and "user" in g:
        detail = {
            "form": {k: v[:MAX_NOTED] for k, v in request.form.items() if k != "csrf_token"},
            "request": g.get("asked"),
            "code": answer.status_code,
            "told": [text for category, text in session.get("_flashes", []) if category != UNDO],
        }
        note(current_app.config["STORE"], g.user["username"], FROM_USER, request.endpoint, detail)
    return answer


def tell(message: str, address: str = "", **fields: object) -> None:
    """Tell the user what a button has done, with the form that undoes it if there is one. Undoing is not told."""
    if UNDO in request.form:
        return
    flash(message)
    if address:
        flash(json.dumps({"address": address, "fields": fields}), UNDO)


def record_visit(user: dict) -> None:
    """Record that the user is using the website, unless it has just been done."""
    now = box_now()
    if user["last_seen"] and now - datetime.fromisoformat(user["session_seen"]) < VISIT_INTERVAL:
        return
    current_app.config["STORE"].record_visit(user["id"], session[TOKENS][user["username"]], now)
    if current_app.config["SECRET_KEY_FALLBACKS"]:
        # It is signed again with the new key, so that the old one can be removed later.
        session.modified = True


def renew_old_cookie() -> None:
    """Open a session for each account of a cookie from before version 1.18, so that nobody has to sign in again."""
    store, now = current_app.config["STORE"], box_now()
    names = session.pop("accounts", None) or [session[USERNAME]]
    session[TOKENS] = {name: store.open_session(name, now) for name in names if store.accepts_old_cookie(name, now)}


def signed_in_user(username: str) -> sqlite3.Row | None:
    """Return a user whose session is open in this browser. The cookie is not enough: the session may be closed."""
    token = session.get(TOKENS, {}).get(username)
    return current_app.config["STORE"].session_user(username, token, box_now()) if token else None


def use_account(username: str) -> None:
    """Make an account the current one, keeping the others open."""
    session[USERNAME] = username
    # The forms of other tabs still show the previous account, so they must not act on this one.
    session.pop("csrf_token", None)


def close_account() -> Response:
    """Close the session of the current account and go on with another one, if there is any."""
    tokens = dict(session.get(TOKENS, {}))
    if token := tokens.pop(session.get(USERNAME), None):
        current_app.config["STORE"].close_session(token)
    if not tokens:
        session.clear()
        return redirect(url_for(SIGN_IN))
    session[TOKENS] = tokens
    use_account(list(tokens)[-1])
    return redirect(url_for(SCHEDULE))


@panel.before_request
def require_admin() -> None:
    """Keep the other users out of the admin panel."""
    if not g.is_admin:
        LOGGER.warning("User %s tried to open the admin panel", g.user["id"])
        abort(requests.codes.forbidden)


@site.errorhandler(requests.RequestException)
@site.errorhandler(ConnectionError)
@site.errorhandler(SessionExpired)
def aimharder_down(error: Exception) -> tuple[str, int]:
    """Explain that AimHarder is not answering."""
    LOGGER.warning("AimHarder is not answering: %s", type(error).__name__)
    LOGGER.debug(STACK_TRACE, exc_info=error)
    text = "Tus clases siguen guardadas. Vuelve a probar en unos minutos."
    return render_template(ERROR_PAGE, title="AimHarder no responde", text=text), requests.codes.bad_gateway


@site.errorhandler(Busy)
def busy(_: Busy) -> tuple[str, int]:
    """Explain that there are too many people waiting for AimHarder."""
    LOGGER.warning("Too many people are waiting for AimHarder")
    text = "No hemos hecho ningún cambio. Espera unos segundos y vuelve a probar."
    title = "Hay demasiada gente a la vez"
    return render_template(ERROR_PAGE, title=title, text=text), requests.codes.service_unavailable


@site.errorhandler(CSRFError)
def old_page(error: CSRFError) -> tuple[str, int]:
    """Explain that the form belongs to another session or account."""
    LOGGER.warning("Form rejected: %s", error.description)
    text = "Has cambiado de cuenta o de sesión desde que abriste esta página, así que no hemos hecho ningún cambio."
    return render_template(ERROR_PAGE, title="Vuelve a intentarlo", text=text), requests.codes.bad_request


@site.errorhandler(OverflowError)
@site.errorhandler(requests.codes.bad_request)
def bad_form(_: Exception) -> tuple[str, int]:
    """Explain that the data of a form makes no sense, which the buttons of the app never send."""
    text = "No hemos hecho ningún cambio. Vuelve al horario y prueba otra vez."
    return render_template(ERROR_PAGE, title="Algo ha fallado", text=text), requests.codes.bad_request


@site.get("/entrar")
def sign_in() -> str | Response:
    """Show the sign-in form, or the schedule to who is already signed in and does not want to add another account."""
    if "user" in g and "otra" not in request.args:
        return redirect(url_for(SCHEDULE))
    return render_template(SIGN_IN_PAGE)


@site.get("/info")
def info() -> str:
    """Explain what the app does and which data it stores."""
    return render_template("info.html", log_days=LOG_KEPT.days, session_unused=SESSION_UNUSED.days)


@site.post("/entrar")
def submit_sign_in() -> Response | tuple[str, int]:
    """Check the credentials with AimHarder and create or update the user."""
    # AimHarder has to check the same name that identifies the user here, or one could pass for another.
    username, password = request.form["username"].strip().lower(), request.form["password"]
    store, watcher = current_app.config["STORE"], current_app.config["WATCHER"]
    if not may_sign_in(username):
        LOGGER.warning("Too many sign-ins")
        record_access("limited", username)
        flash(TOO_MANY_SIGN_INS)
        return render_template(SIGN_IN_PAGE, username=username), requests.codes.too_many_requests
    try:
        with waiting_for_aimharder():
            AimHarder(username, password, recorder(store, username))
    except LoginError:
        LOGGER.warning("Sign-in rejected")
        record_access("rejected", username)
        LOGGER.debug(STACK_TRACE, exc_info=True)
        flash(WRONG_SIGN_IN)
        return render_template(SIGN_IN_PAGE, username=username), requests.codes.unauthorized
    user = store.user(username)
    if user and user["blocked"]:
        LOGGER.warning("User %s is blocked and tried to sign in", user["id"])
        record_access("blocked", username)
        flash(BLOCKED)
        return render_template(SIGN_IN_PAGE, username=username), requests.codes.forbidden
    user_id = store.save_user(username, password)
    if not user and username != store.admin:
        notify(store, store.admin, "Hay un usuario nuevo", "Entra en «Usuarios» para ver quién es.", "/admin/")
    record_access("entered", username)
    watcher.rejected.discard(user_id)
    # Their places in AimHarder are read now, instead of waiting for the next turn.
    watcher.check_soon([username])
    session.permanent = True
    tokens = dict(session.get(TOKENS, {}))
    if old_token := tokens.pop(username, None):
        store.close_session(old_token)
    session[TOKENS] = {**tokens, username: store.open_session(username, box_now())}
    use_account(username)
    if "user" in g and g.user["username"] == username:
        flash("AimHarder ha aceptado tu contraseña y la hemos guardado.")
        return redirect(url_for(PROFILE))
    return redirect(url_for(SCHEDULE))


def record_access(event: str, username: str, affected: str | None = None) -> None:
    """Record an access for the admin. It never fails, as it must not prevent anyone from signing in."""
    try:
        current_app.config["STORE"].log_access(box_now(), event, username, request.remote_addr or "", affected)
    except sqlite3.Error as error:
        LOGGER.warning("Could not record an access: %s", error)
        LOGGER.debug(STACK_TRACE, exc_info=True)


def may_sign_in(username: str) -> bool:
    """Tell whether an account, and the address it is used from, have not tried to sign in too many times."""
    config = current_app.config
    try:
        address = ip_address(request.remote_addr or "")
    except ValueError:
        address = None
    # Without the address of the person, everyone would share the limit of the proxy, so it does not count.
    if address and address.is_global:
        # Whoever has an IPv6 address has at least all those of its network.
        network = ip_network((address, 64 if address.version == 6 else 32), strict=False)
        if not config["SIGN_INS_BY_ADDRESS"].allow(str(network)):
            return False
    return config["SIGN_INS"].allow(username)


@contextmanager
def waiting_for_aimharder() -> Iterator[None]:
    """Hold one of the few places to call AimHarder from the website, raising Busy if there is none."""
    places = current_app.config["WAITING_FOR_AIMHARDER"]
    if not places.acquire(blocking=False):
        raise Busy
    try:
        yield
    finally:
        places.release()


@site.post("/cuenta")
def switch_account() -> Response:
    """Change to another account that is already open in this browser."""
    username = request.form["username"]
    if not signed_in_user(username):
        LOGGER.warning("User %s tried to change to an account that is not open", g.user["id"])
        abort(requests.codes.forbidden)
    use_account(username)
    return redirect(url_for(SCHEDULE))


@site.post("/salir")
def sign_out() -> Response:
    """Close the session of the current account on this website."""
    return close_account()


@site.get("/acerca-de")
def about() -> str:
    """Show the version and who made the app."""
    return render_template("about.html", version=VERSION)


@site.get("/perfil")
def profile() -> str:
    """Show the user's own data."""
    return render_template("profile.html", max_name_length=MAX_NAME_LENGTH)


@site.post("/perfil")
def save_profile() -> Response:
    """Change the user's name in Prímer. AimHarder is not told."""
    current_app.config["STORE"].rename_user(g.user["id"], request.form["name"].strip()[:MAX_NAME_LENGTH])
    flash("Hemos guardado tu nombre.")
    return redirect(url_for(PROFILE))


@site.post("/perfil/sesiones")
def close_other_sessions() -> Response:
    """Close the sessions of the current account in the other devices, for example if one has been lost."""
    username = g.user["username"]
    current_app.config["STORE"].close_other_sessions(username, session[TOKENS][username])
    flash("Hemos cerrado tus otras sesiones. Solo queda abierta esta.")
    return redirect(url_for(PROFILE))


@site.get("/recibir-avisos")
def worker() -> Response:
    """Return the script that shows the notices. It is not with the static files because the proxies keep those."""
    return current_app.send_static_file("worker.js")


@site.post("/dispositivo")
def save_device() -> tuple[str, int]:
    """Send the notices of the current account to this device, and a first one if the user has just turned them on."""
    store, username = current_app.config["STORE"], g.user["username"]
    device = [request.form[field] for field in ("endpoint", "p256dh", "auth")]
    if not is_device(*device):
        LOGGER.warning("User %s sent a device that is not valid", g.user["id"])
        abort(requests.codes.bad_request)
    if not current_app.config["ACTIVATIONS"].allow(username):
        abort(requests.codes.too_many_requests)
    token = session[TOKENS][username]
    store.save_device(username, token, *device)
    if "first" in request.form:
        text = "Te avisaremos aquí de tus clases."
        store.add_notice(username, box_now(), "Avisos activados", text, url_for(PROFILE), only=token)
    return "", requests.codes.no_content


@site.post("/dispositivo/quitar")
def remove_device() -> tuple[str, int]:
    """Stop sending the notices of the current account to this device."""
    current_app.config["STORE"].remove_device(token_hash(session[TOKENS][g.user["username"]]))
    return "", requests.codes.no_content


@site.post("/perfil/borrar")
def delete_account() -> Response:
    """Delete the user's own account, with their stored password and requests."""
    current_app.config["STORE"].delete_user(g.user["id"])
    answer = close_account()
    flash(f"Hemos borrado la cuenta {g.user['username']} y sus datos.")
    return answer


@site.get("/")
def schedule() -> str:
    """Show the classes of the chosen day and how the requests of every day are going."""
    now = box_now()
    days = schedule_days(now)
    day = next((d for d in days if d.isoformat() == request.args.get("dia")), days[0])
    classes, updated_at = upcoming_classes(day)
    if not updated_at:
        # Reading it may have failed, and the next turn may be hours away.
        current_app.config["WATCHER"].check_if_missing(g.user["username"])
    class_types = sorted({c["className"] for d in days for c in upcoming_classes(d)[0]})
    # A chosen type that is no longer in the schedule could not be unselected, so it is ignored.
    chosen_types = set(class_types) & set(session.get(CLASS_TYPES, []))
    asked = classes_of(g.user["id"], now)
    return render_template(
        "schedule.html",
        days=days,
        day=day,
        classes=[c for c in classes if not chosen_types or c["className"] in chosen_types],
        class_types=class_types,
        chosen_types=chosen_types,
        updated_at=updated_at,
        day_statuses=day_statuses(asked),
        asked_by_class={(r["class_id"], r["starts_at"]): r for r in asked},
        opens_before=OPENS_BEFORE,
        state=shown_state(asked, now),
        now=now,
    )


@site.get("/mis-clases")
def my_classes() -> str:
    """Show the classes that the user has asked for and have not started."""
    now = box_now()
    asked = classes_of(g.user["id"], now)
    missing = missing_days(current_app.config["STORE"], g.user, schedule_days(now), asked, now)
    return render_template(
        "my_classes.html",
        asked=sorted(asked + missing, key=lambda r: r["starts_at"]),
        opens_before=OPENS_BEFORE,
        state=shown_state(asked, now),
        now=now,
    )


@site.get("/clases-fijas")
def fixed_classes() -> str:
    """Show the classes of a normal week, to choose those that are booked every week."""
    now = box_now()
    weekday_shown = request.args.get("dia", type=int)
    if weekday_shown not in range(len(WEEKDAYS)):
        weekday_shown = now.weekday()
    asked, fixed = classes_of(g.user["id"], now), current_app.config["STORE"].fixed_classes(g.user["id"])
    typical = {n: typical_classes(current_app.config["STORE"], g.user, dates_of(n, now)) for n in range(7)}
    if not any(typical.values()):
        # Reading it may have failed, and the next turn may be hours away.
        current_app.config["WATCHER"].check_if_missing(g.user["username"])
    class_types = sorted({c["className"] for classes in typical.values() for c in classes})
    chosen_types = set(class_types) & set(session.get(CLASS_TYPES, []))
    classes = [c for c in typical[weekday_shown] if not chosen_types or c["className"] in chosen_types]
    listed = {c["slot"] for c in typical[weekday_shown]}
    # Those that the box has removed are still shown, or they could not be dropped.
    classes += [{"slot": slot} for slot in fixed if slot.weekday == weekday_shown and slot not in listed]
    return render_template(
        "fixed_classes.html",
        weekdays=WEEKDAYS,
        day=weekday_shown,
        classes=sorted(classes, key=lambda c: c["slot"]),
        class_types=class_types,
        chosen_types=chosen_types,
        fixed=fixed,
        next_dates=next_dates(asked),
        state=shown_state(asked, now),
    )


@site.post("/clases-fijas")
def fix_class() -> Response:
    """Want a class every week. It has to be one of the typical week."""
    store, slot, now = current_app.config["STORE"], form_slot(), box_now()
    fixed = store.fixed_classes(g.user["id"])
    if slot not in {c["slot"] for c in typical_classes(store, g.user, dates_of(slot.weekday, now))}:
        flash("Esa clase ya no está en el horario. Elige otra.")
    elif slot not in fixed and len(fixed) >= MAX_FIXED:
        flash(TOO_MANY_FIXED)
    else:
        # Undoing it would also drop what the user had asked for before.
        can_undo = all(r["status"] in ALREADY_BOOKED for r in requests_of(slot, now))
        store.fix_class(g.user["id"], slot)
        plan_fixed(store, g.user, schedule_days(now), now)
        address = url_for("site.unfix_class") if can_undo else ""
        tell(f"{slot.class_name} fijada {every(slot.weekday)}.", address, **asdict(slot))
    # It may be undoing what was done from another page.
    return go_back() if "every_week" in request.form else redirect(url_for(FIXED_CLASSES, dia=slot.weekday))


@site.post("/clases-fijas/quitar")
def unfix_class() -> Response:
    """Stop wanting a class every week."""
    slot = form_slot()
    stop_fixing(slot, url_for(FIX_CLASS))
    return redirect(url_for(FIXED_CLASSES, dia=slot.weekday))


def form_slot() -> Slot:
    """Return the class of the typical week that a form names."""
    try:
        return Slot(int(request.form["weekday"]), request.form["hour"], request.form["class_name"])
    except ValueError:
        LOGGER.warning("User %s chose a fixed class with impossible data", g.user["id"])
        LOGGER.debug(STACK_TRACE, exc_info=True)
        abort(requests.codes.bad_request)


def requests_of(slot: Slot, now: datetime) -> list[dict]:
    """Return the user's next classes of a slot."""
    return [r for r in classes_of(g.user["id"], now) if Slot.of(r["class_name"], r["starts_at"]) == slot]


def stop_fixing(slot: Slot, undo_address: str, **undo_fields: object) -> None:
    """Drop a fixed class and its requests, telling which places the user still has."""
    now, store = box_now(), current_app.config["STORE"]
    before = requests_of(slot, now)
    store.unfix_class(g.user["id"], slot, now)
    kept = [r["starts_at"] for r in requests_of(slot, now)]
    if kept:
        dates = " y ".join(f"{day:%d/%m}" for day in kept)
        flash(f"Ya no es una clase fija, pero no hemos cancelado la del {dates}. Si no vas a ir, cancélala.")
        return
    # Fixing it again asks for every date not open yet. It only undoes this if those are the ones that there were.
    days = schedule_days(now)
    again = {starts_at for _, _, starts_at in unopened(store, g.user, {slot}, days, now)}
    can_undo = again == {r["starts_at"] for r in before if r["status"] == PENDING} and len(again) == len(before)
    address = undo_address if can_undo else ""
    tell(f"{slot.class_name} ya no es fija.", address, **asdict(slot), **undo_fields)


def next_dates(asked: list[dict]) -> dict[Slot, datetime]:
    """Return when is the next class of each slot, leaving out those that could not be booked."""
    # The first one of each slot stays, so it goes at the end.
    return {
        Slot.of(r["class_name"], r["starts_at"]): r["starts_at"] for r in reversed(asked) if r["status"] != FAILED
    }


def schedule_days(now: datetime) -> list[date]:
    """Return the days that the website shows."""
    return [now.date() + timedelta(days=n) for n in range(DAYS_AHEAD)]


def dates_of(weekday_wanted: int, now: datetime) -> list[date]:
    """Return the next dates of a weekday."""
    return [day for day in schedule_days(now) if day.weekday() == weekday_wanted]


@site.get("/cambios")
def changes() -> str:
    """Return the state that the pages would show now, so that they know whether they are out of date."""
    now = box_now()
    return shown_state(classes_of(g.user["id"], now), now)


@site.post("/filtro")
def filter_class_types() -> Response:
    """Show only the chosen types, or all if there are none. They are remembered with the session."""
    session[CLASS_TYPES] = request.form.getlist("class_type")
    page = FIXED_CLASSES if "fixed" in request.form else SCHEDULE
    return redirect(url_for(page, dia=request.form["day"]))


@site.post("/reservas")
def add_request() -> Response:
    """Ask for a class, taking its name and time from the schedule and not from the form."""
    try:
        day, class_id = date.fromisoformat(request.form["day"]), int(request.form["class_id"])
    except ValueError:
        LOGGER.warning("User %s asked for a class with impossible data", g.user["id"])
        LOGGER.debug(STACK_TRACE, exc_info=True)
        abort(requests.codes.bad_request)
    classes, _ = upcoming_classes(day)
    chosen = next((c for c in classes if c["id"] == class_id), None)
    store = current_app.config["STORE"]
    if chosen and may_ask(chosen):
        now = box_now()
        store.add_request(g.user["id"], class_id, chosen["className"], chosen["starts_at"], now)
        if chosen["starts_at"] - OPENS_BEFORE > now:
            tell_programmed(chosen)
    elif not chosen:
        flash("Esa clase ya no está disponible. Elige otra en el horario.")
    return go_back()


def tell_programmed(chosen: dict) -> None:
    """Tell that a class will be booked, with the button to undo it. If it opens at once, its box shows how it goes."""
    asked = current_app.config["STORE"].user_requests(g.user["id"], since=box_now())
    request_id = next(r["id"] for r in asked if (r["class_id"], r["starts_at"]) == (chosen["id"], chosen["starts_at"]))
    address = url_for("site.remove_request", request_id=request_id, dia=request.values.get("dia"))
    tell(f"{chosen['className']} programada.", address)


def may_ask(chosen: dict) -> bool:
    """Tell whether the user may ask for another class, explaining why if not. Each one causes calls to AimHarder."""
    asked = current_app.config["STORE"].user_requests(g.user["id"], since=box_now())
    # A class that is asked for again does not count twice.
    wanted = {(r["class_id"], r["starts_at"]) for r in asked if r["status"] == PENDING}
    if len(wanted - {(chosen["id"], chosen["starts_at"])}) >= MAX_PENDING:
        flash(TOO_MANY_PENDING)
        return False
    if not current_app.config["ASKS"].allow(g.user["username"]):
        flash(TOO_MANY_ASKS)
        return False
    return True


@site.get("/reservas/<int:request_id>/quitar")
def confirm_remove(request_id: int) -> str | Response:
    """Ask whether to drop only this day of a fixed class or all of them."""
    item = next((r for r in classes_of(g.user["id"], box_now()) if r["id"] == request_id), None)
    if not item or not item["fixed"] or item["status"] not in (PENDING, FAILED):
        return go_back()
    return render_template("remove.html", item=item)


@site.post("/reservas/<int:request_id>/quitar")
def remove_request(request_id: int) -> Response:
    """Drop a request that has no place in AimHarder or, if it is of a fixed class, those of every week."""
    item = next((r for r in classes_of(g.user["id"], box_now()) if r["id"] == request_id), None)
    if item and "every_week" in request.form:
        address = url_for(FIX_CLASS, dia=request.values.get("dia"))
        stop_fixing(Slot.of(item["class_name"], item["starts_at"]), address, every_week=1)
        return go_back()
    if item and item["status"] in ALREADY_BOOKED:
        # It has opened since the page was shown.
        flash(ALREADY_BOOKED[item["status"]])
        return go_back()
    current_app.config["STORE"].remove_request(g.user["id"], request_id)
    if item:
        tell_removed(item)
    return go_back()


def tell_removed(item: dict) -> None:
    """Tell that a class will not be booked, with the button to ask for it again."""
    # Asking again for one that has failed, or that waits for a penalty to end, would try it now.
    can_undo = item["status"] == PENDING and not item["retry_at"]
    address = url_for("site.add_request", dia=request.values.get("dia")) if can_undo else ""
    day = item["starts_at"].date().isoformat()
    tell(f"{item['class_name']} quitada.", address, day=day, class_id=item["class_id"])


@site.post("/avisos")
def dismiss_failures() -> Response:
    """Stop telling about the classes that the user has just read, and not about later ones."""
    current_app.config["STORE"].mark_seen(g.user["id"], request.form.getlist("request_id", type=int))
    return redirect(url_for(SCHEDULE))


@site.get("/reservas/<int:request_id>/cancelar")
def confirm_cancel(request_id: int) -> str | Response:
    """Ask before giving up a place."""
    place = own_place(request_id)
    return ask_to_cancel(place) if place else no_place()


@site.post("/reservas/<int:request_id>/cancelar")
def cancel_place(request_id: int) -> str | Response:
    """Give up a place in AimHarder. If the user would lose the credit, ask again first."""
    place = own_place(request_id)
    if not place:
        return no_place()
    if not current_app.config["CANCELS"].allow(g.user["username"]):
        flash(TOO_MANY_CANCELS)
        return go_back()
    store, watcher = current_app.config["STORE"], current_app.config["WATCHER"]
    store.record_cancel(g.user["id"], place["class_id"], place["starts_at"], box_now())
    try:
        with waiting_for_aimharder():
            answer, gone, others = give_up(place, "accept_loss" in request.form)
    except LoginError:
        LOGGER.warning("User %s could not cancel: their password was rejected", g.user["id"])
        LOGGER.debug(STACK_TRACE, exc_info=True)
        flash(CANNOT_SIGN_IN)
        return go_back()
    if answer is None:
        # The user wanted to leave it, so it must not stay as a lost place that can be asked for again.
        store.delete_cancelled(g.user["id"], request_id)
        watcher.check_soon([g.user["username"]])
        flash(ALREADY_GONE)
        if others:
            flash(STILL_YOURS.format(" y ".join(others)))
        return go_back()
    if answer.get("cancelState") == TOO_LATE:
        return ask_to_cancel(place, quote(answer.get("limitMssg")) or LATE[place["status"]])
    # The watcher may have read the place just before, so it has to look again.
    watcher.check_soon([g.user["username"]])
    message = quote(answer.get("errorMssg"))
    if gone:
        store.delete_cancelled(g.user["id"], request_id)
        flash("Hemos cancelado tu clase en AimHarder.")
    elif gone is None and not message:
        flash(NOT_CONFIRMED)
    else:
        flash(message or NOT_CANCELLED[place["status"]])
    return go_back()


def give_up(place: dict, accept_loss: bool) -> tuple[dict | None, bool | None, list[str]]:
    """Cancel a place and return what AimHarder answers and whether the place is gone, or None if it is not known.

    If there was nothing to cancel there is no answer, and the other classes of that day are returned too.
    """
    client = open_session(current_app.config["STORE"], g.user["username"], g.user["password"])
    # The place may have changed since it was read, and AimHarder needs its own number of the booking.
    day = place["starts_at"].date()
    classes = client.classes(day)
    item = next((c for c in classes if c["id"] == place["class_id"]), None)
    note(current_app.config["STORE"], g.user["username"], FROM_AIMHARDER, "class before cancelling", item)
    booking_id = item and item.get("idres")
    if item is None or (booking_id is None and has_place(item)):
        # It is more likely a failed answer than a lost place.
        raise ConnectionError("AimHarder no ha enseñado la clase o el número de la reserva")
    LOGGER.info("Request %s: bookState %s before cancelling", place["id"], item["bookState"])
    # With a booking number it is always tried, whatever the status says.
    if booking_id is not None:
        answer = send_cancellation(client, booking_id, accept_loss)
        LOGGER.info("Request %s: cancelState %s", place["id"], answer.get("cancelState"))
        return answer, answer.get("cancelState") != TOO_LATE and is_gone(client, place), []
    kept = [(start_time(c, day), c["className"]) for c in classes if has_place(c)]
    return None, True, [f"{name} a las {starts_at:%H:%M}" for starts_at, name in sorted(kept) if starts_at > box_now()]


def send_cancellation(client: AimHarder, booking_id: int, accept_loss: bool) -> dict:
    """Cancel a booking and return the answer, which is empty if it is lost: it may have been cancelled or not."""
    try:
        return client.cancel(booking_id, accept_loss=accept_loss)
    except NO_ANSWER as error:
        LOGGER.warning("The answer to a cancellation was lost: %s", type(error).__name__)
        LOGGER.debug(STACK_TRACE, exc_info=True)
        return {}


def is_gone(client: AimHarder, place: dict) -> bool | None:
    """Look in AimHarder whether a place is really gone, or return None if it cannot be known."""
    gone = None
    for attempt in range(CONFIRM_ATTEMPTS):
        if attempt:
            time.sleep(CONFIRM_SECONDS)
        try:
            classes = client.classes(place["starts_at"].date())
        except NO_ANSWER as error:
            LOGGER.warning("Could not confirm a cancellation: %s", type(error).__name__)
            LOGGER.debug(STACK_TRACE, exc_info=True)
            return None
        item = next((c for c in classes if c["id"] == place["class_id"]), None)
        note(current_app.config["STORE"], g.user["username"], FROM_AIMHARDER, "class after cancelling", item)
        gone = None if item is None else not has_place(item)
        if gone:
            break
    LOGGER.info("Request %s: gone after cancelling: %s", place["id"], gone)
    return gone


@panel.get("/")
def users() -> str:
    """Show every user with their last visit and the classes they have asked for."""
    store, now = current_app.config["STORE"], box_now()
    people = [
        {
            **user,
            "last_seen": user["last_seen"] and datetime.fromisoformat(user["last_seen"]),
            "asked": classes_of(user["id"], now),
        }
        for user in store.users()
    ]
    return render_template(
        "users.html",
        people=people,
        admin=store.admin,
        rejected=current_app.config["WATCHER"].rejected,
        opens_before=OPENS_BEFORE,
        now=now,
    )


@panel.get("/registro")
def log() -> str:
    """Show the latest attempts to book, to read the schedule or to sign in."""
    store = current_app.config["STORE"]
    part = request.args.get("ver")
    if part == "horario":
        entries = store.log(bookings=False)
    elif part == "accesos":
        entries = store.accesses()
    else:
        part, entries = "reservas", store.log(bookings=True)
    return render_template(
        "log.html",
        part=part,
        entries=entries,
        days=LOG_KEPT.days,
        shown=LOG_SHOWN,
    )


def chosen_user() -> dict:
    """Return the user of a button. It is not chosen by id, as an old page could show one that now is of another."""
    user = current_app.config["STORE"].user(request.form["username"])
    if not user or user["username"] == g.user["username"]:
        abort(requests.codes.bad_request)
    return dict(user)


@panel.post("/usuarios/bloquear")
def block_user() -> Response:
    """Keep a user out and stop booking for them."""
    user = chosen_user()
    current_app.config["STORE"].set_blocked(user["id"], True)
    record_access("user_blocked", g.user["username"], user["username"])
    tell(f"Has bloqueado a {user['username']}. Hemos cerrado sus sesiones y Prímer no reservará sus clases.")
    return redirect(url_for(USERS))


@panel.post("/usuarios/desbloquear")
def unblock_user() -> Response:
    """Let a blocked user in again."""
    user = chosen_user()
    current_app.config["STORE"].set_blocked(user["id"], False)
    record_access("user_unblocked", g.user["username"], user["username"])
    tell(f"Has desbloqueado a {user['username']}. Ya puede volver a entrar.")
    return redirect(url_for(USERS))


@panel.post("/usuarios/borrar")
def delete_user() -> Response:
    """Delete a user with their stored password and requests."""
    user = chosen_user()
    current_app.config["STORE"].delete_user(user["id"])
    # Nothing is kept about them, so it does not say who they were.
    record_access("user_deleted", g.user["username"])
    tell(f"Has borrado la cuenta {user['username']} y sus datos.")
    return redirect(url_for(USERS))


site.register_blueprint(panel)


def go_back() -> Response:
    """Return to the page of the button: the schedule sends the day that it was showing."""
    day = request.values.get("dia")
    return redirect(url_for(SCHEDULE, dia=day) if day else url_for(MY_CLASSES))


def classes_of(user_id: int, now: datetime) -> list[dict]:
    """Return the upcoming classes of a user, telling which ones are fixed and which are being booked right now."""
    store = current_app.config["STORE"]
    fixed = store.fixed_classes(user_id)
    return [
        {
            **r,
            "fixed": Slot.of(r["class_name"], r["starts_at"]) in fixed,
            "trying": r["status"] == PENDING and now >= (r["retry_at"] or r["starts_at"] - OPENS_BEFORE),
        }
        for r in store.user_requests(user_id, since=now)
    ]


def failures_title(reasons: set[str]) -> str:
    """Return how the notice of the classes without a place starts, from the reasons of all of them."""
    if len(reasons) == 1 and reasons <= LOST_TITLES.keys():
        return LOST_TITLES[min(reasons)]
    # Some of them had a place, so it would not be true that they could not be booked.
    return "No tienes plaza en" if reasons & {*LOST_TITLES, CHANGED} else "No hemos podido reservar"


def own_place(request_id: int) -> dict | None:
    """Return a class in which the user has a place or is waiting for one, or None if it is not one of those."""
    asked = classes_of(g.user["id"], box_now())
    return next((r for r in asked if r["id"] == request_id and r["status"] in (BOOKED, WAITLISTED)), None)


def no_place() -> Response:
    """Explain that there is nothing to cancel."""
    flash("No hay nada que cancelar: ya no tienes plaza en esa clase.")
    return go_back()


def ask_to_cancel(place: dict, warning: str = "") -> str:
    """Show the page that confirms the cancellation. With a warning, the user accepts it by confirming."""
    return render_template("cancel.html", item=place, warning=warning, opens_before=OPENS_BEFORE, now=box_now())


def shown_state(asked: list[dict], now: datetime) -> str:
    """Sum up the user's classes, when the schedule was read and which classes are open, to notice any change."""
    # Classes open in order, so it is enough to look at the day in which the last one has opened.
    open_until = now + OPENS_BEFORE
    classes, updated_at = upcoming_classes(open_until.date())
    opened = [c["id"] for c in classes if c["starts_at"] <= open_until]
    return hashlib.sha256(repr((g.user["id"], asked, updated_at, opened)).encode()).hexdigest()[:16]


def day_statuses(asked: list[dict]) -> dict[date, str]:
    """Return the status that most needs attention on each day with requests."""
    # The last one of each day stays, so the most important ones go at the end.
    by_priority = sorted(asked, key=lambda r: STATUS_PRIORITY.index(r["status"]), reverse=True)
    return {r["starts_at"].date(): r["status"] for r in by_priority}


def upcoming_classes(day: date) -> tuple[list[dict], datetime | None]:
    """Return the classes of a day that the user sees and have not started, with their start, and when it was read."""
    classes, updated_at = current_app.config["STORE"].schedule(g.user["username"], day) or ([], None)
    timed = [{**c, "starts_at": start_time(c, day)} for c in classes if c["cancelledId"] is None]
    return [c for c in timed if c["starts_at"] > box_now()], updated_at


def run_or_exit(task: Callable[[], None]) -> None:
    """Run a task that never ends. If it does, close the app, because Docker starts it again and nobody else would."""
    try:
        task()
    except Exception as error:
        LOGGER.critical("The app has to start again: %s", error, exc_info=True)
    os._exit(1)


def main() -> None:
    """Start the booker and the website."""
    logging.basicConfig(level=os.environ.get("PRIMER_LOG", "INFO"))
    # Its debug messages include the URL with the AimHarder session token.
    logging.getLogger("urllib3").setLevel(logging.INFO)
    key = os.environ["PRIMER_KEY"]
    store = Store(os.environ.get("PRIMER_DB", "primer.db"), key, os.environ["PRIMER_ADMIN"])
    watcher = Watcher(store)
    for task in (watcher.run, Booker(store, watcher.check_soon).run, Sender(store).run):
        Thread(target=run_or_exit, args=(task,), daemon=True).start()
    # The cookie keys are derived from the encryption keys, so there is only one secret to set up.
    cookie_key, *old_keys = [hashlib.sha256(b"cookies" + one.encode()).hexdigest() for one in key.split(",")]
    waitress.serve(
        create_app(store, watcher, cookie_key, old_keys),
        port=PORT,
        # The server does not say which program it is.
        ident=None,
        threads=THREADS,
        max_request_body_size=MAX_BODY_BYTES,
        # The last address is the one that the proxy has seen. The previous ones are written by anyone.
        trusted_proxy="*",
        trusted_proxy_count=1,
        trusted_proxy_headers={"x-forwarded-for"},
    )


if __name__ == "__main__":
    main()
