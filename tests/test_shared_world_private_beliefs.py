import pytest

from epistemic.models import EpistemicStatus
from kernel import KnowledgeGraphKernel
from models import EntityCreate, RelationCreate, StatementCreate
from namespaces import Namespace, NamespaceAccessError
from provenance.models import ProvenanceRecord


def test_shared_world_entities_and_private_character_beliefs():
    kernel = KnowledgeGraphKernel()

    # 1. Register namespace hierarchy:
    # world:arcadia (parent) -> char:ruoxi (child), char:mina (child)
    world_ns = Namespace(id="world:arcadia", description="Shared world")
    kernel.register_namespace(world_ns)

    ruoxi_ns = Namespace(id="char:ruoxi", parent_id="world:arcadia", description="Ruoxi's private mind")
    kernel.register_namespace(ruoxi_ns)

    mina_ns = Namespace(id="char:mina", parent_id="world:arcadia", description="Mina's private mind")
    kernel.register_namespace(mina_ns)

    prov = ProvenanceRecord(source="seed", confidence=0.9)

    # 2. Ingest shared entity in world:arcadia
    fountain_res = kernel.ingest(
        StatementCreate(
            subject=EntityCreate(label="The Fountain", type="Place"),
            relation=RelationCreate(label="located_in"),
            object=EntityCreate(label="Central Square", type="Place"),
            namespace="world:arcadia",
            provenance=prov,
        )
    )
    fountain = fountain_res.subject
    assert fountain.namespace == "world:arcadia"

    # 3. Ruoxi ingests private belief about The Fountain
    ruoxi_belief_res = kernel.ingest(
        StatementCreate(
            subject=fountain,  # Points at parent entity
            relation=RelationCreate(label="is_perceived_as"),
            object=EntityCreate(label="Peaceful Sanctuary"),
            namespace="char:ruoxi",
            epistemic_status=EpistemicStatus.BELIEF,
            provenance=ProvenanceRecord(source="scene", confidence=0.95),
        )
    )
    assert ruoxi_belief_res.statement.namespace == "char:ruoxi"

    # 4. Mina ingests private belief about The Fountain
    mina_belief_res = kernel.ingest(
        StatementCreate(
            subject=fountain,  # Points at parent entity
            relation=RelationCreate(label="is_perceived_as"),
            object=EntityCreate(label="Cursed Monument"),
            namespace="char:mina",
            epistemic_status=EpistemicStatus.BELIEF,
            provenance=ProvenanceRecord(source="scene", confidence=0.8),
        )
    )
    assert mina_belief_res.statement.namespace == "char:mina"

    # 5. Ruoxi recalls about The Fountain
    ruoxi_recall = kernel.query_scoped(subject_id=fountain.id, namespaces="char:ruoxi")
    ruoxi_statement_ids = {r.statement.id for r in ruoxi_recall}
    # Should see the world fact (located_in Central Square) AND Ruoxi's belief
    assert fountain_res.statement.id in ruoxi_statement_ids
    assert ruoxi_belief_res.statement.id in ruoxi_statement_ids
    # Ruoxi MUST NOT see Mina's belief!
    assert mina_belief_res.statement.id not in ruoxi_statement_ids

    # 6. Mina recalls about The Fountain
    mina_recall = kernel.query_scoped(subject_id=fountain.id, namespaces="char:mina")
    mina_statement_ids = {r.statement.id for r in mina_recall}
    # Should see the world fact AND Mina's belief
    assert fountain_res.statement.id in mina_statement_ids
    assert mina_belief_res.statement.id in mina_statement_ids
    # Mina MUST NOT see Ruoxi's belief!
    assert ruoxi_belief_res.statement.id not in mina_statement_ids

    # 7. Sibling entity reuse is BLOCKED
    # Ingest private entity for Ruoxi
    secret_diary_res = kernel.ingest(
        StatementCreate(
            subject=EntityCreate(label="Ruoxi's Diary", type="Item"),
            relation=RelationCreate(label="contains"),
            object=EntityCreate(label="Secret Code"),
            namespace="char:ruoxi",
            provenance=prov,
        )
    )
    diary_entity = secret_diary_res.subject

    # Mina cannot attach a statement to Ruoxi's private diary entity
    with pytest.raises((NamespaceAccessError, PermissionError)):
        kernel.ingest(
            StatementCreate(
                subject=diary_entity,  # Sibling entity!
                relation=RelationCreate(label="reads"),
                object=EntityCreate(label="Mina"),
                namespace="char:mina",
                provenance=prov,
            )
        )
