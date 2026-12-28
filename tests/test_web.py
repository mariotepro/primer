"""Tests of the website, with AimHarder mocked."""

import html
import json
import logging
import re
import runpy
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
import requests
from fake_push import Device

from aimharder import LoginError, SessionExpired
from booker import OPENS_BEFORE
from conftest import ADMIN, BOOKING_ID, box_class, penalize, set_status
from store import PENALTY_LASTS, SESSION_LASTS, SESSION_UNUSED, Slot
from watcher import CHANGED, GONE, GONE_WAITING, LOST, LOST_WAITING, Watcher
from web import (
    ALREADY_BOOKED,
    COOKIE,
    LATE,
    MAX_ACTIVATIONS,
    MAX_ASKS,
    MAX_CANCELS,
    MAX_BODY_BYTES,
    MAX_FIXED,
    MAX_PENDING,
    MAX_SIGN_INS,
    MAX_SIGN_INS_BY_ADDRESS,
    MAX_WAITING_FOR_AIMHARDER,
    SESSION_OVER,
    OLD_COOKIE,
    TOO_MANY_ASKS,
    TOO_MANY_CANCELS,
    TOO_MANY_FIXED,
    TOO_MANY_PENDING,
    TOO_MANY_SIGN_INS,
    VERSION,
    by_part,
    create_app,
    day_name,
    day_statuses,
    failures_title,
    hue,
    run_or_exit,
)

NOW = datetime(2027, 1, 4, 12, 0)
MONDAY = "2027-01-11"
STARTS = datetime(2027, 1, 11, 19, 0)
ANA = "ana@box.es"
LUIS = "luis@box.es"
OPEN_ID, WOD_ID, CANCELLED_ID = 1, 2, 3
HOME = "/"
MY_CLASSES = "/mis-clases"
CHANGES = "/cambios"
SIGN_IN = "/entrar"
ACCOUNT = "/cuenta"
REQUESTS = "/reservas"
CANCEL = "/reservas/1/cancelar"
PANEL = "/admin/"
LOG = "/admin/registro"
INFO = "/info"
PROFILE = "/perfil"
DEVICE = "/dispositivo"
ENDPOINT = "https://web.push.apple.com/abc"
BLOCKED = "Tu cuenta está bloqueada y no puedes entrar"


@pytest.fixture
def aimharder():
    """Mocked sign-in, with the clock stopped."""
    with patch("web.AimHarder") as client, patch("web.box_now", return_value=NOW):
        yield client


@pytest.fixture
def watcher(store):
    """Watcher that is not running."""
    return Watcher(store)


def save_schedule(store, username, updated_at=NOW):
    """Store the schedule of a user, with the same classes today and on Monday, and none when the last ones open."""
    classes = [
        box_class(OPEN_ID, "10", "OPEN"),
        box_class(WOD_ID, "19", "WOD"),
        box_class(CANCELLED_ID, "20", "CORE", cancelled_id=5),
    ]
    days = {NOW.date(): classes, (NOW + OPENS_BEFORE).date(): [], date.fromisoformat(MONDAY): classes}
    store.save_schedule(username, days, updated_at)


@pytest.fixture
def app(store, watcher, aimharder):
    """Website on a database that only has the schedule."""
    website = create_app(store, watcher, "clave")
    website.config["WTF_CSRF_ENABLED"] = False
    return website


def browser(app, username=ANA):
    """Browser signed in to the website, with the schedule read. It uses https because the cookie requires it."""
    client = app.test_client()
    client.environ_base["wsgi.url_scheme"] = "https"
    client.post(SIGN_IN, data={"username": username, "password": "buena"})
    save_schedule(app.config["STORE"], username)
    return client


def ask(client, class_id=WOD_ID, day=MONDAY):
    """Ask for a class and return the page that follows."""
    return client.post(REQUESTS, data={"day": day, "class_id": class_id}, follow_redirects=True)


def test_sign_in_page_is_public(app):
    # Invoke method
    page = app.test_client().get(SIGN_IN)

    # Asserts
    assert page.status_code == 200
    assert f'href="{INFO}"' in page.text
    assert 'href="https://aimharder.com/login"' in page.text


def test_the_app_can_be_installed_without_signing_in(app):
    # Data
    client = app.test_client()
    page = client.get(SIGN_IN)

    # Invoke method
    manifest = client.get(re.search(r'rel="manifest" href="([^"]+)"', page.text)[1]).json

    # Asserts
    assert (manifest["start_url"], manifest["display"]) == (HOME, "standalone")
    assert [client.get(f"/static/{icon['src']}").status_code for icon in manifest["icons"]] == [200, 200]


def test_the_address_of_static_files_changes_with_their_content(store, watcher, tmp_path):
    # Data
    style = tmp_path / "style.css"

    def address():
        """Return the address of the style sheet in a page, with the current files."""
        with patch("web.STATIC_FOLDER", tmp_path):
            page = create_app(store, watcher, "clave").test_client().get(SIGN_IN)
        return re.search(r"/static/style\.css\?v=\w+", page.text)[0]

    # Invoke method
    style.write_text("a")
    first, again = address(), address()
    style.write_text("b")
    changed = address()

    # Asserts
    assert first == again
    assert changed != first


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
    assert "El correo o la contraseña no son correctos" in answer.text
    assert store.user(ANA) is None


def test_aimharder_checks_the_same_name_that_is_stored(app, store, aimharder):
    # Invoke method
    browser(app, " ANA@box.es ")

    # Asserts
    assert aimharder.call_args.args[:2] == (ANA, "buena")
    assert store.user(ANA) is not None


def test_forms_without_token_are_rejected(app, store):
    # Data
    client = browser(app)
    app.config["WTF_CSRF_ENABLED"] = True

    # Invoke method
    answer = client.post(REQUESTS, data={"day": MONDAY, "class_id": WOD_ID})

    # Asserts
    assert answer.status_code == 400
    assert "Vuelve a intentarlo" in answer.text
    assert store.user_requests(1, since=NOW) == []


def test_sign_out(app):
    # Data
    client = browser(app)

    # Invoke method
    client.post("/salir")

    # Asserts
    answer = client.get(HOME)
    assert answer.location == SIGN_IN


def add_account(client, username):
    """Open the session of another account in the same browser."""
    answer = client.post(SIGN_IN, query_string={"otra": 1}, data={"username": username, "password": "buena"})
    save_schedule(client.application.config["STORE"], username)
    return answer


def test_opens_a_second_account_and_changes_between_them(app, store):
    # Data
    client = browser(app)
    store.rename_user(1, "Ana López")

    # Invoke method
    alone = client.get(HOME)
    form = client.get(SIGN_IN, query_string={"otra": 1})
    add_account(client, LUIS)
    page_of_luis = ask(client)
    client.post(ACCOUNT, data={"username": ANA})
    page_of_ana = client.get(MY_CLASSES)

    # Asserts
    assert "Cambiar de cuenta" in alone.text
    assert ACCOUNT not in alone.text
    assert "La de Ana López seguirá abierta" in form.text
    assert f'value="{ANA}"' in page_of_luis.text
    assert f"Cerrar sesión de {LUIS}" in page_of_luis.text
    assert "Cerrar sesión de Ana López" in page_of_ana.text
    # Each one only has their own classes.
    assert "Todavía no tienes clases" in page_of_ana.text
    assert len(store.user_requests(2, since=NOW)) == 1


def test_cannot_change_to_an_account_that_is_not_open_in_the_browser(app):
    # Data
    browser(app, LUIS)
    client = browser(app)

    # Invoke method
    answer = client.post(ACCOUNT, data={"username": LUIS})

    # Asserts
    assert answer.status_code == 403
    assert f"<small>{ANA}</small>" in client.get(HOME).text


def test_a_form_opened_before_changing_account_does_not_act_on_the_new_one(app, store):
    # Data
    client = browser(app)
    app.config["WTF_CSRF_ENABLED"] = True
    # As a browser does, because the token is only accepted from the same website.
    client.environ_base["HTTP_REFERER"] = "https://localhost/"
    store.save_user(LUIS, "buena")
    with client.session_transaction() as session:
        session["tokens"] = {**session["tokens"], LUIS: store.open_session(LUIS, NOW)}
    form = {"day": MONDAY, "class_id": WOD_ID, "csrf_token": token(client.get(HOME))}

    # Invoke method
    before = client.post(REQUESTS, data=form)
    client.post(ACCOUNT, data={"username": LUIS, "csrf_token": form["csrf_token"]})
    after = client.post(REQUESTS, data=form)

    # Asserts
    assert (before.status_code, after.status_code) == (302, 400)
    assert store.user_requests(2, since=NOW) == []


def token(page):
    """Return the form token of a page."""
    return re.search(r'name="csrf_token" value="([^"]+)"', page.text)[1]


def test_signing_out_only_closes_the_current_account(app):
    # Data
    client = browser(app)
    add_account(client, LUIS)

    # Invoke method
    first = client.post("/salir")
    page = client.get(HOME)
    second = client.post("/salir")

    # Asserts
    assert first.location == HOME
    assert f"<small>{ANA}</small>" in page.text
    assert LUIS not in page.text
    assert second.location == SIGN_IN


def test_an_account_that_is_blocked_leaves_the_others_open(app, store):
    # Data
    client = browser(app)
    add_account(client, LUIS)
    store.set_blocked(2, True)

    # Invoke method
    page = client.get(HOME, follow_redirects=True)

    # Asserts
    assert f"{LUIS}: {BLOCKED}" in page.text
    assert f"<small>{ANA}</small>" in page.text


def old_browser(app, store, *usernames):
    """Browser with a cookie from before version 1.18, and the users as that version left them."""
    client = app.test_client()
    client.environ_base["wsgi.url_scheme"] = "https"
    for username in usernames:
        store.save_user(username, "buena")
    with store._transaction() as db:
        db.execute("UPDATE users SET old_cookies_until = '2027-02-01'")
    with client.session_transaction() as session:
        session["username"] = usernames[-1]
        # The first versions only had one account.
        if len(usernames) > 1:
            session["accounts"] = list(usernames)
    return client


@pytest.mark.parametrize("usernames", [(ANA,), (LUIS, ANA)])
def test_nobody_has_to_sign_in_again_after_updating(app, store, usernames):
    # Data
    client = old_browser(app, store, *usernames)

    # Invoke method
    pages = [client.get(HOME) for _ in range(2)]

    # Asserts
    assert [page.status_code for page in pages] == [200, 200]
    assert all(name in pages[1].text for name in usernames)
    with store._transaction() as db:
        assert db.execute("SELECT count(*) FROM sessions").fetchone()[0] == len(usernames)


def test_who_was_blocked_before_updating_is_still_out(app, store):
    # Data
    client = old_browser(app, store, ANA)
    with store._transaction() as db:
        db.execute("UPDATE users SET blocked = 1")

    # Invoke method
    pages = [client.get(HOME, follow_redirects=True), client.get(HOME, follow_redirects=True)]

    # Asserts
    assert [page.request.path for page in pages] == [SIGN_IN, SIGN_IN]
    assert f"{ANA}: {BLOCKED}" in pages[0].text


def test_a_session_opened_while_the_user_is_being_blocked_does_not_work(store):
    # Data
    store.save_user(ANA, "buena")
    store.set_blocked(1, True)

    # Invoke method
    token = store.open_session(ANA, NOW)

    # Asserts
    assert store.session_user(ANA, token, NOW) is None


@pytest.mark.parametrize("ending", ["sign out", "new password", "delete", "block", "time"])
def test_an_old_cookie_that_was_copied_also_stops_working(app, store, ending):
    # Data
    client = old_browser(app, store, ANA)
    thief = copy_cookie(app, client)
    client.get(HOME)
    now = NOW

    # Invoke method
    if ending == "sign out":
        client.post("/salir")
    elif ending == "new password":
        app.test_client().post(SIGN_IN, data={"username": ANA, "password": "nueva"})
    elif ending == "delete":
        client.post("/perfil/borrar")
        browser(app)
    elif ending == "block":
        store.set_blocked(1, True)
        store.set_blocked(1, False)
    else:
        now = datetime(2027, 2, 1, 0, 0, 1)
    with patch("web.box_now", return_value=now):
        after = thief.get(HOME, follow_redirects=True)

    # Asserts
    assert after.request.path == SIGN_IN
    assert f"{ANA}: {SESSION_OVER}" in after.text


def copy_cookie(app, client):
    """Browser of someone who has copied the cookie of another."""
    thief = app.test_client()
    thief.environ_base["wsgi.url_scheme"] = "https"
    thief.set_cookie(COOKIE, client.get_cookie(COOKIE).value, secure=True)
    return thief


@pytest.mark.parametrize("ending", ["sign out", "new password", "sign in again", "delete", "block", "unused", "a year"])
def test_a_copied_cookie_stops_working_when_the_session_ends(app, store, ending):
    # Data
    admin, client = browser(app, ADMIN), browser(app)
    thief = copy_cookie(app, client)
    before = thief.get(HOME).status_code
    now = NOW

    # Invoke method
    if ending == "sign out":
        client.post("/salir")
    elif ending == "new password":
        app.test_client().post(SIGN_IN, data={"username": ANA, "password": "nueva"})
    elif ending == "sign in again":
        add_account(client, ANA)
    elif ending == "delete":
        client.post("/perfil/borrar")
        browser(app)
    elif ending == "block":
        admin.post("/admin/usuarios/bloquear", data={"username": ANA})
        admin.post("/admin/usuarios/desbloquear", data={"username": ANA})
    else:
        now += SESSION_UNUSED if ending == "unused" else SESSION_LASTS
        if ending == "a year":
            with store._transaction() as db:
                db.execute("UPDATE sessions SET last_seen = ?", (now.isoformat(),))
    with patch("web.box_now", return_value=now):
        after = thief.get(HOME)

    # Asserts
    assert before == 200
    assert after.location == SIGN_IN


def test_signing_in_elsewhere_with_the_same_password_keeps_the_other_sessions(app):
    # Data
    phone, computer = browser(app), browser(app)

    # Invoke method
    computer.post("/salir")

    # Asserts
    assert phone.get(HOME).status_code == 200


def test_closing_the_other_sessions_also_closes_those_of_the_old_cookies(app, store):
    # Data
    phone, lost, other = browser(app), browser(app), browser(app, LUIS)
    with store._transaction() as db:
        db.execute("UPDATE users SET old_cookies_until = '2027-02-01'")

    # Invoke method
    phone.post("/perfil/sesiones")

    # Asserts
    assert [client.get(HOME).status_code for client in (phone, lost, other)] == [200, 302, 200]
    assert not store.accepts_old_cookie(ANA, NOW)
    assert store.accepts_old_cookie(LUIS, NOW)


def test_each_session_records_when_it_is_used(app, store):
    # Data
    used, unused = browser(app), browser(app)
    almost, later = NOW + SESSION_UNUSED - timedelta(days=1), NOW + SESSION_UNUSED

    # Invoke method
    with patch("web.box_now", return_value=almost):
        used.get(HOME)
    with patch("web.box_now", return_value=later):
        answers = [client.get(HOME).status_code for client in (used, unused)]

    # Asserts
    assert answers == [200, 302]


def try_to_sign_in(app, username, address=None):
    """Send a wrong password and return the page."""
    environ = {"REMOTE_ADDR": address} if address else {}
    return app.test_client().post(SIGN_IN, data={"username": username, "password": "mala"}, environ_overrides=environ)


def test_an_account_cannot_be_tried_too_many_times(app, aimharder):
    # Mock methods
    aimharder.side_effect = LoginError

    # Invoke method
    codes = [try_to_sign_in(app, ANA).status_code for _ in range(MAX_SIGN_INS)]
    page = try_to_sign_in(app, ANA)
    other = try_to_sign_in(app, LUIS)

    # Asserts
    assert set(codes) == {401}
    assert (page.status_code, TOO_MANY_SIGN_INS in page.text) == (429, True)
    assert other.status_code == 401
    assert aimharder.call_count == MAX_SIGN_INS + 1


@pytest.mark.parametrize(
    ("address", "last", "code"),
    [
        ("8.8.8.8", "8.8.8.8", 429),
        ("8.8.8.8", "8.8.4.4", 401),
        ("2a00:1450:4003:80f::1", "2a00:1450:4003:80f:ffff::2", 429),
        ("2a00:1450:4003:80f::1", "2a00:1450:4003:810::1", 401),
        # The address of a proxy, or none, would be shared by everyone.
        ("10.0.0.1", "10.0.0.1", 401),
        ("unknown", "unknown", 401),
    ],
)
def test_an_address_cannot_try_too_many_accounts(app, aimharder, address, last, code):
    # Mock methods
    aimharder.side_effect = LoginError

    # Invoke method
    for number in range(MAX_SIGN_INS_BY_ADDRESS):
        try_to_sign_in(app, f"{number}@box.es", address)
    page = try_to_sign_in(app, ANA, last)

    # Asserts
    assert page.status_code == code


@pytest.mark.parametrize("username", ["", "ñ@box.es", "\x00", "' OR 1=1 --", "<script>alert(1)</script>", "a" * 60_000])
def test_strange_names_are_only_wrong(app, store, aimharder, username):
    # Mock methods
    aimharder.side_effect = LoginError

    # Invoke method
    page = try_to_sign_in(app, username)

    # Asserts
    assert page.status_code == 401
    assert "<script>alert" not in page.text
    assert store.users() == []


def test_a_few_slow_answers_of_aimharder_do_not_take_all_the_threads(app, store, box, aimharder):
    # Data
    client = booked(app, store)
    places = app.config["WAITING_FOR_AIMHARDER"]
    for _ in range(MAX_WAITING_FOR_AIMHARDER):
        places.acquire()

    # Invoke method
    answers = [client.post(CANCEL), try_to_sign_in(app, LUIS)]
    page = client.get(HOME)
    places.release()
    # It gives the place back, also after an error.
    aimharder.side_effect = LoginError
    after = [try_to_sign_in(app, LUIS).status_code for _ in range(2)]

    # Asserts
    assert [a.status_code for a in answers] == [503, 503]
    assert "Hay demasiada gente a la vez" in answers[0].text
    assert page.status_code == 200
    assert after == [401, 401]
    box.return_value.cancel.assert_not_called()


def test_a_user_cannot_have_too_many_classes_waiting(app, store):
    # Data
    client = browser(app)
    for number in range(MAX_PENDING - 1):
        store.add_request(1, 100 + number, "WOD", STARTS)
    ask(client)

    # Invoke method
    again = ask(client)
    another = ask(client, OPEN_ID)

    # Asserts
    assert TOO_MANY_PENDING not in again.text
    assert TOO_MANY_PENDING in another.text
    assert len(store.user_requests(1, since=NOW)) == MAX_PENDING


def test_a_user_cannot_ask_too_many_times(app, store):
    # Data
    client = browser(app)
    for _ in range(MAX_ASKS):
        client.post(REQUESTS, data={"day": MONDAY, "class_id": WOD_ID})

    # Invoke method
    page = ask(client, OPEN_ID)

    # Asserts
    assert TOO_MANY_ASKS in page.text
    assert [r["class_id"] for r in store.user_requests(1, since=NOW)] == [WOD_ID]


@pytest.mark.parametrize("path", [f"/reservas/{10**30}/quitar", "/avisos"])
def test_impossible_numbers_are_explained(app, path):
    # Invoke method
    page = browser(app).post(path, data={"request_id": 10**30})

    # Asserts
    assert page.status_code == 400
    assert "Algo ha fallado" in page.text


def test_asks_for_a_class(app, store):
    # Data
    client = browser(app)

    # Invoke method
    page = ask(client)

    # Asserts
    [request] = store.user_requests(1, since=NOW)
    assert (request["class_name"], request["starts_at"]) == ("WOD", STARTS)
    assert "Prímer la reservará el viernes 08/01 a las 19:00" in page.text


@pytest.mark.parametrize(("class_id", "day"), [(OPEN_ID, "2027-01-04"), (CANCELLED_ID, MONDAY), (99, MONDAY)])
def test_unavailable_classes_cannot_be_asked_for(app, store, class_id, day):
    # Data
    client = browser(app)

    # Invoke method
    page = ask(client, class_id, day)

    # Asserts
    assert "Esa clase ya no está disponible" in page.text
    assert store.user_requests(1, since=NOW) == []


@pytest.mark.parametrize(
    "data", [{"day": "ayer", "class_id": WOD_ID}, {"day": MONDAY, "class_id": "x"}, {"day": MONDAY}]
)
def test_impossible_data_is_explained(app, store, data):
    # Data
    client = browser(app)

    # Invoke method
    page = client.post(REQUESTS, data=data)

    # Asserts
    assert page.status_code == 400
    assert "Algo ha fallado" in page.text
    assert store.user_requests(1, since=NOW) == []


def test_failures_are_shown_on_every_page_until_the_user_knows_them(app, store):
    # Data
    client = browser(app)
    ask(client)
    [request] = store.pending(until=STARTS, now=NOW)
    store.finish(request, "failed", "La clase está llena y su lista de espera también. Elige otra clase")

    # Invoke method
    before = [client.get(path).text for path in (HOME, PROFILE)]
    client.post("/avisos", data={"request_id": [request.id, "x"]})
    after = client.get(HOME).text

    # Asserts
    assert all(
        "No hemos podido reservar esta clase" in page
        and "La clase está llena y su lista de espera también. Elige otra clase." in page
        for page in before
    )
    assert "No hemos podido" not in after


@pytest.mark.parametrize(
    ("reasons", "title"),
    [
        ({"Otro motivo"}, "No hemos podido reservar"),
        ({LOST}, "Has perdido tu plaza en"),
        ({LOST_WAITING}, "Has perdido tu sitio en la lista de espera de"),
        ({GONE}, "Se ha cancelado tu reserva de"),
        ({GONE_WAITING}, "Ya no estás en la lista de espera de"),
        ({CHANGED}, "No tienes plaza en"),
        ({GONE, "Otro motivo"}, "No tienes plaza en"),
        ({LOST, "Otro motivo"}, "No tienes plaza en"),
    ],
)
def test_the_notice_says_whether_there_was_a_place(reasons, title):
    # Asserts
    assert failures_title(reasons) == title


def test_users_only_see_and_remove_their_own_requests(app, store):
    # Data
    ana, luis = browser(app), browser(app, LUIS)
    ask(ana)

    # Invoke method
    page = luis.get(MY_CLASSES)
    luis.post(f"{REQUESTS}/1/quitar")
    left_after_luis = store.user_requests(1, since=NOW)
    ana.post(f"{REQUESTS}/1/quitar")
    left_after_ana = store.user_requests(1, since=NOW)

    # Asserts
    assert "Todavía no tienes clases" in page.text
    assert len(left_after_luis) == 1
    assert left_after_ana == []


@pytest.mark.parametrize(
    ("status", "label"),
    [
        ("pending", "Programada"),
        ("booked", "Reservada"),
        ("waitlisted", "En lista de espera"),
        ("failed", "No reservada"),
    ],
)
def test_classes_already_asked_for_show_their_status_instead_of_the_button(app, store, status, label):
    # Data
    client = browser(app)
    ask(client)
    set_status(store, 1, status)

    # Invoke method
    schedule = client.get(HOME, query_string={"dia": MONDAY})
    my_classes = client.get(MY_CLASSES)

    # Asserts
    assert f">{label}<" in schedule.text
    assert f'class="dot {status}"' in schedule.text
    assert not re.search("(Reservar|Programar) WOD", schedule.text)
    assert f">{label}<" in my_classes.text
    for page in (schedule, my_classes):
        assert ("Quitar WOD" in page.text) == (status in ("pending", "failed"))
        assert ("Reintentar WOD" in page.text) == (status == "failed")
        assert ("Cancelar WOD" in page.text) == (status in ("booked", "waitlisted"))


@pytest.mark.parametrize(
    ("statuses", "shown"),
    [
        (("booked", "failed"), "failed"),
        (("failed", "pending"), "failed"),
        (("booked", "pending"), "pending"),
        (("waitlisted", "booked"), "waitlisted"),
    ],
)
def test_the_dot_of_a_day_shows_what_most_needs_attention(statuses, shown):
    # Data
    asked = [{"starts_at": STARTS + timedelta(minutes=n), "status": status} for n, status in enumerate(statuses)]

    # Invoke method
    result = day_statuses(asked)

    # Asserts
    assert result == {STARTS.date(): shown}


def test_shows_why_a_request_failed_and_lets_retry_it(app, store):
    # Data
    client = browser(app)
    ask(client)
    set_status(store, 1, "failed", "La clase está llena y su lista de espera también. Elige otra clase")

    # Invoke method
    schedule = client.get(HOME, query_string={"dia": MONDAY})
    page = client.get(MY_CLASSES)
    answer = client.post(REQUESTS, data={"day": MONDAY, "class_id": WOD_ID})

    # Asserts
    assert "La clase está llena y su lista de espera también. Elige otra clase" in schedule.text
    assert "La clase está llena y su lista de espera también. Elige otra clase" in page.text
    assert answer.location == MY_CLASSES
    assert f'name="day" value="{MONDAY}"' in page.text
    assert f'name="class_id" value="{WOD_ID}" aria-label="Reintentar' in page.text
    assert [r["status"] for r in store.user_requests(1, since=NOW)] == ["pending"]


def test_a_penalized_request_tells_when_it_is_retried_and_can_be_retried_or_removed(app, store):
    # Data
    client = browser(app)
    ask(client)
    [request] = store.pending(until=STARTS, now=NOW)
    # Its booking is already open.
    detected = STARTS - timedelta(days=3)
    penalize(store, request, detected, "Penalización en curso")

    # Mock methods
    with patch("web.box_now", return_value=detected):
        # Invoke method
        page = client.get(MY_CLASSES)
    with patch("web.box_now", return_value=detected + PENALTY_LASTS):
        after_penalty = client.get(MY_CLASSES)
        client.post("/reservas/1/quitar")

    # Asserts
    assert "Penalización en curso" in page.text
    assert "Prímer volverá a intentarlo el domingo 10/01 a las 19:00" in page.text
    assert page.text.index("Reintentar WOD") < page.text.index("Quitar WOD")
    assert "volverá a intentarlo" not in after_penalty.text
    assert "Reintentar WOD" not in after_penalty.text
    assert store.user_requests(1, since=NOW) == []


BOOKED_WOD = box_class(WOD_ID, "19", "WOD", book_state=1)
FREE_WOD = box_class(WOD_ID, "19", "WOD")


@pytest.fixture
def box():
    """Session of the user in AimHarder, where they have a place in the class of Monday."""
    with patch("web.open_session") as open_session:
        session = open_session.return_value
        session.classes.return_value = [BOOKED_WOD]
        session.cancel.side_effect = cancels(session)
        with patch("web.time.sleep"):
            yield open_session


def cancels(session, *first):
    """Answer some things first and then cancel, so that the place is no longer in the schedule."""
    answers = list(first)

    def cancel(*_, **__):
        if answers:
            return answers.pop(0)
        session.classes.return_value = [FREE_WOD]
        return {"cancelState": 1}

    return cancel


def booked(app, store):
    """Browser of a user with a place."""
    client = browser(app)
    ask(client)
    set_status(store, 1, "booked")
    return client


def test_a_user_cannot_cancel_too_many_times(app, store, box):
    # Data
    client = booked(app, store)
    box.return_value.cancel.side_effect = None
    box.return_value.cancel.return_value = {"cancelState": 3}
    for _ in range(MAX_CANCELS):
        client.post(CANCEL)

    # Invoke method
    page = client.post(CANCEL, follow_redirects=True)

    # Asserts
    assert TOO_MANY_CANCELS in page.text
    assert box.return_value.cancel.call_count == MAX_CANCELS
    assert len(store.user_requests(1, since=NOW)) == 1


@pytest.mark.parametrize(("query", "back"), [({"dia": MONDAY}, f"/?dia={MONDAY}"), ({}, MY_CLASSES)])
def test_cancels_a_place_after_confirming(app, store, watcher, box, query, back):
    # Data
    client = booked(app, store)
    watcher.wake.clear()

    # Invoke method
    question = client.get(CANCEL, query_string=query)
    before = store.user_requests(1, since=NOW)
    answer = client.post(CANCEL, query_string=query)

    # Asserts
    assert "¿Cancelar esta clase?" in question.text
    assert f'href="{back}"' in question.text
    assert len(before) == 1
    assert answer.location == back
    box.return_value.cancel.assert_called_once_with(BOOKING_ID, accept_loss=False)
    assert store.user_requests(1, since=NOW) == []
    assert watcher.wake.is_set()


@pytest.mark.parametrize(
    ("message", "shown"), [("Límite del mes", "AimHarder dice: «Límite del mes»"), (None, LATE["booked"])]
)
def test_a_late_cancellation_is_only_made_if_the_loss_is_accepted(app, store, box, message, shown):
    # Data
    client = booked(app, store)

    # Mock methods
    box.return_value.cancel.side_effect = cancels(box.return_value, {"cancelState": 2, "limitMssg": message})

    # Invoke method
    warning = client.post(CANCEL)
    after_warning = store.user_requests(1, since=NOW)
    client.post(CANCEL, data={"accept_loss": "1"})

    # Asserts
    assert shown in warning.text
    assert 'name="accept_loss"' in warning.text
    assert [r["status"] for r in after_warning] == ["booked"]
    assert box.return_value.cancel.call_args.kwargs == {"accept_loss": True}
    assert store.user_requests(1, since=NOW) == []


@pytest.mark.parametrize(
    ("answer", "shown"),
    [
        ({"cancelState": 3, "errorMssg": "No se puede"}, "AimHarder dice: «No se puede»"),
        ({}, "AimHarder no ha cancelado la clase, así que sigues teniendo tu plaza"),
        # It says that it is done, but the place is still there.
        ({"cancelState": 1}, "AimHarder no ha cancelado la clase, así que sigues teniendo tu plaza"),
    ],
)
def test_a_rejected_cancellation_keeps_the_place(app, store, box, answer, shown):
    # Data
    client = booked(app, store)

    # Mock methods
    box.return_value.cancel.side_effect = [answer]

    # Invoke method
    page = client.post(CANCEL, follow_redirects=True)

    # Asserts
    assert shown in page.text
    assert [r["status"] for r in store.user_requests(1, since=NOW)] == ["booked"]


@pytest.mark.parametrize(
    ("error", "shown"),
    [
        (LoginError("Contraseña incorrecta"), "No podemos usar tu contraseña guardada"),
        (SessionExpired(), "AimHarder no responde"),
    ],
)
def test_nothing_is_cancelled_without_a_session_in_aimharder(app, store, box, error, shown):
    # Data
    client = booked(app, store)

    # Mock methods
    box.side_effect = error

    # Invoke method
    page = client.post(CANCEL, follow_redirects=True)

    # Asserts
    assert shown in page.text
    assert [r["status"] for r in store.user_requests(1, since=NOW)] == ["booked"]


def test_a_place_already_lost_in_aimharder_is_not_cancelled(app, store, watcher, box):
    # Data
    client = booked(app, store)
    watcher.wake.clear()

    # Mock methods
    box.return_value.classes.return_value = [box_class(WOD_ID, "19", "WOD")]

    # Invoke method
    page = client.post(CANCEL, follow_redirects=True)

    # Asserts
    assert "AimHarder ya no tenía esta clase a tu nombre" in page.text
    box.return_value.cancel.assert_not_called()
    assert watcher.wake.is_set()
    assert store.user_requests(1, since=NOW) == []


@pytest.mark.parametrize("after", [requests.ConnectionError(), SessionExpired(), []])
def test_a_cancellation_that_cannot_be_confirmed_keeps_the_place(app, store, watcher, box, after):
    # Data
    client = booked(app, store)
    watcher.wake.clear()

    # Mock methods
    box.return_value.classes.side_effect = [[BOOKED_WOD], after, after, after]

    # Invoke method
    page = client.post(CANCEL, follow_redirects=True)

    # Asserts
    assert "No sabemos si AimHarder ha cancelado la clase" in page.text
    assert [r["status"] for r in store.user_requests(1, since=NOW)] == ["booked"]
    assert watcher.wake.is_set()


@pytest.mark.parametrize(
    ("classes", "left"), [([BOOKED_WOD, FREE_WOD], []), ([BOOKED_WOD] * 3, ["booked"])], ids=["it was", "it was not"]
)
def test_a_lost_answer_is_settled_by_looking_at_the_place(app, store, box, classes, left):
    # Data
    client = booked(app, store)

    # Mock methods
    box.return_value.cancel.side_effect = requests.Timeout()
    box.return_value.classes.side_effect = [[BOOKED_WOD], *([c] for c in classes)]

    # Invoke method
    page = client.post(CANCEL, follow_redirects=True)

    # Asserts
    assert ("AimHarder no ha cancelado la clase" if left else "Hemos cancelado tu clase en AimHarder") in page.text
    assert [r["status"] for r in store.user_requests(1, since=NOW)] == left


def steps(store):
    """Return what has been kept to find out what went wrong, in order."""
    with store._transaction() as db:
        return [(r["source"], r["action"], json.loads(r["detail"])) for r in db.execute("SELECT * FROM steps")]


def test_what_happens_when_cancelling_is_kept(app, store, box):
    # Data
    client = booked(app, store)
    client.get(CANCEL)

    # Invoke method
    client.post(CANCEL, data={"csrf_token": "secreto", "accept_loss": "1"})

    # Asserts
    asked, question, before, after, button = steps(store)
    assert asked[1] == "site.add_request"
    assert question[1] == "site.confirm_cancel"
    assert before == ("aimharder", "class before cancelling", BOOKED_WOD)
    assert after == ("aimharder", "class after cancelling", FREE_WOD)
    assert button[:2] == ("user", "site.cancel_place")
    assert button[2]["form"] == {"accept_loss": "1"}
    assert button[2]["request"]["status"] == "booked"
    assert button[2]["told"] == ["Hemos cancelado tu clase en AimHarder."]


def test_a_class_is_cancelled_even_if_it_cannot_be_noted(app, store, box):
    # Data
    client = booked(app, store)

    # Invoke method
    with patch.object(store, "save_step", side_effect=sqlite3.OperationalError):
        client.post(CANCEL)

    # Asserts
    assert store.user_requests(1, since=NOW) == []


def test_a_class_is_cancelled_even_if_it_cannot_be_remembered(app, store, box):
    # Data
    client = booked(app, store)
    asked = store.user_requests(1, since=NOW)

    # Invoke method
    with patch.object(store, "user_requests", side_effect=[sqlite3.OperationalError, asked, []]):
        client.post(CANCEL)

    # Asserts
    assert store.user_requests(1, since=NOW) == []


def test_a_booking_number_is_enough_to_cancel(app, store, box):
    # Data
    client = booked(app, store)
    box.return_value.classes.return_value = [{**BOOKED_WOD, "bookState": None}]

    # Invoke method
    client.post(CANCEL)

    # Asserts
    box.return_value.cancel.assert_called_once_with(BOOKING_ID, accept_loss=False)
    assert store.user_requests(1, since=NOW) == []


def test_a_place_changed_for_another_tells_which_one_is_left(app, store, box):
    # Data
    client = booked(app, store)
    left = {**box_class(OPEN_ID, "10", "OPEN"), "bookState": 1}

    # Mock methods
    box.return_value.classes.return_value = [box_class(WOD_ID, "19", "WOD"), left]

    # Invoke method
    page = client.post(CANCEL, follow_redirects=True)

    # Asserts
    assert "Ese día todavía tienes a tu nombre OPEN a las 10:00" in page.text


@pytest.mark.parametrize("classes", [[], [{**BOOKED_WOD, "idres": None}]], ids=["no class", "no number"])
def test_a_place_is_kept_if_aimharder_does_not_show_its_booking(app, store, box, classes):
    # Data
    client = booked(app, store)

    # Mock methods
    box.return_value.classes.return_value = classes

    # Invoke method
    page = client.post(CANCEL, follow_redirects=True)

    # Asserts
    assert "AimHarder no responde" in page.text
    assert [r["status"] for r in store.user_requests(1, since=NOW)] == ["booked"]


@pytest.mark.parametrize(("username", "status"), [(ANA, "pending"), (LUIS, "booked")])
def test_only_own_places_can_be_cancelled(app, store, box, username, status):
    # Data
    ask(browser(app))
    set_status(store, 1, status)
    client = browser(app, username)

    # Invoke method
    answers = [client.get(CANCEL), client.post(CANCEL)]

    # Asserts
    assert [a.location for a in answers] == [MY_CLASSES, MY_CLASSES]
    box.assert_not_called()
    assert [r["status"] for r in store.user_requests(1, since=NOW)] == [status]


def test_pages_are_served_without_asking_aimharder(app, aimharder):
    # Data
    client = browser(app)

    # Invoke method
    page = client.get(HOME)

    # Asserts
    assert "Horario actualizado el 04/01 a las 12:00" in page.text
    aimharder.return_value.classes.assert_not_called()


def test_signing_in_wakes_the_watcher(app, watcher):
    # Invoke method
    browser(app)

    # Asserts
    assert watcher.wake.is_set()


@pytest.mark.parametrize("page", [HOME, MY_CLASSES])
def test_the_pages_know_when_something_has_changed(app, store, page):
    # Data
    client = browser(app)
    ask(client)
    shown = re.search('data-state="([^"]+)"', client.get(page).text)[1]

    # Invoke method
    same = client.get(CHANGES).text
    set_status(store, 1, "booked")
    after_booking = client.get(CHANGES).text
    save_schedule(store, ANA, NOW + timedelta(minutes=30))
    after_reading_the_schedule = client.get(CHANGES).text

    # Asserts
    assert same == shown
    assert len({shown, after_booking, after_reading_the_schedule}) == 3


def test_asking_for_changes_does_not_send_the_cookie_again(app):
    # Data
    client = browser(app)

    # Invoke method
    answer = client.get(CHANGES)

    # Asserts
    assert "Set-Cookie" not in answer.headers


def test_without_a_schedule_it_says_so_and_asks_to_read_it(app, store, watcher):
    # Data
    client = browser(app)
    browser(app, LUIS)
    del store.schedules[ANA]
    watcher.waiting.clear()

    # Invoke method
    page = client.get(HOME)

    # Asserts
    assert "El horario se está cargando" in page.text
    assert watcher.waiting == {ANA}


def test_a_stored_schedule_is_shown_without_calling_aimharder(app, watcher):
    # Data
    client = browser(app)
    watcher.waiting.clear()

    # Invoke method
    page = client.get(HOME)

    # Asserts
    assert "Programar WOD" in page.text or "Reservar WOD" in page.text
    assert watcher.waiting == set()


def test_rejected_stored_password_asks_to_sign_in_again(app, watcher):
    # Data
    client = browser(app)
    watcher.rejected.add(1)

    # Invoke method
    page = client.get(HOME, follow_redirects=True)
    browser(app)

    # Asserts
    assert "AimHarder ya no acepta tu contraseña guardada" in page.text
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


def test_the_session_is_remembered_for_a_year_and_survives_links_from_other_websites(app):
    # Data
    client = browser(app)

    # Invoke method
    page = client.get(HOME)

    # Asserts
    assert page.status_code == 200
    assert app.permanent_session_lifetime == timedelta(days=365)
    assert "SameSite=Lax" in page.headers["Set-Cookie"]
    assert "Expires=" in page.headers["Set-Cookie"]


def test_who_is_signed_in_does_not_see_the_form_again(app):
    # Data
    client = browser(app)

    # Invoke method
    answer = client.get(SIGN_IN)

    # Asserts
    assert answer.location == HOME


def test_the_password_is_not_logged(app, aimharder, caplog):
    # Data
    caplog.set_level(logging.DEBUG)

    # Mock methods
    aimharder.side_effect = LoginError("Usuario o contraseña incorrectos")

    # Invoke method
    app.test_client().post(SIGN_IN, data={"username": ANA, "password": "secretisima"})

    # Asserts
    assert "Sign-in rejected" in caplog.text
    assert "secretisima" not in caplog.text


def test_users_cannot_use_the_admin_panel(app, store):
    # Data
    luis = browser(app, LUIS)
    client = browser(app)

    # Invoke method
    page = client.get(HOME)
    answers = [client.get(PANEL), client.get(LOG)] + [
        client.post(f"/admin/usuarios/{action}", data={"username": LUIS})
        for action in ("bloquear", "desbloquear", "borrar")
    ]

    # Asserts
    assert PANEL not in page.text
    assert LOG not in page.text
    assert [a.status_code for a in answers] == [403] * 5
    assert luis.get(HOME).status_code == 200


def test_visitors_cannot_open_the_admin_panel(app):
    # Invoke method
    answer = app.test_client().get(PANEL)

    # Asserts
    assert answer.location == SIGN_IN


def test_the_panel_shows_what_each_user_is_doing(app, store, watcher):
    # Data
    ask(browser(app))
    store.save_user("nuevo@box.es", "buena")
    watcher.rejected.add(2)
    admin = browser(app, ADMIN)

    # Invoke method
    home = admin.get(HOME)
    page = admin.get(PANEL)

    # Asserts
    assert PANEL in home.text
    assert ANA in page.text
    assert "Lunes 11 de enero" in page.text
    assert "Última visita el 04/01/2027 a las 12:00" in page.text
    assert "Todavía no ha entrado" in page.text
    assert "AimHarder no acepta su contraseña" in page.text
    assert "buena" not in page.text
    assert f'aria-label="Borrar a {ADMIN}"' not in page.text
    assert f'aria-label="Borrar a {ANA}"' in page.text


def test_the_log_shows_the_attempts_to_book_and_to_read_the_schedule(app, store):
    # Data
    ask(browser(app))
    [pending] = store.pending(until=STARTS, now=NOW)
    admin = browser(app, ADMIN)

    # Invoke method
    empty = admin.get(LOG).text + admin.get(LOG, query_string={"ver": "horario"}).text
    store.log_booking(NOW, pending, "pending", "Todavía no estaba abierta")
    store.log_booking(
        NOW + timedelta(seconds=2),
        pending,
        "failed",
        "La clase está llena y su lista de espera también. Elige otra clase",
    )
    store.log_download(NOW, ANA, "downloaded", "")
    store.log_download(NOW, ANA, "failed", "AimHarder no ha respondido bien (503)")
    bookings = admin.get(LOG, query_string={"ver": "nada"})
    downloads = admin.get(LOG, query_string={"ver": "horario"})

    # Asserts
    assert "Todavía no hay intentos de reserva" in empty
    assert "Todavía no hay descargas" in empty
    assert "WOD del 11/01 a las 19:00" in bookings.text
    assert "Hoy, lunes 4 de enero" in bookings.text
    assert "12:00:02" in bookings.text
    for text in (
        "Se vuelve a intentar",
        "Todavía no estaba abierta",
        "No reservada",
        "La clase está llena y su lista de espera también. Elige otra clase",
    ):
        assert text in bookings.text
        assert text not in downloads.text
    for text in ("Descargado", "Fallida", "AimHarder no ha respondido bien (503)"):
        assert text in downloads.text
        assert text not in bookings.text


@pytest.mark.parametrize(("seconds", "recorded"), [(59, 0), (60, 60)])
def test_visits_are_recorded_once_a_minute(app, store, seconds, recorded):
    # Data
    client = browser(app)
    client.get(HOME)

    # Mock methods
    with patch("web.box_now", return_value=NOW + timedelta(seconds=seconds)):
        # Invoke method
        client.get(HOME)

    # Asserts
    assert store.user(ANA)["last_seen"] == (NOW + timedelta(seconds=recorded)).isoformat()


def test_blocked_users_are_out_until_unblocked(app):
    # Data
    ana, admin = browser(app), browser(app, ADMIN)

    # Invoke method
    panel = admin.post("/admin/usuarios/bloquear", data={"username": ANA}, follow_redirects=True)
    open_page = ana.get(HOME, follow_redirects=True)
    new_sign_in = ana.post(SIGN_IN, data={"username": ANA, "password": "buena"})
    admin.post("/admin/usuarios/desbloquear", data={"username": ANA})
    after = browser(app).get(HOME)

    # Asserts
    assert "Bloqueado" in panel.text
    assert BLOCKED in open_page.text
    assert (new_sign_in.status_code, BLOCKED in new_sign_in.text) == (403, True)
    assert after.status_code == 200


def test_the_session_of_a_deleted_user_is_not_valid_for_who_gets_their_id(app, store):
    # Data
    admin, ana = browser(app, ADMIN), browser(app)

    # Invoke method
    admin.post("/admin/usuarios/borrar", data={"username": ANA})
    luis_id = store.save_user(LUIS, "buena")
    answer = ana.get(HOME)

    # Asserts
    assert luis_id == 2
    assert answer.location == SIGN_IN


def test_users_can_delete_their_account(app, store):
    # Data
    client = browser(app)
    ask(client)

    # Invoke method
    profile = client.get(PROFILE)
    page = client.post("/perfil/borrar", follow_redirects=True)

    # Asserts
    assert "Borrar mi cuenta y mis datos" in profile.text
    assert f"Hemos borrado la cuenta {ANA} y sus datos" in page.text
    assert store.user(ANA) is None
    assert store.user_requests(1, since=NOW) == []


def test_the_admin_is_not_offered_to_delete_their_account(app, store):
    # Data
    client = browser(app, ADMIN)

    # Invoke method
    page = client.get(PROFILE)
    client.post("/perfil/borrar")

    # Asserts
    assert "Borrar mi cuenta" not in page.text
    assert store.user(ADMIN) is not None


@pytest.mark.parametrize(("signed_in", "has_menu"), [(True, True), (False, False)])
def test_info_is_public_and_shows_the_menu_to_users(app, signed_in, has_menu):
    # Data
    client = browser(app) if signed_in else app.test_client()

    # Invoke method
    page = client.get(INFO)

    # Asserts
    assert "Tu contraseña no se le enseña a nadie" in page.text
    assert ("Cerrar sesión" in page.text) == has_menu
    assert ("Volver a la entrada" in page.text) != has_menu


def test_about_shows_the_version_that_is_installed(app):
    # Data
    client = browser(app)
    compose = (Path(__file__).parent.parent / "compose.yaml").read_text()

    # Invoke method
    page = client.get("/acerca-de")

    # Asserts
    assert f"Versión {VERSION}<" in page.text
    assert f"/primer:{VERSION}\n" in compose


@pytest.mark.parametrize(("typed", "shown"), [(" Ana ", "Ana"), ("A" * 50, "A" * 40), ("", "Sin nombre")])
def test_users_can_change_their_name(app, store, typed, shown):
    # Data
    client = browser(app)

    # Invoke method
    page = client.post(PROFILE, data={"name": typed}, follow_redirects=True)
    browser(app)
    panel = browser(app, ADMIN).get(PANEL)

    # Asserts
    assert "Hemos guardado tu nombre" in page.text
    assert f"<strong>{shown}</strong>" in page.text
    assert f"<h2>{store.user(ANA)['name'] or ANA}</h2>" in panel.text


def test_the_filter_is_remembered_until_it_is_removed(app):
    # Data
    client = browser(app)

    def offered(*class_types):
        """Send the filter and return whether OPEN and WOD are offered."""
        page = client.post("/filtro", data={"day": MONDAY, "class_type": list(class_types)}, follow_redirects=True)
        return "Programar OPEN" in page.text, "Programar WOD" in page.text

    # Invoke method
    only_wod = offered("WOD")
    next_visit = client.get(HOME, query_string={"dia": MONDAY})
    both = offered("OPEN", "WOD")
    everything = offered()

    # Asserts
    assert only_wod == (False, True)
    assert "Filtrar: WOD" in next_visit.text
    assert "Programar OPEN" not in next_visit.text
    assert (both, everything) == ((True, True), (True, True))


def test_a_chosen_type_that_disappears_is_ignored(app):
    # Data
    client = browser(app)

    # Invoke method
    page = client.post("/filtro", data={"day": MONDAY, "class_type": "YOGA"}, follow_redirects=True)

    # Asserts
    assert "Programar OPEN" in page.text


def test_class_types_have_their_own_color():
    # Invoke method
    unknown = hue("YOGA")

    # Asserts
    assert hue("WOD") != hue("OPEN")
    assert unknown == hue("YOGA")
    assert 0 <= unknown < 360


@pytest.mark.parametrize("error", [RuntimeError("roto"), None])
def test_the_app_closes_if_a_task_that_never_ends_does(error):
    # Data
    task = Mock(side_effect=error)

    # Mock methods
    with patch("web.os._exit") as close:
        # Invoke method
        run_or_exit(task)

    # Asserts
    close.assert_called_once_with(1)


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
    tasks = [call.kwargs["args"][0].__qualname__ for call in thread.call_args_list]
    assert tasks == ["Watcher.run", "Booker.run", "Sender.run"]
    assert thread.return_value.start.call_count == 3
    options = serve.call_args.kwargs
    assert (options["port"], options["max_request_body_size"]) == (8000, MAX_BODY_BYTES)
    assert options["threads"] > MAX_WAITING_FOR_AIMHARDER
    assert options["ident"] is None
    assert not logging.getLogger("urllib3").isEnabledFor(logging.DEBUG)


@pytest.mark.parametrize(
    ("starts_at", "penalized", "trying"),
    [
        (NOW + OPENS_BEFORE, False, True),
        (NOW + OPENS_BEFORE + timedelta(minutes=1), False, False),
        (NOW + PENALTY_LASTS + timedelta(hours=1), True, False),
    ],
    ids=["open", "not open yet", "waiting for the penalty to end"],
)
def test_shows_which_classes_are_being_booked(app, store, starts_at, penalized, trying):
    # Data
    client = browser(app)
    store.add_request(1, WOD_ID, "WOD", starts_at)
    if penalized:
        penalize(store, store.pending(starts_at, NOW)[0], NOW, "Penalización en curso")

    # Invoke method
    page = client.get(MY_CLASSES).text

    # Asserts
    assert ("Reservando…" in page) == trying
    assert ('class="spinner"' in page) == trying
    assert "Quitar WOD" in page


def test_an_open_class_shows_in_the_schedule_that_it_is_being_booked(app):
    # Data
    client = browser(app)

    # Invoke method
    page = client.post(
        REQUESTS, query_string={"dia": NOW.date()}, data={"day": NOW.date(), "class_id": WOD_ID}, follow_redirects=True
    ).text

    # Asserts
    assert "Reservando…" in page
    assert 'class="spinner"' in page
    assert "Reservar WOD" not in page


def test_the_page_notices_that_a_class_starts_being_booked(app, store):
    # Data
    client = browser(app)
    store.add_request(1, WOD_ID, "WOD", NOW + OPENS_BEFORE + timedelta(seconds=1))
    before = client.get(CHANGES).text

    # Mock methods
    with patch("web.box_now", return_value=NOW + timedelta(seconds=1)):
        # Invoke method
        after = client.get(CHANGES).text

    # Asserts
    assert after != before


@pytest.mark.parametrize(
    ("now", "action"),
    [
        (STARTS - OPENS_BEFORE, "Reservar"),
        (STARTS - OPENS_BEFORE - timedelta(seconds=1), "Programar"),
    ],
    ids=["open", "not open yet"],
)
def test_the_button_tells_whether_the_class_is_open(app, now, action):
    # Data
    client = browser(app)

    # Mock methods
    with patch("web.box_now", return_value=now):
        # Invoke method
        page = client.get(HOME, query_string={"dia": MONDAY}).text

    # Asserts
    assert re.findall("(Reservar|Programar) WOD", page) == [action]
    assert ('class="later" name="class_id" value="2"' in page) == (action == "Programar")


def test_the_page_notices_that_a_class_opens_although_nobody_asked_for_it(app):
    # Data
    client = browser(app)

    # Mock methods
    with patch("web.box_now") as clock:
        # Invoke method
        states = []
        for seconds in (-2, -1, 0):
            clock.return_value = STARTS - OPENS_BEFORE + timedelta(seconds=seconds)
            states.append(client.get(CHANGES).text)

    # Asserts
    assert states[0] == states[1] != states[2]


def events(store):
    """Return what has been recorded, the oldest first."""
    return [(item["event"], item["username"], item["affected"]) for item in reversed(store.accesses())]


@pytest.mark.parametrize("action", ["bloquear", "desbloquear", "borrar"])
@pytest.mark.parametrize("username", [ADMIN, "nadie@box.es"])
def test_the_admin_cannot_act_on_themselves_or_on_who_is_not_there(app, store, action, username):
    # Data
    admin = browser(app, ADMIN)

    # Invoke method
    answer = admin.post(f"/admin/usuarios/{action}", data={"username": username})

    # Asserts
    assert answer.status_code == 400
    assert not store.user(ADMIN)["blocked"]


def test_the_admin_sees_who_enters_and_who_tries_to(app, store, aimharder):
    # Data
    admin = browser(app, ADMIN)
    browser(app)
    stranger = app.test_client()

    # Invoke method
    admin.post("/admin/usuarios/bloquear", data={"username": ANA})
    stranger.post(SIGN_IN, data={"username": ANA, "password": "buena"})
    admin.post("/admin/usuarios/desbloquear", data={"username": ANA})
    aimharder.side_effect = LoginError("mal")
    stranger.post(SIGN_IN, data={"username": ANA, "password": "mala"}, environ_base={"REMOTE_ADDR": "8.8.8.8"})
    stranger.post(SIGN_IN, data={"username": "mi-contraseña", "password": "x"})
    page = admin.get(LOG, query_string={"ver": "accesos"}).text
    before = events(store)
    admin.post("/admin/usuarios/borrar", data={"username": ANA})

    # Asserts
    assert before == [
        ("entered", ADMIN, None),
        ("entered", ANA, None),
        ("user_blocked", ADMIN, ANA),
        ("blocked", ANA, None),
        ("user_unblocked", ADMIN, ANA),
        ("rejected", ANA, None),
    ]
    for text in ("Contraseña incorrecta", "Desde 8.8.8.8", f"Ha bloqueado a {ANA}"):
        assert text in page
    assert "mi-contraseña" not in page
    # Nothing is left of a deleted user.
    assert events(store) == [("entered", ADMIN, None), ("user_deleted", ADMIN, None)]


def test_signs_in_even_if_the_access_cannot_be_recorded(app, store):
    # Mock methods
    with patch.object(store, "log_access", side_effect=sqlite3.OperationalError("disk full")):
        # Invoke method
        client = browser(app)

    # Asserts
    assert client.get(HOME).status_code == 200


def test_every_answer_tells_the_browser_what_not_to_do(app):
    # Data
    client = browser(app)

    # Invoke method
    answers = [client.get(path) for path in (HOME, "/no-existe", "/static/style.css", CHANGES)]

    # Asserts
    for answer in answers:
        assert "default-src 'none'" in answer.headers["Content-Security-Policy"]
        assert "frame-ancestors 'none'" in answer.headers["Content-Security-Policy"]
        assert answer.headers["Strict-Transport-Security"] == "max-age=31536000; includeSubDomains"
        assert answer.headers["X-Content-Type-Options"] == "nosniff"
    assert [answer.headers["Cache-Control"] == "no-store" for answer in answers] == [True, True, False, True]


def with_old_name(app, value):
    """Browser with only the cookie of version 1.18."""
    client = app.test_client()
    client.environ_base["wsgi.url_scheme"] = "https"
    client.set_cookie(OLD_COOKIE, value, secure=True)
    return client


def test_the_cookie_changes_its_name_without_signing_in_again(app):
    # Data
    client = with_old_name(app, browser(app).get_cookie(COOKIE).value)

    # Invoke method
    pages = [client.get(HOME) for _ in range(2)]
    cookies = client.get_cookie(OLD_COOKIE), client.get_cookie(COOKIE)
    client.post("/salir")

    # Asserts
    assert [page.status_code for page in pages] == [200, 200]
    assert cookies[0] is None
    assert (cookies[1].secure, cookies[1].http_only, cookies[1].path) == (True, True, "/")
    assert client.get(HOME).location == SIGN_IN


def test_a_false_cookie_with_the_old_name_is_ignored_and_removed(app):
    # Data
    client = with_old_name(app, "falsa")

    # Invoke method
    answer = client.get(HOME)

    # Asserts
    assert answer.location == SIGN_IN
    assert client.get_cookie(OLD_COOKIE) is None


def test_changing_the_key_does_not_close_the_sessions(app, store, watcher):
    # Data
    client = browser(app)
    changing = create_app(store, watcher, "nueva", ["clave"])
    finished = create_app(store, watcher, "nueva")
    before = copy_cookie(changing, client)

    # Invoke method
    with patch("web.box_now", return_value=NOW + timedelta(minutes=1)):
        during = before.get(HOME)
    after = copy_cookie(finished, before).get(HOME)
    not_renewed = copy_cookie(finished, client).get(HOME)

    # Asserts
    assert [during.status_code, after.status_code] == [200, 200]
    assert not_renewed.location == SIGN_IN


FIXED = "/clases-fijas"
WOD_SLOT = {"weekday": 0, "hour": "19:00", "class_name": "WOD"}


def fix(client, path=FIXED, **changes):
    """Fix the WOD of Monday, or drop it, and return the page that follows."""
    return client.post(path, data={**WOD_SLOT, **changes}, follow_redirects=True)


def test_a_fixed_class_is_planned_shown_and_dropped(app):
    # Data
    client = browser(app)

    # Invoke method
    fixed = fix(client)
    mine = client.get(MY_CLASSES)
    question = client.get("/reservas/1/quitar")
    client.post("/reservas/1/quitar", data={"every_week": 1})

    # Asserts
    assert "La próxima, el lunes 11/01" in fixed.text
    assert "Programada · Fija cada lunes" in mine.text
    assert "Quitar todos los lunes" in question.text
    assert "Todavía no tienes clases" in client.get(MY_CLASSES).text
    assert "Fija cada" not in client.get(FIXED).text


def test_dropping_a_fixed_class_tells_which_places_are_kept(app, store):
    # Data
    client = browser(app)
    fix(client)
    set_status(store, 1, "booked")

    # Invoke method
    page = fix(client, f"{FIXED}/quitar")

    # Asserts
    assert "no hemos cancelado la del 11/01" in page.text


def test_only_what_can_be_dropped_is_asked_about(app, store):
    # Data
    client = browser(app)
    ask(client)
    not_fixed = client.get("/reservas/1/quitar")
    fix(client)
    set_status(store, 1, "booked")

    # Invoke method
    booked = client.get("/reservas/1/quitar")
    unknown = client.get("/reservas/99/quitar")

    # Asserts
    assert [answer.status_code for answer in (not_fixed, booked, unknown)] == [302] * 3


def test_there_is_a_limit_of_fixed_classes(app, store):
    # Data
    client = browser(app)
    user_id = store.user(ANA)["id"]
    for n in range(MAX_FIXED - 1):
        store.fix_class(user_id, Slot(1, f"{n:02}:00", "WOD"))

    # Invoke method
    last = fix(client)
    again = fix(client)
    another = fix(client, hour="10:00", class_name="OPEN")

    # Asserts
    assert TOO_MANY_FIXED not in last.text + again.text
    assert TOO_MANY_FIXED in another.text
    assert len(store.fixed_classes(user_id)) == MAX_FIXED


def test_a_class_out_of_the_typical_week_is_not_fixed(app, store):
    # Data
    client = browser(app)

    # Invoke method
    page = fix(client, weekday=6)
    impossible = fix(client, weekday="x")

    # Asserts
    assert "Esa clase ya no está en el horario" in page.text
    assert impossible.status_code == 400
    assert store.fixed_classes(store.user(ANA)["id"]) == []


def test_the_typical_week_is_asked_for_if_it_has_not_been_read(app, store, watcher):
    # Data
    client = browser(app)
    store.schedules.clear()

    # Invoke method
    page = client.get(FIXED)

    # Asserts
    assert "El horario se está cargando" in page.text
    assert ANA in watcher.waiting


def test_the_filter_of_the_fixed_classes(app):
    # Data
    client = browser(app)

    # Invoke method
    page = client.post("/filtro", data={"day": 0, "fixed": 1, "class_type": "WOD"}, follow_redirects=True)

    # Asserts
    assert "Fijar WOD cada lunes a las 19:00" in page.text
    assert "Fijar OPEN" not in page.text


def turn_on(client, **changes):
    """Turn on the notices of a device."""
    return client.post(DEVICE, data={**Device(Mock(host="box"), "a").data, "endpoint": ENDPOINT, **changes})


def test_turning_the_notices_on_and_off(app, store):
    # Data
    client = browser(app)

    # Invoke method
    answers = [turn_on(client, first="1").status_code, turn_on(client).status_code]
    during = client.get(PROFILE).text
    notices = store.due_notices(NOW, NOW)
    answers.append(client.post(f"{DEVICE}/quitar").status_code)

    # Asserts
    assert answers == [204, 204, 204]
    assert f'data-endpoint="{ENDPOINT}"' in during
    assert [(n.title, n.body, n.page) for n in notices] == [
        ("Avisos activados", "Te avisaremos aquí de tus clases.", PROFILE)
    ]
    assert 'data-endpoint=""' in client.get(PROFILE).text


@pytest.mark.parametrize("changes", [{"endpoint": "https://example.com/a"}, {"p256dh": "a"}, {"auth": "AAAA"}])
def test_a_device_that_is_not_valid_is_rejected(app, changes):
    # Data
    client = browser(app)

    # Invoke method
    answer = turn_on(client, **changes)

    # Asserts
    assert answer.status_code == 400
    assert 'data-endpoint=""' in client.get(PROFILE).text


def test_the_notices_cannot_be_turned_on_all_the_time(app):
    # Data
    client = browser(app)

    # Invoke method
    codes = [turn_on(client).status_code for _ in range(MAX_ACTIVATIONS + 1)]

    # Asserts
    assert codes == [204] * MAX_ACTIVATIONS + [429]


def test_the_script_of_the_notices_is_for_everyone(app):
    # Invoke method
    answer = app.test_client().get("/recibir-avisos")

    # Asserts
    assert answer.status_code == 200
    assert answer.mimetype == "text/javascript"
    assert answer.headers["Cache-Control"] == "no-store"


def test_the_admin_is_told_about_the_users_that_are_new(app, store):
    # Data
    turn_on(browser(app, ADMIN))

    # Invoke method
    with patch("booker.box_now", return_value=NOW):
        for _ in range(2):
            browser(app, LUIS)

    # Asserts
    assert [(n.username, n.title, n.page) for n in store.due_notices(NOW, NOW)] == [
        (ADMIN, "Hay un usuario nuevo", PANEL)
    ]


def undo(client, page):
    """Press the button "Deshacer" of a page and return the page that follows, or nothing if there is no button."""
    form = re.search(r'<form method="post" action="([^"]+)">((?:(?!</form>).)*)<button>Deshacer', page.text, re.DOTALL)
    if not form:
        return None
    data = dict(re.findall(r'name="(\w+)" value="([^"]*)"', form[2]))
    return client.post(html.unescape(form[1]), data=data, follow_redirects=True)


def told(page):
    """Return the text of the notice over the bar."""
    # The last one is the empty one that the browser fills in.
    return re.findall(r'<div class="toast" role="alert">\s*<p>(.*?)</p>', page.text)[0]


def asked(store):
    """Return the days of the classes of Ana, with their statuses."""
    return [(f"{r['starts_at']:%d/%m}", r["status"]) for r in store.user_requests(store.user(ANA)["id"], NOW)]


@pytest.mark.parametrize("path", [REQUESTS, f"{REQUESTS}?dia={MONDAY}"])
def test_programming_and_dropping_a_class_can_be_undone(app, store, path):
    # Data
    client = browser(app)
    day = path.partition("?")[2]

    # Invoke method
    programmed = client.post(path, data={"day": MONDAY, "class_id": WOD_ID}, follow_redirects=True)
    undone = undo(client, programmed)
    after_undoing = asked(store)
    ask(client)
    dropped = client.post(f"/reservas/1/quitar?{day}", follow_redirects=True)
    after_dropping = asked(store)
    recovered = undo(client, dropped)

    # Asserts
    assert [told(programmed), told(dropped)] == ["WOD programada.", "WOD quitada."]
    assert [told(undone), told(recovered)] == ["", ""]
    assert after_undoing == after_dropping == []
    assert asked(store) == [("11/01", "pending")]
    # It stays in the page of the button.
    assert ("<h1>Horario</h1>" if day else "<h1>Mis clases</h1>") in recovered.text


def test_a_class_that_is_booked_at_once_is_not_told_as_programmed(app):
    # Data
    client = browser(app)

    # Invoke method
    page = ask(client, day=NOW.date().isoformat())

    # Asserts
    assert told(page) == ""
    assert "Reservando…" in page.text


@pytest.mark.parametrize("status", ["booked", "waitlisted"])
def test_undoing_too_late_says_that_the_class_is_already_booked(app, store, status):
    # Data
    client = browser(app)
    page = ask(client)
    set_status(store, 1, status)

    # Invoke method
    answer = undo(client, page)

    # Asserts
    assert told(answer) == ALREADY_BOOKED[status]
    assert asked(store) == [("11/01", status)]


@pytest.mark.parametrize("reason", ["failed", "penalty"])
def test_a_class_that_would_be_tried_at_once_is_dropped_without_undoing(app, store, reason):
    # Data
    client = browser(app)
    ask(client)
    if reason == "failed":
        set_status(store, 1, "failed")
    else:
        penalize(store, store.pending(STARTS, NOW)[0], NOW, "Penalización")

    # Invoke method
    page = client.post("/reservas/1/quitar", follow_redirects=True)

    # Asserts
    assert told(page) == "WOD quitada."
    assert undo(client, page) is None


def test_fixing_and_dropping_a_fixed_class_can_be_undone(app, store):
    # Data
    client = browser(app)

    # Invoke method
    fixed = fix(client)
    undo(client, fixed)
    after_undoing = asked(store)
    fix(client)
    dropped = fix(client, f"{FIXED}/quitar")
    after_dropping = asked(store)
    recovered = undo(client, dropped)

    # Asserts
    assert [told(fixed), told(dropped)] == ["WOD fijada todos los lunes.", "WOD ya no es fija."]
    assert after_undoing == after_dropping == []
    assert asked(store) == [("11/01", "pending")]
    assert "Fija cada lunes" in recovered.text


def test_dropping_every_week_is_undone_without_leaving_the_page(app, store):
    # Data
    client = browser(app)
    fix(client)
    page = client.post("/reservas/1/quitar", data={"every_week": 1}, follow_redirects=True)

    # Invoke method
    recovered = undo(client, page)

    # Asserts
    assert "<h1>Mis clases</h1>" in recovered.text
    assert "Programada · Fija cada lunes" in recovered.text


def test_fixing_a_class_already_asked_for_cannot_be_undone(app, store):
    # Data
    client = browser(app)
    ask(client)

    # Invoke method
    page = fix(client)

    # Asserts
    # Undoing it would also drop the class of that day, which was asked for before.
    assert undo(client, page) is None
    assert asked(store) == [("11/01", "pending")]


@pytest.mark.parametrize("change", ["dropped day", "failed"])
def test_a_fixed_class_is_not_recovered_if_it_would_not_be_as_before(app, store, change):
    # Data
    client = browser(app)
    fix(client)
    if change == "failed":
        set_status(store, 1, "failed")
    else:
        client.post("/reservas/1/quitar", follow_redirects=True)

    # Invoke method
    page = fix(client, f"{FIXED}/quitar")

    # Asserts
    assert told(page) == "WOD ya no es fija."
    assert undo(client, page) is None


def test_what_undoes_a_button_is_not_kept_with_what_the_user_was_told(app, store):
    # Invoke method
    ask(browser(app))

    # Asserts
    [details] = [s[-1] for s in steps(store) if "site.add_request" in s]
    assert details["told"] == ["WOD programada."]


@pytest.mark.parametrize(
    ("places", "text"),
    [
        ({"ocupation": 0}, "BOX 6 • Quedan 18 de 18 plazas"),
        ({"ocupation": 17}, "BOX 6 • Queda 1 de 18 plazas"),
        ({"ocupation": 18}, "BOX 6 • Llena. Te apuntaremos en la lista de espera si hay sitio"),
        ({"ocupation": 20}, "BOX 6 • Llena"),
        ({"ocupation": None}, "<small>BOX 6</small>"),
        ({"limit": "muchas"}, "<small>BOX 6</small>"),
    ],
)
def test_the_schedule_says_how_many_places_are_left(app, store, places, text):
    # Data
    client = browser(app)
    item = {**box_class(WOD_ID, "19", "WOD"), "boxName": "The Monkey box / BOX 6", **places}
    store.save_schedule(ANA, {NOW.date(): [item]}, NOW)

    # Invoke method
    page = client.get(HOME)

    # Asserts
    assert text in page.text


def test_the_schedule_says_when_a_class_opens(app):
    # Invoke method
    page = browser(app).get(HOME, query_string={"dia": MONDAY})

    # Asserts
    assert "Se abre el viernes 08/01 a las 19:00" in page.text
    assert "plazas" not in page.text


def test_my_classes_start_with_the_next_place(app, store):
    # Data
    client = browser(app)
    ask(client, day=NOW.date().isoformat())
    without_places = client.get(MY_CLASSES)
    ask(client)
    set_status(store, 2, "booked")

    # Invoke method
    page = client.get(MY_CLASSES)

    # Asserts
    assert "Tus clases" in without_places.text
    assert "Tu próxima clase" not in without_places.text
    order = [page.text.index(t) for t in ("Tu próxima clase", "Lunes 11 de enero", "Las demás", "Hoy, lunes 4 de enero")]
    assert order == sorted(order)


@pytest.mark.parametrize(
    ("day", "text"),
    [
        (date(2027, 1, 4), "Hoy, lunes 4 de enero"),
        (datetime(2027, 1, 5, 0, 30), "Mañana, martes 5 de enero"),
        (date(2027, 2, 6), "Sábado 6 de febrero"),
    ],
)
def test_the_name_of_a_day(aimharder, day, text):
    # Invoke method and asserts
    assert day_name(day) == text


def test_the_classes_are_split_by_part_of_the_day():
    # Data
    early, late = {"starts_at": datetime(2027, 1, 4, 13, 59)}, {"starts_at": datetime(2027, 1, 4, 14, 0)}
    fixed = {"slot": Slot(0, "07:30", "WOD")}

    # Invoke method and asserts
    assert by_part([fixed, early, late]) == [("Por la mañana", [fixed, early]), ("Por la tarde", [late])]
    assert by_part([late]) == [("Por la tarde", [late])]
    assert by_part([]) == []


def test_there_is_no_bar_in_the_sign_in_page(app):
    # Data
    client = browser(app)

    # Invoke method
    page = client.get(SIGN_IN, query_string={"otra": 1})

    # Asserts
    assert 'class="tabs"' not in page.text
    assert 'class="tabs"' in client.get(HOME).text
