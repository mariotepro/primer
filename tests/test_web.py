"""Tests of the website, with AimHarder mocked."""

import logging
import runpy
from datetime import date, datetime
from unittest.mock import patch

import pytest
import requests

from aimharder import LoginError
from conftest import ADMIN, box_class
from watcher import Watcher
from web import create_app

NOW = datetime(2027, 1, 4, 12, 0)
MONDAY = "2027-01-11"
STARTS = datetime(2027, 1, 11, 19, 0)
ANA = "ana@box.es"
OPEN_ID, WOD_ID, CANCELLED_ID = 1, 2, 3
HOME = "/"
SIGN_IN = "/entrar"
REQUESTS = "/reservas"


@pytest.fixture
def aimharder():
    """Mocked sign-in, with the clock stopped."""
    with patch("web.AimHarder") as client, patch("web.box_now", return_value=NOW):
        yield client


@pytest.fixture
def watcher(store):
    """Watcher that is not running, with the same stored classes today and on Monday."""
    classes = [
        box_class(OPEN_ID, "10", "OPEN"),
        box_class(WOD_ID, "19", "WOD"),
        box_class(CANCELLED_ID, "20", "CORE", cancelled_id=5),
    ]
    for day in (NOW.date(), date.fromisoformat(MONDAY)):
        store.save_schedule(day, classes, NOW)
    return Watcher(store)


@pytest.fixture
def app(store, watcher, aimharder):
    """Website on a database that only has the schedule."""
    website = create_app(store, watcher, "clave")
    website.config["WTF_CSRF_ENABLED"] = False
    return website


def browser(app, username=ANA):
    """Browser signed in to the website. It uses https because the cookie requires it."""
    client = app.test_client()
    client.environ_base["wsgi.url_scheme"] = "https"
    client.post(SIGN_IN, data={"username": username, "password": "buena"})
    return client


def ask(client, class_id=WOD_ID, day=MONDAY):
    """Ask for a class and return the page that follows."""
    return client.post(REQUESTS, data={"day": day, "class_id": class_id}, follow_redirects=True)


def test_sign_in_page_is_public(app):
    # Invoke method
    page = app.test_client().get(SIGN_IN)

    # Asserts
    assert page.status_code == 200


def test_visitors_are_sent_to_sign_in(app):
    # Invoke method
    answer = app.test_client().get(HOME)

    # Asserts
    assert answer.location == SIGN_IN


def test_wrong_password_does_not_create_the_user(app, store, aimharder):
    # Mock methods
    aimharder.side_effect = LoginError("Usuario o contraseña incorrectos")

    # Invoke method
    answer = app.test_client().post(SIGN_IN, data={"username": ANA, "password": "mala"})

    # Asserts
    assert answer.status_code == 401
    assert "Usuario o contraseña incorrectos" in answer.text
    assert store.user(1) is None


def test_forms_without_token_are_rejected(app, store):
    # Data
    client = browser(app)
    app.config["WTF_CSRF_ENABLED"] = True

    # Invoke method
    answer = client.post(REQUESTS, data={"day": MONDAY, "class_id": WOD_ID})

    # Asserts
    assert answer.status_code == 400
    assert store.user_requests(1, since=NOW) == []


def test_sign_out(app):
    # Data
    client = browser(app)

    # Invoke method
    client.post("/salir")

    # Asserts
    answer = client.get(HOME)
    assert answer.location == SIGN_IN


def test_asks_for_a_class(app, store):
    # Data
    client = browser(app)

    # Invoke method
    page = ask(client)

    # Asserts
    [request] = store.user_requests(1, since=NOW)
    assert (request["class_name"], request["starts_at"]) == ("WOD", STARTS)
    assert "Se reserva el viernes 08/01 a las 19:00" in page.text


@pytest.mark.parametrize(("class_id", "day"), [(OPEN_ID, "2027-01-04"), (CANCELLED_ID, MONDAY), (99, MONDAY)])
def test_unavailable_classes_cannot_be_asked_for(app, store, class_id, day):
    # Data
    client = browser(app)

    # Invoke method
    page = ask(client, class_id, day)

    # Asserts
    assert "Esa clase ya no está disponible" in page.text
    assert store.user_requests(1, since=NOW) == []


def test_users_only_see_and_remove_their_own_requests(app, store):
    # Data
    ana, luis = browser(app), browser(app, "luis@box.es")
    ask(ana)

    # Invoke method
    page = luis.get(HOME)
    luis.post(f"{REQUESTS}/1/quitar", data={"day": MONDAY})
    left_after_luis = store.user_requests(1, since=NOW)
    ana.post(f"{REQUESTS}/1/quitar", data={"day": MONDAY})
    left_after_ana = store.user_requests(1, since=NOW)

    # Asserts
    assert "Mis clases" not in page.text
    assert len(left_after_luis) == 1
    assert left_after_ana == []


@pytest.mark.parametrize(("status", "label"), [("booked", "Reservada"), ("waitlisted", "En lista de espera")])
def test_booked_classes_are_not_offered_again(app, store, status, label):
    # Data
    client = browser(app)
    ask(client)
    store.finish(1, status)

    # Invoke method
    page = client.get(HOME, query_string={"dia": MONDAY})

    # Asserts
    assert page.text.count(label) == 2
    assert "Reservar WOD" not in page.text


def test_shows_why_a_request_failed_and_offers_it_again(app, store):
    # Data
    client = browser(app)
    ask(client)
    store.finish(1, "failed", "La clase está llena")

    # Invoke method
    page = client.get(HOME, query_string={"dia": MONDAY})

    # Asserts
    assert "La clase está llena" in page.text
    assert "Reservar WOD a las 19:00" in page.text


def test_pages_are_served_without_asking_aimharder(app, aimharder):
    # Data
    client = browser(app)

    # Invoke method
    page = client.get(HOME)

    # Asserts
    assert "Actualizado el 04/01 a las 12:00" in page.text
    aimharder.return_value.classes.assert_not_called()


def test_first_sign_in_wakes_the_watcher_and_the_page_waits(app, store, watcher):
    # Data
    with store._transaction() as db:
        db.execute("DELETE FROM schedule")

    # Invoke method
    page = browser(app).get(HOME)

    # Asserts
    assert watcher.wake.is_set()
    assert "Cargando el horario" in page.text
    assert 'http-equiv="refresh"' in page.text


def test_sign_in_does_not_wake_the_watcher_when_there_is_a_schedule(app, watcher):
    # Invoke method
    browser(app)

    # Asserts
    assert not watcher.wake.is_set()


def test_rejected_stored_password_asks_to_sign_in_again(app, watcher):
    # Data
    client = browser(app)
    watcher.rejected.add(1)

    # Invoke method
    page = client.get(HOME, follow_redirects=True)
    browser(app)

    # Asserts
    assert "Tu contraseña guardada ya no sirve" in page.text
    assert watcher.rejected == set()


@pytest.mark.parametrize("error", [requests.Timeout, ConnectionError])
def test_explains_that_aimharder_is_down(app, aimharder, error):
    # Mock methods
    aimharder.side_effect = error

    # Invoke method
    page = app.test_client().post(SIGN_IN, data={"username": ANA, "password": "buena"})

    # Asserts
    assert page.status_code == 502
    assert "AimHarder no responde" in page.text


def test_main_starts_the_booker_and_the_website(store, monkeypatch):
    # Data
    monkeypatch.setenv("PRIMER_KEY", "A" * 43 + "=")
    monkeypatch.setenv("PRIMER_ADMIN", ADMIN)
    monkeypatch.setenv("PRIMER_LOG", "DEBUG")
    monkeypatch.setenv("PRIMER_DB", store.path)

    # Mock methods
    with patch("threading.Thread") as thread, patch("waitress.serve") as serve:
        # Invoke method
        runpy.run_module("web", run_name="__main__")

    # Asserts
    targets = [call.kwargs["target"].__qualname__ for call in thread.call_args_list]
    assert targets == ["Watcher.run", "Booker.run"]
    assert thread.return_value.start.call_count == 2
    assert serve.call_args.kwargs == {"port": 8000}
    assert not logging.getLogger("urllib3").isEnabledFor(logging.DEBUG)
