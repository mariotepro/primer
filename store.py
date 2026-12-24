"""Users and requested classes, in SQLite. AimHarder passwords are stored encrypted."""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from cryptography.fernet import Fernet

PENDING = "pending"
BOOKED = "booked"
WAITLISTED = "waitlisted"
FAILED = "failed"
DOWNLOADED = "downloaded"

# AimHarder does not tell when a penalty ends, but they last two days.
PENALTY_LASTS = timedelta(days=2)
LOG_KEPT = timedelta(days=30)
LOG_SHOWN = 200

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
CREATE TABLE IF NOT EXISTS log (
    id INTEGER PRIMARY KEY,
    happened_at TEXT NOT NULL,
    username TEXT NOT NULL,
    status TEXT NOT NULL,
    detail TEXT NOT NULL,
    class_name TEXT,
    starts_at TEXT
);
CREATE TABLE IF NOT EXISTS answers (
    username TEXT NOT NULL,
    action TEXT NOT NULL,
    sent TEXT NOT NULL,
    answer TEXT NOT NULL,
    first_at TEXT NOT NULL,
    last_at TEXT NOT NULL,
    times INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (username, action, sent, answer)
);
"""

# Columns added after the first version, for the databases that already exist.
NEW_COLUMNS = {
    ("users", "blocked"): "ALTER TABLE users ADD COLUMN blocked INTEGER NOT NULL DEFAULT 0",
    ("users", "last_seen"): "ALTER TABLE users ADD COLUMN last_seen TEXT",
    ("users", "name"): "ALTER TABLE users ADD COLUMN name TEXT NOT NULL DEFAULT ''",
    ("users", "penalty_ends"): "ALTER TABLE users ADD COLUMN penalty_ends TEXT",
    ("requests", "retry_at"): "ALTER TABLE requests ADD COLUMN retry_at TEXT",
    ("requests", "imported"): "ALTER TABLE requests ADD COLUMN imported INTEGER NOT NULL DEFAULT 0",
    ("requests", "unseen"): "ALTER TABLE requests ADD COLUMN unseen INTEGER NOT NULL DEFAULT 0",
}


@dataclass(frozen=True)
class Request:
    """Pending request, with what is needed to book it. starts_at is box local time, without time zone."""

    id: int
    username: str
    encrypted_password: bytes
    class_id: int
    class_name: str
    starts_at: datetime


@dataclass(frozen=True)
class UserRequest:
    """Request that is pending or has a place, with what is needed to check it.

    It is imported if the user got the place in AimHarder without asking for it here.
    """

    id: int
    user_id: int
    class_id: int
    starts_at: datetime
    status: str
    imported: bool


def with_dates(row: dict) -> dict:
    """Return a request with its moments as dates."""
    return {
        **row,
        "starts_at": datetime.fromisoformat(row["starts_at"]),
        "retry_at": row["retry_at"] and datetime.fromisoformat(row["retry_at"]),
    }


class Store:
    """Access to the database."""

    def __init__(self, path: str, key: str, admin: str):
        """Create the tables if needed. The admin's requests always come first."""
        self.path = path
        self.fernet = Fernet(key)
        self.admin = admin.strip().lower()
        with self._transaction() as db:
            db.executescript(SCHEMA)
            for column, statement in NEW_COLUMNS.items():
                if not db.execute("SELECT 1 FROM pragma_table_info(?) WHERE name = ?", column).fetchone():
                    db.execute(statement)
            # Every page needs all the days, so they are also kept in memory. Only this process changes them.
            self.schedules = {
                row["day"]: (json.loads(row["classes"]), datetime.fromisoformat(row["updated_at"]))
                for row in db.execute("SELECT * FROM schedule")
            }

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

    def user(self, username: str) -> sqlite3.Row | None:
        """Return a user, or None if they do not exist. Ids are not used here: SQLite reuses those of deleted users."""
        with self._transaction() as db:
            return db.execute("SELECT * FROM users WHERE username = ?", (username.strip().lower(),)).fetchone()

    def users(self) -> list[dict]:
        """Return all users, the admin first."""
        with self._transaction() as db:
            rows = db.execute("SELECT * FROM users ORDER BY username = ? DESC, id", (self.admin,)).fetchall()
        return [dict(row) for row in rows]

    def record_visit(self, user_id: int, seen_at: datetime) -> None:
        """Record when the user last used the website."""
        with self._transaction() as db:
            db.execute("UPDATE users SET last_seen = ? WHERE id = ?", (seen_at.isoformat(), user_id))

    def rename_user(self, user_id: int, name: str) -> None:
        """Change the name shown for a user. With an empty one, their email is shown."""
        with self._transaction() as db:
            db.execute("UPDATE users SET name = ? WHERE id = ?", (name, user_id))

    def set_blocked(self, user_id: int, blocked: bool) -> None:
        """Block or unblock a user, who keeps their requests. The admin cannot be blocked."""
        with self._transaction() as db:
            db.execute("UPDATE users SET blocked = ? WHERE id = ? AND username != ?", (blocked, user_id, self.admin))

    def delete_user(self, user_id: int) -> None:
        """Delete a user, their requests, their part of the log and the answers they got. The admin cannot be deleted."""
        with self._transaction() as db:
            deleted = db.execute(
                "DELETE FROM users WHERE id = ? AND username != ? RETURNING username", (user_id, self.admin)
            ).fetchone()
            if deleted:
                db.execute("DELETE FROM log WHERE username = ?", (deleted["username"],))
                db.execute("DELETE FROM answers WHERE username = ?", (deleted["username"],))
                db.execute("DELETE FROM requests WHERE user_id = ?", (user_id,))

    def save_schedule(self, day: date, classes: list[dict], updated_at: datetime) -> None:
        """Replace the classes of a day."""
        with self._transaction() as db:
            db.execute(
                "INSERT OR REPLACE INTO schedule (day, classes, updated_at) VALUES (?, ?, ?)",
                (day.isoformat(), json.dumps(classes), updated_at.isoformat()),
            )
        self.schedules[day.isoformat()] = (classes, updated_at)

    def schedule(self, day: date) -> tuple[list[dict], datetime] | None:
        """Return the classes of a day and when they were read, or None if they have not been read yet."""
        return self.schedules.get(day.isoformat())

    def add_request(self, user_id: int, class_id: int, class_name: str, starts_at: datetime) -> None:
        """Ask for a class. Asking again reopens the request, as it may have failed or been cancelled in AimHarder."""
        with self._transaction() as db:
            db.execute(
                "INSERT INTO requests (user_id, class_id, class_name, starts_at) VALUES (?, ?, ?, ?) "
                "ON CONFLICT DO UPDATE SET status = 'pending', detail = '', retry_at = NULL, imported = 0, unseen = 0",
                (user_id, class_id, class_name, starts_at.isoformat()),
            )

    def record_place(self, username: str, class_id: int, class_name: str, starts_at: datetime, status: str) -> None:
        """Record a place that the user has in AimHarder, whoever asked for it."""
        with self._transaction() as db:
            # The username is checked because the user may have been deleted meanwhile, and their id reused.
            db.execute(
                "INSERT INTO requests (user_id, class_id, class_name, starts_at, status, imported) "
                "SELECT id, ?, ?, ?, ?, 1 FROM users WHERE username = ? "
                "ON CONFLICT DO UPDATE SET status = excluded.status, detail = '', retry_at = NULL, unseen = 0 "
                "WHERE status != excluded.status",
                (class_id, class_name, starts_at.isoformat(), status, username),
            )

    def forget_place(self, request: UserRequest) -> None:
        """Delete an imported place, unless the user has asked for the class here since it was read."""
        with self._transaction() as db:
            db.execute("DELETE FROM requests WHERE id = ? AND user_id = ? AND imported", (request.id, request.user_id))

    def user_requests(self, user_id: int, since: datetime) -> list[dict]:
        """Return the user's requests for classes starting from a given moment."""
        with self._transaction() as db:
            rows = db.execute(
                "SELECT id, class_id, class_name, starts_at, status, detail, retry_at FROM requests "
                "WHERE user_id = ? AND starts_at >= ? ORDER BY starts_at",
                (user_id, since.isoformat()),
            ).fetchall()
        return [with_dates(dict(row)) for row in rows]

    def unseen_failures(self, user_id: int) -> list[dict]:
        """Return the classes that the user has not got and does not know about yet, even if they have started."""
        with self._transaction() as db:
            rows = db.execute(
                "SELECT id, class_name, starts_at, detail, retry_at FROM requests "
                "WHERE user_id = ? AND unseen ORDER BY starts_at",
                (user_id,),
            ).fetchall()
        return [with_dates(dict(row)) for row in rows]

    def mark_seen(self, user_id: int, request_ids: list[int]) -> None:
        """Record that the user has read why they did not get these classes."""
        with self._transaction() as db:
            db.executemany(
                "UPDATE requests SET unseen = 0 WHERE id = ? AND user_id = ?", [(id_, user_id) for id_ in request_ids]
            )

    def remove_request(self, user_id: int, request_id: int) -> None:
        """Delete a request, only if it belongs to the user and has no place in AimHarder."""
        with self._transaction() as db:
            db.execute(
                "DELETE FROM requests WHERE id = ? AND user_id = ? AND status IN (?, ?)",
                (request_id, user_id, PENDING, FAILED),
            )

    def delete_cancelled(self, user_id: int, request_id: int) -> None:
        """Delete a request whose place has been cancelled in AimHarder, only if it belongs to the user."""
        with self._transaction() as db:
            db.execute("DELETE FROM requests WHERE id = ? AND user_id = ?", (request_id, user_id))

    def pending(self, until: datetime, now: datetime) -> list[Request]:
        """Return pending requests for classes starting up to a moment: the admin's first, then in order of arrival.

        Those of blocked users, and those waiting for a penalty to end, are left out, so they are not booked.
        """
        with self._transaction() as db:
            rows = db.execute(
                "SELECT r.id, u.username, u.password, r.class_id, r.class_name, r.starts_at "
                "FROM requests r JOIN users u ON u.id = r.user_id "
                "WHERE r.status = ? AND r.starts_at <= ? AND NOT u.blocked "
                "AND (r.retry_at IS NULL OR r.retry_at <= ?) "
                "ORDER BY u.username = ? DESC, r.id",
                (PENDING, until.isoformat(), now.isoformat(), self.admin),
            ).fetchall()
        return [
            Request(id_, username, password, class_id, class_name, datetime.fromisoformat(starts_at))
            for id_, username, password, class_id, class_name, starts_at in rows
        ]

    def active_requests(self, since: datetime) -> list[UserRequest]:
        """Return the requests that have not failed, for classes starting from a given moment."""
        with self._transaction() as db:
            rows = db.execute(
                "SELECT id, user_id, class_id, starts_at, status, imported FROM requests "
                "WHERE status != ? AND starts_at >= ?",
                (FAILED, since.isoformat()),
            ).fetchall()
        return [
            UserRequest(id_, user_id, class_id, datetime.fromisoformat(starts_at), status, bool(imported))
            for id_, user_id, class_id, starts_at, status, imported in rows
        ]

    def change_status(self, request: UserRequest, status: str, detail: str) -> None:
        """Update a request, unless its status has changed since it was read."""
        with self._transaction() as db:
            db.execute(
                "UPDATE requests SET status = ?, detail = ?, unseen = ? WHERE id = ? AND status = ?",
                (status, detail, status == FAILED, request.id, request.status),
            )

    def penalize(self, request: Request, detected_at: datetime, detail: str) -> bool:
        """Leave a request for when the user's penalty ends. Return False if the class starts before.

        The penalty counts from the first time it was detected, whatever the class.
        """
        with self._transaction() as db:
            db.execute(
                "UPDATE users SET penalty_ends = ? WHERE username = ? AND (penalty_ends IS NULL OR penalty_ends <= ?)",
                ((detected_at + PENALTY_LASTS).isoformat(), request.username, detected_at.isoformat()),
            )
            postponed = db.execute(
                "UPDATE requests SET detail = ?, retry_at = u.penalty_ends, unseen = 1 FROM users u "
                "WHERE requests.id = ? AND requests.class_id = ? AND requests.starts_at = ? AND u.username = ? "
                "AND u.id = requests.user_id AND requests.starts_at > u.penalty_ends",
                (detail, request.id, request.class_id, request.starts_at.isoformat(), request.username),
            )
        return postponed.rowcount == 1

    def end_penalty(self, username: str) -> None:
        """Forget the penalty of a user who has been able to book, so that their other requests do not wait."""
        with self._transaction() as db:
            db.execute("UPDATE users SET penalty_ends = NULL WHERE username = ?", (username,))
            db.execute(
                "UPDATE requests SET retry_at = NULL WHERE user_id = (SELECT id FROM users WHERE username = ?)",
                (username,),
            )

    def finish(self, request: Request, status: str, detail: str) -> None:
        """Record the result of a request, unless it was removed meanwhile.

        The id is not enough: SQLite reuses those of deleted requests, so it could now belong to another class.
        """
        with self._transaction() as db:
            db.execute(
                "UPDATE requests SET status = ?, detail = ?, unseen = ? "
                "WHERE id = ? AND class_id = ? AND starts_at = ? "
                "AND user_id = (SELECT id FROM users WHERE username = ?)",
                (
                    status,
                    detail,
                    status == FAILED,
                    request.id,
                    request.class_id,
                    request.starts_at.isoformat(),
                    request.username,
                ),
            )

    def log_booking(self, happened_at: datetime, request: Request, status: str, detail: str) -> None:
        """Record an attempt to book a class. It is still pending if it will be repeated."""
        self._log(happened_at, request.username, status, detail, request.class_name, request.starts_at.isoformat())

    def log_download(self, happened_at: datetime, username: str, status: str, detail: str) -> None:
        """Record an attempt to read the schedule with the account of a user."""
        self._log(happened_at, username, status, detail, None, None)

    def _log(self, happened_at: datetime, username: str, *values: str | None) -> None:
        """Add an entry and drop the old ones. Nothing is kept about a user who has just been deleted."""
        with self._transaction() as db:
            db.execute("DELETE FROM log WHERE happened_at < ?", ((happened_at - LOG_KEPT).isoformat(),))
            db.execute(
                "INSERT INTO log (happened_at, username, status, detail, class_name, starts_at) "
                "SELECT ?, username, ?, ?, ?, ? FROM users WHERE username = ?",
                (happened_at.isoformat(), *values, username),
            )

    def save_answer(self, username: str, answered_at: datetime, action: str, sent: str, answer: str) -> None:
        """Keep what AimHarder answers to a user. The same answer again is only counted, as there may be thousands."""
        moment = answered_at.isoformat()
        with self._transaction() as db:
            db.execute(
                "INSERT INTO answers (username, action, sent, answer, first_at, last_at) "
                "SELECT username, ?, ?, ?, ?, ? FROM users WHERE username = ? "
                "ON CONFLICT DO UPDATE SET last_at = excluded.last_at, times = times + 1",
                (action, sent, answer, moment, moment, username),
            )

    def log(self, bookings: bool) -> list[dict]:
        """Return the latest attempts to book, or to read the schedule, the newest first."""
        with self._transaction() as db:
            rows = db.execute(
                "SELECT * FROM log WHERE (class_name IS NOT NULL) = ? ORDER BY id DESC LIMIT ?", (bookings, LOG_SHOWN)
            ).fetchall()
        return [
            {
                **row,
                "happened_at": datetime.fromisoformat(row["happened_at"]),
                "starts_at": row["starts_at"] and datetime.fromisoformat(row["starts_at"]),
            }
            for row in rows
        ]
