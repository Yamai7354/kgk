# Mutation integrity and recovery

## Supported durable composition

Open durable local knowledge with `KnowledgeGraphKernel.persistent(db_path)`, then register namespaces with `register_namespace(...)` and give applications host-selected `scope(...)` capabilities. Public namespace/capability signatures are unchanged by AUD-01.

The built-in SQLite composition shares **one connection and one transaction** between its graph projection and event ledger. Kernel-wired ingestion, namespace registration, retraction, supersession, merge, alias and conflict operations join this boundary. Batch ingestion, including scoped batches, joins one outer transaction rather than committing each assertion independently.

On a mutation exception, SQLite rolls back both events and projection writes. The kernel also restores affected process-local namespace, lineage, alias and conflict indexes. A process exiting before commit leaves no partial committed mutation. A successful commit preserves the ledger and projection together. This is SQLite transaction integrity, not a claim that application-side external effects are transactional with KGK.

The default in-memory composition restores its built-in collections on failure but provides no process durability. Individually constructed same-file SQLite graph/event stores are joined when wired into a kernel. Custom stores, decorators and separate databases require an explicit host transaction composition; sharing compatible method names does not create a distributed transaction. Low-level administrative store writes and standalone services outside kernel wiring do not carry the kernel's mutation guarantee.

## Character-runtime composition (Neo4j + Qdrant)

`KnowledgeGraphKernel.character_runtime(...)` (K1, `f3af6ea`) uses a SQLite event store as the authority with a Neo4j graph store and Qdrant embedding store as projections. **The one-transaction guarantee above does not extend to Neo4j or Qdrant.** The event append is in SQLite; the graph write goes to Neo4j directly. After a failure, or when a projection is suspected to have drifted, rebuild it from the log:

```bash
kgk --db data/kgk.db rebuild --namespace char:ruoxi --include-parent --target all \
    --neo4j-url bolt://localhost:7687 --qdrant-url http://localhost:6333 --embed-url http://localhost:1234/v1
```

`rebuild` refuses to run without `--namespace` or `--all-namespaces`, wipes only the requested namespaces (KGK-8), refuses a target that has no store configured, and replays with the original IDs so a repeat is idempotent (KGK-7). `Projector.catch_up` applies only events after each target's cursor; a target that fails at an event logs a warning and stops advancing there.

`NamespaceScope.ensure_entity` (KGK-9) is not wrapped in `atomic_mutation`: it writes the entity and then appends its `ENTITY_CREATE` event.

## History and reconstruction

Graph migration, `replay()` and `as_known_at(...)` use one event reducer. Confidence reinforcement is restored from PROVENANCE_ATTACH, alongside assertion, retraction, supersession and merge state. Live retraction/merge timestamps match their authoritative events. SQLite history is read in append order (row insertion order), not sorted by producer timestamps; `as_known_at` applies its time cutoff without reordering the remaining history.

`replay()` returns a reconstructed in-memory graph **without switching the live kernel to in-memory storage**. Code that intentionally wants to replace the graph projection must use `migrate_to(...)`. This removes replay's former implicit storage replacement. Migration to a built-in target is transactional for that target and leaves the source kernel selected if reconstruction fails.

`migrate_to(...)` migrates a graph projection; it does not transfer the canonical ledger to a new database. Do not treat projection-only migration as a complete durable database migration or assume it creates cross-database atomicity. Target stores must be empty/appropriate for reconstruction.

Lineage, aliases and recorded conflict state are restored from knowledge events when opening a kernel. Source-registry definitions and relation-ontology configuration remain host configuration and must be supplied by the host where needed; restoring a recorded conflict is not re-registering its ontology.

## Historical compatibility

No event types or required public request fields changed. New reinforcement/retraction/supersession events carry optional full provenance records, and new alias events retain their source. Old payloads still replay. Fields that old events never recorded cannot be recovered retrospectively: legacy lineage uses explicitly limited source/time defaults rather than claiming the missing original metadata was retained.

AUD-01 does not repair databases that already contain unlogged projection writes from older releases. Replay can expose divergence but cannot invent a missing assertion event. Preserve an existing database and investigate any discrepancy before choosing a reconciliation; do not silently overwrite history or rebuild a live database during an upgrade.

## Observer/decorator handoff

Event-store `append` inside a mutation is now an **uncommitted write** until the outer transaction succeeds. A decorator must not publish an irreversible "committed" observation merely because inner `append` returned. AUD-04 adds an optional composition extension: the decorator exposes `transaction_store` and accepts `bind_mutation_boundary(boundary)`; kernel wiring coordinates the underlying store and supplies an `after_commit(callback)` notification boundary. Rollback discards notifications. Passive notification failures cannot change a successfully committed mutation into a failure.

Event Observer's updated KGK decorator uses this extension. Real persistent tests cover no observation before commit, no false observation after rollback, and observation failure after successful commit. Other custom/decorated compositions still require their own verification. An unbound standalone decorator assumes its inner `append` commits immediately; it is not supported around an independently managed outer transaction.

## Verification

`tests/test_mutation_integrity.py` covers failures before and after event append, projection failure after an event write, atomic batches, namespace rollback, reinforcement/replay equivalence, mixed lifecycle history, restart lineage/indexes, target migration rollback, legacy payloads/append ordering, and abrupt child-process exit before commit.

Run tests from the source root with `uv run python -m pytest`. The pytest configuration also adds the source root so the console entry point cannot silently test an installed `kernel.py` instead of this checkout. Use disposable databases and remove generated test state after verification.
