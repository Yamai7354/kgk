"""Tests for internal event-sourced statement lineage and cascade invalidation."""

from __future__ import annotations

from pathlib import Path

from kernel import KnowledgeGraphKernel
from models.entity import EntityCreate
from models.relation import RelationCreate
from models.statement import StatementCreate, StatementStatus
from namespaces import Namespace
from provenance.models import ProvenanceRecord


def _stmt(subj: str, rel: str, obj: str, *, namespace: str = "global", derived_from: list[str] | None = None) -> StatementCreate:
    return StatementCreate(
        subject=EntityCreate(label=subj, type="Entity"),
        relation=RelationCreate(label=rel),
        object=EntityCreate(label=obj, type="Entity"),
        provenance=ProvenanceRecord(source="test", confidence=0.9),
        namespace=namespace,
        derived_from=derived_from or [],
    )


def test_default_cascade_none_preserves_existing_behavior():
    k = KnowledgeGraphKernel()
    a = k.ingest(_stmt("Wagon", "status", "stolen")).statement
    b = k.ingest(_stmt("Mara", "suspects", "Compact", derived_from=[a.id])).statement

    res = k.retract(a.id, "miscounted")
    assert res.statement.status == StatementStatus.RETRACTED
    assert res.cascaded_flagged == []
    assert res.cascaded_retracted == []
    assert k.store.get_statement(b.id).status == StatementStatus.ACTIVE
    assert k.lineage.flag_status(b.id) is None


def test_multihop_flag_cascade_and_no_semantic_graph_pollution():
    k = KnowledgeGraphKernel()
    a = k.ingest(_stmt("Wagon", "status", "stolen")).statement
    b = k.ingest(_stmt("Mara", "hears", "theft", derived_from=[a.id])).statement
    c = k.ingest(_stmt("Mara", "infers", "sabotage", derived_from=[b.id])).statement

    # No synthetic derived_from statements were added to the semantic graph
    assert len(k.store.all_statements()) == 3

    res = k.retract(a.id, "clerical error", cascade="flag")
    assert res.cascaded_flagged == [b.id, c.id]
    assert k.lineage.flag_status(b.id)["status"] == "premise_invalidated"
    assert k.lineage.flag_status(c.id)["status"] == "premise_invalidated"
    # Statements remain ACTIVE when only flagged
    assert k.store.get_statement(b.id).status == StatementStatus.ACTIVE
    assert k.store.get_statement(c.id).status == StatementStatus.ACTIVE


def test_multi_premise_partial_invalidation_and_retract_cascade():
    k = KnowledgeGraphKernel()
    a = k.ingest(_stmt("EvidenceA", "shows", "clue1")).statement
    b = k.ingest(_stmt("EvidenceB", "shows", "clue2")).statement
    c = k.ingest(_stmt("Conclusion", "blames", "Guild", derived_from=[a.id, b.id])).statement
    d = k.ingest(_stmt("DirectDed", "implies", "lockdown", derived_from=[a.id])).statement

    res = k.retract(a.id, "forged", cascade="retract")
    # Single-premise child is soft-retracted (never deleted)
    assert res.cascaded_retracted == [d.id]
    assert k.store.get_statement(d.id).status == StatementStatus.RETRACTED
    # Multi-premise child is flagged partial_premise_invalidated, NOT retracted
    assert res.cascaded_flagged == [c.id]
    assert k.store.get_statement(c.id).status == StatementStatus.ACTIVE
    assert k.lineage.flag_status(c.id)["status"] == "partial_premise_invalidated"


def test_cycle_safety():
    k = KnowledgeGraphKernel()
    a = k.ingest(_stmt("X", "rel", "Y")).statement
    b = k.ingest(_stmt("Y", "rel", "Z", derived_from=[a.id])).statement
    # Manually introduce a reverse edge to simulate a cycle in lineage
    k.lineage.link(a.id, [b.id])

    res = k.retract(a.id, "cycle test", cascade="flag")
    assert res.cascaded_flagged == [b.id]


def test_namespace_boundary_is_not_crossed():
    k = KnowledgeGraphKernel()
    k.register_namespace(Namespace(id="world:w1"))
    k.register_namespace(Namespace(id="char:c1", parent_id="world:w1"))

    world_fact = k.ingest(_stmt("Gate", "state", "open", namespace="world:w1")).statement
    private_belief = k.ingest(
        _stmt("NPC", "believes", "gate_open", namespace="char:c1", derived_from=[world_fact.id])
    ).statement

    res = k.retract(world_fact.id, "gate closed", namespace="world:w1", cascade="retract")
    assert private_belief.id in res.boundary_skipped
    assert res.cascaded_retracted == []
    assert res.cascaded_flagged == []
    assert k.store.get_statement(private_belief.id).status == StatementStatus.ACTIVE
    assert k.lineage.flag_status(private_belief.id) is None


def test_sqlite_persistence_and_restart_restore(tmp_path: Path):
    db_file = tmp_path / "lineage_test.db"
    k1 = KnowledgeGraphKernel.persistent(str(db_file))
    try:
        a = k1.ingest(_stmt("Beacon", "state", "dark")).statement
        b = k1.ingest(_stmt("Harbor", "risk", "high", derived_from=[a.id])).statement
        k1.retract(a.id, "repaired", cascade="flag")
        assert k1.lineage.flag_status(b.id)["status"] == "premise_invalidated"
    finally:
        k1.close()

    k2 = KnowledgeGraphKernel.persistent(str(db_file))
    try:
        assert k2.lineage.premises(b.id) == [a.id]
        assert k2.lineage.dependents(a.id) == [b.id]
        assert k2.lineage.flag_status(b.id)["status"] == "premise_invalidated"
    finally:
        k2.close()
