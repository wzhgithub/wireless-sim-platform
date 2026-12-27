"""The ``Data Origin`` of every quantity the Digital Twin shows, in the words of the glossary.

What stands behind a number the twin shows is one of five things, as ``GLOSSARY.md`` says under
*Data Origin*: a configuration, a derivation from geometry, a ``Simulation Engine`` statistic, a
derivation from a ``Collected Data Asset``, or a network identity or event. Every ``Coverage
Field``, link and metric has one, and an estimate is never shown in the place of an exact value
(ADR-0014: *the numbers are the engine's, and each says where it came from*).

:class:`DataOrigin` says which of the five stands behind one quantity, who computed it, whether it
is an estimate, and — where it matters — what it leaves out. Three things are asked of this module:

* :func:`origin_of_field` reads the ``Data Origin`` of a ``Coverage Field`` off the field itself.
  A field asked of Sionna RT on a host without it is answered by the built-in ray caster, and its
  origin says both: who was asked, and who traced it.
* :func:`origin_of` names the origin of one field of one kind of data the gateway gives, by where
  the field lies. The Run Data Center's field dictionary (:mod:`wsim.twin.pipeline`) carries it
  beside every field, so that a number's origin is looked up by its path and is not left to a
  reader to infer. An identifier, a digest, a unit or a statement of confidence is not a quantity:
  nothing stands behind it, and its origin is ``None``.
* The words of the five are kept once (:data:`DATA_ORIGIN_WORDS`), that an answer and the console
  do not drift apart in what they call them.

A ``Coverage Field`` says who computed it in its own ``source`` wherever the field is given — a
field the gateway computed, one a venue ships, or one calibrated against a measurement — and what
is computed here adds the glossary's terms to it. A quantity of a run (a link's power, a metric
over a window) is always a ``Simulation Engine`` statistic: the playback reads it off what the
engine traced and computes nothing (``wsim.twin.replay``). What is an estimate says so here: a
coverage field and a station recommendation are link budgets over geometry, and never the result
of a run.
"""

from __future__ import annotations

from typing import Literal

from wsim.contracts.twin import CoverageFieldResponse, TwinFrozenModel

__all__ = [
    "BUILT_IN_RAY_CASTER",
    "DATA_ORIGIN_WORDS",
    "ESTIMATE",
    "MEASUREMENT",
    "SIMULATION_ENGINE",
    "SIONNA_RT",
    "SYNTHETIC_REFERENCE",
    "DataOrigin",
    "DataOriginKind",
    "origin_of",
    "origin_of_field",
]

#: The five things that can stand behind a value, as the glossary names them.
DataOriginKind = Literal[
    "configuration",
    "geometry",
    "engine_statistic",
    "collected_data",
    "network_event",
]

#: Each of the five in the glossary's own words.
DATA_ORIGIN_WORDS: dict[str, str] = {
    "configuration": "a configuration",
    "geometry": "a derivation from geometry",
    "engine_statistic": "a Simulation Engine statistic",
    "collected_data": "a derivation from a Collected Data Asset",
    "network_event": "a network identity or event",
}

#: Who computes a quantity, as the answers of the twin name it.
SIONNA_RT = "sionna_rt"
BUILT_IN_RAY_CASTER = "builtin_ray_caster"
SIMULATION_ENGINE = "simulation_engine"
MEASUREMENT = "measurement"
ESTIMATE = "estimate"
#: Readings a program made from a venue's own geometry, in the layout of a measured walk: they
#: stand in for a campaign's export, and are not a measurement.
SYNTHETIC_REFERENCE = "synthetic_reference"

#: The two tracers of a coverage field.
_TRACERS = (BUILT_IN_RAY_CASTER, SIONNA_RT)


class DataOrigin(TwinFrozenModel):
    """What stands behind one quantity, in the terms of the glossary's ``Data Origin``."""

    kind: DataOriginKind
    """Which of the five stands behind it."""
    computed_by: str = ""
    """Who computed it: a tracer, the ``Simulation Engine``, a measurement or an estimate. Empty
    where nothing computed it — a configuration or an event stands behind the value by itself — or
    where the answer the quantity lies in says who, in a field of its own."""
    asked_of: str | None = None
    """Who was asked to compute it, when that is not who did: Sionna RT on a host without it. The
    fallback is thus in the origin itself, and not only in a trace file's metadata."""
    is_estimate: bool = False
    """Whether it is an estimate. An estimate is never shown in the place of an exact value."""
    note: str = ""
    """What the value leaves out, or how who computed it is to be read."""

    @property
    def fell_back(self) -> bool:
        """Whether who computed it is other than who was asked."""
        return self.asked_of is not None


def origin_of_field(field: CoverageFieldResponse) -> DataOrigin:
    """The ``Data Origin`` of a ``Coverage Field``, read off the field itself.

    A field computed here is a derivation from geometry and an estimate — a link budget, not a run
    of the ``Simulation Engine`` — and ``source`` says which tracer made it. Where ``grid.method``
    names another tracer than ``source``, the field was asked of that one and the other answered:
    ``asked_of`` says so. A field imported from a measurement is a derivation from a ``Collected
    Data Asset``, and a calibrated field is geometry corrected by the venue's walks: it keeps
    saying who traced the model under the calibration, and cannot say whether the walks were
    recorded or made as synthetic reference data — the ``Calibration`` says that.
    """
    if field.source == "measured":
        return DataOrigin(
            kind="collected_data",
            computed_by=MEASUREMENT,
            note="a field imported from a measurement",
        )
    tracer = field.grid.method if field.source == "measured_calibrated" else field.source
    asked = field.grid.method if tracer != field.grid.method else None
    notes = []
    if asked is not None:
        notes.append(f"asked of {asked}, which did not trace it on this host: {tracer} traced it")
    if field.source == "measured_calibrated":
        notes.append(
            "calibrated against the venue's walks, recorded or made as synthetic reference data as"
            " the Calibration says: a link budget still, and an estimate"
        )
    return DataOrigin(
        kind="geometry",
        computed_by=tracer,
        asked_of=asked,
        is_estimate=True,
        note="; ".join(notes),
    )


# ---------------------------------------------------------------------------
# The origin of every field of every kind of data the gateway gives
# ---------------------------------------------------------------------------

_CONFIGURATION = DataOrigin(kind="configuration")
_ENGINE = DataOrigin(kind="engine_statistic", computed_by=SIMULATION_ENGINE)
_ENGINE_DERIVED = DataOrigin(
    kind="engine_statistic",
    computed_by=SIMULATION_ENGINE,
    note="derived from what a run traced",
)
_SITE = DataOrigin(
    kind="network_event", note="a collector's report from the Live Site, as the stream gave it"
)
_FIELD = DataOrigin(
    kind="geometry", is_estimate=True, note="who traced it is the field's own source"
)
_ESTIMATE = DataOrigin(
    kind="geometry",
    computed_by=ESTIMATE,
    is_estimate=True,
    note="a link budget, not a run of the Simulation Engine",
)
_FIT = DataOrigin(
    kind="collected_data",
    computed_by=MEASUREMENT,
    note=(
        "a line fitted from the field to the venue's walks, and its errors: a derivation from a"
        " Collected Data Asset when a campaign recorded the walks, and from the venue's geometry"
        " when they are synthetic reference data, as the answer's measurement_kind says"
    ),
)

#: The origin of a field of a source that no rule below names: what the source is as a whole.
_BY_SOURCE: dict[str, DataOrigin] = {
    "engine_manifest": _CONFIGURATION,
    "packet_trace": _ENGINE,
    "event_trace": _ENGINE,
    "playback_frame": _ENGINE,
    "run_comparison": _ENGINE_DERIVED,
    "run_resources": _ENGINE_DERIVED,
    "correlation": _ENGINE_DERIVED,
    "realtime_event": _SITE,
    "coverage_field": _CONFIGURATION,
    "coverage_delta": _CONFIGURATION,
    "bias_regression": _FIT,
    "station_recommendation": _ESTIMATE,
}

#: The fields that differ from their source as a whole, by source and path.
_BY_PATH: dict[tuple[str, str], DataOrigin] = {
    **{("playback_frame", name): _CONFIGURATION for name in ("window_index", "start_s", "stop_s")},
    **{("realtime_event", name): _CONFIGURATION for name in ("schema_version", "source_kind")},
    ("coverage_field", "values"): _FIELD,
    ("correlation", "window_idx"): _CONFIGURATION,
    **{
        ("coverage_delta", name): _FIELD
        for name in ("delta_db", "mean_delta_db", "min_delta_db", "max_delta_db")
    },
}

#: The fields that are not a quantity though their name does not say so: a coverage field's
#: ``source`` is itself the origin of its values, and says nothing about anything else.
_NOT_A_QUANTITY_FIELDS = frozenset({("coverage_field", "source")})

#: The names a link's two ends and its stations go by. They are identities, but what the engine
#: decided and traced: a terminal's ``Serving Base Station`` is the engine's own finding.
_LINK_IDENTITIES = frozenset(
    {"serving_node_id", "previous_station_id", "target_station_id", "src_node_id", "dst_node_id"}
)

#: What a field is called when it is not a quantity: nothing stands behind an identifier, a digest,
#: a unit, the name of a quantity or of an engine, or a statement of confidence, but the thing it
#: names.
_NOT_A_QUANTITY = frozenset(
    {"schema_version", "unit", "metric", "engine_backend", "confidence_level"}
)


def origin_of(source_id: str, path: str) -> DataOrigin | None:
    """The ``Data Origin`` of the field at ``path`` of the source ``source_id`` of the dictionary.

    A field the rules name by its path has that origin. Otherwise, by the last name of its path, it
    may not be a quantity at all — an identifier (``*_id``), a digest (``*_sha256``,
    ``*_digest``), a unit, a version, the name of a quantity or of an engine, or a statement of
    confidence — and has none; save that a link's identities and everything a collector reported
    are what the engine traced and what the site said. What is left has the origin of its source
    as a whole.
    """
    chosen = _BY_PATH.get((source_id, path))
    if chosen is not None:
        return chosen
    if (source_id, path) in _NOT_A_QUANTITY_FIELDS:
        return None
    name = path.rsplit(".", 1)[-1].replace("[]", "")
    if (
        source_id != "realtime_event"
        and name not in _LINK_IDENTITIES
        and (name.endswith(("_id", "_sha256", "_digest")) or name in _NOT_A_QUANTITY)
    ):
        return None
    return _BY_SOURCE[source_id]
