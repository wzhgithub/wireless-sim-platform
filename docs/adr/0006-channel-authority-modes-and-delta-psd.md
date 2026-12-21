---
status: accepted
---

# Mutually exclusive channel authority modes with ΔPSD guard

Each `Radio Interface` or link must declare exactly one `Channel Authority Mode` (`PHYSICAL_MODEL`, `MEASURED_LOSS_TRACE`, or `MEASURED_SINR_TRACE`). Incremental jammer superposition (`ΔPSD`) on top of `MEASURED_SINR_TRACE` is allowed only when the asset supplies reference signal power `S(t)` alongside `N+I` (or full PSD); scalar-only `SINR(t)` traces prohibit any additional interference injection.

## Considered Options

- **Strict three-way mode with `S(t)` requirement for `ΔPSD` (chosen)**: Eliminates double-counted path loss/interference and prevents mathematically undefined jammer superposition (`1/SINR_new = 1/SINR_old + ΔI/S` cannot be evaluated without `S`).
- **Allow layering synthetic models/jammers freely over measured traces**: Rejected because it silently produces physically invalid SNR/PER numbers that look plausible.

## Consequences

- Semantic validation rejects conflicting combinations before compute starts.
- Data adapter plugins importing measured SINR logs must explicitly declare whether `S(t)` is present and validated.
