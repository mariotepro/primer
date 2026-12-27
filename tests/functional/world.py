"""The app running for real, in its own process, against the simulated AimHarder."""

import os
import re
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import requests
from cryptography.fernet import Fernet
from fake_aimharder import WOD, FakeAimHarder
from fake_push import FakePush

ADMIN, ANA, LUIS = "admin@box.es", "ana@box.es", "luis@box.es"
PASSWORD = "buena"
# Monday. The WOD of Thursday opens half an hour later.
MORNING = datetime(2027, 1, 4, 7, 0)
OPENS = datetime(2027, 1, 4, 7, 30)
STARTS = datetime(2027, 1, 7, 7, 30)
PATIENCE_SECONDS = 15


def wait_until(condition, what):
    """Wait for something to happen, and return it."""
    limit = time.monotonic() + PATIENCE_SECONDS
    while time.monotonic() < limit:
        if result := condition():
            return result
        time.sleep(0.03)
    raise AssertionError(f"It has not happened: {what}")


class World:
    """The app, AimHarder and the clock that both share."""

    def __init__(self, folder):
        """Prepare everything, without starting the app."""
        self.folder, self.process = folder, None
        self.clock_file = folder / "clock"
        self.go_to(MORNING)
        self.box = FakeAimHarder(self.now)
        self.box.passwords = dict.fromkeys((ADMIN, ANA, LUIS), PASSWORD)
        self.push = FakePush()
        # It is kept for the app, so that no other test takes its port while the app is stopped.
        self.socket = socket.socket()
        self.socket.bind(("127.0.0.1", 0))
        # Browsers treat localhost as a secure place.
        self.url = f"http://localhost:{self.socket.getsockname()[1]}"
        self.environment = {
            **os.environ,
            "PRIMER_KEY": Fernet.generate_key().decode(),
            "PRIMER_ADMIN": ADMIN,
            "PRIMER_DB": str(folder / "primer.db"),
            "TEST_AIMHARDER": self.box.url,
            "TEST_PUSH": self.push.host,
            "TEST_CLOCK": str(self.clock_file),
            "TEST_SOCKET": str(self.socket.fileno()),
        }

    def now(self):
        """Return the time for the app and for AimHarder."""
        return datetime.now() + timedelta(seconds=float(self.clock_file.read_text()))

    def go_to(self, moment):
        """Move the clock, which goes on from there."""
        new = self.clock_file.with_suffix(".new")
        new.write_text(str((moment - datetime.now()).total_seconds()))
        # In one step, so that the app never reads half a number.
        new.replace(self.clock_file)

    def start(self):
        """Start the app and wait until it answers."""
        with (self.folder / "output").open("a") as output:
            command = [sys.executable, Path(__file__).with_name("launch.py")]
            self.process = subprocess.Popen(
                command, env=self.environment, stdout=output, stderr=output, pass_fds=[self.socket.fileno()]
            )
        wait_until(self.is_up, "the app answers")

    def is_up(self):
        """Tell whether the website answers."""
        try:
            return requests.get(self.url + "/entrar", timeout=5).ok
        except requests.ConnectionError:
            return False

    def restart(self):
        """Cut the app at once, as in a power failure, and start it again."""
        self.stop()
        self.start()

    def stop(self):
        """Kill the app."""
        self.process.send_signal(signal.SIGKILL)
        self.process.wait()

    def steps(self):
        """Return who did what, in order, from what the app keeps to find out what went wrong."""
        with closing(sqlite3.connect(self.folder / "primer.db")) as db:
            return db.execute("SELECT source, action, detail FROM steps ORDER BY id").fetchall()

    def answers(self):
        """Return what the app has saved of AimHarder: user, action, answer and times."""
        with closing(sqlite3.connect(self.folder / "primer.db")) as db:
            return db.execute("SELECT username, action, answer, times FROM answers ORDER BY rowid").fetchall()

    def user(self, username=ANA, password=PASSWORD):
        """Return a browser already signed in."""
        browser = Browser(self)
        answer = browser.sign_in(username, password)
        assert answer.ok, answer.text
        return browser

    def open_with(self, *usernames):
        """Return the browsers of some users that have asked for the WOD, and go to when it opens."""
        browsers = [self.user(username) for username in usernames]
        for browser in browsers:
            browser.ask()
        self.go_to(OPENS - timedelta(seconds=1))
        return browsers


class Browser:
    """Uses the website like a person: it opens pages and presses the buttons that they have."""

    def __init__(self, world):
        """Start without a session."""
        self.world, self.http = world, requests.Session()

    def get(self, path):
        """Open a page."""
        return self.http.get(self.world.url + path, timeout=PATIENCE_SECONDS)

    def post(self, path, page="/perfil", **data):
        """Send a form with the token of a page."""
        token = re.search(r'name="csrf_token" value="([^"]+)"', self.get(page).text)
        data["csrf_token"] = token.group(1) if token else ""
        return self.http.post(self.world.url + path, data=data, timeout=2 * PATIENCE_SECONDS)

    def sign_in(self, username, password=PASSWORD):
        """Fill in the sign-in form, also to add another account."""
        return self.post("/entrar", page="/entrar?otra=1", username=username, password=password)

    def ask(self, starts_at=STARTS, class_id=WOD):
        """Press the button of a class once the schedule has it."""
        day = starts_at.date().isoformat()
        button = f'name="class_id" value="{class_id}"'
        wait_until(lambda: button in self.get(f"/?dia={day}").text, "the class is in the schedule")
        return self.post("/reservas", day=day, class_id=class_id)

    def classes(self):
        """Return the status and the text of each of the user's classes."""
        # The window of failures, which comes later, also has a list.
        page = self.get("/mis-clases").text.split("</main>")[0]
        items = re.findall(r'<li class="colored".*?</li>', page, re.DOTALL)
        return [
            (re.search(r'class="status (\w+)"', item).group(1), re.sub(r"<[^>]+>|\s+", " ", item)) for item in items
        ]

    def failures(self):
        """Return the text of the window that tells about the classes without a place, or nothing if it is not shown."""
        window = re.search(r'<dialog id="failures".*?</dialog>', self.get("/").text, re.DOTALL)
        return re.sub(r"<[^>]+>|\s+", " ", window.group()) if window else ""

    def turn_on(self, device, **changes):
        """Turn on the notices of a device, as the button of the profile does."""
        return self.post("/dispositivo", first="1", **{**device.data, **changes})

    def statuses(self):
        """Return only the statuses."""
        return [status for status, _ in self.classes()]

    def wait_for(self, *statuses):
        """Wait until the user's classes have these statuses, and return their texts."""
        wait_until(lambda: self.statuses() == list(statuses), f"the classes are {statuses}")
        return " ".join(text for _, text in self.classes())

    def request_id(self):
        """Return the number of the user's first class, from the address of its button."""
        return re.search(r"/reservas/(\d+)/", self.get("/mis-clases").text).group(1)
