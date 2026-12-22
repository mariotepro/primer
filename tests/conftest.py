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
