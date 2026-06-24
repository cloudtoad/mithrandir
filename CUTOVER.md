# Cutover: maude-code → mithrandir

Switches the live memory system from the old in-maude-code daemon/MCP to mithrandir.
The old store at `~/.maude/store/store.db` is **copied, never moved** — it stays intact,
so rollback is always possible.

Prereqs: mithrandir at `~/projects/mithrandir`; maude-code branch `mithrandir-client` ready.

## 1. Install mithrandir + migrate the store (copy)

```bash
cd ~/projects/mithrandir
python -m venv .venv && . .venv/bin/activate
pip install -e .
mithrandir init      # copies ~/.maude/store/store.db → ~/.local/share/mithrandir/store/,
                     # installs daemon + audit units, registers mithrandir-memory MCP,
                     # prints the SessionStart hook block
```

## 2. Retire the old maude memory services

```bash
systemctl --user disable --now maude-rollup.service
systemctl --user disable --now maude-rollup-audit.timer
claude mcp remove --scope user maude-memory
```

In `~/.claude/settings.json`, replace the SessionStart hook command:
- old: `~/.maude/venv/bin/maude-session-context`
- new: `<mithrandir .venv>/bin/mithrandir-hook` (printed by `mithrandir init`)

## 3. Switch maude-code (the TUI) to the client build

```bash
cd ~/projects/maude-code
git checkout mithrandir-client
~/.maude/venv/bin/pip install -e ~/projects/mithrandir   # the TUI now reads via mithrandir
~/.maude/venv/bin/pip install -e ~/projects/maude-code
```

## 4. Verify

```bash
mithrandir status                              # daemon active, store exists
claude mcp list | grep mithrandir-memory
# open a NEW claude session in a project with memory → continuity is injected
# tail the daemon log while a fold runs → it does NOT re-ingest its own output
```

## 5. Publish

```bash
cd ~/projects/mithrandir
git add -A && git commit -m "…"      # if not already committed
gh repo create cloudtoad/mithrandir --<public|private> --source=. --remote=origin --push
```

## Rollback (old store + system untouched)

```bash
systemctl --user enable --now maude-rollup.service maude-rollup-audit.timer
claude mcp add --scope user maude-memory ~/.maude/venv/bin/maude-mcp
# restore the old SessionStart hook command in ~/.claude/settings.json
git -C ~/projects/maude-code checkout master
~/.maude/venv/bin/pip install -e ~/projects/maude-code
```
