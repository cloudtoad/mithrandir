"""
hook.py — SessionStart hook body: inject a project's thread continuity.

This is the *push* half of mithrandir's memory (the MCP is the *pull* half). Wired
as a Claude Code SessionStart hook, it emits the current project's active-thread
rollup plus the last few raw turns as `additionalContext`, so opening a session in a
project with memory picks up mid-conversation instead of cold.

Design (deliberately lossy + navigable):
  - Active threads (the arc) come from the project's latest rollup.
  - "Where we left off" = the last few verbatim interactions (conversational texture).
  - It points at the mithrandir-memory MCP so the session can drill into ground truth
    (memory_conversation / memory_search) when a summary isn't enough.

Project resolution mirrors the transcript tree: cwd with '/' and '.' -> '-'. If the
project has no rollup and no indexed interactions, the hook emits nothing (cold start).

Usage: configured as a SessionStart hook command (`mithrandir-hook`). Reads the hook
JSON payload on stdin (for cwd); falls back to os.getcwd().
"""

import json
import os
import re
import sys

from mithrandir import config, store

RECENT_TURNS = 3        # verbatim turns of "where we left off"
ACTIVE_CAP = 6000       # chars of the active-threads block
TURN_CAP = 700          # chars per verbatim turn side
COGNITION_CAP = 3000    # chars of the reasoning ledger (open concerns + corrections)


def _encode_cwd(path: str) -> str:
    """Encode a cwd the way the claude transcript tree does (/ and . -> -)."""
    return path.rstrip("/").replace("/", "-").replace(".", "-")


def _active_block(rollup_response: str) -> str:
    m = re.search(r'## Active Threads\s*\n(.*?)(?=\n## |\Z)', rollup_response, re.DOTALL)
    return (m.group(1).strip() if m else rollup_response.strip())


def build_context(cwd: str) -> str:
    """Build the injectable continuity block for a project cwd, or '' if none."""
    project_key = _encode_cwd(cwd)
    rollup = store.latest_rollup(project_key)
    cognition = store.latest_cognition(project_key)
    recents = store.recent_interactions(project_key=project_key, n=RECENT_TURNS)
    if not rollup and not recents and not cognition:
        return ""

    parts = [
        "<mithrandir-memory>",
        f"Continuity for this project ({project_key}) — distilled from prior Claude "
        "Code sessions here. This is a lossy summary; the mithrandir-memory MCP "
        "(memory_conversation, memory_search, memory_rollup) can read the actual "
        "turns when you need ground truth.",
    ]
    if rollup:
        block = _active_block(rollup["response"])[:ACTIVE_CAP]
        if block:
            parts.append("\n## Active threads\n" + block)
        spans = rollup["metadata"].get("thread_spans", {})
        if spans:
            sl = ["\n_Thread spans (memory_conversation start/end to drill in):_"]
            for label, sp in spans.items():
                sl.append(f"- {label}: {sp[0][:19]} → {sp[1][:19]}")
            parts.append("\n".join(sl))
    if cognition:
        # The reasoning ledger: your own prior open concerns + self-corrections.
        # Continuity of judgment — revisit these rather than silently forgetting them.
        parts.append("\n## Your reasoning continuity (open concerns & self-corrections from prior sessions here)\n"
                     + cognition["response"][:COGNITION_CAP])
    if recents:
        parts.append("\n## Where we left off (most recent turns)")
        for it in reversed(recents):  # oldest of the recent batch first
            parts.append(f"[{(it['timestamp'] or '')[:19]}] You: {it['user_text'][:TURN_CAP]}")
            parts.append(f"Claude: {it['assistant_text'][:TURN_CAP]}")
    parts.append("</mithrandir-memory>")
    return "\n".join(parts)


def main():
    # Suppressed when a client injects its own continuity (e.g. maude's TUI) or for
    # our own `claude -p` folds — both set the no-hook env var (see config). This is
    # only the double-injection guard; the recursion guard is the sdk-cli entrypoint
    # filter in ingest/transcript.py.
    if config.hook_suppressed():
        return
    cwd = os.getcwd()
    try:
        raw = sys.stdin.read()
        if raw.strip():
            cwd = json.loads(raw).get("cwd") or cwd
    except Exception:
        pass

    try:
        ctx = build_context(cwd)
    except Exception:
        return  # never break session startup
    if not ctx:
        return  # cold start — nothing to inject

    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "SessionStart",
            "additionalContext": ctx,
        }
    }))


if __name__ == "__main__":
    main()
