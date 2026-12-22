from datetime import datetime, timedelta

import pytest
import requests
from cryptography.fernet import Fernet

from aimharder import BOOKED, FULL, TOO_EARLY, WAITLISTED, LoginError, SessionExpired
from booker import Booker
from store import Store

STARTS = datetime(2027, 1, 7, 7, 30)
OPENS = datetime(2027, 1, 4, 7, 30)
CLASS_ID = 10


class FakeBox:
    """AimHarder simulado: el reloj solo avanza al esperar."""

    def __init__(self, now=OPENS - timedelta(seconds=30), opens=OPENS, places=10):
        self.time, self.opens, self.places = now, opens, places
        self.booked, self.calls, self.failures = {}, [], []

    def now(self):
        return self.time

    def sleep(self, seconds):
        self.time += timedelta(seconds=seconds)

    def login(self, username, password):
        if password == "mala":
            raise LoginError("Usuario o contraseña incorrectos")
        return FakeClient(self, username)


class FakeClient:
    def __init__(self, box, username):
        self.box, self.username = box, username

    def book(self, class_id, day):
        self.box.calls.append((self.username, self.box.time))
        failure = self.box.failures.pop(0) if self.box.failures else None
        if failure and not failure[1]:
            raise failure[0]
        if self.box.time < self.box.opens:
            return {"bookState": TOO_EARLY}
        state = BOOKED if len(self.box.booked) < self.box.places else WAITLISTED
        self.box.booked[self.username] = state
        if failure:
            raise failure[0]
        return {"bookState": state}

    def classes(self, day):
        return [{"id": CLASS_ID, "bookState": self.box.booked.get(self.username)}]


@pytest.fixture
def store(tmp_path):
    return Store(str(tmp_path / "db"), Fernet.generate_key().decode(), admin="Admin@box.es")


def ask(store, *users, password="buena"):
    for user in users:
        store.add_request(store.save_user(user, password), CLASS_ID, STARTS)


def book(store, box):
    Booker(store, box.login, box.now, box.sleep).book_class(CLASS_ID, STARTS)


def results(store):
    with store._connect() as db:
        return dict(db.execute("SELECT username, status FROM requests JOIN users ON users.id = user_id"))


def test_books_at_opening_time(store):
    ask(store, "ana")
    box = FakeBox()
    book(store, box)
    assert box.calls == [("ana", OPENS)]
    assert results(store) == {"ana": "booked"}


def test_retries_every_two_seconds_until_it_opens(store):
    ask(store, "ana")
    box = FakeBox(opens=OPENS + timedelta(seconds=5))
    book(store, box)
    assert [(t - OPENS).total_seconds() for _, t in box.calls] == [0, 2, 4, 6]
    assert results(store) == {"ana": "booked"}


def test_admin_goes_first_even_if_asked_last(store):
    ask(store, "ana", "luis", "admin@box.es")
    box = FakeBox(opens=OPENS + timedelta(seconds=1), places=1)
    book(store, box)
    assert [user for user, _ in box.calls] == ["admin@box.es", "admin@box.es", "ana", "luis"]
    assert results(store) == {"admin@box.es": "booked", "ana": "waitlisted", "luis": "waitlisted"}


def test_lost_answer_is_not_booked_twice(store):
    ask(store, "ana")
    box = FakeBox()
    box.failures = [(requests.Timeout(), True)]
    book(store, box)
    assert len(box.calls) == 1
    assert results(store) == {"ana": "booked"}


def test_expired_session_logs_in_again(store):
    ask(store, "ana")
    box = FakeBox()
    box.failures = [(SessionExpired(), False)]
    book(store, box)
    assert results(store) == {"ana": "booked"}


def test_one_users_errors_do_not_block_the_rest(store):
    ask(store, "admin@box.es", "ana")
    box = FakeBox()
    box.failures = [(requests.ConnectionError(), False)] * 5
    book(store, box)
    assert [user for user, _ in box.calls] == ["admin@box.es"] * 5 + ["ana", "admin@box.es"]
    assert results(store) == {"admin@box.es": "booked", "ana": "booked"}


def test_wrong_password_and_full_class_fail(store, monkeypatch):
    ask(store, "ana", password="mala")
    ask(store, "luis")
    monkeypatch.setattr(FakeClient, "book", lambda *_: {"bookState": FULL})
    book(store, FakeBox())
    assert results(store) == {"ana": "failed", "luis": "failed"}


def test_failed_request_can_be_asked_again(store):
    ask(store, "ana", password="mala")
    book(store, FakeBox())
    ask(store, "ana")
    book(store, FakeBox())
    assert results(store) == {"ana": "booked"}


def test_gives_up_when_the_class_starts(store):
    ask(store, "ana")
    box = FakeBox(now=STARTS - timedelta(seconds=3), opens=STARTS + timedelta(days=1))
    book(store, box)
    assert results(store) == {"ana": "failed"}


def test_password_is_encrypted_on_disk(store):
    ask(store, "ana")
    with open(store.path, "rb") as file:
        assert b"buena" not in file.read()
