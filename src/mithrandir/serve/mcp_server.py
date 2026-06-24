"""
mcp_server.py — Read-only MCP server over mithrandir's transcript-derived memory.

Exposes accumulated conversational thread memory to any Claude Code session as MCP
tools. Every tool is READ-ONLY: it queries the SQLite store (rollups, archived
threads, the cleaned interaction index) and never writes, never calls a model,
never touches a transcript file.

Memory is partitioned by "project" — the encoded-cwd key the rollup is stored
under (e.g. -home-cloudtoad-projects-foo). Legacy topic keys (maude-maude, …)
coexist and are queryable the same way. A `project` argument is resolved
leniently (exact key, substring/suffix, or a cwd path); omit it to span all.

Run: `mithrandir-mcp` (stdio). Register: `mithrandir init`, or manually
`claude mcp add --scope user mithrandir-memory <venv>/bin/mithrandir-mcp`.
"""

from mcp.server.fastmcp import FastMCP

from mithrandir import store

mcp = FastMCP("mithrandir-memory")

# Caps so tool output stays LLM-sized.
_RESP_CAP = 800
_SNIPPET = 300
_ROLLUP_DIGEST = 500


# ---------------------------------------------------------------------------
# Project resolution
# ---------------------------------------------------------------------------

def _encode_path(path: str) -> str:
    """Encode a cwd the way the claude transcript tree does (/ and . -> -)."""
    return path.replace("/", "-").replace(".", "-")


def _resolve_projects(project: str | None) -> list[str]:
    """Map a human project arg to known project keys. [] means 'all'."""
    if not project:
        return []
    known = store.list_projects()
    if project in known:
        return [project]
    # cwd path → encoded suffix match
    if "/" in project:
        enc = _encode_path(project.rstrip("/"))
        hits = [k for k in known if k == enc or k.endswith(enc)]
        if hits:
            return hits
    # substring / suffix match (e.g. 'codebook' → 'maude-codebook')
    low = project.lower()
    hits = [k for k in known if low in k.lower()]
    return hits or [project]  # fall through to the literal so the caller can report "none"


def _active_threads_block(rollup_response: str) -> str:
    """Extract the '## Active Threads' section from a rollup body."""
    import re
    m = re.search(r'## Active Threads\s*\n(.*?)(?=\n## |\Z)', rollup_response, re.DOTALL)
    return m.group(1).strip() if m else ""


def _cap(text: str, n: int) -> str:
    text = (text or "").strip()
    return text if len(text) <= n else text[:n].rstrip() + "…"


# ---------------------------------------------------------------------------
# Rendering (pure — unit-testable without the MCP framework)
# ---------------------------------------------------------------------------

def render_projects() -> str:
    stats = store.project_stats()
    if not stats:
        return "No memory yet — no projects in the store."
    lines = ["# maude memory — projects",
             "",
             "| project | interactions | exchanges | last activity | rollup |",
             "|---|---|---|---|---|"]
    for d in stats:
        last = (d["last_activity"] or "")[:10]
        lines.append(f"| `{d['project_key']}` | {d['interactions']} | "
                     f"{d['exchanges']} | {last} | {'yes' if d['has_rollup'] else 'no'} |")
    lines.append("")
    lines.append("Use `memory_rollup`/`memory_recent`/`memory_search`/`memory_threads` "
                 "with a `project` (the key above, a substring, or a cwd path).")
    return "\n".join(lines)


def render_rollup(project: str | None) -> str:
    if not project:
        # Digest across all projects that have a rollup.
        stats = [d for d in store.project_stats() if d["has_rollup"]]
        if not stats:
            return "No rollups yet."
        out = ["# maude memory — rollup digest (all projects)", ""]
        for d in stats:
            r = store.latest_rollup(d["project_key"])
            if not r:
                continue
            out.append(f"## `{d['project_key']}`  _(updated {(r['created_at'] or '')[:10]})_")
            out.append(_cap(r["response"], _ROLLUP_DIGEST))
            out.append("")
        out.append("Pass a `project` to `memory_rollup` for its full active-threads rollup.")
        return "\n".join(out)

    keys = _resolve_projects(project)
    blocks = []
    for k in keys:
        r = store.latest_rollup(k)
        if not r:
            continue
        cu = r["metadata"].get("covers_until", "")
        block = f"# Rollup: `{k}`  _(covers until {cu[:19]})_\n\n{r['response']}"
        sl = _span_lines(r["metadata"].get("thread_spans", {}))
        if sl:
            block += "\n" + sl
        blocks.append(block)
    if not blocks:
        return f"No rollup found for '{project}'. Try `memory_projects` to list keys."
    return "\n\n---\n\n".join(blocks)


def _span_lines(spans: dict) -> str:
    """Render a label→[start,end] map as drill-down hints."""
    if not spans:
        return ""
    lines = ["", "_Spans (pass start/end to memory_conversation to read the turns):_"]
    for label, sp in spans.items():
        lines.append(f"- {label}: {sp[0][:19]} → {sp[1][:19]}")
    return "\n".join(lines)


def render_threads(project: str | None, status: str | None) -> str:
    keys = _resolve_projects(project)
    out = []

    # Active threads come from the latest rollup(s), with their coarse spans.
    if status in (None, "", "active"):
        for k in (keys or [d["project_key"] for d in store.project_stats() if d["has_rollup"]]):
            r = store.latest_rollup(k)
            if r:
                block = _active_threads_block(r["response"])
                if block:
                    out.append(f"## Active threads — `{k}`\n\n{block}")
                    sl = _span_lines(r["metadata"].get("thread_spans", {}))
                    if sl:
                        out.append(sl)

    # Archived threads from the store, with their span when present.
    if status in (None, "", "closed", "abandoned"):
        norm = status if status in ("closed", "abandoned") else ""
        for k in (keys or [None]):
            rows = store.list_threads(project_key=(k or ""), status=norm, limit=50)
            for t in rows:
                m = t["metadata"]
                ft = m.get("file_type", "")
                label = m.get("thread_label", t["id"])
                span = ""
                if m.get("ts_start") and m.get("ts_end"):
                    span = f", {m['ts_start'][:10]}→{m['ts_end'][:10]}"
                out.append(f"### {label}  _({ft}, {(t['created_at'] or '')[:10]}{span})_\n"
                           f"{_cap(t['response'], _SNIPPET)}")

    return "\n\n".join(out) if out else "No threads found."


def render_recent(project: str | None, n: int) -> str:
    n = max(1, min(int(n), 50))
    keys = _resolve_projects(project)
    rows = []
    for k in (keys or [""]):
        rows.extend(store.recent_interactions(project_key=k, n=n))
    rows.sort(key=lambda r: r["timestamp"], reverse=True)
    rows = rows[:n]
    if not rows:
        return "No interactions found."
    out = ["# Recent interactions", ""]
    for r in rows:
        title = f" — {r['ai_title']}" if r["ai_title"] else ""
        out.append(f"## {(r['timestamp'] or '')[:19]} `{r['project_key']}`{title}")
        out.append(f"**User:** {_cap(r['user_text'], _SNIPPET)}")
        out.append(f"**Assistant:** {_cap(r['assistant_text'], _RESP_CAP)}")
        out.append("")
    return "\n".join(out)


def render_introspect(project: str | None) -> str:
    """The reasoning ledger — prior open concerns + self-corrections (continuity of
    judgment, distinct from the topic rollup)."""
    keys = _resolve_projects(project)
    if not keys:
        # No project → list which projects have a ledger.
        out = ["# maude reasoning ledgers", ""]
        any_found = False
        for d in store.project_stats():
            cog = store.latest_cognition(d["project_key"])
            if cog:
                any_found = True
                out.append(f"## `{d['project_key']}`  _(updated {(cog['created_at'] or '')[:10]})_")
                out.append(_cap(cog["response"], _ROLLUP_DIGEST))
                out.append("")
        return "\n".join(out) if any_found else "No reasoning ledgers yet."
    blocks = []
    for k in keys:
        cog = store.latest_cognition(k)
        if cog:
            cu = cog["metadata"].get("covers_until", "")
            blocks.append(f"# Reasoning ledger: `{k}`  _(covers until {cu[:19]})_\n\n{cog['response']}")
    if not blocks:
        return f"No reasoning ledger for '{project}' yet."
    return "\n\n---\n\n".join(blocks)


def render_conversation(project: str | None, start: str | None, end: str | None,
                        limit: int) -> str:
    """Verbatim turns for a project within a timestamp span — the drill-down from
    a summary to ground truth. Less truncated than recent/search."""
    keys = _resolve_projects(project)
    if not keys:
        return "Specify a project (see memory_projects). Drill-down is project-scoped."
    if len(keys) > 1:
        return ("Ambiguous project — matches: " + ", ".join(f"`{k}`" for k in keys) +
                ". Pick one.")
    key = keys[0]
    rows = store.interactions_between(key, start or "", end or "", min(int(limit), 100))
    if not rows:
        span = f" in [{(start or '…')[:19]} … {(end or '…')[:19]}]" if (start or end) else ""
        return f"No interactions for `{key}`{span}."
    out = [f"# Conversation: `{key}`"]
    span_lbl = ""
    if start or end:
        span_lbl = f"  _(span {(start or '')[:19]} → {(end or '')[:19]})_"
    out.append(f"{len(rows)} turns{span_lbl}, oldest first:")
    out.append("")
    for r in rows:
        title = f" — {r['ai_title']}" if r["ai_title"] else ""
        out.append(f"## {(r['timestamp'] or '')[:19]} `{r['session_id'][:8]}`{title}")
        out.append(f"**User:** {_cap(r['user_text'], 1200)}")
        out.append(f"**Assistant:** {_cap(r['assistant_text'], 1800)}")
        out.append("")
    return "\n".join(out)


def render_search(query: str, project: str | None, limit: int) -> str:
    limit = max(1, min(int(limit), 100))
    keys = _resolve_projects(project)
    rows = []
    for k in (keys or [""]):
        rows.extend(store.search_interactions(query, project_key=k, limit=limit))
    rows.sort(key=lambda r: r["timestamp"], reverse=True)
    rows = rows[:limit]
    if not rows:
        return f"No matches for '{query}' (substring search)."
    out = [f"# Search: '{query}'  _(substring match, not semantic)_", ""]
    for r in rows:
        title = f" — {r['ai_title']}" if r["ai_title"] else ""
        out.append(f"## {(r['timestamp'] or '')[:19]} `{r['project_key']}`{title}")
        # Prefer whichever field matched.
        field = r["user_text"] if query.lower() in r["user_text"].lower() else r["assistant_text"]
        out.append(_cap(field, _SNIPPET))
        out.append("")
    return "\n".join(out)


# ---------------------------------------------------------------------------
# MCP tools (thin wrappers over the renderers)
# ---------------------------------------------------------------------------

@mcp.tool()
def memory_projects() -> str:
    """List maude's memory projects (topics) with counts, last activity, and
    whether a rollup exists. Start here to discover what's available."""
    return render_projects()


@mcp.tool()
def memory_rollup(project: str | None = None) -> str:
    """Get the latest thread rollup (active-threads summary) for a project.

    project: a project key, a substring (e.g. 'codebook'), or a cwd path. Omit
    to get a short digest across all projects that have a rollup.
    """
    return render_rollup(project)


@mcp.tool()
def memory_threads(project: str | None = None, status: str | None = None) -> str:
    """List threads. status: 'active' (from the rollup), 'closed', 'abandoned',
    or omit for all. project: key/substring/path, or omit to span all."""
    return render_threads(project, status)


@mcp.tool()
def memory_recent(project: str | None = None, n: int = 5) -> str:
    """Most recent interactions (user prompt + assistant prose), newest first.

    project: key/substring/path, or omit to span all. n: 1–50.
    """
    return render_recent(project, n)


@mcp.tool()
def memory_search(query: str, project: str | None = None, limit: int = 20) -> str:
    """Substring search (NOT semantic) over past interactions. Returns matching
    turns newest-first. project: key/substring/path, or omit to span all."""
    return render_search(query, project, limit)


@mcp.tool()
def memory_introspect(project: str | None = None) -> str:
    """The reasoning ledger for a project: your own prior OPEN CONCERNS / things to
    revalidate and SELF-CORRECTIONS, distilled from past reasoning. Continuity of
    judgment, not topic. Omit project to list all ledgers."""
    return render_introspect(project)


@mcp.tool()
def memory_conversation(project: str, start: str | None = None,
                        end: str | None = None, limit: int = 50) -> str:
    """Read the verbatim turns of a project's conversation within a time span —
    the drill-down from a summary to the actual exchange.

    Rollup threads carry a coarse timestamp span (memory_rollup / memory_threads
    surface it); pass that span's start/end here (ISO timestamps) to read the real
    turns behind a summary. project is required (drill-down is project-scoped).
    """
    return render_conversation(project, start, end, limit)


def main():
    mcp.run()


if __name__ == "__main__":
    main()
