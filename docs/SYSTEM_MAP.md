# KGK System Map

## Responsibility

KGK turns admitted statements into durable, provenance-bearing knowledge and makes that knowledge retrievable within explicit namespace boundaries.

## Components

| Component | Responsibility |
|---|---|
| Namespace registry | Registered namespace hierarchy, inheritance, and writable state |
| Scoped capability | The supported application boundary for namespace-limited reads and writes |
| Ingestion | Entity/relation resolution, statement validation, deduplication, and event emission |
| Event store | Append-only authority for knowledge transitions and namespace registration |
| Graph store | Queryable projection of entities, relations, and statements (in-memory, SQLite, or Neo4j) |
| Embedding store | Derived vector index (in-memory or Qdrant, collection `kgk_mxbai_1024` by default) |
| Projector | Replays committed events onto graph and vector targets after a per-target cursor (`SqliteCursorTracker`); powers `catch_up` and `kgk rebuild` |
| Retrieval | Scoped lookup, hybrid search, neighborhoods, paths, temporal views, and formatting |
| Knowledge lifecycle | Conflict detection, retraction, supersession, consolidation, and provenance |
| Provenance sources | Source tags with baseline authority (`seed` 100, `scene` 80, `narrator` 60, `phone` 50); enforced in the character-runtime composition |
| HTTP and CLI adapters | Local interfaces that select a namespace scope before accessing knowledge; network hosts may bind selection to authentication through an authorizer callback |

## Flow

1. The host authenticates or otherwise identifies its caller.
2. The host selects a registered namespace capability for that caller.
3. The application decides which knowledge may be admitted and supplies provenance.
4. KGK validates the namespace boundary and commits knowledge events and graph changes in one mutation transaction in the built-in persistent SQLite composition.
5. Retrieval expands only the selected namespace’s permitted parent scope.
6. On restart, the namespace registry, lineage, aliases and recorded conflicts restore from history, and the graph projection reopens from the same durable SQLite composition. Host ontology/source definitions remain configuration.

## State and authority

The append-only event store is KGK’s history authority. The graph store is the current query projection; Neo4j and Qdrant targets track their position in the log with a cursor and can be wiped and rebuilt per namespace. Namespace registration is part of the durable knowledge history. Embeddings are derived indexes and may be rebuilt. Application databases remain authoritative for operational or business state that has not been promoted into KGK.

## External boundaries

Applications supply domain admission policy and a validated namespace selection. KGK supplies scoped durable knowledge operations. Transport authentication, user accounts, and business authorization remain with the composition host.

## Intended and current topology

There are three compositions:

- **Default** (`KnowledgeGraphKernel()`): in-memory, for tests.
- **Persistent** (`KnowledgeGraphKernel.persistent(db_path)`): durable namespace capabilities, history and graph writes share one SQLite transaction boundary.
- **Character runtime** (`KnowledgeGraphKernel.character_runtime(db_path, graph_store, embedding_store)`): SQLite event log as authority, Neo4j graph and Qdrant vector projections, conflict auto-resolution / consolidation / decay off, source tags enforced. This is what CRS (the character runtime that replaced APE) runs. Neo4j and Qdrant writes are not inside the SQLite transaction; `kgk rebuild` re-derives them from the log.

Child namespaces (for example `char:ruoxi`) may reference entities in their parent (`world:apartment`) but never in a sibling. AUD-04 verifies the updated transaction-aware Observer decorator with persistent KGK; the full agent/observation journey remains separate integration work. See [Mutation integrity and recovery](INTEGRITY_AND_RECOVERY.md) for supported composition and migration limits.
