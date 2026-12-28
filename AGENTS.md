# AGENTS.md — Wireless Simulation Platform Coding & Architecture Rules

## Canonical References
- Domain vocabulary: `GLOSSARY.md` (use canonical terms; avoid `_Avoid_` aliases).
- Architecture baseline: `docs/design/wireless-sim-platform-requirements-and-modeling.md`.
- Architecture decisions: active ADRs are `docs/adr/0002-*.md` through `docs/adr/0010-*.md` and `docs/adr/0013-*.md` through `docs/adr/0016-*.md` (superseded ADR-0001, ADR-0011, and ADR-0012 were removed). ADR-0013 defines the dual-backend `Simulation Engine`: the enhanced Python engine (`wsim/engine_ref/`) remains the default zero-compile backend, while containerized `ns-3 + 5G-LENA` (`wsim/engine_lena/`) plugs in behind the same `SimulationEngineAdapter` seam for full 3GPP NR L1–L3 fidelity. ADR-0014 defines the unified `Twin Workspace` Web Console look (visual parity chasing against `docs/reference/twin-console/` HTMLs is out of scope; those files remain solely as test/extraction fixtures). ADR-0015 decides that satellite (non-terrestrial) communication is simulated in the Python engine up to Release 17 timing, with per-packet state machines inside the engine and never in a `Control Policy Plugin`. ADR-0016 decides one-command Kubernetes deployment with an NVIDIA GPU and runs the containerized engine as a service beside the gateway.
- Active roadmap: `docs/design/cuda-agent-twin-roadmap.md` (four-layer NVIDIA CUDA Compute → Simulation → Scenario → Twin stack with Agent-native MCP server as the primary interaction plane).

## Frozen Shared Contracts (READ-ONLY During Feature Waves)
- `wsim/contracts/` and `schemas/` are frozen compile-level contracts.
- Feature workers MUST NOT edit files inside `wsim/contracts/`, `schemas/`, `pyproject.toml`, or `Makefile` unless explicitly whitelisted in their task spec. If a contract defect is discovered, stop and escalate via `orca orchestration ask`.

## Hard Engineering Rules
1. **Python 3.12+ with `uv`**: run all tools through `uv run ...` (`make check` runs `ruff check`, `ruff format --check`, `mypy`, `schema-check`, and `pytest`).
2. **Strict Determinism (ADR-0005 / ADR-0008 / ADR-0009)**:
   - Never call `time.time()`, `datetime.now()`, `random.*`, or unseeded `numpy.random.*` inside simulation physics, materialization plugins, or control policies. Always use injected `DeterministicRng` streams and simulation virtual time `sim_time_s`.
   - Always use `wsim.contracts.models.canonical_json_bytes` / `sha256_canonical` when hashing specs, plans, or cache keys so dict ordering never causes digest drift.
3. **Physical Fidelity Invariants (ADR-0004 / ADR-0006)**:
   - Never prune `Interference Coupling` using the sparse `Logical Link` graph; always use independent band-overlap + `I/N` (or Rx floor) pruning.
   - Never drop packets outside the `Unified Per-Packet Adjudication Chain`, and never mix MAC/routing failure reason codes with PHY failure reason codes.
   - Always enforce mutually exclusive `ChannelAuthorityMode` and require `has_reference_signal_power_s` + (`has_noise_plus_interference` or `has_full_psd`) before adding `ΔPSD` over `MEASURED_SINR_TRACE`.
4. **Control Plane & Safety (ADR-0007 / ADR-0009)**:
   - Never allow raw per-packet triggers on `ControlPolicyPlugin`.
   - Always enforce `(resolved_target_id, knob_id)` and `(resolved_target_id, blackboard_topic)` single-writer arbitration at compile time.
   - Never leak global mutable state across simulation runs; each run owns isolated state and RNG streams.
5. **Testing & Deep Modules**:
   - Follow vertical TDD Red → Green slices against agreed public seams (`S1–S5`).
   - Do not assert on private helper internals, write tautological assertions, or run manual mutation-testing loops inside feature workers (independent two-axis + adversarial review is handled separately).
   - Prefer `AfterValidator` on typed fields (or explicit `isinstance` guards) over unguarded `BeforeValidator` so malformed client payloads yield `ValidationError` (HTTP 400/422) instead of raw `TypeError` (HTTP 500).
   - Every concurrency, locking, or idempotency test must pass repeated anti-flake runs (`uv run pytest -q --count=...` or looped execution).
