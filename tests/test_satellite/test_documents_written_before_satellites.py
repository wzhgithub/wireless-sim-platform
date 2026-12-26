"""What the platform wrote before satellites read exactly as it did.

The contracts the satellite line adds (ADR-0015) are added by default or left out altogether, so
a scenario, a preset and an experiment written before still validate, and — which is what a digest
is for — still have the canonical digest they had. The digests below were computed from the
documents as they stood before the satellite line touched a contract; a field added to one of
these models without a default that keeps its dump unchanged would move every one of them.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from golden import support as golden
from test_engine_and_golden_phy import support as phy

from wsim.cli.common import load_scenario
from wsim.compiler import load_preset_file
from wsim.contracts import ExperimentSpec, ScenarioSpec, sha256_canonical

ROOT = Path(__file__).resolve().parents[2]

#: The shipped scenario documents and the digest of each, as they were before satellites.
SHIPPED_SCENARIOS: dict[str, str] = {
    "measured_link_replay.yaml": "bf25c906ffd1567e5b1d1790cac43a17826a998f7136c82ded05ce9824aa8250",
    "plain_link.yaml": "a0a290b95e81f9d55fc0827f126e0e2509e5b59d7f99a5b3aebc12ff417ab421",
    "red_blue_jamming.yaml": "6e85bd6b46270b26be112e772e71fcc027c8a0b1d7c9c9bb4e522ec09ce92b87",
    "tdma_backbone.yaml": "21c43877a69bc94f2bc49bd2205a21cc9998ab10b40e30820955402022f1cf89",
}

#: The shipped preset bundles and the digest of each, as they were before satellites.
SHIPPED_PRESETS: dict[str, str] = {
    "measured_link_replay.yaml": "80e386e2838ca6e6eda0363ec5e4a792ab0e42769ea99db3c801a849fdf788e7",
    "red_blue_jamming.json": "fd4a227ac92e408d12593ca5b0ebd74d09cf55aea11af706845158d9f4903abf",
    "tdma_backbone.yaml": "bd045c7031e4988d7ae66c5bd47bf2f872fe37d1f39c2f4101e6c38c47896a1c",
}

#: The experiment shipped as a sweep over the plain link.
SHIPPED_EXPERIMENT = (
    "plain_link_sweep.json",
    "942b3c98ff7c4392369e5fa8684d294fd7a1b97d00e73b99cb4cb33211ad8d88",
)

#: The scenarios the golden cases are built from, and the digest of each.
GOLDEN_FIXTURES: dict[str, str] = {
    "plain_link": "a0a290b95e81f9d55fc0827f126e0e2509e5b59d7f99a5b3aebc12ff417ab421",
    "jammed_link": "acd1cdc30fa31fae49241454954aa950639fbfc07562e00d422e0a92cd060e09",
    "co_channel_link": "a484d45037530e3a72812fec514bb4842663d49523d8555099d34b879f660708",
    "mesh": "c3f88a6b4ab0ce078a510539f71cec2d43cbd978956db9446d5b8a8d9bc1b5aa",
    "small_marl_mesh": "701ac5861a9946ac3fb42a3e6a49adc2ba5c0a1ec4f380788ce7b1ac71147a30",
    "single_link_scenario": "499b07a558d9062615f8e9648d89d269c679fb165a084af844cb4c5acf94177a",
    "heterogeneous_64_scenario": "ec7a8083b2744a417f1895764544aefb222142a98f53f300ca62d249245429bf",
}


def golden_fixture(name: str) -> ScenarioSpec:
    """The scenario the golden cases build under ``name``, built as they build it."""
    builders: dict[str, Callable[[], ScenarioSpec]] = {
        "plain_link": golden.plain_link,
        "jammed_link": golden.jammed_link,
        "co_channel_link": golden.co_channel_link,
        "mesh": golden.mesh,
        "small_marl_mesh": golden.small_marl_mesh,
        "single_link_scenario": phy.single_link_scenario,
        "heterogeneous_64_scenario": phy.heterogeneous_64_scenario,
    }
    return builders[name]()


@pytest.mark.parametrize(("name", "digest"), sorted(SHIPPED_SCENARIOS.items()))
def test_a_shipped_scenario_keeps_the_digest_it_had(name: str, digest: str) -> None:
    scenario = load_scenario(ROOT / "scenarios_examples" / name)

    assert sha256_canonical(scenario) == digest


@pytest.mark.parametrize(("name", "digest"), sorted(SHIPPED_PRESETS.items()))
def test_a_shipped_preset_keeps_the_digest_it_had(name: str, digest: str) -> None:
    preset = load_preset_file(ROOT / "presets_examples" / name)

    assert sha256_canonical(preset) == digest


def test_the_shipped_experiment_keeps_the_digest_it_had() -> None:
    name, digest = SHIPPED_EXPERIMENT
    document = json.loads((ROOT / "scenarios_examples" / name).read_text(encoding="utf-8"))

    experiment = ExperimentSpec.model_validate(document)

    assert sha256_canonical(experiment) == digest


@pytest.mark.parametrize(("name", "digest"), sorted(GOLDEN_FIXTURES.items()))
def test_a_scenario_of_the_golden_cases_keeps_the_digest_it_had(name: str, digest: str) -> None:
    assert sha256_canonical(golden_fixture(name)) == digest
