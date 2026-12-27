"""Use cases of the notices in the phone, with everything that can go wrong while sending them."""

from datetime import timedelta

import pytest
from fake_aimharder import BOOKED, CUT_AFTER, DOWN, WAITLISTED, WOD
from fake_push import HANG
from world import ADMIN, ANA, LUIS, OPENS, PASSWORD, STARTS, Browser, wait_until

DAY = "20270107"
PLACE = (WOD, DAY)
WOD_THURSDAY = "WOD, jueves 07/01 a las 7:30."
PAGE = "/mis-clases"
# The watcher reads today and the next fifteen days.
DAYS_READ = 16
CLASS_BOOKED = ("Clase reservada", WOD_THURSDAY, PAGE)
PENALTY = {"bookState": -12, "errorMssg": "Penalización en curso"}
PENALTY_NOTICE = (
    "Tienes una penalización en AimHarder",
    "No podemos reservar tus clases hasta que acabe. Entra en Prímer para verlas.",
    PAGE,
)
CHANGED_NOTICE = ("Revisa tu clase", f"{WOD_THURSDAY} Entra en Prímer para ver qué ha pasado.", PAGE)


def wait_for(device, *notices):
    """Wait until a phone has shown exactly these notices."""
    wait_until(lambda: device.notices() == list(notices), f"the notices are {notices}, not {device.notices()}")


def ready(world, username=ANA):
    """Return a user who has asked for the WOD some time ago, and their phone, just before the class opens."""
    browser, device = world.user(username), world.push.device(username)
    assert browser.turn_on(device).status_code == 204
    browser.ask()
    world.go_to(OPENS - timedelta(seconds=1))
    return browser, device


def next_turn(world, username, action):
    """Go to the next time that AimHarder is read for everyone, and wait until it is asked for something."""
    before = world.box.count(username, action)
    world.go_to(world.now() + timedelta(minutes=31))
    # Someone wakes up the watcher, which would otherwise wait for the real time to pass.
    world.user(LUIS)
    wait_until(lambda: world.box.count(username, action) > before, "it is tried")


def fix_wod(browser):
    """Want the WOD of Thursday every week."""
    path = "/clases-fijas?dia=3"
    wait_until(lambda: 'value="WOD"' in browser.get(path).text, "the typical week is known")
    browser.post("/clases-fijas", page=path, weekday="3", hour="07:30", class_name="WOD")


def read_again(world, username=ANA):
    """Make the app read AimHarder for a user, who signs in from another browser, and wait until it has finished."""
    days = world.box.count(username, "classes") + DAYS_READ
    world.user(username, world.box.passwords[username])
    wait_until(lambda: world.box.count(username, "classes") >= days, "it is read")


@pytest.mark.parametrize(
    ("capacity", "answers", "notice"),
    [
        (10, [], CLASS_BOOKED),
        (0, [], ("Estás en la lista de espera", f"{WOD_THURSDAY} La clase estaba llena.", PAGE)),
        (
            10,
            [{"bookState": -2}],
            ("No hemos podido reservar", f"{WOD_THURSDAY} Entra en Prímer para ver el motivo.", PAGE),
        ),
        (10, [PENALTY], PENALTY_NOTICE),
    ],
)
def test_the_result_of_a_programmed_class(world, capacity, answers, notice):
    # Data
    world.box.capacity = capacity
    world.box.faults[ANA, "book"] = answers

    # Invoke method
    _, device = ready(world)

    # Asserts
    wait_for(device, notice)


def test_a_fixed_class_is_told_but_not_a_class_booked_at_once(world):
    # Data
    ana, device = world.user(), world.push.device()
    ana.turn_on(device)
    fix_wod(ana)

    # Invoke method
    ana.ask(starts_at=STARTS - timedelta(days=1))
    ana.wait_for("booked", "pending", "pending")
    world.go_to(OPENS - timedelta(seconds=1))

    # Asserts
    wait_for(device, CLASS_BOOKED)


def test_a_place_after_the_waiting_list(world):
    # Data
    world.box.capacity = 0
    ana, device = ready(world)
    ana.wait_for("waitlisted")

    # Invoke method
    world.box.places[PLACE][ANA] = BOOKED
    read_again(world)

    # Asserts
    waiting = ("Estás en la lista de espera", f"{WOD_THURSDAY} La clase estaba llena.", PAGE)
    wait_for(device, waiting, ("Ya tienes plaza", f"{WOD_THURSDAY} Se ha liberado un sitio.", PAGE))


@pytest.mark.parametrize("status", ["pending", "booked"])
def test_a_class_that_the_box_cancels(world, status):
    # Data
    ana, device = world.user(), world.push.device()
    ana.turn_on(device)
    if status == "booked":
        world.box.places[PLACE][ANA] = BOOKED
        read_again(world)
    else:
        ana.ask()
    ana.wait_for(status)

    # Invoke method
    world.box.changes[PLACE] = {"cancelledId": 5}
    read_again(world)

    # Asserts
    ana.wait_for("failed")
    wait_for(device, CHANGED_NOTICE)


@pytest.mark.parametrize(
    ("state", "title"), [(BOOKED, "Se ha cancelado tu reserva"), (WAITLISTED, "Ya no estás en la lista de espera")]
)
def test_a_place_cancelled_in_aimharder(world, state, title):
    # Data
    ana, device = world.user(), world.push.device()
    ana.turn_on(device)
    world.box.places[PLACE][ANA] = state
    read_again(world)
    ana.wait_for("booked" if state == BOOKED else "waitlisted")

    # Invoke method
    world.box.places[PLACE].pop(ANA)
    for _ in range(2):
        read_again(world)

    # Asserts
    text = f"{WOD_THURSDAY} No sabemos si has sido tú o el box. Compruébalo en AimHarder."
    wait_for(device, (title, text, PAGE))


@pytest.mark.parametrize("answers", [[], [CUT_AFTER]], ids=["confirmed", "lost answer"])
@pytest.mark.parametrize("reads", [[], [DOWN]], ids=["seen", "not seen"])
def test_a_place_cancelled_in_primer_is_not_told(world, answers, reads):
    # Data
    ana, device = world.user(), world.push.device()
    ana.turn_on(device)
    world.box.places[PLACE][ANA] = BOOKED
    read_again(world)
    ana.wait_for("booked")
    world.box.faults[ANA, "cancel"] = answers
    # The class is read before cancelling and, to check it, afterwards.
    world.box.faults[ANA, "classes"] = [None, *reads]

    # Invoke method
    ana.post(f"/reservas/{ana.request_id()}/cancelar", page="/mis-clases")
    read_again(world)

    # Asserts
    ana.wait_for()
    assert ANA not in world.box.places[PLACE]
    assert ana.failures() == ""
    assert device.notices() == []


def test_a_day_without_a_fixed_class_is_told_once(world):
    # Data
    world.box.changes[PLACE] = {"className": "YOGA"}
    ana, device = world.user(), world.push.device()
    ana.turn_on(device)
    fix_wod(ana)

    # Invoke method
    for _ in range(3):
        read_again(world)

    # Asserts
    wait_for(device, ("Tu clase fija no está en el horario", f"{WOD_THURSDAY} Si quieres, elige otra.", PAGE))


def test_a_day_that_was_empty_only_once_is_not_told(world):
    # Data
    ana, device = world.user(), world.push.device()
    ana.turn_on(device)
    fix_wod(ana)
    ana.post(f"/reservas/{ana.request_id()}/quitar", page="/mis-clases")

    # Invoke method
    for change in ({"className": "YOGA"}, {}):
        world.box.changes[PLACE] = change
        read_again(world)

    # Asserts
    read_again(world)
    assert device.notices() == []


def test_a_rejected_password_is_told_once_and_the_notices_go_on_after_signing_in(world):
    # Data
    ana, device = world.user(), world.push.device()
    ana.turn_on(device)
    ana.ask()
    world.box.passwords[ANA] = "nueva"

    # Invoke method
    for _ in range(2):
        next_turn(world, ANA, "login")
    text = "AimHarder no ha aceptado tu contraseña y no podemos reservar por ti. Entra en Prímer con la correcta."
    rejected = ("Prímer no puede entrar en tu cuenta", text, "/")
    wait_for(device, rejected)
    ana.sign_in(ANA, "nueva")
    # The page sends it again by itself.
    ana.post("/dispositivo", **device.data)
    world.go_to(STARTS - timedelta(days=1))

    # Asserts
    wait_until(lambda: CLASS_BOOKED in device.notices(), "the class is told")
    assert device.notices().count(rejected) == 1


def test_only_the_admin_is_told_about_a_new_user_and_only_once(world):
    # Data
    admin_phone, ana_phone = world.push.device("admin"), world.push.device("ana")
    world.user(ADMIN).turn_on(admin_phone)
    world.user().turn_on(ana_phone)

    # Invoke method
    for _ in range(2):
        world.user(LUIS)

    # Asserts
    new_user = ("Hay un usuario nuevo", "Entra en «Usuarios» para ver quién es.", "/admin/")
    wait_for(admin_phone, new_user, new_user)
    assert ana_phone.notices() == []


def test_the_admin_is_told_once_that_aimharder_is_down(world):
    # Data
    device = world.push.device()
    world.user(ADMIN).turn_on(device)
    world.user(LUIS)
    read_again(world, ADMIN)
    for username in (ADMIN, LUIS):
        world.box.faults[username, "classes"] = [DOWN] * 100
    wait_for(device, ("Hay un usuario nuevo", "Entra en «Usuarios» para ver quién es.", "/admin/"))

    # Invoke method
    for _ in range(3):
        next_turn(world, ADMIN, "classes")

    # Asserts
    text = "Llevamos al menos media hora intentándolo con todas las cuentas. Mira el registro de actividad."
    wait_until(lambda: len(device.notices()) == 2, "it is told")
    assert device.notices()[1] == ("Prímer no puede conectar con AimHarder", text, "/admin/registro")


@pytest.mark.parametrize("fault", [HANG, 429, 503])
def test_a_service_that_fails_is_tried_again_without_delaying_the_others(world, fault):
    # Data
    luis, luis_phone = ready(world, LUIS)
    world.go_to(OPENS - timedelta(minutes=30))
    ana, ana_phone = ready(world, ANA)
    wait_until(lambda: world.push.received["luis@box.es"] and world.push.received["ana@box.es"], "both are on")
    world.push.faults["luis@box.es"] = [fault]

    # Invoke method
    luis.wait_for("booked")
    ana.wait_for("booked")

    # Asserts
    wait_for(ana_phone, CLASS_BOOKED)
    wait_for(luis_phone, CLASS_BOOKED)


@pytest.mark.parametrize("fault", [404, 410])
def test_a_phone_that_is_gone_is_forgotten(world, fault):
    # Data
    ana, device = ready(world)
    wait_until(lambda: world.push.received[ANA], "it is on")
    world.push.faults[ANA] = [fault]

    # Invoke method
    ana.wait_for("booked")

    # Asserts
    wait_until(lambda: 'data-endpoint=""' in ana.get("/perfil").text, "it is forgotten")
    assert device.notices() == []


def test_a_notice_that_is_not_accepted_is_not_repeated(world):
    # Data
    ana, device = ready(world)
    wait_until(lambda: world.push.received[ANA], "it is on")
    world.push.faults[ANA] = [400]

    # Invoke method
    ana.wait_for("booked")

    # Asserts
    wait_until(lambda: [detail for *_, detail in world.steps() if '"code": 400' in detail], "it is noted")
    assert device.data["endpoint"] in ana.get("/perfil").text
    assert world.push.tries[ANA] == 2


def test_a_notice_left_before_a_cut_is_sent_after_it(world):
    # Data
    ana, device = ready(world)
    wait_until(lambda: world.push.received[ANA], "it is on")
    world.push.faults[ANA] = [503]
    ana.wait_for("booked")
    wait_until(lambda: world.push.tries[ANA] == 2, "it has failed")

    # Invoke method
    world.restart()

    # Asserts
    wait_for(device, CLASS_BOOKED)


@pytest.mark.parametrize("ending", ["sign out", "other sessions", "new password", "blocked", "deleted", "turned off"])
def test_nothing_arrives_once_the_session_ends(world, ending):
    # Data
    ana, device = ready(world)
    admin = world.user(ADMIN)
    world.go_to(OPENS - timedelta(minutes=20))
    wait_until(lambda: world.push.received[ANA], "it is on")

    # Invoke method
    if ending == "sign out":
        ana.post("/salir")
    elif ending == "other sessions":
        world.user().post("/perfil/sesiones")
    elif ending == "new password":
        world.box.passwords[ANA] = "nueva"
        world.user(ANA, "nueva")
    elif ending == "blocked":
        admin.post("/admin/usuarios/bloquear", page="/admin/", username=ANA)
        admin.post("/admin/usuarios/desbloquear", page="/admin/", username=ANA)
    elif ending == "deleted":
        ana.post("/perfil/borrar")
        world.user().ask()
    else:
        ana.post("/dispositivo/quitar")
    other_phone = world.push.device("other")
    world.user(ANA, world.box.passwords[ANA]).turn_on(other_phone)
    world.go_to(OPENS)

    # Asserts
    wait_for(other_phone, CLASS_BOOKED)
    assert device.notices() == []


def test_two_accounts_in_a_phone_are_told_apart(world):
    # Data
    browser, device = world.user(), world.push.device()
    browser.post("/perfil", name="Ana López")
    browser.turn_on(device)
    browser.ask()
    browser.sign_in(LUIS)
    browser.turn_on(device)
    browser.ask()

    # Invoke method
    world.go_to(OPENS - timedelta(seconds=1))

    # Asserts
    wait_until(lambda: len(device.notices()) == 2, "both are told")
    bodies = {body for _, body, _ in device.notices()}
    assert bodies == {f"Ana López: {WOD_THURSDAY}", f"{LUIS}: {WOD_THURSDAY}"}


def test_two_sessions_of_an_account_in_a_phone_tell_it_once_and_two_phones_twice(world):
    # Data
    phone, tablet = world.push.device("phone"), world.push.device("tablet")
    for device in (phone, phone, tablet):
        browser = world.user()
        browser.turn_on(device)
    browser.ask()

    # Invoke method
    world.go_to(OPENS - timedelta(seconds=1))

    # Asserts
    wait_for(phone, CLASS_BOOKED)
    wait_for(tablet, CLASS_BOOKED)


@pytest.mark.parametrize(
    "changes",
    [
        {"endpoint": "http://127.0.0.1:1/"},
        {"endpoint": "https://example.com/a"},
        {"endpoint": ""},
        {"p256dh": "AAAA"},
        {"p256dh": "ñ"},
        {"auth": "AAAA"},
        {"auth": ""},
    ],
)
def test_an_impossible_device_is_rejected(world, changes):
    # Data
    ana = world.user()

    # Invoke method
    answer = ana.turn_on(world.push.device(), **changes)

    # Asserts
    assert answer.status_code == 400
    assert 'data-endpoint=""' in ana.get("/perfil").text


def test_a_visitor_cannot_turn_them_on_but_can_read_the_script(world):
    # Data
    visitor = Browser(world)
    data = world.push.device().data

    # Invoke method
    answers = [visitor.post(path, page="/entrar", **data) for path in ("/dispositivo", "/dispositivo/quitar")]

    # Asserts
    assert [answer.url for answer in answers] == [f"{world.url}/entrar"] * 2
    script = visitor.get("/recibir-avisos")
    assert script.headers["Content-Type"].startswith("text/javascript")
    assert script.headers["Cache-Control"] == "no-store"
