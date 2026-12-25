"""Builders and readers for the twin service tests (seams S3 and S4).

Everything is plain deterministic data. The scenarios are small enough to run in a moment and
are compiled and executed by the real compiler and reference engine.
"""

from __future__ import annotations

from typing import Any

import httpx
from fastapi.testclient import TestClient

from wsim.contracts import ErrorEnvelope, TwinSceneBundle, TwinVenue, TwinVenueRef

#: The scheme an access token is presented under.
TOKEN_BEARER = "Bearer"


def envelope(response: httpx.Response | TestClient, status: int, error_code: str) -> dict[str, Any]:
    """The error envelope ``response`` answered with, at its exact status and with its code."""
    assert response.status_code == status, response.text
    body: dict[str, Any] = response.json()
    assert set(body) == {"error_code", "message", "details"}, body
    assert body["error_code"] == error_code, body
    assert body["message"]
    assert ErrorEnvelope.model_validate(body) is not None
    return body


# --------------------------------------------------------------------------
# A small venue and scene with a Live Site, for runs that finish in a moment
# --------------------------------------------------------------------------


def small_venue(*, live_site: bool = True) -> TwinVenue:
    """A venue of 200 m by 100 m with one wall. With a Live Site, the station ``bs-1`` and the wall
    are locked, and the venue names the factory default of the site by its digest."""
    from wsim.contracts import SiteBoundaryConfig, VenueKind, VenueObstacle, sha256_canonical
    from wsim.twin.live import live_site_state

    wall = VenueObstacle(
        obstacle_id="wall",
        name="the site's partition",
        shape="box",
        position_m=(100.0, 50.0, 2.0),
        size_m=(1.0, 40.0, 4.0),
        attenuation_db=20.0,
        site_locked=live_site,
        editable=not live_site,
    )
    venue = TwinVenue(
        venue_id="small-venue",
        version="1.0.0",
        name="A small venue",
        kind=VenueKind.INDOOR_LAB,
        bounds_m=(0.0, 200.0, 0.0, 100.0, 0.0, 10.0),
        obstacles=(wall,),
        site_boundary=SiteBoundaryConfig(
            has_live_site=live_site,
            locked_node_ids=("bs-1",) if live_site else (),
            locked_obstacle_ids=("wall",) if live_site else (),
            boundary_statement="the site is read only",
        ),
    )
    if not live_site:
        return venue
    scene = small_scene(venue, duration_s=1.0)
    digest = sha256_canonical(live_site_state(venue, scene))
    return venue.model_copy(
        update={
            "site_boundary": venue.site_boundary.model_copy(
                update={"factory_default_snapshot_sha256": digest}
            )
        }
    )


def small_scene(
    venue: TwinVenue, *, duration_s: float = 2.0, rate_pps: float = 20.0
) -> TwinSceneBundle:
    """Two base stations and two terminals in ``venue``, each terminal sending to a station, with
    a jammer that a live edit can switch on."""
    from test_gateway_and_cli.support import (
        SLOT,
        ScenarioBuilder,
        interface,
        profile,
        terminal_profile,
    )

    from wsim.contracts import NodeRole, sha256_canonical
    from wsim.twin.estimator import stations_and_terminals  # noqa: F401  (the scene is valid for it)

    station = profile("station", NodeRole.GATEWAY, interface("rf0", tx_power_dbm=30.0))
    del SLOT
    builder = ScenarioBuilder("small-scene", duration_s=duration_s)
    builder.with_profiles(station, terminal_profile("phone", tx_power_dbm=20.0))
    builder.with_node("bs-1", "station", (40.0, 50.0, 8.0))
    builder.with_node("bs-2", "station", (160.0, 50.0, 8.0))
    builder.with_node("ue-1", "phone", (60.0, 50.0, 1.5))
    builder.with_node("ue-2", "phone", (140.0, 50.0, 1.5))
    builder.with_node("jam", "phone", (100.0, 90.0, 1.5))
    builder.with_link("ue-1", "bs-1")
    builder.with_link("ue-2", "bs-2")
    builder.with_link("jam", "bs-1")
    builder.with_flow("up-1", "ue-1", "bs-1", rate_pps=rate_pps)
    builder.with_flow("up-2", "ue-2", "bs-2", rate_pps=rate_pps)
    builder.with_jammer("barrage", "jam")
    scenario = builder.build()
    return TwinSceneBundle(
        bundle_id="small-scene",
        name="A small scene",
        description="",
        venue=TwinVenueRef(
            venue_id=venue.venue_id, version=venue.version, sha256=sha256_canonical(venue)
        ),
        scenario=scenario,
    )


def wait_for_job(client: TestClient, job_id: str, *, timeout_s: float = 120.0) -> dict[str, Any]:
    """Follow a job over HTTP until it ends, and return it as JSON."""
    import time

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        job: dict[str, Any] = client.get(f"/api/v1/jobs/{job_id}").json()
        if job["status"] in ("succeeded", "failed", "cancelled"):
            return job
        time.sleep(0.02)
    raise AssertionError(f"job {job_id} did not finish in {timeout_s:g} s")


def open_small_session(
    client: TestClient, *, live_site: bool = True, duration_s: float = 2.0
) -> dict[str, Any]:
    """Store the small venue and scene as the signed-in user's, and open a session on them."""
    venue = small_venue(live_site=live_site)
    assert (
        client.post(
            "/api/v1/twin/venues", json={"venue": venue.model_dump(mode="json")}
        ).status_code
        == 201
    )
    scene = small_scene(venue, duration_s=duration_s)
    saved = client.post("/api/v1/twin/scenes", json={"bundle": scene.model_dump(mode="json")})
    assert saved.status_code == 201, saved.text
    opened = client.post(
        "/api/v1/twin/sessions",
        json={
            "bundle": scene.model_dump(mode="json"),
            "engine_backend": "python_ref",
            "window_ms": 100,
        },
    )
    assert opened.status_code == 201, opened.text
    session: dict[str, Any] = opened.json()
    return session


def base_run_of(client: TestClient, session_id: str) -> dict[str, Any]:
    """Compute a session's scene from the beginning and wait for the run to end."""
    queued = client.post(f"/api/v1/twin/sessions/{session_id}/run")
    assert queued.status_code == 202, queued.text
    job = wait_for_job(client, queued.json()["job_id"])
    assert job["status"] == "succeeded", job
    return job
