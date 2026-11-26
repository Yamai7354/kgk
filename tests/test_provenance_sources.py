import pytest

from embeddings import InMemoryEmbeddingStore
from graph import InMemoryGraphStore
from kernel import KnowledgeGraphKernel
from models import EntityCreate, RelationCreate, StatementCreate
from provenance.models import DEFAULT_SOURCE_AUTHORITIES, ProvenanceRecord
from provenance.tracker import ProvenanceTracker


def test_provenance_sources_authority_assignment_and_validation():
    tracker = ProvenanceTracker(enforce_sources=True)

    # 1. Tests cover all four valid sources
    for src, expected_auth in [("seed", 100.0), ("scene", 80.0), ("narrator", 60.0), ("phone", 50.0)]:
        prov = ProvenanceRecord(source=src)
        assert prov.authority == expected_auth

        event = tracker.record_ingestion(f"stmt_{src}", prov)
        assert event.record.source == src
        assert event.record.authority == expected_auth

    # 2. An unknown source is rejected
    invalid_prov = ProvenanceRecord(source="unauthorized_source")
    with pytest.raises(ValueError, match="Unknown provenance source"):
        tracker.record_ingestion("stmt_invalid", invalid_prov)


def test_character_runtime_enforces_source_validation(tmp_path):
    db_path = str(tmp_path / "char_source_test.db")
    kernel = KnowledgeGraphKernel.character_runtime(
        db_path=db_path,
        graph_store=InMemoryGraphStore(),
        embedding_store=InMemoryEmbeddingStore(),
    )

    try:
        # All four character runtime sources succeed
        for src in ["seed", "scene", "narrator", "phone"]:
            res = kernel.ingest(
                StatementCreate(
                    subject=EntityCreate(label=f"Subject_{src}"),
                    relation=RelationCreate(label="is"),
                    object=EntityCreate(label="Valid"),
                    provenance=ProvenanceRecord(source=src),
                )
            )
            assert res.statement.provenance.source == src
            assert res.statement.provenance.authority == DEFAULT_SOURCE_AUTHORITIES[src]

        # Unknown source is rejected
        with pytest.raises(ValueError, match="Unknown provenance source"):
            kernel.ingest(
                StatementCreate(
                    subject=EntityCreate(label="Subject_bad"),
                    relation=RelationCreate(label="is"),
                    object=EntityCreate(label="Invalid"),
                    provenance=ProvenanceRecord(source="hallucinated_source"),
                )
            )
    finally:
        kernel.close()
