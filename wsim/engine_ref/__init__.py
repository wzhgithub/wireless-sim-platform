"""Reference discrete-event ``Simulation Engine`` adapter (Python/NumPy).

Public seams
------------
* :class:`ReferenceDiscreteEventAdapter` — the ``SimulationEngineAdapter`` implemented in pure
  Python/NumPy: dual-graph separation, the Unified Per-Packet Adjudication Chain, multi-interface
  relay lineage, the four ``Materialized IR`` readers and Control Knob incremental updates. It
  also keeps checkpoints, as ``CheckpointableEngineAdapter`` asks: a run is saved to a file and
  taken up again from it, exactly where it stopped.
* :func:`reference_capability_manifest` — the ``Engine Capability Manifest`` of this build.

Layout
------
``capability``     the ``Engine Capability Manifest`` (primitives, observables, knobs)
``adapter``        the ``SimulationEngineAdapter`` seam, with its checkpoints
``world``          the discrete-event kernel: isolated run state and the event loop
``traffic``        flow packets, routing over the ``Logical Link`` graph, lineage accounting
``mac``            TDMA / CSMA transmit opportunities and transmission completion
``prb``            scheduling in slots of blocks: ``mac.prb_ofdma.v1`` transmit opportunities and
                   the ``mac.ul_grant.v1`` uplink a station grants its terminals
``channel``        channel authority: wanted signals, coupling losses, data policies (ADR-0006)
``measurements``   what a node hears of the stations around it, and which of them serves it
``adjudication``   the Unified Per-Packet Adjudication Chain
``dual_graph``     ``Logical Link`` graph and pruned ``Interference Coupling`` graph (ADR-0004)
``interference``   interference registration between in-flight transmissions and receptions
``faults``         jammers, faults and ``DISCRETE_EVENT_STREAM`` events
``knobs``          Control Knob commit contract and lifecycle states
``knob_runtime``   Control Knob commit scheduling and application
``ir_readers``     the four ``Materialized IR`` readers
``checkpoint_state``  the run state of the world as a checkpoint writes and reads it
``primitives``     the ``Engine Primitive`` implementations
``physics``        pure PHY mathematics
``orbits``        pure mathematics of orbits: where a satellite is and what a place sees of it
``satellites``    the Satellite Nodes of a world: built from the constellation, observed, coupled
"""

from wsim.engine_ref.adapter import ReferenceDiscreteEventAdapter
from wsim.engine_ref.capability import reference_capability_manifest

__all__ = ["ReferenceDiscreteEventAdapter", "reference_capability_manifest"]
