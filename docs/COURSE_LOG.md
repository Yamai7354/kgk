# KGK Course Log

## 2026-12-01 - APE retired; CRS is the character consumer

- **Previous understanding:** APE (Agent Personality Engine) was the character-side consumer of KGK.
- **New understanding:** APE's multi-agent design was retired in November 2026 and its repo became **CRS** (Character Runtime and Staging, `E:\ai\crs`). CRS uses the character-runtime composition with `char:<id>` / `world:<world_id>` namespaces. Older CRS logs keep the retired `ape.memory.*` scope names unchanged on purpose.
- **Effect:** Docs that named APE as an active consumer now name CRS. Historical entries below keep "APE".

## 2026-11-25 to 2026-11-27 - CW-1 storage: character-runtime composition (K0–K9)

- **Scale:** Project and cross-project (CRS).
- **Previous understanding:** KGK's durable composition was SQLite only, with every write inside one SQLite transaction.
- **Adjustment:** Added `KnowledgeGraphKernel.character_runtime(...)` (lean: no auto conflict resolution, consolidation or decay; enforced source tags `seed`/`scene`/`narrator`/`phone`), `Neo4jGraphStore` (Neo4j 5.26), `QdrantEmbeddingStore` (`kgk_mxbai_1024`), `Projector` with `SqliteCursorTracker`, and `kgk rebuild`. Child namespaces may reference parent-world entities. KGK-7/8/9 then made rebuild target-selectable and namespace-scoped and fixed entity resolution across parent/child scopes.
- **Boundary impact:** Neo4j and Qdrant are projections outside the SQLite transaction; the event log stays the authority and `rebuild` is the repair path.
- **Evidence:** `tests/test_character_runtime_kernel.py`, `test_graph_contract.py`, `test_projector_and_rebuild.py`, `test_rebuild_integration.py`, `test_qdrant_storage.py`, `test_shared_world_private_beliefs.py`, `test_provenance_sources.py`, `test_entity_resolution.py`. Commits `f3af6ea`, `b999877`, `68a2868`.
- **Documents:** Project Status, System Map, Integrity and Recovery, README, User Guide.

## 2026-10-18 - AUD-01 (committed 2026-11-25 as `a22cb96`): make event authority transactional and reproducible

- **Scale:** Project and cross-project handoff.
- **Previous understanding:** Persistent stores sharing a database filename were treated as a coherent durable authority, and replay was described as equivalent to the current graph.
- **Observed:** Independent commits allowed statements without ASSERT events. Confidence reinforcement, lineage and lifecycle timestamps were not reproduced completely; batches could commit only a prefix. The console test launcher could import an installed kernel copy.
- **Adjustment:** The built-in persistent composition now shares a transaction, kernel-wired mutations/batches roll back together, replay/historical views share one reducer, process-local history indexes restore on reopen, and tests select working source. Replay no longer replaces live storage implicitly.
- **Boundary impact:** Existing namespace/capability signatures remain unchanged. Optional provenance/source payload fields are additive. Observer must defer committed notifications until the enclosing transaction commits; custom stores/decorators do not inherit atomicity automatically.
- **Evidence:** Source-root failure/recovery regressions in `tests/test_mutation_integrity.py`; final verification is recorded in Project Status.
- **Documents:** `INTEGRITY_AND_RECOVERY.md`, System Map and Project Status.

## 2026-09-19 - Restore namespaces as the shared-memory boundary

- **Previous understanding:** The public v1 release described multi-tenant namespaces, but namespace registration lived only in memory and most interfaces could read or mutate knowledge without a namespace.
- **New understanding:** KGK is the shared durable knowledge authority. Applications retain admission and authentication policy, then use a host-issued KGK namespace capability for every supported knowledge operation.
- **Evidence or reason:** The public API, kernel convenience methods, pathfinding, temporal views, events, and storage access contained unscoped paths; namespace hierarchy disappeared on restart.
- **Effect on destination, route, ownership, or boundaries:** Namespace registration is now event-backed, SQLite composition restores it, application operations are capability-scoped, sibling access is rejected, and inherited parent knowledge is read-only through child capabilities.
- **Affected projects:** KGK directly. APE, MAP, Mina, Enterprise, and MAR integrations can adopt the scoped client boundary in later project-owned work.
