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
