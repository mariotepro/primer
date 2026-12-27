"""Shared fixtures."""

import pytest
from cryptography.fernet import Fernet

from store import Store
from world import World

ADMIN = "admin@box.es"
BOOKING_ID = 77


@pytest.fixture
def store(tmp_path):
    """Empty database in a temporary folder."""
    key = Fernet.generate_key().decode()
    return Store(str(tmp_path / "primer.db"), key, admin=ADMIN)


def box_class(class_id, hour, name, cancelled_id=None, book_state=None):
    """Class with the fields that the app uses."""
    return {
        "id": class_id,
        "timeid": f"{hour}00_60",
        "time": f"{hour}:00",
        "className": name,
        "boxName": "The Monkey box / BOX 6",
        "ocupation": 0,
        "limit": 18,
        "bookState": book_state,
        "idres": None if book_state is None else BOOKING_ID,
        "cancelledId": cancelled_id,
    }


def set_status(store, request_id, status, detail=""):
    """Change the status of a request without booking it."""
    with store._transaction() as db:
        db.execute("UPDATE requests SET status = ?, detail = ? WHERE id = ?", (status, detail, request_id))


def penalize(store, request, detected_at, detail):
    """Do what the booker does when AimHarder answers that there is a penalty."""
    store.start_penalty(request.username, detected_at)
    return store.postpone(request, detail)


@pytest.fixture
def world(tmp_path):
    """The whole app just started, a Monday at 7:00, against the simulated AimHarder."""
    new_world = World(tmp_path)
    try:
        new_world.start()
        yield new_world
    finally:
        new_world.stop()
        new_world.box.close()
        new_world.push.close()
        new_world.socket.close()
