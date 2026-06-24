"""
log.py — File-only error logging.

Writes to the state-dir error log and never to stdout/stderr, so it's safe to call
from the curses TUI, an MCP stdio server, or a SessionStart hook — all of which
treat stdout as a protocol channel that stray prints would corrupt.

(Named `log` rather than `logging` to avoid shadowing the stdlib module.)
"""

import datetime

from mithrandir.config import ERROR_LOG


def log_error(msg: str, exc: BaseException | None = None) -> None:
    """Append an error line to the state-dir log. Never raises."""
    try:
        ERROR_LOG.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
        entry = f"[{ts}] {msg}"
        if exc is not None:
            entry += f": {exc}"
        with open(ERROR_LOG, "a") as fh:
            fh.write(entry + "\n")
    except Exception:
        pass  # logging must never disrupt the caller
