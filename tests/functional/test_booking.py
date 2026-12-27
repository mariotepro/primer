"""Use cases of booking, with everything that can go wrong while doing it."""

from datetime import timedelta

import fake_aimharder
import pytest
from fake_aimharder import (
    BOOKED,
    CUT_AFTER,
    CUT_BEFORE,
    DOWN,
    HANG_AFTER,
    NOT_JSON,
    REJECTED,
    TOO_EARLY,
    WOD,
)
from world import ADMIN, ANA, LUIS, OPENS, PASSWORD, STARTS, wait_until

DAY = "20270107"
# The watcher reads today and the next fifteen days.
DAYS_READ = 16
PLACE = (WOD, DAY)
PENALTY = {"bookState": -12, "errorMssg": "Penalización en curso"}

# What AimHarder can answer, and how the class ends if it is always the same.
ANSWERS = {
    "booked": (None, "booked", ""),
    # The box puts them there because the class is full. With only the answer, the watcher would see no place.
    "waiting list": (None, "waitlisted", ""),
    "full": ({"bookState": -1}, "failed", "La clase está llena y su lista de espera también. Elige otra clase"),
    "plan": ({"bookState": -2}, "failed", "Tu tarifa no incluye esta clase"),
    "payment": ({"bookState": -5}, "failed", "Tienes un pago pendiente"),
    "too late": ({"bookState": -7}, "failed", "El plazo para reservar esta clase ya ha terminado"),
    "daily limit": ({"bookState": -8}, "failed", "Ya tienes el máximo de reservas"),
    "plan limit": ({"bookState": -9}, "failed", "Ya has usado todas las clases de tu tarifa"),
    "other reason": ({"bookState": -12, "errorMssg": "Motivo<br>raro"}, "failed", "AimHarder dice: «Motivo raro»"),
    "penalty": (PENALTY, "pending", "AimHarder no te deja reservar porque tienes una penalización"),
}
# After these, the class is still wanted.
PASSING_FAULTS = {
    "cut before": CUT_BEFORE,
    "cut after": CUT_AFTER,
    "down": DOWN,
    "not json": NOT_JSON,
    "a list": [],
    "empty": {},
    "unknown code": {"bookState": -99},
    "text code": {"bookState": "1"},
    "session lost": {"sessionLost": 1},
    "too early": {"bookState": TOO_EARLY},
}


@pytest.mark.parametrize("before", ["nothing", *PASSING_FAULTS])
@pytest.mark.parametrize("answer", ANSWERS)
def test_every_answer_after_every_fault(world, before, answer):
    # Data
    data, status, detail = ANSWERS[answer]
    faults = [] if before == "nothing" else [PASSING_FAULTS[before]]
    if answer == "waiting list":
        world.box.capacity = 0
    elif before == "cut after":
        # The place already exists, so the next answer is never asked for.
        status, detail = "booked", ""
    world.box.faults[ANA, "book"] = faults + ([data] if data else [])

    # Invoke method
    [ana] = world.open_with(ANA)

    # Asserts
    text = wait_until(
        lambda: ana.statuses() == [status] and detail in ana.classes()[0][1] and ana.classes()[0][1], answer
    )
    assert "Reservando" not in text
    told = ana.failures()
    assert (detail and detail in told) if status in ("failed", "pending") else not told


@pytest.mark.parametrize("action", ["login", "classes"])
@pytest.mark.parametrize(
    "fault", [CUT_BEFORE, DOWN, NOT_JSON, {}, []], ids=["cut", "down", "not json", "empty", "a list"]
)
def test_faults_before_booking_do_not_lose_the_class(world, action, fault):
    # Data
    ana = world.user()
    ana.ask()
    wait_until(lambda: world.box.count(ANA, "classes") >= DAYS_READ, "the watcher has finished")
    world.box.faults[ANA, action] = [fault] * 3
    world.box.faults[ANA, "book"] = [CUT_BEFORE]

    # Invoke method
    world.go_to(OPENS - timedelta(seconds=1))

    # Asserts
    ana.wait_for("booked")
    assert world.box.places[PLACE] == {ANA: BOOKED}


@pytest.mark.parametrize("rejections", [1, 2, 3])
def test_only_a_password_rejected_three_times_gives_up(world, rejections):
    # Data
    ana = world.user()
    ana.ask()
    wait_until(lambda: world.box.count(ANA, "classes") >= DAYS_READ, "the watcher has finished")
    world.box.faults[ANA, "login"] = [REJECTED] * rejections

    # Invoke method
    world.go_to(OPENS - timedelta(seconds=2))

    # Asserts
    ana.wait_for("failed" if rejections == 3 else "booked")
    assert ("AimHarder no ha aceptado tu contraseña" in ana.failures()) == (rejections == 3)


@pytest.mark.parametrize("seconds", [-1, 0, 1])
def test_a_place_is_not_got_before_the_class_opens(world, seconds):
    # Data
    world.box.opens_late = timedelta(seconds=seconds)

    # Invoke method
    [ana] = world.open_with(ANA)
    ana.wait_for("booked")

    # Asserts
    assert world.now() >= OPENS + max(timedelta(), world.box.opens_late)
    assert world.box.places[PLACE] == {ANA: BOOKED}


@pytest.mark.parametrize("capacity", [1, 2])
@pytest.mark.parametrize("order", [(ADMIN, ANA, LUIS), (ANA, LUIS, ADMIN)], ids=["admin first", "admin last"])
@pytest.mark.parametrize("errors", [0, 1, 4, 5])
def test_the_admin_goes_first_except_after_five_errors(world, order, errors, capacity):
    # Data
    world.box.capacity = capacity
    world.box.faults[ADMIN, "book"] = [CUT_BEFORE] * errors
    others = [user for user in order if user != ADMIN]
    turns = [ADMIN, *others] if errors < 5 else [*others, ADMIN]

    # Invoke method
    browsers = world.open_with(*order)
    for browser in browsers:
        wait_until(lambda b=browser: b.statuses()[0] != "pending", "everyone has an answer")

    # Asserts
    assert list(world.box.places[PLACE]) == turns
    assert [user for user, state in world.box.places[PLACE].items() if state == BOOKED] == turns[:capacity]


@pytest.mark.parametrize("fault", [{"bookState": []}, [], NOT_JSON], ids=["a list as code", "a list", "not json"])
def test_who_always_gets_a_strange_answer_does_not_stop_the_others(world, fault):
    # Data
    world.box.faults[ADMIN, "book"] = [fault] * 1000

    # Invoke method
    admin, ana = world.open_with(ADMIN, ANA)

    # Asserts
    ana.wait_for("booked")
    assert admin.statuses() == ["pending"]
    assert "AimHarder" in admin.get("/admin/registro").text


@pytest.mark.parametrize("capacity", [0, 1], ids=["full", "with places"])
def test_booking_a_class_that_is_already_open(world, capacity):
    # Data
    world.box.capacity = capacity
    ana = world.user()
    world.go_to(OPENS + timedelta(hours=1))

    # Invoke method
    ana.ask()

    # Asserts
    ana.wait_for("booked" if capacity else "waitlisted")
    assert world.box.count(ANA, "book") == 1


def test_a_restart_before_opening_keeps_the_class(world):
    # Data
    ana = world.user()
    ana.ask()

    # Invoke method
    world.restart()
    world.go_to(OPENS - timedelta(seconds=1))

    # Asserts
    ana.wait_for("booked")


def test_a_restart_while_signing_in(world):
    # Data
    ana = world.user()
    ana.ask()
    world.box.faults[ANA, "login"] = [HANG_AFTER]

    # Invoke method
    world.go_to(OPENS - timedelta(seconds=1))
    wait_until(lambda: not world.box.faults[ANA, "login"], "it is signing in")
    world.restart()

    # Asserts
    ana.wait_for("booked")
    assert world.box.count(ANA, "book") == 1


def test_a_restart_between_booking_and_saving_it_does_not_book_twice(world):
    # Data
    world.box.faults[ANA, "book"] = [HANG_AFTER]
    [ana] = world.open_with(ANA)
    wait_until(lambda: world.box.places[PLACE], "AimHarder has given the place")

    # Invoke method
    world.restart()

    # Asserts
    ana.wait_for("booked")
    assert world.box.count(ANA, "book") == 1
    assert ana.failures() == ""


def test_a_restart_after_booking_changes_nothing(world):
    # Data
    [ana] = world.open_with(ANA)
    ana.wait_for("booked")

    # Invoke method
    world.restart()

    # Asserts
    ana.wait_for("booked")
    assert world.box.count(ANA, "book") == 1


def test_every_answer_is_saved_to_study_it_later(world):
    # Data
    world.box.faults[ANA, "book"] = [CUT_BEFORE, {"bookState": -99}, PENALTY]
    world.box.opens_late = timedelta(seconds=2)

    # Invoke method
    [ana] = world.open_with(ANA)
    wait_until(ana.failures, "the penalty is told")
    ana.ask()
    ana.wait_for("booked")
    before = world.answers()
    ana.post("/perfil/borrar")

    # Asserts
    assert [(user, action, answer) for user, action, answer, _ in before] == [
        (ANA, "book", "ConnectionError: no answer"),
        (ANA, "book", '200 {"bookState": -99}'),
        (ANA, "book", '200 {"bookState": -12, "errorMssg": "Penalizaci\\u00f3n en curso"}'),
        (ANA, "book", '200 {"bookState": -4}'),
        (ANA, "book", '200 {"bookState": 1}'),
    ]
    assert before[3][3] > 1
    assert PASSWORD not in str(before)
    assert world.answers() == []


def test_a_class_that_never_opens_fails_when_it_starts(world):
    # Data
    world.box.opens_late = timedelta(days=30)
    [ana] = world.open_with(ANA)
    wait_until(lambda: world.box.count(ANA, "book"), "it has been tried")

    # Invoke method
    world.go_to(STARTS - timedelta(seconds=1))
    wait_until(ana.failures, "it is told")

    # Asserts
    assert "Lo hemos intentado hasta que ha empezado la clase" in ana.failures()


@pytest.mark.parametrize("action", ["wait", "remove", "retry"])
def test_what_can_be_done_with_a_penalty(world, action):
    # Data
    world.box.faults[ANA, "book"] = [PENALTY]
    [ana] = world.open_with(ANA)
    wait_until(lambda: "Prímer volverá a intentarlo el miércoles 06/01" in ana.classes()[0][1], "it is postponed")
    before = world.box.count(ANA, "book")

    # Invoke method
    if action == "wait":
        world.go_to(OPENS + timedelta(days=2, minutes=1))
    elif action == "remove":
        ana.post(f"/reservas/{ana.request_id()}/quitar")
    else:
        ana.ask()

    # Asserts
    ana.wait_for(*([] if action == "remove" else ["booked"]))
    assert before == 1
    assert world.box.count(ANA, "book") == (1 if action == "remove" else 2)


def test_a_penalty_that_ends_after_the_class_is_told(world):
    # Data
    world.box.faults[ANA, "book"] = [PENALTY]
    ana = world.user()
    world.go_to(STARTS - timedelta(days=1))

    # Invoke method
    ana.ask()

    # Asserts
    assert "penalización, y no acaba antes de esta clase" in ana.wait_for("failed")


def test_removing_a_class_while_it_is_being_booked_does_not_touch_the_next_one(world):
    # Data
    world.box.faults[ANA, "book"] = [HANG_AFTER]
    [ana] = world.open_with(ANA)
    wait_until(lambda: world.box.places[PLACE], "AimHarder has given the place")

    # Invoke method
    ana.post(f"/reservas/{ana.request_id()}/quitar")
    ana.ask(STARTS + timedelta(days=3))
    world.box.released.set()

    # Asserts
    # The place exists in AimHarder, so it comes back, and the other class goes on waiting.
    ana.wait_for("booked", "pending")


def test_classes_that_keep_failing_do_not_leave_the_others_without_their_turn(world, monkeypatch):
    # Data
    days = [STARTS - timedelta(days=before) for before in (1, 2)]
    for hour in range(10, 15):
        monkeypatch.setitem(fake_aimharder.SLOTS, hour, (f"{hour}00", "WOD"))
    luis, admin = world.user(LUIS), world.user(ADMIN)
    world.box.faults[LUIS, "book"] = [{"sessionLost": 1}] * 10_000
    for day in days:
        for hour in range(10, 15):
            luis.ask(day.replace(hour=hour, minute=0), hour)
    admin.ask()

    # Invoke method
    world.go_to(OPENS - timedelta(seconds=1))

    # Asserts
    admin.wait_for("booked")
    assert luis.statuses() == ["pending"] * 10
