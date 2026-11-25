"""Failure and replay regressions against disposable persistent compositions."""

import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from events import EventType, KnowledgeEvent
from graph import InMemoryGraphStore
from kernel import KnowledgeGraphKernel
from models import EntityCreate, RelationCreate, StatementCreate
from namespaces import Namespace
from ontology.models import RelationDefinition
from provenance import ProvenanceRecord


def payload(subject="audit subject", object_="audit object", confidence=0.5):
    return StatementCreate(
        subject=EntityCreate(label=subject),
        relation=RelationCreate(label="audit relation"),
        object=EntityCreate(label=object_),
        provenance=ProvenanceRecord(source="synthetic-audit", confidence=confidence),
    )


def snapshot(store):
    return {
        name: sorted((item.model_dump(mode="json") for item in items), key=lambda x: x["id"])
        for name, items in (
            ("entities", store.all_entities()),
            ("relations", store.all_relations()),
            ("statements", store.all_statements()),
        )
    }


@pytest.mark.parametrize("after_append", [False, True])
@pytest.mark.parametrize("failure_type", [EventType.ENTITY_CREATE, EventType.RELATION_CREATE, EventType.ASSERT])
def test_ingestion_failure_rolls_back_graph_and_history(tmp_path, monkeypatch, failure_type, after_append):
    db = str(tmp_path / "failure.db")
    kernel = KnowledgeGraphKernel.persistent(db)
    original = kernel.events.append

    def fail(event):
        if event.event_type == failure_type:
            if after_append:
                original(event)
            raise OSError("synthetic ledger failure")
        return original(event)

    monkeypatch.setattr(kernel.events, "append", fail)
    try:
        with pytest.raises(OSError, match="synthetic ledger failure"):
            kernel.scope("global").ingest(payload())
        assert snapshot(kernel.store) == snapshot(InMemoryGraphStore())
        assert kernel.events.all_events() == []
        assert kernel.provenance.events == []
    finally:
        kernel.close()
    reopened = KnowledgeGraphKernel.persistent(db)
    try:
        assert snapshot(reopened.store) == snapshot(InMemoryGraphStore())
        assert reopened.events.all_events() == []
    finally:
        reopened.close()


@pytest.mark.parametrize(
    "operation,event_type",
    [
        ("reinforce", EventType.PROVENANCE_ATTACH),
        ("retract", EventType.RETRACT),
        ("supersede", EventType.SUPERSEDE),
        ("merge", EventType.ENTITY_MERGE),
        ("namespace", EventType.NAMESPACE_REGISTER),
    ],
)
def test_mutation_failure_preserves_prior_state(tmp_path, monkeypatch, operation, event_type):
    kernel = KnowledgeGraphKernel.persistent(str(tmp_path / "mutation.db"))
    try:
        first = kernel.ingest(payload())
        other = kernel.ingest(payload(subject="duplicate", object_="replacement"))
        before = snapshot(kernel.store)
        events_before = kernel.events.all_events()
        lineage_before = kernel.provenance.events
        original = kernel.events.append

        def fail(event):
            if event.event_type == event_type:
                raise OSError("synthetic ledger failure")
            return original(event)

        monkeypatch.setattr(kernel.events, "append", fail)
        with pytest.raises(OSError):
            if operation == "reinforce":
                kernel.ingest(payload())
            elif operation == "retract":
                kernel.retraction.retract(first.statement.id, "audit correction")
            elif operation == "supersede":
                kernel.retraction.supersede(first.statement.id, other.statement)
            elif operation == "merge":
                kernel.entities.merge(first.subject.id, [other.subject.id])
            else:
                kernel.register_namespace(Namespace(id="audit", parent_id="global"))
        assert snapshot(kernel.store) == before
        assert kernel.events.all_events() == events_before
        assert kernel.provenance.events == lineage_before
        assert kernel.namespaces.get("audit") is None
    finally:
        kernel.close()


def test_batch_failure_is_atomic(tmp_path):
    kernel = KnowledgeGraphKernel.persistent(str(tmp_path / "batch.db"))
    invalid = payload(subject="second").model_copy(update={"namespace": "missing"})
    try:
        with pytest.raises(KeyError):
            kernel.ingest_batch([payload(), invalid])
        assert kernel.store.all_statements() == []
        assert kernel.events.all_events() == []
        assert kernel.provenance.events == []
    finally:
        kernel.close()


def test_mixed_history_replays_exactly_after_restart_and_migration(tmp_path):
    db = str(tmp_path / "mixed.db")
    kernel = KnowledgeGraphKernel.persistent(db)
    try:
        first_payload = payload()
        first = kernel.ingest(first_payload)
        kernel.ingest(first_payload)
        assert kernel.store.get_statement(first.statement.id).provenance.confidence == 0.75
        second = kernel.ingest(payload(object_="replacement"))
        kernel.supersede(first.statement.id, second.statement, reason="corrected")
        duplicate = kernel.ingest(payload(subject="duplicate"))
        kernel.merge_entities(first.subject.id, [duplicate.subject.id])
        kernel.retract(second.statement.id, "withdrawn")
        lineage = kernel.provenance.events
        before = snapshot(kernel.store)
        assert snapshot(kernel.as_known_at(datetime.now(timezone.utc))) == before
    finally:
        kernel.close()
    kernel = KnowledgeGraphKernel.persistent(db)
    try:
        assert snapshot(kernel.store) == before
        assert kernel.provenance.events == lineage
        live_store = kernel.store
        assert snapshot(kernel.replay()) == before
        assert kernel.store is live_store
        assert snapshot(kernel.migrate_to(InMemoryGraphStore())) == before
    finally:
        kernel.close()


def test_process_exit_before_commit_leaves_no_partial_knowledge(tmp_path):
    db = str(tmp_path / "crash.db")
    script = """
import os, sys
from kernel import KnowledgeGraphKernel
from events import EventType
from models import StatementCreate
from provenance import ProvenanceRecord
k = KnowledgeGraphKernel.persistent(sys.argv[1])
append = k.events.append
def crash(event):
    result = append(event)
    if event.event_type == EventType.ASSERT:
        os._exit(17)
    return result
k.events.append = crash
k.ingest(StatementCreate(subject={"label": "audit"}, relation={"label": "test"},
                        object={"label": "crash"}, provenance=ProvenanceRecord(source="audit")))
"""
    result = subprocess.run(
        [sys.executable, "-c", script, db],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 17, result.stderr
    reopened = KnowledgeGraphKernel.persistent(db)
    try:
        assert snapshot(reopened.store) == snapshot(InMemoryGraphStore())
        assert reopened.events.all_events() == []
    finally:
        reopened.close()


def test_scoped_batch_rolls_back_entire_admission(tmp_path, monkeypatch):
    kernel = KnowledgeGraphKernel.persistent(str(tmp_path / "scoped-batch.db"))
    original = kernel.events.append
    assertions = 0

    def fail_second(event):
        nonlocal assertions
        if event.event_type == EventType.ASSERT:
            assertions += 1
            if assertions == 2:
                raise OSError("synthetic second assertion failure")
        return original(event)

    monkeypatch.setattr(kernel.events, "append", fail_second)
    try:
        with pytest.raises(OSError):
            kernel.scope("global").ingest_batch([payload(), payload(object_="second")])
        assert kernel.store.all_statements() == []
        assert kernel.events.all_events() == []
    finally:
        kernel.close()


def test_alias_conflict_and_lineage_indexes_reopen_from_history(tmp_path):
    db = str(tmp_path / "indexes.db")
    kernel = KnowledgeGraphKernel.persistent(db)
    try:
        kernel.ontology.register(RelationDefinition(label="audit relation", is_functional=True))
        first = kernel.ingest(payload())
        kernel.entities.alias(first.subject.id, "audit alias", source="audit-source")
        kernel.ingest(payload(object_="conflicting object"))
        conflict = kernel.conflicts.all_conflicts()[0]
        kernel.conflicts.resolve_by_authority(conflict.id)
        expected = kernel.conflicts.get_conflict(conflict.id)
    finally:
        kernel.close()
    kernel = KnowledgeGraphKernel.persistent(db)
    try:
        assert kernel.entities.resolve("audit alias").entity.id == first.subject.id
        assert kernel.conflicts.get_conflict(conflict.id) == expected
        assert kernel.provenance.lineage_for(first.statement.id)
    finally:
        kernel.close()


def test_projection_migration_failure_does_not_leave_partial_target(tmp_path, monkeypatch):
    from storage.sqlite import SqliteGraphStore

    kernel = KnowledgeGraphKernel()
    kernel.ingest(payload())
    original_store = kernel.store
    target = SqliteGraphStore(str(tmp_path / "target.db"))

    def fail(_statement):
        raise OSError("synthetic migration failure")

    monkeypatch.setattr(target, "add_statement", fail)
    try:
        with pytest.raises(OSError):
            kernel.migrate_to(target)
        assert snapshot(target) == snapshot(InMemoryGraphStore())
        assert kernel.store is original_store
    finally:
        target.close()


def test_legacy_reinforcement_replays_in_append_order(tmp_path):
    kernel = KnowledgeGraphKernel.persistent(str(tmp_path / "legacy.db"))
    try:
        first = kernel.ingest(payload())
        # Legacy payloads lack the optional full provenance record. Producer
        # timestamps are not the sequence authority for deterministic replay.
        kernel.events.append(
            KnowledgeEvent(
                event_type=EventType.PROVENANCE_ATTACH,
                target_id=first.statement.id,
                timestamp=datetime(2000, 1, 1, tzinfo=timezone.utc),
                payload={"source": "legacy", "reinforced_confidence": 0.75},
            )
        )
        assert kernel.replay().get_statement(first.statement.id).provenance.confidence == 0.75
    finally:
        kernel.close()


def test_projection_failure_rolls_back_retraction_event(tmp_path, monkeypatch):
    kernel = KnowledgeGraphKernel.persistent(str(tmp_path / "projection.db"))
    try:
        first = kernel.ingest(payload())
        before = kernel.events.all_events()

        def fail(_statement):
            raise OSError("synthetic projection failure")

        monkeypatch.setattr(kernel.store, "update_statement", fail)
        with pytest.raises(OSError):
            kernel.retract(first.statement.id, "audit")
        assert kernel.events.all_events() == before
        assert kernel.store.get_statement(first.statement.id).is_active
    finally:
        kernel.close()
