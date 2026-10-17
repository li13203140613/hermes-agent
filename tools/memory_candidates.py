"""Append-only storage for proposed long-term memory writes.

Candidate events live under the active profile's ``memories/candidates``
directory.  The event log is append-only; the latest event for each candidate
ID is projected into the current candidate state when it is read.
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from hermes_constants import get_hermes_home

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows fallback
    fcntl = None

try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX path
    msvcrt = None


logger = logging.getLogger(__name__)

_VALID_TARGETS = {"memory", "user"}
_VALID_ACTIONS = {"add", "replace", "remove", "batch"}
_VALID_CONFIDENCE = {"low", "medium", "high"}
_VALID_STATUSES = {"pending", "approved", "applied", "rejected", "superseded", "conflict"}
_ALLOWED_TRANSITIONS = {
    "pending": {"approved", "rejected", "superseded", "conflict"},
    "approved": {"applied", "conflict"},
}
def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class CandidateStore:
    """Store and project profile-scoped memory candidate events."""

    def __init__(self, root: Optional[Path] = None, profile: str = "default"):
        self.root = Path(root) if root is not None else get_hermes_home() / "memories" / "candidates"
        self.profile = profile or "default"

    @property
    def events_path(self) -> Path:
        return self.root / "events.jsonl"

    @staticmethod
    @contextmanager
    def _file_lock(path: Path):
        lock_path = path.with_suffix(path.suffix + ".lock")
        lock_path.parent.mkdir(parents=True, exist_ok=True)

        if fcntl is None and msvcrt is None:
            yield
            return

        fd = open(lock_path, "a+", encoding="utf-8")
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            else:
                fd.seek(0)
                msvcrt.locking(fd.fileno(), msvcrt.LK_LOCK, 1)
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_UN)
            elif msvcrt is not None:
                try:
                    fd.seek(0)
                    msvcrt.locking(fd.fileno(), msvcrt.LK_UNLCK, 1)
                except (OSError, IOError):
                    pass
            fd.close()

    @staticmethod
    def _validate_common(target: str, action: str, confidence: str) -> None:
        if target not in _VALID_TARGETS:
            raise ValueError(f"Invalid candidate target: {target}")
        if action not in _VALID_ACTIONS:
            raise ValueError(f"Invalid candidate action: {action}")
        if confidence not in _VALID_CONFIDENCE:
            raise ValueError(f"Invalid candidate confidence: {confidence}")

    def _append_event(self, event: Dict[str, Any]) -> None:
        path = self.events_path
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(event, ensure_ascii=False, sort_keys=True)
        with self._file_lock(path):
            with path.open("a", encoding="utf-8") as handle:
                handle.write(payload)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())

    def _new_record(
        self,
        *,
        target: str,
        action: str,
        proposed_content: str,
        source: Dict[str, Any],
        reason: str,
        confidence: str,
        created_by: str,
        match_text: Optional[str],
        status: str,
        operations: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        self._validate_common(target, action, confidence)
        if status not in _VALID_STATUSES:
            raise ValueError(f"Invalid candidate status: {status}")
        if not proposed_content and action not in {"remove", "batch"}:
            raise ValueError("Candidate proposed_content cannot be empty")
        if action == "batch" and not operations:
            raise ValueError("Batch candidate operations cannot be empty")
        now = _utc_now()
        return {
            "schema_version": 1,
            "id": str(uuid.uuid4()),
            "created_at": now,
            "profile": self.profile,
            "target": target,
            "action": action,
            "proposed_content": proposed_content,
            "match_text": match_text,
            "source": dict(source or {}),
            "reason": reason.strip(),
            "confidence": confidence,
            "status": status,
            "created_by": created_by,
            "reviewed_at": now if status != "pending" else None,
            "applied_at": now if status == "applied" else None,
            "status_reason": reason.strip() if status != "pending" else "",
            **({"operations": list(operations)} if action == "batch" else {}),
        }

    def create(
        self,
        *,
        target: str,
        action: str,
        proposed_content: str,
        source: Dict[str, Any],
        reason: str,
        confidence: str,
        created_by: str,
        match_text: Optional[str] = None,
        operations: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        record = self._new_record(
            target=target,
            action=action,
            proposed_content=proposed_content,
            source=source,
            reason=reason,
            confidence=confidence,
            created_by=created_by,
            match_text=match_text,
            status="pending",
            operations=operations,
        )
        self._append_event(record)
        return {**record, "success": True}

    def record_direct(
        self,
        *,
        target: str,
        action: str,
        proposed_content: str,
        source: Dict[str, Any],
        reason: str,
        match_text: Optional[str] = None,
    ) -> Dict[str, Any]:
        record = self._new_record(
            target=target,
            action=action,
            proposed_content=proposed_content,
            source=source,
            reason=reason,
            confidence="high",
            created_by="foreground_user_request",
            match_text=match_text,
            status="applied",
        )
        self._append_event(record)
        return {**record, "success": True}

    def _read_projection(self) -> Dict[str, Dict[str, Any]]:
        path = self.events_path
        if not path.exists():
            return {}

        projection: Dict[str, Dict[str, Any]] = {}
        with self._file_lock(path):
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except (OSError, IOError) as exc:
                logger.warning("Unable to read memory candidate events: %s", exc)
                return {}

        for line_number, line in enumerate(lines, start=1):
            if not line.strip():
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                logger.warning("Ignoring malformed memory candidate event at %s:%d", path, line_number)
                continue
            if not isinstance(event, dict) or event.get("profile") != self.profile:
                continue
            candidate_id = event.get("id")
            if not candidate_id:
                logger.warning("Ignoring memory candidate event without id at %s:%d", path, line_number)
                continue
            projection[candidate_id] = event
        return projection

    def get(self, candidate_id: str) -> Optional[Dict[str, Any]]:
        return self._read_projection().get(candidate_id)

    def list(
        self,
        *,
        status: Optional[str] = None,
        target: Optional[str] = None,
        limit: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        if status is not None and status not in _VALID_STATUSES:
            raise ValueError(f"Invalid candidate status: {status}")
        if target is not None and target not in _VALID_TARGETS:
            raise ValueError(f"Invalid candidate target: {target}")

        records = list(self._read_projection().values())
        if status is not None:
            records = [record for record in records if record.get("status") == status]
        if target is not None:
            records = [record for record in records if record.get("target") == target]
        records.sort(key=lambda record: record.get("created_at", ""), reverse=True)
        if limit is not None:
            records = records[: max(0, limit)]
        return records

    def transition(self, candidate_id: str, status: str, *, reason: str = "") -> Dict[str, Any]:
        if status not in _VALID_STATUSES:
            return {"success": False, "error": f"Invalid candidate status: {status}"}
        current = self.get(candidate_id)
        if current is None:
            return {"success": False, "error": f"Candidate not found: {candidate_id}"}
        allowed = _ALLOWED_TRANSITIONS.get(current.get("status"), set())
        if status not in allowed:
            return {
                "success": False,
                "error": f"Cannot transition candidate from {current.get('status')} to {status}.",
            }

        updated = dict(current)
        now = _utc_now()
        updated["status"] = status
        updated["reviewed_at"] = now
        updated["status_reason"] = reason.strip()
        if status == "applied":
            updated["applied_at"] = now
        self._append_event(updated)
        return {**updated, "success": True}
