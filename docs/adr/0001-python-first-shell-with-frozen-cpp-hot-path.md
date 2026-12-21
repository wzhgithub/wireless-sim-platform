---
status: accepted
---

# Python-first outer shell with a frozen data-driven C++ hot path

We keep ns-3's C++ discrete-event kernel and per-packet physics/adjudication pipeline as a frozen, pre-built foundation (`ns3` wheel/container) driven by declarative data tables and low-frequency control hooks, while making the SDK, plugin authoring, scenario orchestration, Runner entry point, and analytics 100% Python.

## Considered Options

- **Python-first shell + frozen C++ hot path (chosen)**: Users write only Python and never compile C++ in daily workflows, while preserving ns-3's spectrum fidelity and deterministic performance at ≥ 64 heterogeneous nodes.
- **Hybrid hot path (`cppyy` virtual overrides / per-packet Python callbacks)**: Rejected because crossing the Python/C++ boundary per packet incurs GIL contention, argument marshaling overhead, `Ptr<>` lifetime segfault risks, and unsafe cross-language exception propagation.
- **Pure Python discrete-event engine (e.g., SimPy)**: Rejected because rebuilding ns-3's spectrum superposition, mobility, antenna, and protocol semantics from scratch duplicates substantial validated engineering.

## Consequences

- Daily plugin authors are constrained to data adaptation, build-time model/scenario materialization (see ADR-0008), low-frequency (frame/event-level) control policies, and post-run analysis—not arbitrary per-packet PHY/CRC equations or brand-new C++ MAC state machines.
- Introducing a genuinely new low-level PHY formula or MAC primitive requires a deliberate, versioned engine-baseline upgrade rather than an ad-hoc user plugin.
