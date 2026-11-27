import pytest

from models import EntityCreate, RelationCreate, StatementCreate


def test_entity_aliasing_and_resolution(kgk, provenance):
    # Ingest Mina
    mina = kgk.ingest(
        StatementCreate(
            subject=EntityCreate(label="Mina"),
            relation=RelationCreate(label="role"),
            object=EntityCreate(label="Lead"),
            provenance=provenance,
        )
    ).subject

    # Alias Mina Park -> Mina
    kgk.entities.alias(mina.id, "Mina Park")

    # Resolve by alias
    res = kgk.entities.resolve("Mina Park")
    assert res is not None
    assert res.entity.id == mina.id
    assert res.match_type == "alias"

    # Ingesting with alias "Mina Park" automatically reuses canonical Mina entity
    ingest_res = kgk.ingest(
        StatementCreate(
            subject=EntityCreate(label="Mina Park"),
            relation=RelationCreate(label="skill"),
            object=EntityCreate(label="Piano"),
            provenance=provenance,
        )
    )
    assert ingest_res.subject.id == mina.id


def test_multi_hop_entity_merge_resolution(kgk, provenance):
    # Entities A, B, C
    ea = kgk.ingest(
        StatementCreate(
            subject=EntityCreate(label="Node A"),
            relation=RelationCreate(label="link"),
            object=EntityCreate(label="X"),
            provenance=provenance,
        )
    ).subject

    eb = kgk.ingest(
        StatementCreate(
            subject=EntityCreate(label="Node B"),
            relation=RelationCreate(label="link"),
            object=EntityCreate(label="Y"),
            provenance=provenance,
        )
    ).subject

    ec = kgk.ingest(
        StatementCreate(
            subject=EntityCreate(label="Node C"),
            relation=RelationCreate(label="link"),
            object=EntityCreate(label="Z"),
            provenance=provenance,
        )
    ).subject

    # Merge A -> B, then B -> C
    kgk.entities.merge(eb.id, [ea.id])
    kgk.entities.merge(ec.id, [eb.id])

    # Resolving A should resolve directly to C
    res_a = kgk.entities.resolve(ea.id)
    assert res_a is not None
    assert res_a.entity.id == ec.id
    assert res_a.match_type == "canonical_merge"

    # Resolving B should resolve directly to C
    res_b = kgk.entities.resolve(eb.id)
    assert res_b is not None
    assert res_b.entity.id == ec.id


def test_entity_merge_cycle_rejection(kgk, provenance):
    ea = kgk.ingest(
        StatementCreate(
            subject=EntityCreate(label="Alpha"),
            relation=RelationCreate(label="link"),
            object=EntityCreate(label="1"),
            provenance=provenance,
        )
    ).subject

    eb = kgk.ingest(
        StatementCreate(
            subject=EntityCreate(label="Beta"),
            relation=RelationCreate(label="link"),
            object=EntityCreate(label="2"),
            provenance=provenance,
        )
    ).subject

    # Merge Beta -> Alpha
    kgk.entities.merge(ea.id, [eb.id])

    # Attempt merging Alpha -> Beta (must be rejected)
    with pytest.raises(ValueError, match="Cycle detected|already merged"):
        kgk.entities.merge(eb.id, [ea.id])


def test_ensure_entity_parent_child_and_rebuild(tmp_path):
    """KGK-9: ensure_entity resolves entities through scope's own namespace + parent.

    Maintains identical ID before and after rebuild without creating duplicates in child.
    """
    from kernel import KnowledgeGraphKernel
    from namespaces.models import Namespace
    from projection.cursor import SqliteCursorTracker
    from projection.projector import Projector

    db_path = str(tmp_path / "ensure_entity_test.db")
    kernel = KnowledgeGraphKernel.persistent(db_path)
    try:
        kernel.register_namespace(Namespace(id="world:apartment", parent_id="global"))
        kernel.register_namespace(Namespace(id="char:ruoxi", parent_id="world:apartment"))

        world_scope = kernel.scope("world:apartment")
        child_scope = kernel.scope("char:ruoxi")

        # 1. Create entity in parent namespace via ensure_entity
        randy_parent = world_scope.ensure_entity(label="Randy", type="person")
        assert randy_parent.id is not None
        assert randy_parent.namespace == "world:apartment"

        # 2. Child scope resolves entity from parent and DOES NOT duplicate it
        randy_child = child_scope.ensure_entity(label="Randy", type="person")
        assert randy_child.id == randy_parent.id
        assert randy_child.namespace == "world:apartment"

        # 3. Ingestion in child referencing EntityCreate resolves to parent entity
        from models import RelationCreate, StatementCreate
        from provenance.models import ProvenanceRecord

        res = child_scope.ingest(
            StatementCreate(
                subject=EntityCreate(label="Randy", type="person"),
                relation=RelationCreate(label="cares_for"),
                object=EntityCreate(label="Ruoxi", type="person"),
                provenance=ProvenanceRecord(source="scene", confidence=0.9),
                namespace="char:ruoxi",
            )
        )
        assert res.subject.id == randy_parent.id
        assert res.statement.subject_id == randy_parent.id

        # 4. Projector rebuild must preserve the exact same entity id
        tracker = SqliteCursorTracker(connection=kernel.events._conn)
        projector = Projector(
            event_store=kernel.events,
            graph_store=kernel.store,
            cursor_tracker=tracker,
        )
        projector.rebuild(target="graph", namespaces=["world:apartment", "char:ruoxi"])

        # 5. After rebuild, ensure_entity returns identical id
        randy_after = world_scope.ensure_entity(label="Randy", type="person")
        assert randy_after.id == randy_parent.id

        randy_child_after = child_scope.ensure_entity(label="Randy", type="person")
        assert randy_child_after.id == randy_parent.id
    finally:
        kernel.close()


def test_neo4j_unlabelled_node_does_not_crash():
    """KGK-9 regression: Empty / unlabelled node in Neo4j does not crash all_entities() or get_entity()."""
    import socket

    s = socket.socket()
    s.settimeout(0.2)
    try:
        s.connect(("localhost", 7687))
        s.close()
    except Exception:
        pytest.skip("Neo4j is not available at bolt://localhost:7687")

    from storage.neo4j.graph_store import Neo4jGraphStore

    store = Neo4jGraphStore(uri="bolt://localhost:7687", auth=None)
    test_ns = "test:kgk9_repro"
    try:
        store.clear(namespaces=[test_ns])

        # Create a raw empty node with no label in Neo4j (simulating dangling reference)
        with store._driver.session(database=store.database) as session:
            session.run(
                "CREATE (e:Entity {id: 'dangling_node_kgk9', namespace: $ns})",
                {"ns": test_ns},
            ).consume()

        # all_entities() must gracefully skip the unlabelled node instead of raising KeyError: 'label'
        entities = store.all_entities()
        assert not any(e.id == "dangling_node_kgk9" for e in entities)

        # get_entity() returns None for node with no label
        assert store.get_entity("dangling_node_kgk9") is None
    finally:
        store.clear(namespaces=[test_ns])
        store.close()
