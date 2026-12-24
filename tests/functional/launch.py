"""Starts the whole app against a simulated AimHarder, with a clock that the tests move and shorter waits."""

import os
import socket
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[2]))

import aimharder
import booker
import watcher
import web

CLOCK = Path(os.environ["TEST_CLOCK"])


def box_now():
    """Return the real time moved by the seconds that the test has written."""
    return datetime.now() + timedelta(seconds=float(CLOCK.read_text()))


def without_https(*args):
    """Create the website so that its cookie also works without HTTPS."""
    app = create_app(*args)
    app.config["SESSION_COOKIE_SECURE"] = False
    # Browsers only accept the prefix of the real name with HTTPS.
    app.config["SESSION_COOKIE_NAME"] = "primer"
    return app


for module in (booker, watcher, web):
    module.box_now = box_now
aimharder.LOGIN_URL = aimharder.BOX_URL = os.environ["TEST_AIMHARDER"]
booker.POLL_SECONDS = 0.05
booker.RETRY_SECONDS = 0.1
booker.SLOW_RETRY_SECONDS = 0.2
booker.REJECTION_WAIT = timedelta(seconds=0.3)
watcher.SETTLE_SECONDS = 0.1
create_app, web.create_app = web.create_app, without_https
listener = socket.socket(fileno=int(os.environ["TEST_SOCKET"]))
serve = web.waitress.serve
web.waitress.serve = lambda app, port, **options: serve(app, sockets=[listener], **options)
web.main()
