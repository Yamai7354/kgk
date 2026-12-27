"""Internal event-sourced statement lineage tracker (no semantic graph pollution).

Tracks ``parent_id -> child_id`` derivation links reconstructed directly from
``EventType.LINEAGE_LINK`` and ``EventType.PREMISE_INVALIDATED`` events so both
in-memory and persistent SQLite kernels (plus ``replay()``) share identical behavior.
"""

from __future__ import annotations

from collections import deque
from typing import Any

from events.models import EventType, KnowledgeEvent


class LineageTracker:
    """Internal derivation index participating in KGK ``AtomicMutation`` rollbacks."""

    def __init__(self) -> None:
        self._children: dict[str, set[str]] = {}
        self._parents: dict[str, set[str]] = {}
        self._flags: dict[str, dict[str, Any]] = {}

    def link(self, child_id: str, parent_ids: list[str]) -> list[str]:
        """Record derivation edges ``parent -> child``. Returns newly added parent IDs."""
        added: list[str] = []
        child_parents = self._parents.setdefault(child_id, set())
        for pid in parent_ids:
            if not pid or pid == child_id or pid in child_parents:
                continue
            child_parents.add(pid)
            self._children.setdefault(pid, set()).add(child_id)
            added.append(pid)
        return added

    def flag(
        self,
        statement_id: str,
        *,
        status: str,
        cause_id: str,
        invalidated_premises: list[str],
        reason: str,
    ) -> dict[str, Any]:
        record = {
            "status": status,
            "cause_id": cause_id,
            "invalidated_premises": list(dict.fromkeys(invalidated_premises)),
            "reason": reason,
        }
        self._flags[statement_id] = record
        return record

    def flag_status(self, statement_id: str) -> dict[str, Any] | None:
        rec = self._flags.get(statement_id)
        return dict(rec) if rec is not None else None

    def clear_flag(self, statement_id: str) -> None:
        self._flags.pop(statement_id, None)

    def dependents(self, statement_id: str) -> list[str]:
        return sorted(self._children.get(statement_id, ()))

    def premises(self, statement_id: str) -> list[str]:
        return sorted(self._parents.get(statement_id, ()))

    def walk_dependents(self, root_id: str, *, max_depth: int = 8) -> list[tuple[str, int]]:
        """Cycle-safe BFS returning ``(statement_id, depth)`` pairs downstream of ``root_id``."""
        visited: set[str] = {root_id}
        result: list[tuple[str, int]] = []
        queue: deque[tuple[str, int]] = deque([(root_id, 0)])

        while queue:
            current, depth = queue.popleft()
            if depth >= max_depth:
                continue
            for child in sorted(self._children.get(current, ())):
                if child in visited:
                    continue
                visited.add(child)
                next_depth = depth + 1
                result.append((child, next_depth))
                queue.append((child, next_depth))
        return result

    def restore(self, events: list[KnowledgeEvent]) -> None:
        """Reconstruct internal lineage indices and invalidation flags from event history."""
        self._children.clear()
        self._parents.clear()
        self._flags.clear()
        for event in events:
            if event.event_type == EventType.LINEAGE_LINK:
                child_id = str(event.payload.get("child_statement_id") or event.target_id or "")
                parent_ids = list(event.payload.get("parent_statement_ids") or [])
                if child_id and parent_ids:
                    self.link(child_id, parent_ids)
            elif event.event_type == EventType.PREMISE_INVALIDATED:
                target = str(event.payload.get("statement_id") or event.target_id or "")
                if target:
                    self.flag(
                        target,
                        status=str(event.payload.get("flag_status") or "premise_invalidated"),
                        cause_id=str(event.payload.get("cause_statement_id") or ""),
                        invalidated_premises=list(event.payload.get("invalidated_premises") or []),
                        reason=str(event.reason or "premise_invalidated"),
                    )
