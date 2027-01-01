---
status: accepted
---

# Hybrid Channel Authority Overrides and Unified Single-Host Compute Arbitration

Two structural constraints surfaced once M1–M4 capabilities converged: (1) Golden Case GC-3 rejects pairing `MEASURED_LOSS_TRACE` with a global synthetic `environment.propagation` to prevent silent double-counting, yet that global `prop.passthrough.v1` requirement deadlocked mixed `HYBRID_CALIBRATED` scenarios (measured interfaces beside physical-model interfaces) and rendered `GapPolicy.FALLBACK_MODEL` unusable; (2) `GpuBudgetArbiter`, `HostGpuSlots`, `wsim/gpu_pool/`, Sionna RT, batch kernels, and MCP compute tools operated as fragmented GPU consumers while the gateway forced GIL-bound threads and a homogeneous FIFO queue.

We resolve both through additive, backward-compatible contracts and single-host resource partitioning:

- **Explicit fallback and per-interface channel overrides**: `EnvironmentSpec` gains an optional `fallback_propagation`, and `RadioInterfaceSpec` gains optional `propagation` and `noise_figure_db` (all omitted from canonical JSON when `None` so existing digests are unchanged). Pure `MEASURED_LOSS_TRACE` paired with a synthetic global `environment.propagation` remains rejected (preserving ADR-0006 and GC-3), while declaring `fallback_propagation` or per-interface `propagation` lets `PHYSICAL_MODEL` interfaces evaluate their synthetic model and lets `MEASURED_LOSS_TRACE` interfaces fall back cleanly on data gaps without ever double-counting attenuation on measured samples.
- **Unified `ComputeBackend` + `GpuBudgetArbiter` and partitioned host pools**: All GPU work on a compute host (batch compute kernels, `Sionna RT`, warm `SharedGpuInferencePool`, and MCP compute tools) arbitrates slots and VRAM through one `GpuBudgetArbiter` backed by `ComputeBackend` (with multi-GPU `CUDA_VISIBLE_DEVICES` awareness and OOM cache release). The `Remote Job Gateway` partitions admission into `cpu_sim`, `gpu_compute`, and `lena_io` pools with bounded queue backpressure, cancellation, and SQLite job-payload recovery across restarts, moves heavy compilation/materialization off the submission lock, and runs CPU-only `Experiment` sweeps on a bounded `ProcessPoolExecutor` while keeping GPU-pooled runs in-process.

## Considered Options

- **Relax GC-3 globally to let `MEASURED_LOSS_TRACE` share a global synthetic `environment.propagation` (rejected)**: Breaks existing GC-3 safety tests and makes accidental double-counting ambiguous when a user forgets to switch to passthrough.
- **Introduce distributed multi-host scheduling with PostgreSQL/MinIO now (rejected)**: Contradicts ADR-0003 and ADR-0016's single-host local-first simplicity before exhausting a 100+ core x64 + multi-GPU server.

## Consequences

- Existing `ScenarioSpec`, `BuildPlan`, `RunManifest`, and `TwinVenue` digests stay bit-identical when new optional fields are left unset.
- Heterogeneous multi-RAT nodes can declare per-interface noise figures and propagation models natively without violating `Channel Authority Mode` exclusivity.
- `wsim/gpu_pool/batched.py`'s legacy CuPy path and standalone `HostGpuSlots` semaphore are retired into the unified `ComputeBackend` + `GpuBudgetArbiter` contract recorded in `GLOSSARY.md`.
