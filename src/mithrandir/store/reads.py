"""
reads.py — Read queries over the mithrandir store.

The public read surface the MCP server and SessionStart hook depend on (the
product's stable contract) plus the producer-side reads the fold engine uses.
Pure queries: no model calls, no transcript access, no writes.
"""

import json

from mithrandir.store.connection import connect


# ---------------------------------------------------------------------------
# Exchanges
# ---------------------------------------------------------------------------

def get_exchange(exchange_id: str) -> dict | None:
    """Fetch a single exchange by id. Returns dict or None."""
    conn = connect()
    try:
        row = conn.execute(
            "SELECT id, maude_id, prompt, response, created_at, metadata "
            "FROM exchanges WHERE id = ?",
            (exchange_id,),
        ).fetchone()
        if not row:
            return None
        return {
            "id": row[0], "maude_id": row[1], "prompt": row[2],
            "response": row[3], "created_at": row[4],
            "metadata": json.loads(row[5]),
        }
    finally:
        conn.close()


def recent(maude_id: str = "", n: int = 5) -> list[dict]:
    """Fetch the n most recent exchanges, optionally filtered by maude_id.

    Returns list of dicts, newest first.
    """
    conn = connect()
    try:
        if maude_id:
            rows = conn.execute(
                "SELECT id, maude_id, prompt, response, created_at, metadata "
                "FROM exchanges WHERE maude_id = ? "
                "ORDER BY created_at DESC LIMIT ?",
                (maude_id, n),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, maude_id, prompt, response, created_at, metadata "
                "FROM exchanges ORDER BY created_at DESC LIMIT ?",
                (n,),
            ).fetchall()
        return [
            {
                "id": r[0], "maude_id": r[1], "prompt": r[2],
                "response": r[3], "created_at": r[4],
                "metadata": json.loads(r[5]),
            }
            for r in rows
        ]
    finally:
        conn.close()


def count(maude_id: str = "") -> int:
    """Count exchanges, optionally filtered by maude_id."""
    conn = connect()
    try:
        if maude_id:
            row = conn.execute(
                "SELECT COUNT(*) FROM exchanges WHERE maude_id = ?",
                (maude_id,),
            ).fetchone()
        else:
            row = conn.execute("SELECT COUNT(*) FROM exchanges").fetchone()
        return row[0] if row else 0
    finally:
        conn.close()


def all_ids() -> list[str]:
    """Return all exchange IDs, ordered by created_at."""
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT id FROM exchanges ORDER BY created_at"
        ).fetchall()
        return [r[0] for r in rows]
    finally:
        conn.close()


def all_exchanges(batch_size: int = 500):
    """Yield all exchanges in created_at order. Memory-efficient batching."""
    conn = connect()
    try:
        cursor = conn.execute(
            "SELECT id, maude_id, prompt, response, created_at, metadata "
            "FROM exchanges ORDER BY created_at"
        )
        while True:
            rows = cursor.fetchmany(batch_size)
            if not rows:
                break
            for r in rows:
                yield {
                    "id": r[0], "maude_id": r[1], "prompt": r[2],
                    "response": r[3], "created_at": r[4],
                    "metadata": json.loads(r[5]),
                }
    finally:
        conn.close()


def all_exchanges_for(maude_id: str, after: str = "", batch_size: int = 500):
    """Yield all exchanges for a maude_id in chronological order.

    If after is set (ISO timestamp), only return exchanges created after that time.
    Filters to tui/task file_types (excludes dreams, enrichments, rollups, etc).
    """
    conn = connect()
    try:
        if after:
            cursor = conn.execute(
                "SELECT id, maude_id, prompt, response, created_at, metadata "
                "FROM exchanges WHERE maude_id = ? AND created_at > ? "
                "ORDER BY created_at",
                (maude_id, after),
            )
        else:
            cursor = conn.execute(
                "SELECT id, maude_id, prompt, response, created_at, metadata "
                "FROM exchanges WHERE maude_id = ? "
                "ORDER BY created_at",
                (maude_id,),
            )
        while True:
            rows = cursor.fetchmany(batch_size)
            if not rows:
                break
            for r in rows:
                meta = json.loads(r[5])
                ft = meta.get("file_type", "tui")
                if ft not in ("tui", "task"):
                    continue
                if r[2].startswith("["):
                    continue
                yield {
                    "id": r[0], "maude_id": r[1], "prompt": r[2],
                    "response": r[3], "created_at": r[4],
                    "metadata": meta,
                }
    finally:
        conn.close()


def latest_rollup(maude_id: str) -> dict | None:
    """Fetch the most recent rollup exchange for a maude_id."""
    conn = connect()
    try:
        row = conn.execute(
            "SELECT id, maude_id, prompt, response, created_at, metadata "
            "FROM exchanges WHERE maude_id = ? AND prompt = '[rollup]' "
            "ORDER BY created_at DESC LIMIT 1",
            (maude_id,),
        ).fetchone()
        if not row:
            return None
        return {
            "id": row[0], "maude_id": row[1], "prompt": row[2],
            "response": row[3], "created_at": row[4],
            "metadata": json.loads(row[5]),
        }
    finally:
        conn.close()


def search(text: str, maude_id: str = "", limit: int = 20) -> list[dict]:
    """Search exchanges by text in prompt or response (LIKE %)."""
    conn = connect()
    try:
        pattern = f"%{text}%"
        if maude_id:
            rows = conn.execute(
                "SELECT id, maude_id, prompt, response, created_at, metadata "
                "FROM exchanges WHERE maude_id = ? AND (prompt LIKE ? OR response LIKE ?) "
                "ORDER BY created_at DESC LIMIT ?",
                (maude_id, pattern, pattern, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, maude_id, prompt, response, created_at, metadata "
                "FROM exchanges WHERE prompt LIKE ? OR response LIKE ? "
                "ORDER BY created_at DESC LIMIT ?",
                (pattern, pattern, limit),
            ).fetchall()
        return [
            {
                "id": r[0], "maude_id": r[1], "prompt": r[2],
                "response": r[3], "created_at": r[4],
                "metadata": json.loads(r[5]),
            }
            for r in rows
        ]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Transcript cursors — per-file fold progress
# ---------------------------------------------------------------------------

def get_cursor(file_path: str) -> dict | None:
    """Fetch the fold cursor for a transcript file, or None if never folded."""
    conn = connect()
    try:
        row = conn.execute(
            "SELECT file_path, project_key, session_id, byte_offset, file_size, "
            "mtime_ns, last_uuid, updated_at FROM transcript_cursors WHERE file_path = ?",
            (file_path,),
        ).fetchone()
        if not row:
            return None
        return {
            "file_path": row[0], "project_key": row[1], "session_id": row[2],
            "byte_offset": row[3], "file_size": row[4], "mtime_ns": row[5],
            "last_uuid": row[6], "updated_at": row[7],
        }
    finally:
        conn.close()


def cursors_for_project(project_key: str) -> list[dict]:
    """Return all cursors for a project key."""
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT file_path, project_key, session_id, byte_offset, file_size, "
            "mtime_ns, last_uuid, updated_at FROM transcript_cursors WHERE project_key = ?",
            (project_key,),
        ).fetchall()
        return [
            {
                "file_path": r[0], "project_key": r[1], "session_id": r[2],
                "byte_offset": r[3], "file_size": r[4], "mtime_ns": r[5],
                "last_uuid": r[6], "updated_at": r[7],
            }
            for r in rows
        ]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Interactions index — cleaned interaction text for MCP recent/search
# ---------------------------------------------------------------------------

def _interaction_row(r) -> dict:
    return {
        "id": r[0], "project_key": r[1], "session_id": r[2], "timestamp": r[3],
        "cwd": r[4], "ai_title": r[5], "user_text": r[6], "assistant_text": r[7],
        "thinking": r[8] if len(r) > 8 else "",
    }


def recent_interactions(project_key: str = "", n: int = 5) -> list[dict]:
    """Most recent cleaned interactions, newest first, optionally by project."""
    conn = connect()
    try:
        if project_key:
            rows = conn.execute(
                "SELECT id, project_key, session_id, timestamp, cwd, ai_title, "
                "user_text, assistant_text, thinking FROM interactions WHERE project_key = ? "
                "ORDER BY timestamp DESC LIMIT ?",
                (project_key, n),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, project_key, session_id, timestamp, cwd, ai_title, "
                "user_text, assistant_text, thinking FROM interactions "
                "ORDER BY timestamp DESC LIMIT ?",
                (n,),
            ).fetchall()
        return [_interaction_row(r) for r in rows]
    finally:
        conn.close()


def search_interactions(query: str, project_key: str = "", limit: int = 20) -> list[dict]:
    """Substring (LIKE) search of cleaned interactions, newest first."""
    conn = connect()
    try:
        pattern = f"%{query}%"
        if project_key:
            rows = conn.execute(
                "SELECT id, project_key, session_id, timestamp, cwd, ai_title, "
                "user_text, assistant_text, thinking FROM interactions "
                "WHERE project_key = ? AND (user_text LIKE ? OR assistant_text LIKE ?) "
                "ORDER BY timestamp DESC LIMIT ?",
                (project_key, pattern, pattern, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, project_key, session_id, timestamp, cwd, ai_title, "
                "user_text, assistant_text, thinking FROM interactions "
                "WHERE user_text LIKE ? OR assistant_text LIKE ? "
                "ORDER BY timestamp DESC LIMIT ?",
                (pattern, pattern, limit),
            ).fetchall()
        return [_interaction_row(r) for r in rows]
    finally:
        conn.close()


def interactions_between(project_key: str, start: str = "", end: str = "",
                         limit: int = 100) -> list[dict]:
    """Cleaned interactions for a project within [start, end] (ISO), oldest first.

    The Tier-2 drill-down: given a thread's coarse timestamp span, fetch the
    actual turns so a summary can be expanded to ground truth.
    """
    conn = connect()
    try:
        clauses = ["project_key = ?"]
        params: list = [project_key]
        if start:
            clauses.append("timestamp >= ?")
            params.append(start)
        if end:
            clauses.append("timestamp <= ?")
            params.append(end)
        params.append(limit)
        rows = conn.execute(
            "SELECT id, project_key, session_id, timestamp, cwd, ai_title, "
            "user_text, assistant_text, thinking FROM interactions WHERE " +
            " AND ".join(clauses) + " ORDER BY timestamp LIMIT ?",
            tuple(params),
        ).fetchall()
        return [_interaction_row(r) for r in rows]
    finally:
        conn.close()


def interactions_since(project_key: str, after: str = "", limit: int = 500) -> list[dict]:
    """Cleaned interactions for a project with timestamp strictly after `after`,
    oldest first. Used by the cognition fold to read new reasoning since the last
    cognition rollup's covers_until."""
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT id, project_key, session_id, timestamp, cwd, ai_title, "
            "user_text, assistant_text, thinking FROM interactions "
            "WHERE project_key = ? AND timestamp > ? "
            "ORDER BY timestamp LIMIT ?",
            (project_key, after, limit),
        ).fetchall()
        return [_interaction_row(r) for r in rows]
    finally:
        conn.close()


def latest_cognition(project_key: str) -> dict | None:
    """Most recent cognition rollup ([cognition]) for a project, or None."""
    conn = connect()
    try:
        row = conn.execute(
            "SELECT id, maude_id, prompt, response, created_at, metadata "
            "FROM exchanges WHERE maude_id = ? AND prompt = '[cognition]' "
            "ORDER BY created_at DESC LIMIT 1",
            (project_key,),
        ).fetchone()
        if not row:
            return None
        return {
            "id": row[0], "maude_id": row[1], "prompt": row[2],
            "response": row[3], "created_at": row[4],
            "metadata": json.loads(row[5]),
        }
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Project / thread discovery — for the MCP read tools
# ---------------------------------------------------------------------------

def list_projects() -> list[str]:
    """Distinct namespace keys (maude_id column) present in the store."""
    conn = connect()
    try:
        rows = conn.execute(
            "SELECT DISTINCT maude_id FROM exchanges WHERE maude_id != '' "
            "UNION SELECT DISTINCT project_key FROM interactions WHERE project_key != ''"
        ).fetchall()
        return sorted({r[0] for r in rows})
    finally:
        conn.close()


def project_stats() -> list[dict]:
    """Per-project counts and last activity, for the memory_projects MCP tool.

    Merges exchange rows and the interactions index, since transcript-sourced
    projects live in `interactions` while legacy topics live in `exchanges`.
    Each dict: {project_key, exchanges, interactions, last_activity, has_rollup}.
    """
    conn = connect()
    try:
        ex = conn.execute(
            "SELECT maude_id, COUNT(*), MAX(created_at) FROM exchanges "
            "GROUP BY maude_id"
        ).fetchall()
        ix = conn.execute(
            "SELECT project_key, COUNT(*), MAX(timestamp) FROM interactions "
            "GROUP BY project_key"
        ).fetchall()
        rollups = {
            r[0] for r in conn.execute(
                "SELECT DISTINCT maude_id FROM exchanges WHERE prompt = '[rollup]'"
            ).fetchall()
        }
        agg: dict[str, dict] = {}
        for mid, cnt, last in ex:
            agg.setdefault(mid, {"project_key": mid, "exchanges": 0,
                                 "interactions": 0, "last_activity": ""})
            agg[mid]["exchanges"] = cnt
            agg[mid]["last_activity"] = max(agg[mid]["last_activity"], last or "")
        for pk, cnt, last in ix:
            agg.setdefault(pk, {"project_key": pk, "exchanges": 0,
                                "interactions": 0, "last_activity": ""})
            agg[pk]["interactions"] = cnt
            agg[pk]["last_activity"] = max(agg[pk]["last_activity"], last or "")
        for pk, d in agg.items():
            d["has_rollup"] = pk in rollups
        return sorted(agg.values(),
                      key=lambda d: d["last_activity"], reverse=True)
    finally:
        conn.close()


def list_threads(project_key: str = "", status: str = "", limit: int = 50) -> list[dict]:
    """List archived threads (closed/abandoned) as exchange rows.

    status: "closed" | "abandoned" | "" (both). Newest first.
    """
    file_types = {"closed": "thread_closed", "abandoned": "thread_abandoned"}
    conn = connect()
    try:
        clauses = ["prompt IN ('[thread-closed]', '[thread-abandoned]')"]
        params: list = []
        if project_key:
            clauses.append("maude_id = ?")
            params.append(project_key)
        if status in file_types:
            clauses.append("json_extract(metadata, '$.file_type') = ?")
            params.append(file_types[status])
        params.append(limit)
        rows = conn.execute(
            "SELECT id, maude_id, prompt, response, created_at, metadata "
            "FROM exchanges WHERE " + " AND ".join(clauses) +
            " ORDER BY created_at DESC LIMIT ?",
            tuple(params),
        ).fetchall()
        return [
            {
                "id": r[0], "maude_id": r[1], "prompt": r[2],
                "response": r[3], "created_at": r[4],
                "metadata": json.loads(r[5]),
            }
            for r in rows
        ]
    finally:
        conn.close()
