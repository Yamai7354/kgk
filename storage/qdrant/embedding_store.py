"""Qdrant vector store implementing the EmbeddingStore protocol with namespace filtering."""

from __future__ import annotations

import uuid
from typing import Any

try:
    from qdrant_client import QdrantClient
    from qdrant_client.http import models
except ImportError:
    QdrantClient = None
    models = None

from embeddings.store import EmbeddingRecord, SimilarityResult


class QdrantEmbeddingStore:
    """Persistent Qdrant-backed implementation of the EmbeddingStore protocol.

    Enforces mandatory namespace filtering at the store boundary so character memories
    never leak across namespaces.
    """

    def __init__(
        self,
        url: str | None = None,
        *,
        collection_name: str = "kgk_mxbai_1024",
        vector_size: int = 1024,
        client: Any | None = None,
    ) -> None:
        if QdrantClient is None:
            raise ImportError(
                "qdrant-client is required for QdrantEmbeddingStore. Install knowledge-graph-kernel[qdrant]."
            )

        self.collection_name = collection_name
        self.vector_size = vector_size

        if client is not None:
            self._client = client
        elif url is not None:
            if url.startswith("http://localhost:"):
                url = url.replace("http://localhost:", "http://127.0.0.1:", 1)
            elif url.startswith("https://localhost:"):
                url = url.replace("https://localhost:", "https://127.0.0.1:", 1)
            self._client = QdrantClient(url=url, timeout=30.0)
        else:
            self._client = QdrantClient(":memory:")

        self._init_collection()

    def _init_collection(self) -> None:
        collections = [c.name for c in self._client.get_collections().collections]
        if self.collection_name not in collections:
            self._client.create_collection(
                collection_name=self.collection_name,
                vectors_config=models.VectorParams(
                    size=self.vector_size,
                    distance=models.Distance.COSINE,
                ),
            )
            # Create payload indexes on namespace and character_id
            self._client.create_payload_index(
                collection_name=self.collection_name,
                field_name="namespace",
                field_schema=models.PayloadSchemaType.KEYWORD,
            )
            self._client.create_payload_index(
                collection_name=self.collection_name,
                field_name="character_id",
                field_schema=models.PayloadSchemaType.KEYWORD,
            )

    def _point_id(self, entity_id: str) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_DNS, entity_id))

    def upsert(self, record: EmbeddingRecord) -> EmbeddingRecord:
        point_id = self._point_id(record.entity_id)
        payload = {
            "entity_id": record.entity_id,
            "namespace": record.namespace,
            "character_id": record.character_id,
            "kind": record.kind,
            "source": record.source,
            "statement_id": record.statement_id,
            "created_at": record.created_at,
            "model": record.model,
            **record.payload,
        }
        self._client.upsert(
            collection_name=self.collection_name,
            points=[
                models.PointStruct(
                    id=point_id,
                    vector=record.vector,
                    payload=payload,
                )
            ],
        )
        return record

    def get(self, entity_id: str) -> EmbeddingRecord | None:
        point_id = self._point_id(entity_id)
        points = self._client.retrieve(
            collection_name=self.collection_name,
            ids=[point_id],
            with_vectors=True,
            with_payload=True,
        )
        if not points:
            return None
        pt = points[0]
        payload = pt.payload or {}
        return EmbeddingRecord(
            entity_id=payload.get("entity_id", entity_id),
            vector=pt.vector if isinstance(pt.vector, list) else list(pt.vector),
            model=payload.get("model", "default"),
            namespace=payload.get("namespace", "global"),
            character_id=payload.get("character_id"),
            kind=payload.get("kind"),
            source=payload.get("source"),
            statement_id=payload.get("statement_id"),
            created_at=payload.get("created_at"),
            payload={
                k: v
                for k, v in payload.items()
                if k
                not in (
                    "entity_id",
                    "namespace",
                    "character_id",
                    "kind",
                    "source",
                    "statement_id",
                    "created_at",
                    "model",
                )
            },
        )

    def delete(self, entity_id: str) -> bool:
        point_id = self._point_id(entity_id)
        points = self._client.retrieve(collection_name=self.collection_name, ids=[point_id])
        if not points:
            return False
        self._client.delete(
            collection_name=self.collection_name,
            points_selector=models.PointIdsList(points=[point_id]),
        )
        return True

    def search(
        self,
        query_vector: list[float],
        *,
        namespaces: str | list[str],
        top_k: int = 10,
    ) -> list[SimilarityResult]:
        ns_list = [namespaces] if isinstance(namespaces, str) else list(namespaces)
        if not ns_list:
            return []

        query_filter = models.Filter(
            must=[
                models.FieldCondition(
                    key="namespace",
                    match=models.MatchAny(any=ns_list),
                )
            ]
        )

        response = self._client.query_points(
            collection_name=self.collection_name,
            query=query_vector,
            query_filter=query_filter,
            limit=top_k,
            with_payload=True,
        )

        results = []
        for point in response.points:
            eid = point.payload.get("entity_id") if point.payload else str(point.id)
            results.append(SimilarityResult(entity_id=eid, score=point.score))
        return results

    def clear(self, namespaces: list[str] | str | None = None) -> None:
        """Clear points belonging to namespaces, or clear and recreate this collection."""
        if namespaces is not None:
            ns_list = [namespaces] if isinstance(namespaces, str) else list(namespaces)
            if not ns_list:
                return
            self._client.delete(
                collection_name=self.collection_name,
                points_selector=models.FilterSelector(
                    filter=models.Filter(
                        must=[
                            models.FieldCondition(
                                key="namespace",
                                match=models.MatchAny(any=ns_list),
                            )
                        ]
                    )
                ),
            )
            return

        try:
            self._client.delete_collection(self.collection_name)
        except Exception:
            pass
        self._init_collection()

    def close(self) -> None:
        if hasattr(self._client, "close"):
            self._client.close()
