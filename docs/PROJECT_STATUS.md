# KGK Project Status

## Current position

KGK 1.1 supplies durable namespace registration, namespace-scoped application capabilities and a persistent SQLite composition. The local baseline is `7f19f2c` (the namespace-memory merge). AUD-01 adds mutation integrity and reconstruction repairs in the current working tree; these repairs are not yet a published release.

## Intended versus current composition

The built-in persistent composition now commits knowledge history and graph projection changes in one SQLite transaction and reconstructs reinforced confidence through a shared replay/historical reducer. Namespace, lineage, alias and recorded conflict indexes restore from history on reopen. Calling projects retain domain admission and authentication authority.

Consumer migration is owned by APE/MAP and other applications. AUD-04 now supplies transaction-aware Observer notifications and real persistent rollback/observation-failure tests through an optional decorator-composition extension. Returning from event `append` inside a mutation does not itself establish commit. A full live agent/observation composition remains separate work.

## Current focus

Verify and hand off AUD-01, preserving the existing capability API for consumer work. See [Mutation integrity and recovery](INTEGRITY_AND_RECOVERY.md) for guarantees, compatibility and explicit limits.

## Recent learning

A database filename shared by independent stores did not create a transaction. Replay also omitted reinforcement, and its implicit live-store replacement could disconnect a persistent kernel. Both behaviors are repaired. Test execution now selects this source checkout rather than an installed kernel copy.

## Evidence and uncertainty

- Existing audit reproduction: durable statement without ASSERT after injected failure; replay confidence 0.75 becoming 0.5.
- Final source-root verification: **80 tests passed**, including **19 integrity/recovery cases** covering ledger/projection rollback, batches, namespace rollback, mixed history, restart, target migration and abrupt process exit. Ruff passed before the final verification; formatting was applied to changed Python files.
- Source/ontology registry definitions remain host configuration. Legacy events missing full metadata cannot retroactively supply it.
- Custom/decorated stores and separate databases need explicit transaction composition. Projection migration alone is not migration of the canonical database.
- Previously inconsistent user databases are not modified or automatically reconciled by this repair. All tests use disposable knowledge.
- Authentication and assignment of capabilities remain host responsibilities. Remote publication and current consumer deployment status were not checked in this ticket.
- Cleanup of the disposable AUD-01 test directories under `.tmp/` was attempted but rejected by automatic approval review as blocked by policy; generated test files remain. No live knowledge was used.
