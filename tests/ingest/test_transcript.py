"""Transcript parsing: a user turn opens an interaction, assistant text accumulates,
tool blocks collapse, and a maude-injected <runtime> turn is dropped (recursion guard).
"""

import json

from mithrandir.ingest import transcript


def _write(path, lines):
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n")


def test_iter_interactions_basic(tmp_path):
    f = tmp_path / "sess.jsonl"
    _write(f, [
        {"type": "user", "uuid": "u1", "sessionId": "s1",
         "timestamp": "2026-06-24T00:00:00", "cwd": "/x",
         "message": {"role": "user", "content": "hello"}},
        {"type": "assistant", "uuid": "a1",
         "message": {"role": "assistant", "content": [{"type": "text", "text": "hi there"}]}},
    ])
    out = list(transcript.iter_interactions(f, 0, "proj"))
    assert len(out) == 1
    it, end_offset = out[0]
    assert it["user_text"] == "hello"
    assert "hi there" in it["assistant_text"]
    assert end_offset > 0


def test_runtime_wrapped_turn_dropped(tmp_path):
    f = tmp_path / "sess.jsonl"
    _write(f, [
        {"type": "user", "uuid": "u1", "sessionId": "s1",
         "timestamp": "2026-06-24T00:00:00",
         "message": {"role": "user", "content": "<runtime>injected</runtime>\nreal text"}},
        {"type": "assistant", "uuid": "a1",
         "message": {"role": "assistant", "content": [{"type": "text", "text": "resp"}]}},
    ])
    # A turn carrying a <runtime> wrapper is the client's own — dropped entirely.
    assert list(transcript.iter_interactions(f, 0, "proj")) == []


def test_tool_blocks_collapse(tmp_path):
    f = tmp_path / "sess.jsonl"
    _write(f, [
        {"type": "user", "uuid": "u1", "sessionId": "s1",
         "timestamp": "2026-06-24T00:00:00",
         "message": {"role": "user", "content": "do it"}},
        {"type": "assistant", "uuid": "a1",
         "message": {"role": "assistant", "content": [
             {"type": "tool_use", "name": "Bash", "input": {}},
             {"type": "tool_use", "name": "Read", "input": {}},
             {"type": "text", "text": "done"}]}},
    ])
    it, _ = list(transcript.iter_interactions(f, 0, "proj"))[0]
    assert "2 tool calls" in it["assistant_text"]
    assert "done" in it["assistant_text"]
