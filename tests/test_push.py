"""Tests of the sending of notices, with the services of the browsers mocked."""

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest
import requests
from cryptography.fernet import Fernet
from fake_push import Device
from py_vapid import Vapid02

from push import RETRY_AFTER, SIGNATURE_LASTS, Sender, is_device, public_key, signer
from store import MAX_DEVICES, NOTICE_LASTS, SESSION_UNUSED, Store

NOW = datetime(2027, 1, 4, 12, 0)
ANA = "ana@box.es"
GOOGLE = "https://fcm.googleapis.com/fcm/send/abc"
NOTICE = ("Clase reservada", "WOD", "/mis-clases")


class Service:
    """Address of the simulated service, only for the keys of its devices."""

    host = "box"


@pytest.fixture
def post():
    """Mocked network, which accepts everything, with the clock stopped."""
    with patch("push.requests.post") as call, patch("push.box_now", return_value=NOW):
        call.return_value.status_code = 201
        yield call


def turn_on(store, endpoint=GOOGLE):
    """Open a session with a device, and return its token."""
    signer(store)
    store.save_user(ANA, "buena")
    token = store.open_session(ANA, NOW)
    data = Device(Service, "phone").data
    store.save_device(ANA, token, endpoint, data["p256dh"], data["auth"])
    return token


def send(sender):
    """Send what is waiting."""
    with ThreadPoolExecutor() as pool:
        sender.send_due(pool)


@pytest.mark.parametrize(
    ("endpoint", "expected"),
    [
        (GOOGLE, True),
        ("https://updates.push.services.mozilla.com/wpush/v2/a", True),
        ("https://web.push.apple.com/a", True),
        ("https://wns2-par02p.notify.windows.com/w/?token=a", True),
        ("https://web.push.apple.com/" + "a" * 1000, True),
        ("https://web.push.apple.com/" + "a" * 1001, False),
        ("http://fcm.googleapis.com/a", False),
        ("https://fcm.googleapis.com:8080/a", False),
        ("https://fcm.googleapis.com@example.com/a", False),
        ("https://example.com@web.push.apple.com/a", False),
        ("https://fcm.googleapis.com.example.com/a", False),
        ("https://example.com/.push.apple.com", False),
        ("https://example.com?.push.apple.com", False),
        ("https://example.com\\.push.apple.com", False),
        ("https://push.apple.com.example.com/a", False),
        ("https://localhost/a", False),
        ("https://192.168.1.1/a", False),
        ("https://[::1/a", False),
        ("//fcm.googleapis.com/a", False),
        ("", False),
    ],
)
def test_only_the_services_of_the_browsers_are_called(endpoint, expected):
    # Data
    data = Device(Service, "phone").data

    # Invoke method
    accepted = is_device(endpoint, data["p256dh"], data["auth"])

    # Asserts
    assert accepted == expected


def test_a_notice_is_signed_and_sent_only_once(store, post):
    # Data
    turn_on(store)
    sender = Sender(store)
    store.add_notice(ANA, NOW, *NOTICE)

    # Invoke method
    send(sender)
    send(sender)

    # Asserts
    [call] = post.call_args_list
    headers = call.kwargs["headers"]
    assert call.args == (GOOGLE,)
    assert not call.kwargs["allow_redirects"]
    assert headers["TTL"] == "43200"
    assert Vapid02.verify(headers["Authorization"])
    assert public_key(signer(store)) in headers["Authorization"]


@pytest.mark.parametrize("problem", [429, 500, requests.Timeout(), RuntimeError()])
def test_a_notice_that_fails_waits_and_is_given_up_in_the_end(store, post, problem):
    # Data
    turn_on(store)
    sender = Sender(store)
    store.add_notice(ANA, NOW, *NOTICE)
    if isinstance(problem, int):
        post.return_value.status_code = problem
    else:
        post.side_effect = problem

    # Invoke method
    tries = []
    for wait in (timedelta(), RETRY_AFTER / 2, RETRY_AFTER, NOTICE_LASTS, 2 * NOTICE_LASTS):
        with patch("push.box_now", return_value=NOW + wait):
            send(sender)
        tries.append(post.call_count)

    # Asserts
    assert tries == [1, 1, 2, 2, 2]


@pytest.mark.parametrize(("code", "is_kept"), [(201, True), (400, True), (403, True), (404, False), (410, False)])
def test_a_final_answer_ends_the_notice_or_the_device(store, post, code, is_kept):
    # Data
    token = turn_on(store)
    store.add_notice(ANA, NOW, *NOTICE)
    post.return_value.status_code = code

    # Invoke method
    send(Sender(store))

    # Asserts
    assert (store.device(token) == GOOGLE) == is_kept
    assert store.due_notices(NOW + RETRY_AFTER, NOW) == []
    with store._transaction() as db:
        [step] = db.execute("SELECT detail FROM steps WHERE action = 'notice'").fetchall()
    assert json.loads(step["detail"]) == {"title": NOTICE[0], "code": code}


def test_the_signature_of_a_service_is_kept_for_a_while(store):
    # Data
    sender = Sender(store)

    # Invoke method
    with patch("push.time.time", side_effect=lambda: moment):
        moment = 1_000_000
        first, other = sender._signature(GOOGLE), sender._signature("https://web.push.apple.com/a")
        moment += SIGNATURE_LASTS - 1
        same = sender._signature(GOOGLE)
        moment += 1
        renewed = sender._signature(GOOGLE)

    # Asserts
    assert first == same
    assert len({str(one) for one in (first, other, renewed)}) == 3


def test_a_database_that_fails_does_not_stop_it(store):
    # Data
    sender = Sender(store)

    # Invoke method
    with (
        patch.object(store, "due_notices", side_effect=sqlite3.OperationalError) as read,
        patch("push.time.sleep", side_effect=[None, KeyboardInterrupt]),
        pytest.raises(KeyboardInterrupt),
    ):
        sender.run()

    # Asserts
    assert read.call_count == 2


def test_the_key_is_kept_when_that_of_the_app_changes_and_renewed_if_it_is_lost(tmp_path):
    # Data
    old, new, other = (Fernet.generate_key().decode() for _ in range(3))
    path = str(tmp_path / "primer.db")
    token = turn_on(Store(path, old, ANA))
    key = public_key(signer(Store(path, old, ANA)))

    # Invoke method
    changed = Store(path, f"{new},{old}", ANA)
    kept = public_key(signer(changed)), changed.device(token)
    lost = Store(path, other, ANA)
    renewed = public_key(signer(lost))

    # Asserts
    assert kept == (key, GOOGLE)
    assert renewed != key
    assert lost.device(token) == ""


def test_only_the_last_devices_with_an_open_session_are_told(store, post):
    # Data
    for number in range(MAX_DEVICES + 1):
        turn_on(store, f"{GOOGLE}{number}")
    sender = Sender(store)

    # Invoke method
    store.add_notice(ANA, NOW, *NOTICE)
    send(sender)
    store.add_notice(ANA, NOW + SESSION_UNUSED, *NOTICE)
    send(sender)

    # Asserts
    assert post.call_count == MAX_DEVICES


@pytest.mark.parametrize(("name", "shown"), [("", ANA), ("Ana", "Ana")])
def test_who_shares_a_device_is_named(store, name, shown):
    # Data
    turn_on(store)
    luis = store.save_user("luis@box.es", "buena")
    data = Device(Service, "phone").data
    store.save_device("luis@box.es", store.open_session("luis@box.es", NOW), GOOGLE, data["p256dh"], data["auth"])
    store.rename_user(1, name)
    store.add_notice(ANA, NOW, *NOTICE)

    # Invoke method
    [shared] = store.due_notices(NOW, NOW)
    store.delete_user(luis)
    [alone] = store.due_notices(NOW, NOW)

    # Asserts
    assert (shared.name, alone.name) == (shown, "")
