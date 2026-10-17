from __future__ import annotations

from types import SimpleNamespace


def test_memory_write_mode_defaults_to_candidate_and_respects_explicit_request():
    from agent.inline_tool_executors import _has_explicit_memory_save_intent, _memory_write_mode

    assert _has_explicit_memory_save_intent("请记住这个规则")
    assert _has_explicit_memory_save_intent("save this to memory")
    assert not _has_explicit_memory_save_intent("不要记住这句话")
    assert not _has_explicit_memory_save_intent("do not save this to memory")
    assert _memory_write_mode(SimpleNamespace(_memory_write_context="foreground",
                                              _memory_write_explicit_authorized=False)) == "candidate"
    assert _memory_write_mode(SimpleNamespace(_memory_write_context="foreground",
                                              _memory_write_explicit_authorized=True)) == "direct"
    assert _memory_write_mode(SimpleNamespace(_memory_write_context="background_review",
                                              _memory_write_explicit_authorized=True)) == "candidate"


def test_inline_memory_executor_passes_candidate_mode_and_provenance(monkeypatch):
    from agent.inline_tool_executors import InlineToolContext, _memory

    captured = {}

    def fake_memory_tool(**kwargs):
        captured.update(kwargs)
        return '{"success": true, "status": "pending"}'

    monkeypatch.setattr("tools.memory_tool.memory_tool", fake_memory_tool)
    agent = SimpleNamespace(
        _memory_write_context="foreground",
        _memory_write_explicit_authorized=False,
        _current_user_message="请记录这个事实",
        _user_turn_count=2,
        _memory_store=object(),
        _memory_manager=None,
        session_id="session-1",
        platform="cli",
        _build_memory_write_metadata=lambda **_kwargs: {
            "write_origin": "assistant_tool", "session_id": "session-1",
        },
    )
    result = _memory(agent, {"action": "add", "target": "memory", "content": "candidate fact"},
                     InlineToolContext(effective_task_id="task-1", tool_call_id="call-1"))

    assert '"pending"' in result
    assert captured["write_mode"] == "candidate"
    assert captured["provenance"]["session_id"] == "session-1"
    assert captured["provenance"]["evidence_excerpt"] == "请记录这个事实"
