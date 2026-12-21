---
status: accepted
---

# Synchronous virtual-time contract for Python control policy plugins

Low-frequency `Control Policy Plugin` hooks run synchronously while the ns-3 virtual clock is paused, receive a platform-injected deterministic RNG stream, declare a configurable processing/feedback delay `Δt` (default `0`), enforce a wall-clock timeout with fallback action, and log every decision's inputs and outputs for replay.

## Considered Options

- **Synchronous paused-clock callback with recorded I/O (chosen)**: Guarantees deterministic reproducibility across runs, avoids virtual-time race conditions, and allows heavy ML/AI plugins to run in isolated subprocesses over local IPC.
- **Asynchronous best-effort wall-clock callbacks**: Rejected because OS scheduling jitter breaks repeatability and silently alters simulation outcomes across machines.

## Consequences

- Plugins must not read wall-clock time (`time.time()`), unseeded global RNGs (`random`, unseeded `numpy`), or external live network state during simulation.
- Decision replay from logged I/O provides an exact reproducibility fallback even when an external AI model artifact changes.
