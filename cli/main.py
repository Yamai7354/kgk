import argparse
import json
import sys

from epistemic.models import EpistemicStatus
from kernel import KnowledgeGraphKernel
from models import EntityCreate, RelationCreate, StatementCreate
from namespaces import Namespace
from provenance.models import ProvenanceRecord


def get_kernel(db_path: str | None = None) -> KnowledgeGraphKernel:
    if db_path:
        return KnowledgeGraphKernel.persistent(db_path)
    return KnowledgeGraphKernel()


def handle_ingest(args: argparse.Namespace, kgk: KnowledgeGraphKernel) -> int:
    prov = ProvenanceRecord(
        source=args.source or "cli",
        confidence=args.confidence,
        authority=args.authority,
    )
    status = EpistemicStatus(args.status) if args.status else EpistemicStatus.FACT
    scope = kgk.scope(args.namespace, actor="cli")
    res = scope.ingest(
        StatementCreate(
            subject=EntityCreate(label=args.subject, namespace=args.namespace),
            relation=RelationCreate(label=args.relation, namespace=args.namespace),
            object=EntityCreate(label=args.object, namespace=args.namespace),
            provenance=prov,
            namespace=args.namespace,
            epistemic_status=status,
        )
    )
    print(f"[OK] Ingested Statement: {res.statement.id}")
    print(f"     Subject: {res.subject.label} ({res.subject.id})")
    print(f"     Relation: {res.relation.label} ({res.relation.id})")
    print(f"     Object: {res.object.label} ({res.object.id})")
    print(f"     Confidence: {res.statement.provenance.confidence}")
    return 0


def handle_retract(args: argparse.Namespace, kgk: KnowledgeGraphKernel) -> int:
    res = kgk.scope(args.namespace, actor="cli").retract(
        args.statement_id, reason=args.reason
    )
    if res.statement:
        print(f"[OK] Retracted Statement: {res.statement.id}")
        print(f"     Reason: {res.statement.retraction_reason}")
        return 0
    print(f"[ERROR] Statement {args.statement_id} not found.")
    return 1


def handle_search(args: argparse.Namespace, kgk: KnowledgeGraphKernel) -> int:
    vector = [float(x.strip()) for x in args.vector.split(",")] if args.vector else None
    results = kgk.scope(args.namespace, actor="cli").search_hybrid(
        query_text=args.query,
        query_vector=vector,
        top_k=args.top_k,
    )
    print(f"--- Search Results ({len(results)} matches) ---")
    for idx, r in enumerate(results, start=1):
        print(
            f"{idx}. [{r.entity.label}] (id={r.entity.id}, type={r.entity.type}) - score={r.score}"
        )
    return 0


def handle_path(args: argparse.Namespace, kgk: KnowledgeGraphKernel) -> int:
    paths = kgk.scope(args.namespace, actor="cli").find_paths(
        args.start, args.end, max_depth=args.max_depth
    )
    print(f"--- Found {len(paths)} paths from {args.start} to {args.end} ---")
    for idx, path in enumerate(paths, start=1):
        chain_str = " -> ".join(
            f"[{r.subject.label}] --({r.relation.label})--> [{r.object.label}]" for r in path
        )
        print(f"{idx}. {chain_str}")
    return 0


def handle_format(args: argparse.Namespace, kgk: KnowledgeGraphKernel) -> int:
    output = kgk.scope(args.namespace, actor="cli").format_neighborhood(
        args.entity, depth=args.depth, format_type=args.format, max_chars=args.max_chars
    )
    if isinstance(output, list):
        print(json.dumps(output, indent=2))
    else:
        print(output)
    return 0


def handle_namespace_register(args: argparse.Namespace, kgk: KnowledgeGraphKernel) -> int:
    namespace = kgk.register_namespace(
        Namespace(
            id=args.namespace_id,
            parent_id=args.parent,
            description=args.description,
            is_read_only=args.read_only,
        ),
        actor="cli",
    )
    print(f"[OK] Registered Namespace: {namespace.id}")
    print(f"     Parent: {namespace.parent_id or '(none)'}")
    return 0


def handle_replay(args: argparse.Namespace, kgk: KnowledgeGraphKernel) -> int:
    replayed_store = kgk.replay()
    print("[OK] Replay Completed Successfully.")
    print(f"     Active Entities: {len(replayed_store.all_entities())}")
    print(f"     Active Relations: {len(replayed_store.all_relations())}")
    print(f"     Active Statements: {len(replayed_store.all_statements())}")
    return 0


def handle_rebuild(args: argparse.Namespace, kgk: KnowledgeGraphKernel) -> int:
    from projection.cursor import SqliteCursorTracker
    from projection.projector import Projector

    # 1. Require --namespace or --all-namespaces (KGK-8)
    if not getattr(args, "namespace", None) and not getattr(args, "all_namespaces", False):
        print(
            "[ERROR] Rebuild requires --namespace <ns> or --all-namespaces to prevent accidental data loss.",
            file=sys.stderr,
        )
        return 1

    # 2. Configure real stores if options given (KGK-7)
    graph_store = kgk.store
    neo4j_store = None
    if getattr(args, "neo4j_url", None):
        from storage.neo4j.graph_store import Neo4jGraphStore

        neo4j_store = Neo4jGraphStore(uri=args.neo4j_url)
        graph_store = neo4j_store

    embedding_store = kgk.embeddings
    embed_dim = 1024
    embedder = None
    if getattr(args, "embed_url", None):
        import httpx

        embed_url = args.embed_url.rstrip("/")
        if not embed_url.endswith("/embeddings"):
            embed_url = f"{embed_url}/embeddings"
        client = httpx.Client(timeout=30.0)
        embed_model = getattr(args, "embed_model", "mxbai-embed-large-v1")

        def sync_embedder(text: str) -> list[float]:
            r = client.post(embed_url, json={"model": embed_model, "input": text})
            r.raise_for_status()
            data = r.json()["data"]
            return data[0]["embedding"]

        embedder = sync_embedder
        try:
            embed_dim = len(embedder("probe"))
        except Exception:
            embed_dim = 1024

    if getattr(args, "qdrant_url", None):
        from storage.qdrant.embedding_store import QdrantEmbeddingStore

        coll_name = getattr(args, "collection", None) or "kgk_mxbai_1024"
        embedding_store = QdrantEmbeddingStore(
            url=args.qdrant_url,
            collection_name=coll_name,
            vector_size=embed_dim,
        )

    # 3. Target store verification: stop with error if requested target lacks configured store
    from storage.neo4j.graph_store import Neo4jGraphStore
    from storage.qdrant.embedding_store import QdrantEmbeddingStore

    has_qdrant = isinstance(embedding_store, QdrantEmbeddingStore) or bool(getattr(args, "qdrant_url", None))
    has_neo4j = isinstance(graph_store, Neo4jGraphStore) or bool(getattr(args, "neo4j_url", None))

    if args.target in ("qdrant", "embeddings") and not has_qdrant:
        print(
            f"[ERROR] Target '{args.target}' requested but no Qdrant store is configured (missing --qdrant-url).",
            file=sys.stderr,
        )
        return 1

    if args.target == "neo4j" and not has_neo4j:
        print(
            f"[ERROR] Target '{args.target}' requested but no Neo4j store is configured (missing --neo4j-url).",
            file=sys.stderr,
        )
        return 1

    if args.target == "all":
        missing = []
        if not has_neo4j:
            missing.append("--neo4j-url")
        if not has_qdrant:
            missing.append("--qdrant-url")
        if missing:
            print(
                f"[ERROR] Target 'all' requested but required store(s) are missing: {', '.join(missing)}.",
                file=sys.stderr,
            )
            return 1

    cursor_tracker = None
    if getattr(kgk.events, "_conn", None):
        cursor_tracker = SqliteCursorTracker(connection=kgk.events._conn)

    projector = getattr(kgk, "projector", None)
    if projector is None or getattr(args, "neo4j_url", None) or getattr(args, "qdrant_url", None) or embedder:
        projector = Projector(
            event_store=kgk.events,
            graph_store=graph_store,
            embedding_store=embedding_store,
            cursor_tracker=cursor_tracker,
            embedder=embedder,
        )

    # 4. Resolve namespaces (KGK-8)
    if getattr(args, "namespace", None):
        target_namespaces = [args.namespace]
        if getattr(args, "include_parent", False):
            target_namespaces = kgk.namespaces.resolve_read_scope(args.namespace)
    else:
        target_namespaces = None

    try:
        results = projector.rebuild(target=args.target, namespaces=target_namespaces)
    except Exception as exc:
        print(f"[ERROR] Rebuild failed: {exc}", file=sys.stderr)
        return 1

    print(f"[OK] Rebuild Completed for target: {args.target}")
    for target_name, count in results.items():
        print(f"     Target '{target_name}': {count} events projected")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="kgk",
        description="Knowledge Graph Kernel (KGK) CLI Management Utility",
    )
    parser.add_argument("--db", type=str, default=None, help="Path to SQLite database file")

    subparsers = parser.add_subparsers(dest="command", help="Command to run")

    # Ingest
    p_ingest = subparsers.add_parser("ingest", help="Ingest a statement")
    p_ingest.add_argument("--subject", "-s", required=True, help="Subject entity label")
    p_ingest.add_argument("--relation", "-r", required=True, help="Relation label")
    p_ingest.add_argument("--object", "-o", required=True, help="Object entity label")
    p_ingest.add_argument("--namespace", "-n", default="global", help="Namespace")
    p_ingest.add_argument(
        "--confidence", "-c", type=float, default=0.9, help="Confidence (0.0 - 1.0)"
    )
    p_ingest.add_argument("--authority", "-a", type=int, default=50, help="Authority score")
    p_ingest.add_argument(
        "--status",
        choices=["fact", "hypothesis", "belief"],
        default="fact",
        help="Epistemic status",
    )
    p_ingest.add_argument("--source", default="cli", help="Source annotation")

    # Retract
    p_retract = subparsers.add_parser("retract", help="Retract a statement")
    p_retract.add_argument("statement_id", help="ID of statement to retract")
    p_retract.add_argument("--reason", "-m", required=True, help="Reason for retraction")
    p_retract.add_argument("--namespace", "-n", default="global", help="Namespace")

    # Search
    p_search = subparsers.add_parser("search", help="Hybrid search entities")
    p_search.add_argument("--query", "-q", default=None, help="Text search query")
    p_search.add_argument("--vector", "-v", default=None, help="Comma-separated vector floats")
    p_search.add_argument("--top-k", "-k", type=int, default=10, help="Max results")
    p_search.add_argument("--namespace", "-n", default="global", help="Namespace capability")

    # Path
    p_path = subparsers.add_parser("path", help="Find relation paths between entities")
    p_path.add_argument("--start", required=True, help="Start entity ID")
    p_path.add_argument("--end", required=True, help="End entity ID")
    p_path.add_argument("--max-depth", type=int, default=3, help="Max path hops")
    p_path.add_argument("--namespace", "-n", default="global", help="Namespace capability")

    # Format
    p_format = subparsers.add_parser("format", help="Format subgraph for prompt context")
    p_format.add_argument("entity", help="Center entity ID")
    p_format.add_argument("--depth", type=int, default=1, help="Neighborhood hop depth")
    p_format.add_argument(
        "--format",
        choices=["markdown", "mermaid", "json_ld"],
        default="markdown",
        help="Output format",
    )
    p_format.add_argument("--max-chars", type=int, default=4000, help="Max output characters")
    p_format.add_argument("--namespace", "-n", default="global", help="Namespace capability")

    # Namespace registration
    p_namespace = subparsers.add_parser("namespace", help="Register a durable namespace")
    p_namespace.add_argument("namespace_id", help="Namespace id, such as project:ape")
    p_namespace.add_argument("--parent", default="global", help="Parent namespace")
    p_namespace.add_argument("--description", default=None, help="Namespace description")
    p_namespace.add_argument("--read-only", action="store_true", help="Reject scoped writes")

    # Replay
    subparsers.add_parser("replay", help="Replay event log to rebuild graph store")

    # Rebuild
    p_rebuild = subparsers.add_parser("rebuild", help="Wipe target and replay events from event zero")
    p_rebuild.add_argument(
        "--target",
        choices=["neo4j", "qdrant", "all", "graph", "embeddings"],
        default="all",
        help="Target store to rebuild",
    )
    p_rebuild.add_argument("--neo4j-url", default=None, help="Neo4j bolt URL")
    p_rebuild.add_argument("--qdrant-url", default=None, help="Qdrant HTTP URL")
    p_rebuild.add_argument("--collection", default=None, help="Qdrant collection name")
    p_rebuild.add_argument("--embed-url", default=None, help="Embedding server URL (e.g. LM Studio)")
    p_rebuild.add_argument(
        "--embed-model",
        default="mxbai-embed-large-v1",
        help="Embedding model name (default: mxbai-embed-large-v1)",
    )
    p_rebuild.add_argument("--namespace", "-n", default=None, help="Namespace to wipe and rebuild")
    p_rebuild.add_argument(
        "--include-parent",
        action="store_true",
        help="Include parent namespace in rebuild",
    )
    p_rebuild.add_argument(
        "--all-namespaces",
        action="store_true",
        help="Wipe and rebuild all namespaces (refuses without --namespace or --all-namespaces)",
    )

    parsed = parser.parse_args(argv)
    if not parsed.command:
        parser.print_help()
        return 0

    kgk = get_kernel(parsed.db)
    try:
        if parsed.command == "ingest":
            return handle_ingest(parsed, kgk)
        elif parsed.command == "retract":
            return handle_retract(parsed, kgk)
        elif parsed.command == "search":
            return handle_search(parsed, kgk)
        elif parsed.command == "path":
            return handle_path(parsed, kgk)
        elif parsed.command == "format":
            return handle_format(parsed, kgk)
        elif parsed.command == "replay":
            return handle_replay(parsed, kgk)
        elif parsed.command == "rebuild":
            return handle_rebuild(parsed, kgk)
        elif parsed.command == "namespace":
            return handle_namespace_register(parsed, kgk)

        return 0
    finally:
        kgk.close()


if __name__ == "__main__":
    sys.exit(main())
