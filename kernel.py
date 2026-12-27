"""Central orchestrator wiring all KGK modules together."""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from conflicts import ConflictDetector, ConflictManager
from consolidation import ConsolidationService
from drivers.extractors import Extractor
from drivers.models import Document
from drivers.pipeline import DocumentPipeline
from embeddings import EmbeddingStore, InMemoryEmbeddingStore
from entities import EntityService
from epistemic import AuthorityResolver, Perspective, compute_effective_confidence
from events import EventStore, EventType, InMemoryEventStore, KnowledgeEvent
from events.projection import apply_graph_event
from graph import GraphStore, InMemoryGraphStore
from ingestion import IngestionPipeline, IngestionResult
from models import Entity, Relation, Statement, StatementCreate, StatementStatus
from namespaces import Namespace, NamespaceAccessError, NamespaceManager, NamespaceScope
from ontology import RelationRegistry
from provenance import ProvenanceTracker
from retraction import LineageTracker, RetractionResult, RetractionService
from retrieval import (
    HybridSearchEngine,
    HybridSearchResult,
    PathFinder,
    RetrievalEngine,
    RetrievalResult,
    SubgraphFormatter,
)
from storage.atomic import AtomicMutation, atomic_mutation
from temporal import TemporalEngine


@dataclass
class KnowledgeGraphKernel:
    """Authoritative event-sourced facade over all KGK subsystems."""

    events: EventStore = field(default_factory=InMemoryEventStore)
    store: GraphStore = field(default_factory=InMemoryGraphStore)
    provenance: ProvenanceTracker = field(default_factory=ProvenanceTracker)
    embeddings: EmbeddingStore = field(default_factory=InMemoryEmbeddingStore)
    auto_conflict_resolution: bool = True
    enable_consolidation: bool = True
    enable_confidence_decay: bool = True
    projector: Any = None

    def __post_init__(self) -> None:
        self.namespaces = NamespaceManager()
        self._restore_namespaces()
        self.ontology = RelationRegistry()
        self.temporal = TemporalEngine()
        self.epistemic = AuthorityResolver()
        self.consolidation = ConsolidationService(self.store, self.events)
        self.entities = EntityService(self.store, self.consolidation, self.events)
        self.lineage = LineageTracker()
        self.retraction = RetractionService(self.store, self.provenance, self.events, lineage=self.lineage)
        self.conflicts = ConflictManager(self.store, self.retraction, self.events, resolver=self.epistemic)
        self.conflict_detector = ConflictDetector(self.store, self.ontology, self.events)
        self.ingestion = IngestionPipeline(
            self.store,
            self.provenance,
            self.events,
            entity_service=self.entities,
            ontology=self.ontology,
            namespaces=self.namespaces,
            lineage=self.lineage,
        )
        self.retrieve = RetrievalEngine(self.store)
        self.hybrid_search = HybridSearchEngine(self.store, self.embeddings)
        self.path_finder = PathFinder(self.store, self.retrieve)
        self.formatter = SubgraphFormatter()
        self.document_pipeline = DocumentPipeline(self)
        all_events = self.events.all_events()
        self.provenance.restore(all_events)
        self.lineage.restore(all_events)
        self._bind_atomic_mutations()

    def _bind_atomic_mutations(self) -> None:
        graph_connection = getattr(self.store, "_conn", None)
        transaction_store = getattr(self.events, "transaction_store", self.events)
        event_connection = getattr(transaction_store, "_conn", None)
        connection = graph_connection or event_connection
        if graph_connection is not None and event_connection is not None and graph_connection is not event_connection:
            # Preserve the old explicitly constructed same-file composition too.
            from pathlib import Path

            graph_path = getattr(self.store, "db_path", ":memory:")
            event_path = getattr(transaction_store, "db_path", ":memory:")
            if graph_path != ":memory:" and Path(graph_path).resolve() == Path(event_path).resolve():
                event_connection.close()
                transaction_store._conn = graph_connection
            else:
                # Projection-only migrations may select an independent backend.
                # This is not the supported single-database durable composition.
                connection = None

        participants = [
            (self.namespaces, ("_namespaces",)),
            (self.provenance, ("_events",)),
            (self.lineage, ("_parents", "_children", "_flags")),
            (self.entities, ("_aliases",)),
            (self.conflicts, ("_conflicts",)),
        ]
        if isinstance(self.store, InMemoryGraphStore):
            participants.append((self.store, ("_entities", "_relations", "_statements")))
        if isinstance(transaction_store, InMemoryEventStore):
            participants.append((transaction_store, ("_events", "_by_id")))
        self._atomic = AtomicMutation(connection, participants)
        for service in (
            self.ingestion,
            self.retraction,
            self.consolidation,
            self.entities,
            self.conflicts,
            self.conflict_detector,
            self.document_pipeline,
        ):
            service._atomic = self._atomic
        bind_boundary = getattr(self.events, "bind_mutation_boundary", None)
        if callable(bind_boundary):
            bind_boundary(self._atomic)

    @classmethod
    def persistent(cls, db_path: str) -> "KnowledgeGraphKernel":
        """Open one durable SQLite composition for events and graph projections."""
        from storage.sqlite import SqliteEventStore, SqliteGraphStore

        store = SqliteGraphStore(db_path)
        try:
            kernel = cls(store=store, events=SqliteEventStore(db_path, connection=store._conn))
            kernel._owned_stores = (kernel.store, kernel.events)
            return kernel
        except BaseException:
            store.close()
            raise

    @classmethod
    def character_runtime(
        cls,
        db_path: str,
        graph_store: GraphStore,
        embedding_store: EmbeddingStore,
        projector: Any = None,
    ) -> "KnowledgeGraphKernel":
        """Lean composition for the character runtime: SQLite event store plus projection targets.

        Conflict auto-resolution, consolidation and confidence decay stay in the code
        but are switched off in this composition by configuration.
        """
        from provenance.tracker import ProvenanceTracker
        from storage.sqlite import SqliteEventStore

        events = SqliteEventStore(db_path)
        provenance = ProvenanceTracker(enforce_sources=True)
        kernel = cls(
            events=events,
            store=graph_store,
            provenance=provenance,
            embeddings=embedding_store,
            auto_conflict_resolution=False,
            enable_consolidation=False,
            enable_confidence_decay=False,
            projector=projector,
        )
        kernel._owned_stores = (kernel.events,)
        return kernel

    def catch_up(self, targets: list[str] | None = None) -> None:
        """Catch up any pending projections before recall."""
        if self.projector is not None and hasattr(self.projector, "catch_up"):
            self.projector.catch_up(targets=targets)

    def close(self) -> None:
        """Close storage resources owned by this kernel when supported."""
        closed: set[int] = set()
        resources = getattr(self, "_owned_stores", None)
        if resources is None:
            resources = (self.store, self.events)
        for resource in resources:
            if id(resource) in closed:
                continue
            close = getattr(resource, "close", None)
            if callable(close):
                close()
                closed.add(id(resource))

    def _restore_namespaces(self) -> None:
        for event in self.events.events_by_type(EventType.NAMESPACE_REGISTER):
            self.namespaces.register(Namespace.model_validate(event.payload))

    @atomic_mutation
    def register_namespace(self, namespace: Namespace, *, actor: str = "system") -> Namespace:
        """Register a namespace and preserve the registration in the event ledger."""
        existing = self.namespaces.get(namespace.id)
        registered = self.namespaces.register(namespace)
        if existing is None:
            self.events.append(
                KnowledgeEvent(
                    event_type=EventType.NAMESPACE_REGISTER,
                    namespace=namespace.id,
                    actor=actor,
                    target_id=namespace.id,
                    payload=namespace.model_dump(mode="json"),
                )
            )
        return registered

    def scope(self, namespace: str, *, actor: str = "system") -> NamespaceScope:
        """Issue a namespace-bound capability for supported application access."""
        return NamespaceScope(self, namespace=namespace, actor=actor)

    @atomic_mutation
    def ingest(self, payload: StatementCreate, strict_schema: bool | None = None) -> IngestionResult:
        self.provenance.validate_source(payload.provenance.source)
        self.namespaces.require(payload.namespace)
        if not self.namespaces.is_writable(payload.namespace):
            raise NamespaceAccessError(f"Namespace is read-only: {payload.namespace}")
        existing_components = (
            self.store.get_entity(payload.subject.id) if isinstance(payload.subject, Entity) else None,
            self.store.get_relation(payload.relation.id) if isinstance(payload.relation, Relation) else None,
            self.store.get_entity(payload.object.id) if isinstance(payload.object, Entity) else None,
        )
        allowed_scope = set(self.namespaces.resolve_read_scope(payload.namespace))
        if any(component is not None and component.namespace not in allowed_scope for component in existing_components):
            raise NamespaceAccessError("Existing statement components cannot be reused across namespace boundaries")
        result = self.ingestion.ingest(payload, strict_schema=strict_schema)
        # Automatic conflict detection for functional relations
        if self.auto_conflict_resolution:
            detected = self.conflict_detector.check_statement_conflicts(result.statement)
            for c in detected:
                self.conflicts.add_conflict(c)
        return result

    def ingest_document(self, document: Document, extractor: Extractor) -> list[IngestionResult]:
        """Extracts and ingests structured statements from raw documents."""
        return self.document_pipeline.ingest_document(document, extractor)

    @atomic_mutation
    def ingest_batch(self, statement_creates: list[StatementCreate]) -> list[IngestionResult]:
        """Ingests a batch of statements atomically with event emission."""
        return self.document_pipeline.ingest_batch(statement_creates)

    def retract(self, statement_id: str, reason: str, **kwargs) -> RetractionResult:
        return self.retraction.retract(statement_id, reason, **kwargs)

    def supersede(
        self, old_statement_id: str, new_statement: Statement, reason: str = "superseded", **kwargs
    ) -> tuple[Statement, Statement]:
        return self.retraction.supersede(old_statement_id, new_statement, reason, **kwargs)

    def merge_entities(self, canonical_id: str, duplicate_ids: list[str], **kwargs):
        if not self.enable_consolidation:
            raise RuntimeError("Entity consolidation is disabled in this kernel composition")
        return self.entities.merge(canonical_id, duplicate_ids, **kwargs)

    def resolve_supersession(self, statement_id: str) -> list[str]:
        return self.retraction.resolve_chain(statement_id)

    def search_hybrid(
        self,
        query_text: str | None = None,
        query_vector: list[float] | None = None,
        *,
        top_k: int = 10,
        namespaces: str | list[str] | None = None,
    ) -> list[HybridSearchResult]:
        """Performs RRF-fused lexical keyword and dense vector semantic search."""
        resolved_scopes = self.namespaces.resolve_read_scope(namespaces) if namespaces else None
        return self.hybrid_search.search(
            query_text=query_text,
            query_vector=query_vector,
            top_k=top_k,
            namespaces=resolved_scopes,
        )

    def find_paths(
        self,
        start_entity_id: str,
        end_entity_id: str,
        *,
        max_depth: int = 3,
        directed: bool = True,
        predicate_whitelist: list[str] | None = None,
        namespaces: str | list[str] | None = None,
    ) -> list[list[RetrievalResult]]:
        """Finds all multi-hop paths between two entities."""
        return self.path_finder.find_all_paths(
            start_entity_id,
            end_entity_id,
            max_depth=max_depth,
            directed=directed,
            predicate_whitelist=predicate_whitelist,
            namespaces=namespaces,
        )

    def shortest_path(
        self,
        start_entity_id: str,
        end_entity_id: str,
        *,
        max_depth: int = 4,
        directed: bool = True,
        namespaces: str | list[str] | None = None,
    ) -> list[RetrievalResult] | None:
        """Finds the shortest path of relations between two entities."""
        return self.path_finder.find_shortest_path(
            start_entity_id,
            end_entity_id,
            max_depth=max_depth,
            directed=directed,
            namespaces=namespaces,
        )

    def format_neighborhood(
        self,
        entity_id: str,
        depth: int = 1,
        *,
        max_chars: int = 4000,
        format_type: str = "markdown",
        namespaces: str | list[str] | None = None,
    ) -> str | list[dict[str, Any]]:
        """Extracts and formats an entity neighborhood for context windows."""
        subgraph = self.retrieve.neighborhood(entity_id, depth=depth, namespaces=namespaces)
        if format_type == "mermaid":
            return self.formatter.format_mermaid(subgraph.statements, max_chars=max_chars)
        elif format_type == "json_ld":
            return self.formatter.format_json_ld(subgraph.statements)
        return self.formatter.format_markdown(subgraph.statements, max_chars=max_chars)

    def effective_confidence(
        self,
        statement: Statement,
        *,
        half_life_seconds: float | None = None,
        as_of: datetime | None = None,
    ) -> float:
        """Computes time-decayed confidence for dynamic facts."""
        if not self.enable_confidence_decay:
            return statement.provenance.confidence if statement.provenance.confidence is not None else 1.0
        return compute_effective_confidence(statement, half_life_seconds=half_life_seconds, as_of=as_of)

    def as_of(
        self,
        valid_at: datetime,
        *,
        subject_id: str | None = None,
        namespaces: str | list[str] | None = None,
    ) -> list[RetrievalResult]:
        """Query knowledge that was valid in reality at `valid_at`."""
        if subject_id:
            results = self.query_scoped(subject_id=subject_id, namespaces=namespaces)
        else:
            all_stmts = self.store.all_statements(status=StatementStatus.ACTIVE)
            if namespaces is not None:
                allowed = set([namespaces] if isinstance(namespaces, str) else namespaces)
                all_stmts = [statement for statement in all_stmts if statement.namespace in allowed]
            results = [self.retrieve._hydrate(s) for s in all_stmts]

        valid_results = [r for r in results if r.statement.is_valid_at(valid_at)]
        return valid_results

    def as_known_at(self, system_time: datetime) -> InMemoryGraphStore:
        """Point-in-time graph state reconstruction at historical system time."""
        return self.temporal.reconstruct_as_known_at(self.events.all_events(), system_time)

    def view_perspective(
        self,
        perspective: Perspective,
        *,
        subject_id: str | None = None,
        namespaces: str | list[str] | None = None,
    ) -> list[RetrievalResult]:
        """Query knowledge filtered and prioritized according to a worldview/perspective."""
        results = (
            self.query_scoped(subject_id=subject_id, namespaces=namespaces)
            if subject_id
            else [
                self.retrieve._hydrate(s)
                for s in self.store.all_statements(status=StatementStatus.ACTIVE)
                if namespaces is None or s.namespace in set([namespaces] if isinstance(namespaces, str) else namespaces)
            ]
        )
        return [r for r in results if r.statement.epistemic_status in perspective.accepted_statuses]

    def query_scoped(
        self,
        subject_id: str | None = None,
        object_id: str | None = None,
        relation_id: str | None = None,
        *,
        namespaces: str | list[str] | None = None,
        include_retracted: bool = False,
    ) -> list[RetrievalResult]:
        """Query knowledge with automatic hierarchical namespace expansion."""
        resolved_scopes = self.namespaces.resolve_read_scope(namespaces) if namespaces else None

        if subject_id:
            return self.retrieve.by_subject(subject_id, include_retracted=include_retracted, namespaces=resolved_scopes)
        if object_id:
            return self.retrieve.by_object(object_id, include_retracted=include_retracted, namespaces=resolved_scopes)
        if relation_id:
            return self.retrieve.by_relation(
                relation_id, include_retracted=include_retracted, namespaces=resolved_scopes
            )
        return []

    def migrate_to(self, target_store: GraphStore) -> GraphStore:
        """Migrates current graph projections into a target storage backend via deterministic event replay."""
        participants = []
        if isinstance(target_store, InMemoryGraphStore):
            participants.append((target_store, ("_entities", "_relations", "_statements")))
        with AtomicMutation(getattr(target_store, "_conn", None), participants)():
            for event in self.events.all_events():
                apply_graph_event(target_store, event)

        self.store = target_store
        self.retrieve = RetrievalEngine(self.store)
        self.retraction = RetractionService(self.store, self.provenance, self.events, lineage=self.lineage)
        self.consolidation = ConsolidationService(self.store, self.events)
        self.entities = EntityService(self.store, self.consolidation, self.events)
        self.conflicts = ConflictManager(self.store, self.retraction, self.events, resolver=self.epistemic)
        self.conflict_detector = ConflictDetector(self.store, self.ontology, self.events)
        self.ingestion = IngestionPipeline(
            self.store,
            self.provenance,
            self.events,
            entity_service=self.entities,
            ontology=self.ontology,
            namespaces=self.namespaces,
            lineage=self.lineage,
        )
        self.hybrid_search = HybridSearchEngine(self.store, self.embeddings)
        self.path_finder = PathFinder(self.store, self.retrieve)
        self.formatter = SubgraphFormatter()
        self.document_pipeline = DocumentPipeline(self)
        self._bind_atomic_mutations()
        return target_store

    def replay(self) -> InMemoryGraphStore:
        """Reconstruct history without replacing this kernel's live storage composition."""
        reconstructed = InMemoryGraphStore()
        for event in self.events.all_events():
            apply_graph_event(reconstructed, event)
        return reconstructed
