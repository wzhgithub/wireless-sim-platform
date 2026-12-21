---
status: accepted
---

# Tick-batched control execution and dual-host CPU/GPU compute topology

Runtime `Control Policy Plugin` communication uses a tick-batched protocol aggregating all active targets at the same `(sim_time_s, stage)` into a single call, with explicit `centralized` versus `per_target` state/RNG management and environment-driven isolation (`in_process` by default for lightweight Python, `subprocess_ipc` for heavy ML or crash-isolated runtimes). Across heterogeneous hardware—such as an ARM64 NVIDIA DGX Spark workstation (128 GB unified memory) paired with a 100+ core x86_64 + RTX 5090 (32 GB) compute server—ns-3 discrete-event Runners execute exclusively on CPU across multi-arch containers (`linux/arm64` + `linux/amd64`), GPUs accelerate build-time materialization (e.g., Sionna-RT) and pooled batched AI inference via bounded `gpu_worker_slots`, and the compute host retains the single authoritative SQLite/artifact store behind a lightweight job gateway for remote scenario authoring and local LLM Agents on DGX Spark.

## Considered Options

- **Tick-batched control + pooled GPU workers + single-authority compute host with remote authoring gateway (chosen)**: Eliminates `O(N×T)` IPC overhead at 64–1000+ nodes, prevents concurrent ns-3 Runners from exhausting GPU VRAM with 1:1 CUDA contexts, exploits DGX Spark's 128 GB unified memory for local LLM scenario generation and the 100+ core / RTX 5090 server for parallel sweeps and ray tracing, and preserves ADR-0003's zero-K8s/PG/MinIO simplicity.
- **Port ns-3 per-packet PHY/event kernel to CUDA**: Rejected because discrete-event causality and branchy protocol state machines yield poor GPU utilization at prohibitive engineering cost.
- **1:1 subprocess-per-Runner CUDA workers or full Phase 1 PostgreSQL/MinIO/K8s cluster**: Rejected because 1:1 CUDA workers OOM under high CPU concurrency, and enterprise infrastructure violates Phase 1 delivery speed.

## Consequences

- `RunManifest` records `cpu_arch`, `gpu_model`, `cuda_version`, and `replay_mode`; same-arch/same-image runs guarantee Level 1 deterministic reproduction, cross-arch (`arm64` ↔ `amd64`) comparisons are classified as Level 2 semantic equivalence, and GPU-backed control policies achieve Level 1 reproduction via `ACTION_LOG_REPLAY`.
- Heavy Blackwell CUDA 12.8+ / PyTorch / Sionna-RT (`Mitsuba >= 3.9`, `Dr.Jit >= 1.4`) dependencies stay strictly isolated from the lean ns-3 Runner environment.
