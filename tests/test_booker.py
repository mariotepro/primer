"""Tests of the booker against a simulated AimHarder whose clock only moves when waiting."""

import sqlite3
from concurrent.futures import Future
from datetime import datetime, timedelta
from itertools import pairwise
from unittest.mock import Mock, patch

import pytest
import requests

import booker
from aimharder import BOOKED, FULL, TOO_EARLY, WAITLISTED, LoginError, SessionExpired
from booker import MAX_REJECTIONS, SIGN_IN_REJECTED, PENALIZED, REJECTION_WAIT, Booker
from conftest import ADMIN, penalize
from store import PENALTY_LASTS

STARTS = datetime(2027, 1, 7, 7, 30)
OPENS = datetime(2027, 1, 4, 7, 30)
CLASS_ID = 10
PASSWORD = "buena"
WRONG_PASSWORD = "mala"


class FakeBox:
    """Simulated box. Each failure is an error and whether the booking was made before it."""

    def __init__(self):
        """Start half a minute before the opening time."""
        self.time, self.opens, self.places = OPENS - timedelta(seconds=30), OPENS, 10
        self.booked, self.calls, self.failures, self.sign_in_errors = {}, [], [], []

    def sleep(self, seconds):
        """Move the clock forward."""
        self.time += timedelta(seconds=seconds)

    def sign_in(self, username, password, _):
        """Return a mocked client of this box."""
        if self.sign_in_errors:
            raise self.sign_in_errors.pop(0)
        if password == WRONG_PASSWORD:
            raise LoginError("Usuario o contraseña incorrectos")
        client = Mock()
        client.book.side_effect = lambda *_: self.book(username)
        client.classes.side_effect = lambda _: [{"id": CLASS_ID, "bookState": self.booked.get(username)}]
        return client

    def book(self, username):
        """Answer like AimHarder does."""
        self.calls.append((username, self.time))
        error, booked_before = self.failures.pop(0) if self.failures else (None, True)
        if booked_before and self.time >= self.opens:
            self.booked[username] = BOOKED if len(self.booked) < self.places else WAITLISTED
        if error:
            raise error
        return {"bookState": self.booked.get(username, TOO_EARLY)}


@pytest.fixture
def box():
    """Simulated box that replaces the network and the clock."""
    fake = FakeBox()
    with (
        patch("booker.AimHarder", side_effect=fake.sign_in),
        patch("booker.box_now", side_effect=lambda: fake.time),
        patch("booker.time.sleep", side_effect=fake.sleep),
    ):
        yield fake


def ask(store, *usernames, password=PASSWORD):
    """Create the users and their request for the class."""
    for username in usernames:
        store.add_request(store.save_user(username, password), CLASS_ID, "WOD", STARTS)


def results(store):
    """Return the status and detail of each user's request."""
    with store._transaction() as db:
        rows = db.execute("SELECT username, status, detail FROM requests JOIN users ON users.id = user_id").fetchall()
    return {username: (status, detail) for username, status, detail in rows}


def test_books_at_opening_time(store, box):
    # Data
    ask(store, "ana")
    round_over = Mock()

    # Invoke method
    Booker(store, round_over).book_class(CLASS_ID, STARTS)

    # Asserts
    round_over.assert_called_once_with({"ana"})
    assert box.calls == [("ana", OPENS)]
    assert results(store) == {"ana": ("booked", "")}


def test_retries_every_two_seconds_until_it_opens(store, box):
    # Data
    ask(store, "ana")
    box.opens = OPENS + timedelta(seconds=5)

    # Invoke method
    Booker(store, Mock()).book_class(CLASS_ID, STARTS)

    # Asserts
    waits = [(moment - OPENS).total_seconds() for _, moment in box.calls]
    assert waits == [0, 2, 4, 6]
    assert results(store) == {"ana": ("booked", "")}


def test_admin_goes_first_even_if_asked_last(store, box):
    # Data
    ask(store, "ana", "luis", ADMIN)
    box.opens, box.places = OPENS + timedelta(seconds=1), 1

    # Invoke method
    Booker(store, Mock()).book_class(CLASS_ID, STARTS)

    # Asserts
    order = [username for username, _ in box.calls]
    assert order == [ADMIN, ADMIN, "ana", "luis"]
    assert results(store) == {ADMIN: ("booked", ""), "ana": ("waitlisted", ""), "luis": ("waitlisted", "")}


def test_after_five_errors_the_admin_lets_the_others_go_ahead(store, box):
    # Data
    ask(store, ADMIN, "ana")
    box.failures = [(requests.ConnectionError(), False)] * 5 + [(None, True), (requests.ConnectionError(), False)]

    # Invoke method
    Booker(store, Mock()).book_class(CLASS_ID, STARTS)

    # Asserts
    order = [username for username, _ in box.calls]
    slow_wait = box.calls[-1][1] - box.calls[-2][1]
    assert order == [ADMIN] * 5 + ["ana", ADMIN, ADMIN]
    assert slow_wait == timedelta(seconds=booker.SLOW_RETRY_SECONDS)
    assert results(store) == {ADMIN: ("booked", ""), "ana": ("booked", "")}


def test_only_errors_in_a_row_make_the_admin_yield(store, box):
    # Data
    ask(store, ADMIN, "ana")
    box.opens = OPENS + timedelta(seconds=9)
    error = (requests.ConnectionError(), False)
    box.failures = [error] * 4 + [(None, True)] + [error] * 4

    # Invoke method
    Booker(store, Mock()).book_class(CLASS_ID, STARTS)

    # Asserts
    order = [username for username, _ in box.calls]
    assert order == [ADMIN] * 10 + ["ana"]


def test_unknown_state_after_an_error_does_not_replace_the_booking(store, box):
    # Data
    ask(store, "ana")
    box.booked["ana"] = -99
    box.failures = [(requests.ConnectionError(), False)]

    # Invoke method
    Booker(store, Mock()).book_class(CLASS_ID, STARTS)

    # Asserts
    assert results(store) == {"ana": ("booked", "")}


def test_stuck_requests_take_turns(store, box):
    # Data
    ask(store, "ana", "luis")
    box.failures = [(requests.ConnectionError(), False)] * 12

    # Invoke method
    Booker(store, Mock()).book_class(CLASS_ID, STARTS)

    # Asserts
    order = [username for username, _ in box.calls]
    assert order[10:] == ["ana", "luis", "ana", "luis"]
    assert results(store) == {"ana": ("booked", ""), "luis": ("booked", "")}


def test_lost_answer_is_not_booked_twice(store, box):
    # Data
    ask(store, "ana")
    box.failures = [(requests.Timeout(), True)]

    # Invoke method
    Booker(store, Mock()).book_class(CLASS_ID, STARTS)

    # Asserts
    assert len(box.calls) == 1
    assert results(store) == {"ana": ("booked", "")}


def test_expired_session_signs_in_again(store, box):
    # Data
    ask(store, "ana")
    box.failures = [(SessionExpired(), False)]

    # Invoke method
    Booker(store, Mock()).book_class(CLASS_ID, STARTS)

    # Asserts
    assert booker.AimHarder.call_count == 2
    assert results(store) == {"ana": ("booked", "")}


def test_sign_in_is_repeated_if_it_could_not_be_prepared(store, box):
    # Data
    ask(store, "ana")
    box.sign_in_errors = [ConnectionError()]

    # Invoke method
    Booker(store, Mock()).book_class(CLASS_ID, STARTS)

    # Asserts
    assert box.calls == [("ana", OPENS)]


def test_every_attempt_is_logged(store, box):
    # Data
    ask(store, "ana")
    box.opens = OPENS + timedelta(seconds=3)
    box.failures = [(requests.Timeout(), False)]

    # Invoke method
    Booker(store, Mock()).book_class(CLASS_ID, STARTS)

    # Asserts
    log = [(e["happened_at"], e["username"], e["status"], e["detail"]) for e in store.log(bookings=True)]
    assert log == [
        (OPENS + timedelta(seconds=4), "ana", "booked", ""),
        (OPENS + timedelta(seconds=2), "ana", "pending", "Todavía no estaba abierta"),
        (OPENS, "ana", "pending", "AimHarder no ha respondido bien (Timeout)"),
    ]


def test_rejections_are_logged_with_their_reason(store, box):
    # Data
    ask(store, "ana", password=WRONG_PASSWORD)

    # Invoke method
    Booker(store, Mock()).book_class(CLASS_ID, STARTS)

    # Asserts
    log = [(e["happened_at"], e["status"], e["detail"]) for e in store.log(bookings=True)]
    reason, start = "Usuario o contraseña incorrectos", OPENS - timedelta(seconds=30)
    assert log == [
        (start + 2 * REJECTION_WAIT, "failed", reason),
        (start + REJECTION_WAIT, "pending", reason),
        (start, "pending", reason),
    ]


@pytest.mark.parametrize("seconds_to_open", [30, 0])
def test_wrong_password_fails_before_and_after_opening(store, box, seconds_to_open):
    # Data
    ask(store, "ana", password=WRONG_PASSWORD)
    box.time = OPENS - timedelta(seconds=seconds_to_open)

    # Invoke method
    Booker(store, Mock()).book_class(CLASS_ID, STARTS)

    # Asserts
    assert results(store) == {"ana": ("failed", SIGN_IN_REJECTED)}


def test_changed_encryption_key_fails(store, box):
    # Data
    ask(store, "ana")
    with store._transaction() as db:
        db.execute("UPDATE users SET password = x'00'")

    # Invoke method
    Booker(store, Mock()).book_class(CLASS_ID, STARTS)

    # Asserts
    assert results(store) == {"ana": ("failed", SIGN_IN_REJECTED)}


@pytest.mark.parametrize(
    ("answer", "detail"),
    [
        ({"bookState": FULL}, "La clase está llena y su lista de espera también. Elige otra clase"),
        ({"bookState": -12, "errorMssg": "No se puede.<br>Espera"}, "AimHarder dice: «No se puede. Espera»"),
    ],
)
def test_rejected_booking_keeps_the_reason(store, box, answer, detail):
    # Data
    ask(store, "ana")

    # Mock methods
    box.book = Mock(return_value=answer)

    # Invoke method
    Booker(store, Mock()).book_class(CLASS_ID, STARTS)

    # Asserts
    assert results(store) == {"ana": ("failed", detail)}


@pytest.mark.parametrize("answer", [{}, {"bookState": -99}])
def test_an_unknown_answer_does_not_give_up_the_class(store, box, answer):
    # Data
    ask(store, "ana")

    # Mock methods
    box.book = Mock(side_effect=[answer, {"bookState": BOOKED}])

    # Invoke method
    Booker(store, Mock()).book_class(CLASS_ID, STARTS)

    # Asserts
    assert box.book.call_count == 2
    assert results(store) == {"ana": ("booked", "")}


@pytest.mark.parametrize("seconds_to_open", [30, 0])
def test_a_password_rejected_by_mistake_does_not_give_up_the_class(store, box, seconds_to_open):
    # Data
    ask(store, "ana")
    box.time = OPENS - timedelta(seconds=seconds_to_open)
    box.sign_in_errors = [LoginError("Usuario o contraseña incorrectos")] * (MAX_REJECTIONS - 1)

    # Invoke method
    Booker(store, Mock()).book_class(CLASS_ID, STARTS)

    # Asserts
    assert results(store) == {"ana": ("booked", "")}
    assert store.unseen_failures(1) == []


def test_the_others_do_not_wait_for_who_is_rejected(store, box):
    # Data
    ask(store, ADMIN, "ana")
    box.time = OPENS
    box.sign_in_errors = [LoginError("Usuario o contraseña incorrectos")]

    # Invoke method
    Booker(store, Mock()).book_class(CLASS_ID, STARTS)

    # Asserts
    assert box.calls == [("ana", OPENS), (ADMIN, OPENS + REJECTION_WAIT)]


def test_after_a_while_it_insists_less(store, box):
    # Data
    ask(store, "ana")
    box.opens = OPENS + booker.INSIST_FOR + timedelta(minutes=1)

    # Invoke method
    Booker(store, Mock()).book_class(CLASS_ID, STARTS)

    # Asserts
    moments = [moment for _, moment in box.calls]
    waits = [(after - before).total_seconds() for before, after in pairwise(moments)]
    assert waits == [booker.RETRY_SECONDS] * 300 + [booker.SLOW_RETRY_SECONDS] * 2
    assert results(store) == {"ana": ("booked", "")}


def test_a_place_got_before_restarting_is_not_booked_again(store, box):
    # Data
    ask(store, "ana")
    box.time, box.booked = OPENS + timedelta(seconds=5), {"ana": BOOKED}

    # Invoke method
    Booker(store, Mock()).book_class(CLASS_ID, STARTS)

    # Asserts
    assert box.calls == []
    assert results(store) == {"ana": ("booked", "")}


@pytest.mark.parametrize(
    ("answer", "simple", "technical"),
    [
        (
            {"bookState": FULL},
            "La clase está llena y su lista de espera también. Elige otra clase",
            "La clase está llena y su lista de espera también. Elige otra clase",
        ),
        (
            {"bookState": -12, "errorMssg": "Penalización.<br>No puedes<BR />reservar"},
            PENALIZED,
            "Penalización. No puedes reservar",
        ),
    ],
)
def test_the_user_reads_simple_words_and_the_admin_the_technical_reason(store, box, answer, simple, technical):
    # Data
    ask(store, "ana")

    # Mock methods
    box.book = Mock(return_value=answer)

    # Invoke method
    Booker(store, Mock()).book_class(CLASS_ID, STARTS)

    # Asserts
    assert [f["detail"] for f in store.unseen_failures(1)] == [simple]
    assert [e["detail"] for e in store.log(bookings=True)] == [technical]


@pytest.mark.parametrize("answer", [{"bookState": BOOKED}, {"bookState": FULL}])
def test_a_request_removed_while_booking_does_not_change_the_one_that_gets_its_id(store, box, answer):
    # Data
    ask(store, "ana")
    luis, later = store.save_user("luis", PASSWORD), STARTS + timedelta(days=5)

    # Mock methods
    def replace_request(_):
        store.remove_request(1, 1)
        store.add_request(luis, CLASS_ID + 1, "CORE", later)
        return answer

    box.book = replace_request

    # Invoke method
    Booker(store, Mock()).book_class(CLASS_ID, STARTS)

    # Asserts
    [request] = store.user_requests(luis, since=OPENS)
    assert (request["id"], request["status"]) == (1, "pending")
    assert store.unseen_failures(luis) == []


def test_an_error_starting_a_class_reaches_the_caller(store, box):
    # Data
    ask(store, "ana")
    service = Booker(store, Mock())

    # Mock methods
    with patch("booker.ThreadPoolExecutor.submit", side_effect=RuntimeError), pytest.raises(RuntimeError):
        # Invoke method
        service.run()

    # Asserts
    assert results(store) == {"ana": ("pending", "")}


def test_a_penalized_request_is_booked_when_the_penalty_ends(store, box):
    # Data
    ask(store, ADMIN, "ana")
    service, book = Booker(store, Mock()), box.book
    penalty = {"bookState": -12, "errorMssg": "Penalización en curso"}

    # Mock methods
    box.book = lambda username: penalty if username == ADMIN and box.time < OPENS + PENALTY_LASTS else book(username)

    # Invoke method
    service.book_class(CLASS_ID, STARTS)
    [waiting] = store.user_requests(1, since=OPENS)
    due_before = service._due()
    box.time = waiting["retry_at"]
    service.book_class(CLASS_ID, STARTS)

    # Asserts
    assert (waiting["status"], waiting["detail"]) == ("pending", PENALIZED)
    assert waiting["retry_at"] == OPENS + PENALTY_LASTS
    assert due_before == []
    assert results(store) == {ADMIN: ("booked", ""), "ana": ("booked", "")}
    assert [(e["username"], e["status"]) for e in store.log(bookings=True)] == [
        (ADMIN, "booked"),
        ("ana", "booked"),
        (ADMIN, "pending"),
    ]
    assert store.user(ADMIN)["penalty_ends"] is None


def test_a_place_in_the_waiting_list_does_not_end_the_penalty(store, box):
    # Data
    ask(store, "ana")
    [request] = store.pending(until=STARTS, now=OPENS)
    penalize(store, request, OPENS, "Penalización en curso")
    box.time, box.places = OPENS + PENALTY_LASTS, 0

    # Invoke method
    Booker(store, Mock()).book_class(CLASS_ID, STARTS)

    # Asserts
    assert results(store)["ana"][0] == "waitlisted"
    assert store.user("ana")["penalty_ends"] is not None


def test_a_penalty_that_ends_after_the_class_starts_is_a_rejection(store, box):
    # Data
    ask(store, "ana")
    box.time = STARTS - timedelta(days=1)

    # Mock methods
    box.book = Mock(return_value={"bookState": -12, "errorMssg": "Penalización en curso"})

    # Invoke method
    Booker(store, Mock()).book_class(CLASS_ID, STARTS)

    # Asserts
    detail = f"{PENALIZED}, y no acaba antes de esta clase"
    assert results(store) == {"ana": ("failed", detail)}


def test_gives_up_when_the_class_starts(store, box):
    # Data
    ask(store, "ana")
    box.time, box.opens = STARTS - timedelta(seconds=3), STARTS + timedelta(days=1)

    # Invoke method
    Booker(store, Mock()).book_class(CLASS_ID, STARTS)

    # Asserts
    assert results(store) == {
        "ana": ("failed", "Lo hemos intentado hasta que ha empezado la clase, pero no hemos conseguido plaza")
    }


def test_run_keeps_going_after_unexpected_errors(store, box):
    # Data
    ask(store, "ana")
    service = Booker(store, Mock())

    # Mock methods
    stop = [None, KeyboardInterrupt]
    with (
        patch.object(Booker, "book_class", side_effect=RuntimeError) as book_class,
        patch("booker.time.sleep", side_effect=stop) as sleep,
        pytest.raises(KeyboardInterrupt),
    ):
        # Invoke method
        service.run()

    # Asserts
    book_class.assert_called_with(CLASS_ID, STARTS)
    assert sleep.call_count == 2


def test_a_class_is_not_started_twice(store, box):
    # Data
    ask(store, "ana")
    running, pool = {}, Mock()

    # Mock methods
    pool.submit.side_effect = lambda *_: Future()

    # Invoke method
    for _ in range(2):
        Booker(store, Mock())._start_due_classes(pool, running)

    # Asserts
    assert pool.submit.call_count == 1


def test_an_answer_that_cannot_be_saved_does_not_stop_the_booking(store):
    # Data
    record = booker.recorder(store, "ana")

    # Mock methods
    with patch.object(store, "save_answer", side_effect=sqlite3.OperationalError("locked")) as save:
        # Invoke method
        record("book", "7 20270107", "200 {}")

    # Asserts
    save.assert_called_once()


def test_database_errors_do_not_stop_the_booker(store, box):
    # Data
    pool = Mock()

    # Mock methods
    with patch.object(store, "pending", side_effect=sqlite3.OperationalError("locked")):
        # Invoke method
        Booker(store, Mock())._start_due_classes(pool, {})

    # Asserts
    pool.submit.assert_not_called()


def test_box_time_is_local_and_without_time_zone():
    # Mock methods
    with patch("booker.datetime") as clock:
        clock.now.side_effect = lambda zone: datetime(2027, 1, 4, 7, 30, tzinfo=zone)

        # Invoke method
        now = booker.box_now()

    # Asserts
    assert now == OPENS
    clock.now.assert_called_once_with(booker.BOX_TIMEZONE)
