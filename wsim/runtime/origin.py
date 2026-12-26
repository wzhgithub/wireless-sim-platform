"""The ``Data Origin`` of a run's channel: who computed each channel trace the run used.

A trace says who computed it in its own file. The built-in ray caster and the Sionna RT adapter
(``plugins_examples.geometry_propagation`` and ``plugins_examples.sionna_rt_adapter``) write the
method under ``wsim.propagation_method``; where Sionna RT was asked of and the built-in caster
answered in its place, the adapter writes why under ``wsim.sionna_rt_fallback_reason``. An
invocation that switched Sionna RT off asked for the built-in caster by name: the adapter writes
that same reason then, and it is left out here, since nothing fell back. A trace that names no
method is read sample by sample: each sample that stands on a measurement makes the trace a
measurement in part, and each that does not an estimate by a model in part. The format lets the
two mix within one file — a walk whose gaps a model filled in — and such a trace names both.

Nothing here computes. A trace is opened and read, never traced again, and what it says of itself
is copied onto the run's manifest (:class:`wsim.runtime.runner.SimulationRunner`).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

import pyarrow.compute as pc
import pyarrow.parquet as pq

from wsim.contracts.models import Tracer

__all__ = [
    "BUILTIN_RAY_CASTER",
    "ESTIMATE",
    "MEASURED",
    "SIONNA_RT",
    "ChannelOrigin",
    "channel_origin",
]

#: File-level metadata key under which the two ray tracers name the method that computed a trace.
METHOD_KEY = b"wsim.propagation_method"
#: File-level metadata key under which the Sionna RT adapter says why the built-in caster traced
#: a trace it was asked of.
FALLBACK_REASON_KEY = b"wsim.sionna_rt_fallback_reason"
#: What the adapter writes there when the invocation itself switched Sionna RT off
#: (``use_sionna_rt`` false, its ``DISABLED``): the built-in caster was asked for, not fallen
#: back on, so this is not the reason of a fallback.
_SWITCHED_OFF = b"sionna_rt_disabled"

SIONNA_RT: Tracer = "sionna_rt"
BUILTIN_RAY_CASTER: Tracer = "builtin_ray_caster"
MEASURED: Tracer = "measured"
ESTIMATE: Tracer = "estimate"

#: What the two ray tracers write under :data:`METHOD_KEY`.
_METHODS: Mapping[bytes, Tracer] = {
    SIONNA_RT.encode(): SIONNA_RT,
    BUILTIN_RAY_CASTER.encode(): BUILTIN_RAY_CASTER,
}
#: ``sample_source`` values that stand on a measurement: one taken, and one held over a gap.
_MEASURED_SOURCES = frozenset({"measured", "hold_last"})


@dataclass(frozen=True)
class ChannelOrigin:
    """Who computed the channel traces a run used, and where Sionna RT did not where asked."""

    tracers: tuple[Tracer, ...]
    """Every tracer that computed one of the traces, each once, in alphabetical order."""
    fallback_reasons: tuple[str, ...]
    """Why the built-in caster answered where Sionna RT was asked of, each reason once, in
    alphabetical order; empty when no trace fell back."""


def channel_origin(traces: Iterable[Path]) -> ChannelOrigin:
    """The ``Data Origin`` of a run's channel from the traces it used, ``traces`` being the local
    paths of its ``CHANNEL_TRACE_TENSOR`` files.

    A run that used no channel trace computes its channel from its propagation model, and is an
    estimate.
    """
    tracers: set[Tracer] = set()
    reasons: set[str] = set()
    for path in traces:
        metadata: Mapping[bytes, bytes] = pq.read_schema(path).metadata or {}
        method = metadata.get(METHOD_KEY)
        named = _METHODS[method] if method is not None and method in _METHODS else None
        if named is not None:
            tracers.add(named)
        else:
            tracers.update(_tracers_of_samples(path))
        reason = metadata.get(FALLBACK_REASON_KEY)
        if reason is not None and reason != _SWITCHED_OFF:
            reasons.add(reason.decode("utf-8"))
    if not tracers:
        tracers.add(ESTIMATE)
    return ChannelOrigin(tracers=tuple(sorted(tracers)), fallback_reasons=tuple(sorted(reasons)))


def _tracers_of_samples(trace: Path) -> frozenset[Tracer]:
    """Who stands behind a trace that names no method, read sample by sample: a measurement
    where at least one sample stands on one, and a model's estimate where at least one does not.
    A trace that mixes the two names both."""
    sources = pc.unique(pq.read_table(trace, columns=["sample_source"]).column("sample_source"))
    found = set(sources.to_pylist())
    tracers: set[Tracer] = set()
    if found & _MEASURED_SOURCES:
        tracers.add(MEASURED)
    if found - _MEASURED_SOURCES:
        tracers.add(ESTIMATE)
    return frozenset(tracers)
