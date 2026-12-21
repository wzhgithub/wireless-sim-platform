"""Boundary tests for the deterministic RNG streams (AGENTS.md rule 2, shared-context §3)."""

from __future__ import annotations

import hashlib
import random

import numpy as np
import pytest

from wsim.contracts.protocols import DeterministicRng
from wsim.store import SeededRng, derive_stream_seed


def _draws(rng: DeterministicRng) -> list[float]:
    return [
        rng.random(),
        rng.uniform(-3.5, 7.25),
        rng.gauss(2.0, 0.5),
        float(rng.integers(-4, 9)),
    ]


def test_same_base_seed_and_stream_key_produce_identical_sequence() -> None:
    assert _draws(SeededRng(42, "channel/n0")) == _draws(SeededRng(42, "channel/n0"))


def test_stream_seed_follows_settled_sha256_pcg64_rule() -> None:
    expected_seed = int.from_bytes(hashlib.sha256(b"42:channel/n0").digest()[:8], "big")
    assert derive_stream_seed(42, "channel/n0") == expected_seed

    # The settled ruling is the oracle: an independently built PCG64 generator on the
    # derived seed must reproduce the stream exactly.
    oracle = np.random.Generator(np.random.PCG64(expected_seed))
    rng = SeededRng(42, "channel/n0")
    assert rng.random() == float(oracle.random())
    assert rng.uniform(-3.5, 7.25) == float(oracle.uniform(-3.5, 7.25))
    assert rng.gauss(2.0, 0.5) == float(oracle.normal(2.0, 0.5))
    assert rng.integers(-4, 9) == int(oracle.integers(-4, 9))


def test_different_base_seed_or_stream_key_gives_independent_streams() -> None:
    reference = _draws(SeededRng(42, "channel/n0"))
    assert _draws(SeededRng(43, "channel/n0")) != reference
    assert _draws(SeededRng(42, "channel/n1")) != reference


def test_fork_children_are_independent_of_each_other() -> None:
    parent = SeededRng(7, "control")
    assert _draws(parent.fork("a")) != _draws(parent.fork("b"))
    assert _draws(parent.fork("a")) != _draws(parent)


def test_forking_never_advances_the_parent_sequence() -> None:
    parent = SeededRng(7, "control")
    before = _draws(parent)
    _draws(parent.fork("a"))
    _draws(parent.fork("b"))
    after = _draws(parent)

    untouched = SeededRng(7, "control")
    assert before + after == _draws(untouched) + _draws(untouched)


def test_adding_a_sibling_stream_does_not_alter_existing_streams() -> None:
    def run(with_sibling: bool) -> tuple[list[float], list[float], list[float]]:
        parent = SeededRng(7, "control")
        a = parent.fork("a")
        first = [_draws(a), _draws(parent)]
        if with_sibling:
            _draws(parent.fork("c"))
            _draws(SeededRng(7, "control/zzz-new"))
        second = [_draws(a), _draws(parent)]
        return first[0] + second[0], first[1] + second[1], _draws(parent.fork("b"))

    assert run(with_sibling=False) == run(with_sibling=True)


def test_fork_is_addressable_as_a_hierarchical_stream_key() -> None:
    assert _draws(SeededRng(7, "control").fork("a")) == _draws(SeededRng(7, "control/a"))
    assert SeededRng(7, "control").fork("a").stream_id == "control/a"


def test_stream_id_is_the_stream_key() -> None:
    assert SeededRng(0, "mobility").stream_id == "mobility"


def test_draws_return_plain_python_scalars_in_range() -> None:
    rng = SeededRng(1, "ranges")
    value = rng.random()
    assert type(value) is float and 0.0 <= value < 1.0
    assert type(rng.uniform(2.5, 2.5)) is float
    for _ in range(64):
        drawn = rng.integers(-2, 3)
        assert type(drawn) is int and -2 <= drawn < 3


def test_streams_never_touch_global_rng_state() -> None:
    random.seed(2024)
    np.random.seed(1234)
    python_state = random.getstate()
    numpy_state = np.random.get_state()

    _draws(SeededRng(5, "isolation"))

    assert random.getstate() == python_state
    numpy_after = np.random.get_state()
    assert numpy_after[0] == numpy_state[0]
    assert np.array_equal(numpy_after[1], numpy_state[1])
    assert numpy_after[2:] == numpy_state[2:]


def test_rejects_non_integer_seed_and_empty_or_ambiguous_stream_keys() -> None:
    with pytest.raises(TypeError):
        SeededRng(1.5, "x")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="stream_key"):
        SeededRng(1, "")
    with pytest.raises(ValueError, match="sub_key"):
        SeededRng(1, "a").fork("")
    with pytest.raises(ValueError, match="sub_key"):
        SeededRng(1, "a").fork("b/c")
