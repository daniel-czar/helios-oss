---
id: 38c3bbe45874bbc5
kind: adr
title: "ADR-072: Database Connection Pool Timeout Pattern"
created: 2026-05-04
updated: 2026-05-04
domain: technical
subsystem: runtime_and_services
doc_role: reference
canon_status: current
doc_status: final
decision_number: 72
decision_status: accepted
summary: "ADR-072 — Database Connection Pool Timeout Pattern. Migrated from the legacy ADR ledger 2026-05-04."
tags: [adr]
projects: [project_helios]
links:
  - rel: see_also
    id: 4e1579c664b94791
    note: "ADR README (curated index)"
---
# ADR-072: Database Connection Pool Timeout Pattern

**Status:** Accepted

**Context:** The `psycopg2.pool.ThreadedConnectionPool.getconn()` method blocks indefinitely when connections are exhausted, causing cascading failures across all services. System needed bounded wait times to prevent complete lockup requiring manual restart.

**Decision:** Implement timeout wrapper for all pool connection acquisitions:

1. **Timeout Wrapper:** Wrap `getconn()` with threading.Event pattern that waits maximum `DB_CONNECTION_TIMEOUT` seconds before raising `DBConnectionError`
2. **Configurable Duration:** Default 5-second timeout via environment variable, balancing fast failure detection with legitimate operation duration
3. **Pool Statistics:** Add `get_pool_stats()` method logging used/available/total connections on timeout for leak detection
4. **Proactive Warnings:** Log warnings when pool approaches exhaustion in transaction contexts

**Consequences:**

- **Positive:** Prevents indefinite blocking and service hangs. Enables automatic recovery through service restart. Provides visibility into connection leaks.
- **Negative:** May interrupt legitimate long operations. Adds threading complexity. Requires tuning timeout for workload characteristics.
