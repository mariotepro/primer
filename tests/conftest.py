"""Shared fixtures."""

import pytest
from cryptography.fernet import Fernet

from store import Store

ADMIN = "admin@box.es"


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
        "cancelledId": cancelled_id,
    }
