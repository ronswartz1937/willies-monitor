"""SQLite setup and database helper functions."""

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Generator, Optional

DB_DIR = Path(__file__).parent / "data"
DB_PATH = DB_DIR / "willies.db"

DEFAULT_SETTINGS: dict[str, str] = {
    "notifications_enabled": "true",
    "weekly_reminder_enabled": "true",
    "admin_password": "changeme",
}

VALID_RECIPIENT_STATUSES = frozenset({"pending", "active", "paused", "removed"})


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    return dict(row)


@contextmanager
def get_connection() -> Generator[sqlite3.Connection, None, None]:
    """Yield a SQLite connection with row factory enabled; commit on success."""
    DB_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    """Create all required tables if they do not already exist and seed defaults."""
    with get_connection() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS recipients (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                phone_number TEXT UNIQUE NOT NULL,
                nickname TEXT,
                status TEXT NOT NULL DEFAULT 'pending',
                opted_in_at DATETIME,
                opted_out_at DATETIME,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                notes TEXT
            );

            CREATE TABLE IF NOT EXISTS check_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                checked_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                fast_path_result TEXT,
                slow_path_result TEXT,
                final_result TEXT,
                sms_sent INTEGER DEFAULT 0,
                sms_count INTEGER DEFAULT 0,
                notes TEXT
            );

            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            );
            """
        )
        for key, value in DEFAULT_SETTINGS.items():
            conn.execute(
                "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
                (key, value),
            )


def get_active_recipients() -> list[dict[str, Any]]:
    """Return recipients with status 'active', ordered by created_at."""
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT * FROM recipients
            WHERE status = 'active'
            ORDER BY created_at ASC
            """
        ).fetchall()
    return [_row_to_dict(row) for row in rows]


def get_all_recipients() -> list[dict[str, Any]]:
    """Return all recipients, ordered by created_at."""
    with get_connection() as conn:
        rows = conn.execute(
            "SELECT * FROM recipients ORDER BY created_at ASC"
        ).fetchall()
    return [_row_to_dict(row) for row in rows]


def get_recipient_by_id(recipient_id: int) -> Optional[dict[str, Any]]:
    """Return a recipient by primary key, or None if not found."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM recipients WHERE id = ?",
            (recipient_id,),
        ).fetchone()
    return _row_to_dict(row) if row is not None else None


def add_recipient(phone: str, nickname: Optional[str] = None) -> dict[str, Any]:
    """Add a new recipient with status 'pending'; return the created row."""
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO recipients (phone_number, nickname, status)
            VALUES (?, ?, 'pending')
            """,
            (phone, nickname),
        )
        row = conn.execute(
            "SELECT * FROM recipients WHERE id = ?",
            (cursor.lastrowid,),
        ).fetchone()
    if row is None:
        raise RuntimeError("Failed to retrieve recipient after insert")
    return _row_to_dict(row)


def update_recipient_status(phone: str, status: str) -> Optional[dict[str, Any]]:
    """
    Update a recipient's status.

    Sets opted_in_at when status becomes 'active' and opted_out_at when
    status becomes 'removed'. Returns the updated row, or None if not found.
    """
    if status not in VALID_RECIPIENT_STATUSES:
        raise ValueError(
            f"Invalid status {status!r}; must be one of {sorted(VALID_RECIPIENT_STATUSES)}"
        )

    with get_connection() as conn:
        if status == "active":
            conn.execute(
                """
                UPDATE recipients
                SET status = ?, opted_in_at = CURRENT_TIMESTAMP
                WHERE phone_number = ?
                """,
                (status, phone),
            )
        elif status == "removed":
            conn.execute(
                """
                UPDATE recipients
                SET status = ?, opted_out_at = CURRENT_TIMESTAMP
                WHERE phone_number = ?
                """,
                (status, phone),
            )
        else:
            conn.execute(
                "UPDATE recipients SET status = ? WHERE phone_number = ?",
                (status, phone),
            )

        row = conn.execute(
            "SELECT * FROM recipients WHERE phone_number = ?",
            (phone,),
        ).fetchone()

    return _row_to_dict(row) if row is not None else None


def remove_recipient(phone: str) -> bool:
    """Mark a recipient as removed. Returns True if a row was updated."""
    result = update_recipient_status(phone, "removed")
    return result is not None


def get_setting(key: str) -> Optional[str]:
    """Return a stored configuration value by key."""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT value FROM settings WHERE key = ?",
            (key,),
        ).fetchone()
    return row["value"] if row is not None else None


def update_setting(key: str, value: str) -> None:
    """Store or update a configuration key-value pair."""
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO settings (key, value, updated_at)
            VALUES (?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = CURRENT_TIMESTAMP
            """,
            (key, value),
        )


def log_check(
    fast_result: Optional[str],
    slow_result: Optional[str],
    final_result: Optional[str],
    sms_sent: bool,
    sms_count: int,
    notes: Optional[str] = None,
) -> dict[str, Any]:
    """Insert a check_log entry and return the created row."""
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO check_log (
                fast_path_result,
                slow_path_result,
                final_result,
                sms_sent,
                sms_count,
                notes
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                fast_result,
                slow_result,
                final_result,
                1 if sms_sent else 0,
                sms_count,
                notes,
            ),
        )
        row = conn.execute(
            "SELECT * FROM check_log WHERE id = ?",
            (cursor.lastrowid,),
        ).fetchone()
    if row is None:
        raise RuntimeError("Failed to retrieve check_log entry after insert")
    return _row_to_dict(row)


def get_recent_logs(n: int = 20) -> list[dict[str, Any]]:
    """Return the n most recent check_log entries, newest first."""
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT * FROM check_log
            ORDER BY checked_at DESC, id DESC
            LIMIT ?
            """,
            (n,),
        ).fetchall()
    return [_row_to_dict(row) for row in rows]
