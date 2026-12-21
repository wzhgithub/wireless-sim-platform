---
status: accepted
---

# Dual-graph separation: sparse logical links vs pruned physical interference coupling

We separate topology into two distinct graphs: a sparse `Logical Link` graph (typically ≈ `2N` active communication edges for `N ≥ 64` heterogeneous nodes) used by access, routing, and relay, and an independent `Interference Coupling` candidate graph pruned dynamically by frequency-band overlap and received-power threshold (or range/beam bounds).

## Considered Options

- **Dual-graph separation (chosen)**: Preserves the unified per-packet adjudication chain (co-channel interference from non-neighbor nodes and jammers still enters PHY) while avoiding `O(N²)` wasted computation on irrelevant links.
- **Prune interference to the `~2N` logical link graph**: Rejected because non-communicating co-channel transmitters and standalone jammers would silently disappear from SINR calculations, violating physical fidelity.
- **Unpruned full `N×(N-1)` spectrum evaluation**: Rejected because pair counts scale quadratically (`4,032` at 64 nodes, `65,280` at 256 nodes, `>10⁶` at 1000+ nodes).

## Consequences

- Every scenario must define both logical link policy (or trace) and an interference pruning threshold (e.g., `I/N` or received-power floor) recorded in `RunManifest`.
- Pruning threshold sensitivity must be verified by a Golden Case confirming that lowering the threshold further does not materially alter SINR/PER results.
