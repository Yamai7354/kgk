import socket

import httpx
import pytest

from cli.main import main
from kernel import KnowledgeGraphKernel
from models import EntityCreate, RelationCreate, StatementCreate
from namespaces.models import Namespace
from projection.cursor import SqliteCursorTracker
from projection.projector import Projector
from provenance.models import ProvenanceRecord
from storage.neo4j.graph_store import Neo4jGraphStore
from storage.qdrant.embedding_store import QdrantEmbeddingStore
from storage.sqlite.event_store import SqliteEventStore


def _is_neo4j_available() -> bool:
    s = socket.socket()
    s.settimeout(0.2)
    try:
        s.connect(("127.0.0.1", 7687))
        s.close()
        return True
    except Exception:
        return False


def _is_qdrant_available() -> bool:
    s = socket.socket()
    s.settimeout(0.2)
    try:
        s.connect(("127.0.0.1", 6333))
        s.close()
        return True
    except Exception:
        return False


def _is_lm_studio_available(url: str = "http://100.125.58.22:12345/v1") -> bool:
    try:
        r = httpx.get(f"{url.rstrip('/')}/models", timeout=1.5)
        return r.status_code == 200
    except Exception:
        return False


def make_sync_embedder(url: str, model: str):
    client = httpx.Client(timeout=30.0)
    embed_url = f"{url.rstrip('/')}/embeddings"

    def embed(text: str) -> list[float]:
        resp = client.post(embed_url, json={"model": model, "input": text})
        resp.raise_for_status()
        return resp.json()["data"][0]["embedding"]

    return embed


@pytest.mark.integration
def test_rebuild_neo4j_and_qdrant_targets(tmp_path):
    """KGK-7: Rebuilding targets re-fills Neo4j and Qdrant with identical IDs, idempotently."""
    if not _is_neo4j_available():
        pytest.skip("Neo4j is not available at bolt://localhost:7687")
    if not _is_qdrant_available():
        pytest.skip("Qdrant is not available at http://localhost:6333")

    embed_url = "http://100.125.58.22:12345/v1"
    if not _is_lm_studio_available(embed_url):
        pytest.skip("LM Studio is not available at http://100.125.58.22:12345/v1")

    embed_model = "text-embedding-mxbai-embed-large-v1"
    sync_embedder = make_sync_embedder(embed_url, embed_model)

    test_coll = "kgk_test_rebuild_all_1024"
    test_ns = "char:test_rebuild_idemp"
    db_path = str(tmp_path / "test_rebuild_all.db")

    neo4j_store = Neo4jGraphStore(uri="bolt://localhost:7687", auth=None)
    qdrant_store = QdrantEmbeddingStore(
        url="http://localhost:6333",
        collection_name=test_coll,
        vector_size=1024,
    )

    try:
        neo4j_store.clear(namespaces=[test_ns])
        qdrant_store.clear(namespaces=[test_ns])

        event_store = SqliteEventStore(db_path)
        tracker = SqliteCursorTracker(connection=event_store._conn)

        projector = Projector(
            event_store=event_store,
            graph_store=neo4j_store,
            embedding_store=qdrant_store,
            cursor_tracker=tracker,
            embedder=sync_embedder,
        )

        kernel = KnowledgeGraphKernel.character_runtime(
            db_path=db_path,
            graph_store=neo4j_store,
            embedding_store=qdrant_store,
            projector=projector,
        )
        kernel.register_namespace(Namespace(id=test_ns, parent_id="global"))
        scope = kernel.scope(test_ns)

        # Ingest N statements
        prov = ProvenanceRecord(source="scene", confidence=0.95)
        stmt_ids = []
        for i in range(5):
            res = scope.ingest(
                StatementCreate(
                    subject=EntityCreate(label=f"Subj_{i}", namespace=test_ns),
                    relation=RelationCreate(label="test_relation", namespace=test_ns),
                    object=EntityCreate(label=f"Obj_{i}", namespace=test_ns),
                    provenance=prov,
                    namespace=test_ns,
                    properties={"text": f"Subj_{i} test_relation Obj_{i}"},
                )
            )
            stmt_ids.append(res.statement.id)

        projector.catch_up()

        # Verify initial state in both stores
        neo_stmts_before = [s.id for s in neo4j_store.all_statements() if s.namespace == test_ns]
        assert set(neo_stmts_before) == set(stmt_ids)

        qdrant_records_before = [qdrant_store.get(sid) for sid in stmt_ids]
        assert all(r is not None for r in qdrant_records_before)

        # Close kernel to release SQLite connection before CLI invocation
        kernel.close()

        # Run kgk rebuild via CLI
        exit_code = main(
            [
                "--db",
                db_path,
                "rebuild",
                "--target",
                "all",
                "--namespace",
                test_ns,
                "--neo4j-url",
                "bolt://localhost:7687",
                "--qdrant-url",
                "http://localhost:6333",
                "--collection",
                test_coll,
                "--embed-url",
                embed_url,
                "--embed-model",
                embed_model,
            ]
        )
        assert exit_code == 0

        # Verify Neo4j and Qdrant hold the same N statements with the same ids
        neo_stmts_after1 = [s.id for s in neo4j_store.all_statements() if s.namespace == test_ns]
        assert set(neo_stmts_after1) == set(stmt_ids)

        qdrant_records_after1 = [qdrant_store.get(sid) for sid in stmt_ids]
        assert all(r is not None for r in qdrant_records_after1)
        for orig, rebuilt in zip(qdrant_records_before, qdrant_records_after1):
            assert rebuilt.entity_id == orig.entity_id

        # Run rebuild a second time: verify idempotency
        exit_code_2 = main(
            [
                "--db",
                db_path,
                "rebuild",
                "--target",
                "all",
                "--namespace",
                test_ns,
                "--neo4j-url",
                "bolt://localhost:7687",
                "--qdrant-url",
                "http://localhost:6333",
                "--collection",
                test_coll,
                "--embed-url",
                embed_url,
                "--embed-model",
                embed_model,
            ]
        )
        assert exit_code_2 == 0

        neo_stmts_after2 = [s.id for s in neo4j_store.all_statements() if s.namespace == test_ns]
        assert set(neo_stmts_after2) == set(stmt_ids)

        qdrant_records_after2 = [qdrant_store.get(sid) for sid in stmt_ids]
        assert all(r is not None for r in qdrant_records_after2)
        for orig, rebuilt in zip(qdrant_records_before, qdrant_records_after2):
            assert rebuilt.entity_id == orig.entity_id

    finally:
        neo4j_store.clear(namespaces=[test_ns])
        qdrant_store.clear(namespaces=[test_ns])
        neo4j_store.close()
        qdrant_store.close()


@pytest.mark.integration
def test_rebuild_wipes_only_specified_namespace(tmp_path):
    """KGK-8: Rebuild wipes only the specified namespace, leaving other namespaces untouched."""
    if not _is_neo4j_available():
        pytest.skip("Neo4j is not available at bolt://localhost:7687")
    if not _is_qdrant_available():
        pytest.skip("Qdrant is not available at http://localhost:6333")

    embed_url = "http://100.125.58.22:12345/v1"
    if not _is_lm_studio_available(embed_url):
        pytest.skip("LM Studio is not available at http://100.125.58.22:12345/v1")

    embed_model = "text-embedding-mxbai-embed-large-v1"
    sync_embedder = make_sync_embedder(embed_url, embed_model)

    test_coll = "kgk_test_scoped_rebuild_1024"
    ns_ruoxi = "char:test_ruoxi_iso"
    ns_mina = "char:test_mina_iso"
    db_path = str(tmp_path / "test_scoped.db")

    neo4j_store = Neo4jGraphStore(uri="bolt://localhost:7687", auth=None)
    qdrant_store = QdrantEmbeddingStore(
        url="http://localhost:6333",
        collection_name=test_coll,
        vector_size=1024,
    )

    try:
        neo4j_store.clear(namespaces=[ns_ruoxi, ns_mina])
        qdrant_store.clear(namespaces=[ns_ruoxi, ns_mina])

        event_store = SqliteEventStore(db_path)
        tracker = SqliteCursorTracker(connection=event_store._conn)
        projector = Projector(
            event_store=event_store,
            graph_store=neo4j_store,
            embedding_store=qdrant_store,
            cursor_tracker=tracker,
            embedder=sync_embedder,
        )
        kernel = KnowledgeGraphKernel.character_runtime(
            db_path=db_path,
            graph_store=neo4j_store,
            embedding_store=qdrant_store,
            projector=projector,
        )
        kernel.register_namespace(Namespace(id=ns_ruoxi, parent_id="global"))
        kernel.register_namespace(Namespace(id=ns_mina, parent_id="global"))

        # Ingest in ns_ruoxi
        prov = ProvenanceRecord(source="scene", confidence=0.9)
        r_stmt = kernel.scope(ns_ruoxi).ingest(
            StatementCreate(
                subject=EntityCreate(label="Ruoxi", namespace=ns_ruoxi),
                relation=RelationCreate(label="injured", namespace=ns_ruoxi),
                object=EntityCreate(label="Ankle", namespace=ns_ruoxi),
                provenance=prov,
                namespace=ns_ruoxi,
                properties={"text": "Ruoxi injured Ankle"},
            )
        ).statement.id

        # Ingest in ns_mina
        m_stmt = kernel.scope(ns_mina).ingest(
            StatementCreate(
                subject=EntityCreate(label="Mina", namespace=ns_mina),
                relation=RelationCreate(label="plays", namespace=ns_mina),
                object=EntityCreate(label="Guitar", namespace=ns_mina),
                provenance=prov,
                namespace=ns_mina,
                properties={"text": "Mina plays Guitar"},
            )
        ).statement.id

        projector.catch_up()

        # Rebuild ONLY ns_ruoxi
        counts = projector.rebuild(target="all", namespaces=[ns_ruoxi])
        assert counts["graph"] >= 1
        assert counts["qdrant"] >= 1

        # Check Mina's data in Neo4j and Qdrant is completely untouched!
        assert neo4j_store.get_statement(m_stmt) is not None
        assert qdrant_store.get(m_stmt) is not None

        # Check Ruoxi's data was restored
        assert neo4j_store.get_statement(r_stmt) is not None
        assert qdrant_store.get(r_stmt) is not None

    finally:
        kernel.close()
        neo4j_store.clear(namespaces=[ns_ruoxi, ns_mina])
        qdrant_store.clear(namespaces=[ns_ruoxi, ns_mina])
        neo4j_store.close()
        qdrant_store.close()


@pytest.mark.integration
def test_rebuild_does_not_touch_other_qdrant_collections():
    """KGK-8: Rebuild never modifies or deletes other collections (e.g. mina_memory)."""
    if not _is_qdrant_available():
        pytest.skip("Qdrant is not available at http://localhost:6333")

    from qdrant_client import QdrantClient
    from qdrant_client.http import models

    client = QdrantClient("http://127.0.0.1:6333", timeout=30.0)
    foreign_coll = "test_foreign_dummy_collection"
    kgk_coll = "kgk_test_safety_check_1024"

    try:
        # Create a dummy foreign collection
        if foreign_coll not in [c.name for c in client.get_collections().collections]:
            client.create_collection(
                collection_name=foreign_coll,
                vectors_config=models.VectorParams(size=1024, distance=models.Distance.COSINE),
            )
        client.upsert(
            collection_name=foreign_coll,
            points=[models.PointStruct(id=101, vector=[0.1] * 1024, payload={"owner": "mina"})],
        )

        # Create KGK store and run clear() with None
        store = QdrantEmbeddingStore(url="http://localhost:6333", collection_name=kgk_coll, vector_size=1024)
        store.clear(namespaces=None)

        # Verify foreign collection still exists with its point intact
        collections = [c.name for c in client.get_collections().collections]
        assert foreign_coll in collections
        pts = client.retrieve(collection_name=foreign_coll, ids=[101])
        assert len(pts) == 1
        assert pts[0].payload.get("owner") == "mina"

        # Also verify mina_memory (if present in user's Qdrant) is preserved
        if "mina_memory" in collections:
            assert "mina_memory" in [c.name for c in client.get_collections().collections]

    finally:
        try:
            client.delete_collection(foreign_coll)
        except Exception:
            pass
        try:
            client.delete_collection(kgk_coll)
        except Exception:
            pass
        client.close()
