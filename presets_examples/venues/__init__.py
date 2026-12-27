"""The venues the platform ships, and the scenes and vocabularies that come with them.

Five ``Twin Venue`` documents belong to the Digital Twin — 滨江科创园, 小园区, 步行园区, 实验室
and 厂房 — and a sixth, the corridor of the High-Speed Heterogeneous Network simulation, is built
beside them by :mod:`presets_examples.high_speed_heterogeneous`. With them come twelve scenes
(three ``Load Level`` s of the park, one each for the small campus, the walking campus and the
laboratory, five for the factory's demonstrations and one for the corridor) and five vocabularies.
步行园区 is the campus of the reference page 课题四, laid out as the page's own code lays it out;
its scene is the page's network, and the ``Scenario Preset`` ``presets_examples/campus_walk.yaml``
is made to be run in it.

Every builder here is plain deterministic code: it reads no clock and no unseeded random generator,
and no file but the one the park's geometry is shipped in, so the platform ships the same documents
on every host, and a venue, a scene or a vocabulary built twice has one digest. To put all of it
into a store, call :func:`wsim.store.twin_store.seed_builtin_twin_catalog`.

Each venue's module builds its venue, the scenario run in it and its scene, and exports them
by the same names — ``build_<venue>_venue``, ``build_<venue>_scenario`` and
``build_<venue>_bundle`` — all of which are re-exported here.
"""

from __future__ import annotations

import functools
from collections.abc import Callable, Mapping

from presets_examples.venues.campus_binjiang import (
    build_campus_binjiang_bundle,
    build_campus_binjiang_bundles,
    build_campus_binjiang_scenario,
    build_campus_binjiang_venue,
)
from presets_examples.venues.campus_small import (
    build_campus_small_bundle,
    build_campus_small_scenario,
    build_campus_small_venue,
)
from presets_examples.venues.campus_walk import (
    build_campus_walk_bundle,
    build_campus_walk_scenario,
    build_campus_walk_venue,
)
from presets_examples.venues.factory_demo import (
    FACTORY_DEMONSTRATIONS,
    build_factory_bundles,
    build_factory_venue,
)
from presets_examples.venues.lab_studio import (
    LabField,
    build_lab_bundle,
    build_lab_fields,
    build_lab_measured_walks,
    build_lab_ray_fields,
    build_lab_scenario,
    build_lab_venue,
    lab_field_uri,
    live_site_boundary,
    live_site_default_state,
    store_lab_fields,
)
from presets_examples.venues.terminology import (
    CANONICAL_TERMS,
    build_builtin_terminology_profiles,
)
from wsim.contracts import PrecomputedFieldRef, TwinSceneBundle, TwinVenue
from wsim.store import SqliteArtifactStore
from wsim.store.twin_store import BuiltinCatalog

#: The venues the Digital Twin ships, in the order its overview shows them. The corridor of
#: the high-speed preset is built after these.
DIGITAL_TWIN_VENUE_IDS: tuple[str, ...] = (
    "campus-binjiang",
    "campus-small",
    "campus-walk",
    "lab-studio",
    "factory-demo",
)


@functools.lru_cache(maxsize=1)
def build_builtin_catalog() -> BuiltinCatalog:
    """Everything the platform ships, assembled at most once in a process and then shared.

    Each scene names its venue by the digest that venue has when it is built here, so the
    venues are built together and the scenes are built on them. Putting them together means
    placing a thousand nodes and their links, which a gateway that seeds several stores, or
    a test suite that seeds one for each test, need not do every time.

    What the catalog holds is therefore shared by everyone who asks for it. Its models are
    frozen, but they hold dictionaries, so it is read-only by agreement and not by force: a
    caller that wants another scene makes a copy of one (``model_copy``) instead of writing
    into it. :func:`build_builtin_catalog_fresh` assembles the catalog again, and
    ``build_builtin_catalog.cache_clear()`` lets go of what was assembled.
    """
    return build_builtin_catalog_fresh()


def build_builtin_catalog_fresh() -> BuiltinCatalog:
    """Everything the platform ships, assembled again from the builders on every call.

    This is what :func:`build_builtin_catalog` assembles once and then shares. It is kept
    apart from that cache so that whether the builders give the same documents twice can be
    tested by building twice for real.
    """
    # Imported here, and not at the top of the module: the corridor's builders import this
    # package's helpers, so the two modules must not load each other.
    from presets_examples.high_speed_heterogeneous import (
        build_high_speed_bundle,
        build_high_speed_venue,
    )

    binjiang = build_campus_binjiang_venue()
    small = build_campus_small_venue()
    walk = build_campus_walk_venue()
    lab = build_lab_venue()
    factory = build_factory_venue()
    corridor = build_high_speed_venue()
    return BuiltinCatalog(
        venues=(binjiang, small, walk, lab, factory, corridor),
        bundles=(
            *build_campus_binjiang_bundles(binjiang),
            build_campus_small_bundle(small),
            build_campus_walk_bundle(walk),
            build_lab_bundle(lab),
            *build_factory_bundles(factory),
            build_high_speed_bundle(corridor),
        ),
        profiles=build_builtin_terminology_profiles(),
    )


def build_all_builtin_venues() -> tuple[TwinVenue, ...]:
    """The five venues of the Digital Twin, then the corridor of the high-speed preset."""
    return build_builtin_catalog().venues


def build_all_builtin_bundles() -> tuple[TwinSceneBundle, ...]:
    """The twelve scenes the platform ships, in the order of their venues: the park's three
    ``Load Level`` s first, within capacity, at the edge and over it."""
    return build_builtin_catalog().bundles


#: What puts each venue's precomputed fields into a store. Only the laboratory ships any.
_FIELD_STORES: Mapping[str, Callable[[SqliteArtifactStore], tuple[PrecomputedFieldRef, ...]]] = {
    "lab-studio": store_lab_fields,
}


def store_precomputed_fields(
    store: SqliteArtifactStore, venue: TwinVenue
) -> tuple[PrecomputedFieldRef, ...]:
    """Put the precomputed fields a venue ships into ``store``; return their references.

    Each field's document is written as a content-addressed object, under the digest of its
    bytes. The references returned are those the venue carries, so after this call the store
    holds every document the venue names. A venue that ships no fields stores none.
    """
    store_fields = _FIELD_STORES.get(venue.venue_id)
    return store_fields(store) if store_fields is not None else ()


__all__ = [
    "CANONICAL_TERMS",
    "DIGITAL_TWIN_VENUE_IDS",
    "FACTORY_DEMONSTRATIONS",
    "LabField",
    "build_all_builtin_bundles",
    "build_all_builtin_venues",
    "build_builtin_catalog",
    "build_builtin_catalog_fresh",
    "build_builtin_terminology_profiles",
    "build_campus_binjiang_bundle",
    "build_campus_binjiang_bundles",
    "build_campus_binjiang_scenario",
    "build_campus_binjiang_venue",
    "build_campus_small_bundle",
    "build_campus_small_scenario",
    "build_campus_small_venue",
    "build_campus_walk_bundle",
    "build_campus_walk_scenario",
    "build_campus_walk_venue",
    "build_factory_bundles",
    "build_factory_venue",
    "build_lab_bundle",
    "build_lab_fields",
    "build_lab_measured_walks",
    "build_lab_ray_fields",
    "build_lab_scenario",
    "build_lab_venue",
    "lab_field_uri",
    "live_site_boundary",
    "live_site_default_state",
    "store_lab_fields",
    "store_precomputed_fields",
]
