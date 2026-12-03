# KGK Project Status

_Last checked against the code: 2026-12-03, at commit `68a2868` (2026-11-27)._

## Current position

KGK 1.1 supplies durable namespace registration, namespace-scoped application capabilities, a persistent SQLite composition, and (since the CW-1 storage work, K1–K9, 2026-11-25 to 11-27) a lean **character-runtime composition**: a SQLite event log as the authority, with Neo4j as the graph projection and Qdrant as the vector projection.

All of this is committed on the `character-runtime` branch; `main` is still at `257138d` (P0.1, 2026-11-25) and does not have AUD-01 or the storage work. AUD-01 (mutation integrity) was committed as `a22cb96`; it is no longer only in the working tree. None of it is a published release yet.

| Commit | Work |
|---|---|
| `a22cb96` | AUD-01: event authority and graph projection commit in one SQLite transaction (built-in persistent composition) |
| `c631457`, `21022b0` | K0: embedder evaluation tool (`tools/embedder_eval.py`), mxbai vs bge, isolated per loaded model |
| `f3af6ea` | K1–K6: `KnowledgeGraphKernel.character_runtime(...)`, `Neo4jGraphStore`, `QdrantEmbeddingStore`, `Projector` + `SqliteCursorTracker` + `kgk rebuild`, child namespaces may reference parent-world entities, source-tag authorities |
| `b999877` | Export `Projector`, `CursorTracker`, `SqliteCursorTracker`, `InMemoryCursorTracker` from the top-level `kgk` package (feature-001) |
| `68a2868` | KGK-7/8/9: `rebuild --target`, namespace-scoped wipe (refuses without `--namespace` or `--all-namespaces`), `ensure_entity` and entity resolution across parent/child scopes |

## Consumers

- **CRS** (`E:\ai\crs`, the character runtime that replaced APE in November 2026) is the live consumer. Its `apps/character_host/.../memory_wiring.py` builds `KnowledgeGraphKernel.character_runtime(...)` with `Neo4jGraphStore` and `QdrantEmbeddingStore`. Character memory lives in `char:<id>` under `world:<world_id>` (default `world:apartment`); DM mode uses `char:<id>_dm` / `world:dm_apartment` with its own log `data/kgk_dm.db`. Writes use the `scene` source tag. See CRS `docs/kgk-boundary.md`.
- Older CRS event logs still hold the retired APE hub scopes `ape.memory.*`. CRS deliberately leaves those stored names unchanged.
- **MAP** has a scoped KGK reference adapter (`map.<session_id>`); that MAP work is uncommitted in the MAP checkout.
- **MAR**'s `adapters.kgk` is still an illustrative placeholder `Protocol`, not a binding to this API. CRS talks to KGK directly, not through MAR's adapter.
- **Event Observer** wraps the event store through the AUD-04 decorator extension (see Integrity and Recovery).

## Character-runtime composition

`KnowledgeGraphKernel.character_runtime(db_path, graph_store, embedding_store, projector=None)`:

- SQLite event store at `db_path` is the authority; the kernel closes only that store.
- Conflict auto-resolution, consolidation and confidence decay are switched off by configuration (the code stays).
- Provenance sources are enforced: only `seed` (100), `scene` (80), `narrator` (60) and `phone` (50) are accepted; anything else is rejected.
- `catch_up(targets)` asks the projector to apply events after each target's cursor before recall.
- Neo4j 5.26 and Qdrant are optional extras (`knowledge-graph-kernel[neo4j]`, `[qdrant]`). The default Qdrant collection is `kgk_mxbai_1024`.

`kgk rebuild` wipes a target and replays it from event zero. It requires `--namespace <ns>` (optionally `--include-parent`) or `--all-namespaces`, takes `--target neo4j|qdrant|all|graph|embeddings`, and stops with an error when the requested target has no store configured (`--neo4j-url`, `--qdrant-url`, `--collection`, `--embed-url`, `--embed-model`, default `mxbai-embed-large-v1`).

## Known limits

- **Neo4j and Qdrant are outside the SQLite transaction.** AUD-01's one-transaction guarantee covers only the built-in SQLite composition. In the character-runtime composition the ingestion pipeline writes to Neo4j directly while the event goes to SQLite, so a failure can leave the projection ahead of or behind the log. `kgk rebuild` from the log is the repair path.
- `NamespaceScope.ensure_entity` (KGK-9) writes the entity to the graph store and then appends `ENTITY_CREATE` itself, outside `atomic_mutation`. A failure between the two leaves a graph entity with no event.
- CRS's playthrough reset of Neo4j/Qdrant namespaces has been tested against mocks, not the live stores (per CRS `current-state.md`).
- Source/ontology registry definitions remain host configuration. Legacy events missing full metadata cannot retroactively supply it.
- Authentication and assignment of capabilities remain host responsibilities.

## Evidence and uncertainty

- AUD-01: 80 tests passed at the time, including 19 integrity/recovery cases (see Integrity and Recovery).
- feature-001 (`b999877`) recorded 91 tests green. `68a2868` added `test_entity_resolution.py` and `test_rebuild_integration.py`; the full suite was **not re-run** for this status update.
- Disposable AUD-01 test folders remain under `.tmp/` (`aud01-before`, `aud01-after`, `aud01-debug`); cleanup was blocked by approval policy at the time. No live knowledge was used.
