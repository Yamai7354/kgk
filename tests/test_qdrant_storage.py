import pytest

from embeddings.store import EmbeddingRecord, InMemoryEmbeddingStore
from storage.qdrant.embedding_store import QdrantEmbeddingStore


@pytest.mark.parametrize("store_cls", [InMemoryEmbeddingStore, lambda: QdrantEmbeddingStore(vector_size=4)])
def test_embedding_store_namespace_isolation(store_cls):
    store = store_cls()
    vec1 = [1.0, 0.0, 0.0, 0.0]

    # Ingest points into two different namespaces
    rec_ruoxi = EmbeddingRecord(
        entity_id="memory_ruoxi_1",
        vector=vec1,
        namespace="char:ruoxi",
        character_id="ruoxi",
        kind="memory",
    )
    rec_mina = EmbeddingRecord(
        entity_id="memory_mina_1",
        vector=vec1,  # Same semantic vector
        namespace="char:mina",
        character_id="mina",
        kind="memory",
    )

    store.upsert(rec_ruoxi)
    store.upsert(rec_mina)

    # Search filtered to char:ruoxi MUST ONLY return ruoxi's memory
    results_ruoxi = store.search(vec1, namespaces="char:ruoxi", top_k=10)
    assert len(results_ruoxi) == 1
    assert results_ruoxi[0].entity_id == "memory_ruoxi_1"
    assert not any(r.entity_id == "memory_mina_1" for r in results_ruoxi)

    # Search filtered to char:mina MUST ONLY return mina's memory
    results_mina = store.search(vec1, namespaces="char:mina", top_k=10)
    assert len(results_mina) == 1
    assert results_mina[0].entity_id == "memory_mina_1"
    assert not any(r.entity_id == "memory_ruoxi_1" for r in results_mina)

    # Search with multiple namespaces allowed
    results_both = store.search(vec1, namespaces=["char:ruoxi", "char:mina"], top_k=10)
    assert len(results_both) == 2
    ids = {r.entity_id for r in results_both}
    assert ids == {"memory_ruoxi_1", "memory_mina_1"}

    # Search with unrelated namespace returns nothing
    results_empty = store.search(vec1, namespaces="char:stranger", top_k=10)
    assert results_empty == []

    # Get & Delete checks
    fetched = store.get("memory_ruoxi_1")
    assert fetched is not None
    assert fetched.entity_id == "memory_ruoxi_1"
    assert fetched.namespace == "char:ruoxi"

    assert store.delete("memory_ruoxi_1") is True
    assert store.get("memory_ruoxi_1") is None
    assert store.delete("memory_ruoxi_1") is False

    if hasattr(store, "close"):
        store.close()
