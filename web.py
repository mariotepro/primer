"""Website to choose the classes that will be booked when they open."""

import hashlib
import logging
import os
from datetime import date, datetime, timedelta
from threading import Thread

import requests
import waitress
from cryptography.fernet import InvalidToken
from flask import Blueprint, Flask, current_app, flash, g, redirect, render_template, request, session, url_for
from flask_wtf import CSRFProtect
from werkzeug.wrappers import Response

from aimharder import AimHarder, LoginError, SessionExpired
from booker import OPENS_BEFORE, Booker, box_now
from store import Store

DAYS_AHEAD = 15
WEEKDAYS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
PORT = 8000

USER_ID = "user_id"
SCHEDULE = "site.schedule"
SIGN_IN = "site.sign_in"
SIGN_IN_PAGE = "sign_in.html"

LOGGER = logging.getLogger(__name__)
STACK_TRACE = "Stack trace"

site = Blueprint("site", __name__)


def create_app(store: Store, secret_key: str) -> Flask:
    """Build the website on top of the given store."""
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=secret_key,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_SECURE=True,
        PERMANENT_SESSION_LIFETIME=timedelta(days=30),
        # The form tokens last as long as the session, so a page left open keeps working.
        WTF_CSRF_TIME_LIMIT=None,
        STORE=store,
        # AimHarder sessions by user id, to avoid signing in on every page.
        CLIENTS={},
    )
    CSRFProtect(app)
    app.register_blueprint(site)
    return app


@site.app_template_filter("weekday")
def weekday(moment: date) -> str:
    """Return the Spanish name of the weekday."""
    return WEEKDAYS[moment.weekday()]


@site.before_request
def require_user() -> Response | None:
    """Send visitors who have not signed in to the sign-in page."""
    if request.endpoint in (SIGN_IN, "site.submit_sign_in"):
        return None
    g.user = current_app.config["STORE"].user(session.get(USER_ID))
    return None if g.user else redirect(url_for(SIGN_IN))


@site.errorhandler(LoginError)
@site.errorhandler(InvalidToken)
def ask_password_again(error: Exception) -> Response:
    """Sign out the user when their stored password no longer works."""
    LOGGER.warning("Stored password rejected: %s", type(error).__name__)
    LOGGER.debug(STACK_TRACE, exc_info=error)
    session.clear()
    flash("Tu contraseña guardada ya no sirve. Vuelve a entrar.")
    return redirect(url_for(SIGN_IN))


@site.errorhandler(requests.RequestException)
@site.errorhandler(ConnectionError)
def aimharder_down(error: Exception) -> tuple[str, int]:
    """Explain that AimHarder is not answering."""
    LOGGER.warning("AimHarder is not answering: %s", type(error).__name__)
    LOGGER.debug(STACK_TRACE, exc_info=error)
    return render_template("error.html"), requests.codes.bad_gateway


@site.get("/entrar")
def sign_in() -> str:
    """Show the sign-in form."""
    return render_template(SIGN_IN_PAGE)


@site.post("/entrar")
def submit_sign_in() -> Response | tuple[str, int]:
    """Check the credentials with AimHarder and create or update the user."""
    username, password = request.form["username"], request.form["password"]
    try:
        client = AimHarder(username, password)
    except LoginError as error:
        LOGGER.warning("Sign-in rejected")
        LOGGER.debug(STACK_TRACE, exc_info=True)
        flash(str(error))
        return render_template(SIGN_IN_PAGE, username=username), requests.codes.unauthorized
    user_id = current_app.config["STORE"].save_user(username, password)
    current_app.config["CLIENTS"][user_id] = client
    session.permanent = True
    session[USER_ID] = user_id
    return redirect(url_for(SCHEDULE))


@site.post("/salir")
def sign_out() -> Response:
    """Close the session on this website."""
    session.clear()
    return redirect(url_for(SIGN_IN))


@site.get("/")
def schedule() -> str:
    """Show the user's requests and the classes of the chosen day."""
    now = box_now()
    days = [now.date() + timedelta(days=n) for n in range(DAYS_AHEAD)]
    day = next((d for d in days if d.isoformat() == request.args.get("dia")), days[0])
    asked = current_app.config["STORE"].user_requests(session[USER_ID], since=now)
    return render_template(
        "schedule.html",
        days=days,
        day=day,
        classes=upcoming_classes(day),
        asked=asked,
        asked_by_class={(r["class_id"], r["starts_at"]): r for r in asked},
        opens_before=OPENS_BEFORE,
        now=now,
    )


@site.post("/reservas")
def add_request() -> Response:
    """Ask for a class, taking its name and time from AimHarder and not from the form."""
    day = date.fromisoformat(request.form["day"])
    class_id = int(request.form["class_id"])
    chosen = next((c for c in upcoming_classes(day) if c["id"] == class_id), None)
    if chosen:
        current_app.config["STORE"].add_request(session[USER_ID], class_id, chosen["className"], chosen["starts_at"])
    else:
        flash("Esa clase ya no está disponible.")
    return redirect(url_for(SCHEDULE, dia=day))


@site.post("/reservas/<int:request_id>/quitar")
def remove_request(request_id: int) -> Response:
    """Drop a request that has not been booked yet."""
    current_app.config["STORE"].remove_pending(session[USER_ID], request_id)
    return redirect(url_for(SCHEDULE, dia=request.form["day"]))


def upcoming_classes(day: date) -> list[dict]:
    """Return the classes of a day that have not started, adding their start time."""
    clients = current_app.config["CLIENTS"]
    user_id = session[USER_ID]
    try:
        classes = clients[user_id].classes(day)
    except (KeyError, SessionExpired):
        LOGGER.debug("Signing in again for user %s", user_id)
        password = current_app.config["STORE"].fernet.decrypt(g.user["password"]).decode()
        clients[user_id] = AimHarder(g.user["username"], password)
        classes = clients[user_id].classes(day)
    for item in classes:
        # timeid is the start time and the length in minutes, like 0730_60.
        item["starts_at"] = datetime.strptime(f"{day} {item['timeid'][:4]}", "%Y-%m-%d %H%M")
    return [c for c in classes if c["starts_at"] > box_now() and c["cancelledId"] is None]


def main() -> None:
    """Start the booker and the website."""
    logging.basicConfig(level=os.environ.get("PRIMER_LOG", "INFO"))
    # Its debug messages include the URL with the AimHarder session token.
    logging.getLogger("urllib3").setLevel(logging.INFO)
    key = os.environ["PRIMER_KEY"]
    store = Store(os.environ.get("PRIMER_DB", "primer.db"), key, os.environ["PRIMER_ADMIN"])
    Thread(target=Booker(store).run, daemon=True).start()
    # The cookie key is derived from the encryption key, so there is only one secret to set up.
    cookie_key = hashlib.sha256(b"cookies" + key.encode()).hexdigest()
    waitress.serve(create_app(store, cookie_key), port=PORT)


if __name__ == "__main__":
    main()
