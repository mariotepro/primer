"""The notices in a real browser. Only the subscription is simulated, as it needs the service of the browser."""

import json
import os

import pytest
from playwright.sync_api import expect, sync_playwright
from world import ANA, LUIS, PASSWORD, wait_until

IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Version/18.0 Safari/604.1"
ON, OFF = "Están activados. Te avisaremos aquí", "Actívalos y te avisaremos aquí"
SUBSCRIBE = """({ endpoint, p256dh, auth }) => {
  const make = (key) => ({
    endpoint: localStorage.address ?? endpoint,
    options: { applicationServerKey: Uint8Array.from(atob(key.replaceAll("-", "+").replaceAll("_", "/")),
      (letter) => letter.charCodeAt(0)).buffer },
    toJSON: () => ({ keys: { p256dh, auth } }),
    unsubscribe: async () => { localStorage.removeItem("key_"); },
  });
  PushManager.prototype.getSubscription = async () => localStorage.key_ ? make(localStorage.key_) : null;
  PushManager.prototype.subscribe = async ({ applicationServerKey, userVisibleOnly }) => {
    if (!userVisibleOnly) throw new Error("It must be visible");
    localStorage.key_ = applicationServerKey;
    localStorage.subscriptions = Number(localStorage.subscriptions ?? 0) + 1;
    return make(applicationServerKey);
  };
}"""


@pytest.fixture
def device(world):
    """Phone of the simulated service."""
    return world.push.device()


@pytest.fixture
def open_page(world, device):
    """Return how to open a page of a phone, signed in, that can be subscribed. Nothing may go wrong in it."""
    errors = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ.get("TEST_CHROMIUM"))

        def start(permission="granted", script="", **options):
            context = browser.new_context(base_url=world.url, viewport={"width": 390, "height": 844}, **options)
            context.add_init_script(f"({SUBSCRIBE})({json.dumps(device.data)})" if not script else script)
            answer = json.dumps(permission)
            context.add_init_script(
                f"if (window.Notification) {{ let now = localStorage.asked ?? 'default';"
                f"Object.defineProperty(Notification, 'permission', {{ get: () => now }});"
                f"Notification.requestPermission = async () => (localStorage.asked = now = {answer}); }}"
            )
            page = context.new_page()
            page.on("pageerror", errors.append)
            page.on("console", lambda text: errors.append(text.text) if "Content Security" in text.text else None)
            sign_in(page, ANA)
            page.goto("/perfil")
            return page

        yield start
        browser.close()
    assert errors == []


def switch(page):
    """Return what turns the notices on and off."""
    return page.get_by_role("switch", name="Avisos en este dispositivo")


def sign_in(page, username, password=PASSWORD):
    """Fill in the form."""
    page.goto("/entrar?otra=1")
    page.get_by_label("Correo de AimHarder").fill(username)
    page.get_by_label("Contraseña de AimHarder").fill(password)
    page.get_by_role("button", name="Entrar").click()
    page.wait_for_url(lambda address: "/entrar" not in address)


def test_turning_them_on_and_off(world, open_page, device):
    # Data
    page = open_page()
    expect(page.get_by_text(OFF)).to_be_visible()

    # Invoke method
    switch(page).click()

    # Asserts
    expect(page.get_by_text(ON)).to_be_visible()
    expect(page.get_by_text(OFF)).to_be_hidden()
    expect(switch(page)).to_be_checked()
    wait_until(lambda: world.push.received["phone"], "the first one arrives")
    page.reload()
    expect(page.get_by_text(ON)).to_be_visible()
    switch(page).click()
    expect(page.get_by_text(OFF)).to_be_visible()
    page.reload()
    expect(page.get_by_text(OFF)).to_be_visible()
    expect(switch(page)).not_to_be_checked()
    assert 'data-endpoint=""' in page.content()
    assert page.evaluate("localStorage.subscriptions") == "1"


def test_not_giving_permission_explains_what_to_do(open_page):
    # Data
    page = open_page(permission="denied")

    # Invoke method
    switch(page).click()

    # Asserts
    expect(page.get_by_text("Este dispositivo no deja que Prímer te avise")).to_be_visible()
    expect(page.get_by_text(OFF)).to_be_hidden()


@pytest.mark.parametrize(
    ("options", "text"),
    [
        ({"user_agent": IPHONE}, "añade Prímer a la pantalla de inicio"),
        ({}, "Este navegador no puede recibir avisos"),
    ],
)
def test_a_browser_without_notices_explains_what_to_do(open_page, options, text):
    # Invoke method
    page = open_page(script="delete window.PushManager", **options)

    # Asserts
    expect(page.get_by_text(text)).to_be_visible()
    expect(page.get_by_text(OFF)).to_be_hidden()
    expect(switch(page)).to_be_hidden()


def test_a_failure_when_turning_them_off_leaves_them_on(open_page):
    # Data
    page = open_page()
    switch(page).click()
    expect(page.get_by_text(ON)).to_be_visible()
    page.route("**/dispositivo/quitar", lambda route: route.abort(), times=1)

    # Invoke method
    switch(page).click()

    # Asserts
    expect(page.get_by_text("No hemos podido desactivar los avisos")).to_be_visible()
    expect(switch(page)).to_be_checked()


def test_a_failure_is_explained_and_can_be_tried_again(open_page):
    # Data
    page = open_page()
    page.route("**/dispositivo", lambda route: route.abort(), times=1)
    button = switch(page)

    # Invoke method
    button.click()
    expect(page.get_by_text("No hemos podido activar los avisos")).to_be_visible()
    button.click()

    # Asserts
    expect(page.get_by_text(ON)).to_be_visible()
    expect(page.get_by_text("No hemos podido activar los avisos")).to_be_hidden()


def test_they_go_on_after_signing_in_again_but_only_for_who_turned_them_on(world, open_page, device):
    # Data
    page = open_page()
    switch(page).click()
    expect(page.get_by_text(ON)).to_be_visible()

    # Invoke method
    world.box.passwords[ANA] = "nueva"
    sign_in(page, ANA, "nueva")
    page.goto("/perfil")

    # Asserts
    expect(page.get_by_text(ON)).to_be_visible()
    sign_in(page, LUIS)
    page.goto("/perfil")
    expect(page.get_by_text(OFF)).to_be_visible()
    assert 'data-endpoint=""' in page.content()


def test_an_address_changed_by_the_browser_is_saved(world, open_page, device):
    # Data
    page = open_page()
    switch(page).click()
    expect(page.get_by_text(ON)).to_be_visible()

    # Invoke method
    page.evaluate("address => { localStorage.address = address; }", f"{device.data['endpoint']}new")
    page.goto("/")
    page.goto("/perfil")

    # Asserts
    wait_until(lambda: "phonenew" in page.request.get("/perfil").text(), "the new address is saved")


def test_a_notice_is_shown_and_opens_its_page(open_page):
    # Data
    page = open_page()
    page.context.grant_permissions(["notifications"])
    switch(page).click()
    expect(page.get_by_text(ON)).to_be_visible()
    [worker] = page.context.service_workers
    worker.evaluate(
        """() => {
          self.shown = [];
          self.registration.showNotification = async (title, options) => { self.shown.push({ title, ...options }); };
          self.clients.openWindow = async (address) => { self.opened = address; };
        }"""
    )

    # Invoke method
    worker.evaluate(
        """() => {
          const data = JSON.stringify({ title: "Clase reservada", body: "WOD", page: "/mis-clases" });
          self.dispatchEvent(new PushEvent("push", { data }));
          const click = new ExtendableEvent("notificationclick");
          click.notification = { data: "/mis-clases", close: () => { self.closed = true; } };
          self.dispatchEvent(click);
        }"""
    )

    # Asserts
    assert worker.evaluate("[self.shown, self.closed, self.opened]") == [
        [
            {
                "title": "Clase reservada",
                "body": "WOD",
                "tag": "Clase reservada WOD",
                "icon": "/static/logo.png",
                "lang": "es",
                "data": "/mis-clases",
            }
        ],
        True,
        "/mis-clases",
    ]
