"""Projector for replaying authoritative events to downstream graph and vector targets."""

from __future__ import annotations

import logging
from collections.abc import Callable

from embeddings.store import EmbeddingRecord, EmbeddingStore
from events.models import EventType, KnowledgeEvent
from events.projection import apply_graph_event
from events.store import EventStore
from graph.store import GraphStore
from projection.cursor import CursorTracker, InMemoryCursorTracker

logger = logging.getLogger(__name__)


class Projector:
    """Projects events from the authoritative event store onto GraphStore and EmbeddingStore targets."""

    def __init__(
        self,
        event_store: EventStore,
        graph_store: GraphStore | None = None,
        embedding_store: EmbeddingStore | None = None,
        cursor_tracker: CursorTracker | None = None,
        *,
        embedder: Callable[[str], list[float]] | None = None,
    ) -> None:
        self.event_store = event_store
        self.graph_store = graph_store
        self.embedding_store = embedding_store
        self.cursor_tracker = cursor_tracker or InMemoryCursorTracker()
        self.embedder = embedder

    def _apply_embedding_event(self, event: KnowledgeEvent) -> None:
        if self.embedding_store is None:
            return

        if event.event_type == EventType.ASSERT:
            stmt_id = event.target_id or event.payload.get("id")
            ns = event.namespace
            text = event.payload.get("text") or event.payload.get("properties", {}).get("text")
            if not text:
                subj = event.payload.get("subject_id") or ""
                rel = event.payload.get("relation_id") or ""
                obj = event.payload.get("object_id") or ""
                text = f"{subj} {rel} {obj}".strip()

            char_id = None
            if ns.startswith("char:"):
                char_id = ns.split(":", 1)[1]

            vec = None
            if "vector" in event.payload:
                vec = event.payload["vector"]
            elif self.embedder is not None and text:
                vec = self.embedder(text)

            if vec is not None:
                record = EmbeddingRecord(
                    entity_id=stmt_id,
                    vector=vec,
                    namespace=ns,
                    character_id=char_id,
                    kind="statement",
                    source=event.payload.get("provenance", {}).get("source"),
                    statement_id=stmt_id,
                    created_at=event.timestamp.isoformat(),
                )
                self.embedding_store.upsert(record)

        elif event.event_type == EventType.ENTITY_CREATE:
            ent_id = event.target_id or event.payload.get("id")
            ns = event.namespace
            label = event.payload.get("label", "")
            char_id = ns.split(":", 1)[1] if ns.startswith("char:") else None

            vec = None
            if "vector" in event.payload:
                vec = event.payload["vector"]
            elif self.embedder is not None and label:
                vec = self.embedder(label)

            if vec is not None:
                record = EmbeddingRecord(
                    entity_id=ent_id,
                    vector=vec,
                    namespace=ns,
                    character_id=char_id,
                    kind="entity",
                    created_at=event.timestamp.isoformat(),
                )
                self.embedding_store.upsert(record)

        elif event.event_type == EventType.RETRACT:
            stmt_id = event.target_id or event.payload.get("statement_id")
            if stmt_id:
                self.embedding_store.delete(stmt_id)

    def catch_up(self, targets: list[str] | None = None) -> dict[str, int]:
        """Apply all events committed to the SQLite log after each target's cursor."""
        available_targets = []
        if self.graph_store is not None:
            available_targets.append("graph")
        if self.embedding_store is not None:
            available_targets.append("qdrant")

        active_targets = targets or available_targets
        counts: dict[str, int] = {}

        for target in active_targets:
            canonical_target = "graph" if target in ("graph", "neo4j") else "qdrant"
            last_rowid, _ = self.cursor_tracker.get_cursor(canonical_target)

            events_after = getattr(self.event_store, "events_after_rowid", None)
            if callable(events_after):
                pending = events_after(last_rowid)
            else:
                all_evs = self.event_store.all_events()
                pending = [(idx + 1, ev) for idx, ev in enumerate(all_evs) if (idx + 1) > last_rowid]

            projected_count = 0
            for rowid, ev in pending:
                try:
                    if canonical_target == "graph" and self.graph_store is not None:
                        apply_graph_event(self.graph_store, ev)
                    elif canonical_target == "qdrant" and self.embedding_store is not None:
                        self._apply_embedding_event(ev)

                    self.cursor_tracker.advance(canonical_target, rowid, ev.event_id)
                    projected_count += 1
                except Exception as exc:
                    logger.warning("Projection to target %s failed at event %s: %s", target, ev.event_id, exc)
                    # Projection error is retried on next catch_up; never rolls back the event log.
                    break

            counts[target] = projected_count

        return counts

    def rebuild(
        self,
        target: str = "all",
        *,
        namespaces: list[str] | str | None = None,
    ) -> dict[str, int]:
        """Wipe the target (optionally restricted to namespaces) and replay from event zero."""
        if target in ("qdrant", "embeddings") and self.embedding_store is None:
            raise ValueError(f"Target '{target}' requested but embedding_store is not configured")
        if target in ("neo4j", "graph") and self.graph_store is None:
            raise ValueError(f"Target '{target}' requested but graph_store is not configured")
        if target == "all" and self.graph_store is None and self.embedding_store is None:
            raise ValueError("No stores configured for rebuild")

        rebuilt_targets: list[str] = []

        if target in ("all", "graph", "neo4j") and self.graph_store is not None:
            rebuilt_targets.append("graph")

        if target in ("all", "qdrant", "embeddings") and self.embedding_store is not None:
            rebuilt_targets.append("qdrant")

        ns_list = [namespaces] if isinstance(namespaces, str) else (list(namespaces) if namespaces is not None else None)
        ns_set = set(ns_list) if ns_list is not None else None

        # 1. Clear target stores
        for canonical_target in rebuilt_targets:
            if canonical_target == "graph" and hasattr(self.graph_store, "clear"):
                try:
                    self.graph_store.clear(namespaces=ns_list)
                except TypeError:
                    self.graph_store.clear()
            elif canonical_target == "qdrant" and hasattr(self.embedding_store, "clear"):
                try:
                    self.embedding_store.clear(namespaces=ns_list)
                except TypeError:
                    self.embedding_store.clear()

        # 2. Replay events from event zero
        events_after = getattr(self.event_store, "events_after_rowid", None)
        if callable(events_after):
            all_events = events_after(0)
        else:
            all_evs = self.event_store.all_events()
            all_events = [(idx + 1, ev) for idx, ev in enumerate(all_evs)]

        if ns_set is not None:
            pending = [(r, ev) for r, ev in all_events if ev.namespace in ns_set]
        else:
            pending = all_events

        counts: dict[str, int] = {}
        for canonical_target in rebuilt_targets:
            projected_count = 0
            for rowid, ev in pending:
                try:
                    if canonical_target == "graph" and self.graph_store is not None:
                        apply_graph_event(self.graph_store, ev)
                    elif canonical_target == "qdrant" and self.embedding_store is not None:
                        self._apply_embedding_event(ev)

                    projected_count += 1
                except Exception as exc:
                    logger.warning("Projection to target %s failed at event %s: %s", canonical_target, ev.event_id, exc)
                    break

            max_rowid = max((r for r, _ in all_events), default=0)
            last_event_id = all_events[-1][1].event_id if all_events else None
            if max_rowid > 0:
                self.cursor_tracker.advance(canonical_target, max_rowid, last_event_id or "")
            else:
                self.cursor_tracker.reset(canonical_target)

            counts[canonical_target] = projected_count
            if target not in ("all", canonical_target):
                counts[target] = projected_count

        return counts
