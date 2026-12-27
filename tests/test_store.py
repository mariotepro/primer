"""Tests of the database."""

import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from cryptography.fernet import Fernet

from conftest import ADMIN, box_class, penalize, set_status
from store import BOOKED, DOWNLOADED, FAILED, LOG_KEPT, LOG_SHOWN, PENALTY_LASTS, PENDING, SESSION_UNUSED, Store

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
    pending = store.pending(until=STARTS, now=STARTS)

    # Asserts
    assert [r.username for r in pending] == ["admin@box.es", "ana", "luis"]
    assert {r.starts_at for r in pending} == {STARTS}


@pytest.mark.parametrize("status", [FAILED, BOOKED])
def test_asking_again_reopens_the_request(store, status):
    # Data
    user_id = store.save_user("ana", PASSWORD)
    store.add_request(user_id, CLASS_ID, CLASS_NAME, STARTS)
    set_status(store, 1, status, "motivo")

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


@pytest.mark.parametrize(("owner", "status", "left"), [(1, PENDING, 0), (1, FAILED, 0), (2, PENDING, 1), (1, BOOKED, 1)])
def test_only_own_requests_without_a_place_are_removed(store, owner, status, left):
    # Data
    user_id = store.save_user("ana", PASSWORD)
    store.add_request(user_id, CLASS_ID, CLASS_NAME, STARTS)
    set_status(store, 1, status)

    # Invoke method
    store.remove_request(owner, 1)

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
    set_status(store, 1, BOOKED)

    # Invoke method
    store.change_status(seen_pending, FAILED, "motivo")

    # Asserts
    [request] = store.user_requests(user_id, since=STARTS)
    assert (request["status"], request["detail"]) == (BOOKED, "")


def test_a_penalty_does_not_postpone_the_request_that_gets_the_id_of_a_removed_one(store):
    # Data
    user_id = store.save_user("ana", PASSWORD)
    store.add_request(user_id, CLASS_ID, CLASS_NAME, STARTS)
    [request] = store.pending(until=STARTS, now=STARTS)
    store.remove_request(user_id, request.id)
    store.add_request(user_id, CLASS_ID + 1, CLASS_NAME, STARTS)

    # Invoke method
    postponed = penalize(store, request, STARTS - 2 * PENALTY_LASTS, "Penalización en curso")

    # Asserts
    assert not postponed
    assert store.user_requests(user_id, since=STARTS)[0]["retry_at"] is None


def test_failures_are_unseen_until_the_user_reads_them_or_asks_again(store):
    # Data
    ana, luis = store.save_user("ana", PASSWORD), store.save_user("luis", PASSWORD)
    for class_id in range(3):
        store.add_request(ana, class_id, CLASS_NAME, STARTS)
    for request in store.pending(until=STARTS, now=STARTS):
        store.finish(request, FAILED, "motivo")

    # Invoke method
    store.mark_seen(luis, [1])
    store.mark_seen(ana, [2])
    store.add_request(ana, 2, CLASS_NAME, STARTS)

    # Asserts
    assert [(f["id"], f["detail"]) for f in store.unseen_failures(ana)] == [(1, "motivo")]
    assert store.unseen_failures(luis) == []


@pytest.mark.parametrize(("again", "listed"), [(False, []), (True, [PENDING])], ids=["read", "asked again"])
def test_a_dropped_place_is_only_kept_until_the_user_knows(store, again, listed):
    # Data
    ana, luis = store.save_user("ana", PASSWORD), store.save_user("luis", PASSWORD)
    store.record_place("ana", CLASS_ID, CLASS_NAME, STARTS, BOOKED)
    [place] = store.active_requests(since=STARTS)

    # Invoke method
    store.drop_place(place, "motivo")
    store.mark_seen(luis, [place.id])
    told = [f["detail"] for f in store.unseen_failures(ana)]
    hidden = store.user_requests(ana, since=STARTS)
    if again:
        store.add_request(ana, CLASS_ID, CLASS_NAME, STARTS)
    store.mark_seen(ana, [place.id])

    # Asserts
    assert (told, hidden) == (["motivo"], [])
    assert store.unseen_failures(ana) == []
    assert [r["status"] for r in store.user_requests(ana, since=STARTS)] == listed


def test_a_dropped_place_that_comes_back_is_listed_again(store):
    # Data
    ana = store.save_user("ana", PASSWORD)
    store.record_place("ana", CLASS_ID, CLASS_NAME, STARTS, BOOKED)
    store.drop_place(store.active_requests(since=STARTS)[0], "motivo")

    # Invoke method
    store.record_place("ana", CLASS_ID, CLASS_NAME, STARTS, BOOKED)

    # Asserts
    assert store.unseen_failures(ana) == []
    assert [r["status"] for r in store.user_requests(ana, since=STARTS)] == [BOOKED]


def test_equal_answers_are_counted_and_deleted_with_the_user(store):
    # Data
    user_id = store.save_user("ana", PASSWORD)
    later = STARTS + timedelta(seconds=2)

    # Invoke method
    for username, moment, answer in (("ana", STARTS, "a"), ("ana", later, "a"), ("ana", later, "b"), ("x", later, "a")):
        store.save_answer(username, moment, "book", "7 20270107", answer)
    with store._transaction() as db:
        saved = [tuple(row) for row in db.execute("SELECT username, answer, first_at, last_at, times FROM answers")]
    store.delete_user(user_id)
    with store._transaction() as db:
        left = db.execute("SELECT count(*) FROM answers").fetchone()[0]

    # Asserts
    first, last = STARTS.isoformat(), later.isoformat()
    assert saved == [("ana", "a", first, last, 2), ("ana", "b", last, last, 1)]
    assert left == 0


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


def test_the_schedule_is_kept_after_a_restart(tmp_path):
    # Data
    path, key = str(tmp_path / "primer.db"), Fernet.generate_key().decode()
    classes = [box_class(CLASS_ID, "07", CLASS_NAME)]
    store = Store(path, key, ADMIN)
    store.save_user("ana", PASSWORD)
    store.save_schedule("ana", {STARTS.date(): classes}, STARTS)

    # Invoke method
    restarted = Store(path, key, ADMIN)

    # Asserts
    assert restarted.schedule("ana", STARTS.date()) == (classes, STARTS)
    assert restarted.schedule("ana", STARTS.date() + timedelta(days=1)) is None
    assert restarted.schedule("luis", STARTS.date()) is None


def test_the_shared_schedule_of_older_versions_is_deleted(tmp_path):
    # Data
    path, key = str(tmp_path / "old.db"), Fernet.generate_key().decode()
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE schedule (day TEXT PRIMARY KEY, classes TEXT NOT NULL, updated_at TEXT NOT NULL)")
        db.execute("INSERT INTO schedule VALUES (?, '[]', ?)", (STARTS.date().isoformat(), STARTS.isoformat()))

    # Invoke method
    updated = Store(path, key, ADMIN)

    # Asserts
    assert updated.schedules == {}
    with closing(sqlite3.connect(path)) as db:
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'schedule'").fetchone()


def test_the_schedule_is_deleted_with_its_user_and_does_not_come_back(tmp_path):
    # Data
    path, key = str(tmp_path / "primer.db"), Fernet.generate_key().decode()
    store = Store(path, key, ADMIN)
    for username in ("ana", "luis"):
        store.save_user(username, PASSWORD)
        store.save_schedule(username, {STARTS.date(): []}, STARTS)

    # Invoke method
    store.delete_user(1)
    # The watcher was reading it at that moment.
    store.save_schedule("ana", {STARTS.date(): []}, STARTS)

    # Asserts
    assert store.schedules.keys() == Store(path, key, ADMIN).schedules.keys() == {"luis"}


def test_requests_of_blocked_users_wait(store):
    # Data
    user_id = store.save_user("ana", PASSWORD)
    store.add_request(user_id, CLASS_ID, CLASS_NAME, STARTS)

    # Invoke method
    store.set_blocked(user_id, True)
    while_blocked = store.pending(until=STARTS, now=STARTS)
    store.set_blocked(user_id, False)
    after = store.pending(until=STARTS, now=STARTS)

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
    requests = store.pending(until=STARTS, now=STARTS)
    for request in requests:
        store.log_booking(STARTS, request, BOOKED, "")

    # Invoke method
    store.delete_user(ana)
    store.log_booking(STARTS, requests[0], BOOKED, "")

    # Asserts
    [entry] = store.log(bookings=True)
    assert (entry["username"], entry["class_name"], entry["starts_at"]) == ("luis", CLASS_NAME, STARTS)


def test_a_penalty_counts_from_the_first_time_and_only_delays_classes_after_it(store):
    # Data
    user_id = store.save_user("ana", PASSWORD)
    detected = STARTS - PENALTY_LASTS - timedelta(hours=1)
    for starts_at in (STARTS, STARTS + timedelta(days=1), detected + PENALTY_LASTS):
        store.add_request(user_id, CLASS_ID, CLASS_NAME, starts_at)
    first, second, too_soon = store.pending(until=STARTS + timedelta(days=1), now=detected)

    # Invoke method
    postponed = [
        penalize(store, first, detected, "penalización"),
        penalize(store, second, detected + timedelta(hours=5), "penalización"),
        penalize(store, too_soon, detected, "penalización"),
    ]

    # Asserts
    ends = detected + PENALTY_LASTS
    until = STARTS + timedelta(days=1)
    assert postponed == [True, True, False]
    assert store.pending(until, now=ends - timedelta(seconds=1)) == [too_soon]
    assert store.pending(until, now=ends) == [first, second, too_soon]


def test_a_new_penalty_starts_when_the_old_one_is_over(store):
    # Data
    store.add_request(store.save_user("ana", PASSWORD), CLASS_ID, CLASS_NAME, STARTS)
    [request] = store.pending(until=STARTS, now=STARTS)
    detected = STARTS - 2 * PENALTY_LASTS - timedelta(hours=1)

    # Invoke method
    penalize(store, request, detected, "")
    penalize(store, request, detected + PENALTY_LASTS, "")

    # Asserts
    [saved] = store.user_requests(1, since=STARTS)
    assert saved["retry_at"] == detected + 2 * PENALTY_LASTS


def test_requests_stop_waiting_when_the_penalty_ends_or_the_user_asks_again(store):
    # Data
    user_id = store.save_user("ana", PASSWORD)
    detected = STARTS - timedelta(days=3)

    for stop_waiting in (
        lambda: store.end_penalty("ana"),
        lambda: store.add_request(user_id, CLASS_ID, CLASS_NAME, STARTS),
    ):
        store.add_request(user_id, CLASS_ID, CLASS_NAME, STARTS)
        [request] = store.pending(until=STARTS, now=detected)
        penalize(store, request, detected, "")
        waiting = store.pending(until=STARTS, now=detected)

        # Invoke method
        stop_waiting()

        # Asserts
        assert waiting == []
        assert store.pending(until=STARTS, now=detected) == [request]


def test_sessions_are_not_stored_as_they_are_and_are_deleted_when_they_end(store):
    # Data
    opened = datetime(2027, 1, 4, 12, 0)
    store.save_user("ana", "buena")

    # Invoke method
    token = store.open_session("ana", opened)
    with store._transaction() as db:
        stored = [tuple(row) for row in db.execute("SELECT * FROM sessions")]
    store.open_session("ana", opened + SESSION_UNUSED)
    with store._transaction() as db:
        [(left,)] = db.execute("SELECT count(*) FROM sessions").fetchall()

    # Asserts
    assert token not in str(stored)
    assert left == 1


def test_a_new_encryption_key_closes_the_sessions_at_the_next_sign_in(store):
    # Data
    now = datetime(2027, 1, 4, 12, 0)
    store.save_user("ana", "buena")
    token = store.open_session("ana", now)
    store.fernet = Fernet(Fernet.generate_key())

    # Invoke method
    store.save_user("ana", "buena")

    # Asserts
    assert store.session_user("ana", token, now) is None


def test_changing_the_key_encrypts_everything_with_the_new_one(tmp_path):
    # Data
    path = str(tmp_path / "keys.db")
    old, new, lost = (Fernet.generate_key().decode() for _ in range(3))
    first = Store(path, old, admin=ADMIN)
    first.save_user(ADMIN, "buena")
    first.save_user("ana@box.es", "buena")
    Store(path, lost, admin=ADMIN).save_user("luis@box.es", "otra")

    # Invoke method
    Store(path, f"{new},{old}", admin=ADMIN)
    after = Store(path, new, admin=ADMIN)

    # Asserts
    assert after.fernet.decrypt(after.user("ana@box.es")["password"]) == b"buena"
    # The password of who was saved with an unknown key is not touched.
    assert Fernet(lost).decrypt(after.user("luis@box.es")["password"]) == b"otra"


def test_only_the_app_can_read_the_database(store):
    # Invoke method
    mode = Path(store.path).stat().st_mode & 0o777

    # Asserts
    assert mode == 0o600


def test_old_steps_those_that_do_not_fit_and_those_of_deleted_users_are_deleted(store):
    # Data
    now = datetime(2027, 1, 4)
    store.save_user(ADMIN, "buena")
    ana = store.save_user("ana@box.es", "buena")

    # Invoke method
    store.save_step(ADMIN, now - LOG_KEPT - timedelta(seconds=1), "user", "old", "")
    with patch("store.MAX_STEPS", 3):
        for number in range(4):
            store.save_step(ADMIN, now, "user", str(number), "")
    store.save_step("ana@box.es", now, "user", "hers", "")
    store.delete_user(ana)
    store.save_step("ana@box.es", now, "user", "late", "")

    # Asserts
    with store._transaction() as db:
        assert [row["action"] for row in db.execute("SELECT action FROM steps ORDER BY id")] == ["1", "2", "3"]


def test_old_accesses_and_those_that_do_not_fit_are_deleted(store):
    # Data
    now = datetime(2027, 1, 4)
    store.save_user(ADMIN, "buena")
    ana = store.save_user("ana@box.es", "buena")
    store.log_access(now - LOG_KEPT - timedelta(seconds=1), "rejected", ADMIN, "1.1.1.1")

    # Mock methods
    with patch("store.MAX_ACCESSES", 3):
        # Invoke method
        for number in range(6):
            # Those of a deleted user leave gaps in the numbers.
            store.log_access(now, "rejected", "ana@box.es" if number == 4 else ADMIN, f"8.8.8.{number}")
            if number == 4:
                store.delete_user(ana)

    # Asserts
    assert [item["address"] for item in store.accesses()] == ["8.8.8.5", "8.8.8.3", "8.8.8.2"]
