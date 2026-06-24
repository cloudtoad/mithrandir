"""
schema.py — Declarative DDL + versioned migrations for the mithrandir store.

The schema version is tracked in ``PRAGMA user_version``. ``ensure(conn)`` applies
any pending migrations exactly once and bumps the version, instead of re-running
CREATE/ALTER on every connection (which the old inline store helper did). Existing
populated databases created by that old code report ``user_version`` 0 and are
migrated in place to version 1 idempotently: the CREATEs are ``IF NOT EXISTS`` and
the one ALTER is guarded by a column check.

Tables:
  exchanges            keyed rollup/thread/cognition rows ('[rollup]','[cognition]',…)
  transcript_cursors   per-file fold progress (byte offset + corroboration fields)
  interactions         cleaned interaction index (MCP recent/search/conversation)
"""

SCHEMA_VERSION = 1

_DDL_V1 = [
    """
    CREATE TABLE IF NOT EXISTS exchanges (
        id          TEXT PRIMARY KEY,
        maude_id    TEXT NOT NULL DEFAULT '',
        prompt      TEXT NOT NULL,
        response    TEXT NOT NULL,
        created_at  TEXT NOT NULL,
        metadata    TEXT NOT NULL DEFAULT '{}'
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_maude_id_created
    ON exchanges(maude_id, created_at DESC)
    """,
    """
    CREATE TABLE IF NOT EXISTS transcript_cursors (
        file_path    TEXT PRIMARY KEY,
        project_key  TEXT NOT NULL DEFAULT '',
        session_id   TEXT NOT NULL DEFAULT '',
        byte_offset  INTEGER NOT NULL DEFAULT 0,
        file_size    INTEGER NOT NULL DEFAULT 0,
        mtime_ns     INTEGER NOT NULL DEFAULT 0,
        last_uuid    TEXT NOT NULL DEFAULT '',
        updated_at   TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_cursor_project
    ON transcript_cursors(project_key)
    """,
    """
    CREATE TABLE IF NOT EXISTS interactions (
        id             TEXT PRIMARY KEY,
        project_key    TEXT NOT NULL DEFAULT '',
        session_id     TEXT NOT NULL DEFAULT '',
        timestamp      TEXT NOT NULL DEFAULT '',
        cwd            TEXT NOT NULL DEFAULT '',
        ai_title       TEXT NOT NULL DEFAULT '',
        user_text      TEXT NOT NULL DEFAULT '',
        assistant_text TEXT NOT NULL DEFAULT '',
        thinking       TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE INDEX IF NOT EXISTS idx_interactions_project_ts
    ON interactions(project_key, timestamp DESC)
    """,
]


def ensure(conn) -> None:
    """Bring ``conn``'s database up to SCHEMA_VERSION.

    Idempotent and cheap once migrated (a single PRAGMA read on the fast path).
    """
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version >= SCHEMA_VERSION:
        return
    if version < 1:
        for stmt in _DDL_V1:
            conn.execute(stmt)
        # Back-compat: interactions tables created before the cognition layer
        # lack `thinking`; add it if an older DB is missing it.
        cols = {r[1] for r in conn.execute("PRAGMA table_info(interactions)")}
        if "thinking" not in cols:
            conn.execute(
                "ALTER TABLE interactions ADD COLUMN thinking TEXT NOT NULL DEFAULT ''"
            )
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()
