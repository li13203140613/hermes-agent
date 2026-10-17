from __future__ import annotations

import argparse


def test_memory_parser_registers_candidates_subcommand():
    from hermes_cli.subcommands.memory import build_memory_parser

    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command")
    build_memory_parser(subparsers, cmd_memory=lambda _args: None)

    args = parser.parse_args(["memory", "candidates", "list", "--status", "pending"])

    assert args.memory_command == "candidates"
    assert args.candidate_command == "list"
    assert args.status == "pending"


def test_approve_candidate_applies_memory_and_closes_event(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from hermes_cli.memory_candidates import dispatch_candidate_command
    from tools.memory_candidates import CandidateStore

    candidate = CandidateStore(tmp_path / "memories" / "candidates").create(
        target="memory",
        action="add",
        proposed_content="Release canary memory entry.",
        source={"obsidian_source_ref": "source.md"},
        reason="test candidate",
        confidence="high",
        created_by="test",
    )
    args = argparse.Namespace(
        candidate_command="approve",
        candidate_id=candidate["id"],
        reason="human approval",
        yes=True,
    )

    assert dispatch_candidate_command(args) == 0
    assert "Release canary memory entry." in (tmp_path / "memories" / "MEMORY.md").read_text()
    assert CandidateStore(tmp_path / "memories" / "candidates").get(candidate["id"])["status"] == "applied"
    assert "applied" in capsys.readouterr().out


def test_reject_candidate_closes_without_touching_memory(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from hermes_cli.memory_candidates import dispatch_candidate_command
    from tools.memory_candidates import CandidateStore

    memory = tmp_path / "memories" / "MEMORY.md"
    memory.parent.mkdir(parents=True)
    memory.write_text("BASELINE\n", encoding="utf-8")
    candidate = CandidateStore(tmp_path / "memories" / "candidates").create(
        target="memory",
        action="add",
        proposed_content="MUST NOT BE WRITTEN",
        source={"obsidian_source_ref": "source.md"},
        reason="test reject",
        confidence="low",
        created_by="test",
    )
    args = argparse.Namespace(
        candidate_command="reject",
        candidate_id=candidate["id"],
        reason="insufficient evidence",
        yes=True,
    )

    assert dispatch_candidate_command(args) == 0
    assert memory.read_text(encoding="utf-8") == "BASELINE\n"
    assert CandidateStore(tmp_path / "memories" / "candidates").get(candidate["id"])["status"] == "rejected"
    assert "rejected" in capsys.readouterr().out


def test_replace_candidate_is_pinned_to_reviewed_entry(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from hermes_cli.memory_candidates import dispatch_candidate_command
    from tools.memory_candidates import CandidateStore

    memory = tmp_path / "memories" / "MEMORY.md"
    memory.parent.mkdir(parents=True)
    memory.write_text("Reviewed entry\n\n§\n\nA stable entry\n", encoding="utf-8")
    candidate = CandidateStore(tmp_path / "memories" / "candidates").create(
        target="memory",
        action="replace",
        proposed_content="Updated reviewed entry",
        match_text="Reviewed entry",
        source={"obsidian_source_ref": "source.md"},
        reason="test stale protection",
        confidence="high",
        created_by="test",
    )
    memory.write_text("Changed entry\n\n§\n\nA newer Reviewed entry exists\n", encoding="utf-8")
    args = argparse.Namespace(
        candidate_command="approve",
        candidate_id=candidate["id"],
        reason="human approval",
        yes=True,
    )

    assert dispatch_candidate_command(args) == 1
    assert memory.read_text(encoding="utf-8") == "Changed entry\n\n§\n\nA newer Reviewed entry exists\n"
    assert CandidateStore(tmp_path / "memories" / "candidates").get(candidate["id"])["status"] == "approved"
    assert "entry changed since it was staged" in capsys.readouterr().out.lower()


def test_approved_candidate_can_be_recovered_after_interrupted_apply(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from hermes_cli.memory_candidates import dispatch_candidate_command
    from tools.memory_candidates import CandidateStore

    memory = tmp_path / "memories" / "MEMORY.md"
    memory.parent.mkdir(parents=True)
    memory.write_text("Reviewed entry\n", encoding="utf-8")
    store = CandidateStore(tmp_path / "memories" / "candidates")
    candidate = store.create(
        target="memory",
        action="replace",
        proposed_content="Updated reviewed entry",
        match_text="Reviewed entry",
        source={"obsidian_source_ref": "source.md"},
        reason="test recovery",
        confidence="high",
        created_by="test",
    )
    assert store.transition(candidate["id"], "approved", reason="interrupted")['success']

    args = argparse.Namespace(
        candidate_command="approve",
        candidate_id=candidate["id"],
        reason="resume apply",
        yes=True,
    )
    assert dispatch_candidate_command(args) == 0
    assert "Updated reviewed entry" in memory.read_text(encoding="utf-8")
    assert store.get(candidate["id"])["status"] == "applied"
    assert "applied" in capsys.readouterr().out


def test_automatic_memory_write_stages_candidate_without_mutating_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from tools.memory_candidates import CandidateStore
    from tools.memory_tool import MemoryStore, memory_tool

    store = MemoryStore(candidate_store=CandidateStore(tmp_path / "memories" / "candidates"))
    store.load_from_disk()
    result = memory_tool(
        action="add", target="memory", content="automatic proposal",
        store=store, write_mode="candidate",
        provenance={"session_id": "s-auto", "turn": 3, "evidence_excerpt": "observed fact"},
    )
    payload = __import__("json").loads(result)
    assert payload["success"] is True
    assert payload["status"] == "pending"
    assert not (tmp_path / "memories" / "MEMORY.md").exists()
    candidate = CandidateStore(tmp_path / "memories" / "candidates").get(payload["candidate_id"])
    assert candidate["status"] == "pending"
    assert candidate["source"]["session_id"] == "s-auto"


def test_batch_candidate_applies_atomically_and_conflicts_as_one(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from hermes_cli.memory_candidates import dispatch_candidate_command
    from tools.memory_candidates import CandidateStore
    from tools.memory_tool import ENTRY_DELIMITER, MemoryStore, memory_tool

    memory = tmp_path / "memories" / "MEMORY.md"
    memory.parent.mkdir(parents=True)
    memory.write_text(ENTRY_DELIMITER.join(["old entry", "keep entry"]), encoding="utf-8")
    store = MemoryStore(candidate_store=CandidateStore(tmp_path / "memories" / "candidates"))
    store.load_from_disk()
    result = __import__("json").loads(memory_tool(
        operations=[
            {"action": "replace", "old_text": "old entry", "content": "new entry"},
            {"action": "add", "content": "added entry"},
        ],
        target="memory", store=store, write_mode="candidate",
        provenance={"session_id": "s-batch", "turn": 4},
    ))
    assert result["success"] is True and result["action"] == "batch"
    candidate_id = result["candidate_id"]
    # Any source drift conflicts the whole candidate; neither operation lands.
    memory.write_text(ENTRY_DELIMITER.join(["changed entry", "keep entry"]), encoding="utf-8")
    args = argparse.Namespace(candidate_command="approve", candidate_id=candidate_id,
                              reason="review batch", yes=True)
    assert dispatch_candidate_command(args) == 1
    assert memory.read_text(encoding="utf-8") == ENTRY_DELIMITER.join(["changed entry", "keep entry"])
    assert CandidateStore(tmp_path / "memories" / "candidates").get(candidate_id)["status"] == "conflict"
    assert "conflict" in capsys.readouterr().out.lower()


def test_batch_candidate_approval_commits_all_operations(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from hermes_cli.memory_candidates import dispatch_candidate_command
    from tools.memory_candidates import CandidateStore
    from tools.memory_tool import ENTRY_DELIMITER, MemoryStore, memory_tool

    memory = tmp_path / "memories" / "MEMORY.md"
    memory.parent.mkdir(parents=True)
    memory.write_text(ENTRY_DELIMITER.join(["old entry", "keep entry"]), encoding="utf-8")
    store = MemoryStore(candidate_store=CandidateStore(tmp_path / "memories" / "candidates"))
    store.load_from_disk()
    result = __import__("json").loads(memory_tool(
        operations=[
            {"action": "replace", "old_text": "old entry", "content": "new entry"},
            {"action": "add", "content": "added entry"},
        ],
        target="memory", store=store, write_mode="candidate",
        provenance={"session_id": "s-batch-apply", "turn": 5},
    ))
    args = argparse.Namespace(candidate_command="approve", candidate_id=result["candidate_id"],
                              reason="review batch", yes=True)
    assert dispatch_candidate_command(args) == 0
    assert memory.read_text(encoding="utf-8") == ENTRY_DELIMITER.join(
        ["new entry", "keep entry", "added entry"]
    )
    assert "applied" in capsys.readouterr().out


def test_inline_agent_auto_memory_write_uses_candidate_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from agent.inline_tool_executors import InlineToolContext, _memory
    from tools.memory_candidates import CandidateStore
    from tools.memory_tool import MemoryStore

    class Agent:
        _memory_write_context = "foreground"
        _memory_write_explicit_authorized = False
        _memory_write_origin = "assistant_tool"
        _current_user_message = "这次任务观察到一个事实"
        _user_turn_count = 1
        session_id = "s-inline"
        platform = "cli"
        _memory_manager = None
        _memory_store = MemoryStore(candidate_store=CandidateStore(tmp_path / "memories" / "candidates"))

    Agent._memory_store.load_from_disk()
    result = __import__("json").loads(_memory(
        Agent(), {"action": "add", "target": "memory", "content": "inline proposal"},
        InlineToolContext(effective_task_id="task-1", tool_call_id="call-1"),
    ))
    assert result["status"] == "pending"
    assert not (tmp_path / "memories" / "MEMORY.md").exists()


def test_inline_agent_explicit_memory_request_uses_direct_mode(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    from agent.inline_tool_executors import InlineToolContext, _memory
    from tools.memory_candidates import CandidateStore
    from tools.memory_tool import MemoryStore

    class Agent:
        _memory_write_context = "foreground"
        _memory_write_explicit_authorized = True
        _memory_write_origin = "assistant_tool"
        _current_user_message = "请记住：我偏好简洁中文"
        _user_turn_count = 1
        session_id = "s-inline-direct"
        platform = "cli"
        _memory_manager = None
        _memory_store = MemoryStore(candidate_store=CandidateStore(tmp_path / "memories" / "candidates"))

    Agent._memory_store.load_from_disk()
    result = __import__("json").loads(_memory(
        Agent(), {"action": "add", "target": "memory", "content": "prefers concise Chinese"},
        InlineToolContext(effective_task_id="task-2", tool_call_id="call-2"),
    ))
    assert result["success"] is True
    assert "prefers concise Chinese" in (tmp_path / "memories" / "MEMORY.md").read_text(encoding="utf-8")
