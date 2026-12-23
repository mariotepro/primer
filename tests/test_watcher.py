"""Tests of the schedule refresh and the booking checks, with AimHarder mocked."""

from datetime import date, datetime
from unittest.mock import Mock, patch

import pytest
import requests

from aimharder import LoginError, SessionExpired
from conftest import ADMIN, box_class
from watcher import CHANGED, DAYS_AHEAD, LOST, REFRESH_SECONDS, SETTLE_SECONDS, Watcher

NOW = datetime(2027, 1, 4, 12, 0)
STARTS = datetime(2027, 1, 7, 19, 0)
DAY = STARTS.date()
WOD_ID = 2
ANA = "ana"
WOD = "WOD"


@pytest.fixture
def aimharder():
    """Mocked sign-in, with the clock stopped and one class a day."""
    with patch("booker.AimHarder") as client, patch("watcher.box_now", return_value=NOW):
        client.return_value.classes.side_effect = lambda _: [box_class(WOD_ID, "19", WOD)]
        yield client


def ask(store, username=ANA, status="pending"):
    """Create the user and a request with the given status."""
    user_id = store.save_user(username, "buena")
    store.add_request(user_id, WOD_ID, WOD, STARTS)
    store.finish(1, status)
    return user_id


def result(store, user_id):
    """Return the status and detail of the user's only request."""
    [request] = store.user_requests(user_id, since=NOW)
    return request["status"], request["detail"]


def test_saves_the_schedule_without_personal_data(store, aimharder):
    # Data
    store.save_user(ANA, "buena")

    # Mock methods
    aimharder.return_value.classes.side_effect = lambda _: [box_class(WOD_ID, "19", WOD, book_state=1)]

    # Invoke method
    Watcher(store).refresh()

    # Asserts
    [saved], updated_at = store.schedule(DAY)
    assert (saved["className"], updated_at) == (WOD, NOW)
    assert "bookState" not in saved
    assert aimharder.return_value.classes.call_count == DAYS_AHEAD + 1


def test_the_admin_reads_the_schedule_and_users_without_requests_are_not_signed_in(store, aimharder):
    # Data
    store.save_user(ANA, "buena")
    store.save_user(ADMIN, "buena")

    # Invoke method
    Watcher(store).refresh()

    # Asserts
    aimharder.assert_called_once_with(ADMIN, "buena")


@pytest.mark.parametrize("error", [requests.Timeout, ConnectionError, SessionExpired])
def test_another_user_reads_the_schedule_if_the_first_fails(store, aimharder, error):
    # Data
    store.save_user(ADMIN, "buena")
    store.save_user(ANA, "buena")
    watcher = Watcher(store)

    # Mock methods
    aimharder.side_effect = [error, aimharder.return_value]

    # Invoke method
    watcher.refresh()

    # Asserts
    assert store.schedule(DAY) is not None
    assert watcher.rejected == set()


@pytest.mark.parametrize(
    ("error", "detail"),
    [
        (requests.Timeout(), "AimHarder no ha respondido bien (Timeout)"),
        (LoginError("Usuario o contraseña incorrectos"), "Usuario o contraseña incorrectos"),
    ],
)
def test_attempts_to_read_the_schedule_are_logged(store, aimharder, error, detail):
    # Data
    store.save_user(ADMIN, "buena")
    store.save_user(ANA, "buena")

    # Mock methods
    aimharder.side_effect = [error, aimharder.return_value]

    # Invoke method
    Watcher(store).refresh()

    # Asserts
    log = [(e["happened_at"], e["username"], e["status"], e["detail"]) for e in store.log(bookings=False)]
    assert log == [(NOW, ANA, "downloaded", ""), (NOW, ADMIN, "failed", detail)]


@pytest.mark.parametrize("error", [requests.Timeout, LoginError])
def test_errors_checking_bookings_are_not_logged_as_downloads(store, aimharder, error):
    # Data
    ask(store, status="booked")
    store.save_user(ADMIN, "buena")

    # Mock methods
    aimharder.side_effect = [aimharder.return_value, error]

    # Invoke method
    Watcher(store).refresh()

    # Asserts
    assert [e["status"] for e in store.log(bookings=False)] == ["downloaded"]


def test_rejected_password_is_remembered_until_it_works(store, aimharder):
    # Data
    user_id = store.save_user(ANA, "buena")
    watcher = Watcher(store)

    # Mock methods
    aimharder.side_effect = [LoginError, aimharder.return_value]

    # Invoke method
    watcher.refresh()
    after_failure = set(watcher.rejected)
    watcher.refresh()

    # Asserts
    assert after_failure == {user_id}
    assert watcher.rejected == set()


def test_a_password_changed_meanwhile_is_not_rejected(store, aimharder):
    # Data
    store.save_user(ANA, "vieja")
    watcher = Watcher(store)

    # Mock methods
    def reject_old_password(username, _):
        store.save_user(username, "nueva")
        raise LoginError

    aimharder.side_effect = reject_old_password

    # Invoke method
    watcher.refresh()

    # Asserts
    assert watcher.rejected == set()


def test_a_user_deleted_meanwhile_is_not_rejected(store, aimharder):
    # Data
    user_id = store.save_user(ANA, "buena")
    watcher = Watcher(store)

    # Mock methods
    def delete_user(*_):
        store.delete_user(user_id)
        raise LoginError

    aimharder.side_effect = delete_user

    # Invoke method
    watcher.refresh()

    # Asserts
    assert watcher.rejected == set()


def test_blocked_users_are_not_signed_in(store, aimharder):
    # Data
    user_id = ask(store, status="booked")
    store.set_blocked(user_id, True)

    # Invoke method
    Watcher(store).refresh()

    # Asserts
    aimharder.assert_not_called()


@pytest.mark.parametrize(
    ("before", "item", "after"),
    [
        ("booked", box_class(WOD_ID, "19", WOD, book_state=1), ("booked", "")),
        ("waitlisted", box_class(WOD_ID, "19", WOD, book_state=1), ("booked", "")),
        ("booked", box_class(WOD_ID, "19", WOD), ("failed", LOST)),
        ("booked", box_class(WOD_ID, "19", WOD, cancelled_id=5, book_state=1), ("failed", CHANGED)),
        ("booked", box_class(99, "19", "CORE"), ("failed", LOST)),
    ],
)
def test_bookings_follow_aimharder(store, aimharder, before, item, after):
    # Data
    user_id = ask(store, status=before)

    # Mock methods
    aimharder.return_value.classes.side_effect = lambda _: [item]

    # Invoke method
    Watcher(store).refresh()

    # Asserts
    assert result(store, user_id) == after


def test_bookings_of_several_days_are_checked_on_their_day(store, aimharder):
    # Data
    user_id = ask(store, status="booked")
    other_day = datetime(2027, 1, 14, 19, 0)
    store.add_request(user_id, WOD_ID, WOD, other_day)
    store.finish(2, "booked")

    # Mock methods
    aimharder.return_value.classes.side_effect = lambda day: [
        box_class(WOD_ID, "19", WOD, book_state=1 if day == DAY else None)
    ]

    # Invoke method
    Watcher(store).refresh()

    # Asserts
    statuses = [r["status"] for r in store.user_requests(user_id, since=NOW)]
    assert statuses == ["booked", "failed"]


def test_an_empty_answer_does_not_drop_the_booking(store, aimharder):
    # Data
    user_id = ask(store, status="booked")

    # Mock methods
    aimharder.return_value.classes.side_effect = lambda _: []

    # Invoke method
    Watcher(store).refresh()

    # Asserts
    assert result(store, user_id) == ("booked", "")


def test_the_schedule_is_read_once_whoever_has_bookings(store, aimharder):
    # Data
    ask(store, status="booked")
    store.save_user(ADMIN, "buena")

    # Invoke method
    Watcher(store).refresh()

    # Asserts
    assert aimharder.call_count == 2
    assert aimharder.return_value.classes.call_count == DAYS_AHEAD + 2


@pytest.mark.parametrize(
    ("classes", "after"),
    [
        ([box_class(WOD_ID, "19", WOD)], ("pending", "")),
        ([box_class(WOD_ID, "20", WOD)], ("failed", CHANGED)),
        ([box_class(WOD_ID, "19", WOD, cancelled_id=5)], ("failed", CHANGED)),
        ([], ("pending", "")),
    ],
)
def test_pending_requests_of_changed_classes_fail(store, aimharder, classes, after):
    # Data
    user_id = ask(store)

    # Mock methods
    aimharder.return_value.classes.side_effect = lambda _: classes

    # Invoke method
    Watcher(store).refresh()

    # Asserts
    assert result(store, user_id) == after


def test_pending_requests_are_kept_while_there_is_no_schedule(store, aimharder):
    # Data
    user_id = ask(store)

    # Mock methods
    aimharder.side_effect = requests.Timeout

    # Invoke method
    Watcher(store).refresh()

    # Asserts
    assert store.schedule(date(2027, 1, 7)) is None
    assert result(store, user_id) == ("pending", "")


def test_run_waits_between_turns_and_survives_errors(store):
    # Data
    watcher = Watcher(store)
    watcher.wake = Mock()

    # Mock methods
    with (
        patch.object(watcher, "refresh", side_effect=[RuntimeError, None]) as refresh,
        patch("watcher.time.sleep", side_effect=[None, KeyboardInterrupt]) as sleep,
        pytest.raises(KeyboardInterrupt),
    ):
        # Invoke method
        watcher.run()

    # Asserts
    assert refresh.call_count == 2
    watcher.wake.wait.assert_called_with(REFRESH_SECONDS)
    assert watcher.wake.clear.call_count == 2
    sleep.assert_called_with(SETTLE_SECONDS)
