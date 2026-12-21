---
status: accepted
---

# Lightweight local-first control plane for Phase 1

Phase 1 runs as a local/small-team Python package with CLI/lightweight Web, SQLite + local filesystem metadata/artifacts, Parquet time-series outputs, and `RunManifest` provenance files, deferring enterprise infrastructure (PostgreSQL, MinIO, MLflow, Kubernetes, plugin signing marketplace, and LLM Agents) behind stable schema contracts.

## Considered Options

- **Lightweight local-first platform (chosen)**: Delivers the core loop—Python plugins + real data assets → reproducible ≥ 64-node heterogeneous simulation → comparison reports—with minimal ops burden and fast iteration.
- **Full enterprise "4+2+1" stack from day one**: Rejected because deploying PG, MinIO, MLflow, K8s, build/signing workers, and LLM Agents upfront would slow validation of the core wireless modeling and Python plugin ergonomics.

## Consequences

- Storage, scheduling, and plugin registry interfaces must stay abstracted behind clean contracts so a future Phase 2/3 can swap SQLite/local disk for PostgreSQL/MinIO/K8s without rewriting `ScenarioSpec`, `BuildPlan`, or `RunManifest`.
- In dual-host setups (e.g., an AI authoring workstation submitting specs to a high-core compute host), the compute host retains the single authoritative SQLite/local store behind a lightweight job gateway rather than introducing distributed databases in Phase 1 (see ADR-0009).
- Multi-tenant security isolation and third-party signed plugin supply chains are explicitly deferred out of Phase 1.
