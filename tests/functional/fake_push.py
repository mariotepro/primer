"""The service that takes the notices to the phones, simulated. The devices read what the app has encrypted for them."""

import base64
import json
import secrets
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread

import http_ece
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from py_vapid import Vapid02

HANG = "the answer does not come"


def encode(data):
    """Write bytes like the browsers do."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class Device:
    """Phone subscribed to the service."""

    def __init__(self, service, name):
        """Create its address and its keys."""
        self.service, self.name = service, name
        self.key, self.secret = ec.generate_private_key(ec.SECP256R1()), secrets.token_bytes(16)
        point = self.key.public_key().public_bytes(Encoding.X962, PublicFormat.UncompressedPoint)
        self.data = {
            "endpoint": f"http://{service.host}/{name}",
            "p256dh": encode(point),
            "auth": encode(self.secret),
        }

    def notices(self):
        """Return what it has shown, except that the notices have been turned on."""
        read = [
            json.loads(http_ece.decrypt(body, private_key=self.key, auth_secret=self.secret))
            for body in list(self.service.received[self.name])
        ]
        return [(n["title"], n["body"], n["page"]) for n in read if n["title"] != "Avisos activados"]


class FakePush:
    """Service with its devices and what has to go wrong."""

    def __init__(self):
        """Listen in a free port."""
        self.received = defaultdict(list)
        # Planned answers of each device. When there are none left, it works as usual.
        self.faults = defaultdict(list)
        self.tries = defaultdict(int)
        self.released = Event()
        handler = type("Handler", (Handler,), {"service": self})
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.server.daemon_threads = True
        self.host = f"127.0.0.1:{self.server.server_port}"
        Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()

    def close(self):
        """Stop listening."""
        self.released.set()
        self.server.shutdown()
        self.server.server_close()

    def device(self, name="phone"):
        """Return a new phone."""
        return Device(self, name)


class Handler(BaseHTTPRequestHandler):
    """Receives the notices."""

    service: FakePush

    def log_message(self, *_):
        """Keep the output of the tests clean."""

    def do_POST(self):
        """Take a notice, or do what is planned to go wrong."""
        name, body = self.path[1:], self.rfile.read(int(self.headers["Content-Length"]))
        self.service.tries[name] += 1
        fault = self.service.faults[name].pop(0) if self.service.faults[name] else None
        if fault == HANG:
            self.service.released.wait()
            return
        is_signed = Vapid02.verify(self.headers["Authorization"])
        if fault is None and is_signed and int(self.headers["TTL"]) > 0:
            self.service.received[name].append(body)
        self.send_response(fault or (201 if is_signed else 403))
        self.send_header("Content-Length", "0")
        self.end_headers()
