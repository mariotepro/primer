"""Tests of the website, with AimHarder mocked."""

import logging
import runpy
from datetime import datetime
from unittest.mock import patch

import pytest
import requests

from aimharder import LoginError, SessionExpired
from conftest import ADMIN
from web import create_app

NOW = datetime(2027, 1, 4, 12, 0)
MONDAY = "2027-01-11"
STARTS = datetime(2027, 1, 11, 19, 0)
ANA = "ana@box.es"
OPEN_ID, WOD_ID, CANCELLED_ID = 1, 2, 3
HOME = "/"
SIGN_IN = "/entrar"
REQUESTS = "/reservas"


def box_class(class_id, hour, name, cancelled_id=None, book_state=None):
    """Class with the fields that the website uses."""
    return {
        "id": class_id,
        "timeid": f"{hour}00_60",
        "time": f"{hour}:00",
        "className": name,
        "boxName": "The Monkey box / BOX 6",
        "ocupation": 0,
        "limit": 18,
        "bookState": book_state,
        "cancelledId": cancelled_id,
    }


@pytest.fixture
def aimharder():
    """Mocked AimHarder client, with the clock stopped."""
    with patch("web.AimHarder") as client, patch("web.box_now", return_value=NOW):
        client.return_value.classes.side_effect = lambda _: [
            box_class(OPEN_ID, "10", "OPEN"),
            box_class(WOD_ID, "19", "WOD"),
            box_class(CANCELLED_ID, "20", "CORE", cancelled_id=5),
        ]
        yield client


@pytest.fixture
def app(store, aimharder):
    """Website on an empty database."""
    website = create_app(store, "clave")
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


@pytest.mark.parametrize(("book_state", "label"), [(1, "Reservada"), (0, "En lista de espera")])
def test_shows_bookings_made_in_aimharder(app, aimharder, book_state, label):
    # Data
    client = browser(app)

    # Mock methods
    aimharder.return_value.classes.side_effect = lambda _: [box_class(WOD_ID, "19", "WOD", book_state=book_state)]

    # Invoke method
    page = client.get(HOME)

    # Asserts
    assert label in page.text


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


def test_expired_session_is_renewed(app, aimharder):
    # Data
    client = browser(app)

    # Mock methods
    aimharder.return_value.classes.side_effect = [SessionExpired, [box_class(WOD_ID, "19", "WOD")]]

    # Invoke method
    page = client.get(HOME)

    # Asserts
    assert "WOD" in page.text
    assert aimharder.call_count == 2


def test_rejected_stored_password_asks_to_sign_in_again(app, aimharder):
    # Data
    client = browser(app)

    # Mock methods
    aimharder.return_value.classes.side_effect = SessionExpired
    aimharder.side_effect = LoginError

    # Invoke method
    page = client.get(HOME, follow_redirects=True)

    # Asserts
    assert "Tu contraseña guardada ya no sirve" in page.text


@pytest.mark.parametrize("error", [requests.Timeout, ConnectionError])
def test_explains_that_aimharder_is_down(app, aimharder, error):
    # Data
    client = browser(app)

    # Mock methods
    aimharder.return_value.classes.side_effect = error

    # Invoke method
    page = client.get(HOME)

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
    thread.return_value.start.assert_called_once_with()
    assert thread.call_args.kwargs["target"].__name__ == "run"
    assert serve.call_args.kwargs == {"port": 8000}
    assert not logging.getLogger("urllib3").isEnabledFor(logging.DEBUG)
