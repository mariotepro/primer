"""Website to choose the classes that will be booked when they open."""

import hashlib
import logging
import os
import zlib
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path
from threading import Thread

import requests
import waitress
from flask import (
    Blueprint,
    Flask,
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
from flask_wtf import CSRFProtect
from flask_wtf.csrf import CSRFError
from werkzeug.wrappers import Response

from aimharder import CANCELLED, TOO_LATE, AimHarder, LoginError, SessionExpired, quote, start_time
from booker import OPENS_BEFORE, Booker, box_now, recorder
from booker import sign_in as open_session
from store import BOOKED, FAILED, LOG_KEPT, LOG_SHOWN, PENDING, WAITLISTED, Store
from watcher import CHANGED, DAYS_AHEAD, LOST, LOST_WAITING, Watcher, place_status

WEEKDAYS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
# A test checks that compose.yaml installs this same version.
VERSION = "1.17"
PORT = 8000
STATIC_FOLDER = Path(__file__).parent / "static"
MAX_NAME_LENGTH = 40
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

# When a day has several requests, its dot shows the first of these.
STATUS_PRIORITY = (FAILED, PENDING, WAITLISTED, BOOKED)

USERNAME = "username"
ACCOUNTS = "accounts"
CLASS_TYPES = "class_types"
SCHEDULE = "site.schedule"
MY_CLASSES = "site.my_classes"
SIGN_IN = "site.sign_in"
SIGN_IN_PAGE = "sign_in.html"
ERROR_PAGE = "error.html"
PUBLIC = (SIGN_IN, "site.submit_sign_in", "site.info")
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
BLOCKED = "Tu cuenta está bloqueada y no puedes entrar. Habla con el administrador."
WRONG_SIGN_IN = "El correo o la contraseña no son correctos. Revísalos y vuelve a probar."
UNUSABLE_PASSWORD = "No podemos usar tu contraseña guardada. Cierra la sesión y vuelve a entrar."
# Titles of the notice when all its classes were lost for the same reason.
LOST_TITLES = {LOST: "Has perdido tu plaza en", LOST_WAITING: "Has perdido tu sitio en la lista de espera de"}

LOGGER = logging.getLogger(__name__)
STACK_TRACE = "Stack trace"

site = Blueprint("site", __name__)
# It is nested in the site, so the checks of require_user also apply to it.
panel = Blueprint("panel", __name__, url_prefix="/admin")


def create_app(store: Store, watcher: Watcher, secret_key: str) -> Flask:
    """Build the website on top of the given store, which the watcher keeps up to date."""
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=secret_key,
        # With Strict, following a link from another website looked like a visitor and closed the session.
        # Changes are still safe: they are only made by POST and with a form token.
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=True,
        PERMANENT_SESSION_LIFETIME=timedelta(days=365),
        # The pages ask for changes all the time, and an answer on its way would bring back the cookie from before
        # choosing another filter or account.
        SESSION_REFRESH_EACH_REQUEST=False,
        # The form tokens last as long as the session, so a page left open keeps working.
        WTF_CSRF_TIME_LIMIT=None,
        STORE=store,
        WATCHER=watcher,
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

    app.register_blueprint(site)
    return app


@site.app_template_filter("weekday")
def weekday(moment: date) -> str:
    """Return the Spanish name of the weekday."""
    return WEEKDAYS[moment.weekday()]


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


@site.before_request
def require_user() -> Response | None:
    """Send to the sign-in page who has not signed in, is blocked or has a stored password that no longer works."""
    store = current_app.config["STORE"]
    user = store.user(session.get(USERNAME, ""))
    if user and not user["blocked"] and user["id"] not in current_app.config["WATCHER"].rejected:
        now = box_now()
        if not user["last_seen"] or now - datetime.fromisoformat(user["last_seen"]) >= VISIT_INTERVAL:
            store.record_visit(user["id"], now)
        g.user = user
        g.is_admin = user["username"] == store.admin
        g.accounts = [account for name in open_accounts() if (account := store.user(name))]
        return None
    if request.endpoint in PUBLIC:
        return None
    answer = close_account()
    if user:
        reason = BLOCKED if user["blocked"] else "AimHarder ya no acepta tu contraseña guardada. Entra con la nueva."
        # There may be several accounts open, so it has to say which one.
        flash(f"{user['username']}: {reason}")
    return answer


def open_accounts() -> list[str]:
    """Return the usernames with an open session in this browser, including the current one."""
    # The sessions from before there could be several accounts only have the current one.
    return session.get(ACCOUNTS) or ([session[USERNAME]] if USERNAME in session else [])


def use_account(username: str) -> None:
    """Make an account the current one, keeping the others open."""
    accounts = open_accounts()
    session[ACCOUNTS] = accounts if username in accounts else [*accounts, username]
    session[USERNAME] = username
    # The forms of other tabs still show the previous account, so they must not act on this one.
    session.pop("csrf_token", None)


def close_account() -> Response:
    """Close the session of the current account and go on with another one, if there is any."""
    others = [name for name in open_accounts() if name != session.get(USERNAME)]
    if not others:
        session.clear()
        return redirect(url_for(SIGN_IN))
    session[ACCOUNTS] = others
    use_account(others[-1])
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


@site.errorhandler(CSRFError)
def old_page(error: CSRFError) -> tuple[str, int]:
    """Explain that the form belongs to another session or account."""
    LOGGER.warning("Form rejected: %s", error.description)
    text = "Has cambiado de cuenta o de sesión desde que abriste esta página, así que no hemos hecho ningún cambio."
    return render_template(ERROR_PAGE, title="Vuelve a intentarlo", text=text), requests.codes.bad_request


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
    return render_template("info.html", log_days=LOG_KEPT.days)


@site.post("/entrar")
def submit_sign_in() -> Response | tuple[str, int]:
    """Check the credentials with AimHarder and create or update the user."""
    # AimHarder has to check the same name that identifies the user here, or one could pass for another.
    username, password = request.form["username"].strip().lower(), request.form["password"]
    store, watcher = current_app.config["STORE"], current_app.config["WATCHER"]
    try:
        AimHarder(username, password, recorder(store, username))
    except LoginError:
        LOGGER.warning("Sign-in rejected")
        LOGGER.debug(STACK_TRACE, exc_info=True)
        flash(WRONG_SIGN_IN)
        return render_template(SIGN_IN_PAGE, username=username), requests.codes.unauthorized
    user = store.user(username)
    if user and user["blocked"]:
        LOGGER.warning("User %s is blocked and tried to sign in", user["id"])
        flash(BLOCKED)
        return render_template(SIGN_IN_PAGE, username=username), requests.codes.forbidden
    user_id = store.save_user(username, password)
    watcher.rejected.discard(user_id)
    # Their places in AimHarder are read now, instead of waiting for the next turn.
    watcher.wake.set()
    session.permanent = True
    use_account(username)
    return redirect(url_for(SCHEDULE))


@site.post("/cuenta")
def switch_account() -> Response:
    """Change to another account that is already open in this browser."""
    username = request.form["username"]
    if username not in open_accounts():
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
    return redirect(url_for("site.profile"))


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
    days = [now.date() + timedelta(days=n) for n in range(DAYS_AHEAD)]
    day = next((d for d in days if d.isoformat() == request.args.get("dia")), days[0])
    classes, updated_at = upcoming_classes(day)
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
    return render_template(
        "my_classes.html", asked=asked, opens_before=OPENS_BEFORE, state=shown_state(asked, now), now=now
    )


@site.get("/cambios")
def changes() -> str:
    """Return the state that the pages would show now, so that they know whether they are out of date."""
    now = box_now()
    return shown_state(classes_of(g.user["id"], now), now)


@site.post("/filtro")
def filter_class_types() -> Response:
    """Show only the chosen types, or all if there are none. They are remembered with the session."""
    session[CLASS_TYPES] = request.form.getlist("class_type")
    return redirect(url_for(SCHEDULE, dia=request.form["day"]))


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
    if chosen:
        current_app.config["STORE"].add_request(g.user["id"], class_id, chosen["className"], chosen["starts_at"])
    else:
        flash("Esa clase ya no está disponible. Elige otra en el horario.")
    return go_back()


@site.post("/reservas/<int:request_id>/quitar")
def remove_request(request_id: int) -> Response:
    """Drop a request that has no place in AimHarder."""
    current_app.config["STORE"].remove_request(g.user["id"], request_id)
    return go_back()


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
    store, watcher = current_app.config["STORE"], current_app.config["WATCHER"]
    try:
        client = open_session(store, g.user["username"], g.user["password"])
    except LoginError:
        LOGGER.warning("User %s could not cancel: their password was rejected", g.user["id"])
        LOGGER.debug(STACK_TRACE, exc_info=True)
        flash(UNUSABLE_PASSWORD)
        return go_back()
    # The place may have changed since it was read, and AimHarder needs its own number of the booking.
    classes = client.classes(place["starts_at"].date())
    item = next((c for c in classes if c["id"] == place["class_id"] and place_status(c)), None)
    if not item:
        watcher.wake.set()
        return no_place()
    answer = client.cancel(item["idres"], accept_loss="accept_loss" in request.form)
    state = answer.get("cancelState")
    LOGGER.info("Request %s: cancelState %s", request_id, state)
    if state == TOO_LATE:
        return ask_to_cancel(place, quote(answer.get("limitMssg")) or LATE[place["status"]])
    if state == CANCELLED:
        store.delete_cancelled(g.user["id"], request_id)
        # The watcher may have read the place just before, so it has to look again.
        watcher.wake.set()
        flash("Hemos cancelado tu clase en AimHarder.")
    else:
        flash(quote(answer.get("errorMssg")) or NOT_CANCELLED[place["status"]])
    return go_back()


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
    """Show the latest attempts to book and to read the schedule."""
    store = current_app.config["STORE"]
    return render_template(
        "log.html",
        bookings=store.log(bookings=True),
        downloads=store.log(bookings=False),
        days=LOG_KEPT.days,
        shown=LOG_SHOWN,
    )


@panel.post("/usuarios/<int:user_id>/bloquear")
def block_user(user_id: int) -> Response:
    """Keep a user out and stop booking for them."""
    current_app.config["STORE"].set_blocked(user_id, True)
    return redirect(url_for(USERS))


@panel.post("/usuarios/<int:user_id>/desbloquear")
def unblock_user(user_id: int) -> Response:
    """Let a blocked user in again."""
    current_app.config["STORE"].set_blocked(user_id, False)
    return redirect(url_for(USERS))


@panel.post("/usuarios/<int:user_id>/borrar")
def delete_user(user_id: int) -> Response:
    """Delete a user with their stored password and requests."""
    current_app.config["STORE"].delete_user(user_id)
    return redirect(url_for(USERS))


site.register_blueprint(panel)


def go_back() -> Response:
    """Return to the page of the button: the schedule sends the day that it was showing."""
    day = request.values.get("dia")
    return redirect(url_for(SCHEDULE, dia=day) if day else url_for(MY_CLASSES))


def classes_of(user_id: int, now: datetime) -> list[dict]:
    """Return the upcoming classes of a user, telling which ones are being booked at this moment."""
    asked = current_app.config["STORE"].user_requests(user_id, since=now)
    return [
        {**r, "trying": r["status"] == PENDING and now >= (r["retry_at"] or r["starts_at"] - OPENS_BEFORE)}
        for r in asked
    ]


def failures_title(reasons: set[str]) -> str:
    """Return how the notice of the classes without a place starts, from the reasons of all of them."""
    if len(reasons) == 1 and reasons <= LOST_TITLES.keys():
        return LOST_TITLES[min(reasons)]
    # Some of them had a place, so it would not be true that they could not be booked.
    return "No tienes plaza en" if reasons & {LOST, LOST_WAITING, CHANGED} else "No hemos podido reservar"


def own_place(request_id: int) -> dict | None:
    """Return a class in which the user has a place or is waiting for one, or None if it is not one of those."""
    asked = current_app.config["STORE"].user_requests(g.user["id"], since=box_now())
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
    # The last day is the last one to be saved, so when it changes the others are ready.
    _, updated_at = current_app.config["STORE"].schedule(now.date() + timedelta(days=DAYS_AHEAD)) or ([], None)
    # Classes open in order, so it is enough to look at the day in which the last one has opened.
    open_until = now + OPENS_BEFORE
    opened = [c["id"] for c in upcoming_classes(open_until.date())[0] if c["starts_at"] <= open_until]
    return hashlib.sha256(repr((g.user["id"], asked, updated_at, opened)).encode()).hexdigest()[:16]


def day_statuses(asked: list[dict]) -> dict[date, str]:
    """Return the status that most needs attention on each day with requests."""
    # The last one of each day stays, so the most important ones go at the end.
    by_priority = sorted(asked, key=lambda r: STATUS_PRIORITY.index(r["status"]), reverse=True)
    return {r["starts_at"].date(): r["status"] for r in by_priority}


def upcoming_classes(day: date) -> tuple[list[dict], datetime | None]:
    """Return the stored classes of a day that have not started, with their start time, and when they were read."""
    classes, updated_at = current_app.config["STORE"].schedule(day) or ([], None)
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
    for task in (watcher.run, Booker(store, watcher.wake).run):
        Thread(target=run_or_exit, args=(task,), daemon=True).start()
    # The cookie key is derived from the encryption key, so there is only one secret to set up.
    cookie_key = hashlib.sha256(b"cookies" + key.encode()).hexdigest()
    waitress.serve(create_app(store, watcher, cookie_key), port=PORT)


if __name__ == "__main__":
    main()
