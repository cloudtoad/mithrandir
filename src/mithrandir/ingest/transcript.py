"""
transcript.py — Read claude session transcripts into cleaned interactions.

The `claude` binary writes a JSONL transcript for every session to
~/.claude/projects/<encoded-cwd>/<session-id>.jsonl. These are the read-only
source of maude's memory: we parse them into normalized "interaction" records
(one real user turn + the assistant prose that answers it), strip tool/thinking
noise, and feed them to the incremental rollup. Nothing is ever written back
into this tree.

Capture filter (load-bearing):
  Only INTERACTIVE sessions (entrypoint == "cli") are ingested. maude's own
  `claude -p` runs — the TUI and the rollup worker itself — are entrypoint
  "sdk-cli" and are skipped. This both avoids rolling up maude's injected
  context and prevents the worker from recursively ingesting its own output.
  As belt-and-suspenders, any user turn still carrying a maude <runtime> wrapper
  is dropped even on a "cli" session.

Cursor / resume:
  Each file's fold progress is a byte offset stored in transcript_cursors
  (store.py). Files are append-mostly; on shrink (compaction) we re-read from 0.
  A partial trailing line (claude mid-write) is skipped and re-read next fold.

This module also hosts the pure text-cleaning helpers (_strip_introspection,
_replace_tool_blocks) so that rollup.py can import them without a circular
dependency (rollup imports transcript, never the reverse).
"""

import json
import re
from pathlib import Path

from mithrandir import store
from mithrandir.config import TRANSCRIPT_ROOT

# Conversational line types that carry a message we care about.
CONVERSATIONAL_TYPES = {"user", "assistant"}

THINKING_CAP = 4000  # max chars of reasoning trace kept per interaction

# Client-injected wrapper tags — stripped from any text we ingest, and a marker
# that a turn is the client's own (see _looks_like_maude_turn). Includes the
# SessionStart continuity wrappers (mithrandir-memory and maude's legacy tag) so an
# echoed injection never pollutes the ingested text.
_WRAPPER_TAGS = ("runtime", "thread-rollup", "vector-context", "conversation-history",
                 "mithrandir-memory", "maude-memory")
_WRAPPER_RE = re.compile(
    r"<(" + "|".join(_WRAPPER_TAGS) + r")>.*?</\1>\s*",
    re.DOTALL,
)


# ---------------------------------------------------------------------------
# Pure text cleaning (relocated from rollup.py — see module docstring)
# ---------------------------------------------------------------------------

_TOOL_LINE_RE = re.compile(r'^\[.+?\]$', re.MULTILINE)


def _strip_introspection(text: str) -> str:
    """Remove a trailing ## Introspection block (and everything after it)."""
    pattern = r'\n---\s*\n+## Introspection\b.*'
    cleaned = re.sub(pattern, '', text, flags=re.DOTALL)
    if cleaned != text:
        return cleaned.rstrip()
    pattern = r'\n## Introspection\b.*'
    cleaned = re.sub(pattern, '', text, flags=re.DOTALL)
    return cleaned.rstrip()


def _replace_tool_blocks(text: str) -> str:
    """Replace contiguous runs of [Tool: ...] markers with a single placeholder.

    Operates on already-rendered text (store-exchange responses). Preserves prose.
    """
    lines = text.split('\n')
    result = []
    tool_count = 0
    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        if _TOOL_LINE_RE.match(stripped):
            tool_count += 1
            i += 1
            while i < len(lines):
                s = lines[i].strip()
                if s in ('SUCCESS', 'FAIL', ''):
                    i += 1
                elif _TOOL_LINE_RE.match(s):
                    tool_count += 1
                    i += 1
                else:
                    break
            result.append(f'[... {tool_count} tool calls]')
            tool_count = 0
        else:
            result.append(lines[i])
            i += 1
    return '\n'.join(result)


def _strip_injected_wrappers(text: str) -> str:
    """Remove maude's <runtime>/<thread-rollup>/... wrapper blocks from text."""
    return _WRAPPER_RE.sub('', text).strip()


# ---------------------------------------------------------------------------
# Content-block normalization
# ---------------------------------------------------------------------------

def _content_to_text(content) -> str:
    """Render a message's content to plain prose.

    content is a string (real prompts) or a list of API content blocks. For a
    list: keep `text` blocks; collapse contiguous `tool_use` blocks to a single
    '[... N tool calls]' placeholder; drop `thinking`/`image`/`tool_result`.
    """
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts = []
    tool_run = 0
    for block in content:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "tool_use":
            tool_run += 1
            continue
        if tool_run:
            parts.append(f"[... {tool_run} tool calls]")
            tool_run = 0
        if btype == "text":
            parts.append(block.get("text", ""))
        # thinking / image / tool_result intentionally dropped
    if tool_run:
        parts.append(f"[... {tool_run} tool calls]")
    return "\n".join(p for p in parts if p)


def _content_thinking(content) -> str:
    """Concatenate the `thinking` block text from a message's content list.

    This is the raw reasoning trace — the genuine version of the old performed
    `## Introspection` block. Kept separate from assistant prose (it's verbose and
    unfiltered) and fed to the cognition fold.
    """
    if not isinstance(content, list):
        return ""
    parts = [b.get("thinking", "") for b in content
             if isinstance(b, dict) and b.get("type") == "thinking"]
    return "\n".join(p for p in parts if p)


def _user_content_has_text(content) -> bool:
    """True if a user message has real prose (not just tool_result blocks)."""
    if isinstance(content, str):
        return bool(content.strip())
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text" \
                    and block.get("text", "").strip():
                return True
    return False


def _is_real_user_turn(line: dict) -> bool:
    """A top-level human prompt: type user, not sidechain, with real text."""
    if line.get("type") != "user" or line.get("isSidechain"):
        return False
    msg = line.get("message")
    if not isinstance(msg, dict) or msg.get("role") != "user":
        return False
    return _user_content_has_text(msg.get("content"))


def _looks_like_maude_turn(user_text_raw: str) -> bool:
    """True if a user prompt carries a maude-injected wrapper (its own -p turn)."""
    return "<runtime>" in user_text_raw


# ---------------------------------------------------------------------------
# File enumeration / identity
# ---------------------------------------------------------------------------

def iter_project_dirs():
    """Yield each <encoded-cwd> project directory under the transcript root."""
    if not TRANSCRIPT_ROOT.is_dir():
        return
    for d in sorted(TRANSCRIPT_ROOT.iterdir()):
        if d.is_dir():
            yield d


def iter_transcript_files(project_dir: Path) -> list[Path]:
    """All *.jsonl session files in a project dir, name-sorted."""
    return sorted(project_dir.glob("*.jsonl"))


def project_key_for_dir(project_dir: Path) -> str:
    """Stable project key = the encoded-cwd directory name."""
    return project_dir.name


def project_dir_for_key(project_key: str) -> Path:
    return TRANSCRIPT_ROOT / project_key


def session_entrypoint(path: Path) -> str:
    """Read the session's entrypoint from the first line that carries one.

    Returns "cli" / "sdk-cli" / "" (unknown). Cheap — stops at the first hit.
    """
    try:
        with open(path, "rb") as fh:
            for raw in fh:
                try:
                    obj = json.loads(raw)
                except (json.JSONDecodeError, ValueError):
                    continue
                ep = obj.get("entrypoint")
                if ep:
                    return ep
    except OSError:
        return ""
    return ""


# ---------------------------------------------------------------------------
# Line parsing with byte-offset accounting
# ---------------------------------------------------------------------------

def parse_jsonl_lines(path: Path, start_offset: int = 0):
    """Yield (end_byte_offset, parsed_obj) for each well-formed line from start.

    Binary read so offsets match os.stat().st_size exactly. Blank lines and
    JSON parse errors (e.g. a partial trailing line mid-write) are skipped, but
    their bytes still count toward the offset so resume stays aligned.
    """
    try:
        with open(path, "rb") as fh:
            if start_offset:
                fh.seek(start_offset)
            offset = start_offset
            for raw in fh:
                offset += len(raw)
                s = raw.strip()
                if not s:
                    continue
                try:
                    obj = json.loads(s)
                except (json.JSONDecodeError, ValueError):
                    continue
                yield offset, obj
    except OSError:
        return


# ---------------------------------------------------------------------------
# Interaction assembly
# ---------------------------------------------------------------------------

def _make_interaction(project_key, cwd, user_line, user_text, ai_title):
    return {
        "id": user_line.get("uuid", ""),
        "project_key": project_key,
        "session_id": user_line.get("sessionId", ""),
        "timestamp": user_line.get("timestamp", ""),
        "cwd": cwd or user_line.get("cwd", ""),
        "git_branch": user_line.get("gitBranch", ""),
        "ai_title": ai_title or "",
        "user_text": user_text,
        "assistant_text": "",
        "thinking": "",
        "user_uuid": user_line.get("uuid", ""),
        "end_uuid": user_line.get("uuid", ""),
        "_end_offset": 0,
    }


def iter_interactions(path: Path, start_offset: int = 0, project_key: str = ""):
    """Yield (Interaction, end_offset) for complete interactions from start_offset.

    A user turn opens an interaction; following non-sidechain assistant text
    turns accumulate until the next real user turn / EOF. Tool turns collapse to
    placeholders. Turns carrying a maude <runtime> wrapper are dropped. end_offset
    is the byte offset after the last line consumed for the interaction (the
    cursor advance point).
    """
    if not project_key:
        project_key = path.parent.name
    cwd = ""
    ai_title = ""
    pending = None  # interaction being assembled

    def _finish(p):
        if p is None:
            return None
        p["assistant_text"] = _strip_introspection(p["assistant_text"]).strip()
        return p

    for end_offset, obj in parse_jsonl_lines(path, start_offset):
        # Track the latest aiTitle and cwd seen.
        if obj.get("aiTitle"):
            ai_title = obj["aiTitle"]
        if obj.get("cwd"):
            cwd = obj["cwd"]

        otype = obj.get("type")
        if otype not in CONVERSATIONAL_TYPES:
            continue

        if _is_real_user_turn(obj):
            # Close out the previous interaction.
            if pending is not None:
                yield _finish(pending), pending["_end_offset"]
            raw = _content_to_text(obj.get("message", {}).get("content"))
            if _looks_like_maude_turn(raw):
                pending = None  # maude's own injected turn — skip
                continue
            user_text = _strip_injected_wrappers(raw)
            pending = _make_interaction(project_key, cwd, obj, user_text, ai_title)
            pending["_end_offset"] = end_offset
            continue

        if otype == "assistant" and not obj.get("isSidechain") and pending is not None:
            content = obj.get("message", {}).get("content")
            text = _content_to_text(content)
            if text.strip():
                if pending["assistant_text"]:
                    pending["assistant_text"] += "\n" + text
                else:
                    pending["assistant_text"] = text
            think = _content_thinking(content)
            if think and len(pending["thinking"]) < THINKING_CAP:
                merged = (pending["thinking"] + "\n" + think).strip() if pending["thinking"] else think
                pending["thinking"] = merged[:THINKING_CAP]
            pending["end_uuid"] = obj.get("uuid", pending["end_uuid"])
            pending["_end_offset"] = end_offset

    if pending is not None:
        yield _finish(pending), pending["_end_offset"]


# ---------------------------------------------------------------------------
# Cursor resume
# ---------------------------------------------------------------------------

def resolve_start_offset(path: Path, cursor: dict | None) -> int:
    """Where to resume reading. 0 (full re-read) if the file shrank below the
    cursor (compaction/rotation); otherwise the stored byte offset."""
    if cursor is None:
        return 0
    try:
        size = path.stat().st_size
    except OSError:
        return 0
    if size < cursor.get("byte_offset", 0):
        return 0
    return cursor.get("byte_offset", 0)


# ---------------------------------------------------------------------------
# Gather new interactions for a project (used by the rollup fold + daemon)
# ---------------------------------------------------------------------------

def gather_new_interactions(project_key: str):
    """Collect unfolded interactions across a project's transcript files.

    Returns (interactions, cursor_updates):
      interactions   — list of Interaction dicts, sorted by timestamp (interleaves
                       sessions chronologically); each is also a valid
                       store.insert_interactions row.
      cursor_updates — list of dicts ready for store.upsert_cursor(**u).
    Skips sdk-cli (maude's own) sessions entirely.
    """
    project_dir = project_dir_for_key(project_key)
    if not project_dir.is_dir():
        return [], []

    interactions = []
    cursor_updates = []

    for path in iter_transcript_files(project_dir):
        if session_entrypoint(path) == "sdk-cli":
            continue
        cursor = store.get_cursor(str(path))
        start = resolve_start_offset(path, cursor)

        last_offset = start
        last_uuid = cursor.get("last_uuid", "") if cursor else ""
        session_id = cursor.get("session_id", "") if cursor else ""
        got_any = False

        for interaction, end_offset in iter_interactions(path, start, project_key):
            interactions.append(interaction)
            last_offset = end_offset
            last_uuid = interaction["end_uuid"]
            session_id = interaction["session_id"] or session_id
            got_any = True

        try:
            st = path.stat()
        except OSError:
            continue

        # Record a cursor update if we advanced, or to initialize a never-seen
        # file even when it produced nothing new (so we don't re-scan it forever).
        if got_any or cursor is None or last_offset != (cursor.get("byte_offset", 0)):
            cursor_updates.append({
                "file_path": str(path),
                "project_key": project_key,
                "session_id": session_id,
                "byte_offset": last_offset if got_any else st.st_size,
                "file_size": st.st_size,
                "mtime_ns": st.st_mtime_ns,
                "last_uuid": last_uuid,
            })

    interactions.sort(key=lambda it: it["timestamp"])
    return interactions, cursor_updates


def interaction_index_row(it: dict) -> dict:
    """Project an Interaction down to a store.interactions row dict."""
    return {
        "id": it["id"],
        "project_key": it["project_key"],
        "session_id": it["session_id"],
        "timestamp": it["timestamp"],
        "cwd": it["cwd"],
        "ai_title": it["ai_title"],
        "user_text": it["user_text"],
        "assistant_text": it["assistant_text"],
        "thinking": it.get("thinking", ""),
    }
