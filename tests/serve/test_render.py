"""The MCP renderers are pure functions over the store — testable without the MCP
framework or a model. The SessionStart hook shares the same store reads.
"""

from mithrandir import store
from mithrandir.serve import hook, mcp_server


def _seed():
    store.insert_exchange(
        "rollup-proj-y-1", "proj-y", "[rollup]",
        "## Active Threads\n\n### Topic A\nan arc\n",
        created_at="2026-06-24T03:00:00+00:00",
        metadata={"file_type": "rollup",
                  "thread_spans": {"Topic A": ["2026-06-24T00:00:00", "2026-06-24T01:00:00"]}},
    )
    store.insert_interactions([{
        "id": "y1", "project_key": "proj-y", "session_id": "sy",
        "timestamp": "2026-06-24T00:45:00", "cwd": "/y", "ai_title": "",
        "user_text": "what's the plan", "assistant_text": "here is the plan", "thinking": "",
    }])


def test_render_projects_and_rollup():
    _seed()
    assert "proj-y" in mcp_server.render_projects()
    body = mcp_server.render_rollup("proj-y")
    assert "Active Threads" in body and "Topic A" in body
    assert "memory_conversation" in body  # drill-down span hint rendered


def test_render_recent_and_search():
    _seed()
    assert "what's the plan" in mcp_server.render_recent("proj-y", 5)
    assert "what's the plan" in mcp_server.render_search("plan", "proj-y", 10)


def test_hook_build_context():
    # build_context derives the project key from cwd the way the transcript tree does.
    cwd = "/tmp/projfoo"
    key = hook._encode_cwd(cwd)
    store.insert_exchange(
        f"rollup-{key}-1", key, "[rollup]",
        "## Active Threads\n\n### Topic Z\nthe arc\n",
        created_at="2026-06-24T04:00:00+00:00",
        metadata={"file_type": "rollup"},
    )
    block = hook.build_context(cwd)
    assert "<mithrandir-memory>" in block
    assert "Active threads" in block and "Topic Z" in block


def test_hook_suppressed_via_env():
    from mithrandir import config
    assert config.hook_suppressed({"MITHRANDIR_NO_HOOK": "1"}) is True
    assert config.hook_suppressed({"MAUDE_NO_HOOK": "1"}) is True   # back-compat
    assert config.hook_suppressed({}) is False
