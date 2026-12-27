"""Users and requested classes, in SQLite. AimHarder passwords are stored encrypted."""

import hashlib
import json
import secrets
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import astuple, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

PENDING = "pending"
BOOKED = "booked"
WAITLISTED = "waitlisted"
FAILED = "failed"
DOWNLOADED = "downloaded"

# Who took each step.
FROM_USER = "user"
FROM_AIMHARDER = "aimharder"
FROM_PRIMER = "primer"

# AimHarder does not tell when a penalty ends, but they last two days.
PENALTY_LASTS = timedelta(days=2)
LOG_KEPT = timedelta(days=30)
LOG_SHOWN = 200
# So that whoever tries to sign in all the time does not fill the disk.
MAX_ACCESSES = 10_000
MAX_STEPS = 20_000
# A session ends when it has not been used for a while, and in any case after a year.
SESSION_UNUSED = timedelta(days=90)
SESSION_LASTS = timedelta(days=365)
# Those of the sessions opened last. Each notice is sent once to each device, so there has to be a limit.
MAX_DEVICES = 10
# A notice that could not be sent is tried again for this long. Later it would be old news.
NOTICE_LASTS = timedelta(hours=12)
MAX_NOTICES_AT_ONCE = 50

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
-- Until version 1.21 all the users shared one schedule. Later, this can go.
DROP TABLE IF EXISTS schedule;
CREATE TABLE IF NOT EXISTS schedules (
    username TEXT PRIMARY KEY,
    days TEXT NOT NULL,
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
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_seen TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS accesses (
    id INTEGER PRIMARY KEY,
    happened_at TEXT NOT NULL,
    event TEXT NOT NULL,
    username TEXT NOT NULL,
    address TEXT NOT NULL,
    affected TEXT
);
CREATE TABLE IF NOT EXISTS steps (
    id INTEGER PRIMARY KEY,
    happened_at TEXT NOT NULL,
    username TEXT NOT NULL,
    source TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS fixed_classes (
    user_id INTEGER NOT NULL REFERENCES users (id),
    weekday INTEGER NOT NULL,
    hour TEXT NOT NULL,
    class_name TEXT NOT NULL,
    PRIMARY KEY (user_id, weekday, hour, class_name)
);
CREATE TABLE IF NOT EXISTS planned (
    user_id INTEGER NOT NULL REFERENCES users (id),
    class_name TEXT NOT NULL,
    starts_at TEXT NOT NULL,
    PRIMARY KEY (user_id, class_name, starts_at)
);
-- Days without a fixed class that the user has been told about.
CREATE TABLE IF NOT EXISTS told_missing (
    user_id INTEGER NOT NULL REFERENCES users (id),
    class_name TEXT NOT NULL,
    starts_at TEXT NOT NULL,
    PRIMARY KEY (user_id, class_name, starts_at)
);
-- Classes that the user has cancelled here, and when.
CREATE TABLE IF NOT EXISTS cancelled (
    user_id INTEGER NOT NULL REFERENCES users (id),
    class_id INTEGER NOT NULL,
    starts_at TEXT NOT NULL,
    cancelled_at TEXT NOT NULL,
    PRIMARY KEY (user_id, class_id, starts_at)
);
CREATE TABLE IF NOT EXISTS secrets (
    name TEXT PRIMARY KEY,
    value BLOB NOT NULL
);
-- Where to send the notices of a session. However the session ends, they stop.
CREATE TABLE IF NOT EXISTS devices (
    token_hash TEXT PRIMARY KEY,
    endpoint TEXT NOT NULL,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS session_ends AFTER DELETE ON sessions BEGIN
    DELETE FROM devices WHERE token_hash = OLD.token_hash;
END;
-- Notices that have not been sent yet, one for each device.
CREATE TABLE IF NOT EXISTS notices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    page TEXT NOT NULL,
    next_try TEXT NOT NULL,
    give_up_at TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS device_ends AFTER DELETE ON devices BEGIN
    DELETE FROM notices WHERE token_hash = OLD.token_hash;
END;
"""

# Columns added after the first version, for the databases that already exist.
NEW_COLUMNS = {
    ("users", "blocked"): "ALTER TABLE users ADD COLUMN blocked INTEGER NOT NULL DEFAULT 0",
    ("users", "last_seen"): "ALTER TABLE users ADD COLUMN last_seen TEXT",
    ("users", "name"): "ALTER TABLE users ADD COLUMN name TEXT NOT NULL DEFAULT ''",
    ("users", "penalty_ends"): "ALTER TABLE users ADD COLUMN penalty_ends TEXT",
    ("requests", "retry_at"): "ALTER TABLE requests ADD COLUMN retry_at TEXT",
    ("requests", "imported"): "ALTER TABLE requests ADD COLUMN imported INTEGER NOT NULL DEFAULT 0",
    # Until when the cookies from before version 1.18, which had no session here, are valid. Later, this can go.
    ("users", "old_cookies_until"): "ALTER TABLE users ADD COLUMN old_cookies_until TEXT DEFAULT '2027-02-01'",
    ("requests", "unseen"): "ALTER TABLE requests ADD COLUMN unseen INTEGER NOT NULL DEFAULT 0",
    # The class is out of the user's list, and only stays here until they know why.
    ("requests", "dropped"): "ALTER TABLE requests ADD COLUMN dropped INTEGER NOT NULL DEFAULT 0",
    # When the user pressed the button of the class. It is empty for the fixed ones.
    ("requests", "asked_at"): "ALTER TABLE requests ADD COLUMN asked_at TEXT",
}


@dataclass(frozen=True, order=True)
class Slot:
    """Class of the typical week. It has no id, as the box may give a new one to the same class."""

    weekday: int
    hour: str
    class_name: str

    @classmethod
    def of(cls, class_name: str, starts_at: datetime) -> "Slot":
        """Return the slot of the class of a day."""
        return cls(starts_at.weekday(), f"{starts_at:%H:%M}", class_name)


@dataclass(frozen=True)
class Request:
    """Pending request, with what is needed to book it. starts_at is box local time, without time zone."""

    id: int
    username: str
    encrypted_password: bytes
    class_id: int
    class_name: str
    starts_at: datetime
    asked_at: datetime | None


@dataclass(frozen=True)
class Notice:
    """Notice to send to a device, with what is needed to send it. The name is only there if others share the device."""

    id: int
    username: str
    name: str
    title: str
    body: str
    page: str
    token_hash: str
    endpoint: str
    p256dh: str
    auth: str


@dataclass(frozen=True)
class UserRequest:
    """Request that is pending or has a place, with what is needed to check it.

    It is imported if the user got the place in AimHarder without asking for it here.
    """

    id: int
    user_id: int
    class_id: int
    class_name: str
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


def token_hash(token: str) -> str:
    """Return what is stored of a session token, so that a copy of the database does not open any session."""
    return hashlib.sha256(token.encode()).hexdigest()


def close_sessions(db: sqlite3.Connection, username: str) -> None:
    """Close every session of a user, also those of the old cookies."""
    db.execute("DELETE FROM sessions WHERE username = ?", (username,))
    db.execute("UPDATE users SET old_cookies_until = NULL WHERE username = ?", (username,))


class Store:
    """Access to the database."""

    def __init__(self, path: str, key: str, admin: str):
        """Create the tables if needed. The admin's requests always come first.

        To change the key, the new one is followed by a comma and the old one.
        """
        self.path = path
        # It has the passwords, so only the app may read it. SQLite does the same with its temporary files.
        Path(path).touch(mode=0o600)
        Path(path).chmod(0o600)
        self.fernet = MultiFernet([Fernet(one) for one in key.split(",")])
        self.admin = admin.strip().lower()
        with self._transaction() as db:
            db.executescript(SCHEMA)
            for column, statement in NEW_COLUMNS.items():
                if not db.execute("SELECT 1 FROM pragma_table_info(?) WHERE name = ?", column).fetchone():
                    db.execute(statement)
            self._use_newest_key(db)
            # Every page needs all the days, so they are also kept in memory. Only this process changes them.
            self.schedules = {
                row["username"]: (json.loads(row["days"]), datetime.fromisoformat(row["updated_at"]))
                for row in db.execute("SELECT * FROM schedules")
            }

    def _use_newest_key(self, db: sqlite3.Connection) -> None:
        """Encrypt the passwords again with the first key, so that the others can be removed."""
        for user in db.execute("SELECT id, password FROM users").fetchall():
            try:
                renewed = self.fernet.rotate(user["password"])
            except InvalidToken:
                # None of the keys is theirs: they will be asked for their password.
                continue
            db.execute("UPDATE users SET password = ? WHERE id = ?", (renewed, user["id"]))
        for secret in db.execute("SELECT name, value FROM secrets").fetchall():
            try:
                renewed = self.fernet.rotate(secret["value"])
            except InvalidToken:
                # Whoever needs it creates another one.
                db.execute("DELETE FROM secrets WHERE name = ?", (secret["name"],))
                continue
            db.execute("UPDATE secrets SET value = ? WHERE name = ?", (renewed, secret["name"]))

    def notice_key(self, new: bytes) -> bytes:
        """Return the key that signs the notices. If there is none, the new one is saved."""
        with self._transaction() as db:
            known = db.execute("SELECT value FROM secrets WHERE name = 'notices'").fetchone()
            if known:
                return self.fernet.decrypt(known["value"])
            # The devices only accept notices signed with the key that they were given.
            db.execute("DELETE FROM devices")
            db.execute("INSERT INTO secrets VALUES ('notices', ?)", (self.fernet.encrypt(new),))
        return new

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
        """Create the user or update their password, and return their id. A new password closes their sessions."""
        username = username.strip().lower()
        encrypted_password = self.fernet.encrypt(password.encode())
        known = self.user(username)
        with self._transaction() as db:
            if known and not self._is_password(known["password"], password):
                close_sessions(db, username)
            row = db.execute(
                "INSERT INTO users (username, password, old_cookies_until) VALUES (?, ?, NULL) "
                "ON CONFLICT (username) DO UPDATE SET password = excluded.password RETURNING id",
                (username, encrypted_password),
            ).fetchone()
        return row["id"]

    def _is_password(self, encrypted_password: bytes, password: str) -> bool:
        """Tell whether a stored password is the given one. If the key has changed, nobody can tell."""
        try:
            return self.fernet.decrypt(encrypted_password) == password.encode()
        except InvalidToken:
            return False

    def open_session(self, username: str, now: datetime) -> str:
        """Open a session and return its token, which is not stored. The sessions that have ended are deleted."""
        token = secrets.token_urlsafe(32)
        with self._transaction() as db:
            db.execute(
                "DELETE FROM sessions WHERE last_seen <= ? OR created_at <= ?",
                ((now - SESSION_UNUSED).isoformat(), (now - SESSION_LASTS).isoformat()),
            )
            db.execute(
                "INSERT INTO sessions (token_hash, username, created_at, last_seen) VALUES (?, ?, ?, ?)",
                (token_hash(token), username, now.isoformat(), now.isoformat()),
            )
        return token

    def accepts_old_cookie(self, username: str, now: datetime) -> bool:
        """Tell whether a cookie from before version 1.18 is still valid for a user."""
        with self._transaction() as db:
            row = db.execute(
                "SELECT 1 FROM users WHERE username = ? AND old_cookies_until > ? AND NOT blocked",
                (username, now.isoformat()),
            ).fetchone()
        return row is not None

    def session_user(self, username: str, token: str, now: datetime) -> sqlite3.Row | None:
        """Return the user of an open session, with when it was last used, or None if it is not open."""
        with self._transaction() as db:
            return db.execute(
                "SELECT u.*, s.last_seen AS session_seen FROM users u JOIN sessions s ON s.username = u.username "
                "WHERE u.username = ? AND NOT u.blocked AND s.token_hash = ? AND s.last_seen > ? AND s.created_at > ?",
                (
                    username,
                    token_hash(token),
                    (now - SESSION_UNUSED).isoformat(),
                    (now - SESSION_LASTS).isoformat(),
                ),
            ).fetchone()

    def close_session(self, token: str) -> None:
        """Close a session, so that its cookie is no longer valid even if someone has copied it."""
        with self._transaction() as db:
            db.execute(
                "UPDATE users SET old_cookies_until = NULL "
                "WHERE username = (SELECT username FROM sessions WHERE token_hash = ?)",
                (token_hash(token),),
            )
            db.execute("DELETE FROM sessions WHERE token_hash = ?", (token_hash(token),))

    def close_other_sessions(self, username: str, token: str) -> None:
        """Close every session of a user except one."""
        with self._transaction() as db:
            db.execute("DELETE FROM sessions WHERE username = ? AND token_hash != ?", (username, token_hash(token)))
            db.execute("UPDATE users SET old_cookies_until = NULL WHERE username = ?", (username,))

    def save_device(self, username: str, token: str, endpoint: str, p256dh: str, auth: str) -> None:
        """Send the notices of a session to a device, which has only one session of each user."""
        with self._transaction() as db:
            db.execute(
                "DELETE FROM devices WHERE endpoint = ? AND token_hash != ? "
                "AND token_hash IN (SELECT token_hash FROM sessions WHERE username = ?)",
                (endpoint, token_hash(token), username),
            )
            # The session may have just been closed.
            db.execute(
                "INSERT INTO devices SELECT token_hash, ?, ?, ? FROM sessions WHERE token_hash = ? "
                "ON CONFLICT DO UPDATE SET endpoint = excluded.endpoint, p256dh = excluded.p256dh, "
                "auth = excluded.auth",
                (endpoint, p256dh, auth, token_hash(token)),
            )

    def device(self, token: str) -> str:
        """Return where the notices of a session are sent, or nothing if they are off."""
        with self._transaction() as db:
            row = db.execute("SELECT endpoint FROM devices WHERE token_hash = ?", (token_hash(token),)).fetchone()
        return row["endpoint"] if row else ""

    def remove_device(self, hashed_token: str) -> None:
        """Stop sending the notices of a session."""
        with self._transaction() as db:
            db.execute("DELETE FROM devices WHERE token_hash = ?", (hashed_token,))

    def add_notice(self, username: str, now: datetime, title: str, body: str, page: str, only: str = "") -> None:
        """Leave a notice ready for every device of a user, or only for that of a session."""
        with self._transaction() as db:
            db.execute(
                "INSERT INTO notices (token_hash, title, body, page, next_try, give_up_at) "
                "SELECT d.token_hash, ?, ?, ?, ?, ? FROM devices d JOIN sessions s ON s.token_hash = d.token_hash "
                "WHERE s.username = ? AND s.last_seen > ? AND s.created_at > ? AND ? IN ('', d.token_hash) "
                "ORDER BY s.created_at DESC LIMIT ?",
                (
                    title,
                    body,
                    page,
                    now.isoformat(),
                    (now + NOTICE_LASTS).isoformat(),
                    username,
                    (now - SESSION_UNUSED).isoformat(),
                    (now - SESSION_LASTS).isoformat(),
                    only and token_hash(only),
                    MAX_DEVICES,
                ),
            )

    def due_notices(self, now: datetime, next_try: datetime) -> list[Notice]:
        """Return the notices to send now. Those that are not removed meanwhile will be due again at the next try."""
        with self._transaction() as db:
            due = [
                row["id"]
                for row in db.execute(
                    "SELECT id FROM notices WHERE next_try <= ? ORDER BY next_try, id LIMIT ?",
                    (now.isoformat(), MAX_NOTICES_AT_ONCE),
                )
            ]
            if not due:
                return []
            db.executemany(
                "DELETE FROM notices WHERE id = ? AND give_up_at <= ?", [(id_, now.isoformat()) for id_ in due]
            )
            db.executemany("UPDATE notices SET next_try = ? WHERE id = ?", [(next_try.isoformat(), id_) for id_ in due])
            rows = [
                db.execute(
                    "SELECT n.id, u.username, CASE WHEN (SELECT COUNT(*) FROM devices WHERE endpoint = d.endpoint) > 1 "
                    "THEN COALESCE(NULLIF(u.name, ''), u.username) ELSE '' END, "
                    "n.title, n.body, n.page, d.token_hash, d.endpoint, d.p256dh, d.auth "
                    "FROM notices n JOIN devices d ON d.token_hash = n.token_hash "
                    "JOIN sessions s ON s.token_hash = d.token_hash JOIN users u ON u.username = s.username "
                    "WHERE n.id = ?",
                    (id_,),
                ).fetchone()
                for id_ in due
            ]
        return [Notice(*row) for row in rows if row]

    def remove_notice(self, notice_id: int) -> None:
        """Forget a notice that does not have to be sent again."""
        with self._transaction() as db:
            db.execute("DELETE FROM notices WHERE id = ?", (notice_id,))

    def user(self, username: str) -> sqlite3.Row | None:
        """Return a user, or None if they do not exist. Ids are not used here: SQLite reuses those of deleted users."""
        with self._transaction() as db:
            return db.execute("SELECT * FROM users WHERE username = ?", (username.strip().lower(),)).fetchone()

    def users(self) -> list[dict]:
        """Return all users, the admin first."""
        with self._transaction() as db:
            rows = db.execute("SELECT * FROM users ORDER BY username = ? DESC, id", (self.admin,)).fetchall()
        return [dict(row) for row in rows]

    def record_visit(self, user_id: int, token: str, seen_at: datetime) -> None:
        """Record when the user, and their session, last used the website."""
        with self._transaction() as db:
            moment = seen_at.isoformat()
            db.execute("UPDATE sessions SET last_seen = ? WHERE token_hash = ?", (moment, token_hash(token)))
            db.execute("UPDATE users SET last_seen = ? WHERE id = ?", (moment, user_id))

    def rename_user(self, user_id: int, name: str) -> None:
        """Change the name shown for a user. With an empty one, their email is shown."""
        with self._transaction() as db:
            db.execute("UPDATE users SET name = ? WHERE id = ?", (name, user_id))

    def set_blocked(self, user_id: int, blocked: bool) -> None:
        """Block or unblock a user, who keeps their requests but not their sessions. The admin cannot be blocked."""
        with self._transaction() as db:
            changed = db.execute(
                "UPDATE users SET blocked = ? WHERE id = ? AND username != ? RETURNING username",
                (blocked, user_id, self.admin),
            ).fetchone()
            if changed and blocked:
                close_sessions(db, changed["username"])

    def delete_user(self, user_id: int) -> None:
        """Delete a user and everything about them. The admin cannot be deleted."""
        with self._transaction() as db:
            deleted = db.execute(
                "DELETE FROM users WHERE id = ? AND username != ? RETURNING username", (user_id, self.admin)
            ).fetchone()
            if deleted:
                db.execute("DELETE FROM log WHERE username = ?", (deleted["username"],))
                db.execute("DELETE FROM answers WHERE username = ?", (deleted["username"],))
                db.execute("DELETE FROM steps WHERE username = ?", (deleted["username"],))
                db.execute("DELETE FROM accesses WHERE ? IN (username, affected)", (deleted["username"],))
                db.execute("DELETE FROM schedules WHERE username = ?", (deleted["username"],))
                self.schedules.pop(deleted["username"], None)
                close_sessions(db, deleted["username"])
                db.execute("DELETE FROM requests WHERE user_id = ?", (user_id,))
                db.execute("DELETE FROM fixed_classes WHERE user_id = ?", (user_id,))
                db.execute("DELETE FROM planned WHERE user_id = ?", (user_id,))
                db.execute("DELETE FROM told_missing WHERE user_id = ?", (user_id,))
                db.execute("DELETE FROM cancelled WHERE user_id = ?", (user_id,))

    def save_schedule(self, username: str, classes_by_day: dict[date, list[dict]], updated_at: datetime) -> None:
        """Replace the schedule of a user. Each one has their own, as their fee decides which classes they see."""
        days = {day.isoformat(): classes for day, classes in classes_by_day.items()}
        with self._transaction() as db:
            saved = db.execute(
                "INSERT OR REPLACE INTO schedules (username, days, updated_at) "
                "SELECT username, ?, ? FROM users WHERE username = ? RETURNING username",
                (json.dumps(days), updated_at.isoformat(), username),
            ).fetchone()
            # The memory changes while the database is locked, so a user deleted meanwhile does not come back.
            if saved:
                self.schedules[username] = (days, updated_at)

    def schedule(self, username: str, day: date) -> tuple[list[dict], datetime] | None:
        """Return the classes that a user sees on a day and when they were read, or None if they have not been yet."""
        days, updated_at = self.schedules.get(username, ({}, None))
        classes = days.get(day.isoformat())
        return None if classes is None else (classes, updated_at)

    def add_request(
        self, user_id: int, class_id: int, class_name: str, starts_at: datetime, asked_at: datetime | None = None
    ) -> None:
        """Ask for a class. Asking again reopens the request, as it may have failed or been cancelled in AimHarder."""
        with self._transaction() as db:
            db.execute(
                "INSERT INTO requests (user_id, class_id, class_name, starts_at, asked_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT DO UPDATE SET status = 'pending', detail = '', retry_at = NULL, imported = 0, unseen = 0, "
                "dropped = 0, asked_at = excluded.asked_at",
                (user_id, class_id, class_name, starts_at.isoformat(), asked_at and asked_at.isoformat()),
            )
            db.execute(
                "DELETE FROM cancelled WHERE user_id = ? AND class_id = ? AND starts_at = ?",
                (user_id, class_id, starts_at.isoformat()),
            )

    def fixed_classes(self, user_id: int) -> list[Slot]:
        """Return the classes that the user wants every week, in the order of the week."""
        with self._transaction() as db:
            rows = db.execute("SELECT weekday, hour, class_name FROM fixed_classes WHERE user_id = ?", (user_id,))
            return sorted(Slot(*row) for row in rows)

    def fix_class(self, user_id: int, slot: Slot) -> None:
        """Want a class every week. Its requests are made by plan_class."""
        with self._transaction() as db:
            db.execute("INSERT OR IGNORE INTO fixed_classes VALUES (?, ?, ?, ?)", (user_id, *astuple(slot)))

    def unfix_class(self, user_id: int, slot: Slot, now: datetime) -> None:
        """Stop wanting a class every week, and drop its next requests. The places in AimHarder are kept."""
        values = (user_id, slot.weekday, slot.hour, slot.class_name)
        with self._transaction() as db:
            db.execute(
                "DELETE FROM fixed_classes WHERE user_id = ? AND weekday = ? AND hour = ? AND class_name = ?", values
            )
            # For SQLite the week starts on Sunday.
            db.execute(
                "DELETE FROM planned WHERE user_id = ? AND (strftime('%w', starts_at) + 6) % 7 = ? "
                "AND strftime('%H:%M', starts_at) = ? AND class_name = ?",
                values,
            )
            db.execute(
                "DELETE FROM requests WHERE user_id = ? AND (strftime('%w', starts_at) + 6) % 7 = ? "
                "AND strftime('%H:%M', starts_at) = ? AND class_name = ? AND status IN (?, ?) AND starts_at > ?",
                (*values, PENDING, FAILED, now.isoformat()),
            )

    def plan_class(self, user_id: int, class_id: int, class_name: str, starts_at: datetime) -> None:
        """Ask for a fixed class on one day, only once: if the user drops that day, it is not asked for again."""
        with self._transaction() as db:
            # It is checked here because the user may have just stopped wanting it.
            planned = db.execute(
                "INSERT INTO planned SELECT user_id, class_name, ? FROM fixed_classes "
                "WHERE user_id = ? AND weekday = ? AND hour = ? AND class_name = ? ON CONFLICT DO NOTHING",
                (starts_at.isoformat(), user_id, *astuple(Slot.of(class_name, starts_at))),
            )
            if planned.rowcount == 1:
                db.execute(
                    "INSERT OR IGNORE INTO requests (user_id, class_id, class_name, starts_at) VALUES (?, ?, ?, ?)",
                    (user_id, class_id, class_name, starts_at.isoformat()),
                )

    def forget_planned(self, before: datetime) -> None:
        """Delete the days that are over from what is remembered about them."""
        with self._transaction() as db:
            db.execute("DELETE FROM planned WHERE starts_at < ?", (before.isoformat(),))
            db.execute("DELETE FROM told_missing WHERE starts_at < ?", (before.isoformat(),))
            db.execute("DELETE FROM cancelled WHERE starts_at < ?", (before.isoformat(),))

    def tell_missing(self, user_id: int, class_name: str, starts_at: datetime) -> bool:
        """Tell whether the user has to know that there is no fixed class on a day, which happens only once.

        If it was planned, the class existed and they already know what happened to it.
        """
        values = (user_id, class_name, starts_at.isoformat())
        with self._transaction() as db:
            told = db.execute(
                "INSERT INTO told_missing SELECT ?, ?, ? WHERE NOT EXISTS "
                "(SELECT 1 FROM planned WHERE user_id = ? AND class_name = ? AND starts_at = ?) ON CONFLICT DO NOTHING",
                (*values, *values),
            )
        return told.rowcount == 1

    def record_place(
        self, username: str, class_id: int, class_name: str, starts_at: datetime, status: str
    ) -> str | None:
        """Record a place that the user has in AimHarder, whoever asked for it, and return its status until now."""
        with self._transaction() as db:
            known = db.execute(
                "SELECT status FROM requests WHERE class_id = ? AND starts_at = ? "
                "AND user_id = (SELECT id FROM users WHERE username = ?)",
                (class_id, starts_at.isoformat(), username),
            ).fetchone()
            # The username is checked because the user may have been deleted meanwhile, and their id reused.
            db.execute(
                "INSERT INTO requests (user_id, class_id, class_name, starts_at, status, imported) "
                "SELECT id, ?, ?, ?, ?, 1 FROM users WHERE username = ? "
                "ON CONFLICT DO UPDATE SET status = excluded.status, detail = '', retry_at = NULL, unseen = 0, "
                "dropped = 0 "
                "WHERE status != excluded.status",
                (class_id, class_name, starts_at.isoformat(), status, username),
            )
        return known and known["status"]

    def forget_place(self, request: UserRequest) -> None:
        """Delete a place that the user no longer has, unless they have asked for the class here since it was read."""
        with self._transaction() as db:
            db.execute(
                "DELETE FROM requests WHERE id = ? AND user_id = ? AND status = ?",
                (request.id, request.user_id, request.status),
            )

    def record_cancel(self, user_id: int, class_id: int, starts_at: datetime, now: datetime) -> None:
        """Remember that the user is cancelling a class here, so that losing the place is no news for them."""
        with self._transaction() as db:
            db.execute(
                "INSERT OR REPLACE INTO cancelled VALUES (?, ?, ?, ?)",
                (user_id, class_id, starts_at.isoformat(), now.isoformat()),
            )

    def is_cancelled_here(self, request: UserRequest, since: datetime) -> bool:
        """Tell whether the user has cancelled a class here after a given moment."""
        with self._transaction() as db:
            row = db.execute(
                "SELECT 1 FROM cancelled WHERE user_id = ? AND class_id = ? AND starts_at = ? AND cancelled_at > ?",
                (request.user_id, request.class_id, request.starts_at.isoformat(), since.isoformat()),
            ).fetchone()
        return row is not None

    def drop_place(self, request: UserRequest, detail: str) -> bool:
        """Take a lost place out of the user's list, to tell them why.

        Return False if its status has changed since it was read.
        """
        with self._transaction() as db:
            dropped = db.execute(
                "UPDATE requests SET status = ?, detail = ?, unseen = 1, dropped = 1 "
                "WHERE id = ? AND user_id = ? AND status = ?",
                (FAILED, detail, request.id, request.user_id, request.status),
            )
        return dropped.rowcount == 1

    def user_requests(self, user_id: int, since: datetime) -> list[dict]:
        """Return the user's requests for classes starting from a given moment."""
        with self._transaction() as db:
            rows = db.execute(
                "SELECT id, class_id, class_name, starts_at, status, detail, retry_at FROM requests "
                "WHERE user_id = ? AND starts_at >= ? AND NOT dropped ORDER BY starts_at",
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
        """Record that the user has read why they did not get these classes, and forget the dropped ones."""
        read = [(id_, user_id) for id_ in request_ids]
        with self._transaction() as db:
            db.executemany("DELETE FROM requests WHERE id = ? AND user_id = ? AND dropped", read)
            db.executemany("UPDATE requests SET unseen = 0 WHERE id = ? AND user_id = ?", read)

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
                "SELECT r.id, u.username, u.password, r.class_id, r.class_name, r.starts_at, r.asked_at "
                "FROM requests r JOIN users u ON u.id = r.user_id "
                "WHERE r.status = ? AND r.starts_at <= ? AND NOT u.blocked "
                "AND (r.retry_at IS NULL OR r.retry_at <= ?) "
                "ORDER BY u.username = ? DESC, r.id",
                (PENDING, until.isoformat(), now.isoformat(), self.admin),
            ).fetchall()
        return [
            Request(
                *values, datetime.fromisoformat(starts_at), datetime.fromisoformat(asked_at) if asked_at else None
            )
            for *values, starts_at, asked_at in rows
        ]

    def active_requests(self, since: datetime) -> list[UserRequest]:
        """Return the requests that have not failed, for classes starting from a given moment."""
        with self._transaction() as db:
            rows = db.execute(
                "SELECT id, user_id, class_id, class_name, starts_at, status, imported FROM requests "
                "WHERE status != ? AND starts_at >= ?",
                (FAILED, since.isoformat()),
            ).fetchall()
        return [
            UserRequest(*values, datetime.fromisoformat(starts_at), status, bool(imported))
            for *values, starts_at, status, imported in rows
        ]

    def change_status(self, request: UserRequest, status: str, detail: str) -> bool:
        """Update a request, or return False if its status has changed since it was read."""
        with self._transaction() as db:
            changed = db.execute(
                "UPDATE requests SET status = ?, detail = ?, unseen = ? WHERE id = ? AND status = ?",
                (status, detail, status == FAILED, request.id, request.status),
            )
        return changed.rowcount == 1

    def start_penalty(self, username: str, detected_at: datetime) -> bool:
        """Record that a user has a penalty, or return False if it was known: it counts from the first detection."""
        with self._transaction() as db:
            started = db.execute(
                "UPDATE users SET penalty_ends = ? WHERE username = ? AND (penalty_ends IS NULL OR penalty_ends <= ?)",
                ((detected_at + PENALTY_LASTS).isoformat(), username, detected_at.isoformat()),
            )
        return started.rowcount == 1

    def postpone(self, request: Request, detail: str) -> bool:
        """Leave a request for when the user's penalty ends. Return False if the class starts before."""
        with self._transaction() as db:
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

    def finish(self, request: Request, status: str, detail: str) -> bool:
        """Record the result of a request, or return False if it was removed meanwhile.

        The id is not enough: SQLite reuses those of deleted requests, so it could now belong to another class.
        """
        with self._transaction() as db:
            finished = db.execute(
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
        return finished.rowcount == 1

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

    def log_access(
        self, happened_at: datetime, event: str, username: str, address: str, affected: str | None = None
    ) -> None:
        """Record who signs in, or tries to, and what the admin does to the affected user.

        Nothing is kept about who is not a user.
        """
        with self._transaction() as db:
            db.execute(
                "DELETE FROM accesses WHERE happened_at < ? "
                "OR id <= (SELECT id FROM accesses ORDER BY id DESC LIMIT 1 OFFSET ?)",
                ((happened_at - LOG_KEPT).isoformat(), MAX_ACCESSES - 1),
            )
            db.execute(
                "INSERT INTO accesses (happened_at, event, username, address, affected) "
                "SELECT ?, ?, username, ?, ? FROM users WHERE username = ?",
                (happened_at.isoformat(), event, address, affected, username),
            )

    def accesses(self) -> list[dict]:
        """Return the latest accesses, the newest first."""
        with self._transaction() as db:
            rows = db.execute("SELECT * FROM accesses ORDER BY id DESC LIMIT ?", (LOG_SHOWN,)).fetchall()
        return [{**row, "happened_at": datetime.fromisoformat(row["happened_at"])} for row in rows]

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
            self._add_step(db, username, answered_at, FROM_AIMHARDER, action, f"{sent} -> {answer}")

    def save_step(self, username: str, happened_at: datetime, source: str, action: str, detail: str) -> None:
        """Keep something that has happened with the classes of a user, to find out later what went wrong."""
        with self._transaction() as db:
            self._add_step(db, username, happened_at, source, action, detail)

    def _add_step(
        self, db: sqlite3.Connection, username: str, happened_at: datetime, source: str, action: str, detail: str
    ) -> None:
        """Add a step in order, and drop the old ones and those that do not fit."""
        db.execute(
            "DELETE FROM steps WHERE happened_at < ? "
            "OR id <= (SELECT id FROM steps ORDER BY id DESC LIMIT 1 OFFSET ?)",
            ((happened_at - LOG_KEPT).isoformat(), MAX_STEPS - 1),
        )
        db.execute(
            "INSERT INTO steps (happened_at, username, source, action, detail) "
            "SELECT ?, username, ?, ?, ? FROM users WHERE username = ?",
            (happened_at.isoformat(), source, action, detail, username),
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
