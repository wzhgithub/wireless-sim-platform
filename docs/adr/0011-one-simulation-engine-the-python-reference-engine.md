---
status: accepted
---

# One Simulation Engine: the Python reference engine

The platform has one `Simulation Engine`, the one written in Python (`wsim.engine_ref`). The C++ engine with ns-3 linked that ADR-0001 describes — its sources under `engine/`, the `wsim.engine_ns3` adapter that drove it, and the host setting by which a deployment named it — is removed from the repository. Every scenario is compiled against the Python engine's `Engine Capability Manifest` and run by it, in the repository and on a deployment alike.

## Considered Options

- **The Python engine alone (chosen)**: it is the engine the repository's tests, examples, Scenario Preset bundles and control policies were written against and are verified with. Keeping it alone removes a second engine whose parameters and reported state differed from it.
- **The C++ engine alone, as ADR-0001 intended**: rejected for now. The C++ engine as it stood implemented ten of the Python engine's sixteen `Engine Primitive` kinds and reported three of its ten observable state fields, so the shipped examples, the bundles with a control policy and the networks the scenario generator makes were refused on it. Bringing it up to parity is a substantial body of work, and its build needs ns-3 compiled.
- **Both engines, each used where it fits**: rejected because two engines with different parameters and different reported state mean that a scenario does not mean the same thing on both, and because the tests covered one engine while a deployment ran the other.

## Consequences

- The physics of a run is the Python engine's: path loss, interference and adjudication are its own implementation and not ns-3's. A result is to be read with that in mind where the fidelity of the PHY matters.
- The frozen contracts do not change. `EngineCapabilityManifest`, the schema files generated from it and the field `ns3_baseline_id` stay as they are: the Python engine publishes a manifest of that shape, and the field carries its own baseline id (`wsim-reference-python-1.0.0`). Renaming the field would be a change to the frozen contracts and is not made here.
- The `SimulationEngineAdapter` seam stays. The Python engine is reached through it, so an engine of another implementation can be added behind the same seam without changing the compiler, the scheduler or the gateway — that is the path by which a C++ engine could return, once it offers what the scenarios of this repository need.
- ADR-0001's decision that users author Python and never compile C++ still holds. What no longer holds is its premise that the per-packet pipeline runs in a frozen C++ hot path.
- Nothing is compiled to deploy the platform: the gateway's image holds Python packages only.
- The design document's requirement for a C++ ns-3 engine build and a multi-architecture engine image is not met by this repository, by this decision.
