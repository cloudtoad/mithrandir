# Architecture

## Data flow

```
SOURCE (read-only)                         DERIVED (mithrandir-owned)
~/.claude/projects/<cwd>/<sess>.jsonl ─┐    $MITHRANDIR_STORE_DIR/store.db
  claude's per-session transcripts      │     exchanges          rollup/thread/cognition rows
        │                               ├──▶  interactions       cleaned index (MCP search/recent)
        │ watch (mtime poll + debounce) │     transcript_cursors per-file fold progress
        ▼                               ┘            ▲                       │ read-only
   ingest/daemon.py ── fold one slice (~1 model call) ──────────────────────┤
   (systemd user service)                                                    ▼
                                                          serve/mcp_server.py (stdio MCP)
                                                          serve/hook.py (SessionStart)
                                                                    → any Claude Code session
```

## Layers (the producer / store / consumer seam)

- **store/** — the SQLite store and its schema. `schema.py` is the **stable contract**
  (versioned via `PRAGMA user_version`); `reads.py` is what consumers depend on,
  `writes.py` is producer-only. Nothing above the store calls a model or reads a transcript.
- **ingest/** (producer) — `transcript.py` reads the JSONL tree into cleaned interactions;
  `rollup.py` folds them into thread + cognition summaries; `daemon.py` watches and triggers;
  `audit.py` does the nightly drift re-fold; `claude.py` is the `claude -p` bridge.
- **serve/** (consumer) — `mcp_server.py` (pull) and `hook.py` (push) import **only** `store`.

## The ingestion / recursion contract (stable — don't break this)

mithrandir reads the same transcript tree it indirectly causes to grow (its folds run
`claude -p`, which writes transcripts). Two independent guards prevent it from ingesting
its own output:

1. **PRIMARY — entrypoint filter.** Only sessions with `entrypoint == "cli"` (genuine
   interactive sessions) are ingested. `claude -p` runs — the fold worker and any SDK
   client — are `entrypoint == "sdk-cli"` and are skipped in `transcript.gather_new_interactions`
   and in `daemon` change detection. This guard needs no cooperation from any client.

2. **SECONDARY — wrapper drop.** Any user turn still carrying an injected wrapper
   (`<runtime>`, `<thread-rollup>`, `<mithrandir-memory>`, …) is dropped even on a `cli`
   session (`transcript._WRAPPER_TAGS` / `_looks_like_maude_turn`).

`MITHRANDIR_NO_HOOK` is **not** part of this guard — it only suppresses the SessionStart
hook's *injection* (so a client that injects its own continuity, or our own folds, don't
double-inject). Ingestion safety does not depend on it.

## Incremental fold

Each fold loads the project's current `thread_state` / cognition ledger, gathers only
interactions past each transcript's byte-offset cursor (usually one slice), folds with ~1
model call, persists the updated summary, then advances the cursors. `--full` (and the
nightly audit) reset cursors and rebuild from scratch to correct compounding drift. A
single `rollup.lock` (flock in the state dir) serializes the daemon, the manual CLI, and
the audit so no two folds overlap.
