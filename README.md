# Knowledge Graph Kernel (KGK) v1.1

[![Python](https://img.shields.io/badge/python-3.10%2B-blue.svg)]()
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)

> **"KGK owns the laws of knowledge. Applications own what the knowledge means."**

KGK is an event-sourced, bi-temporal, namespace-partitioned Knowledge Graph Kernel for durable AI agent memory, character lore, project graphs, and autonomous intelligence systems. Hosts authenticate callers and issue namespace capabilities; KGK enforces those capabilities across its supported knowledge operations.

## Project navigation

- [Project Charter](docs/PROJECT_CHARTER.md) — the destination and ownership boundary
- [Project Status](docs/PROJECT_STATUS.md) — intended versus current reality
- [System Map](docs/SYSTEM_MAP.md) — components, state, and cross-project flow
- [Course Log](docs/COURSE_LOG.md) — meaningful changes in project direction
- [Kernel Invariants](docs/KERNEL_INVARIANTS.md) — non-negotiable knowledge laws
- [Mutation Integrity and Recovery](docs/INTEGRITY_AND_RECOVERY.md) — transaction guarantees, rebuild, and limits
- [User and Developer Guide](docs/USER_GUIDE.md) — usage details

---

## 🌟 Key Capabilities

1. **Event-Sourced Primacy**: Append-only authoritative event ledger (`EventStore`) guarantees 100% deterministic replayability.
2. **Immutable Assertions & Soft Retractions**: Facts are never destructively erased; they are superseded or retracted with full lineage audit trails.
3. **Bi-Temporal Reasoning**: Distinguishes between real-world event validity (`as_of`) and system observation time (`as_known_at`).
4. **Epistemic Perspectives & Modalities**: Supports facts, hypotheses, beliefs, and rumors with authority-weighted truth resolution.
5. **Bayesian Deduplication & Confidence Decay**: Merges identical triples to reinforce confidence ($c = 1 - (1 - c_1)(1 - c_2)$) while decaying ephemeral assertions via exponential half-life models.
6. **Multi-Modal Hybrid Retrieval & Pathfinding**: Reciprocal Rank Fusion (RRF) over lexical keywords and dense vector embeddings, with multi-hop BFS pathfinding and LLM prompt context formatting (Markdown, Mermaid, JSON-LD).
7. **Document Drivers & Span Provenance**: Ingests raw text, markdown key-values, regex patterns, or JSON entity cards with character/line span citations.
8. **Storage Backends**: Ships with ephemeral In-Memory and persistent SQLite graph and event stores (one SQLite transaction for history and projection), plus optional Neo4j graph and Qdrant vector projections fed from the event log by a cursor-tracking `Projector` and rebuildable per namespace.
9. **Domain Client Layer**: High-level character canon clients (e.g. `MinaCanonClient`) demonstrate application-specific authority tiers.
10. **Durable Namespace Capabilities**: Registered namespace hierarchies survive restart, constrain reads and writes, and support deliberate parent inheritance without exposing sibling knowledge. Child namespaces may reference parent entities (e.g. a character's `char:ruoxi` referring to people and places in `world:apartment`).
11. **Character-Runtime Composition**: `KnowledgeGraphKernel.character_runtime(...)` is the lean composition CRS runs: SQLite event log as authority, Neo4j + Qdrant projections, enforced source tags (`seed`, `scene`, `narrator`, `phone`), and no automatic conflict resolution, consolidation or confidence decay.
12. **Event-Sourced Statement Lineage & Opt-In Cascade Invalidation**: `StatementCreate.derived_from` records derivation links internally via `EventType.LINEAGE_LINK` (zero synthetic `derived_from` edges in the semantic graph). `retract()` / `supersede()` support `cascade="none"` (default), `cascade="flag"` (`premise_invalidated` / `partial_premise_invalidated`), and `cascade="retract"` (soft-retract single/all-invalidated dependents within the same namespace). Cross-namespace dependents are skipped and reported in `boundary_skipped`.

---

## 🏛 Architecture

```text
                      APPLICATIONS & AGENTS
        ┌───────────────────────┼───────────────────────┐
   CRS characters          Mina Lore Agent         CLI Utility
 (character_runtime)    (clients.mina.Client)      (kgk CLI)
        │                       │                       │
        └───────────────────────┴───────────────────────┘
                                │
                    KnowledgeGraphKernel (v1.1)
                                │
   ┌────────────┬───────────────┼───────────────┬────────────┐
   ▼            ▼               ▼               ▼            ▼
 Events       Graph         Epistemic       Temporal      Storage
(Append-Only (Adjacency &   (Perspectives  (as_of vs    (SQLite /
 Ledger)      Traversal)     & Conflicts)   as_known_at) In-Memory /
                                                            Neo4j+Qdrant)
```

```mermaid
flowchart LR
    Ingest["StatementCreate (derived_from)"] --> Events["EventStore (LINEAGE_LINK)"]
    Events --> Lineage["LineageTracker (internal index)"]
    Retract["retract / supersede (cascade mode)"] -->|"none"| Single["Target statement only"]
    Retract -->|"flag"| Flag["PREMISE_INVALIDATED (same namespace)"]
    Retract -->|"retract"| Soft["Soft-retract all-invalid / flag partial"]
    Lineage --> Retract
    Retract -.->|"cross-namespace"| Skip["boundary_skipped (caller decides)"]
```

---

## 🚀 Quick Start

### Installation

```bash
# Clone and install in virtual environment
uv pip install -e .
```

### Basic Python Usage

```python
import kgk
from kgk import KnowledgeGraphKernel, Namespace, StatementCreate, ProvenanceRecord, EpistemicStatus

# 1. Open one durable local composition
kernel = KnowledgeGraphKernel.persistent("data/kgk.db")

# 2. Register once, then obtain a project-scoped capability
kernel.register_namespace(Namespace(id="project:crs", parent_id="global"))
crs_knowledge = kernel.scope("project:crs", actor="crs-runtime")

# 3. Ingest knowledge through that capability
result = crs_knowledge.ingest(
    StatementCreate(
        subject={"label": "CRS", "type": "Project", "namespace": "project:crs"},
        relation={"label": "owns", "namespace": "project:crs"},
        object={"label": "character meaning", "namespace": "project:crs"},
        provenance=ProvenanceRecord(source="creator_canon", authority=100, confidence=1.0),
        namespace="project:crs",
        epistemic_status=EpistemicStatus.FACT,
    )
)

# 4. Retrieval stays inside project:crs plus inherited parent knowledge
search_results = crs_knowledge.search_hybrid(query_text="character", top_k=5)
prompt_md = crs_knowledge.format_neighborhood(result.subject.id, format_type="markdown")
print(prompt_md)
kernel.close()
```

### Mina Character Canon Client

```python
from kgk import MinaCanonClient

client = MinaCanonClient()

# Record rumor vs creator canon
client.record_rumor("Mina", "birthplace", "Mars Colony")  # authority 20
client.assert_canon("Mina", "birthplace", "Neo-Tokyo")   # authority 100

# Conflict automatically resolves in favor of high-authority canon
profile = client.get_character_profile("Mina")
print(profile["canon_facts"]["birthplace"])  # ['Neo-Tokyo']

# Generate prompt context ready for LLM injection
context = client.build_llm_prompt_context("Mina", max_chars=1000)
```

---

## 💻 CLI Utility

The `kgk` command-line utility provides instant management over graphs:

```bash
# Register once, then use the same durable database and namespace
kgk --db data/kgk.db namespace project:crs
kgk --db data/kgk.db ingest -n project:crs -s "CRS" -r "owns" -o "character meaning"

# Hybrid Search
kgk --db data/kgk.db search -n project:crs -q "character"

# Path Finding
kgk --db data/kgk.db path -n project:crs --start <id1> --end <id2> --max-depth 3

# Replay & Verify Event Ledger
kgk --db data/kgk.db replay

# Wipe and rebuild Neo4j/Qdrant projections for one namespace from the event log
# (refuses without --namespace or --all-namespaces)
kgk --db data/kgk.db rebuild -n char:ruoxi --include-parent --target all \
    --neo4j-url bolt://localhost:7687 --qdrant-url http://localhost:6333 --embed-url http://localhost:1234/v1
```

### Character-runtime composition

```python
from kgk import KnowledgeGraphKernel
from storage.neo4j import Neo4jGraphStore              # pip install "knowledge-graph-kernel[neo4j]"
from storage.qdrant import QdrantEmbeddingStore        # pip install "knowledge-graph-kernel[qdrant]"

kernel = KnowledgeGraphKernel.character_runtime(
    "data/kgk.db",
    graph_store=Neo4jGraphStore(uri="bolt://localhost:7687"),
    embedding_store=QdrantEmbeddingStore(url="http://localhost:6333"),  # collection kgk_mxbai_1024
)
```

Neo4j and Qdrant writes are not part of the SQLite transaction; the event log is the authority and `kgk rebuild` re-derives the projections. See [Mutation Integrity and Recovery](docs/INTEGRITY_AND_RECOVERY.md).

---

## 📜 Invariants of Knowledge

1. **Statement Immutability**: Historical statements cannot be modified.
2. **Non-Destructive Invalidation**: Statements are retracted, never deleted.
3. **Lineage Completeness**: Every statement has full provenance.
4. **Dual Temporal Dimensions**: Real-world time (`valid_from`/`valid_until`) vs Observation time (`created_at`).
5. **Perspective Modality**: Queries can be filtered by accepted epistemic statuses (`FACT`, `BELIEF`, `HYPOTHESIS`).
6. **Acyclic Consolidation**: Merges preserve identity records without circular pointer loops.
7. **Event Primacy**: State is a deterministic projection of append-only events.
8. **Ingestion Idempotency**: Duplicate assertions reinforce confidence without edge duplication.
9. **Explicit Conflict Lifecycle**: Contradictions are tracked as first-class entities with authority-based resolution.
10. **Storage Subservience**: Storage engines are interchangeable projections.
11. **Namespace Capability**: Application access is explicitly scoped; sibling namespaces cannot read or mutate each other, while configured parent knowledge may be inherited.

## HTTP composition

Set `KGK_DB_PATH` before starting the FastAPI application to use the durable shared SQLite composition. Every knowledge endpoint requires `X-KGK-Namespace`; hosts may also provide `X-KGK-Actor` for audit attribution. The bundled app treats those headers as trusted local input. A host exposing KGK across a trust boundary must construct the app with `create_app(..., authorize_namespace=...)` so its authentication system approves `(actor, namespace, operation)` before KGK issues the scope. Namespace registration is an administrative operation.

---

## 🧪 Testing

```bash
uv run python -m pytest
```

## 📄 License
MIT License.
