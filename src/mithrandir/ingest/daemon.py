"""
rollup_daemon.py — Background worker that folds new transcript activity into rollups.

Watches the claude transcript tree (~/.claude/projects/**/*.jsonl) and, when a
project's sessions change and then go quiet, runs an incremental rollup fold for
that project. Replaces the slot freed by the removed qdrant systemd service.

Mechanism: stdlib mtime polling (no extra dependency). Each poll detects changed
files, maps them to their project, and arms a per-project debounce. A project is
folded once it has been quiet for DEBOUNCE_SECONDS and all its files are past the
QUIESCE_SECONDS write-settle gate. Correctness of "what's new" is the transcript
cursor's job (store.transcript_cursors); the daemon only decides *when* to fold.

Concurrency:
  - A single-instance lock (rollup-daemon.lock) prevents two daemons.
  - Each fold runs under rollup.rollup_lock() — the same lock the manual CLI takes
    — so a daemon fold and a `scripts/rollup` invocation never overlap.

Anti-recursion: maude's own `claude -p` sessions (the TUI and this worker) are
entrypoint "sdk-cli" and are ignored both here (won't trigger a fold) and in the
ingest reader (won't be folded).

First run: projects with no cursor yet are SEEDED to current EOF (we start watching
from now) unless --backfill is given. Use `mithrandir-rollup --all` for an explicit
one-time backfill of existing history.

Usage:
  mithrandir-daemon                 # watch + fold going forward
  mithrandir-daemon --backfill      # also fold pre-existing history on first sight
  mithrandir-daemon --once          # one scan/fold pass then exit (for testing)
  mithrandir-daemon --poll 15 --debounce 60 --quiesce 8
"""

import argparse
import fcntl
import os
import sys
import time
from pathlib import Path

from mithrandir import config, store
from mithrandir.ingest import rollup, transcript
from mithrandir.log import log_error

POLL_SECONDS = int(os.environ.get("MITHRANDIR_ROLLUP_POLL", "30"))
DEBOUNCE_SECONDS = int(os.environ.get("MITHRANDIR_ROLLUP_DEBOUNCE", "90"))
QUIESCE_SECONDS = int(os.environ.get("MITHRANDIR_ROLLUP_QUIESCE", "10"))

DAEMON_LOCK_PATH = config.DAEMON_LOCK_PATH


def _scan_files():
    """Yield (path, mtime_ns, size) for every transcript file."""
    for project_dir in transcript.iter_project_dirs():
        for path in transcript.iter_transcript_files(project_dir):
            try:
                st = path.stat()
            except OSError:
                continue
            yield path, st.st_mtime_ns, st.st_size


def _seed_project_cursors(project_key: str):
    """Record cursors at current EOF for a project's files without folding.

    Lets the daemon start watching a project "from now" instead of backfilling
    its entire history on first sight.
    """
    project_dir = transcript.project_dir_for_key(project_key)
    if not project_dir.is_dir():
        return
    for path in transcript.iter_transcript_files(project_dir):
        if transcript.session_entrypoint(path) == "sdk-cli":
            continue
        if store.get_cursor(str(path)) is not None:
            continue
        try:
            st = path.stat()
        except OSError:
            continue
        # Read session_id cheaply from the first conversational line.
        session_id = ""
        for _off, obj in transcript.parse_jsonl_lines(path):
            if obj.get("sessionId"):
                session_id = obj["sessionId"]
                break
        store.upsert_cursor(
            file_path=str(path), project_key=project_key, session_id=session_id,
            byte_offset=st.st_size, file_size=st.st_size, mtime_ns=st.st_mtime_ns,
            last_uuid="",
        )


def _project_quiesced(project_key: str, now_wall: float) -> bool:
    """True if no transcript file in the project was modified in the last QUIESCE_SECONDS."""
    project_dir = transcript.project_dir_for_key(project_key)
    cutoff = now_wall - QUIESCE_SECONDS
    for path in transcript.iter_transcript_files(project_dir):
        try:
            if path.stat().st_mtime > cutoff:
                return False
        except OSError:
            continue
    return True


def _fold_project(project_key: str, verbose: bool):
    """Fold one project under the shared rollup lock. Logs failures, never raises.

    Two axes: the thread rollup (what was discussed) then the cognition ledger
    (how the reasoning went). Cognition rides the interactions index the thread
    fold just populated.
    """
    try:
        with rollup.rollup_lock():
            rollup.fold_new_interactions(project_key, verbose=verbose)
            rollup.fold_cognition(project_key, verbose=verbose)
    except Exception as e:  # never let one project kill the daemon
        log_error(f"rollup daemon: fold failed for {project_key}", e)


def run(once: bool = False, backfill: bool = False, verbose: bool = False):
    """Main watch loop."""
    seen: dict[str, tuple[int, int]] = {}  # path -> (mtime_ns, size)
    pending: dict[str, float] = {}          # project_key -> monotonic time of last change

    # First pass: learn current state. Seed cursors to EOF for untracked projects
    # (unless backfilling) so we don't roll up all history on startup.
    seeded: set[str] = set()
    for path, mtime_ns, size in _scan_files():
        seen[str(path)] = (mtime_ns, size)
        pk = path.parent.name
        if not backfill and pk not in seeded:
            if not store.cursors_for_project(pk):
                _seed_project_cursors(pk)
            seeded.add(pk)
    if verbose:
        print(f"rollup daemon: tracking {len(seen)} files; "
              f"{'backfill' if backfill else 'watch-forward'} mode", flush=True)

    if backfill:
        # Fold everything once on startup.
        for pk in {Path(p).parent.name for p in seen}:
            if verbose:
                print(f"backfill fold: {pk}", flush=True)
            _fold_project(pk, verbose)

    while True:
        now = time.monotonic()
        now_wall = time.time()

        for path, mtime_ns, size in _scan_files():
            key = str(path)
            if seen.get(key) == (mtime_ns, size):
                continue
            seen[key] = (mtime_ns, size)
            if transcript.session_entrypoint(path) == "sdk-cli":
                continue  # maude's own runs — ignore
            pending[path.parent.name] = now

        ready = [pk for pk, t in pending.items() if now - t >= DEBOUNCE_SECONDS]
        for pk in ready:
            if not _project_quiesced(pk, now_wall):
                pending[pk] = now  # still being written — re-arm
                continue
            del pending[pk]
            if verbose:
                print(f"fold: {pk}", flush=True)
            _fold_project(pk, verbose)

        if once:
            # In --once mode, drain anything still pending immediately.
            for pk in list(pending):
                del pending[pk]
                _fold_project(pk, verbose)
            return

        time.sleep(POLL_SECONDS)


def main():
    parser = argparse.ArgumentParser(description="mithrandir background rollup worker")
    parser.add_argument("--once", action="store_true",
                        help="One scan/fold pass then exit (testing)")
    parser.add_argument("--backfill", action="store_true",
                        help="Fold pre-existing history on first sight (else watch forward)")
    parser.add_argument("--poll", type=int, help="Poll interval seconds")
    parser.add_argument("--debounce", type=int, help="Debounce seconds")
    parser.add_argument("--quiesce", type=int, help="Write-settle seconds")
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args()

    global POLL_SECONDS, DEBOUNCE_SECONDS, QUIESCE_SECONDS
    if args.poll:
        POLL_SECONDS = args.poll
    if args.debounce:
        DEBOUNCE_SECONDS = args.debounce
    if args.quiesce:
        QUIESCE_SECONDS = args.quiesce

    # Single-instance lock (held for the process lifetime).
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    lock_fh = open(DAEMON_LOCK_PATH, "w")
    try:
        fcntl.flock(lock_fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("rollup daemon already running; exiting.", file=sys.stderr)
        return 1

    try:
        run(once=args.once, backfill=args.backfill, verbose=args.verbose)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            fcntl.flock(lock_fh, fcntl.LOCK_UN)
        finally:
            lock_fh.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
