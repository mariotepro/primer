"""Usuarios y reservas pedidas, en SQLite. Las contraseñas de AimHarder se guardan cifradas."""

import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime

from cryptography.fernet import Fernet

PENDING = "pending"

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
    starts_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    detail TEXT NOT NULL DEFAULT '',
    UNIQUE (user_id, class_id, starts_at)
);
"""


@dataclass(frozen=True)
class Request:
    id: int
    username: str
    encrypted_password: bytes
    class_id: int
    starts_at: datetime

    @property
    def day(self) -> date:
        return self.starts_at.date()


class Store:
    def __init__(self, path: str, key: str, admin: str):
        self.path = path
        self.fernet = Fernet(key)
        self.admin = _normalize(admin)
        with closing(self._connect()) as db:
            db.executescript(SCHEMA)

    def save_user(self, username: str, password: str) -> int:
        with closing(self._connect()) as db, db:
            return db.execute(
                "INSERT INTO users (username, password) VALUES (?, ?) "
                "ON CONFLICT (username) DO UPDATE SET password = excluded.password RETURNING id",
                (_normalize(username), self.fernet.encrypt(password.encode())),
            ).fetchone()[0]

    def add_request(self, user_id: int, class_id: int, starts_at: datetime) -> None:
        """starts_at es la hora local del box, sin zona horaria."""
        with closing(self._connect()) as db, db:
            db.execute(
                "INSERT INTO requests (user_id, class_id, starts_at) VALUES (?, ?, ?) "
                "ON CONFLICT DO UPDATE SET status = 'pending', detail = '' WHERE status = 'failed'",
                (user_id, class_id, starts_at.isoformat()),
            )

    def pending(self, until: datetime) -> list[Request]:
        """Pendientes de clases que empiezan hasta until: primero el admin y luego por orden de petición."""
        with closing(self._connect()) as db:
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

    def decrypt(self, encrypted_password: bytes) -> str:
        return self.fernet.decrypt(encrypted_password).decode()

    def finish(self, request_id: int, status: str, detail: str = "") -> None:
        with closing(self._connect()) as db, db:
            db.execute("UPDATE requests SET status = ?, detail = ? WHERE id = ?", (status, detail, request_id))

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path)


def _normalize(username: str) -> str:
    return username.strip().lower()
