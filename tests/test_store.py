"""Tests of the database."""

import sqlite3
from datetime import datetime, timedelta

import pytest

from store import BOOKED, FAILED, PENDING

STARTS = datetime(2027, 1, 7, 7, 30)
CLASS_ID = 10
CLASS_NAME = "WOD"
PASSWORD = "clave"


def test_saving_a_user_again_updates_the_encrypted_password(store):
    # Data
    first_id = store.save_user("Ana@box.es ", "antigua")

    # Invoke method
    second_id = store.save_user("ana@box.es", PASSWORD)

    # Asserts
    user = store.user(first_id)
    assert second_id == first_id
    assert user["username"] == "ana@box.es"
    assert PASSWORD.encode() not in user["password"]
    assert store.fernet.decrypt(user["password"]).decode() == PASSWORD


def test_unknown_user(store):
    # Invoke method
    user = store.user(99)

    # Asserts
    assert user is None


def test_pending_puts_the_admin_first_and_respects_the_limit(store):
    # Data
    for username in ("ana", "luis", "Admin@box.es"):
        store.add_request(store.save_user(username, PASSWORD), CLASS_ID, CLASS_NAME, STARTS)
    store.add_request(1, CLASS_ID, CLASS_NAME, STARTS + timedelta(days=7))

    # Invoke method
    pending = store.pending(until=STARTS)

    # Asserts
    assert [r.username for r in pending] == ["admin@box.es", "ana", "luis"]
    assert {r.starts_at for r in pending} == {STARTS}


@pytest.mark.parametrize("status", [FAILED, BOOKED])
def test_asking_again_reopens_the_request(store, status):
    # Data
    user_id = store.save_user("ana", PASSWORD)
    store.add_request(user_id, CLASS_ID, CLASS_NAME, STARTS)
    store.finish(1, status, "motivo")

    # Invoke method
    store.add_request(user_id, CLASS_ID, CLASS_NAME, STARTS)

    # Asserts
    [request] = store.user_requests(user_id, since=STARTS)
    assert (request["status"], request["detail"]) == (PENDING, "")


def test_past_requests_are_not_listed(store):
    # Data
    user_id = store.save_user("ana", PASSWORD)
    store.add_request(user_id, CLASS_ID, CLASS_NAME, STARTS)

    # Invoke method
    requests = store.user_requests(user_id, since=STARTS + timedelta(minutes=1))

    # Asserts
    assert requests == []


@pytest.mark.parametrize(("owner", "status", "left"), [(1, PENDING, 0), (2, PENDING, 1), (1, BOOKED, 1)])
def test_only_own_pending_requests_are_removed(store, owner, status, left):
    # Data
    user_id = store.save_user("ana", PASSWORD)
    store.add_request(user_id, CLASS_ID, CLASS_NAME, STARTS)
    store.finish(1, status)

    # Invoke method
    store.remove_pending(owner, 1)

    # Asserts
    requests = store.user_requests(user_id, since=STARTS)
    assert len(requests) == left


def test_errors_roll_back_and_reach_the_caller(store):
    # Data
    user_id = store.save_user("ana", PASSWORD)

    # Asserts
    with pytest.raises(sqlite3.IntegrityError):
        store.add_request(user_id, CLASS_ID, None, STARTS)
    assert store.user_requests(user_id, since=STARTS) == []


def test_a_status_that_changed_meanwhile_is_not_overwritten(store):
    # Data
    user_id = store.save_user("ana", PASSWORD)
    store.add_request(user_id, CLASS_ID, CLASS_NAME, STARTS)
    [seen_pending] = store.active_requests(since=STARTS)
    store.finish(1, BOOKED)

    # Invoke method
    store.change_status(seen_pending, FAILED, "motivo")

    # Asserts
    [request] = store.user_requests(user_id, since=STARTS)
    assert (request["status"], request["detail"]) == (BOOKED, "")
