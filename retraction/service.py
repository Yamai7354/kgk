from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal

from events.models import EventType, KnowledgeEvent
from events.store import EventStore
from graph.store import GraphStore
from models.statement import Statement, StatementStatus
from provenance.models import ProvenanceRecord
from provenance.tracker import ProvenanceTracker
from retraction.lineage import LineageTracker
from storage.atomic import atomic_mutation

CascadeMode = Literal["none", "flag", "retract"]


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class RetractionResult:
    statement: Statement
    reason: str
    cascaded_flagged: list[str] = field(default_factory=list)
    cascaded_retracted: list[str] = field(default_factory=list)
    boundary_skipped: list[str] = field(default_factory=list)


class RetractionService:
    """Invalidate statements while preserving audit history via events."""

    def __init__(
        self,
        store: GraphStore,
        provenance: ProvenanceTracker,
        events: EventStore | None = None,
        lineage: LineageTracker | None = None,
    ) -> None:
        self._store = store
        self._provenance = provenance
        self._events = events
        self._lineage = lineage

    @atomic_mutation
    def retract(
        self,
        statement_id: str,
        reason: str,
        *,
        source: str = "retraction-service",
        actor: str = "system",
        namespace: str | None = None,
        cascade: CascadeMode = "none",
        max_cascade_depth: int = 8,
    ) -> RetractionResult:
        statement = self._store.get_statement(statement_id)
        if statement is None:
            raise KeyError(f"Statement not found: {statement_id}")
        if statement.status != StatementStatus.ACTIVE:
            raise ValueError(f"Statement {statement_id} is already {statement.status.value}")
        event_namespace = namespace or statement.namespace
        if event_namespace != statement.namespace:
            raise PermissionError(f"Cannot retract statement in {statement.namespace!r} through {event_namespace!r}")

        changed_at = _utcnow()
        # 1. Authoritative Event
        if self._events is not None:
            self._events.append(
                KnowledgeEvent(
                    timestamp=changed_at,
                    event_type=EventType.RETRACT,
                    target_id=statement_id,
                    namespace=event_namespace,
                    actor=actor,
                    reason=reason,
                    payload={
                        "statement_id": statement_id,
                        "provenance": {
                            "source": source,
                            "observed_at": changed_at.isoformat(),
                            "metadata": {"retraction_reason": reason},
                        },
                    },
                )
            )

        # 2. Provenance audit
        audit = ProvenanceRecord(source=source, observed_at=changed_at, metadata={"retraction_reason": reason})
        self._provenance.record_retraction(statement_id, audit, reason, timestamp=changed_at)

        # 3. Projected View Update
        updated = statement.model_copy(
            update={
                "status": StatementStatus.RETRACTED,
                "retracted_at": changed_at,
                "retraction_reason": reason,
            }
        )
        self._store.update_statement(updated)

        flagged, retracted, skipped = self._apply_cascade(
            root_id=statement_id,
            root_namespace=event_namespace,
            reason=reason,
            source=source,
            actor=actor,
            changed_at=changed_at,
            cascade=cascade,
            max_depth=max_cascade_depth,
        )

        return RetractionResult(
            statement=updated,
            reason=reason,
            cascaded_flagged=flagged,
            cascaded_retracted=retracted,
            boundary_skipped=skipped,
        )

    @atomic_mutation
    def supersede(
        self,
        old_statement_id: str,
        new_statement: Statement,
        reason: str = "superseded",
        *,
        source: str = "retraction-service",
        actor: str = "system",
        namespace: str | None = None,
        cascade: CascadeMode = "none",
        max_cascade_depth: int = 8,
    ) -> tuple[Statement, Statement]:
        old = self._store.get_statement(old_statement_id)
        if old is None:
            raise KeyError(f"Statement not found: {old_statement_id}")
        event_namespace = namespace or old.namespace
        if event_namespace != old.namespace or new_statement.namespace != old.namespace:
            raise PermissionError("Supersession cannot cross namespace boundaries")

        changed_at = _utcnow()
        # 1. Authoritative Event
        if self._events is not None:
            self._events.append(
                KnowledgeEvent(
                    timestamp=changed_at,
                    event_type=EventType.SUPERSEDE,
                    target_id=old_statement_id,
                    namespace=event_namespace,
                    actor=actor,
                    reason=reason,
                    payload={
                        "old_statement_id": old_statement_id,
                        "new_statement_id": new_statement.id,
                        "provenance": {
                            "source": source,
                            "observed_at": changed_at.isoformat(),
                            "metadata": {"supersede_reason": reason},
                        },
                    },
                )
            )

        # 2. Provenance audit
        audit = ProvenanceRecord(source=source, observed_at=changed_at, metadata={"supersede_reason": reason})
        self._provenance.record_superseded(old_statement_id, audit, reason, timestamp=changed_at)

        # 3. Projected View Update
        updated_old = old.model_copy(
            update={
                "status": StatementStatus.SUPERSEDED,
                "superseded_by": new_statement.id,
                "retraction_reason": reason,
            }
        )
        self._store.update_statement(updated_old)

        self._apply_cascade(
            root_id=old_statement_id,
            root_namespace=event_namespace,
            reason=reason,
            source=source,
            actor=actor,
            changed_at=changed_at,
            cascade=cascade,
            max_depth=max_cascade_depth,
        )

        return updated_old, new_statement

    def _apply_cascade(
        self,
        *,
        root_id: str,
        root_namespace: str,
        reason: str,
        source: str,
        actor: str,
        changed_at: datetime,
        cascade: CascadeMode,
        max_depth: int,
    ) -> tuple[list[str], list[str], list[str]]:
        if cascade == "none" or self._lineage is None:
            return [], [], []

        flagged: list[str] = []
        retracted: list[str] = []
        skipped: list[str] = []
        invalidated_ids: set[str] = {root_id}

        for child_id, _depth in self._lineage.walk_dependents(root_id, max_depth=max_depth):
            child = self._store.get_statement(child_id)
            if child is None or child.status != StatementStatus.ACTIVE:
                continue
            # Never silently cross namespace isolation boundaries
            if child.namespace != root_namespace:
                skipped.append(child_id)
                continue

            parents = self._lineage.premises(child_id)
            invalid_parents = [
                pid
                for pid in parents
                if pid in invalidated_ids
                or (
                    (p_stmt := self._store.get_statement(pid)) is not None
                    and p_stmt.status != StatementStatus.ACTIVE
                )
            ]
            all_invalid = bool(parents) and len(invalid_parents) == len(parents)
            flag_status = "premise_invalidated" if all_invalid else "partial_premise_invalidated"
            cascade_reason = f"cascade({root_id}): {reason}"

            if cascade == "retract" and all_invalid:
                if self._events is not None:
                    self._events.append(
                        KnowledgeEvent(
                            timestamp=changed_at,
                            event_type=EventType.RETRACT,
                            target_id=child_id,
                            namespace=child.namespace,
                            actor=actor,
                            reason=cascade_reason,
                            payload={
                                "statement_id": child_id,
                                "cause_statement_id": root_id,
                                "provenance": {
                                    "source": source,
                                    "observed_at": changed_at.isoformat(),
                                    "metadata": {"cascade_root": root_id, "retraction_reason": cascade_reason},
                                },
                            },
                        )
                    )
                audit = ProvenanceRecord(
                    source=source,
                    observed_at=changed_at,
                    metadata={"cascade_root": root_id, "retraction_reason": cascade_reason},
                )
                self._provenance.record_retraction(child_id, audit, cascade_reason, timestamp=changed_at)
                updated_child = child.model_copy(
                    update={
                        "status": StatementStatus.RETRACTED,
                        "retracted_at": changed_at,
                        "retraction_reason": cascade_reason,
                    }
                )
                self._store.update_statement(updated_child)
                invalidated_ids.add(child_id)
                retracted.append(child_id)
            else:
                self._lineage.flag(
                    child_id,
                    status=flag_status,
                    cause_id=root_id,
                    invalidated_premises=invalid_parents,
                    reason=cascade_reason,
                )
                if flag_status == "premise_invalidated":
                    invalidated_ids.add(child_id)
                if self._events is not None:
                    self._events.append(
                        KnowledgeEvent(
                            timestamp=changed_at,
                            event_type=EventType.PREMISE_INVALIDATED,
                            target_id=child_id,
                            namespace=child.namespace,
                            actor=actor,
                            reason=cascade_reason,
                            payload={
                                "statement_id": child_id,
                                "cause_statement_id": root_id,
                                "flag_status": flag_status,
                                "invalidated_premises": invalid_parents,
                            },
                        )
                    )
                flagged.append(child_id)

        return flagged, retracted, skipped

    def resolve_chain(self, statement_id: str) -> list[str]:
        """Resolves the sequence of supersession transitions starting from statement_id."""
        chain = [statement_id]
        visited = {statement_id}
        current_id = statement_id

        while True:
            stmt = self._store.get_statement(current_id)
            if stmt is None or stmt.superseded_by is None:
                break
            next_id = stmt.superseded_by
            if next_id in visited:
                raise ValueError(f"Cycle detected in supersession chain at {next_id}")
            chain.append(next_id)
            visited.add(next_id)
            current_id = next_id

        return chain
