
from cli.main import main
from embeddings.store import InMemoryEmbeddingStore
from events.models import EventType, KnowledgeEvent
from graph.in_memory import InMemoryGraphStore
from kernel import KnowledgeGraphKernel
from models import EntityCreate, RelationCreate, StatementCreate
from projection.cursor import SqliteCursorTracker
from projection.projector import Projector
from provenance.models import ProvenanceRecord
from storage.sqlite.event_store import SqliteEventStore


class FailingGraphStore(InMemoryGraphStore):
    """A GraphStore that simulates a down/offline database (e.g. Neo4j down)."""

    def __init__(self, is_down: bool = True) -> None:
        super().__init__()
        self.is_down = is_down

    def add_entity(self, entity):
        if self.is_down:
            raise ConnectionError("Neo4j database offline")
        return super().add_entity(entity)

    def add_relation(self, relation):
        if self.is_down:
            raise ConnectionError("Neo4j database offline")
        return super().add_relation(relation)

    def add_statement(self, statement):
        if self.is_down:
            raise ConnectionError("Neo4j database offline")
        return super().add_statement(statement)


def test_projector_catch_up_after_offline_target(tmp_path):
    db_path = str(tmp_path / "offline_target_test.db")
    event_store = SqliteEventStore(db_path)
    cursor_tracker = SqliteCursorTracker(connection=event_store._conn)

    # Simulated target that is down initially
    target_graph = FailingGraphStore(is_down=True)
    projector = Projector(
        event_store=event_store,
        graph_store=target_graph,
        cursor_tracker=cursor_tracker,
    )

    # Ingest 10 statements into SQLite event log
    prov = ProvenanceRecord(source="seed", confidence=0.95)
    for i in range(10):
        ev = KnowledgeEvent(
            event_type=EventType.ASSERT,
            namespace="char:ruoxi",
            actor="test",
            target_id=f"stmt_{i}",
            payload={
                "id": f"stmt_{i}",
                "subject_id": f"subj_{i}",
                "relation_id": "rel_likes",
                "object_id": f"obj_{i}",
                "namespace": "char:ruoxi",
                "provenance": prov.model_dump(mode="json"),
                "status": "active",
                "properties": {},
                "created_at": "2026-11-26T00:00:00Z",
                "epistemic_status": "belief",
            },
        )
        event_store.append(ev)

    assert len(event_store.all_events()) == 10

    # Projector runs catch_up while target is down
    results = projector.catch_up(targets=["graph"])
    assert results["graph"] == 0
    # Cursor has not advanced
    last_rowid, _ = cursor_tracker.get_cursor("graph")
    assert last_rowid == 0
    # Target graph has 0 statements
    assert len(target_graph.all_statements()) == 0

    # Now target comes back online
    target_graph.is_down = False

    # catch_up runs again
    results = projector.catch_up(targets=["graph"])
    assert results["graph"] == 10

    # All 10 statements now appear in the target graph
    assert len(target_graph.all_statements()) == 10
    last_rowid, _ = cursor_tracker.get_cursor("graph")
    assert last_rowid == 10


def test_projector_rebuild_reproduces_same_ids(tmp_path):
    db_path = str(tmp_path / "rebuild_test.db")
    event_store = SqliteEventStore(db_path)
    cursor_tracker = SqliteCursorTracker(connection=event_store._conn)

    target_graph = InMemoryGraphStore()
    target_vectors = InMemoryEmbeddingStore()

    def dummy_embedder(text: str) -> list[float]:
        # Deterministic dummy vector
        h = abs(hash(text)) % 1000
        return [float(h), 1.0, 0.0, 0.5]

    projector = Projector(
        event_store=event_store,
        graph_store=target_graph,
        embedding_store=target_vectors,
        cursor_tracker=cursor_tracker,
        embedder=dummy_embedder,
    )

    # Append 5 assert events
    prov = ProvenanceRecord(source="scene", confidence=0.9)
    for i in range(5):
        event_store.append(
            KnowledgeEvent(
                event_type=EventType.ASSERT,
                namespace="char:ruoxi",
                actor="test",
                target_id=f"stmt_{i}",
                payload={
                    "id": f"stmt_{i}",
                    "subject_id": f"subj_{i}",
                    "relation_id": "rel_likes",
                    "object_id": f"obj_{i}",
                    "namespace": "char:ruoxi",
                    "provenance": prov.model_dump(mode="json"),
                    "status": "active",
                    "properties": {"text": f"Subject {i} likes Object {i}"},
                    "created_at": "2026-11-26T00:00:00Z",
                    "epistemic_status": "belief",
                },
            )
        )

    # Initial projection
    projector.catch_up()
    initial_statement_ids = [s.id for s in target_graph.all_statements()]
    initial_vector_records = [target_vectors.get(s_id) for s_id in initial_statement_ids]
    assert len(initial_statement_ids) == 5
    assert all(r is not None for r in initial_vector_records)

    # Rebuild
    rebuild_counts = projector.rebuild(target="all")
    assert rebuild_counts["graph"] == 5
    assert rebuild_counts["qdrant"] == 5

    # Verify identical statement IDs and vector records are reproduced
    rebuilt_statement_ids = [s.id for s in target_graph.all_statements()]
    assert rebuilt_statement_ids == initial_statement_ids

    for orig_rec in initial_vector_records:
        rebuilt_rec = target_vectors.get(orig_rec.entity_id)
        assert rebuilt_rec is not None
        assert rebuilt_rec.entity_id == orig_rec.entity_id
        assert rebuilt_rec.vector == orig_rec.vector
        assert rebuilt_rec.namespace == orig_rec.namespace


def test_cli_rebuild_command(tmp_path, capsys):
    db_path = str(tmp_path / "cli_rebuild.db")
    kernel = KnowledgeGraphKernel.persistent(db_path)
    try:
        kernel.ingest(
            StatementCreate(
                subject=EntityCreate(label="Alice"),
                relation=RelationCreate(label="lives_in"),
                object=EntityCreate(label="City"),
                provenance=ProvenanceRecord(source="scene", confidence=0.9),
            )
        )
    finally:
        kernel.close()

    # Refuses without --namespace or --all-namespaces (KGK-8)
    exit_code_refuse = main(["--db", db_path, "rebuild", "--target", "graph"])
    assert exit_code_refuse == 1
    err_out = capsys.readouterr().err
    assert "Rebuild requires --namespace" in err_out

    # Asking for qdrant without --qdrant-url exits with error (KGK-7)
    exit_code_no_qdrant = main(["--db", db_path, "rebuild", "--target", "qdrant", "--all-namespaces"])
    assert exit_code_no_qdrant == 1
    err_out2 = capsys.readouterr().err
    assert "missing --qdrant-url" in err_out2

    # Succeeds with --all-namespaces
    exit_code_all = main(["--db", db_path, "rebuild", "--target", "graph", "--all-namespaces"])
    assert exit_code_all == 0

    # Succeeds with --namespace
    exit_code_ns = main(["--db", db_path, "rebuild", "--target", "graph", "--namespace", "global"])
    assert exit_code_ns == 0
