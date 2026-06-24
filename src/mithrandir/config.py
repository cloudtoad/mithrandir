"""
config.py — Filesystem paths and environment configuration for mithrandir.

Single source of truth for where the derived store, runtime locks, and logs live,
and for the read-only transcript source tree. Every location is overridable by
environment variable, so the daemon, MCP server, and hook can be pointed at an
arbitrary store / transcript tree (tests, a non-default install, someone else's
machine). This is what makes the product installable beyond its origin box.

Defaults follow the XDG base-directory spec:
  data   (the SQLite store)      $XDG_DATA_HOME/mithrandir    (~/.local/share/mithrandir)
  state  (logs + flock files)    $XDG_STATE_HOME/mithrandir   (~/.local/state/mithrandir)
  source (claude transcripts RO) ~/.claude/projects
"""

import os
from pathlib import Path


def _env_path(name: str, default: Path) -> Path:
    val = os.environ.get(name)
    return Path(val).expanduser() if val else default


_XDG_DATA = _env_path("XDG_DATA_HOME", Path.home() / ".local" / "share")
_XDG_STATE = _env_path("XDG_STATE_HOME", Path.home() / ".local" / "state")

# Derived memory (the SQLite store) -----------------------------------------
DATA_DIR = _env_path("MITHRANDIR_DATA_DIR", _XDG_DATA / "mithrandir")
STORE_DIR = _env_path("MITHRANDIR_STORE_DIR", DATA_DIR / "store")
DB_PATH = STORE_DIR / "store.db"

# Runtime state (logs + single-instance / fold locks) -----------------------
STATE_DIR = _env_path("MITHRANDIR_STATE_DIR", _XDG_STATE / "mithrandir")
ERROR_LOG = STATE_DIR / "errors.log"
ROLLUP_LOCK_PATH = STATE_DIR / "rollup.lock"
DAEMON_LOCK_PATH = STATE_DIR / "rollup-daemon.lock"

# Read-only source: the claude binary's per-session transcript tree ---------
TRANSCRIPT_ROOT = _env_path(
    "MITHRANDIR_TRANSCRIPT_ROOT", Path.home() / ".claude" / "projects"
)

# Continuity-injection suppression -----------------------------------------
# The SessionStart hook injects continuity unless this var is set. Clients that
# inject their own continuity (e.g. maude's TUI) and our own `claude -p` folds set
# it to avoid double-injection.
#
# IMPORTANT: this is ONLY the injection courtesy switch. The recursion guard that
# stops the daemon from folding its own model output is the entrypoint=="sdk-cli"
# transcript filter (see ingest/transcript.py) — that guard is primary and works
# even if no client ever sets this var.
NO_HOOK_ENV = "MITHRANDIR_NO_HOOK"
NO_HOOK_ENV_LEGACY = "MAUDE_NO_HOOK"  # accepted for back-compat with maude clients


def hook_suppressed(environ=None) -> bool:
    """True if SessionStart continuity injection is suppressed via env."""
    e = os.environ if environ is None else environ
    return bool(e.get(NO_HOOK_ENV) or e.get(NO_HOOK_ENV_LEGACY))
