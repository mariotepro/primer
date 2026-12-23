"""Tests of the database."""

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta

import pytest
from cryptography.fernet import Fernet

from conftest import ADMIN
from store import BOOKED, DOWNLOADED, FAILED, LOG_KEPT, LOG_SHOWN, PENDING, Store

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
    user = store.user("ana@box.es")
    assert second_id == first_id
    assert user["username"] == "ana@box.es"
    assert PASSWORD.encode() not in user["password"]
    assert store.fernet.decrypt(user["password"]).decode() == PASSWORD


def test_unknown_user(store):
    # Invoke method
    user = store.user("nadie")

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


def test_databases_of_the_first_version_are_updated(tmp_path):
    # Data
    path = str(tmp_path / "old.db")
    key = Fernet.generate_key().decode()
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT NOT NULL UNIQUE, password BLOB NOT NULL)")
        db.execute("INSERT INTO users (username, password) VALUES ('ana', 'cifrada')")

    # Invoke method
    Store(path, key, ADMIN)
    user = Store(path, key, ADMIN).user("ana")

    # Asserts
    assert (user["password"], user["blocked"], user["last_seen"], user["name"]) == ("cifrada", 0, None, "")


def test_requests_of_blocked_users_wait(store):
    # Data
    user_id = store.save_user("ana", PASSWORD)
    store.add_request(user_id, CLASS_ID, CLASS_NAME, STARTS)

    # Invoke method
    store.set_blocked(user_id, True)
    while_blocked = store.pending(until=STARTS)
    store.set_blocked(user_id, False)
    after = store.pending(until=STARTS)

    # Asserts
    assert while_blocked == []
    assert len(after) == 1


def test_deleting_a_user_only_deletes_their_requests(store):
    # Data
    ana, luis = store.save_user("ana", PASSWORD), store.save_user("luis", PASSWORD)
    for user_id in (ana, luis):
        store.add_request(user_id, CLASS_ID, CLASS_NAME, STARTS)

    # Invoke method
    store.delete_user(ana)

    # Asserts
    assert store.user("ana") is None
    assert store.user_requests(ana, since=STARTS) == []
    assert len(store.user_requests(luis, since=STARTS)) == 1


def test_the_admin_cannot_be_blocked_or_deleted(store):
    # Data
    admin_id = store.save_user(ADMIN, PASSWORD)
    store.add_request(admin_id, CLASS_ID, CLASS_NAME, STARTS)

    # Invoke method
    store.set_blocked(admin_id, True)
    store.delete_user(admin_id)

    # Asserts
    assert store.user(ADMIN)["blocked"] == 0
    assert len(store.user_requests(admin_id, since=STARTS)) == 1


def test_the_log_keeps_the_latest_days_and_shows_the_newest_first(store):
    # Data
    store.save_user("ana", PASSWORD)
    old, recent = STARTS - LOG_KEPT - timedelta(seconds=1), STARTS - LOG_KEPT

    # Invoke method
    for moment in (old, recent, STARTS):
        store.log_download(moment, "ana", DOWNLOADED, "")

    # Asserts
    assert [entry["happened_at"] for entry in store.log(bookings=False)] == [STARTS, recent]


def test_the_log_shows_a_limited_number_of_entries(store):
    # Data
    store.save_user("ana", PASSWORD)

    # Invoke method
    for _ in range(LOG_SHOWN + 1):
        store.log_download(STARTS, "ana", DOWNLOADED, "")

    # Asserts
    assert len(store.log(bookings=False)) == LOG_SHOWN


def test_deleting_a_user_deletes_their_log_and_nothing_is_added_later(store):
    # Data
    ana, luis = store.save_user("ana", PASSWORD), store.save_user("luis", PASSWORD)
    for user_id in (ana, luis):
        store.add_request(user_id, CLASS_ID, CLASS_NAME, STARTS)
    requests = store.pending(until=STARTS)
    for request in requests:
        store.log_booking(STARTS, request, BOOKED, "")

    # Invoke method
    store.delete_user(ana)
    store.log_booking(STARTS, requests[0], BOOKED, "")

    # Asserts
    [entry] = store.log(bookings=True)
    assert (entry["username"], entry["class_name"], entry["starts_at"]) == ("luis", CLASS_NAME, STARTS)
