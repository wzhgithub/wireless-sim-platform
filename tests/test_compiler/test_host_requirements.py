"""What a scenario requires of its host, checked where it is compiled (Seam S1; ADR-0016, Q4).

A scenario says by ``requires_sionna_rt`` that Sionna RT is to trace its channel. The compiler
refuses it on a host without Sionna RT, with the reason. Which host that is, what becomes of a
run of the scenario on each, and that nothing of a refused scenario is materialized are
``tests/test_engine_and_golden_phy/test_run_origin.py``'s subject; this is the compiler's own part.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from plugins_examples.sionna_rt_adapter import NOT_INSTALLED
from test_compiler.support import compile_happy, happy_scenario
from wsim.compiler import check_host_requirements
from wsim.contracts import CapabilityMismatchError, ScenarioSpec

#: Run in a fresh interpreter: the compiler is imported before anything else, and is then asked
#: of the host.
_LOADS_ON_ITS_OWN = """
import sys
import wsim.compiler
import wsim.runtime
import plugins_examples
from wsim.compiler import check_host_requirements
from wsim.contracts import (
    CapabilityMismatchError,
    EnvironmentSpec,
    ModelSpecRef,
    ScenarioSpec,
)

scenario = ScenarioSpec(
    scenario_id="alone",
    duration_s=1.0,
    environment=EnvironmentSpec(propagation=ModelSpecRef(type="p", version="1")),
    requires_sionna_rt=True,
)
sys.modules["sionna"] = None
sys.modules["sionna.rt"] = None
try:
    check_host_requirements(scenario)
except CapabilityMismatchError as refused:
    print(refused.details["reason"])
"""


def requiring_sionna_rt() -> ScenarioSpec:
    return happy_scenario().model_copy(update={"requires_sionna_rt": True})


def test_a_scenario_that_requires_sionna_rt_is_refused_where_the_host_lacks_it() -> None:
    with pytest.raises(CapabilityMismatchError) as refused:
        check_host_requirements(requiring_sionna_rt(), sionna_rt_available=False)

    assert refused.value.details == {
        "scenario_id": happy_scenario().scenario_id,
        "requires": "sionna_rt",
        "reason": "sionna_rt_not_installed",
    }
    assert "requires Sionna RT" in str(refused.value)


def test_a_scenario_that_requires_sionna_rt_is_not_refused_where_the_host_has_it() -> None:
    check_host_requirements(requiring_sionna_rt(), sionna_rt_available=True)


def test_the_refusal_names_the_reason_the_adapter_writes_when_it_falls_back() -> None:
    """One spelling on both sides: the reason a host is refused the scenario is the reason the
    Sionna RT adapter writes into a trace it answered in Sionna RT's place."""
    with pytest.raises(CapabilityMismatchError) as refused:
        check_host_requirements(requiring_sionna_rt(), sionna_rt_available=False)

    assert refused.value.details["reason"] == NOT_INSTALLED


def test_a_scenario_that_does_not_require_sionna_rt_compiles_on_a_host_without_it() -> None:
    """``requires_sionna_rt`` is false unless set: such a scenario is compiled on a host that has
    no Sionna RT, as every scenario was before the field existed, and says so in its plan."""
    plan = compile_happy(sionna_rt_available=False)

    assert plan.expanded_scenario.requires_sionna_rt is False


def test_the_compiler_loads_before_the_plugins_and_the_runtime_do() -> None:
    """The compiler asks the host through the Sionna RT adapter's probe. The adapter belongs to
    the example plugins, which import the runtime, which imports the compiler: imported as the
    compiler loads, it closed a cycle that showed only where the compiler was imported first —
    never under pytest, which loads the plugins beforehand. In a fresh interpreter the compiler
    is imported first, then loads, and asks the host."""
    repo_root = Path(__file__).resolve().parents[2]

    completed = subprocess.run(
        [sys.executable, "-c", _LOADS_ON_ITS_OWN],
        capture_output=True,
        text=True,
        check=False,
        cwd=repo_root,
        env={**os.environ, "PYTHONPATH": str(repo_root)},
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.strip() == "sionna_rt_not_installed"
