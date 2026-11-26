from datetime import datetime, timedelta, timezone

import pytest

from conflicts.models import ConflictStatus
from embeddings import InMemoryEmbeddingStore
from graph import InMemoryGraphStore
from kernel import KnowledgeGraphKernel
from models import EntityCreate, RelationCreate, StatementCreate
from ontology.models import RelationDefinition
from provenance.models import ProvenanceRecord


def test_lean_character_runtime_composition(tmp_path):
    db_path = str(tmp_path / "test_character_events.db")
    graph_store = InMemoryGraphStore()
    embedding_store = InMemoryEmbeddingStore()

    kernel = KnowledgeGraphKernel.character_runtime(
        db_path=db_path,
        graph_store=graph_store,
        embedding_store=embedding_store,
    )

    try:
        # Ingest statement succeeds
        prov = ProvenanceRecord(source="seed", confidence=0.9)
        res = kernel.ingest(
            StatementCreate(
                subject=EntityCreate(label="Ruoxi", type="Person"),
                relation=RelationCreate(label="lives_in"),
                object=EntityCreate(label="Apartment", type="Place"),
                provenance=prov,
            )
        )
        assert res.statement.id is not None
        assert graph_store.get_statement(res.statement.id) is not None

        # Search succeeds
        results = kernel.retrieve.by_subject(res.subject.id)
        assert len(results) == 1
        assert results[0].statement.id == res.statement.id

        # Conflict auto-resolution is switched off:
        # Register functional relation (e.g. birthplace)
        kernel.ontology.register(
            RelationDefinition(
                id="rel:birthplace",
                label="birthplace",
                is_functional=True,
            )
        )
        s1 = kernel.ingest(
            StatementCreate(
                subject=res.subject,
                relation=RelationCreate(label="birthplace"),
                object=EntityCreate(label="CityA"),
                provenance=prov,
            )
        )
        s2 = kernel.ingest(
            StatementCreate(
                subject=res.subject,
                relation=RelationCreate(label="birthplace"),
                object=EntityCreate(label="CityB"),
                provenance=prov,
            )
        )
        # Verify both statements exist and no conflict was registered in conflicts manager
        assert kernel.conflicts.all_conflicts(status=ConflictStatus.OPEN) == []
        assert kernel.retrieve.get_statement(s1.statement.id) is not None
        assert kernel.retrieve.get_statement(s2.statement.id) is not None

        # Consolidation is disabled
        with pytest.raises(RuntimeError, match="consolidation is disabled"):
            kernel.merge_entities(res.subject.id, ["other-id"])

        # Confidence decay is disabled
        now = datetime.now(timezone.utc)
        stmt = kernel.ingest(
            StatementCreate(
                subject=res.subject,
                relation=RelationCreate(label="mood"),
                object=EntityCreate(label="Calm"),
                provenance=ProvenanceRecord(source="scene", confidence=0.85),
                properties={"half_life_seconds": 60.0},
            )
        ).statement
        # Effective confidence after 10 half lives is still 0.85 (no decay)
        future = now + timedelta(seconds=600)
        assert kernel.effective_confidence(stmt, as_of=future) == 0.85

    finally:
        kernel.close()
