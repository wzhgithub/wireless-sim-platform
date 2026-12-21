---
status: accepted
---

# Offline versioned collected data assets over live streaming ingestion

Real-world collected measurements (trajectories/attitudes, link SNR/fading traces, interference PSD/spectrograms, and PER/BLER calibration tables) are normalized offline into immutable, schema-validated Parquet/HDF5/CSV artifacts tagged with content digests before being bound into scenarios, rather than streamed live from hardware during simulation runs.

## Considered Options

- **Offline immutable data assets (chosen)**: Guarantees reproducibility, enables schema/unit validation before burning compute, and decouples messy field-collection tooling from the discrete-event engine.
- **Online real-time hardware/data streaming**: Rejected for Phase 1 because live ingestion breaks deterministic repeatability, complicates failure diagnosis, and overlaps with later hardware-in-the-loop (e.g., CORE+EMANE) scope.

## Consequences

- Raw IQ baseband waveforms are out of scope for direct engine consumption; they must be preprocessed offline (e.g., via GNU Radio or Sionna) into standardized PSD, SNR, or PER feature tables.
- Every simulation run can trace the exact digest and provenance of the field dataset that drove it.
