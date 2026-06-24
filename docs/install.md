# Install

## Requirements

- Python ≥ 3.12
- The `claude` CLI on `PATH` (mithrandir runs `claude -p` to fold; pip can't express this).

## Install

```bash
git clone https://github.com/cloudtoad/mithrandir
cd mithrandir
python -m venv .venv && . .venv/bin/activate
pip install -e .
mithrandir init
```

`mithrandir init`:
- migrates an existing `~/.maude/store/store.db` into the data dir (copy — original kept),
- installs + enables the `mithrandir-daemon` service and the `mithrandir-audit` nightly timer,
- registers the read-only MCP server as `mithrandir-memory`,
- prints a SessionStart hook block to add to `~/.claude/settings.json`.

Add the printed hook block, then open a new Claude Code session in a project that has
memory — the hook injects continuity at startup. The MCP tools (`memory_projects`,
`memory_rollup`, `memory_recent`, `memory_search`, `memory_threads`, `memory_introspect`,
`memory_conversation`) are available in any session.

## First-time backfill

The daemon watches *forward* by default (it seeds cursors to EOF on first sight). To fold
your existing transcript history once:

```bash
mithrandir-rollup --all        # many model calls; do it once
```

## Verify

```bash
mithrandir status
systemctl --user is-active mithrandir-daemon mithrandir-audit.timer
claude mcp list | grep mithrandir-memory
```

## Uninstall

```bash
mithrandir clean   # stop/disable services, unregister MCP; your store + state are kept
```

Then remove the SessionStart hook from `~/.claude/settings.json`.
