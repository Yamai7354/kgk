# KGK Course Log

## 2026-10-18 - AUD-01: make event authority transactional and reproducible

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
