# mithrandir

Background conversational memory for Claude Code.

`mithrandir` watches the `claude` binary's own session transcripts, folds them into
incremental **thread** and **cognition** rollups in a local SQLite store, and surfaces
that memory back to any Claude Code session two ways:

- **pull** — an MCP server (`mithrandir-memory`) exposes read-only tools
  (`memory_projects`, `memory_rollup`, `memory_recent`, `memory_search`,
  `memory_threads`, `memory_introspect`, `memory_conversation`).
- **push** — a SessionStart hook injects the current project's active-thread rollup
  plus the last few turns, so opening a session picks up mid-conversation.

A nightly drift audit re-folds recently-active projects to correct compounding
incremental-fold drift.

## Architecture

```
SOURCE (read-only)                       DERIVED (mithrandir-owned)
~/.claude/projects/<cwd>/<sess>.jsonl ─┐  $XDG_DATA_HOME/mithrandir/store/store.db
  claude's session transcripts          │   exchanges  : rollup/thread/cognition rows
  ingest only entrypoint=="cli"         ├▶  interactions: cleaned index (MCP search/recent)
  (skip "sdk-cli" = our own -p runs)    │   transcript_cursors: per-file fold progress
        │                               ┘            ▲                 │ read-only
        │ watch (mtime poll + debounce)              │                 ▼
   mithrandir-daemon ──fold one slice (~1 model call, incremental)──┐  mithrandir-mcp (stdio)
   (systemd user service)                                           │  mithrandir-hook (SessionStart)
                                                                     └▶ any Claude Code session
```

- `src/mithrandir/store/` — SQLite store: schema + read/write API (the stable contract)
- `src/mithrandir/ingest/` — producer: transcript reader, fold engine, daemon, audit, claude bridge
- `src/mithrandir/serve/` — consumer: read-only MCP server + SessionStart hook
- `src/mithrandir/config.py` — all paths + env (XDG by default; everything overridable)

## Install

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e .
mithrandir init     # install systemd units, register the MCP, print the hook snippet
```

`mithrandir init` also migrates an existing `~/.maude/store/store.db` into the new
data dir if present. Add the printed SessionStart hook block to `~/.claude/settings.json`.
For true at-boot/headless operation: `loginctl enable-linger $USER`.

## Configuration (env)

| var | default | meaning |
|---|---|---|
| `MITHRANDIR_DATA_DIR` | `~/.local/share/mithrandir` | store lives here |
| `MITHRANDIR_STORE_DIR` | `$DATA_DIR/store` | override the store dir directly |
| `MITHRANDIR_STATE_DIR` | `~/.local/state/mithrandir` | logs + fold locks |
| `MITHRANDIR_TRANSCRIPT_ROOT` | `~/.claude/projects` | transcript source tree |
| `MITHRANDIR_NO_HOOK` | unset | suppress SessionStart continuity injection |

## Commands

```bash
mithrandir status              # service + store state
mithrandir-rollup --all        # one-time backfill of existing transcript history
mithrandir-rollup --project <encoded-cwd-key> --full   # rebuild one project
mithrandir-audit               # drift-correcting re-fold of recently-active projects
mithrandir clean               # stop services + unregister MCP (keeps your data)
```

## Note on reasoning capture

The cognition ledger captures private reasoning **when it's available**. Claude Code
redacts interactive thinking blocks at the source, so pre-`showThinkingSummaries`
history has empty `thinking`; enable thinking summaries and `mithrandir-rollup --full`
to backfill once it starts flowing.
