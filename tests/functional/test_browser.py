"""What the JavaScript of the website does, in a real browser."""

import os
import re

import pytest
from fake_aimharder import CUT_BEFORE, WOD
from playwright.sync_api import expect, sync_playwright
from world import ANA, OPENS, PASSWORD

PLACE = (WOD, "20270107")
THURSDAY = "/?dia=2027-01-07"
PHONE = {"width": 390, "height": 844}


@pytest.fixture
def errors():
    """What has gone wrong in the page."""
    return []


@pytest.fixture
def page(world, errors):
    """Page of a phone, signed in, on the day of the classes."""
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("TEST_CHROMIUM"))
        new_page = browser.new_page(viewport=PHONE, has_touch=True, base_url=world.url)
        new_page.on("pageerror", errors.append)
        # Also what the browser blocks because of the headers of the app.
        new_page.on("console", lambda text: errors.append(text.text) if "Content Security" in text.text else None)
        new_page.goto("/entrar")
        new_page.get_by_label("Correo de AimHarder").fill(ANA)
        new_page.get_by_label("Contraseña de AimHarder").fill(PASSWORD)
        new_page.get_by_role("button", name="Entrar").click()
        new_page.goto(THURSDAY)
        yield new_page
        browser.close()
        assert errors == []


def wod(page):
    """Return the box of the WOD."""
    return page.locator("#classes li", has_text="WOD")


def ask(page):
    """Press the button of the WOD, which appears alone when the schedule is read."""
    page.get_by_role("button", name="Programar WOD").click()
    expect(wod(page)).to_contain_text("Programada")


def test_a_double_tap_asks_once_and_does_not_reload(world, page):
    # Data
    sent = []
    page.on("request", lambda request: sent.append(request.url) if request.method == "POST" else None)
    button = page.get_by_role("button", name="Programar WOD")
    button.wait_for()
    page.evaluate("window.isSamePage = true")

    # Invoke method
    button.dblclick()

    # Asserts
    expect(wod(page)).to_contain_text("Programada")
    assert len([url for url in sent if "/reservas" in url]) == 1
    assert page.evaluate("window.isSamePage")


def test_the_page_follows_the_booking_alone(world, page):
    # Data
    ask(page)

    # Invoke method
    world.go_to(OPENS)

    # Asserts
    expect(wod(page)).to_contain_text("Reservada", timeout=10_000)


def test_without_connection_it_says_so_and_nothing_is_lost(world, page):
    # Data
    button = page.get_by_role("button", name="Programar WOD")
    button.wait_for()

    # Invoke method
    page.context.set_offline(True)
    button.click()
    expect(page.locator(".toast")).to_contain_text("No hay conexión con Prímer")
    page.context.set_offline(False)

    # Asserts
    ask(page)


def test_changing_the_day_and_the_filter(world, page):
    # Data
    page.get_by_role("button", name="Programar WOD").wait_for()

    # Invoke method
    page.locator(".filter summary").click()
    page.locator(".filter").get_by_label("CORE").check()
    expect(page.locator("#classes li")).to_have_count(1)
    page.locator('.days a[href*="2027-01-08"]').click()

    # Asserts
    expect(page).to_have_url(re.compile("2027-01-08"))
    expect(page.locator("#classes li")).to_have_count(1)
    expect(page.locator("#classes")).to_contain_text("CORE")


@pytest.mark.parametrize("confirm", [True, False])
def test_cancelling_asks_first_over_the_page(world, page, confirm):
    # Data
    ask(page)
    world.go_to(OPENS)
    page.get_by_role("link", name="Cancelar WOD").click(timeout=10_000)
    question = page.locator("dialog[open]")
    expect(question).to_contain_text("¿Cancelar esta clase?")

    # Invoke method
    if confirm:
        question.get_by_role("button", name="Sí, cancelar").click()
    else:
        question.get_by_role("link", name="No, volver").click()

    # Asserts
    expect(question).to_have_count(0)
    expect(wod(page)).to_contain_text("Reservar" if confirm else "Reservada")
    assert (ANA in world.box.places[PLACE]) != confirm


def test_a_failure_is_shown_over_the_page_until_it_is_understood(world, page):
    # Data
    world.box.faults[ANA, "book"] = [CUT_BEFORE, {"bookState": -1}]
    ask(page)
    world.go_to(OPENS)
    expect(wod(page)).to_contain_text("No reservada", timeout=10_000)
    window = page.get_by_role("dialog", name="No hemos podido reservar esta clase")

    # Invoke method
    page.goto("/")
    expect(window).to_contain_text("La clase está llena y su lista de espera también. Elige otra clase.")
    is_modal = page.evaluate("document.querySelector('#failures').matches(':modal')")
    if folder := os.environ.get("TEST_SCREENSHOTS"):
        page.screenshot(path=f"{folder}/aviso.png")
    page.keyboard.press("Escape")
    page.goto("/")
    expect(window).to_be_visible()
    window.get_by_role("button", name="Entendido").click()

    # Asserts
    assert is_modal
    expect(page.get_by_role("heading", name="Horario")).to_be_visible()
    expect(window).to_have_count(0)


def test_the_menu_opens_and_closes(world, page):
    # Data
    menu = page.locator("#pages")

    # Invoke method
    page.get_by_role("button", name="Menú", exact=True).click()
    expect(menu).to_be_visible()
    menu.get_by_role("link", name="Mis clases").click()

    # Asserts
    expect(page.get_by_role("heading", name="Mis clases")).to_be_visible()
    expect(menu).to_be_hidden()


def test_the_browser_loads_the_app_but_nothing_else(world, page, errors):
    # Data
    ask(page)

    # Invoke method
    color = wod(page).evaluate("place => getComputedStyle(place).borderLeftColor")
    styles = page.evaluate("document.styleSheets.length")
    blocked = page.evaluate(
        """() => new Promise((resolve) => {
            document.addEventListener("securitypolicyviolation", (event) => resolve(event.violatedDirective));
            const script = document.createElement("script");
            script.textContent = "window.isAttacked = true";
            document.body.append(script);
        })"""
    )

    # Asserts
    assert color == "rgb(32, 128, 223)"
    assert styles == 1
    assert blocked == "script-src-elem"
    assert not page.evaluate("window.isAttacked")
    # The only one is that of the attack.
    assert len(errors) == 1
    errors.clear()


def test_a_fixed_class_is_chosen_and_dropped_without_reloading(world, page):
    # Data
    page.goto("/clases-fijas?dia=3")
    page.evaluate("window.isSamePage = true")

    # Invoke method
    page.get_by_role("button", name="Fijar WOD cada jueves").click()
    expect(wod(page)).to_contain_text("La próxima, el jueves 07/01")
    expect(page.locator(".chosen")).to_contain_text("jue 07:30 WOD")
    if folder := os.environ.get("TEST_SCREENSHOTS"):
        page.screenshot(path=f"{folder}/clases-fijas.png")
    page.locator(".days").get_by_text("lun").click()
    expect(page.get_by_role("button", name="Fijar WOD cada lunes")).to_be_visible()
    page.locator(".filter summary").click()
    page.locator(".filter").get_by_label("CORE").check()
    expect(page.locator("#classes li")).to_have_count(1)
    is_same_page = page.evaluate("window.isSamePage")
    page.goto("/mis-clases")
    page.get_by_role("link", name="Quitar WOD del 07/01").click()
    question = page.locator("dialog[open]")
    expect(question).to_contain_text("¿Qué quieres quitar?")
    if folder:
        page.screenshot(path=f"{folder}/quitar.png")
    question.get_by_role("button", name="Quitar todos los jueves").click()

    # Asserts
    assert is_same_page
    expect(question).to_have_count(0)
    expect(page.locator("main")).to_contain_text("Todavía no tienes clases")
