"""A satellite enters the ``Interference Coupling`` only while a node on the ground can see it.

The cut is by geometry and not by the graph of ``Logical Link`` s (ADR-0004 stands: coupling is
pruned by the overlap of bands and by ``I/N`` or the floor of received power, never by the
``Logical Link`` graph). A satellite that a node on the ground has below its horizon, or that the
Earth stands between, is kept out of the coupling altogether; one above the horizon is judged by
the rule like any other transmitter — its band must overlap the receiver's, and the power it
delivers must pass the pruning policy — and the coupling follows the satellite across the horizon
as the engine refreshes it.
"""

from __future__ import annotations

from typing import Any

from wsim.engine_ref import ReferenceDiscreteEventAdapter

from .support import (
    ANTIPODE_PHASE_DEG,
    S_BAND,
    orbiting_constellation,
    satellite_node,
    single_pass_scenario,
)
from .test_satellite_node import prepared

TERMINAL = "iface:ue:rf0"
SATELLITE = "iface:sat-1:service"
#: A loss that lets a satellite's isotropic transmission through the ``I/N`` rule: the free-space
#: loss at a metre, grown with the distance. The default rule prunes it under a realistic loss.
LOW_LOSS: dict[str, Any] = {"exponent": 1.0}
REALISTIC_LOSS: dict[str, Any] = {"exponent": 3.0}


def pairs(adapter: ReferenceDiscreteEventAdapter) -> set[tuple[str, str]]:
    return {(edge.src_id, edge.dst_id) for edge in adapter.coupling_edges()}


# ---------------------------------------------------------------------------
# Below the horizon, above it
# ---------------------------------------------------------------------------


def test_a_satellite_below_the_horizon_is_kept_out_of_the_coupling() -> None:
    """A satellite over the antipode of the park, transmitting in the terminal's band with a loss
    that would pass the rule: the Earth is between the two, and there is no coupling."""
    adapter = prepared(
        single_pass_scenario(propagation="prop.log_distance.v1", **LOW_LOSS),
        constellation=orbiting_constellation(ANTIPODE_PHASE_DEG),
    )

    assert pairs(adapter) == set()


def test_a_satellite_above_the_horizon_is_judged_by_the_rule_of_bands() -> None:
    overhead = single_pass_scenario(propagation="prop.log_distance.v1", **LOW_LOSS)
    heard = prepared(overhead)
    other_band = prepared(
        single_pass_scenario(
            propagation="prop.log_distance.v1",
            satellite_band=(5.9e9, 20e6),  # the terminal listens in S band; this is not S band
            **LOW_LOSS,
        )
    )

    assert pairs(heard) == {(TERMINAL, SATELLITE)}
    assert pairs(other_band) == set()


def test_a_satellite_above_the_horizon_is_judged_by_the_rule_of_i_over_n() -> None:
    """The same satellite over the park in the same band: with a loss that lets its power through
    it couples into the terminal, and under a realistic loss the rule prunes it."""
    loud = prepared(single_pass_scenario(propagation="prop.log_distance.v1", **LOW_LOSS))
    faint = prepared(single_pass_scenario(propagation="prop.log_distance.v1", **REALISTIC_LOSS))

    assert pairs(loud) == {(TERMINAL, SATELLITE)}
    assert pairs(faint) == set()


def test_the_coupling_follows_the_satellite_across_the_horizon() -> None:
    """The terminal's is the interface that may transmit, so the coupling runs from it into the
    satellite: present while the satellite is above the terminal's horizon, gone once it has set,
    as the engine refreshes the graph on its period."""
    adapter = prepared(
        single_pass_scenario(duration_s=500.0, propagation="prop.log_distance.v1", **LOW_LOSS)
    )

    assert pairs(adapter) == {(TERMINAL, SATELLITE)}
    adapter.step_until(450.0)
    assert pairs(adapter) == set()

    view = adapter.snapshot_views(["node:ue"])["node:ue"].extra
    assert view["satellite_visible"]["sat-1"] is False
    assert view["satellite_elevation_deg"]["sat-1"] < 0.0


def test_the_cut_is_by_geometry_and_not_by_the_logical_links() -> None:
    """A satellite couples into every receiver its power reaches, whether or not a ``Logical Link``
    joins them (ADR-0004): a second terminal in the same band, linked to nothing, has the
    satellite's transmission coupled into it while the satellite is above its horizon, and not
    once the Earth is between them."""
    from test_engine_and_golden_phy.support import (
        ScenarioBuilder,
        interface,
        profile,
    )

    from wsim.contracts import LinkRole, NodeRole

    builder = ScenarioBuilder("unlinked", duration_s=500.0)
    builder.with_propagation("prop.log_distance.v1", **LOW_LOSS)
    builder.with_profiles(
        profile("terminal", NodeRole.TERMINAL, interface("rf0", S_BAND)),
        profile(
            "satellite",
            NodeRole.SATELLITE,
            interface("service", S_BAND),
            mobility="mob.orbit.v1",
        ),
    )
    builder.with_node("ue", "terminal", position=(0.0, 0.0, 1.5))
    builder.with_node("bystander", "terminal", position=(300.0, 200.0, 1.5))
    builder.nodes["sat-1"] = satellite_node()
    builder.with_link("ue", "rf0", "sat-1", "service", link_id="service-up", role=LinkRole.SERVICE)
    builder.with_link(
        "sat-1", "service", "ue", "rf0", link_id="service-down", role=LinkRole.SERVICE
    )
    spec = builder.build().model_copy(update={"constellation_ref": "test-orbit@1.0.0"})

    adapter = prepared(spec)
    assert (SATELLITE, "iface:bystander:rf0") in pairs(adapter)
    assert (TERMINAL, SATELLITE) in pairs(adapter)

    adapter.step_until(450.0)
    assert (SATELLITE, "iface:bystander:rf0") not in pairs(adapter)
    assert (TERMINAL, SATELLITE) not in pairs(adapter)
    # Two terminals on the ground: the one the link lets transmit is heard by the other.
    assert (TERMINAL, "iface:bystander:rf0") in pairs(adapter)


def test_two_satellites_do_not_couple_in_this_tier() -> None:
    from test_engine_and_golden_phy.support import ScenarioBuilder, interface, profile

    from wsim.contracts import LinkRole, NodeRole

    # A transparent constellation declares no Inter-Satellite Links, and a scenario under one may
    # declare none: two of its satellites are no pair, however near they stand.
    sky = orbiting_constellation(plane_count=2, satellites_per_plane=2)
    builder = ScenarioBuilder("two-satellites", duration_s=10.0)
    builder.with_propagation("prop.log_distance.v1", **LOW_LOSS)
    builder.with_profiles(
        profile("terminal", NodeRole.TERMINAL, interface("rf0", S_BAND)),
        profile(
            "satellite",
            NodeRole.SATELLITE,
            interface("service", S_BAND),
            mobility="mob.orbit.v1",
        ),
    )
    builder.with_node("ue", "terminal", position=(0.0, 0.0, 1.5))
    for name, plane in (("sat-1", 0), ("sat-2", 1)):
        builder.nodes[name] = satellite_node(name, plane_index=plane)
    builder.with_link("ue", "rf0", "sat-1", "service", link_id="service-up", role=LinkRole.SERVICE)
    spec = builder.build().model_copy(update={"constellation_ref": "test-orbit@1.0.0"})

    adapter = prepared(spec, constellation=sky)

    assert (SATELLITE, "iface:sat-2:service") not in pairs(adapter)
    assert ("iface:sat-2:service", SATELLITE) not in pairs(adapter)
