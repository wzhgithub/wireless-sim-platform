---
status: accepted
---

# Extensible stage DAG, scoped single-writer arbitration, and control blackboard

When multiple `Control Policy Plugin` bindings fire at the same virtual timestamp, they execute along an extensible stage DAG (with a recommended canonical backbone such as `sensing → spectrum_control → resource_schedule → routing` plus plugin-declared `before/after` stage placement). Compile-time single-writer ownership is enforced per resolved `(ControlScope, field)` target set rather than globally, triggers are restricted to a low-frequency whitelist (`periodic`, `frame_boundary`, and cooldown-guarded `windowed_event`), and cross-stage Python collaboration uses a scoped, schema-validated, single-writer `Control Blackboard`.

## Considered Options

- **Extensible stage DAG + scoped single-writer + trigger guardrails + Control Blackboard (chosen)**: Preserves compile-time race prevention while supporting multi-subnet control, red/blue reactive jamming, decentralized per-node agents, new control domains (power/AMC/beam/trajectory), and custom Python-to-Python intermediate signals without modifying C++.
- **Fixed 4-stage enum with global single-writer**: Rejected because it blocks new control domains and falsely rejects independent controllers acting on disjoint subnets, roles, or individual nodes.
- **Unrestricted event triggers with runtime priority merging**: Rejected because per-packet triggers violate ADR-0001 performance bounds and runtime last-writer-wins rules hide conflicts.

## Consequences

- Two `Plugin Binding` instances writing the same `Control Knob` or `Control Blackboard` topic over overlapping targets fail fast during `BuildPlan` compilation; disjoint scopes (e.g., Subnet A vs. Subnet B, Blue comms vs. Red jammer, or per-node decentralized agents) coexist cleanly.
- Raw per-packet triggers are rejected at compile time; every `Control Blackboard` write is recorded alongside `ControlAction` entries in the decision replay log.
