"""Website to choose the classes that will be booked when they open."""

import hashlib
import logging
import os
from datetime import date, datetime, timedelta
from threading import Thread

import requests
import waitress
from flask import Blueprint, Flask, current_app, flash, redirect, render_template, request, session, url_for
from flask_wtf import CSRFProtect
from werkzeug.wrappers import Response

from aimharder import AimHarder, LoginError, start_time
from booker import OPENS_BEFORE, Booker, box_now
from store import Store
from watcher import DAYS_AHEAD, Watcher

WEEKDAYS = ("lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo")
PORT = 8000

USER_ID = "user_id"
SCHEDULE = "site.schedule"
SIGN_IN = "site.sign_in"
SIGN_IN_PAGE = "sign_in.html"

LOGGER = logging.getLogger(__name__)
STACK_TRACE = "Stack trace"

site = Blueprint("site", __name__)


def create_app(store: Store, watcher: Watcher, secret_key: str) -> Flask:
    """Build the website on top of the given store, which the watcher keeps up to date."""
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=secret_key,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_SECURE=True,
        PERMANENT_SESSION_LIFETIME=timedelta(days=30),
        # The form tokens last as long as the session, so a page left open keeps working.
        WTF_CSRF_TIME_LIMIT=None,
        STORE=store,
        WATCHER=watcher,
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
    """Send to the sign-in page who has not signed in or has a stored password that no longer works."""
    if request.endpoint in (SIGN_IN, "site.submit_sign_in"):
        return None
    user_id = session.get(USER_ID)
    if user_id in current_app.config["WATCHER"].rejected:
        session.clear()
        flash("Tu contraseña guardada ya no sirve. Vuelve a entrar.")
        return redirect(url_for(SIGN_IN))
    return None if current_app.config["STORE"].user(user_id) else redirect(url_for(SIGN_IN))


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
        AimHarder(username, password)
    except LoginError as error:
        LOGGER.warning("Sign-in rejected")
        LOGGER.debug(STACK_TRACE, exc_info=True)
        flash(str(error))
        return render_template(SIGN_IN_PAGE, username=username), requests.codes.unauthorized
    store, watcher = current_app.config["STORE"], current_app.config["WATCHER"]
    user_id = store.save_user(username, password)
    watcher.rejected.discard(user_id)
    if store.schedule(box_now().date()) is None:
        # The first user does not have to wait for the next turn.
        watcher.wake.set()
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
    classes, updated_at = upcoming_classes(day)
    asked = current_app.config["STORE"].user_requests(session[USER_ID], since=now)
    return render_template(
        "schedule.html",
        days=days,
        day=day,
        classes=classes,
        updated_at=updated_at,
        asked=asked,
        asked_by_class={(r["class_id"], r["starts_at"]): r for r in asked},
        opens_before=OPENS_BEFORE,
        now=now,
    )


@site.post("/reservas")
def add_request() -> Response:
    """Ask for a class, taking its name and time from the schedule and not from the form."""
    day = date.fromisoformat(request.form["day"])
    class_id = int(request.form["class_id"])
    classes, _ = upcoming_classes(day)
    chosen = next((c for c in classes if c["id"] == class_id), None)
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


def upcoming_classes(day: date) -> tuple[list[dict], datetime | None]:
    """Return the stored classes of a day that have not started, with their start time, and when they were read."""
    classes, updated_at = current_app.config["STORE"].schedule(day) or ([], None)
    timed = [{**c, "starts_at": start_time(c, day)} for c in classes if c["cancelledId"] is None]
    return [c for c in timed if c["starts_at"] > box_now()], updated_at


def main() -> None:
    """Start the booker and the website."""
    logging.basicConfig(level=os.environ.get("PRIMER_LOG", "INFO"))
    # Its debug messages include the URL with the AimHarder session token.
    logging.getLogger("urllib3").setLevel(logging.INFO)
    key = os.environ["PRIMER_KEY"]
    store = Store(os.environ.get("PRIMER_DB", "primer.db"), key, os.environ["PRIMER_ADMIN"])
    watcher = Watcher(store)
    Thread(target=watcher.run, daemon=True).start()
    Thread(target=Booker(store, watcher.wake).run, daemon=True).start()
    # The cookie key is derived from the encryption key, so there is only one secret to set up.
    cookie_key = hashlib.sha256(b"cookies" + key.encode()).hexdigest()
    waitress.serve(create_app(store, watcher, cookie_key), port=PORT)


if __name__ == "__main__":
    main()
