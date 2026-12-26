"""The handshake of the control protocol, as the platform reads an engine's answers.

The frames are written by hand, as an engine writes them, and read by the functions the process
and the adapter use (:mod:`wsim.engine_lena.protocol`). The stub engine of the other tests answers
as a healthy engine does; here are the answers that are not healthy, among them the one the runner
had before its repair, which put the manifest's own members into the answer in place of the
manifest.

Seams: ``checked_hello`` and ``checked_manifest``, the two checks every engine passes before a run.
"""

from __future__ import annotations

from typing import Any

import pytest

from test_engine_lena.support import LENA_BASELINE_ID, LENA_CAPABILITY_API, lena_manifest
from wsim.contracts import EngineExecutionError
from wsim.engine_lena.protocol import (
    PROTOCOL_VERSION,
    Hello,
    checked_hello,
    checked_manifest,
    decode_frame,
    encode_frame,
)

SEED = 42


def answer(req_id: int, **members: Any) -> dict[str, Any]:
    """An answer of ``ok: true`` to request ``req_id``, carrying ``members``."""
    return {"req_id": req_id, "ok": True, **members}


def test_the_answer_to_capability_is_read_from_its_manifest_member() -> None:
    published = lena_manifest().model_dump(mode="json")

    manifest = checked_manifest(answer(2, manifest=published))

    assert manifest == lena_manifest()
    assert manifest.engine_capability_api == LENA_CAPABILITY_API
    assert manifest.ns3_baseline_id == LENA_BASELINE_ID


def test_the_same_answer_over_the_wire_is_read_back_as_it_was_written() -> None:
    """What the engine writes on its stream is one line of JSON: the platform reads that."""
    frame = decode_frame(encode_frame(answer(2, manifest=lena_manifest().model_dump(mode="json"))))

    assert checked_manifest(frame) == lena_manifest()


@pytest.mark.parametrize(
    "without", [{}, {"manifest": None}, {"manifest": "1.1.0"}, {"manifest": []}]
)
def test_an_answer_to_capability_that_carries_no_manifest_is_refused_and_says_which_member(
    without: dict[str, Any],
) -> None:
    with pytest.raises(EngineExecutionError) as refused:
        checked_manifest(answer(2, **without))

    assert refused.value.details["reason"] == "protocol_violation"
    assert refused.value.details["violation"] == "missing_member"
    assert refused.value.details["member"] == "manifest"
    assert refused.value.details["command"] == "capability"
    assert "without a manifest" in str(refused.value)
    assert refused.value.http_status == 500  # a faulty engine, not a bad request


def test_an_engine_that_puts_the_manifest_s_own_members_into_the_answer_is_refused_by_name() -> (
    None
):
    """The form the runner had before its repair: every member of the manifest beside ``req_id``
    and ``ok``, and no ``manifest``. The reason names what the engine did, so the build is known."""
    bare = answer(2, **lena_manifest().model_dump(mode="json"))
    assert "manifest" not in bare and "engine_capability_api" in bare

    with pytest.raises(EngineExecutionError) as refused:
        checked_manifest(bare)

    assert refused.value.details["reason"] == "protocol_violation"
    assert refused.value.details["violation"] == "manifest_not_nested"
    assert refused.value.details["command"] == "capability"
    assert "manifest" in str(refused.value) and "'manifest'" in str(refused.value)
    assert "engine_capability_api" in refused.value.details["engine_frame"]


def test_a_manifest_that_is_not_of_the_frozen_form_is_the_engine_s_fault() -> None:
    published = lena_manifest().model_dump(mode="json")
    published["primitives"] = [{"primitive_id": "prop.nr_38901.v1"}]  # no category, no version

    with pytest.raises(EngineExecutionError) as faulty:
        checked_manifest(answer(2, manifest=published))

    assert faulty.value.details["reason"] == "invalid_engine_output"
    assert {
        "path": ["primitives", 0, "category"],
        "message": "Field required",
    } in faulty.value.details["violations"]
    assert "frozen" in str(faulty.value)


def test_a_greeting_of_the_right_protocol_and_seed_is_read_and_one_of_another_is_refused() -> None:
    greeting = {
        "req_id": 1,
        "ok": True,
        "protocol_version": PROTOCOL_VERSION,
        "engine_id": "ns3-5g-lena",
        "lena_version": "v5.4",
        "ns3_version": "ns-3.49",
        "capability_api": LENA_CAPABILITY_API,
        "image_digest": "sha256:" + "a" * 64,
        "seed": SEED,
    }

    hello = checked_hello(greeting, seed=SEED)

    assert isinstance(hello, Hello)
    assert (hello.capability_api, hello.image_digest) == (LENA_CAPABILITY_API, "sha256:" + "a" * 64)
    with pytest.raises(EngineExecutionError) as other_run:
        checked_hello({**greeting, "seed": SEED + 1}, seed=SEED)

    assert other_run.value.details["violation"] == "seed_echo"
