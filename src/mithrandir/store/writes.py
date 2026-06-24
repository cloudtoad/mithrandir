"""
writes.py — Mutations of the mithrandir store.

Internal to the producer (the fold engine and the ingest path). Consumers — the
MCP server and the SessionStart hook — never call these.
"""

import json
from datetime import datetime, timezone

from mithrandir.store.connection import connect


def insert_exchange(exchange_id: str, maude_id: str, prompt: str, response: str,
                    created_at: str = "", metadata: dict | None = None) -> bool:
    """Insert an exchange. Returns True if inserted, False if id already exists.

    created_at: ISO timestamp string. Defaults to now (UTC).
    metadata: JSON-serializable dict. Defaults to {}.
    """
    if not created_at:
        created_at = datetime.now(timezone.utc).isoformat()
    meta_json = json.dumps(metadata or {})

    conn = connect()
    try:
        conn.execute(
            "INSERT OR IGNORE INTO exchanges (id, maude_id, prompt, response, created_at, metadata) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (exchange_id, maude_id, prompt, response, created_at, meta_json),
        )
        conn.commit()
        return conn.total_changes > 0
    finally:
        conn.close()


def update_metadata(exchange_id: str, updates: dict) -> bool:
    """Merge updates into the existing metadata dict. Returns True if updated.

    Does a read-modify-write. Keys in updates overwrite existing keys; keys not in
    updates are preserved.
    """
    conn = connect()
    try:
        row = conn.execute(
            "SELECT metadata FROM exchanges WHERE id = ?",
            (exchange_id,),
        ).fetchone()
        if not row:
            return False
        meta = json.loads(row[0])
        meta.update(updates)
        conn.execute(
            "UPDATE exchanges SET metadata = ? WHERE id = ?",
            (json.dumps(meta), exchange_id),
        )
        conn.commit()
        return True
    finally:
        conn.close()


def insert_interactions(rows: list[dict]) -> int:
    """Upsert cleaned interactions keyed on id. Returns rows written.

    On conflict, refreshes mutable fields (notably `thinking`) so a `--full`
    re-fold backfills reasoning traces onto rows indexed before thinking-capture
    existed. The normal incremental path only ever passes genuinely new rows.

    Each row dict: id, project_key, session_id, timestamp, cwd, ai_title,
    user_text, assistant_text, thinking.
    """
    if not rows:
        return 0
    conn = connect()
    try:
        before = conn.total_changes
        conn.executemany(
            "INSERT INTO interactions "
            "(id, project_key, session_id, timestamp, cwd, ai_title, user_text, "
            "assistant_text, thinking) "
            "VALUES (:id, :project_key, :session_id, :timestamp, :cwd, :ai_title, "
            ":user_text, :assistant_text, :thinking) "
            "ON CONFLICT(id) DO UPDATE SET "
            "assistant_text=excluded.assistant_text, thinking=excluded.thinking "
            "WHERE excluded.thinking != '' AND interactions.thinking = ''",
            [
                {
                    "id": r["id"], "project_key": r.get("project_key", ""),
                    "session_id": r.get("session_id", ""), "timestamp": r.get("timestamp", ""),
                    "cwd": r.get("cwd", ""), "ai_title": r.get("ai_title", ""),
                    "user_text": r.get("user_text", ""),
                    "assistant_text": r.get("assistant_text", ""),
                    "thinking": r.get("thinking", ""),
                }
                for r in rows
            ],
        )
        conn.commit()
        return conn.total_changes - before
    finally:
        conn.close()


def upsert_cursor(file_path: str, project_key: str, session_id: str,
                  byte_offset: int, file_size: int, mtime_ns: int,
                  last_uuid: str) -> None:
    """Insert or replace the fold cursor for a transcript file."""
    conn = connect()
    try:
        conn.execute(
            "INSERT OR REPLACE INTO transcript_cursors "
            "(file_path, project_key, session_id, byte_offset, file_size, mtime_ns, "
            "last_uuid, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (file_path, project_key, session_id, byte_offset, file_size, mtime_ns,
             last_uuid, datetime.now(timezone.utc).isoformat()),
        )
        conn.commit()
    finally:
        conn.close()


def reset_cursor(file_path: str) -> None:
    """Delete a transcript cursor (forces a full re-read on next fold)."""
    conn = connect()
    try:
        conn.execute("DELETE FROM transcript_cursors WHERE file_path = ?", (file_path,))
        conn.commit()
    finally:
        conn.close()
