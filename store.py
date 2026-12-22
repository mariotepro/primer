"""Users and requested classes, in SQLite. AimHarder passwords are stored encrypted."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime

from cryptography.fernet import Fernet

PENDING = "pending"
BOOKED = "booked"
WAITLISTED = "waitlisted"
FAILED = "failed"

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users (id),
    class_id INTEGER NOT NULL,
    class_name TEXT NOT NULL,
    starts_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    detail TEXT NOT NULL DEFAULT '',
    UNIQUE (user_id, class_id, starts_at)
);
CREATE TABLE IF NOT EXISTS schedule (
    day TEXT PRIMARY KEY,
    classes TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class Request:
    """Pending request, with what is needed to book it. starts_at is box local time, without time zone."""

    id: int
    username: str
    encrypted_password: bytes
    class_id: int
    starts_at: datetime


@dataclass(frozen=True)
class UserRequest:
    """Request that is pending or has a place, with what is needed to check it."""

    id: int
    user_id: int
    class_id: int
    starts_at: datetime
    status: str


class Store:
    """Access to the database."""

    def __init__(self, path: str, key: str, admin: str):
        """Create the tables if needed. The admin's requests always come first."""
        self.path = path
        self.fernet = Fernet(key)
        self.admin = admin.strip().lower()
        with self._transaction() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        """Open a connection, commit on success, roll back on error and always close it."""
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def save_user(self, username: str, password: str) -> int:
        """Create the user or update their password, and return their id."""
        encrypted_password = self.fernet.encrypt(password.encode())
        with self._transaction() as db:
            row = db.execute(
                "INSERT INTO users (username, password) VALUES (?, ?) "
                "ON CONFLICT (username) DO UPDATE SET password = excluded.password RETURNING id",
                (username.strip().lower(), encrypted_password),
            ).fetchone()
        return row["id"]

    def user(self, user_id: int) -> sqlite3.Row | None:
        """Return the username and encrypted password, or None if the user does not exist."""
        with self._transaction() as db:
            return db.execute("SELECT username, password FROM users WHERE id = ?", (user_id,)).fetchone()

    def users(self) -> list[sqlite3.Row]:
        """Return the id, username and encrypted password of all users, the admin first."""
        with self._transaction() as db:
            return db.execute(
                "SELECT id, username, password FROM users ORDER BY username = ? DESC, id", (self.admin,)
            ).fetchall()

    def save_schedule(self, day: date, classes: list[dict], updated_at: datetime) -> None:
        """Replace the classes of a day."""
        with self._transaction() as db:
            db.execute(
                "INSERT OR REPLACE INTO schedule (day, classes, updated_at) VALUES (?, ?, ?)",
                (day.isoformat(), json.dumps(classes), updated_at.isoformat()),
            )

    def schedule(self, day: date) -> tuple[list[dict], datetime] | None:
        """Return the classes of a day and when they were read, or None if they have not been read yet."""
        with self._transaction() as db:
            row = db.execute("SELECT classes, updated_at FROM schedule WHERE day = ?", (day.isoformat(),)).fetchone()
        return (json.loads(row["classes"]), datetime.fromisoformat(row["updated_at"])) if row else None

    def add_request(self, user_id: int, class_id: int, class_name: str, starts_at: datetime) -> None:
        """Ask for a class. Asking again reopens the request, as it may have failed or been cancelled in AimHarder."""
        with self._transaction() as db:
            db.execute(
                "INSERT INTO requests (user_id, class_id, class_name, starts_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT DO UPDATE SET status = 'pending', detail = ''",
                (user_id, class_id, class_name, starts_at.isoformat()),
            )

    def user_requests(self, user_id: int, since: datetime) -> list[dict]:
        """Return the user's requests for classes starting from a given moment."""
        with self._transaction() as db:
            rows = db.execute(
                "SELECT id, class_id, class_name, starts_at, status, detail FROM requests "
                "WHERE user_id = ? AND starts_at >= ? ORDER BY starts_at",
                (user_id, since.isoformat()),
            ).fetchall()
        return [{**row, "starts_at": datetime.fromisoformat(row["starts_at"])} for row in rows]

    def remove_pending(self, user_id: int, request_id: int) -> None:
        """Delete a request, only if it belongs to the user and is still pending."""
        with self._transaction() as db:
            db.execute(
                "DELETE FROM requests WHERE id = ? AND user_id = ? AND status = ?", (request_id, user_id, PENDING)
            )

    def pending(self, until: datetime) -> list[Request]:
        """Return pending requests for classes starting up to a moment: the admin's first, then in order of arrival."""
        with self._transaction() as db:
            rows = db.execute(
                "SELECT r.id, u.username, u.password, r.class_id, r.starts_at "
                "FROM requests r JOIN users u ON u.id = r.user_id "
                "WHERE r.status = ? AND r.starts_at <= ? "
                "ORDER BY u.username = ? DESC, r.id",
                (PENDING, until.isoformat(), self.admin),
            ).fetchall()
        return [
            Request(id_, username, password, class_id, datetime.fromisoformat(starts_at))
            for id_, username, password, class_id, starts_at in rows
        ]

    def active_requests(self, since: datetime) -> list[UserRequest]:
        """Return the requests that have not failed, for classes starting from a given moment."""
        with self._transaction() as db:
            rows = db.execute(
                "SELECT id, user_id, class_id, starts_at, status FROM requests WHERE status != ? AND starts_at >= ?",
                (FAILED, since.isoformat()),
            ).fetchall()
        return [
            UserRequest(id_, user_id, class_id, datetime.fromisoformat(starts_at), status)
            for id_, user_id, class_id, starts_at, status in rows
        ]

    def change_status(self, request: UserRequest, status: str, detail: str) -> None:
        """Update a request, unless its status has changed since it was read."""
        with self._transaction() as db:
            db.execute(
                "UPDATE requests SET status = ?, detail = ? WHERE id = ? AND status = ?",
                (status, detail, request.id, request.status),
            )

    def finish(self, request_id: int, status: str, detail: str = "") -> None:
        """Record the result of a request."""
        with self._transaction() as db:
            db.execute("UPDATE requests SET status = ?, detail = ? WHERE id = ?", (status, detail, request_id))
