"""
audit.py — Drift-correcting full re-fold of recently-active projects.

Incremental folds carry thread + cognition state forward slice by slice; small
errors can compound. The audit does a `--full` re-fold (reset cursors, rebuild from
scratch) of every project whose transcripts changed within the last N days —
dormant projects are already stable and don't need re-auditing. It takes the shared
rollup lock, so it serializes with the live daemon (no races).

Wired to mithrandir-audit.timer (~04:00 daily). Run manually with `mithrandir-audit`.
"""

import argparse
import time

from mithrandir.ingest import rollup, transcript

DEFAULT_DAYS = 2


def recently_active_projects(days: int) -> list[str]:
    """Project keys whose transcripts changed within `days` — i.e. where the
    incremental fold has advanced and drift could have accrued."""
    cutoff = time.time() - days * 86400
    out = []
    for d in transcript.iter_project_dirs():
        for f in transcript.iter_transcript_files(d):
            try:
                if f.stat().st_mtime >= cutoff:
                    out.append(transcript.project_key_for_dir(d))
                    break
            except OSError:
                continue
    return out


def run_audit(days: int = DEFAULT_DAYS, no_cognition: bool = False,
              dry_run: bool = False, verbose: bool = False) -> None:
    """Full re-fold of recently-active projects under the shared rollup lock."""
    with rollup.rollup_lock():
        active = recently_active_projects(days)
        if verbose:
            print(f"Audit: {len(active)} project(s) active in last {days}d "
                  f"→ full re-fold (drift correction)")
        for pk in active:
            if verbose:
                print(f"\n=== audit {pk} ===")
            rollup.fold_new_interactions(pk, full=True, dry_run=dry_run, verbose=verbose)
            if not no_cognition:
                rollup.fold_cognition(pk, full=True, dry_run=dry_run, verbose=verbose)


def main():
    parser = argparse.ArgumentParser(
        description="Drift audit: full re-fold of recently-active projects.")
    parser.add_argument("--audit-days", type=int, default=DEFAULT_DAYS,
                        help=f"Re-fold projects active within N days (default {DEFAULT_DAYS})")
    parser.add_argument("--no-cognition", action="store_true",
                        help="Skip the cognition (reasoning ledger) fold")
    parser.add_argument("--dry-run", action="store_true", help="No LLM calls")
    parser.add_argument("--verbose", "-v", action="store_true")
    args = parser.parse_args()
    run_audit(days=args.audit_days, no_cognition=args.no_cognition,
              dry_run=args.dry_run, verbose=args.verbose)


if __name__ == "__main__":
    main()
