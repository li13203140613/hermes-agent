"""CLI review commands for built-in long-term memory candidates."""

from __future__ import annotations

import argparse

from tools.memory_candidates import CandidateStore
from tools.memory_tool import MemoryStore, get_memory_dir


def register_candidate_parser(memory_subparsers) -> argparse.ArgumentParser:
    """Register ``hermes memory candidates`` under an existing subparser."""
    candidate_parser = memory_subparsers.add_parser(
        "candidates",
        help="Review pending long-term memory candidates",
    )
    candidate_sub = candidate_parser.add_subparsers(
        dest="candidate_command",
        required=True,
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


def _candidate_store() -> CandidateStore:
    return CandidateStore(get_memory_dir() / "candidates")


def _memory_store(candidate_store: CandidateStore) -> MemoryStore:
    """Build the active release's MemoryStore without version-specific wiring."""
    try:
        store = MemoryStore(candidate_store=candidate_store)
    except TypeError:
        # v0.21.7 moved MemoryStore to memory_tool_store and removed the
        # candidate_store constructor argument.  The candidate log remains
        # shared; only the write adapter differs between the two source lines.
        try:
            from hermes_cli.config import load_config

            memory_config = (load_config() or {}).get("memory") or {}
            store = MemoryStore(
                memory_char_limit=int(memory_config.get("memory_char_limit", 2200)),
                user_char_limit=int(memory_config.get("user_char_limit", 1375)),
                memory_enabled=bool(memory_config.get("memory_enabled", True)),
                user_profile_enabled=bool(memory_config.get("user_profile_enabled", True)),
            )
        except Exception:
            store = MemoryStore()
    store.load_from_disk()
    return store


def _apply_candidate(candidate_store: CandidateStore, candidate: dict, reason: str) -> dict:
    """Apply with the native conflict-safe path when available.

    The workspace MemoryStore owns candidate conflict checks and backups.  The
    v0.21.7 MemoryStore exposes only add/replace/remove, so this adapter keeps
    the same CLI behavior while retaining the append-only candidate event.
    """
    store = _memory_store(candidate_store)
    action = candidate.get("action")
    native_apply = getattr(store, "apply_candidate", None)
    if action != "batch" and callable(native_apply):
        return native_apply(candidate["id"], reason=reason)

    target = candidate.get("target")
    content = candidate.get("proposed_content") or ""
    match_text = candidate.get("match_text") or ""
    if action == "batch":
        result = store.apply_batch(target, candidate.get("operations") or [])
        if not result.get("success"):
            conflict = candidate_store.transition(
                candidate["id"], "conflict",
                reason=result.get("error", "Batch candidate no longer applies."),
            )
            return {
                **result,
                "status": "conflict",
                "candidate_id": candidate["id"],
                "transition": conflict,
            }
    elif action == "add":
        result = store.add(target, content)
    elif action == "replace":
        try:
            result = store.replace(target, match_text, content, matched_entry=match_text)
        except TypeError:
            result = store.replace(target, match_text, content)
    elif action == "remove":
        try:
            result = store.remove(target, match_text, matched_entry=match_text)
        except TypeError:
            result = store.remove(target, match_text)
    else:
        return {"success": False, "error": f"Unsupported candidate action: {action}"}
    if not result.get("success"):
        return result
    return candidate_store.transition(candidate["id"], "applied", reason=reason)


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
    if candidate.get("action") == "batch":
        print(f"Operations: {len(candidate.get('operations') or [])}")
    if candidate.get("match_text"):
        print(f"Match text: {candidate['match_text']}")
    source = candidate.get("source") or {}
    if source:
        print(f"Obsidian source: {source.get('obsidian_source_ref', '')}")
        print(f"Source session: {source.get('session_id', '')}")
        print(f"Source turn: {source.get('turn', '')}")
        print(f"Evidence: {source.get('evidence_excerpt', '')}")


def dispatch_candidate_command(args: argparse.Namespace) -> int:
    """Dispatch one candidate review command and return a process-style code."""
    candidate_store = _candidate_store()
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
    allowed_statuses = {"pending", "approved"} if command == "approve" else {"pending"}
    if candidate.get("status") not in allowed_statuses:
        print(
            f"Candidate {candidate_id} is {candidate.get('status')}; "
            f"only {', '.join(sorted(allowed_statuses))} candidates can be reviewed."
        )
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
        if candidate.get("status") == "pending":
            reviewed = candidate_store.transition(candidate_id, "approved", reason=reason)
        else:
            reviewed = {"success": True}
        if not reviewed.get("success"):
            result = reviewed
        else:
            result = _apply_candidate(candidate_store, candidate_store.get(candidate_id) or candidate, reason)
    elif command == "reject":
        result = candidate_store.transition(candidate_id, "rejected", reason=reason)
    elif command == "supersede":
        result = candidate_store.transition(candidate_id, "superseded", reason=reason)
    else:
        print(f"Unknown candidate command: {command}")
        return 2

    if result.get("success"):
        print(f"Candidate {candidate_id}: {result.get('status', command)}")
        return 0
    if result.get("status") == "conflict":
        print(f"Candidate {candidate_id}: conflict — {result.get('error', 'candidate no longer applies.')}")
        return 1
    print(f"Candidate {candidate_id} failed: {result.get('error', 'unknown error')}")
    return 1

