"""The curves of a run's satellite passes, as the gateway serves them.

The route reads the run's event trace — verified against the checksum the manifest records, as
every result of a run is — and gives the ``satellite_geometry`` events back as one series for each
pair of a terminal on the ground and a satellite, in time order. The run is the first validation
experiment, submitted to the gateway as a job the way the console submits one. A run on the ground
has no such events and is a 404, like a run without a control log; another user's run is not found,
as an unknown one is not.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from test_gateway_and_cli.support import make_access_token, make_service, make_user, plain_link

from wsim.cli.common import load_scenario
from wsim.gateway import ASGITransport, GatewayClient, create_gateway_app
from wsim.scheduler import RunExecutor
from wsim.store import SqliteArtifactStore

API = "/api/v1"
EXAMPLE = Path(__file__).resolve().parents[2] / "scenarios_examples" / "leo_single_pass.yaml"
SAMPLES = 17_001  # 1700 s at a tenth of a second, the instant of the start included


@pytest.fixture(scope="module")
def gateway(tmp_path_factory: pytest.TempPathFactory) -> Iterator[dict[str, Any]]:
    """A gateway whose store holds Alice's runs of the single pass and of a plain link on the
    ground, submitted as jobs, and a token of Bob's."""
    store = SqliteArtifactStore(tmp_path_factory.mktemp("curves-store") / "authority")
    service = make_service(store, executor=RunExecutor())
    app = create_gateway_app(service=service)
    alice = make_user(store, username="alice")
    bob = make_user(store, username="bob")

    def submitted(spec: Any) -> str:
        with GatewayClient.over_asgi(app, token=make_access_token(store, alice)) as client:
            job = client.submit_scenario(spec, idempotency_key=spec.scenario_id)
            return client.wait_for_job(job.job_id).target_ref_id

    try:
        yield {
            "app": app,
            "token": make_access_token(store, alice),
            "other_token": make_access_token(store, bob),
            "pass": submitted(load_scenario(EXAMPLE)),
            "ground": submitted(plain_link("ground-link")),
        }
    finally:
        service.close()
        store.close()


def client_for(app: FastAPI, token: str) -> httpx.Client:
    return httpx.Client(
        transport=ASGITransport(app),
        base_url="http://gateway",
        headers={"Authorization": f"Bearer {token}"},
    )


def test_the_route_gives_the_curves_of_a_run_as_one_series_per_pair(
    gateway: dict[str, Any],
) -> None:
    with client_for(gateway["app"], gateway["token"]) as client:
        response = client.get(f"{API}/runs/{gateway['pass']}/satellite-curves")

    assert response.status_code == 200, response.text
    served = response.json()
    assert served["run_id"] == gateway["pass"]
    assert served["constellation_ref"] == "starlink-gen1@1.0.0"
    # The terminal and the gateway both stand at the park, but only the terminal is joined to the
    # satellite by a Service Link: a Feeder Station is not observed (ADR-0015), so there is one
    # series, the terminal's.
    assert len(served["series"]) == 1
    [series] = served["series"]
    assert (series["node_id"], series["satellite_node_id"]) == ("ue", "sat-1")
    assert all(
        len(series[name]) == SAMPLES
        for name in series
        if name not in ("node_id", "satellite_node_id")
    )
    assert series["sim_time_s"][0] == 0.0
    assert series["sim_time_s"][-1] == pytest.approx(1700.0, abs=0.2)
    assert series["visible"][0] is False
    assert sum(series["visible"]) > 0
    for index in range(SAMPLES):
        assert series["one_way_delay_s"][index] == pytest.approx(
            series["slant_range_m"][index] / 299_792_458.0, rel=1e-12
        )
    # Below the horizon at the start, 89.6 degrees at the closest approach, above it still at the
    # end: the scenario ends two-thirds of a minute after the satellite has set, at 10 degrees.
    assert series["elevation_deg"][0] == pytest.approx(-39.62, abs=0.01)
    assert max(series["elevation_deg"]) == pytest.approx(89.57, abs=0.01)
    assert set(series) == {
        "node_id",
        "satellite_node_id",
        "sim_time_s",
        "elevation_deg",
        "azimuth_deg",
        "slant_range_m",
        "one_way_delay_s",
        "carrier_doppler_shift_hz",
        "visible",
    }


def test_a_run_on_the_ground_has_no_curves_and_is_not_found(gateway: dict[str, Any]) -> None:
    with client_for(gateway["app"], gateway["token"]) as client:
        response = client.get(f"{API}/runs/{gateway['ground']}/satellite-curves")

    assert response.status_code == 404, response.text


def test_another_users_run_is_not_found_and_an_unknown_one_too(gateway: dict[str, Any]) -> None:
    with client_for(gateway["app"], gateway["other_token"]) as client:
        assert client.get(f"{API}/runs/{gateway['pass']}/satellite-curves").status_code == 404
        assert client.get(f"{API}/runs/run-nobody/satellite-curves").status_code == 404
