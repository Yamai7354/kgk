import socket

import pytest

from graph import InMemoryGraphStore
from models.entity import Entity
from models.relation import Relation
from models.statement import EpistemicStatus, Statement, StatementStatus
from provenance.models import ProvenanceRecord
from storage.sqlite.graph_store import SqliteGraphStore


def _is_neo4j_available() -> bool:
    s = socket.socket()
    s.settimeout(0.2)
    try:
        s.connect(("localhost", 7687))
        s.close()
        return True
    except Exception:
        return False


def _create_neo4j_store():
    from storage.neo4j.graph_store import Neo4jGraphStore
    store = Neo4jGraphStore(uri="bolt://localhost:7687", auth=None)
    store.clear()
    return store


@pytest.fixture(params=[
    "in_memory",
    "sqlite",
    pytest.param("neo4j", marks=pytest.mark.integration),
])
def graph_store(request, tmp_path):
    backend = request.param
    if backend == "in_memory":
        yield InMemoryGraphStore()
    elif backend == "sqlite":
        store = SqliteGraphStore(str(tmp_path / "contract.db"))
        yield store
        store.close()
    elif backend == "neo4j":
        if not _is_neo4j_available():
            pytest.skip("Neo4j is not available at bolt://localhost:7687")
        store = _create_neo4j_store()
        yield store
        store.clear()
        store.close()


def test_graph_store_crud_contract(graph_store):
    # 1. Entity CRUD
    e1 = Entity(label="Ruoxi", type="Person", namespace="world:city")
    e2 = Entity(label="Cafe", type="Place", namespace="world:city")
    graph_store.add_entity(e1)
    graph_store.add_entity(e2)

    assert graph_store.get_entity(e1.id) is not None
    assert graph_store.get_entity(e1.id).label == "Ruoxi"
    assert graph_store.get_entity(e2.id) is not None
    assert len(graph_store.all_entities()) >= 2

    updated_e1 = e1.model_copy(update={"label": "Ruoxi Chen"})
    graph_store.update_entity(updated_e1)
    assert graph_store.get_entity(e1.id).label == "Ruoxi Chen"

    # 2. Relation CRUD
    r1 = Relation(label="frequents", namespace="world:city")
    graph_store.add_relation(r1)
    assert graph_store.get_relation(r1.id) is not None
    assert len(graph_store.all_relations()) >= 1

    # 3. Statement CRUD & queries
    stmt = Statement(
        subject_id=e1.id,
        relation_id=r1.id,
        object_id=e2.id,
        provenance=ProvenanceRecord(source="scene", confidence=0.9),
        namespace="char:ruoxi",
        epistemic_status=EpistemicStatus.BELIEF,
    )
    graph_store.add_statement(stmt)

    fetched_stmt = graph_store.get_statement(stmt.id)
    assert fetched_stmt is not None
    assert fetched_stmt.subject_id == e1.id
    assert fetched_stmt.object_id == e2.id
    assert fetched_stmt.namespace == "char:ruoxi"
    assert fetched_stmt.epistemic_status == EpistemicStatus.BELIEF

    # Query statements for subject
    by_subj = graph_store.statements_for_subject(e1.id)
    assert len(by_subj) == 1
    assert by_subj[0].id == stmt.id

    # Query statements for object
    by_obj = graph_store.statements_for_object(e2.id)
    assert len(by_obj) == 1
    assert by_obj[0].id == stmt.id

    # Query statements by relation
    by_rel = graph_store.statements_by_relation(r1.id)
    assert len(by_rel) == 1
    assert by_rel[0].id == stmt.id

    # Update statement status (retraction)
    retracted = stmt.model_copy(update={"status": StatementStatus.RETRACTED, "retraction_reason": "left town"})
    graph_store.update_statement(retracted)

    # Active filter should return 0
    assert len(graph_store.statements_for_subject(e1.id, status=StatementStatus.ACTIVE)) == 0
    # None status returns all
    assert len(graph_store.statements_for_subject(e1.id, status=None)) == 1
