"""Builders and readers for the end-to-end tests of the Digital Twin (seam S4).

Each helper does over HTTP what the Web Console does: it reads a scene the platform ships, opens
a session on it, queues the run that computes it, follows the job, and asks for a live edit. The
scenes are run for a few seconds of virtual time here, since these tests are about the route from
a venue to what a person reads, and not about scale: ``benchmark.py`` measures the scenes at the
sixty seconds they ship with.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from fastapi.testclient import TestClient
from test_twin_services.support import envelope, wait_for_job

from wsim.contracts import TwinSceneBundle

__all__ = ["TOKEN_BEARER", "envelope", "wait_for_job"]

#: The scheme an access token is presented under.
TOKEN_BEARER = "Bearer"

#: The scenes the platform ships that the flows open, by bundle id.
CAMPUS_SCENE = "campus-binjiang"
LAB_SCENE = "lab-studio-patrol"
HIGH_SPEED_SCENE = "high-speed-hetero"

#: How many seconds of virtual time the flows run a scene for.
CAMPUS_RUN_S = 3.0
LAB_RUN_S = 2.0

#: The statistics window the console plays a run back in.
WINDOW_MS = 100


def scene_run_for(scene: TwinSceneBundle, duration_s: float) -> TwinSceneBundle:
    """``scene`` as it runs for ``duration_s``: itself when that is how long it already runs,
    else the same scene with the run cut short and the actions its script aims after the end
    left out, since an action after the end would never run."""
    if duration_s >= scene.scenario.duration_s:
        return scene
    return scene.model_copy(
        update={
            "scenario": scene.scenario.model_copy(update={"duration_s": duration_s}),
            "timeline_actions": tuple(
                action for action in scene.timeline_actions if action.at_s <= duration_s
            ),
        }
    )


def open_session(client: TestClient, scene: TwinSceneBundle) -> dict[str, Any]:
    """Open a session on ``scene`` for the user behind ``client``, on the reference engine."""
    opened = client.post(
        "/api/v1/twin/sessions",
        json={
            "bundle": scene.model_dump(mode="json"),
            "engine_backend": "python_ref",
            "window_ms": WINDOW_MS,
        },
    )
    assert opened.status_code == 201, opened.text
    session: dict[str, Any] = opened.json()
    return session


def run_from_the_beginning(client: TestClient, session_id: str) -> dict[str, Any]:
    """Queue the run that computes a session's scene exactly, follow it, and return the job."""
    queued = client.post(f"/api/v1/twin/sessions/{session_id}/run")
    assert queued.status_code == 202, queued.text
    job = wait_for_job(client, str(queued.json()["job_id"]))
    assert job["status"] == "succeeded", job
    return job


def live_edit(
    session_id: str,
    base_run_id: str,
    edit_seq: int,
    at_s: float,
    *patches: Mapping[str, Any],
) -> dict[str, Any]:
    """An edit of a running session: ``patches`` made at ``at_s``, continuing ``base_run_id``."""
    return {
        "session_id": session_id,
        "edit_seq": edit_seq,
        "base_run_id": base_run_id,
        "edit_time_s": at_s,
        "delta_patch": [dict(patch) for patch in patches],
    }


def kinematics(seq: int, object_id: str, position_m: tuple[float, float, float]) -> dict[str, Any]:
    """One kinematics event of a probe, stamped now: whether an event is current is judged
    against the platform's clock."""
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
    return {
        "event_id": f"e-{seq}",
        "seq": seq,
        "timestamp_utc": now,
        "object_id": object_id,
        "event_type": "kinematics",
        "payload": {"position_m": list(position_m)},
    }


def wait_until(condition: Any, *, timeout_s: float = 60.0) -> None:
    """Wait for ``condition`` to hold, and fail the test when it does not in time."""
    deadline = time.monotonic() + timeout_s
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("the gateway did not reach the expected state in time")
        time.sleep(0.02)
