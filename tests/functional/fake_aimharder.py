"""AimHarder simulated over the network. It answers what is known of the real one, or what a test tells it."""

import json
from collections import defaultdict
from datetime import datetime, timedelta
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Lock, Thread
from urllib.parse import parse_qs, urlsplit

from aimharder import SESSION_COOKIE

OPENS_BEFORE = timedelta(days=3)
BOOKED, WAITLISTED, TOO_EARLY = 1, 0, -4
WOD, CORE = 1, 2
# Id, time and name of the classes of every day.
SLOTS = {WOD: ("0730", "WOD"), CORE: ("1900", "CORE")}

# What can go wrong with a call, besides a given answer.
CUT_BEFORE = "the connection is cut before doing it"
CUT_AFTER = "the connection is cut after doing it"
HANG_AFTER = "it is done, but the answer does not come"
DOWN = "error 503"
REJECTED = "error 401"
NOT_JSON = "a page instead of data"
REDIRECTED = "a redirection that asks to send the same again"


class FakeAimHarder:
    """The box, with its users, places and what has to go wrong."""

    def __init__(self, clock):
        """Listen in a free port. The clock tells the time of the box."""
        self.clock = clock
        self.passwords = {}
        self.places = defaultdict(dict)
        self.capacity = 10
        self.opens_late = timedelta()
        # Slots cancelled or moved to another time: (id, day) -> fields that change.
        self.changes = {}
        # Slots that the fee of each user does not include, so AimHarder does not show them.
        self.hidden = defaultdict(set)
        # Planned faults of each user and action. When there are none left, it works as usual.
        self.faults = defaultdict(list)
        self.calls = []
        self.released = Event()
        self.lock = Lock()
        handler = type("Handler", (Handler,), {"box": self})
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def close(self):
        """Stop listening."""
        self.released.set()
        self.server.shutdown()
        self.server.server_close()

    def count(self, user, action):
        """Return how many times a user has asked for something."""
        return self.calls.count((user, action))

    def classes(self, user, form):
        """Answer the classes of a day, with the places of the user."""
        day = form["day"]
        return {"bookings": [self.item(user, slot, day) for slot in SLOTS if slot not in self.hidden[user]]}

    def item(self, user, slot, day):
        """Return a class like AimHarder does."""
        hour, name = SLOTS[slot]
        places = self.places[slot, day]
        state = places.get(user)
        return {
            "id": slot,
            "timeid": f"{hour}_60",
            "time": f"{hour[:2]}:{hour[2:]} - fin",
            "className": name,
            "boxName": "The Monkey box / BOX 6",
            "ocupation": len(places),
            "limit": self.capacity,
            "bookState": state,
            "idres": None if state is None else slot * 100_000_000 + int(day),
            "cancelledId": None,
            **self.changes.get((slot, day), {}),
        }

    def book(self, user, form):
        """Give a place if the class is open."""
        slot, day = int(form["id"]), form["day"]
        starts_at = datetime.strptime(day + SLOTS[slot][0], "%Y%m%d%H%M")
        if self.clock() < starts_at - OPENS_BEFORE + self.opens_late:
            return {"bookState": TOO_EARLY}
        places = self.places[slot, day]
        if user in places:
            return {"bookState": -12, "errorMssg": "Ya tienes esta clase"}
        booked = sum(state == BOOKED for state in places.values())
        places[user] = BOOKED if booked < self.capacity else WAITLISTED
        return {"bookState": places[user]}

    def cancel(self, user, form):
        """Give up a place."""
        slot, day = divmod(int(form["id"]), 100_000_000)
        self.places[slot, str(day)].pop(user)
        return {"cancelState": 1}


class Handler(BaseHTTPRequestHandler):
    """Translates the network calls."""

    box: FakeAimHarder

    def log_message(self, *_):
        """Keep the output of the tests clean."""

    def do_GET(self):
        """Answer the classes."""
        url = urlsplit(self.path)
        form = {name: values[0] for name, values in parse_qs(url.query).items()}
        self.act("classes", self.box.classes, form)

    def do_POST(self):
        """Sign in, book or cancel."""
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        if self.path == "/api/login":
            self.sign_in(json.loads(body))
            return
        form = {name: values[0] for name, values in parse_qs(body).items()}
        action = {"/api/book": "book", "/api/cancelBook": "cancel"}[self.path]
        self.act(action, getattr(self.box, action), form)

    def sign_in(self, form):
        """Check the credentials."""
        user = form["username"]
        if self.fault(user, "login", lambda: None):
            return
        if self.box.passwords.get(user) != form["password"]:
            self.answer({}, status=401)
        else:
            self.answer({}, cookie=user)

    def act(self, name, action, form):
        """Do what a signed-in user asks for, or what is planned to go wrong."""
        user = SimpleCookie(self.headers["Cookie"])[SESSION_COOKIE].value
        if not self.fault(user, name, lambda: action(user, form)):
            with self.box.lock:
                result = action(user, form)
            self.answer(result)

    def fault(self, user, name, action):
        """Do the next planned fault, if there is any."""
        with self.box.lock:
            self.box.calls.append((user, name))
            planned = self.box.faults[user, name]
            fault = planned.pop(0) if planned else None
            if fault in (CUT_AFTER, HANG_AFTER):
                action()
        if fault is None:
            return False
        if fault in (CUT_BEFORE, CUT_AFTER):
            self.close_connection = True
        elif fault == HANG_AFTER:
            self.box.released.wait()
        elif fault == DOWN:
            self.answer({}, status=503)
        elif fault == REJECTED:
            self.answer({}, status=401)
        elif fault == REDIRECTED:
            self.answer({}, status=307, location=self.path)
        elif fault == NOT_JSON:
            self.answer(None)
        else:
            self.answer(fault)
        return True

    def answer(self, data, status=200, cookie=None, location=None):
        """Send the answer."""
        body = b"<html></html>" if data is None else json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        if cookie:
            self.send_header("Set-Cookie", f"{SESSION_COOKIE}={cookie}; Path=/")
        if location:
            self.send_header("Location", location)
        self.end_headers()
        self.wfile.write(body)
