"""The store read contract — the surface the MCP server and SessionStart hook
depend on. If any of these 8 reads breaks, consumers silently return nothing.
"""

import sqlite3

from mithrandir import config, store


def _seed():
    store.insert_exchange(
        "rollup-proj-x-1", "proj-x", "[rollup]",
        "## Active Threads\n\n### T1\nbody",
        created_at="2026-06-24T02:00:00+00:00",
        metadata={"file_type": "rollup",
                  "thread_spans": {"T1": ["2026-06-24T00:00:00", "2026-06-24T01:00:00"]}},
    )
    store.insert_exchange(
        "cognition-proj-x-1", "proj-x", "[cognition]",
        "## Open Concerns\n- revalidate c1",
        created_at="2026-06-24T02:01:00+00:00",
        metadata={"file_type": "cognition"},
    )
    store.insert_exchange(
        "thread-closed-t0-abcd1234", "proj-x", "[thread-closed]",
        "## T0\n\nclosed thread",
        created_at="2026-06-24T02:02:00+00:00",
        metadata={"file_type": "thread_closed", "thread_label": "T0"},
    )
    store.insert_interactions([{
        "id": "i1", "project_key": "proj-x", "session_id": "s1",
        "timestamp": "2026-06-24T00:30:00", "cwd": "/x", "ai_title": "title",
        "user_text": "hello world", "assistant_text": "hi there", "thinking": "",
    }])


def test_schema_user_version():
    store.insert_exchange("v-probe", "proj-v", "[rollup]", "x")
    v = sqlite3.connect(str(config.DB_PATH)).execute("PRAGMA user_version").fetchone()[0]
    assert v == 1


def test_consumer_read_contract():
    _seed()
    # 1. list_projects
    assert "proj-x" in store.list_projects()
    # 2. project_stats (+ has_rollup flag)
    stats = {d["project_key"]: d for d in store.project_stats()}
    assert stats["proj-x"]["has_rollup"] is True
    assert stats["proj-x"]["interactions"] >= 1
    # 3. latest_rollup
    assert store.latest_rollup("proj-x")["response"].startswith("## Active Threads")
    # 4. latest_cognition
    assert store.latest_cognition("proj-x")["response"].startswith("## Open Concerns")
    # 5. recent_interactions
    assert store.recent_interactions("proj-x", 5)[0]["user_text"] == "hello world"
    # 6. search_interactions
    assert store.search_interactions("hello", "proj-x")[0]["id"] == "i1"
    # 7. interactions_between (drill-down span)
    got = store.interactions_between("proj-x", "2026-06-24T00:00:00", "2026-06-24T01:00:00")
    assert got and got[0]["id"] == "i1"
    # 8. list_threads
    closed = store.list_threads("proj-x", "closed")
    assert closed and closed[0]["metadata"]["thread_label"] == "T0"
