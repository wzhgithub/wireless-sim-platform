"""What a scenario requires of the host it is compiled on.

A scenario says, by ``ScenarioSpec.requires_sionna_rt``, that its channel is to be traced by Sionna
RT (ADR-0016, Q4). The compiler checks that against what the host has as it checks the primitives a
scenario requires against what the engine provides: where Sionna RT is absent the scenario is
refused, with the reason, before any of it is materialized, so that nothing of it is traced by the
built-in ray caster in Sionna RT's place.

Where Sionna RT is present nothing is rewritten either. A channel trace is computed by the tracer
the scenario's binding names, on every host: a binding that meant one thing on one host and another
elsewhere would make a run's result depend on where it ran. The Sionna RT adapter
(``plugins_examples.sionna_rt_channel``) traces with Sionna RT by its own default where it is
installed, which is all a scenario that requires Sionna RT needs in order to be traced by it.
"""

from __future__ import annotations

from wsim.contracts.errors import CapabilityMismatchError
from wsim.contracts.models import ScenarioSpec

#: What a scenario that requires Sionna RT asks of its host, as a refusal's ``details`` name it.
SIONNA_RT = "sionna_rt"
#: Why the host is refused it: Sionna RT is not installed there. Spelled as the Sionna RT adapter
#: spells the reason it writes into a trace it answered in Sionna RT's place.
SIONNA_RT_NOT_INSTALLED = "sionna_rt_not_installed"


def _ask_the_host() -> bool:
    """Whether this host has Sionna RT, by the Sionna RT adapter's own probe.

    The adapter is imported here, when the host is asked, and not as this module loads: the
    example plugins import the runtime, the runtime imports the compiler, and a compiler that
    imported them as it loaded would close a cycle of imports.
    """
    from plugins_examples.sionna_rt_adapter import is_sionna_rt_available

    return is_sionna_rt_available()


def check_host_requirements(spec: ScenarioSpec, *, sionna_rt_available: bool | None = None) -> None:
    """Refuse ``spec`` when it requires what the host lacks; return quietly otherwise.

    ``sionna_rt_available`` says whether the host has Sionna RT. Left out, the host is asked,
    through the Sionna RT adapter's own probe — the one the gateway probes its host with. A caller
    that knows its host another way, as a gateway told of it does, says so.

    A scenario that does not require Sionna RT is never refused here, whatever the host has, and
    the host is not asked of at all.
    """
    if not spec.requires_sionna_rt:
        return
    if sionna_rt_available is None:
        sionna_rt_available = _ask_the_host()
    if not sionna_rt_available:
        raise CapabilityMismatchError(
            f"scenario '{spec.scenario_id}' requires Sionna RT (requires_sionna_rt), but this host"
            " does not have it: the scenario is refused, and nothing of it is traced by the"
            " built-in ray caster in its place",
            details={
                "scenario_id": spec.scenario_id,
                "requires": SIONNA_RT,
                "reason": SIONNA_RT_NOT_INSTALLED,
            },
        )
