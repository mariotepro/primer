"""Tests of which notices each part of the app leaves for the devices of the users."""

import sqlite3
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

import pytest
import requests
from fake_push import Device

import booker
from aimharder import LoginError
from booker import JUST_ASKED, PENALTY_NOTICE, Booker, notify
from conftest import ADMIN, box_class
from push import signer
from store import BOOKED, FAILED, WAITLISTED, Slot
from watcher import (
    GONE_NOTICE,
    GONE_WAITING_NOTICE,
    JUST_CANCELLED,
    OUTAGE_NOTICE,
    OUTAGE_TURNS,
    REJECTED_NOTICE,
    TELL_MISSING_BEFORE,
    Watcher,
)

NOW = datetime(2027, 1, 4, 12, 0)
STARTS = datetime(2027, 1, 7, 19, 0)
WOD_ID = 2
ANA = "ana@box.es"
WHEN = "WOD, jueves 07/01 a las 19:00."


@pytest.fixture
def told(store):
    """Return what the devices of the admin and of Ana have been told, having turned the notices on."""
    signer(store)
    for username in (ADMIN, ANA):
        store.save_user(username, "buena")
        data = Device(Mock(host="box"), username).data
        store.save_device(username, store.open_session(username, NOW), *data.values())
    with patch("booker.box_now", return_value=NOW), patch("watcher.box_now", return_value=NOW):
        yield lambda: [(n.username, n.title, n.body) for n in store.due_notices(NOW, NOW)]


@pytest.fixture
def aimharder(told):
    """Mocked sign-in, with the WOD every Thursday."""
    with patch("booker.AimHarder") as client:
        client.return_value.classes.side_effect = week()
        yield client


def week(wod=True, book_state=None, **changes):
    """Schedule with a WOD on the day of the tests, if wanted, and another class every day."""
    item = {**box_class(WOD_ID, "19", "WOD", book_state=book_state), **changes}
    return lambda day: [box_class(99, "10", "CORE")] + ([item] if wod and day == STARTS.date() else [])


def ask(store, asked_at=None):
    """Ask for the WOD and return the request."""
    store.add_request(store.user(ANA)["id"], WOD_ID, "WOD", STARTS, asked_at)
    [request] = store.pending(STARTS, NOW)
    return request


@pytest.mark.parametrize(
    ("status", "title", "text"),
    [
        (BOOKED, "Clase reservada", WHEN),
        (WAITLISTED, "Estás en la lista de espera", f"{WHEN} La clase estaba llena."),
        (FAILED, "No hemos podido reservar", f"{WHEN} Entra en Prímer para ver el motivo."),
    ],
)
@pytest.mark.parametrize(
    ("ago", "is_told"), [(None, True), (JUST_ASKED, True), (JUST_ASKED - timedelta(seconds=1), False)]
)
def test_a_result_is_told_unless_the_user_is_looking(store, told, status, title, text, ago, is_told):
    # Data
    request = ask(store, ago and NOW - ago)

    # Invoke method
    Booker(store, Mock())._finish(request, status)

    # Asserts
    assert told() == ([(ANA, title, text)] if is_told else [])


def test_the_result_of_a_removed_class_is_not_told(store, told):
    # Data
    request = ask(store)
    store.remove_request(store.user(ANA)["id"], request.id)

    # Invoke method
    Booker(store, Mock())._finish(request, BOOKED)

    # Asserts
    assert told() == []


def test_a_penalty_is_told_once(store, told):
    # Data
    request = ask(store)

    # Invoke method
    for _ in range(2):
        Booker(store, Mock())._reject(request, "Penalización en curso", "")

    # Asserts
    assert told() == [(ANA, *PENALTY_NOTICE)]


def test_a_notice_that_cannot_be_saved_changes_nothing(store, told):
    # Data
    request = ask(store)

    # Invoke method
    with patch.object(store, "add_notice", side_effect=sqlite3.OperationalError):
        Booker(store, Mock())._finish(request, BOOKED)

    # Asserts
    assert store.user_requests(store.user(ANA)["id"], since=NOW)[0]["status"] == BOOKED
    assert told() == []


@pytest.mark.parametrize(
    ("before", "after", "titles"),
    [
        (0, 1, ["Ya tienes plaza"]),
        (1, 0, []),
        (None, 1, []),
        (1, 1, []),
    ],
)
def test_a_place_after_the_waiting_list_is_told(store, told, aimharder, before, after, titles):
    # Data
    aimharder.return_value.classes.side_effect = week(book_state=before)
    Watcher(store).refresh({ANA})

    # Invoke method
    aimharder.return_value.classes.side_effect = week(book_state=after)
    Watcher(store).refresh({ANA})

    # Asserts
    assert [title for _, title, _ in told()] == titles


@pytest.mark.parametrize(
    ("changes", "titles"),
    [
        ({"cancelledId": 5}, ["Revisa tu clase"]),
        ({"timeid": "2000_60", "bookState": None, "idres": None}, ["Revisa tu clase"]),
        ({"wod": False}, ["Revisa tu clase"]),
        ({"bookState": None, "idres": None}, ["Se ha cancelado tu reserva"]),
    ],
)
def test_a_lost_place_is_told(store, told, aimharder, changes, titles):
    # Data
    aimharder.return_value.classes.side_effect = week(book_state=1)
    Watcher(store).refresh({ANA})

    # Invoke method
    aimharder.return_value.classes.side_effect = week(**{"book_state": 1, **changes})
    Watcher(store).refresh({ANA})

    # Asserts
    assert [title for _, title, _ in told()] == titles


@pytest.mark.parametrize(("place", "title"), [(1, GONE_NOTICE[0]), (0, GONE_WAITING_NOTICE[0])])
@pytest.mark.parametrize(
    ("ago", "is_told"), [(None, True), (JUST_CANCELLED, True), (JUST_CANCELLED - timedelta(seconds=1), False)]
)
def test_a_place_that_disappears_is_told_unless_the_user_cancelled_it_here(
    store, told, aimharder, place, title, ago, is_told
):
    # Data
    aimharder.return_value.classes.side_effect = week(book_state=place)
    Watcher(store).refresh({ANA})
    user_id = store.user(ANA)["id"]
    if ago:
        store.record_cancel(user_id, WOD_ID, STARTS, NOW - ago)

    # Invoke method
    aimharder.return_value.classes.side_effect = week()
    Watcher(store).refresh({ANA})

    # Asserts
    assert told() == ([(ANA, title, f"{WHEN} {GONE_NOTICE[1]}")] if is_told else [])
    assert len(store.unseen_failures(user_id)) == is_told
    assert store.user_requests(user_id, since=NOW) == []


def test_asking_again_for_a_cancelled_class_forgets_the_cancellation(store, told):
    # Data
    store.record_cancel(store.user(ANA)["id"], WOD_ID, STARTS, NOW)

    # Invoke method
    ask(store)

    # Asserts
    [request] = store.active_requests(since=NOW)
    assert not store.is_cancelled_here(request, since=NOW - JUST_CANCELLED)


def test_a_drop_that_comes_late_is_not_told(store, told, aimharder):
    # Data
    ask(store)
    [request] = store.active_requests(since=NOW)
    store.change_status(request, FAILED, "")

    # Invoke method
    Watcher(store)._check_place(ANA, request, {(WOD_ID, STARTS): box_class(WOD_ID, "19", "WOD")})

    # Asserts
    assert told() == []


def test_a_change_that_is_already_known_is_not_told(store, told):
    # Data
    ask(store)
    [request] = store.active_requests(since=NOW)
    store.change_status(request, FAILED, "")

    # Invoke method
    Watcher(store)._fail(ANA, request, "")

    # Asserts
    assert told() == []


@pytest.mark.parametrize(
    ("missing_days", "ahead", "is_told"),
    [
        ([True, True], TELL_MISSING_BEFORE, True),
        ([True, True, True], TELL_MISSING_BEFORE, True),
        ([True, True], TELL_MISSING_BEFORE + timedelta(seconds=1), False),
        ([True, False], TELL_MISSING_BEFORE, False),
        ([False, True], TELL_MISSING_BEFORE, False),
    ],
)
def test_a_fixed_class_that_does_not_exist_is_told_once(store, told, aimharder, missing_days, ahead, is_told):
    # Data
    now = STARTS - ahead
    store.fix_class(store.user(ANA)["id"], Slot.of("WOD", STARTS))
    watcher = Watcher(store)

    # Invoke method
    with patch("watcher.box_now", return_value=now):
        for is_missing in missing_days:
            aimharder.return_value.classes.side_effect = week(wod=not is_missing)
            watcher.refresh({ANA})

    # Asserts
    notice = (ANA, "Tu clase fija no está en el horario", f"{WHEN} Si quieres, elige otra.")
    assert told() == ([notice] if is_told else [])


def test_a_class_that_was_planned_is_not_told_as_missing(store, told):
    # Data
    user_id = store.user(ANA)["id"]
    store.fix_class(user_id, Slot.of("WOD", STARTS))
    store.plan_class(user_id, WOD_ID, "WOD", STARTS)

    # Invoke method
    results = [store.tell_missing(user_id, "WOD", starts_at) for starts_at in (STARTS, STARTS + timedelta(days=7))]
    store.forget_planned(before=STARTS + timedelta(days=8))

    # Asserts
    assert results == [False, True]
    assert store.tell_missing(user_id, "WOD", STARTS + timedelta(days=7))


def test_a_rejected_password_is_told_once_until_it_works_again(store, told, aimharder):
    # Data
    watcher = Watcher(store)

    # Invoke method
    for error in (LoginError("no"), LoginError("no"), None, LoginError("no")):
        aimharder.side_effect = error
        watcher.refresh({ANA})

    # Asserts
    assert told() == [(ANA, *REJECTED_NOTICE[:2])] * 2


@pytest.mark.parametrize(
    ("turns", "times"),
    [
        (["down"] * (OUTAGE_TURNS - 1), 0),
        (["down"] * OUTAGE_TURNS, 1),
        (["down"] * (OUTAGE_TURNS + 2), 1),
        (["down", "up", "down"], 0),
        (["down", "rejected", "down"], 0),
        (["down", "one", "down"], 0),
        (["down", "down", "up", "down", "down"], 2),
    ],
)
def test_the_admin_is_told_when_aimharder_cannot_be_reached(store, told, aimharder, turns, times):
    # Data
    watcher, working = Watcher(store), aimharder.return_value
    down = requests.ConnectionError()
    effects = {"down": [down, down], "up": [working, working], "one": [down, working], "rejected": [LoginError("")] * 2}

    # Invoke method
    for turn in turns:
        aimharder.side_effect = effects[turn]
        watcher.refresh()

    # Asserts
    assert told().count((ADMIN, *OUTAGE_NOTICE[:2])) == times


def test_reading_only_some_users_does_not_count_as_a_turn(store, told, aimharder):
    # Data
    watcher = Watcher(store)
    aimharder.side_effect = requests.ConnectionError()

    # Invoke method
    for _ in range(OUTAGE_TURNS):
        watcher.refresh({ANA})

    # Asserts
    assert told() == []


def test_nobody_without_devices_has_notices(store):
    # Data
    store.save_user(ANA, "buena")

    # Invoke method
    notify(store, ANA, "título", "texto")

    # Asserts
    assert store.due_notices(booker.box_now(), booker.box_now()) == []
