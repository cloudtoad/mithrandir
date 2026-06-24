"""
connection.py — SQLite connection factory for the mithrandir store.

One connection per operation: the access pattern is low-QPS (a background fold
daemon plus short-lived MCP/hook reads), so pooling isn't worth the complexity.
WAL mode lets the daemon write while readers read. The schema is brought current
via ``schema.ensure()`` on open (cheap once migrated).
"""

import sqlite3

from mithrandir.config import DB_PATH
from mithrandir.store import schema


def connect() -> sqlite3.Connection:
    """Open a WAL-mode connection, creating/migrating the DB if needed."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=OFF")
    schema.ensure(conn)
    return conn
