"""SQLite connection, schema creation, database copying, and session loading."""

from __future__ import annotations

import shutil
import sqlite3
from contextlib import closing
from importlib import resources
from pathlib import Path

from sentinelai.models import Role, Session


def connect(path: str | Path, *, create: bool = False) -> sqlite3.Connection:
    """Open a SQLite connection with foreign keys enabled and dict-like rows.

    When ``create`` is ``False`` (the default), raises ``FileNotFoundError``
    if ``path`` does not already exist and creates no file or directory.
    Only the seeder passes ``create=True``.

    Callers must explicitly close the returned connection (for example via
    ``contextlib.closing`` or a ``try ... finally: conn.close()`` block),
    because Python's ``sqlite3.Connection`` context manager commits or rolls
    back without closing the file handle.
    """
    db_path = Path(path)
    if create:
        db_path.parent.mkdir(parents=True, exist_ok=True)
    elif not db_path.exists():
        raise FileNotFoundError(f"Database file does not exist: {db_path}")
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    return conn


def create_schema(conn: sqlite3.Connection) -> None:
    """Create all Contract C4 tables from the packaged ``schema.sql`` file."""
    sql = (
        resources.files("sentinelai.db")
        .joinpath("schema.sql")
        .read_text(encoding="utf-8")
    )
    conn.executescript(sql)
    conn.execute("PRAGMA foreign_keys = ON;")


def copy_db(src: str | Path, dest: str | Path) -> Path:
    """Copy a SQLite database file to ``dest``, creating parent folders."""
    src_path = Path(src)
    dest_path = Path(dest)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src_path, dest_path)
    return dest_path


def load_session(db_path: str | Path, user_id: str) -> Session:
    """Load an immutable Session from the ``users`` table of an existing database."""
    with closing(connect(db_path)) as conn:
        row = conn.execute(
            "SELECT user_id, role, display_name, employee_id, customer_id "
            "FROM users WHERE user_id = ?",
            (user_id,),
        ).fetchone()
    if row is None:
        raise ValueError(f"Unknown user_id: {user_id!r}.")
    return Session(
        user_id=str(row["user_id"]),
        role=Role(str(row["role"])),
        display_name=str(row["display_name"]),
        employee_id=int(row["employee_id"]) if row["employee_id"] is not None else None,
        customer_id=int(row["customer_id"]) if row["customer_id"] is not None else None,
    )
