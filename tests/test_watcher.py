"""Tests of the schedule refresh and the booking checks, with AimHarder mocked."""

from datetime import datetime, timedelta
from unittest.mock import Mock, patch

import pytest
import requests

from aimharder import LoginError, SessionExpired
from conftest import ADMIN, box_class, set_status
from watcher import (
    CHANGED,
    DAYS_AHEAD,
    GONE,
    GONE_WAITING,
    LOST,
    LOST_WAITING,
    REFRESH_EVERY,
    SETTLE_SECONDS,
    Watcher,
    next_turn,
)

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
        client.return_value.classes.side_effect = only_on_day(box_class(WOD_ID, "19", WOD))
        yield client


def only_on_day(*classes):
    """Schedule with the given classes on the day of the tests, and another one, not booked, on the other days."""
    return lambda day: list(classes) if day == DAY else [box_class(99, "10", "CORE")]


def ask(store, username=ANA, status="pending"):
    """Create the user and a request with the given status."""
    user_id = store.save_user(username, "buena")
    store.add_request(user_id, WOD_ID, WOD, STARTS)
    set_status(store, 1, status)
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
    [saved], updated_at = store.schedule(ANA, DAY)
    assert (saved["className"], updated_at) == (WOD, NOW)
    assert "bookState" not in saved
    assert aimharder.return_value.classes.call_count == DAYS_AHEAD + 1


def test_everyone_reads_their_own_schedule_the_admin_first(store, aimharder):
    # Data
    store.save_user(ANA, "buena")
    store.save_user(ADMIN, "buena")

    # Mock methods
    of_admin = Mock(classes=only_on_day(box_class(WOD_ID, "19", WOD), box_class(3, "20", "OPEN LLAVE")))
    of_ana = Mock(classes=only_on_day(box_class(WOD_ID, "19", WOD)))
    aimharder.side_effect = [of_admin, of_ana]

    # Invoke method
    Watcher(store).refresh()

    # Asserts
    assert [c.args[0] for c in aimharder.call_args_list] == [ADMIN, ANA]
    seen = {name: [c["className"] for c in store.schedule(name, DAY)[0]] for name in (ADMIN, ANA)}
    assert seen == {ADMIN: [WOD, "OPEN LLAVE"], ANA: [WOD]}


@pytest.mark.parametrize(("book_state", "status"), [(1, "booked"), (0, "waitlisted")])
def test_places_got_in_aimharder_are_shown_until_they_are_left(store, aimharder, book_state, status):
    # Data
    user_id = store.save_user(ANA, "buena")
    luis_id = store.save_user("luis", "buena")
    watcher = Watcher(store)

    # Mock methods
    places = Mock(classes=only_on_day(box_class(WOD_ID, "19", WOD, book_state=book_state)))
    nothing = Mock(classes=only_on_day(box_class(WOD_ID, "19", WOD)))
    aimharder.side_effect = [places, nothing, nothing, nothing]

    # Invoke method
    watcher.refresh()
    before, of_luis = result(store, user_id), store.user_requests(luis_id, since=NOW)
    watcher.refresh()

    # Asserts
    assert before == (status, "")
    assert of_luis == []
    assert store.user_requests(user_id, since=NOW) == []


@pytest.mark.parametrize("asked", ["pending", "failed"])
def test_a_class_asked_for_here_and_booked_in_aimharder_is_booked(store, aimharder, asked):
    # Data
    user_id = ask(store, status=asked)

    # Mock methods
    aimharder.return_value.classes.side_effect = only_on_day(box_class(WOD_ID, "19", WOD, book_state=1))

    # Invoke method
    Watcher(store).refresh()

    # Asserts
    assert result(store, user_id) == ("booked", "")


def test_an_imported_place_warns_if_the_class_is_cancelled_and_follows_a_new_time(store, aimharder):
    # Data
    user_id = store.save_user(ANA, "buena")
    watcher = Watcher(store)

    # Mock methods
    steps = [
        box_class(WOD_ID, "19", WOD, book_state=1),
        box_class(WOD_ID, "20", WOD, book_state=1),
        box_class(WOD_ID, "20", WOD, book_state=1, cancelled_id=5),
    ]
    found = []
    for step in steps:
        aimharder.return_value.classes.side_effect = only_on_day(step)

        # Invoke method
        watcher.refresh()
        found += [(r["starts_at"].hour, r["status"], r["detail"]) for r in store.user_requests(user_id, since=NOW)]

    # Asserts
    assert found == [(19, "booked", ""), (20, "booked", ""), (20, "failed", CHANGED)]


def test_classes_that_have_started_are_not_recorded(store, aimharder):
    # Data
    store.save_user(ANA, "buena")

    # Mock methods
    aimharder.return_value.classes.side_effect = lambda day: [box_class(WOD_ID, "10", WOD, book_state=1)]

    # Invoke method
    Watcher(store).refresh()

    # Asserts
    starts = [r.starts_at for r in store.active_requests(since=datetime.min)]
    assert min(starts) == datetime(2027, 1, 5, 10, 0)


def test_nothing_is_recorded_for_a_user_deleted_meanwhile(store, aimharder):
    # Data
    user_id = store.save_user(ANA, "buena")

    # Mock methods
    def delete_user(day):
        store.delete_user(user_id)
        return only_on_day(box_class(WOD_ID, "19", WOD, book_state=1))(day)

    aimharder.return_value.classes.side_effect = delete_user

    # Invoke method
    Watcher(store).refresh()

    # Asserts
    assert store.active_requests(since=NOW) == []


@pytest.mark.parametrize("error", [requests.Timeout, ConnectionError, SessionExpired])
def test_who_fails_keeps_their_last_schedule_and_the_others_go_on(store, aimharder, error):
    # Data
    store.save_user(ADMIN, "buena")
    store.save_user(ANA, "buena")
    watcher = Watcher(store)

    # Mock methods
    before, after = (Mock(classes=only_on_day(box_class(WOD_ID, hour, WOD))) for hour in ("19", "20"))
    aimharder.side_effect = [before, before, error, after]

    # Invoke method
    watcher.refresh()
    watcher.refresh()

    # Asserts
    assert [store.schedule(name, DAY)[0][0]["time"] for name in (ADMIN, ANA)] == ["19:00", "20:00"]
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


def test_a_good_password_is_no_longer_rejected_even_if_the_classes_fail(store, aimharder):
    # Data
    user_id = store.save_user(ANA, "buena")
    watcher = Watcher(store)
    watcher.rejected.add(user_id)

    # Mock methods
    aimharder.return_value.classes.side_effect = requests.Timeout

    # Invoke method
    watcher.refresh()

    # Asserts
    assert watcher.rejected == set()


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
    def reject_old_password(username, *_):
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
        # There is no place, but there is still a booking number, so it is not known to be cancelled.
        ("booked", {**box_class(WOD_ID, "19", WOD), "idres": 77}, ("failed", LOST)),
        ("waitlisted", {**box_class(WOD_ID, "19", WOD), "idres": 77}, ("failed", LOST_WAITING)),
        ("booked", box_class(WOD_ID, "19", WOD, cancelled_id=5, book_state=1), ("failed", CHANGED)),
        ("booked", box_class(99, "19", "CORE"), ("failed", LOST)),
        ("booked", box_class(WOD_ID, "20", WOD), ("failed", CHANGED)),
    ],
)
def test_bookings_follow_aimharder(store, aimharder, before, item, after):
    # Data
    user_id = ask(store, status=before)

    # Mock methods
    aimharder.return_value.classes.side_effect = only_on_day(item)

    # Invoke method
    Watcher(store).refresh()

    # Asserts
    assert result(store, user_id) == after


@pytest.mark.parametrize(("status", "told"), [("booked", GONE), ("waitlisted", GONE_WAITING)])
def test_a_place_cancelled_in_aimharder_is_dropped_and_told(store, aimharder, status, told):
    # Data
    user_id = ask(store, status=status)

    # Mock methods
    aimharder.return_value.classes.side_effect = only_on_day(box_class(WOD_ID, "19", WOD))

    # Invoke method
    Watcher(store).refresh()

    # Asserts
    assert store.user_requests(user_id, since=NOW) == []
    assert [f["detail"] for f in store.unseen_failures(user_id)] == [told]


@pytest.mark.parametrize(
    ("item", "after"),
    [
        (box_class(WOD_ID, "20", WOD), ("failed", CHANGED)),
        (box_class(99, "19", "CORE"), ("failed", LOST)),
    ],
    ids=["moved without the place", "missing"],
)
def test_an_imported_place_that_is_lost_is_told(store, aimharder, item, after):
    # Data
    user_id = store.save_user(ANA, "buena")
    store.record_place(ANA, WOD_ID, WOD, STARTS, "booked")

    # Mock methods
    aimharder.return_value.classes.side_effect = only_on_day(item)

    # Invoke method
    Watcher(store).refresh()

    # Asserts
    assert result(store, user_id) == after
    assert [f["detail"] for f in store.unseen_failures(user_id)] == [after[1]]


def test_bookings_of_several_days_are_checked_on_their_day(store, aimharder):
    # Data
    user_id = ask(store, status="booked")
    other_day = datetime(2027, 1, 14, 19, 0)
    store.add_request(user_id, WOD_ID, WOD, other_day)
    set_status(store, 2, "booked")

    # Mock methods
    aimharder.return_value.classes.side_effect = lambda day: [
        box_class(WOD_ID, "19", WOD, book_state=1 if day == DAY else None)
    ]

    # Invoke method
    Watcher(store).refresh()

    # Asserts
    # The place of the other day has been cancelled in AimHarder.
    left = [(r["starts_at"], r["status"]) for r in store.user_requests(user_id, since=NOW)]
    assert left == [(STARTS, "booked")]


def test_an_empty_answer_does_not_drop_the_booking(store, aimharder):
    # Data
    user_id = ask(store, status="booked")

    # Mock methods
    aimharder.return_value.classes.side_effect = lambda _: []

    # Invoke method
    Watcher(store).refresh()

    # Asserts
    assert result(store, user_id) == ("booked", "")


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


def test_a_lost_place_is_told_to_the_user(store, aimharder):
    # Data
    user_id = ask(store, status="booked")

    # Mock methods
    aimharder.return_value.classes.side_effect = only_on_day(box_class(99, "19", "CORE"))

    # Invoke method
    Watcher(store).refresh()

    # Asserts
    assert [f["detail"] for f in store.unseen_failures(user_id)] == [LOST]


def test_pending_requests_are_kept_while_there_is_no_schedule(store, aimharder):
    # Data
    user_id = ask(store)

    # Mock methods
    aimharder.side_effect = requests.Timeout

    # Invoke method
    Watcher(store).refresh()

    # Asserts
    assert store.schedule(ANA, DAY) is None
    assert result(store, user_id) == ("pending", "")


def test_run_waits_between_turns_and_survives_errors(store):
    # Data
    watcher = Watcher(store)
    watcher.wake = Mock()

    # Mock methods
    with (
        patch.object(watcher, "refresh", side_effect=[RuntimeError, None]) as refresh,
        patch("watcher.time.sleep", side_effect=[None, KeyboardInterrupt]) as sleep,
        patch("watcher.box_now", return_value=NOW),
        pytest.raises(KeyboardInterrupt),
    ):
        # Invoke method
        watcher.run()

    # Asserts
    assert refresh.call_count == 2
    watcher.wake.wait.assert_called_with(30 * 60)
    assert watcher.wake.clear.call_count == 2
    sleep.assert_called_with(SETTLE_SECONDS)


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (datetime(2027, 1, 4, 12, 0), datetime(2027, 1, 4, 12, 30)),
        (datetime(2027, 1, 4, 20, 29), datetime(2027, 1, 4, 20, 59)),
        (datetime(2027, 1, 4, 20, 30), datetime(2027, 1, 5, 6, 30)),
        (datetime(2027, 1, 4, 23, 50), datetime(2027, 1, 5, 6, 30)),
        (datetime(2027, 1, 5, 2, 0), datetime(2027, 1, 5, 6, 30)),
    ],
)
def test_there_are_no_turns_at_night(now, expected):
    # Invoke method
    turn = next_turn(now)

    # Asserts
    assert turn == expected


def test_only_who_needs_it_is_checked_between_turns(store):
    # Data
    watcher = Watcher(store)
    # The clock is read when starting, and before and after each check.
    moments = [NOW, NOW, NOW, NOW, NOW, NOW + REFRESH_EVERY, NOW + REFRESH_EVERY]

    # Mock methods
    with (
        patch.object(watcher, "refresh", side_effect=lambda _: watcher.check_soon([ANA])) as refresh,
        patch("watcher.time.sleep", side_effect=[None, None, KeyboardInterrupt]),
        patch("watcher.box_now", side_effect=moments),
        pytest.raises(KeyboardInterrupt),
    ):
        # Invoke method
        watcher.run()

    # Asserts
    assert [call.args[0] for call in refresh.call_args_list] == [None, {ANA}, None]


def test_who_waits_for_the_schedule_is_read_again_only_if_it_is_still_missing(store):
    # Data
    watcher = Watcher(store)
    watcher.wake = Mock()
    for name in (ANA, "luis"):
        store.save_user(name, "buena")
    # Luis only has the days that were read yesterday.
    for name, days in ((ANA, DAYS_AHEAD), ("luis", DAYS_AHEAD - 1)):
        store.save_schedule(name, {NOW.date() + timedelta(days=n): [] for n in range(days)}, NOW)

    # Mock methods
    def open_schedule(only):
        """Both open it while the first turn is still reading."""
        if only is None:
            watcher.check_if_missing(ANA)
            watcher.check_if_missing("luis")

    with (
        patch.object(watcher, "refresh", side_effect=open_schedule) as refresh,
        patch("watcher.time.sleep", side_effect=[None, KeyboardInterrupt]),
        patch("watcher.box_now", return_value=NOW),
        pytest.raises(KeyboardInterrupt),
    ):
        # Invoke method
        watcher.run()

    # Asserts
    assert [call.args[0] for call in refresh.call_args_list] == [None, {"luis"}]


def test_checking_one_user_does_not_call_aimharder_for_the_others(store, aimharder):
    # Data
    store.save_user(ADMIN, "buena")
    store.save_user(ANA, "buena")

    # Invoke method
    Watcher(store).refresh({ANA})

    # Asserts
    assert [c.args[0] for c in aimharder.call_args_list] == [ANA]
