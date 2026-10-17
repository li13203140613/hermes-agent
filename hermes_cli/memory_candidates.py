"""Review built-in Hermes memory candidates from the active profile."""

from __future__ import annotations

import argparse

from tools.memory_candidates import CandidateStore
from tools.memory_tool import MemoryStore, get_memory_dir


def register_candidate_parser(memory_subparsers) -> argparse.ArgumentParser:
    candidate_parser = memory_subparsers.add_parser(
        "candidates", help="Review pending long-term memory candidates"
    )
    candidate_sub = candidate_parser.add_subparsers(
        dest="candidate_command", required=True
    )
    candidate_list = candidate_sub.add_parser("list", help="List candidates")
    candidate_list.add_argument(
        "--status",
        choices=["pending", "approved", "applied", "rejected", "superseded", "conflict"],
    )
    candidate_list.add_argument("--target", choices=["memory", "user"])
    candidate_list.add_argument("--limit", type=int, default=50)
    candidate_show = candidate_sub.add_parser("show", help="Show one candidate")
    candidate_show.add_argument("candidate_id")
    for name, help_text in (
        ("approve", "Approve one candidate"),
        ("reject", "Reject one candidate"),
        ("supersede", "Supersede one candidate"),
    ):
        action = candidate_sub.add_parser(name, help=help_text)
        action.add_argument("candidate_id")
        action.add_argument("--reason", required=True)
        action.add_argument("--yes", action="store_true")
    return candidate_parser


def _confirm(args: argparse.Namespace, prompt: str) -> bool:
    if getattr(args, "yes", False):
        return True
    try:
        return input(f"{prompt}\nType 'yes' to confirm: ").strip().lower() == "yes"
    except (EOFError, KeyboardInterrupt):
        return False


def _print_candidate(candidate: dict) -> None:
    print(f"ID: {candidate['id']}")
    print(f"Status: {candidate['status']}")
    print(f"Target: {candidate['target']}")
    print(f"Action: {candidate['action']}")
    print(f"Confidence: {candidate['confidence']}")
    print(f"Created: {candidate['created_at']}")
    print(f"Reason: {candidate['reason']}")
    print(f"Proposed content: {candidate['proposed_content']}")
    if candidate.get("match_text"):
        print(f"Match text: {candidate['match_text']}")
    source = candidate.get("source") or {}
    if source:
        print(f"Obsidian source: {source.get('obsidian_source_ref', '')}")
        print(f"Evidence: {source.get('evidence_excerpt', '')}")


def _memory_store() -> MemoryStore:
    try:
        from hermes_cli.config import load_config

        memory_config = (load_config() or {}).get("memory") or {}
        return MemoryStore(
            memory_char_limit=int(memory_config.get("memory_char_limit", 2200)),
            user_char_limit=int(memory_config.get("user_char_limit", 1375)),
            memory_enabled=bool(memory_config.get("memory_enabled", True)),
            user_profile_enabled=bool(memory_config.get("user_profile_enabled", True)),
        )
    except Exception:
        return MemoryStore()


def _apply_candidate(candidate: dict, reason: str) -> dict:
    store = _memory_store()
    action = candidate.get("action")
    target = candidate.get("target")
    content = candidate.get("proposed_content") or ""
    match_text = candidate.get("match_text") or ""
    if action == "add":
        result = store.add(target, content)
    elif action == "replace":
        result = store.replace(target, match_text, content)
    elif action == "remove":
        result = store.remove(target, match_text)
    else:
        return {"success": False, "error": f"Unsupported candidate action: {action}"}
    if not result.get("success"):
        return result
    updated = CandidateStore(get_memory_dir() / "candidates").transition(
        candidate["id"], "applied", reason=reason
    )
    return updated if updated.get("success") else updated


def dispatch_candidate_command(args: argparse.Namespace) -> int:
    candidate_store = CandidateStore(get_memory_dir() / "candidates")
    command = getattr(args, "candidate_command", None)
    if command == "list":
        records = candidate_store.list(
            status=getattr(args, "status", None),
            target=getattr(args, "target", None),
            limit=getattr(args, "limit", 50),
        )
        if not records:
            print("No memory candidates found.")
            return 0
        for record in records:
            print(
                f"{record['id']}  {record['status']:<10} {record['target']:<6} "
                f"{record['action']:<7} {record['confidence']:<6} {record['created_at']}"
            )
        return 0

    candidate_id = getattr(args, "candidate_id", "")
    candidate = candidate_store.get(candidate_id)
    if candidate is None:
        print(f"Candidate not found: {candidate_id}")
        return 1
    if command == "show":
        _print_candidate(candidate)
        return 0

    reason = (getattr(args, "reason", "") or "").strip()
    if not reason:
        print("A non-empty --reason is required.")
        return 2
    if candidate.get("status") != "pending":
        print(f"Candidate {candidate_id} is {candidate.get('status')}; only pending candidates can be reviewed.")
        return 1

    target_path = get_memory_dir() / ("USER.md" if candidate["target"] == "user" else "MEMORY.md")
    if command == "approve":
        print(f"Candidate {candidate_id} will apply {candidate['action']} to {target_path}.")
    else:
        print(f"Candidate {candidate_id} will be marked {command} without changing {target_path}.")
    if not _confirm(args, "Proceed with this candidate action?"):
        print("Cancelled.")
        return 0

    if command == "approve":
        reviewed = candidate_store.transition(candidate_id, "approved", reason=reason)
        if not reviewed.get("success"):
            result = reviewed
        else:
            result = _apply_candidate(candidate_store.get(candidate_id) or candidate, reason)
    else:
        status = {"reject": "rejected", "supersede": "superseded"}.get(command, command)
        result = candidate_store.transition(candidate_id, status, reason=reason)
    if result.get("success"):
        print(f"Candidate {candidate_id}: {result.get('status', command)}")
        return 0
    print(f"Candidate {candidate_id} failed: {result.get('error', 'unknown error')}")
    return 1
