"""How a scenario's ``constellation_ref`` is resolved to a ``Constellation``.

A ``Constellation`` is a document apart from the ``ScenarioSpec``, as a ``Twin Venue`` is
(ADR-0015): a scenario names one as ``constellation_id@version`` and the compiler writes the
document on the ``BuildPlan``. The compiler looks for the document in two places, in order:

* among the constellations given to :func:`wsim.compiler.compile_scenario` in ``constellations``,
  which is how a host supplies one of its own;
* among the four the platform ships (``presets_examples.constellations``), which is how a scenario
  run from the command line or submitted to a gateway names one without anything else given.

A reference that names neither is refused before any compute starts. The platform's own
constellations are imported where they are used, not here at the top: they are an examples package,
and a host where it is not installed must still be able to compile a scenario on the ground.
"""

from __future__ import annotations

from collections.abc import Mapping

from wsim.contracts import ResourceNotFoundError
from wsim.contracts.constellation import Constellation

__all__ = ["builtin_constellations", "resolve_constellation"]


def builtin_constellations() -> dict[tuple[str, str], Constellation]:
    """The constellations the platform ships, by ``(constellation_id, version)``."""
    from presets_examples.constellations import build_builtin_constellations

    return {
        (constellation.constellation_id, constellation.version): constellation
        for constellation in build_builtin_constellations()
    }


def resolve_constellation(
    ref: str, given: Mapping[tuple[str, str], Constellation] | None
) -> Constellation:
    """The ``Constellation`` that ``ref`` — ``constellation_id@version`` — names.

    ``given`` is looked at first and the platform's own constellations after. A reference without
    a version, or one that names nothing known, is a ``ResourceNotFoundError``.
    """
    constellation_id, separator, version = ref.partition("@")
    details = {"constellation_ref": ref, "constellation_id": constellation_id, "version": version}
    if not separator or not constellation_id or not version:
        raise ResourceNotFoundError(
            f"a constellation is named as constellation_id@version, and '{ref}' is not",
            details=details,
        )
    key = (constellation_id, version)
    if given is not None and key in given:
        return given[key]
    builtin = builtin_constellations().get(key)
    if builtin is not None:
        return builtin
    raise ResourceNotFoundError(f"unresolved constellation '{ref}'", details=details)
