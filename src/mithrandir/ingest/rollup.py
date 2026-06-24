"""
rollup.py — Incremental thread + cognition fold from claude transcripts.

Folds a project's new transcript interactions into two carried-forward summaries:
  - the THREAD rollup  ([rollup])     — what was discussed (active threads)
  - the COGNITION ledger ([cognition]) — how the reasoning went (open concerns +
                                         self-corrections)

Each fold loads the project's current state, gathers only interactions past each
transcript's cursor (usually one small slice), folds them with ~1 model call, and
persists the updated summary. `--full` rebuilds from scratch (drift correction);
the nightly drift audit lives in ingest/audit.py.

Resolved/abandoned threads are archived as individual [thread-closed]/[thread-abandoned]
exchange rows, each carrying the coarse timestamp span it covers so the MCP
drill-down (memory_conversation) can fetch the verbatim turns.

Usage (CLI):
    mithrandir-rollup --project <encoded-cwd-key>
    mithrandir-rollup --all
    mithrandir-rollup --project <key> --full --verbose
    mithrandir-rollup --all --dry-run
"""

import argparse
import contextlib
import fcntl
import hashlib
import re
from datetime import datetime, timezone
from importlib.resources import files

from mithrandir import config, store
from mithrandir.ingest import transcript
from mithrandir.ingest.tokens import count_tokens
# Pure text cleaners live in transcript.py to avoid a circular import
# (rollup imports transcript, never the reverse).
from mithrandir.ingest.transcript import _replace_tool_blocks, _strip_introspection

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

SLICE_BUDGET = 8000       # tokens per slice
ROLLUP_TARGET = 8192      # max tokens for final rollup
ABANDON_THRESHOLD = 3     # consecutive inactive slices before abandonment
RECENT_SLICES = 5         # slices to include in "recent activity" section

EXCHANGE_MAX_TOKENS = 1500  # max tokens per interaction in slice prompt (prose only)

# Per-interaction caps for the cognition slice (the reasoning trace is the payload;
# the prompt/outcome are just orienting context).
COG_PROMPT_CAP = 400
COG_OUTCOME_CAP = 400
COG_RESPONSE_CAP = 1500  # when thinking is absent, the visible response is the signal

# Model for slice analysis
ROLLUP_MODEL = "sonnet"


# ---------------------------------------------------------------------------
# Claude interaction
# ---------------------------------------------------------------------------

def _load_prompt_template() -> str:
    """Load the rollup prompt template (packaged data)."""
    return (files("mithrandir.prompts") / "rollup.md").read_text()


def _load_cognition_template() -> str:
    """Load the cognition prompt template (packaged data)."""
    return (files("mithrandir.prompts") / "cognition.md").read_text()


def _call_claude(prompt: str, model: str = ROLLUP_MODEL) -> str:
    """Call claude via the model bridge, text output, no tools."""
    from mithrandir.ingest.claude import invoke_claude

    result = invoke_claude(
        prompt=prompt,
        model=model,
        tools="",
        output_format="text",
        verbose=False,
    )
    return result.text.strip()


# ---------------------------------------------------------------------------
# Response parsing
# ---------------------------------------------------------------------------

def _parse_slice_response(response: str) -> dict:
    """Extract outgoing threads, resolved threads, and activity from response."""
    result = {
        "outgoing": "",
        "resolved": [],
        "activity": {},
        "raw": response,
    }

    outgoing_match = re.search(
        r'## Outgoing Threads\s*\n(.*?)(?=\n## (?:Resolved Threads|Thread Activity)|$)',
        response, re.DOTALL
    )
    if outgoing_match:
        result["outgoing"] = outgoing_match.group(1).strip()

    resolved_match = re.search(
        r'## Resolved Threads\s*\n(.*?)(?=\n## Thread Activity|$)',
        response, re.DOTALL
    )
    if resolved_match:
        resolved_text = resolved_match.group(1).strip()
        for m in re.finditer(r'### (.+?)\n(.*?)(?=\n### |\Z)', resolved_text, re.DOTALL):
            result["resolved"].append({
                "label": m.group(1).strip(),
                "text": m.group(2).strip(),
            })

    activity_match = re.search(
        r'## Thread Activity\s*\n(.*?)$',
        response, re.DOTALL
    )
    if activity_match:
        for line in activity_match.group(1).strip().splitlines():
            line = line.strip()
            if not line.startswith("-"):
                continue
            act_match = re.match(r'-\s*(.+?):\s*(ACTIVE|INACTIVE)', line)
            if act_match:
                label = act_match.group(1).strip()
                status = act_match.group(2).strip()
                result["activity"][label] = status

    return result


def _extract_outgoing_labels(outgoing_text: str) -> list[str]:
    """Extract thread labels from an outgoing threads section."""
    return re.findall(r'### (.+)', outgoing_text)


# ---------------------------------------------------------------------------
# Inactivity tracking and thread archival
# ---------------------------------------------------------------------------

def _track_inactivity(
    incoming_labels: list[str],
    activity: dict,
    counters: dict,
) -> tuple[dict, list[str]]:
    """Update inactivity counters. Return (updated_counters, newly_abandoned_labels)."""
    updated = dict(counters)
    abandoned = []

    for label in incoming_labels:
        status = activity.get(label, "INACTIVE")
        if status == "ACTIVE":
            updated[label] = 0
        else:
            updated[label] = updated.get(label, 0) + 1
            if updated[label] >= ABANDON_THRESHOLD:
                abandoned.append(label)

    for label in abandoned:
        updated.pop(label, None)

    return updated, abandoned


def _slugify(label: str) -> str:
    """Convert a thread label to a URL-safe slug."""
    slug = label.lower().strip()
    slug = re.sub(r'[^a-z0-9]+', '-', slug)
    slug = slug.strip('-')
    return slug[:60]


def _archive_thread(label: str, text: str, status: str, maude_id: str,
                    rollup_id: str, slices: list[int] | None = None,
                    span: list | None = None, verbose: bool = False):
    """Store a resolved/abandoned thread as an individual exchange row.

    status: "closed" or "abandoned". The exchange id is deterministic in
    (status, slug, content hash) so a re-fold after a crash (cursor not yet
    advanced) is idempotent via insert_exchange's INSERT OR IGNORE.
    """
    ts = datetime.now(timezone.utc)
    slug = _slugify(label)
    file_type = f"thread_{status}"
    prompt_tag = f"[thread-{status}]"

    response = f"## {label}\n\n{text}"
    if status == "abandoned":
        response += f"\n\n---\n*Thread abandoned: inactive for {ABANDON_THRESHOLD}+ consecutive slices.*"

    content_hash = hashlib.sha256(f"{status}\n{label}\n{text}".encode()).hexdigest()[:8]
    exchange_id = f"thread-{status}-{slug}-{content_hash}"

    metadata = {
        "file_type": file_type,
        "thread_label": label,
        "rollup_id": rollup_id,
    }
    if slices:
        metadata["slices"] = slices
    # Coarse provenance: the interaction-timestamp span this thread covers, so
    # drill-down (memory_conversation) can fetch the raw turns from the store.
    if span:
        metadata["ts_start"], metadata["ts_end"] = span[0], span[1]

    created_at = ts.isoformat()
    inserted = store.insert_exchange(
        exchange_id=exchange_id,
        maude_id=maude_id,
        prompt=prompt_tag,
        response=response,
        created_at=created_at,
        metadata=metadata,
    )

    if verbose and inserted:
        print(f"  Archived: {exchange_id} ({file_type})")


def _remove_thread_from_outgoing(outgoing_text: str, label: str) -> str:
    """Remove a specific thread section from outgoing threads text."""
    pattern = rf'### {re.escape(label)}\s*\n.*?(?=\n### |\Z)'
    cleaned = re.sub(pattern, '', outgoing_text, flags=re.DOTALL)
    return cleaned.strip()


def _extract_thread_text(outgoing_text: str, label: str) -> str:
    """Extract the text for a specific thread from outgoing threads."""
    match = re.search(
        rf'### {re.escape(label)}\s*\n(.*?)(?=\n### |\Z)',
        outgoing_text, re.DOTALL
    )
    return match.group(1).strip() if match else f"Thread: {label}"


# ---------------------------------------------------------------------------
# Rollup compression
# ---------------------------------------------------------------------------

def _compress_rollup(rollup_text: str, target: int = ROLLUP_TARGET) -> str:
    """If rollup exceeds target tokens, run one compression pass via Claude."""
    current = count_tokens(rollup_text)
    if current <= target:
        return rollup_text

    compress_prompt = (
        "Compress the following thread summaries to fit within a tighter token budget. "
        "Preserve all thread labels and key claims. Reduce arc descriptions and "
        "summaries to be more concise. Keep the same markdown format.\n\n"
        f"Current size: ~{current} tokens. Target: ~{target} tokens.\n\n"
        f"{rollup_text}"
    )

    compressed = _call_claude(compress_prompt)
    return compressed if compressed else rollup_text


# ---------------------------------------------------------------------------
# Shared slice fold loop
# ---------------------------------------------------------------------------

def _merge_span(a, b):
    """Merge two (start_ts, end_ts) spans (ISO strings). Either may be None/empty."""
    if not a:
        return b
    if not b:
        return a
    return [min(a[0], b[0]), max(a[1], b[1])]


def _process_slices(slices, build_prompt_fn, incoming_threads, inactivity_counters,
                    archive_key, rollup_id, ts_fn, prev_spans=None,
                    verbose=False, base_slice_num=0):
    """Fold each slice: incoming threads → outgoing threads, archiving resolved/abandoned.

    build_prompt_fn(slice_items, incoming_threads, slice_num, total_slices) -> prompt.
    ts_fn(item) -> ISO timestamp string, used to compute per-thread coarse spans
    (carried forward via prev_spans) so threads point back into the interactions
    table for drill-down.
    Returns (incoming_threads, inactivity_counters, slice_snapshots, all_slice_indices,
             thread_spans).
    """
    all_slice_indices = {}
    slice_spans = {}        # slice_num -> [min_ts, max_ts]
    prev_spans = prev_spans or {}
    slice_snapshots = []
    total = base_slice_num + len(slices)

    def _span_for(label):
        """Accumulated coarse span: carried-forward + every slice this label touched."""
        span = prev_spans.get(label)
        for s in all_slice_indices.get(label, []):
            span = _merge_span(span, slice_spans.get(s))
        return span

    for i, slice_items in enumerate(slices):
        slice_num = base_slice_num + i + 1
        if verbose:
            print(f"\nProcessing slice {slice_num}/{total} ({len(slice_items)} items)...")

        tss = sorted(t for t in (ts_fn(it) for it in slice_items) if t)
        if tss:
            slice_spans[slice_num] = [tss[0], tss[-1]]

        incoming_labels = _extract_outgoing_labels(incoming_threads) if incoming_threads else []

        prompt = build_prompt_fn(slice_items, incoming_threads, slice_num, total)
        response = _call_claude(prompt)
        parsed = _parse_slice_response(response)

        for label in _extract_outgoing_labels(parsed["outgoing"]):
            all_slice_indices.setdefault(label, []).append(slice_num)
        for rt in parsed["resolved"]:
            all_slice_indices.setdefault(rt["label"], []).append(slice_num)

        inactivity_counters, newly_abandoned = _track_inactivity(
            incoming_labels, parsed["activity"], inactivity_counters
        )

        for rt in parsed["resolved"]:
            if verbose:
                print(f"  Resolved: {rt['label']}")
            _archive_thread(
                label=rt["label"], text=rt["text"], status="closed",
                maude_id=archive_key, rollup_id=rollup_id,
                slices=all_slice_indices.get(rt["label"]),
                span=_span_for(rt["label"]), verbose=verbose,
            )

        for label in newly_abandoned:
            if verbose:
                print(f"  Abandoned: {label}")
            thread_text = _extract_thread_text(incoming_threads, label)
            _archive_thread(
                label=label, text=thread_text, status="abandoned",
                maude_id=archive_key, rollup_id=rollup_id,
                slices=all_slice_indices.get(label),
                span=_span_for(label), verbose=verbose,
            )
            parsed["outgoing"] = _remove_thread_from_outgoing(parsed["outgoing"], label)

        analysis_match = re.search(
            r'## Slice Analysis\s*\n(.*?)(?=\n## Outgoing Threads|$)',
            parsed["raw"], re.DOTALL
        )
        analysis_text = analysis_match.group(1).strip() if analysis_match else ""
        slice_snapshots.append((slice_num, parsed["outgoing"], parsed["resolved"], analysis_text))

        incoming_threads = parsed["outgoing"]

    # Coarse spans for the threads still active in the final rollup.
    thread_spans = {}
    for label in _extract_outgoing_labels(incoming_threads):
        span = _span_for(label)
        if span:
            thread_spans[label] = span

    return incoming_threads, inactivity_counters, slice_snapshots, all_slice_indices, thread_spans


def _assemble_rollup(incoming_threads, slice_snapshots):
    """Build the final rollup markdown: Active Threads + Recent Activity."""
    parts = []
    if incoming_threads:
        parts.append("## Active Threads\n\n" + incoming_threads)

    recent_start = max(0, len(slice_snapshots) - RECENT_SLICES)
    recent = slice_snapshots[recent_start:]
    if recent:
        seen_labels = set()
        recent_threads = []
        for slice_num, outgoing, resolved, analysis in reversed(recent):
            for rt in resolved:
                if rt["label"] not in seen_labels:
                    seen_labels.add(rt["label"])
                    recent_threads.append(f"### {rt['label']} (resolved)\n{rt['text']}")
            for label in _extract_outgoing_labels(outgoing):
                if label not in seen_labels:
                    seen_labels.add(label)
                    thread_text = _extract_thread_text(outgoing, label)
                    recent_threads.append(f"### {label}\n{thread_text}")
        if recent_threads:
            active_labels = set(_extract_outgoing_labels(incoming_threads)) if incoming_threads else set()
            recent_threads = [t for t in recent_threads
                              if not any(l in active_labels
                                         for l in re.findall(r'^### (.+?)(?:\s*\(resolved\))?$', t, re.MULTILINE))]
            if recent_threads:
                parts.append("## Recent Activity\n\n" + "\n\n".join(recent_threads))

    return "\n\n".join(parts) if parts else "*No threads found.*"


# ---------------------------------------------------------------------------
# Interaction formatting / slicing (transcript path)
# ---------------------------------------------------------------------------

_RECENCY_NOTE = (
    "\n</NOTE: This is one of the FINAL slices. Threads active here represent "
    "the most recent discussion topics. Strongly prefer keeping threads as "
    "outgoing — only resolve if the conversation contains unmistakable closure.>"
)


def _format_interaction(it: dict) -> str:
    """Format a transcript interaction as TIME/PROMPT/RESPONSE for the slice prompt.

    assistant_text is already tool-collapsed + introspection-stripped by
    transcript.py; we still cap it to EXCHANGE_MAX_TOKENS as a safety net.
    """
    clean = re.sub(r'\n{3,}', '\n\n', it["assistant_text"]).strip()
    if count_tokens(clean) > EXCHANGE_MAX_TOKENS:
        lo, hi = 0, len(clean)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if count_tokens(clean[:mid]) <= EXCHANGE_MAX_TOKENS - 10:
                lo = mid
            else:
                hi = mid - 1
        clean = clean[:lo] + "\n[... truncated]"

    return (
        f"</TIME: {it['timestamp']}>\n"
        f"<PROMPT>\n{it['user_text']}\n</PROMPT>\n"
        f"<RESPONSE>\n{clean}\n</RESPONSE>"
    )


def _slice_interactions(interactions, budget=SLICE_BUDGET):
    """Split interactions into token-budgeted slices. Never splits an interaction."""
    slices = []
    current = []
    current_tokens = 0
    for it in interactions:
        it_tokens = count_tokens(_format_interaction(it))
        if current and current_tokens + it_tokens > budget:
            slices.append(current)
            current = []
            current_tokens = 0
        current.append(it)
        current_tokens += it_tokens
    if current:
        slices.append(current)
    return slices


def _build_interaction_slice_prompt(template, slice_items, incoming_threads,
                                    slice_num, total_slices):
    """Assemble the slice prompt for a batch of transcript interactions."""
    first_ts = slice_items[0]["timestamp"]
    last_ts = slice_items[-1]["timestamp"]
    titles = sorted({it["ai_title"] for it in slice_items if it.get("ai_title")})
    title_hint = (" | session topics: " + "; ".join(titles)) if titles else ""
    header = (
        f"</WINDOW: slice {slice_num} of {total_slices} | "
        f"{len(slice_items)} interactions | {first_ts} → {last_ts}{title_hint}>"
    )
    formatted = "\n\n".join(_format_interaction(it) for it in slice_items)

    parts = [template, "\n---\n", header]
    if total_slices - slice_num <= 2:
        parts.append(_RECENCY_NOTE)
    if incoming_threads:
        parts.append(f"\n## Incoming Threads (from previous slice)\n\n{incoming_threads}")
    parts.append(f"\n## Exchanges\n\n{formatted}")
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Cognition fold — the reasoning ledger (open concerns + self-corrections)
# ---------------------------------------------------------------------------

def _format_interaction_cognition(it: dict) -> str:
    """Format an interaction for the cognition fold.

    Prefer the private reasoning trace (thinking) when it's actually recorded.
    Interactive sessions redact thinking to signatures, so fall back to the visible
    response prose, where reasoning/caveats/reconsiderations are stated.
    """
    prompt = it["user_text"][:COG_PROMPT_CAP].strip()
    thinking = it.get("thinking", "").strip()
    if thinking:
        outcome = re.sub(r'\n{3,}', '\n\n', it.get("assistant_text", ""))[:COG_OUTCOME_CAP].strip()
        body = f"<REASONING>\n{thinking}\n</REASONING>\n<OUTCOME>\n{outcome}\n</OUTCOME>"
    else:
        resp = re.sub(r'\n{3,}', '\n\n', it.get("assistant_text", "")).strip()[:COG_RESPONSE_CAP]
        body = f"<RESPONSE source=\"visible (thinking not recorded)\">\n{resp}\n</RESPONSE>"
    return f"</TIME: {it['timestamp']}>\n<PROMPT>\n{prompt}\n</PROMPT>\n{body}"


def _slice_cognition(interactions, budget=SLICE_BUDGET):
    """Token-budgeted slices over cognition-formatted interactions."""
    slices, current, cur_tokens = [], [], 0
    for it in interactions:
        t = count_tokens(_format_interaction_cognition(it))
        if current and cur_tokens + t > budget:
            slices.append(current)
            current, cur_tokens = [], 0
        current.append(it)
        cur_tokens += t
    if current:
        slices.append(current)
    return slices


def _build_cognition_prompt(template, slice_items, prior_ledger, slice_num, total):
    parts = [template, "\n---\n",
             f"</WINDOW: slice {slice_num} of {total} | {len(slice_items)} reasoning traces>"]
    parts.append(f"\n## Prior Ledger\n\n{prior_ledger}" if prior_ledger.strip()
                 else "\n## Prior Ledger\n\n(empty — this is the first pass)")
    parts.append("\n## New Reasoning Traces\n\n" +
                 "\n\n".join(_format_interaction_cognition(it) for it in slice_items))
    return "\n".join(parts)


def fold_cognition(project_key: str, full: bool = False,
                   dry_run: bool = False, verbose: bool = False) -> str | None:
    """Fold new reasoning traces into the project's cognition ledger.

    Reads thinking-bearing interactions from the index since the last cognition
    rollup's covers_until (so it rides the thread fold, which populates the index),
    carries the ledger forward slice by slice, and stores a [cognition] row. ~1
    model call per increment. Returns the ledger text, or None if nothing new.
    """
    prev = None if full else store.latest_cognition(project_key)
    prior_ledger = prev["response"] if prev else ""
    after_ts = prev["metadata"].get("covers_until", "") if prev else ""

    interactions = [it for it in store.interactions_since(project_key, after_ts, limit=2000)
                    if it.get("thinking", "").strip() or it.get("assistant_text", "").strip()]
    if not interactions:
        if verbose:
            print(f"No new reasoning to fold for {project_key}.")
        return None

    slices = _slice_cognition(interactions)
    if verbose:
        print(f"cognition {project_key}: {len(interactions)} traces → {len(slices)} slice(s)")
    if dry_run:
        return None

    template = _load_cognition_template()
    ledger = prior_ledger
    for i, sl in enumerate(slices):
        prompt = _build_cognition_prompt(template, sl, ledger, i + 1, len(slices))
        resp = _call_claude(prompt)
        if resp:
            ledger = resp.strip()
    if not ledger:
        return None

    covers_until = interactions[-1]["timestamp"]
    cog_id = f"cognition-{project_key}-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"
    store.insert_exchange(
        exchange_id=cog_id, maude_id=project_key, prompt="[cognition]",
        response=ledger, created_at=datetime.now(timezone.utc).isoformat(),
        metadata={
            "file_type": "cognition", "project_key": project_key,
            "source": "transcript", "model": ROLLUP_MODEL, "covers_until": covers_until,
            "trace_count": (prev["metadata"].get("trace_count", 0) if prev else 0) + len(interactions),
        },
    )
    if verbose:
        print(f"Stored {cog_id} (covers_until {covers_until})")
    return ledger


# ---------------------------------------------------------------------------
# Fold lock + thread fold
# ---------------------------------------------------------------------------

@contextlib.contextmanager
def rollup_lock():
    """Exclusive lock so only one fold (daemon, CLI, or audit) runs at a time."""
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    fh = open(config.ROLLUP_LOCK_PATH, "w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fh, fcntl.LOCK_UN)
        finally:
            fh.close()


def fold_new_interactions(project_key: str, full: bool = False,
                          dry_run: bool = False, verbose: bool = False) -> str | None:
    """Incrementally fold a project's new transcript interactions into its rollup.

    Loads the project's current rollup as the incoming thread state, gathers only
    interactions past each transcript's cursor (usually one small slice), folds
    them, persists the updated rollup, then advances the cursors. Cost is ~1 sonnet
    call per increment regardless of total history size.

    full: ignore prior state and re-read every transcript from the start
          (drift-correcting rebuild). dry_run: gather + slice, no Claude calls.

    Returns the new rollup text, or None if there was nothing new.
    """
    if full:
        for cur in store.cursors_for_project(project_key):
            store.reset_cursor(cur["file_path"])

    interactions, cursor_updates = transcript.gather_new_interactions(project_key)
    if not interactions:
        if verbose:
            print(f"No new interactions for {project_key}.")
        return None

    prev = store.latest_rollup(project_key) if not full else None
    incoming_threads = prev["metadata"].get("thread_state", "") if prev else ""
    inactivity = prev["metadata"].get("inactivity", {}) if prev else {}
    prev_spans = prev["metadata"].get("thread_spans", {}) if prev else {}
    prev_count = prev["metadata"].get("interaction_count", 0) if prev else 0
    cwd = interactions[-1].get("cwd", "")

    slices = _slice_interactions(interactions)
    if verbose:
        print(f"{project_key}: {len(interactions)} new interactions → {len(slices)} slice(s)")
    if dry_run:
        print(f"Dry run: {len(slices)} slice(s), {len(interactions)} interactions.")
        return None

    # Index cleaned interactions for MCP search/recent (idempotent on id).
    store.insert_interactions([transcript.interaction_index_row(it) for it in interactions])

    template = _load_prompt_template()
    rollup_id = f"rollup-{project_key}-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"
    build_prompt = lambda items, incoming, num, total: _build_interaction_slice_prompt(
        template, items, incoming, num, total
    )
    incoming_threads, inactivity, slice_snapshots, _indices, thread_spans = _process_slices(
        slices, build_prompt, incoming_threads, inactivity,
        project_key, rollup_id, ts_fn=lambda it: it.get("timestamp", ""),
        prev_spans=prev_spans, verbose=verbose,
    )

    rollup_text = _assemble_rollup(incoming_threads, slice_snapshots)
    if count_tokens(rollup_text) > ROLLUP_TARGET:
        rollup_text = _compress_rollup(rollup_text)

    covers_until = interactions[-1]["timestamp"]
    covers_from = prev["metadata"].get("covers_from", interactions[0]["timestamp"]) if prev \
        else interactions[0]["timestamp"]
    metadata = {
        "file_type": "rollup",
        "project_key": project_key,
        "cwd": cwd,
        "source": "transcript",
        "model": ROLLUP_MODEL,
        "covers_from": covers_from,
        "covers_until": covers_until,
        "thread_state": incoming_threads,
        "inactivity": inactivity,
        "thread_spans": thread_spans,
        "interaction_count": prev_count + len(interactions),
    }
    store.insert_exchange(
        exchange_id=rollup_id, maude_id=project_key, prompt="[rollup]",
        response=rollup_text, created_at=datetime.now(timezone.utc).isoformat(),
        metadata=metadata,
    )

    # Advance cursors only after the rollup is durably stored.
    for u in cursor_updates:
        store.upsert_cursor(**u)

    if verbose:
        print(f"Stored {rollup_id} (covers_until {covers_until})")
    return rollup_text


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _fold_project(project_key: str, full: bool, dry_run: bool, verbose: bool,
                  cognition: bool):
    """Fold one project's thread rollup, then (optionally) its cognition ledger."""
    result = fold_new_interactions(project_key, full=full, dry_run=dry_run, verbose=verbose)
    if cognition:
        fold_cognition(project_key, full=full, dry_run=dry_run, verbose=verbose)
    return result


def main():
    parser = argparse.ArgumentParser(
        description="Incremental thread + cognition fold from claude transcripts."
    )
    parser.add_argument("--project", help="Project key (encoded-cwd) to fold")
    parser.add_argument("--all", action="store_true",
                        help="Fold every known transcript project")
    parser.add_argument("--full", action="store_true",
                        help="Rebuild from scratch (reset cursors) — drift correction")
    parser.add_argument("--no-cognition", action="store_true",
                        help="Skip the cognition (reasoning ledger) fold")
    parser.add_argument("--dry-run", action="store_true",
                        help="Slice and print stats, no LLM calls")
    parser.add_argument("--verbose", "-v", action="store_true", help="Print progress")
    parser.add_argument("--print", dest="print_output", action="store_true",
                        help="Print rollup text to stdout")
    args = parser.parse_args()

    if not (args.project or args.all):
        parser.error("one of --project or --all is required")

    cognition = not args.no_cognition
    rollup_text = None
    with rollup_lock():
        if args.all:
            projects = [transcript.project_key_for_dir(d)
                        for d in transcript.iter_project_dirs()]
            for pk in projects:
                if args.verbose:
                    print(f"\n=== {pk} ===")
                _fold_project(pk, args.full, args.dry_run, args.verbose, cognition)
        else:
            rollup_text = _fold_project(args.project, args.full, args.dry_run,
                                        args.verbose, cognition)

    if rollup_text and args.print_output:
        print("\n" + "=" * 60)
        print(rollup_text)
        print("=" * 60)


if __name__ == "__main__":
    main()
