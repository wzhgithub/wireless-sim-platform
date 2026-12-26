"""Official ``Scenario Preset`` bundles, and the places the Digital Twin ships.

The bundles are the files beside this marker, each one referenced from a ``ScenarioSpec`` through
``preset_refs`` (see ``README.md``). :mod:`presets_examples.venues` builds the ``Twin Venue``
documents the Digital Twin opens with and the scenes made in them, and
:mod:`presets_examples.high_speed_heterogeneous` the corridor of its preset.

The directory is a package, as ``plugins_examples`` and ``scripts`` are, so that each module in it
has one name — ``presets_examples.venues.campus_binjiang``, never ``venues.campus_binjiang`` —
under which the type checker, the tests and the gateway's image all find it.
"""
