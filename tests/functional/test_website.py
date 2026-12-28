"""Use cases of the website that are not booking, each through every way it can end."""

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from fake_aimharder import (
    BOOKED,
    CORE,
    CUT_AFTER,
    CUT_BEFORE,
    DOWN,
    HANG_AFTER,
    NOT_JSON,
    REDIRECTED,
    REJECTED,
    WAITLISTED,
    WOD,
)
from cryptography.fernet import Fernet
from world import ADMIN, ANA, LUIS, MORNING, OPENS, STARTS, Browser, wait_until

PLACE = (WOD, "20270107")
DAYS_READ = 16
# When everyone is read again, as soon as something wakes the watcher.
NEXT_TURN = MORNING + timedelta(minutes=31)
FAULTS = pytest.mark.parametrize("fault", [CUT_BEFORE, DOWN, NOT_JSON], ids=["cut", "down", "not json"])


@pytest.mark.parametrize("known", [False, True], ids=["new", "known"])
@pytest.mark.parametrize("name", [ANA, " ANA@box.es "], ids=["exact", "other case"])
def test_signing_in(world, known, name):
    # Data
    if known:
        world.user().post("/perfil", name="Ana")

    # Invoke method
    page = Browser(world).sign_in(name)

    # Asserts
    assert "Horario" in page.text
    assert ("Ana" in page.text) == known


@pytest.mark.parametrize(("username", "password"), [(ANA, "mala"), ("nadie@box.es", "buena")])
def test_signing_in_with_wrong_data(world, username, password):
    # Invoke method
    page = Browser(world).sign_in(username, password)

    # Asserts
    assert page.status_code == 401
    assert "El correo o la contraseña no son correctos" in page.text


@FAULTS
def test_signing_in_while_aimharder_fails(world, fault):
    # Data
    world.box.faults[ANA, "login"] = [fault]
    browser = Browser(world)

    # Invoke method
    during = browser.sign_in(ANA)
    after = browser.sign_in(ANA)

    # Asserts
    assert "AimHarder no responde" in during.text
    assert "Horario" in after.text


def test_an_old_password_asks_to_sign_in_again(world):
    # Data
    ana, luis = world.user(), world.user(LUIS)
    # A class that does not open during the test.
    ana.ask(STARTS + timedelta(days=4))
    world.box.passwords[ANA] = "nueva"

    # Invoke method
    world.go_to(NEXT_TURN)
    luis.sign_in(LUIS)
    wait_until(lambda: "AimHarder ya no acepta tu contraseña guardada" in ana.get("/").text, "ana has to sign in again")
    ana.sign_in(ANA, "nueva")

    # Asserts
    assert ana.statuses() == ["pending"]
    assert "Horario" in luis.get("/").text


def test_several_accounts_in_the_same_browser(world):
    # Data
    browser = world.user()
    browser.ask()
    old_token = browser.get("/perfil").text.split('name="csrf_token" value="')[1].split('"')[0]

    # Invoke method
    browser.sign_in(LUIS)
    as_luis = browser.statuses()
    old_page = browser.http.post(world.url + "/reservas/1/quitar", data={"csrf_token": old_token})
    browser.post("/cuenta", username=ANA)
    as_ana = browser.statuses()
    foreign = browser.post("/cuenta", username=ADMIN)
    browser.post("/salir")

    # Asserts
    assert (as_luis, as_ana) == ([], ["pending"])
    assert "Vuelve a intentarlo" in old_page.text
    assert foreign.status_code == 403
    assert LUIS in browser.get("/perfil").text


@pytest.mark.parametrize(
    "path", ["/", "/mis-clases", "/perfil", "/acerca-de", "/cambios", "/admin/", "/admin/registro"]
)
@pytest.mark.parametrize("who", ["visitor", ANA, ADMIN])
def test_who_can_open_each_page(world, path, who):
    # Data
    browser = Browser(world) if who == "visitor" else world.user(who)

    # Invoke method
    page = browser.get(path)

    # Asserts
    if who == "visitor":
        assert page.url.endswith("/entrar")
    else:
        assert page.status_code == (403 if path.startswith("/admin") and who != ADMIN else 200)


def test_the_schedule_hides_what_cannot_be_booked(world):
    # Data
    world.box.changes[CORE, "20270104"] = {"cancelledId": 5}
    ana = world.user()
    wait_until(lambda: "WOD" in ana.get("/").text, "the schedule is read")

    # Invoke method
    before = ana.get("/").text
    world.go_to(MORNING + timedelta(hours=1))
    after = ana.get("/").text

    # Asserts
    assert 'aria-label="Reservar WOD a las 07:30"' in before
    assert "CORE a las" not in before
    assert "No quedan clases" in after


def names(browser):
    """Return which classes a user sees on Tuesday."""
    page = browser.get("/?dia=2027-01-05").text
    return [name for name in ("WOD", "CORE") if f"{name} a las" in page]


@pytest.mark.parametrize("moment", [MORNING, NEXT_TURN], ids=["only luis is read", "everyone is read"])
def test_each_user_sees_the_schedule_of_their_fee(world, moment):
    # Data
    world.box.hidden[LUIS] = {CORE}
    browsers = [world.user(name) for name in (ADMIN, LUIS, ANA)]
    expected = [["WOD", "CORE"], ["WOD"], ["WOD", "CORE"]]
    wait_until(lambda: [names(b) for b in browsers] == expected, "each one sees their own")
    read = world.box.count(LUIS, "classes")

    # Invoke method
    world.go_to(moment)
    browsers[1].sign_in(LUIS)
    wait_until(lambda: world.box.count(LUIS, "classes") >= read + DAYS_READ, "luis is read again")

    # Asserts
    assert [names(b) for b in browsers] == expected
    foreign = browsers[1].post("/reservas", day="2027-01-05", class_id=CORE)
    assert "Esa clase ya no está disponible" in foreign.text


def test_the_schedule_is_shown_at_once_after_a_restart_and_while_aimharder_fails(world):
    # Data
    ana = world.user()
    wait_until(lambda: names(ana), "the schedule is read")
    world.box.faults[ANA, "login"] = [DOWN] * 100

    # Invoke method
    world.restart()

    # Asserts
    assert names(ana) == ["WOD", "CORE"]


@FAULTS
def test_a_first_reading_that_fails_is_repeated_when_opening_the_schedule(world, fault):
    # Data
    luis = world.user(LUIS)
    wait_until(lambda: names(luis), "the schedule of luis is read")
    world.box.faults[ANA, "classes"] = [fault]

    # Invoke method
    ana = world.user()
    during = ana.get("/").text

    # Asserts
    assert "El horario se está cargando" in during
    wait_until(lambda: names(ana) == ["WOD", "CORE"], "the schedule of ana is read")


@pytest.mark.parametrize(("types", "shown"), [([], [True, True]), (["WOD"], [True, False]), (["YOGA"], [True, True])])
def test_the_filter(world, types, shown):
    # Data
    ana = world.user()
    wait_until(lambda: "WOD a las" in ana.get("/?dia=2027-01-05").text, "the schedule is read")

    # Invoke method
    page = ana.post("/filtro", page="/", day="2027-01-05", class_type=types).text

    # Asserts
    assert [f"{name} a las" in page for name in ("WOD", "CORE")] == shown


@pytest.mark.parametrize(
    ("day", "class_id", "status"),
    [
        ("2027-01-07", "99", 200),
        ("2027-01-03", "1", 200),
        ("2099-01-01", "1", 200),
        ("ayer", "1", 400),
        ("2027-01-07", "uno", 400),
        ("2027-02-30", "1", 400),
        ("", "", 400),
    ],
)
def test_asking_for_a_class_that_does_not_exist(world, day, class_id, status):
    # Data
    ana = world.user()

    # Invoke method
    page = ana.post("/reservas", day=day, class_id=class_id)

    # Asserts
    assert page.status_code == status
    assert ("Esa clase ya no está disponible" if status == 200 else "Algo ha fallado") in page.text
    assert ana.statuses() == []


def test_asking_twice_keeps_one_request(world):
    # Data
    ana = world.user()

    # Invoke method
    ana.ask()
    ana.post("/reservas", day="2027-01-07", class_id=WOD)

    # Asserts
    assert ana.statuses() == ["pending"]


@pytest.mark.parametrize(
    ("answers", "accepts", "left", "text"),
    [
        ([], False, [], "Hemos cancelado tu clase en AimHarder"),
        ([{"cancelState": 2, "limitMssg": "Fuera de plazo"}], False, ["booked"], "AimHarder dice: «Fuera de plazo»"),
        ([{"cancelState": 2}], True, [], "Hemos cancelado tu clase en AimHarder"),
        ([{"cancelState": 3, "errorMssg": "No se puede"}], False, ["booked"], "AimHarder dice: «No se puede»"),
        ([{}], False, ["booked"], "AimHarder no ha cancelado la clase, así que sigues"),
        ([{"cancelState": 1}], False, ["booked"], "AimHarder no ha cancelado la clase, así que sigues"),
        ([CUT_BEFORE], False, ["booked"], "AimHarder no ha cancelado la clase, así que sigues"),
        ([CUT_AFTER], False, [], "Hemos cancelado tu clase en AimHarder"),
        ([DOWN], False, ["booked"], "AimHarder no ha cancelado la clase, así que sigues"),
        ([[]], False, ["booked"], "AimHarder no ha cancelado la clase, así que sigues"),
    ],
    ids=[
        "on time",
        "late",
        "late and accepted",
        "rejected",
        "empty",
        "said but not done",
        "cut before",
        "cut after",
        "down",
        "a list",
    ],
)
@pytest.mark.parametrize("state", ["booked", "waitlisted"])
def test_cancelling_a_place(world, state, answers, accepts, left, text):
    # Data
    world.box.places[PLACE][ANA] = BOOKED if state == "booked" else WAITLISTED
    ana = world.user()
    ana.wait_for(state)
    world.box.faults[ANA, "cancel"] = list(answers)
    address = f"/reservas/{ana.request_id()}/cancelar"

    # Invoke method
    question = ana.get(address)
    page = ana.post(address)
    if accepts:
        page = ana.post(address, accept_loss="1")

    # Asserts
    assert "¿Cancelar esta clase?" in question.text
    assert text in page.text
    assert ana.statuses() == [state] * len(left)
    assert (ANA in world.box.places[PLACE]) == bool(left)


def test_cancelling_a_place_that_is_already_lost(world):
    # Data
    world.box.places[PLACE][ANA] = BOOKED
    ana = world.user()
    ana.wait_for("booked")
    world.box.places[PLACE].clear()

    # Invoke method
    page = ana.post(f"/reservas/{ana.request_id()}/cancelar")

    # Asserts
    assert "AimHarder ya no tenía esta clase a tu nombre" in page.text
    assert "Ese día todavía tienes" not in page.text
    assert world.box.count(ANA, "cancel") == 0
    assert ana.statuses() == []
    assert ana.failures() == ""


def test_what_happens_with_a_class_can_be_found_out_later(world):
    # Data
    [ana] = world.open_with(ANA)
    ana.wait_for("booked")
    world.box.faults[ANA, "cancel"] = [{"cancelState": 2, "limitMssg": "Fuera de plazo"}]
    address = f"/reservas/{ana.request_id()}/cancelar"

    # Invoke method
    ana.get(address)
    ana.post(address)
    ana.post(address, accept_loss="1")

    # Asserts
    steps = world.steps()
    done = [(source, action) for source, action, _ in steps]
    late = [
        ("user", "site.confirm_cancel"),
        ("aimharder", "class before cancelling"),
        ("aimharder", "cancel"),
        ("user", "site.cancel_place"),
    ]
    accepted = [
        ("aimharder", "class before cancelling"),
        ("aimharder", "cancel"),
        ("aimharder", "class after cancelling"),
        ("user", "site.cancel_place"),
    ]
    assert done[-8:] == late + accepted
    assert "Fuera de plazo" in steps[-6][2]
    assert "Hemos cancelado tu clase" in steps[-1][2]
    assert "buena" not in str(steps)


def test_cancelling_a_place_changed_for_another_in_aimharder(world):
    # Data
    [ana] = world.open_with(ANA)
    ana.wait_for("booked")
    world.box.places[PLACE].clear()
    world.box.places[CORE, PLACE[1]][ANA] = BOOKED

    # Invoke method
    page = ana.post(f"/reservas/{ana.request_id()}/cancelar")

    # Asserts
    assert "Ese día todavía tienes a tu nombre CORE a las 19:00" in page.text
    assert world.box.count(ANA, "cancel") == 0
    ana.wait_for("booked")
    assert ana.failures() == ""


def test_a_place_with_an_unknown_status_is_kept_and_can_be_cancelled(world):
    # Data
    [ana] = world.open_with(ANA)
    ana.wait_for("booked")
    world.box.places[PLACE][ANA] = 7
    reads = world.box.count(ANA, "classes")
    ana.sign_in(ANA)
    wait_until(lambda: world.box.count(ANA, "classes") >= reads + 16, "the places are read again")
    kept = ana.statuses()

    # Invoke method
    page = ana.post(f"/reservas/{ana.request_id()}/cancelar")

    # Asserts
    assert kept == ["booked"]
    assert "Hemos cancelado tu clase en AimHarder" in page.text
    assert world.box.places[PLACE] == {}


def test_cancelling_when_aimharder_does_not_show_the_class(world):
    # Data
    [ana] = world.open_with(ANA)
    ana.wait_for("booked")
    world.box.faults[ANA, "classes"] = [{"bookings": []}]

    # Invoke method
    page = ana.post(f"/reservas/{ana.request_id()}/cancelar")

    # Asserts
    assert "AimHarder no responde" in page.text
    assert ana.statuses() == ["booked"]
    assert world.box.count(ANA, "cancel") == 0


@pytest.mark.parametrize("change", ["lost", "cancelled", "moved"])
def test_a_place_that_changes_in_aimharder_is_told_once(world, change):
    # Data
    [ana] = world.open_with(ANA)
    ana.wait_for("booked")
    if change == "lost":
        world.box.hidden[ANA].add(WOD)
    else:
        world.box.changes[PLACE] = {"cancelledId": 5} if change == "cancelled" else {"timeid": "0830_60"}

    # Invoke method
    ana.sign_in(ANA)
    told = wait_until(ana.failures, "it is told")
    number = re.search(r'name="request_id" value="(\d+)"', ana.get("/").text)[1]
    ana.post("/avisos", request_id=number)

    # Asserts
    assert ("Has perdido tu plaza en esta clase" if change == "lost" else "El box ha anulado la clase") in told
    assert ana.failures() == ""


@pytest.mark.parametrize("capacity", [0, 1], ids=["waiting list", "booked"])
def test_a_class_booked_here_and_cancelled_in_aimharder_is_dropped_and_told(world, capacity):
    # Data
    world.box.capacity = capacity
    [ana] = world.open_with(ANA)
    ana.wait_for("booked" if capacity else "waitlisted")

    # Invoke method
    world.box.places[PLACE].clear()
    ana.sign_in(ANA)
    told = wait_until(ana.failures, "it is told")
    number = re.search(r'name="request_id" value="(\d+)"', ana.get("/").text)[1]
    listed = ana.statuses()
    ana.post("/avisos", request_id=number)

    # Asserts
    assert ("Se ha cancelado tu reserva de" if capacity else "Ya no estás en la lista de espera de") in told
    assert "no podemos saber si has sido tú o el box" in told
    assert listed == []
    assert ana.failures() == ""
    assert world.box.count(ANA, "book") == 1


def test_a_place_got_outside_appears_and_disappears(world):
    # Data
    world.box.places[PLACE][ANA] = BOOKED
    ana = world.user()
    ana.wait_for("booked")

    # Invoke method
    world.box.places[PLACE].clear()
    ana.sign_in(ANA)
    told = wait_until(ana.failures, "it is told")
    number = re.search(r'name="request_id" value="(\d+)"', ana.get("/").text)[1]
    listed = ana.statuses()
    ana.post("/avisos", request_id=number)

    # Asserts
    assert "Se ha cancelado tu reserva de" in told
    assert "no podemos saber si has sido tú o el box" in told
    assert listed == []
    assert ana.failures() == ""


@pytest.mark.parametrize(("name", "shown"), [("Ana", "Ana"), ("<b>Ana</b>", "&lt;b&gt;Ana"), ("A" * 50, "A" * 40)])
def test_changing_the_name(world, name, shown):
    # Invoke method
    page = world.user().post("/perfil", name=name).text

    # Asserts
    assert f"<strong>{shown}" in page
    assert "A" * 41 not in page


def test_deleting_the_account_while_it_is_booking(world):
    # Data
    world.box.faults[ANA, "book"] = [HANG_AFTER]
    admin, ana = world.user(ADMIN), world.open_with(ANA)[0]
    wait_until(lambda: world.box.places[PLACE], "AimHarder has given the place")

    # Invoke method
    page = ana.post("/perfil/borrar")
    world.box.released.set()
    admin.sign_in(ADMIN)

    # Asserts
    assert "Hemos borrado la cuenta" in page.text
    assert ana.get("/").url.endswith("/entrar")
    pages = ("/admin/", *(f"/admin/registro?ver={part}" for part in ("reservas", "horario", "accesos")))
    assert ANA not in "".join(admin.get(path).text for path in pages)


def test_blocking_and_unblocking_a_user(world):
    # Data
    admin, ana = world.user(ADMIN), world.user()
    ana.ask()

    # Invoke method
    blocked = admin.post("/admin/usuarios/bloquear", username=ANA).text
    inside = ana.get("/")
    again = Browser(world).sign_in(ANA)
    world.go_to(OPENS + timedelta(seconds=1))
    booked_while_blocked = world.box.count(ANA, "book")
    unblocked = admin.post("/admin/usuarios/desbloquear", username=ANA).text
    ana.sign_in(ANA)

    # Asserts
    assert f"Has bloqueado a {ANA}" in blocked
    assert f"Has desbloqueado a {ANA}" in unblocked
    assert "Tu cuenta está bloqueada" in inside.text
    assert again.status_code == 403
    assert booked_while_blocked == 0
    ana.wait_for("booked")


def test_the_admin_deletes_others_but_not_themselves(world):
    # Data
    admin, ana = world.user(ADMIN), world.user()

    # Invoke method
    told = [admin.post("/admin/usuarios/borrar", page="/admin/", username=name).text for name in (ADMIN, ANA)]

    # Asserts
    text = f"Has borrado la cuenta {ANA} y sus datos."
    assert [text in page for page in told] == [False, True]
    assert text not in admin.get("/admin/").text
    assert ana.get("/").url.endswith("/entrar")
    assert "Usuarios" in admin.get("/admin/").text


@pytest.mark.parametrize("action", ["quitar", "cancelar"])
def test_nobody_touches_the_classes_of_another(world, action):
    # Data
    world.box.places[PLACE][ANA] = BOOKED
    ana, luis = world.user(), world.user(LUIS)
    ana.wait_for("booked")

    # Invoke method
    luis.post(f"/reservas/{ana.request_id()}/{action}")
    luis.post("/admin/usuarios/borrar", username=ANA)

    # Asserts
    assert ana.statuses() == ["booked"]
    assert world.box.places[PLACE] == {ANA: BOOKED}


def test_the_admin_reads_the_technical_reason_and_the_user_a_simple_one(world):
    # Data
    world.box.faults[ANA, "login"] = []
    admin = world.user(ADMIN)
    ana = world.user()
    ana.ask()
    world.box.faults[ANA, "book"] = [{"bookState": -12, "errorMssg": "Penalización en curso.<br>Más de 0 reservas"}]

    # Invoke method
    world.go_to(OPENS - timedelta(seconds=1))
    told = wait_until(ana.failures, "it is told")

    # Asserts
    assert "AimHarder no te deja reservar porque tienes una penalización" in told
    assert "Más de 0 reservas" not in told
    log = admin.get("/admin/registro").text
    assert "Penalización en curso. Más de 0 reservas</small>" in log
    assert "bookState" not in log


def test_the_app_starts_again_with_everything_it_had(world):
    # Data
    ana = world.user()
    ana.ask()
    ana.ask(STARTS + timedelta(days=4), CORE)

    # Invoke method
    world.restart()

    # Asserts
    assert ana.statuses() == ["pending", "pending"]
    assert "Horario actualizado el" in ana.get("/").text


def test_a_rejected_password_does_not_stop_the_others(world):
    # Data
    world.user(ADMIN)
    luis = world.user(LUIS)
    world.box.faults[ADMIN, "login"] = [REJECTED] * 100
    world.box.places[PLACE][LUIS] = BOOKED

    # Invoke method
    world.go_to(NEXT_TURN)
    luis.sign_in(LUIS)

    # Asserts
    luis.wait_for("booked")


@pytest.mark.parametrize("ending", ["sign out", "new password", "delete"])
def test_a_copied_cookie_does_not_outlive_the_session(world, ending):
    # Data
    ana, thief = world.user(), Browser(world)
    thief.http.cookies.update(ana.http.cookies)
    before = thief.get("/perfil").url

    # Invoke method
    if ending == "sign out":
        ana.post("/salir")
    elif ending == "delete":
        ana.post("/perfil/borrar")
        world.user()
    else:
        world.box.passwords[ANA] = "nueva"
        Browser(world).sign_in(ANA, "nueva")
    after = thief.get("/perfil")

    # Asserts
    assert before.endswith("/perfil")
    assert after.url.endswith("/entrar")
    assert "Tu sesión se ha cerrado" in after.text


def test_closing_the_other_sessions_keeps_this_one(world):
    # Data
    ana, lost, luis = world.user(), world.user(), world.user(LUIS)

    # Invoke method
    page = ana.post("/perfil/sesiones")

    # Asserts
    assert "Hemos cerrado tus otras sesiones" in page.text
    assert ana.get("/perfil").url.endswith("/perfil")
    assert "Tu sesión se ha cerrado" in lost.get("/perfil").text
    assert luis.get("/perfil").url.endswith("/perfil")


def test_the_password_is_not_sent_to_where_aimharder_redirects(world):
    # Data
    world.box.faults[ANA, "login"] = [REDIRECTED]
    ana = Browser(world)

    # Invoke method
    page = ana.sign_in(ANA)

    # Asserts
    assert "AimHarder no responde" in page.text
    assert world.box.count(ANA, "login") == 1


def test_the_app_keeps_working_while_aimharder_hangs(world):
    # Data
    luis = world.user(LUIS)
    world.box.faults[ANA, "login"] = [HANG_AFTER] * 4
    with ThreadPoolExecutor() as people:
        # Invoke method
        waiting = [people.submit(Browser(world).sign_in, ANA) for _ in range(4)]
        wait_until(lambda: world.box.count(ANA, "login") == 4, "all are waiting")
        page = luis.get("/")
        another = Browser(world).sign_in(ADMIN)
        world.box.released.set()
        [person.result() for person in waiting]

    # Asserts
    assert page.elapsed < timedelta(seconds=2)
    assert "Hay demasiada gente a la vez" in another.text


def test_guessing_a_password_is_stopped(world):
    # Data
    thief = Browser(world)

    # Invoke method
    codes = [thief.sign_in(ANA, "mala").status_code for _ in range(12)]

    # Asserts
    assert codes == [401] * 10 + [429] * 2
    assert world.box.count(ANA, "login") == 10


@pytest.mark.parametrize("pieces", [False, True], ids=["whole", "in pieces"])
def test_a_huge_form_is_rejected(world, pieces):
    # Data
    body = b"a" * 1_000_000

    # Invoke method
    answer = Browser(world).http.post(world.url + "/entrar", data=iter([body]) if pieces else body, timeout=10)

    # Asserts
    assert answer.status_code == 413


def test_the_key_can_be_changed_without_anyone_noticing(world):
    # Data
    admin = world.user(ADMIN)
    [ana] = world.open_with(ANA)
    old, new = world.environment["PRIMER_KEY"], Fernet.generate_key().decode()

    # Invoke method
    world.stop()
    world.environment["PRIMER_KEY"] = f"{new},{old}"
    world.start()
    world.go_to(world.now() + timedelta(minutes=2))
    during = [browser.get("/").url for browser in (admin, ana)]
    world.stop()
    world.environment["PRIMER_KEY"] = new
    world.start()

    # Asserts
    assert not [url for url in during if "entrar" in url]
    ana.wait_for("booked")
    assert "Usuarios</h1>" in admin.get("/admin/").text
