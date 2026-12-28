"""The classes that a user wants every week."""

import re
from datetime import timedelta

import pytest
from fake_aimharder import BOOKED, CORE, WOD
from world import ADMIN, ANA, LUIS, OPENS, STARTS, wait_until

THURSDAY = 3
FIXED = "/clases-fijas"
WOD_SLOT = {"weekday": THURSDAY, "hour": "07:30", "class_name": "WOD"}
NEXT_WEEK = STARTS + timedelta(days=7)


def page_of(browser, weekday=THURSDAY):
    """Return the page of a weekday once the schedule has been read."""
    path = f"{FIXED}?dia={weekday}"
    wait_until(lambda: 'name="class_name"' in browser.get(path).text, "the typical week is known")
    return browser.get(path).text


def fix(browser, **changes):
    """Press the button to want the WOD of Thursday every week."""
    page_of(browser)
    return browser.post(FIXED, **{**WOD_SLOT, **changes})


def starts(browser):
    """Return the days of the classes of a user, with their statuses."""
    days = [(re.search(r"(\d+) de enero", text).group(1), status) for status, text in browser.classes()]
    return [(f"{int(day):02}/01", status) for day, status in days]


def test_it_is_booked_every_week_without_doing_anything(world):
    # Data
    ana = world.user()

    # Invoke method
    answer = fix(ana)
    world.go_to(OPENS)
    wait_until(lambda: ("07/01", "booked") in starts(ana), "the first one is booked")
    world.go_to(OPENS + timedelta(days=7))
    # At each turn, the days that have just appeared are asked for.
    wait_until(lambda: starts(ana) == [("14/01", "booked"), ("21/01", "pending")], "the second one is booked")

    # Asserts
    assert "Fija cada jueves" in answer.text
    assert "La próxima, el jueves 07/01" in answer.text
    assert world.box.places[WOD, "20270107"] == {ANA: BOOKED}
    assert world.box.places[WOD, "20270114"] == {ANA: BOOKED}


def test_a_class_that_is_already_open_is_left_to_the_user(world):
    # Data
    world.go_to(OPENS + timedelta(minutes=1))
    ana = world.user()

    # Invoke method
    answer = fix(ana)

    # Asserts
    assert "La próxima, el jueves 14/01" in answer.text
    assert starts(ana) == [("14/01", "pending")]
    assert world.box.count(ANA, "book") == 0


def test_the_admin_goes_first_also_with_fixed_classes(world):
    # Data
    world.box.capacity = 1
    ana, admin = world.user(), world.user(ADMIN)
    fix(ana)
    fix(admin)

    # Invoke method
    world.go_to(OPENS)
    wait_until(lambda: starts(ana)[0][1] == "waitlisted", "both are served")

    # Asserts
    assert starts(admin)[0][1] == "booked"


def test_on_a_holiday_it_says_so_and_books_nothing(world):
    # Data
    world.box.changes[WOD, "20270107"] = {"id": 99, "timeid": "1100_60", "time": "11:00 - 12:00"}
    ana = world.user()

    # Invoke method
    fix(ana)
    page = ana.classes()

    # Asserts
    assert [status for status, _ in page] == ["missing", "pending"]
    assert "No hay clase · Fija cada jueves Tu clase no está en el horario de ese día" in " ".join(page[0][1].split())
    assert 'href="/?dia=2027-01-07"' in ana.get("/mis-clases").text


@pytest.mark.parametrize("change", [{"cancelledId": 5}, {"className": "FITBOXING"}])
def test_a_cancelled_or_different_class_is_not_asked_for(world, change):
    # Data
    world.box.changes[WOD, "20270107"] = change
    ana = world.user()

    # Invoke method
    fix(ana)

    # Asserts
    assert starts(ana) == [("07/01", "missing"), ("14/01", "pending")]


def test_the_box_may_give_another_number_to_the_same_class(world):
    # Data
    world.box.changes[WOD, "20270107"] = {"id": 99}
    ana = world.user()

    # Invoke method
    fix(ana)

    # Asserts
    assert starts(ana) == [("07/01", "pending"), ("14/01", "pending")]


def test_dropping_one_day_keeps_the_others_for_ever(world):
    # Data
    ana = world.user()
    fix(ana)
    address = f"/reservas/{ana.request_id()}/quitar"

    # Invoke method
    question = ana.get(address).text
    ana.post(address)
    reads = world.box.count(ANA, "classes")
    world.restart()
    wait_until(lambda: world.box.count(ANA, "classes") >= reads + 16, "the schedule is read again")
    wait_until(lambda: starts(ana), "the page has the classes")

    # Asserts
    assert "Quitar solo la del 07/01" in question
    assert "Quitar todos los jueves" in question
    assert starts(ana) == [("14/01", "pending")]


def test_dropping_every_week_from_my_classes(world):
    # Data
    ana = world.user()
    fix(ana)

    # Invoke method
    ana.post(f"/reservas/{ana.request_id()}/quitar", every_week=1)

    # Asserts
    assert starts(ana) == []
    assert "Fija cada" not in page_of(ana)


def test_dropping_a_fixed_class_keeps_the_place_and_says_so(world):
    # Data
    ana = world.user()
    fix(ana)
    world.go_to(OPENS)
    wait_until(lambda: starts(ana)[0][1] == "booked", "it is booked")

    # Invoke method
    answer = ana.post(f"{FIXED}/quitar", **WOD_SLOT)

    # Asserts
    assert "no hemos cancelado la del 07/01" in answer.text
    assert starts(ana) == [("07/01", "booked")]
    assert world.box.places[WOD, "20270107"] == {ANA: BOOKED}


def test_fixing_it_again_after_dropping_it(world):
    # Data
    ana = world.user()
    fix(ana)
    ana.post(f"{FIXED}/quitar", **WOD_SLOT)

    # Invoke method
    fix(ana)
    fix(ana)

    # Asserts
    assert starts(ana) == [("07/01", "pending"), ("14/01", "pending")]


def test_cancelling_one_place_does_not_book_it_again(world):
    # Data
    ana = world.user()
    fix(ana)
    world.go_to(OPENS)
    wait_until(lambda: starts(ana)[0][1] == "booked", "it is booked")
    address = f"/reservas/{ana.request_id()}/cancelar"

    # Invoke method
    question = ana.get(address).text
    reads = world.box.count(ANA, "classes")
    ana.post(address)
    wait_until(lambda: world.box.count(ANA, "classes") >= reads + 17, "the places are read again")

    # Asserts
    assert "Prímer seguirá reservando las de las próximas semanas" in question
    assert ("07/01", "pending") not in starts(ana)
    assert world.box.places[WOD, "20270107"] == {}


def test_a_place_left_in_aimharder_is_not_booked_again(world):
    # Data
    ana = world.user()
    fix(ana)
    world.go_to(OPENS)
    wait_until(lambda: starts(ana)[0][1] == "booked", "it is booked")

    # Invoke method
    world.box.places[WOD, "20270107"].clear()
    ana.sign_in(ANA)
    wait_until(lambda: starts(ana)[0][0] != "07/01", "it is dropped")
    reads = world.box.count(ANA, "classes")
    ana.sign_in(ANA)
    wait_until(lambda: world.box.count(ANA, "classes") >= reads + 16, "the places are read again")

    # Asserts
    assert starts(ana)[0] == ("14/01", "pending")
    assert world.box.count(ANA, "book") == 1


def test_each_user_has_their_own(world):
    # Data
    ana, luis = world.user(), world.user(LUIS)

    # Invoke method
    fix(ana)
    luis.post(f"{FIXED}/quitar", **WOD_SLOT)
    luis.get(f"/reservas/{ana.request_id()}/quitar")
    luis.post(f"/reservas/{ana.request_id()}/quitar", every_week=1)

    # Asserts
    assert len(starts(ana)) == 2
    assert starts(luis) == []


@pytest.mark.parametrize(
    ("changes", "status"),
    [
        ({"weekday": "x"}, 400),
        ({"weekday": 7}, 200),
        ({"weekday": -1}, 200),
        ({"hour": "25:99"}, 200),
        ({"class_name": "<b>ñ</b>" * 1000}, 200),
        ({"class_name": ""}, 200),
    ],
)
def test_an_impossible_class_is_not_fixed(world, changes, status):
    # Data
    ana = world.user()

    # Invoke method
    answer = fix(ana, **changes)

    # Asserts
    assert answer.status_code == status
    assert starts(ana) == []
    assert "Fija cada" not in page_of(ana)


def test_the_days_and_the_filter(world):
    # Data
    ana = world.user()
    page_of(ana)

    # Invoke method
    answer = ana.post("/filtro", page=FIXED, day=THURSDAY, fixed=1, class_type="CORE")
    today = ana.get(f"{FIXED}?dia=9").text

    # Asserts
    assert answer.url.endswith(f"{FIXED}?dia=3")
    assert "Fijar CORE cada jueves a las 19:00" in answer.text
    assert "Fijar WOD" not in answer.text
    assert "Fijar CORE cada lunes" in today


def test_a_class_that_leaves_the_schedule_can_still_be_dropped(world):
    # Data
    ana = world.user()
    fix(ana)
    for day in ("07", "14", "21"):
        world.box.changes[WOD, f"202701{day}"] = {"className": "OTRA"}
    world.restart()
    wait_until(lambda: "OTRA" in page_of(ana), "the schedule has changed")

    # Invoke method
    page = page_of(ana)
    ana.post(f"{FIXED}/quitar", **WOD_SLOT)

    # Asserts
    assert "Quitar WOD cada jueves a las 07:30" in page
    assert "Fija cada" not in page_of(ana)


def test_a_deleted_user_leaves_nothing(world):
    # Data
    ana = world.user()
    fix(ana)

    # Invoke method
    ana.post("/perfil/borrar")
    again = world.user()

    # Asserts
    assert "Fija cada" not in page_of(again)
    assert starts(again) == []


def test_two_fixed_classes_on_the_same_day(world):
    # Data
    ana = world.user()

    # Invoke method
    fix(ana)
    fix(ana, hour="19:00", class_name="CORE")
    world.go_to(OPENS + timedelta(hours=12))
    wait_until(lambda: [s for d, s in starts(ana) if d == "07/01"] == ["booked"] * 2, "both are booked")

    # Asserts
    assert world.box.places[CORE, "20270107"] == {ANA: BOOKED}


def test_dropping_every_week_by_mistake_is_undone(world):
    # Data
    ana = world.user()
    fix(ana)
    before = starts(ana)

    # Invoke method
    page = ana.post(f"/reservas/{ana.request_id()}/quitar", every_week="1")
    dropped = starts(ana)
    ana.post(FIXED, **WOD_SLOT, every_week="1", undo="1")

    # Asserts
    assert "WOD ya no es fija." in page.text
    assert "Deshacer" in page.text
    assert dropped == []
    assert starts(ana) == before != []
