"""Tests of the classes that the users want every week."""

from datetime import date, datetime, timedelta

import pytest

from conftest import box_class
from store import Slot
from weekly import missing_days, plan_fixed, typical_classes

NOW = datetime(2027, 1, 4, 12, 0)
MONDAYS = [date(2027, 1, 4), date(2027, 1, 11), date(2027, 1, 18)]
WOD = box_class(1, 19, "WOD")
CORE = box_class(2, 20, "CORE")
SLOT = Slot(0, "19:00", "WOD")


@pytest.fixture
def ana(store):
    """A user who wants the WOD of Monday every week."""
    ana = {"id": store.save_user("ana@box.es", "buena"), "username": "ana@box.es"}
    store.fix_class(ana["id"], SLOT)
    return ana


def read(store, *classes_of_each_monday):
    """Save the schedule of some Mondays."""
    store.save_schedule("ana@box.es", dict(zip(MONDAYS, classes_of_each_monday)), NOW)


def asked(store, user):
    """Return the days asked for."""
    return [r["starts_at"].date() for r in store.user_requests(user["id"], since=NOW)]


@pytest.mark.parametrize(
    ("schedules", "expected"),
    [
        ([], []),
        ([[]], []),
        ([[WOD], [CORE, WOD]], ["WOD", "CORE"]),
        ([[CORE, WOD], [CORE]], ["WOD", "CORE"]),
        ([[WOD], [CORE]], ["CORE"]),
        ([[WOD, {**WOD, "id": 7}]], ["WOD"]),
    ],
    ids=["not read", "empty", "holiday first", "holiday last", "changed", "two rooms"],
)
def test_the_typical_day_is_the_fullest_and_then_the_last(store, ana, schedules, expected):
    # Data
    read(store, *schedules)

    # Invoke method
    classes = typical_classes(store, ana, MONDAYS)

    # Asserts
    assert [c["className"] for c in classes] == expected


def test_no_dates_no_classes(store, ana):
    assert typical_classes(store, ana, []) == []


def test_it_plans_only_what_has_not_opened(store, ana):
    # Data: the class of today is open, and that of the 18th has not been read.
    read(store, [WOD], [WOD, CORE])

    # Invoke method
    plan_fixed(store, ana, MONDAYS, NOW)

    # Asserts
    assert asked(store, ana) == [MONDAYS[1]]


@pytest.mark.parametrize(("before", "planned"), [(timedelta(seconds=1), True), (timedelta(0), False)])
def test_the_moment_of_opening_is_the_limit(store, ana, before, planned):
    # Data
    read(store, [], [WOD])

    # Invoke method
    plan_fixed(store, ana, MONDAYS, datetime(2027, 1, 8, 19, 0) - before)

    # Asserts
    assert bool(asked(store, ana)) == planned


@pytest.mark.parametrize("changes", [{"cancelledId": 3}, {"className": "CORE"}, {"timeid": "1901_60"}])
def test_it_does_not_plan_another_class(store, ana, changes):
    # Data
    read(store, [], [{**WOD, **changes}])

    # Invoke method
    plan_fixed(store, ana, MONDAYS, NOW)

    # Asserts
    assert asked(store, ana) == []
    assert [m["starts_at"] for m in missing_days(store, ana, MONDAYS, [], NOW)] == [
        datetime(2027, 1, 4, 19, 0),
        datetime(2027, 1, 11, 19, 0),
    ]


def test_a_dropped_day_is_not_planned_again_until_it_is_over(store, ana):
    # Data
    read(store, [], [WOD], [WOD])
    plan_fixed(store, ana, MONDAYS, NOW)
    store.remove_request(ana["id"], store.user_requests(ana["id"], since=NOW)[0]["id"])

    # Invoke method
    store.forget_planned(before=NOW)
    plan_fixed(store, ana, MONDAYS, NOW)

    # Asserts
    assert asked(store, ana) == [MONDAYS[2]]


def test_a_class_dropped_while_it_is_planned_is_not_asked_for(store, ana):
    # Data
    store.unfix_class(ana["id"], SLOT, NOW)

    # Invoke method
    store.plan_class(ana["id"], 1, "WOD", datetime(2027, 1, 11, 19, 0))

    # Asserts
    assert asked(store, ana) == []


def test_missing_days_leave_out_what_is_known(store, ana):
    # Data: the class of today has started, the user has asked for the second one, and the third day is a holiday.
    read(store, [], [], [CORE])
    late = datetime(2027, 1, 4, 19, 0)
    second = {"class_name": "WOD", "starts_at": datetime(2027, 1, 11, 19, 0)}

    # Invoke method
    missing = missing_days(store, ana, [*MONDAYS, date(2027, 1, 25)], [second], late)

    # Asserts
    assert missing == [{"class_name": "WOD", "starts_at": datetime(2027, 1, 18, 19, 0), "status": "missing"}]


def test_without_fixed_classes_nothing_is_done(store):
    # Data
    luis = {"id": store.save_user("luis@box.es", "buena"), "username": "luis@box.es"}

    # Invoke method
    plan_fixed(store, luis, MONDAYS, NOW)

    # Asserts
    assert missing_days(store, luis, MONDAYS, [], NOW) == []
    assert asked(store, luis) == []


@pytest.mark.parametrize("weekday", range(7))
def test_dropping_a_slot_only_affects_its_weekday(store, ana, weekday):
    # Data
    starts = [datetime(2027, 1, 11, 19, 0) + timedelta(days=n) for n in range(7)]
    for moment in starts:
        store.add_request(ana["id"], 1, "WOD", moment)

    # Invoke method
    store.unfix_class(ana["id"], Slot(weekday, "19:00", "WOD"), NOW)

    # Asserts
    assert asked(store, ana) == [m.date() for m in starts if m.weekday() != weekday]
