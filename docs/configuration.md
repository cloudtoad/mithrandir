# Configuration

All paths resolve in `mithrandir/config.py` and are overridable by environment variable.
Defaults follow the XDG base-directory spec.

| var | default | meaning |
|---|---|---|
| `MITHRANDIR_DATA_DIR` | `$XDG_DATA_HOME/mithrandir` → `~/.local/share/mithrandir` | base data dir |
| `MITHRANDIR_STORE_DIR` | `$DATA_DIR/store` | the SQLite store dir (override directly) |
| `MITHRANDIR_STATE_DIR` | `$XDG_STATE_HOME/mithrandir` → `~/.local/state/mithrandir` | logs + fold locks |
| `MITHRANDIR_TRANSCRIPT_ROOT` | `~/.claude/projects` | read-only transcript source tree |
| `MITHRANDIR_NO_HOOK` | unset | suppress SessionStart continuity injection (see architecture) |
| `MITHRANDIR_ROLLUP_POLL` / `_DEBOUNCE` / `_QUIESCE` | 30 / 90 / 10 (s) | daemon timing |

`MAUDE_NO_HOOK` is still honored as a back-compat alias for `MITHRANDIR_NO_HOOK`.

## On-disk layout

```
$MITHRANDIR_DATA_DIR/store/store.db        # the derived memory (per-install user data)
$MITHRANDIR_STATE_DIR/errors.log
$MITHRANDIR_STATE_DIR/rollup.lock          # serializes daemon + CLI + audit folds
$MITHRANDIR_STATE_DIR/rollup-daemon.lock   # single-instance daemon lock
~/.config/systemd/user/mithrandir-*.{service,timer}   # rendered by `mithrandir init`
```

The store is **runtime data**, never shipped or version-controlled. A fresh install
creates an empty schema on first run; `mithrandir init` migrates an existing
`~/.maude/store/store.db` if present.

## systemd

`mithrandir init` renders the packaged unit templates with the install venv's bin dir and
installs them as **user** services (they read `~/.claude`, which is per-user). For true
at-boot / headless operation without a login session:

```bash
loginctl enable-linger "$USER"
```
