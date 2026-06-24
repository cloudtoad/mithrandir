"""
cli.py — the `mithrandir` umbrella command.

Subcommands:
  init      install systemd user units, register the MCP, print the SessionStart
            hook snippet, and migrate an existing ~/.maude store if present
  clean     stop/disable the units and unregister the MCP (leaves your data alone)
  status    show service + store state
  daemon | mcp | hook | rollup | audit
            delegate to the matching component (same as the mithrandir-* scripts)

`init`/`clean` replace what used to be the maude scripts/build + scripts/clean.
"""

import argparse
import json
import shutil
import subprocess
import sys
from importlib.resources import files
from pathlib import Path

from mithrandir import config

SYSTEMD_USER_DIR = Path.home() / ".config" / "systemd" / "user"
MCP_NAME = "mithrandir-memory"
UNIT_FILES = ["mithrandir-daemon.service", "mithrandir-audit.service",
              "mithrandir-audit.timer"]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _bindir() -> Path:
    """Directory holding the installed console scripts (the active venv's bin)."""
    found = shutil.which("mithrandir-daemon")
    return Path(found).parent if found else Path(sys.executable).parent


def _systemctl(*args) -> int:
    return subprocess.call(["systemctl", "--user", *args])


def _is_active(unit: str) -> str:
    out = subprocess.run(["systemctl", "--user", "is-active", unit],
                         capture_output=True, text=True)
    return out.stdout.strip() or "unknown"


def _render_units(bindir: Path) -> None:
    SYSTEMD_USER_DIR.mkdir(parents=True, exist_ok=True)
    src = files("mithrandir.data.systemd")
    for name in UNIT_FILES:
        text = (src / name).read_text().replace("@BINDIR@", str(bindir))
        (SYSTEMD_USER_DIR / name).write_text(text)


def _hook_snippet(bindir: Path) -> str:
    return json.dumps({
        "hooks": {
            "SessionStart": [
                {"hooks": [{
                    "type": "command",
                    "command": str(bindir / "mithrandir-hook"),
                    "timeout": 10,
                    "statusMessage": "Loading mithrandir memory…",
                }]}
            ]
        }
    }, indent=2)


# ---------------------------------------------------------------------------
# Subcommands
# ---------------------------------------------------------------------------

def cmd_init(args) -> int:
    bindir = _bindir()
    print(f"==> mithrandir init  (bindir: {bindir})")

    if not shutil.which("claude"):
        print("    WARNING: `claude` not on PATH — the fold worker can't run claude -p.")

    # Migrate a legacy ~/.maude store if present and the new store is absent.
    legacy = Path.home() / ".maude" / "store" / "store.db"
    if legacy.exists() and not config.DB_PATH.exists():
        config.STORE_DIR.mkdir(parents=True, exist_ok=True)
        shutil.copy2(legacy, config.DB_PATH)
        print(f"    migrated store: {legacy} → {config.DB_PATH}")

    _render_units(bindir)
    _systemctl("daemon-reload")
    _systemctl("enable", "--now", "mithrandir-daemon.service")
    _systemctl("enable", "--now", "mithrandir-audit.timer")
    print(f"    daemon: {_is_active('mithrandir-daemon.service')} | "
          f"audit timer: {_is_active('mithrandir-audit.timer')}")

    if shutil.which("claude"):
        rc = subprocess.call(
            ["claude", "mcp", "add", "--scope", "user", MCP_NAME,
             str(bindir / "mithrandir-mcp")],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        print(f"    MCP '{MCP_NAME}': "
              f"{'registered' if rc == 0 else 'already registered (or skipped)'}")
    else:
        print(f"    register MCP manually: claude mcp add --scope user "
              f"{MCP_NAME} {bindir / 'mithrandir-mcp'}")

    print("\n    Add this SessionStart hook to ~/.claude/settings.json:\n")
    print(_hook_snippet(bindir))
    return 0


def cmd_clean(args) -> int:
    print("==> mithrandir clean  (your store + state dirs are left untouched)")
    _systemctl("disable", "--now", "mithrandir-daemon.service")
    _systemctl("disable", "--now", "mithrandir-audit.timer")
    for name in UNIT_FILES:
        (SYSTEMD_USER_DIR / name).unlink(missing_ok=True)
    _systemctl("daemon-reload")
    if shutil.which("claude"):
        subprocess.call(["claude", "mcp", "remove", "--scope", "user", MCP_NAME],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print("    units removed, MCP unregistered.")
    print("    Remove the SessionStart hook from ~/.claude/settings.json manually.")
    return 0


def cmd_status(args) -> int:
    print(f"store:  {config.DB_PATH}  "
          f"({'exists' if config.DB_PATH.exists() else 'absent'})")
    print(f"state:  {config.STATE_DIR}")
    print(f"source: {config.TRANSCRIPT_ROOT}")
    print(f"daemon: {_is_active('mithrandir-daemon.service')}")
    print(f"audit:  {_is_active('mithrandir-audit.timer')}")
    return 0


_DELEGATES = {
    "daemon": "mithrandir.ingest.daemon",
    "mcp": "mithrandir.serve.mcp_server",
    "hook": "mithrandir.serve.hook",
    "rollup": "mithrandir.ingest.rollup",
    "audit": "mithrandir.ingest.audit",
}


def main():
    # Delegate `mithrandir <component> ...` straight to that component's main().
    if len(sys.argv) > 1 and sys.argv[1] in _DELEGATES:
        import importlib
        mod = importlib.import_module(_DELEGATES[sys.argv[1]])
        sys.argv = [f"mithrandir-{sys.argv[1]}", *sys.argv[2:]]
        return mod.main()

    parser = argparse.ArgumentParser(
        prog="mithrandir", description="Background memory for Claude Code.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="install services, register MCP, print hook snippet")
    sub.add_parser("clean", help="stop/remove services + MCP (keeps your data)")
    sub.add_parser("status", help="show service + store state")
    for name in _DELEGATES:
        sub.add_parser(name, help=f"run mithrandir-{name}")
    args = parser.parse_args()

    return {"init": cmd_init, "clean": cmd_clean, "status": cmd_status}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
