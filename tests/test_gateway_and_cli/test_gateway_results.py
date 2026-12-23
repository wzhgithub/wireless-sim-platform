"""Seam S5 — the console's result data and downloads: what one run holds, as its user reads it.

The console draws a run's two charts and its control-decision list without ever loading the raw
traces, and offers the raw files for download. Every expectation here is derived from the trace
the authoritative store holds — read through the store's own readers, addressed by the run's own
manifest — never from the code under test.
"""

from __future__ import annotations

import io
import ssl
import zipfile
from collections import Counter
from dataclasses import dataclass
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from wsim.contracts import (
    ControlReplayEntry,
    PacketEventRecord,
    RunManifest,
    canonical_json_bytes,
    sha256_bytes,
)
from wsim.gateway import ASGITransport, GatewayClient, create_gateway_app
from wsim.runtime.trace import (
    CONTROL_LOG_CATEGORY,
    EVENT_TRACE_CATEGORY,
    PACKET_TRACE_CATEGORY,
    read_control_replay_parquet,
    read_packet_trace_parquet,
    trace_uri,
)
from wsim.scheduler import RunExecutor
from wsim.store import SqliteArtifactStore

from .support import (
    LiveGateway,
    control_binding,
    jammed_link,
    lenient_hop,
    lenient_plugins,
    lenient_sensing,
    make_access_token,
    make_service,
    make_user,
    plain_link,
    victims_scope,
    with_control,
)

API = "/api/v1"
PARQUET_MEDIA_TYPE = "application/octet-stream"


# --------------------------------------------------------------------------
# The world: a store, a gateway and four runs of two users
# --------------------------------------------------------------------------


@dataclass
class World:
    """Four runs — one plain, one jammed, one controlled, one of another user — and the clients."""

    store: SqliteArtifactStore
    service: Any
    app: FastAPI
    as_alice: httpx.Client
    as_bob: httpx.Client
    as_admin: httpx.Client
    alice_token: str
    run_plain: str
    run_jammed: str
    run_controlled: str
    run_bob: str


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> Any:
    """A gateway whose store holds the runs the result and download tests read.

    Alice submitted a plain link (no control log), a jammed link (hop failures to chart), the
    same jammed link under the sensing and hop control policies (a control replay log), and Bob
    submitted a run of his own to be refused to Alice.
    """
    root = tmp_path_factory.mktemp("results-store")
    store = SqliteArtifactStore(root / "store")
    service = make_service(store, executor=RunExecutor(plugins=lenient_plugins()))
    app = create_gateway_app(service=service)
    alice = make_user(store, username="alice")
    bob = make_user(store, username="bob")
    admin = make_user(store, username="admin", admin=True)

    def gateway(user: Any) -> GatewayClient:
        return GatewayClient.over_asgi(app, token=make_access_token(store, user))

    alice_gateway, bob_gateway = gateway(alice), gateway(bob)
    controlled = with_control(
        jammed_link(),
        control_binding("sensing", lenient_sensing(), scope=victims_scope()),
        control_binding("hop", lenient_hop(), scope=victims_scope()),
    )
    try:
        run_plain = alice_gateway.wait_for_job(
            alice_gateway.submit_scenario(
                plain_link("plain-results"), idempotency_key="plain"
            ).job_id
        ).target_ref_id
        run_jammed = alice_gateway.wait_for_job(
            alice_gateway.submit_scenario(jammed_link(), idempotency_key="jammed").job_id
        ).target_ref_id
        run_controlled = alice_gateway.wait_for_job(
            alice_gateway.submit_scenario(controlled, idempotency_key="controlled").job_id
        ).target_ref_id
        run_bob = bob_gateway.wait_for_job(
            bob_gateway.submit_scenario(plain_link("bob-link"), idempotency_key="bob").job_id
        ).target_ref_id
    finally:
        alice_gateway.close()
        bob_gateway.close()

    alice_token = make_access_token(store, alice)
    opened = World(
        store=store,
        service=service,
        app=app,
        as_alice=_client_for(app, alice_token),
        as_bob=_client_for(app, make_access_token(store, bob)),
        as_admin=_client_for(app, make_access_token(store, admin)),
        alice_token=alice_token,
        run_plain=run_plain,
        run_jammed=run_jammed,
        run_controlled=run_controlled,
        run_bob=run_bob,
    )
    yield opened
    for client in (opened.as_alice, opened.as_bob, opened.as_admin):
        client.close()
    service.close()
    store.close()


def _client_for(app: FastAPI, token: str) -> httpx.Client:
    return httpx.Client(
        transport=ASGITransport(app),
        base_url="http://gateway",
        headers={"Authorization": f"Bearer {token}"},
    )


def get_json(client: httpx.Client, path: str, *, expected_status: int = 200) -> Any:
    response = client.get(f"{API}{path}")
    assert response.status_code == expected_status, response.text
    return response.json()


def get_bytes(client: httpx.Client, path: str, *, expected_status: int = 200) -> httpx.Response:
    response = client.get(f"{API}{path}")
    assert response.status_code == expected_status, response.text
    return response


def head(client: httpx.Client, path: str, *, expected_status: int = 200) -> httpx.Response:
    """A ``HEAD`` request for a download: the headers without the file, as the page sends."""
    response = client.head(f"{API}{path}")
    assert response.status_code == expected_status, response.text
    return response


def trace_path(store: SqliteArtifactStore, manifest: RunManifest, category: str) -> Any:
    """The local file of one trace category, verified against the checksum the manifest records."""
    checksum = manifest.artifact_checksums[category]
    return store.verify_file_sha256(trace_uri(category, checksum), checksum)


def stored_packet_records(
    store: SqliteArtifactStore, manifest: RunManifest
) -> tuple[PacketEventRecord, ...]:
    """The packet records the authoritative store holds for ``manifest``, in trace order."""
    return read_packet_trace_parquet(trace_path(store, manifest, PACKET_TRACE_CATEGORY))


def stored_control_entries(
    store: SqliteArtifactStore, manifest: RunManifest
) -> tuple[ControlReplayEntry, ...]:
    """The control replay entries the authoritative store holds for ``manifest``."""
    assert manifest.control_replay_log_uri is not None
    return read_control_replay_parquet(
        store.verify_file_sha256(
            manifest.control_replay_log_uri, manifest.artifact_checksums[CONTROL_LOG_CATEGORY]
        )
    )


def expected_failure_reasons(records: tuple[PacketEventRecord, ...]) -> list[dict[str, Any]]:
    """The failure chart of ``records``: one entry per reason, most frequent first."""
    counts = Counter(record.failure_reason.value for record in records if record.failure_reason)
    return [
        {"reason": reason, "count": count}
        for reason, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    ]


def expected_sinr_series(records: tuple[PacketEventRecord, ...]) -> dict[str, list[list[float]]]:
    """The SINR chart of ``records``: (time, SINR) of every measured hop, in trace order."""
    delivered = [
        [record.sim_time_s, record.effective_sinr_db]
        for record in records
        if record.effective_sinr_db is not None and record.delivered_hop
    ]
    lost = [
        [record.sim_time_s, record.effective_sinr_db]
        for record in records
        if record.effective_sinr_db is not None and not record.delivered_hop
    ]
    return {"delivered": delivered, "lost": lost}


# --------------------------------------------------------------------------
# Packet trace pages
# --------------------------------------------------------------------------


def test_the_packet_trace_of_a_run_is_paged_in_trace_order(world: Any) -> None:
    records = stored_packet_records(world.store, world.store.get_run_manifest(world.run_plain))
    assert len(records) > 0

    page = get_json(world.as_alice, f"/runs/{world.run_plain}/packet-trace?limit=3&offset=0")
    assert page["run_id"] == world.run_plain
    assert (page["total"], page["offset"], page["limit"]) == (len(records), 0, 3)
    assert page["records"] == [record.model_dump(mode="json") for record in records[:3]]

    next_page = get_json(world.as_alice, f"/runs/{world.run_plain}/packet-trace?limit=3&offset=3")
    assert next_page["records"] == [record.model_dump(mode="json") for record in records[3:]]
    beyond = get_json(world.as_alice, f"/runs/{world.run_plain}/packet-trace?limit=3&offset=100")
    assert beyond["records"] == [] and beyond["total"] == len(records)


# --------------------------------------------------------------------------
# Charts
# --------------------------------------------------------------------------


def test_the_charts_report_what_the_trace_holds(world: Any) -> None:
    manifest = world.store.get_run_manifest(world.run_jammed)
    records = stored_packet_records(world.store, manifest)
    # The jammed scenario is what gives the chart failures to show: the store's own trace says so.
    assert any(record.failure_reason is not None for record in records)
    assert any(record.effective_sinr_db is not None for record in records)

    charts = get_json(world.as_alice, f"/runs/{world.run_jammed}/charts")
    assert charts["run_id"] == world.run_jammed
    assert charts["failure_reasons"] == expected_failure_reasons(records)
    assert charts["sinr_over_time"] == expected_sinr_series(records)
    assert charts["sinr_over_time"]["lost"]  # a jammed run loses hops: the chart shows both series


def test_the_charts_of_a_healthy_run_have_no_failures_to_show(world: Any) -> None:
    records = stored_packet_records(world.store, world.store.get_run_manifest(world.run_plain))
    charts = get_json(world.as_alice, f"/runs/{world.run_plain}/charts")
    assert charts["failure_reasons"] == expected_failure_reasons(records)
    assert charts["sinr_over_time"] == expected_sinr_series(records)


# --------------------------------------------------------------------------
# Control decisions
# --------------------------------------------------------------------------


def test_the_control_decisions_show_the_knob_writes_with_their_times(world: Any) -> None:
    manifest = world.store.get_run_manifest(world.run_controlled)
    entries = stored_control_entries(world.store, manifest)
    # The controlled scenario is what gives the page decisions to show: the store's own log says so.
    assert entries and any(action.knob_writes for entry in entries for action in entry.actions)

    page = get_json(
        world.as_alice, f"/runs/{world.run_controlled}/control-decisions?limit=2&offset=0"
    )
    assert page["run_id"] == world.run_controlled
    assert (page["total"], page["offset"]) == (len(entries), 0)
    # The page shows what the policies decided: the knobs they wrote and how the batch went.
    # The blackboard's sensing data is intermediate state, not a decision; it stays in the log.
    expected = [
        {
            field: value
            for field, value in entry.model_dump(mode="json").items()
            if field != "blackboard_writes"
        }
        for entry in entries[:2]
    ]
    assert page["entries"] == expected

    next_page = get_json(
        world.as_alice, f"/runs/{world.run_controlled}/control-decisions?limit=2&offset=2"
    )
    assert next_page["entries"] == [
        {
            field: value
            for field, value in entry.model_dump(mode="json").items()
            if field != "blackboard_writes"
        }
        for entry in entries[2:4]
    ]
    entry = page["entries"][0]
    assert set(entry) == {
        "sim_time_s",
        "stage_name",
        "instance_id",
        "target_ids",
        "actions",
        "fallback_triggered",
        "fallback_reason",
    }


def test_a_run_without_control_decisions_has_no_control_log(world: Any) -> None:
    manifest = world.store.get_run_manifest(world.run_plain)
    assert manifest.control_replay_log_uri is None
    response = world.as_alice.get(f"{API}/runs/{world.run_plain}/control-decisions")
    assert response.status_code == 404
    assert response.json()["error_code"] == "RESOURCE_NOT_FOUND"


# --------------------------------------------------------------------------
# Downloads
# --------------------------------------------------------------------------


def test_each_raw_file_downloads_with_its_checksum_and_a_browser_filename(world: Any) -> None:
    manifest = world.store.get_run_manifest(world.run_plain)

    for category, filename in (
        (PACKET_TRACE_CATEGORY, "packet_trace.parquet"),
        (EVENT_TRACE_CATEGORY, "event_trace.parquet"),
    ):
        response = get_bytes(
            world.as_alice, f"/runs/{world.run_plain}/files/{category.replace('_', '-')}"
        )
        checksum = manifest.artifact_checksums[category]
        expected = trace_path(world.store, manifest, category).read_bytes()
        assert response.content == expected
        assert response.headers["etag"] == f'"{checksum}"'
        assert response.headers["content-type"] == PARQUET_MEDIA_TYPE
        assert f'filename="{world.run_plain}_{filename}"' in response.headers["content-disposition"]

    manifest_response = get_bytes(world.as_alice, f"/runs/{world.run_plain}/files/run-manifest")
    canonical = canonical_json_bytes(manifest)
    assert manifest_response.content == canonical
    assert manifest_response.headers["etag"] == f'"{sha256_bytes(canonical)}"'
    assert manifest_response.headers["content-type"] == "application/json"
    assert RunManifest.model_validate_json(manifest_response.content) == manifest

    control_log = get_bytes(
        world.as_alice, f"/runs/{world.run_plain}/files/control-log", expected_status=404
    )
    assert control_log.json()["error_code"] == "RESOURCE_NOT_FOUND"


def test_the_archive_holds_the_runs_files_under_one_download(world: Any) -> None:
    for run_id, members in (
        (world.run_plain, {"packet_trace.parquet", "event_trace.parquet", "run_manifest.json"}),
        (
            world.run_controlled,
            {
                "packet_trace.parquet",
                "event_trace.parquet",
                "control_log.parquet",
                "run_manifest.json",
            },
        ),
    ):
        manifest = world.store.get_run_manifest(run_id)
        response = get_bytes(world.as_alice, f"/runs/{run_id}/files/archive")
        assert response.headers["content-type"] == "application/zip"
        assert f'filename="{run_id}_results.zip"' in response.headers["content-disposition"]
        archive = zipfile.ZipFile(io.BytesIO(response.content))
        assert set(archive.namelist()) == members
        assert archive.testzip() is None
        for category, member in (
            (PACKET_TRACE_CATEGORY, "packet_trace.parquet"),
            (EVENT_TRACE_CATEGORY, "event_trace.parquet"),
            (CONTROL_LOG_CATEGORY, "control_log.parquet"),
        ):
            if member not in members:
                continue
            assert archive.read(member) == trace_path(world.store, manifest, category).read_bytes()
        assert archive.read("run_manifest.json") == canonical_json_bytes(manifest)


def test_a_download_answers_a_head_request_with_its_checksum_and_no_content(world: Any) -> None:
    """A page asks for a file's checksum before offering the file, with a ``HEAD`` request.

    It is how the console shows the checksum of every download without fetching the files: the
    archive of a large run would otherwise be built and sent only to read its checksum. The
    answer carries the headers of the download — the checksum among them — and nothing else.
    """
    manifest = world.store.get_run_manifest(world.run_plain)
    for artifact, checksum in (
        ("run-manifest", sha256_bytes(canonical_json_bytes(manifest))),
        ("archive", None),  # the archive's checksum is the answer's own: it is not in the manifest
    ):
        response = head(world.as_alice, f"/runs/{world.run_plain}/files/{artifact}")

        assert response.status_code == 200, artifact
        assert response.content == b""
        etag = response.headers["etag"]
        assert etag is not None and len(etag.strip('"')) == 64, artifact
        if checksum is not None:
            assert etag == f'"{checksum}"'
        # The same answer a GET gives about the file, without the file.
        fetched = get_bytes(world.as_alice, f"/runs/{world.run_plain}/files/{artifact}")
        assert response.headers["etag"] == fetched.headers["etag"]
        assert response.headers["content-type"] == fetched.headers["content-type"]


def test_a_head_request_for_another_users_download_is_not_found(world: Any) -> None:
    """``HEAD`` is a request like any other: it does not get past the rule of who may read a run."""
    response = head(
        world.as_bob, f"/runs/{world.run_plain}/files/run-manifest", expected_status=404
    )

    assert response.json()["error_code"] == "RESOURCE_NOT_FOUND"


def test_the_interface_description_has_an_entry_for_a_download_and_no_name_twice(
    world: Any,
) -> None:
    """The ``HEAD`` of a download is the ``GET`` of the same address answered without the file,
    so the interface description names the download once, for the ``GET``.

    A route registered for both methods appeared in the description under each of them with
    one and the same derived name, which the framework reports as a duplicate and which leaves
    a client reading the description with two entries for one operation.
    """
    import warnings

    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        description = world.app.openapi()
    # Only what building the description warned about: the framework's own warnings are
    # UserWarnings raised while the description is made.
    description_warnings = [
        str(warning.message) for warning in caught if warning.category is UserWarning
    ]
    operations = [
        operation
        for methods_of_a_path in description["paths"].values()
        for operation in methods_of_a_path.values()
    ]
    identifiers = [operation["operationId"] for operation in operations]

    assert description_warnings == []
    assert len(identifiers) == len(set(identifiers))
    download = description["paths"]["/api/v1/runs/{run_id}/files/{artifact}"]
    assert [method.upper() for method in download] == ["GET"]


def test_the_control_log_file_downloads_for_a_controlled_run(world: Any) -> None:
    manifest = world.store.get_run_manifest(world.run_controlled)
    response = get_bytes(world.as_alice, f"/runs/{world.run_controlled}/files/control-log")
    checksum = manifest.artifact_checksums[CONTROL_LOG_CATEGORY]
    assert response.content == trace_path(world.store, manifest, CONTROL_LOG_CATEGORY).read_bytes()
    assert response.headers["etag"] == f'"{checksum}"'


def test_a_download_over_a_real_https_server_carries_the_file_and_its_checksum(
    world: Any, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """The console downloads over real HTTPS: the same bytes, the same ETag, on the wire."""
    manifest = world.store.get_run_manifest(world.run_plain)
    tls_dir = tmp_path_factory.mktemp("download-tls")
    with (
        LiveGateway(world.service, tls_dir=tls_dir) as live,
        httpx.Client(
            verify=ssl.create_default_context(cafile=str(live.cert_path)),
            base_url=live.url,
            headers={"Authorization": f"Bearer {world.alice_token}"},
        ) as remote,
    ):
        response = remote.get(f"{API}/runs/{world.run_plain}/files/packet-trace")
    assert response.status_code == 200
    checksum = manifest.artifact_checksums[PACKET_TRACE_CATEGORY]
    assert response.headers["etag"] == f'"{checksum}"'
    assert (
        f'filename="{world.run_plain}_packet_trace.parquet"'
        in response.headers["content-disposition"]
    )
    assert response.content == trace_path(world.store, manifest, PACKET_TRACE_CATEGORY).read_bytes()


# --------------------------------------------------------------------------
# Damage, and the visibility rule
# --------------------------------------------------------------------------


def test_a_damaged_file_is_refused_rather_than_served(world: Any) -> None:
    """A trace whose bytes no longer match the manifest's checksum is a 409, never its content."""
    manifest = world.store.get_run_manifest(world.run_plain)
    path = trace_path(world.store, manifest, PACKET_TRACE_CATEGORY)
    original = path.read_bytes()
    try:
        path.write_bytes(original + b"corrupted")
        for path_suffix in ("files/packet-trace", "packet-trace", "charts"):
            response = world.as_alice.get(f"{API}/runs/{world.run_plain}/{path_suffix}")
            assert response.status_code == 409, response.text
            assert response.json()["error_code"] == "ARTIFACT_INTEGRITY_ERROR"
    finally:
        path.write_bytes(original)


def test_downloads_of_another_users_run_are_not_found(world: Any) -> None:
    for path_suffix in (
        "files/packet-trace",
        "files/run-manifest",
        "files/archive",
        "packet-trace",
        "charts",
    ):
        response = world.as_bob.get(f"{API}/runs/{world.run_plain}/{path_suffix}")
        assert response.status_code == 404, response.text
        assert response.json()["error_code"] == "RESOURCE_NOT_FOUND"
    assert world.as_alice.get(f"{API}/runs/{world.run_bob}/files/archive").status_code == 404
    assert world.as_alice.get(f"{API}/runs/run-nowhere/files/archive").status_code == 404
