"""Neo4j graph store implementing the GraphStore protocol for KGK."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

try:
    import neo4j
    from neo4j import GraphDatabase
except ImportError:
    neo4j = None
    GraphDatabase = None

from models.entity import Entity
from models.relation import Relation
from models.statement import EpistemicStatus, Statement, StatementStatus
from provenance.models import ProvenanceRecord


class Neo4jGraphStore:
    """Persistent Neo4j-backed implementation of the GraphStore protocol."""

    def __init__(
        self,
        uri: str = "bolt://localhost:7687",
        auth: tuple[str, str] | None = None,
        database: str = "neo4j",
        *,
        driver: Any | None = None,
    ) -> None:
        if GraphDatabase is None:
            raise ImportError("neo4j driver is required for Neo4jGraphStore. Install knowledge-graph-kernel[neo4j].")

        if uri.startswith("bolt://localhost:"):
            uri = uri.replace("bolt://localhost:", "bolt://127.0.0.1:", 1)
        elif uri.startswith("neo4j://localhost:"):
            uri = uri.replace("neo4j://localhost:", "neo4j://127.0.0.1:", 1)

        self.uri = uri
        self.database = database
        if driver is not None:
            self._driver = driver
            self._owns_driver = False
        else:
            self._driver = GraphDatabase.driver(uri, auth=auth)
            self._owns_driver = True

        self._init_schema()

    def _init_schema(self) -> None:
        statements = [
            "CREATE CONSTRAINT entity_id_unique IF NOT EXISTS FOR (e:Entity) REQUIRE e.id IS UNIQUE",
            "CREATE INDEX entity_namespace_idx IF NOT EXISTS FOR (e:Entity) ON (e.namespace)",
            "CREATE INDEX statement_id_idx IF NOT EXISTS FOR ()-[r:STATEMENT]-() ON (r.id)",
            "CREATE INDEX statement_namespace_idx IF NOT EXISTS FOR ()-[r:STATEMENT]-() ON (r.namespace)",
            "CREATE INDEX relation_def_id_idx IF NOT EXISTS FOR (r:RelationDef) ON (r.id)",
        ]
        with self._driver.session(database=self.database) as session:
            for stmt in statements:
                try:
                    session.run(stmt).consume()
                except Exception:
                    # Ignore unsupported syntax on specific Neo4j community/test mocks
                    pass

    def close(self) -> None:
        if self._owns_driver and self._driver:
            self._driver.close()

    def clear(self, namespaces: list[str] | str | None = None) -> None:
        """Wipe nodes and relationships, optionally restricted to specific namespaces."""
        with self._driver.session(database=self.database) as session:
            if namespaces is None:
                session.run("MATCH (n) DETACH DELETE n").consume()
            else:
                ns_list = [namespaces] if isinstance(namespaces, str) else list(namespaces)
                if not ns_list:
                    return
                session.run(
                    "MATCH ()-[r:STATEMENT]->() WHERE r.namespace IN $namespaces DELETE r",
                    {"namespaces": ns_list},
                ).consume()
                session.run(
                    "MATCH (e:Entity) WHERE e.namespace IN $namespaces DETACH DELETE e",
                    {"namespaces": ns_list},
                ).consume()
                session.run(
                    "MATCH (r:RelationDef) WHERE r.namespace IN $namespaces DETACH DELETE r",
                    {"namespaces": ns_list},
                ).consume()

    def add_entity(self, entity: Entity) -> Entity:
        query = """
        MERGE (e:Entity {id: $id})
        SET e.label = $label,
            e.type = $type,
            e.namespace = $namespace,
            e.properties_json = $properties_json,
            e.merged_into = $merged_into,
            e.created_at = $created_at,
            e.updated_at = $updated_at
        RETURN e
        """
        params = {
            "id": entity.id,
            "label": entity.label,
            "type": entity.type,
            "namespace": getattr(entity, "namespace", "global"),
            "properties_json": json.dumps(entity.properties),
            "merged_into": entity.merged_into,
            "created_at": entity.created_at.isoformat(),
            "updated_at": entity.updated_at.isoformat(),
        }
        with self._driver.session(database=self.database) as session:
            session.run(query, params).consume()
        return entity

    def get_entity(self, entity_id: str) -> Entity | None:
        query = "MATCH (e:Entity {id: $id}) RETURN e"
        with self._driver.session(database=self.database) as session:
            result = session.run(query, {"id": entity_id}).single()
            if not result:
                return None
            return self._node_to_entity(result["e"])

    def update_entity(self, entity: Entity) -> Entity:
        query = """
        MATCH (e:Entity {id: $id})
        SET e.label = $label,
            e.type = $type,
            e.namespace = $namespace,
            e.properties_json = $properties_json,
            e.merged_into = $merged_into,
            e.updated_at = $updated_at
        RETURN e
        """
        params = {
            "id": entity.id,
            "label": entity.label,
            "type": entity.type,
            "namespace": getattr(entity, "namespace", "global"),
            "properties_json": json.dumps(entity.properties),
            "merged_into": entity.merged_into,
            "updated_at": entity.updated_at.isoformat(),
        }
        with self._driver.session(database=self.database) as session:
            result = session.run(query, params).single()
            if not result:
                raise KeyError(f"Entity not found: {entity.id}")
        return entity

    def all_entities(self) -> list[Entity]:
        query = "MATCH (e:Entity) RETURN e ORDER BY e.id"
        with self._driver.session(database=self.database) as session:
            result = session.run(query)
            entities: list[Entity] = []
            for record in result:
                ent = self._node_to_entity(record["e"])
                if ent is not None:
                    entities.append(ent)
            return entities

    def add_relation(self, relation: Relation) -> Relation:
        query = """
        MERGE (r:RelationDef {id: $id})
        SET r.label = $label,
            r.type = $type,
            r.inverse_label = $inverse_label,
            r.namespace = $namespace,
            r.created_at = $created_at
        RETURN r
        """
        params = {
            "id": relation.id,
            "label": relation.label,
            "type": relation.type,
            "inverse_label": relation.inverse_label,
            "namespace": getattr(relation, "namespace", "global"),
            "created_at": relation.created_at.isoformat(),
        }
        with self._driver.session(database=self.database) as session:
            session.run(query, params).consume()
        return relation

    def get_relation(self, relation_id: str) -> Relation | None:
        query = "MATCH (r:RelationDef {id: $id}) RETURN r"
        with self._driver.session(database=self.database) as session:
            result = session.run(query, {"id": relation_id}).single()
            if not result:
                return None
            return self._node_to_relation(result["r"])

    def all_relations(self) -> list[Relation]:
        query = "MATCH (r:RelationDef) RETURN r ORDER BY r.id"
        with self._driver.session(database=self.database) as session:
            result = session.run(query)
            return [self._node_to_relation(record["r"]) for record in result]

    def add_statement(self, statement: Statement) -> Statement:
        query = """
        MERGE (s:Entity {id: $subject_id})
        MERGE (o:Entity {id: $object_id})
        MERGE (s)-[r:STATEMENT {id: $id}]->(o)
        SET r.relation_id = $relation_id,
            r.subject_id = $subject_id,
            r.object_id = $object_id,
            r.provenance_json = $provenance_json,
            r.namespace = $namespace,
            r.properties_json = $properties_json,
            r.status = $status,
            r.created_at = $created_at,
            r.retracted_at = $retracted_at,
            r.retraction_reason = $retraction_reason,
            r.superseded_by = $superseded_by,
            r.valid_from = $valid_from,
            r.valid_until = $valid_until,
            r.epistemic_status = $epistemic_status,
            r.source = $source,
            r.confidence = $confidence
        RETURN r, s.id AS subject_id, o.id AS object_id
        """
        params = {
            "id": statement.id,
            "subject_id": statement.subject_id,
            "relation_id": statement.relation_id,
            "object_id": statement.object_id,
            "provenance_json": statement.provenance.model_dump_json(),
            "namespace": statement.namespace,
            "properties_json": json.dumps(statement.properties),
            "status": statement.status.value,
            "created_at": statement.created_at.isoformat(),
            "retracted_at": statement.retracted_at.isoformat() if statement.retracted_at else None,
            "retraction_reason": statement.retraction_reason,
            "superseded_by": statement.superseded_by,
            "valid_from": statement.valid_from.isoformat() if statement.valid_from else None,
            "valid_until": statement.valid_until.isoformat() if statement.valid_until else None,
            "epistemic_status": statement.epistemic_status.value,
            "source": statement.provenance.source,
            "confidence": statement.provenance.confidence if statement.provenance.confidence is not None else 1.0,
        }
        with self._driver.session(database=self.database) as session:
            session.run(query, params).consume()
        return statement

    def get_statement(self, statement_id: str) -> Statement | None:
        query = """
        MATCH (s:Entity)-[r:STATEMENT {id: $id}]->(o:Entity)
        RETURN r, s.id AS subject_id, o.id AS object_id
        """
        with self._driver.session(database=self.database) as session:
            record = session.run(query, {"id": statement_id}).single()
            if not record:
                return None
            return self._rel_to_statement(record["r"], record["subject_id"], record["object_id"])

    def update_statement(self, statement: Statement) -> Statement:
        query = """
        MATCH (s:Entity)-[r:STATEMENT {id: $id}]->(o:Entity)
        SET r.subject_id = $subject_id,
            r.relation_id = $relation_id,
            r.object_id = $object_id,
            r.provenance_json = $provenance_json,
            r.namespace = $namespace,
            r.properties_json = $properties_json,
            r.status = $status,
            r.retracted_at = $retracted_at,
            r.retraction_reason = $retraction_reason,
            r.superseded_by = $superseded_by,
            r.valid_from = $valid_from,
            r.valid_until = $valid_until,
            r.epistemic_status = $epistemic_status,
            r.source = $source,
            r.confidence = $confidence
        RETURN r, s.id AS subject_id, o.id AS object_id
        """
        params = {
            "id": statement.id,
            "subject_id": statement.subject_id,
            "relation_id": statement.relation_id,
            "object_id": statement.object_id,
            "provenance_json": statement.provenance.model_dump_json(),
            "namespace": statement.namespace,
            "properties_json": json.dumps(statement.properties),
            "status": statement.status.value,
            "retracted_at": statement.retracted_at.isoformat() if statement.retracted_at else None,
            "retraction_reason": statement.retraction_reason,
            "superseded_by": statement.superseded_by,
            "valid_from": statement.valid_from.isoformat() if statement.valid_from else None,
            "valid_until": statement.valid_until.isoformat() if statement.valid_until else None,
            "epistemic_status": statement.epistemic_status.value,
            "source": statement.provenance.source,
            "confidence": statement.provenance.confidence if statement.provenance.confidence is not None else 1.0,
        }
        with self._driver.session(database=self.database) as session:
            result = session.run(query, params).single()
            if not result:
                raise KeyError(f"Statement not found: {statement.id}")
        return statement

    def statements_for_subject(
        self, subject_id: str, *, status: StatementStatus | None = StatementStatus.ACTIVE
    ) -> list[Statement]:
        query = """
        MATCH (s:Entity {id: $subject_id})-[r:STATEMENT]->(o:Entity)
        WHERE ($status IS NULL OR r.status = $status)
        RETURN r, s.id AS subject_id, o.id AS object_id
        ORDER BY r.created_at ASC
        """
        params = {"subject_id": subject_id, "status": status.value if status else None}
        with self._driver.session(database=self.database) as session:
            return [
                self._rel_to_statement(rec["r"], rec["subject_id"], rec["object_id"])
                for rec in session.run(query, params)
            ]

    def statements_for_object(
        self, object_id: str, *, status: StatementStatus | None = StatementStatus.ACTIVE
    ) -> list[Statement]:
        query = """
        MATCH (s:Entity)-[r:STATEMENT]->(o:Entity {id: $object_id})
        WHERE ($status IS NULL OR r.status = $status)
        RETURN r, s.id AS subject_id, o.id AS object_id
        ORDER BY r.created_at ASC
        """
        params = {"object_id": object_id, "status": status.value if status else None}
        with self._driver.session(database=self.database) as session:
            return [
                self._rel_to_statement(rec["r"], rec["subject_id"], rec["object_id"])
                for rec in session.run(query, params)
            ]

    def statements_by_relation(
        self, relation_id: str, *, status: StatementStatus | None = StatementStatus.ACTIVE
    ) -> list[Statement]:
        query = """
        MATCH (s:Entity)-[r:STATEMENT {relation_id: $relation_id}]->(o:Entity)
        WHERE ($status IS NULL OR r.status = $status)
        RETURN r, s.id AS subject_id, o.id AS object_id
        ORDER BY r.created_at ASC
        """
        params = {"relation_id": relation_id, "status": status.value if status else None}
        with self._driver.session(database=self.database) as session:
            return [
                self._rel_to_statement(rec["r"], rec["subject_id"], rec["object_id"])
                for rec in session.run(query, params)
            ]

    def all_statements(self, *, status: StatementStatus | None = None) -> list[Statement]:
        query = """
        MATCH (s:Entity)-[r:STATEMENT]->(o:Entity)
        WHERE ($status IS NULL OR r.status = $status)
        RETURN r, s.id AS subject_id, o.id AS object_id
        ORDER BY r.created_at ASC
        """
        params = {"status": status.value if status else None}
        with self._driver.session(database=self.database) as session:
            return [
                self._rel_to_statement(rec["r"], rec["subject_id"], rec["object_id"])
                for rec in session.run(query, params)
            ]

    def _node_to_entity(self, node: Any) -> Entity | None:
        props = dict(node)
        if "label" not in props or not props["label"] or "id" not in props or not props["id"]:
            return None
        return Entity(
            id=props["id"],
            label=props["label"],
            type=props.get("type", "Thing"),
            namespace=props.get("namespace", "global"),
            properties=json.loads(props.get("properties_json", "{}")),
            merged_into=props.get("merged_into"),
            created_at=datetime.fromisoformat(props["created_at"]) if props.get("created_at") else datetime.now(timezone.utc),
            updated_at=datetime.fromisoformat(props["updated_at"]) if props.get("updated_at") else datetime.now(timezone.utc),
        )

    def _node_to_relation(self, node: Any) -> Relation:
        props = dict(node)
        return Relation(
            id=props["id"],
            label=props["label"],
            type=props["type"],
            inverse_label=props.get("inverse_label"),
            namespace=props.get("namespace", "global"),
            created_at=datetime.fromisoformat(props["created_at"]),
        )

    def _rel_to_statement(self, rel: Any, subject_id: str, object_id: str) -> Statement:
        props = dict(rel)
        provenance = (
            ProvenanceRecord.model_validate_json(props["provenance_json"])
            if "provenance_json" in props
            else ProvenanceRecord(source=props.get("source", "unknown"), confidence=float(props.get("confidence", 1.0)))
        )
        return Statement(
            id=props["id"],
            subject_id=subject_id,
            relation_id=props["relation_id"],
            object_id=object_id,
            provenance=provenance,
            namespace=props.get("namespace", "global"),
            properties=json.loads(props.get("properties_json", "{}")),
            status=StatementStatus(props["status"]),
            created_at=datetime.fromisoformat(props["created_at"]),
            retracted_at=datetime.fromisoformat(props["retracted_at"]) if props.get("retracted_at") else None,
            retraction_reason=props.get("retraction_reason"),
            superseded_by=props.get("superseded_by"),
            valid_from=datetime.fromisoformat(props["valid_from"]) if props.get("valid_from") else None,
            valid_until=datetime.fromisoformat(props["valid_until"]) if props.get("valid_until") else None,
            epistemic_status=EpistemicStatus(props["epistemic_status"]),
        )
