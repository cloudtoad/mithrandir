"""
store — SQLite store for mithrandir's derived memory.

The schema (schema.py) is the product's stable contract. This package exposes a
flat function API so call sites use ``store.latest_rollup(...)`` etc. regardless of
whether a function reads or writes:

  reads  — exchanges, cursors, interactions index, project/thread discovery
  writes — exchange / interaction / cursor mutations (producer-only)

Schema and connection lifecycle live in schema.py / connection.py.
"""

from mithrandir.store.reads import (
    all_exchanges,
    all_exchanges_for,
    all_ids,
    count,
    cursors_for_project,
    get_cursor,
    get_exchange,
    interactions_between,
    interactions_since,
    latest_cognition,
    latest_rollup,
    list_projects,
    list_threads,
    project_stats,
    recent,
    recent_interactions,
    search,
    search_interactions,
)
from mithrandir.store.writes import (
    insert_exchange,
    insert_interactions,
    reset_cursor,
    update_metadata,
    upsert_cursor,
)

__all__ = [
    # reads
    "all_exchanges", "all_exchanges_for", "all_ids", "count", "cursors_for_project",
    "get_cursor", "get_exchange", "interactions_between", "interactions_since",
    "latest_cognition", "latest_rollup", "list_projects", "list_threads",
    "project_stats", "recent", "recent_interactions", "search", "search_interactions",
    # writes
    "insert_exchange", "insert_interactions", "reset_cursor", "update_metadata",
    "upsert_cursor",
]
