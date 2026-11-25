"""One reducer for graph migration, replay and historical reconstruction."""

from events.models import EventType, KnowledgeEvent
from graph.store import GraphStore
from models.entity import Entity
from models.relation import Relation
from models.statement import Statement, StatementStatus


def apply_graph_event(store: GraphStore, event: KnowledgeEvent) -> None:
    if event.event_type == EventType.ENTITY_CREATE:
        store.add_entity(Entity.model_validate(event.payload))
    elif event.event_type == EventType.RELATION_CREATE:
        store.add_relation(Relation.model_validate(event.payload))
    elif event.event_type == EventType.ASSERT:
        store.add_statement(Statement.model_validate(event.payload))
    elif event.event_type == EventType.PROVENANCE_ATTACH:
        statement = store.get_statement(event.target_id)
        if statement is not None and "reinforced_confidence" in event.payload:
            provenance = statement.provenance.model_copy(update={"confidence": event.payload["reinforced_confidence"]})
            store.update_statement(statement.model_copy(update={"provenance": provenance}))
    elif event.event_type in (EventType.RETRACT, EventType.SUPERSEDE):
        statement_id = event.target_id or event.payload.get("statement_id") or event.payload.get("old_statement_id")
        statement = store.get_statement(statement_id) if statement_id else None
        if statement is None:
            return
        updates = {"retraction_reason": event.reason}
        if event.event_type == EventType.RETRACT:
            updates.update(status=StatementStatus.RETRACTED, retracted_at=event.timestamp)
        else:
            updates.update(status=StatementStatus.SUPERSEDED, superseded_by=event.payload.get("new_statement_id"))
        store.update_statement(statement.model_copy(update=updates))
    elif event.event_type == EventType.ENTITY_MERGE:
        canonical_id = event.target_id or event.payload.get("canonical_id")
        for duplicate_id in event.payload.get("merged_ids", []):
            duplicate = store.get_entity(duplicate_id)
            if duplicate is not None:
                store.update_entity(
                    duplicate.model_copy(update={"merged_into": canonical_id, "updated_at": event.timestamp})
                )
            for statement in store.all_statements(status=StatementStatus.ACTIVE):
                if statement.namespace != event.namespace:
                    continue
                updates = {}
                if statement.subject_id == duplicate_id:
                    updates["subject_id"] = canonical_id
                if statement.object_id == duplicate_id:
                    updates["object_id"] = canonical_id
                if updates:
                    store.update_statement(statement.model_copy(update=updates))
