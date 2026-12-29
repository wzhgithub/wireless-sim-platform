"""M4-T11 — the measured-data and realtime tools of the MCP server.

:func:`wsim.mcp.tools_data.register_data_tools` registers four tools, each a thin adapter over
what the gateway already does: ``ingest_data_asset`` and ``manage_data_asset`` over the gateway's
asset routes and the platform's own data adapters, and ``manage_realtime_stream`` and
``manage_realtime_poller`` over its realtime routes.

Everything runs for real: one ``GatewayService`` over a temporary ``SqliteArtifactStore``, three
accounts the gateway itself signs in, the platform's own data adapters and ingest, the real
``RealtimeStore`` and ``RealtimeIngestService``, and ``McpServer.handle_message`` for every call.
Nothing stands in for any of them, and the tools are reached only through their public seam: what
``tools/call`` answers. The two realtime tools are held to the gateway's own routes besides: for
one stream and one poller, a call must answer what the application over HTTP answers the same
account.

The exports are small and real: the measured loss trace of a link as CSV, a walk as JSON and as
Parquet, and a vendor radio's telemetry log, each moved by its own test's offset, since the
platform keeps one copy of a file and the same content is one asset. The pollers are saved
disabled, each at the address of a public host: a poller that is enabled is fetched from the
moment it is saved, and a test must send nothing over the network. Their addresses are still
checked in full, since that is done before anything is stored.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import signal
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import FrameType
from typing import Any
from unittest.mock import patch
from uuid import uuid4

import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from wsim.adapters import ADAPTERS_BY_KIND, ingest_asset
from wsim.cli.main import BUILTIN_ADAPTERS
from wsim.contracts import BindingMap, DataAlignmentPolicy, RealtimeStreamConfig
from wsim.gateway import ASGITransport, GatewayService, create_gateway_app
from wsim.mcp import DEFAULT_MAX_RESPONSE_BYTES, McpContext, McpServer
from wsim.mcp.tools_compose import register_compose_tools
from wsim.mcp.tools_data import register_data_tools
from wsim.mcp.tools_m3 import register_m3_tools
from wsim.mcp.tools_scene import register_scene_tools
from wsim.mcp.tools_sim import register_sim_tools
from wsim.scheduler import official_plugins
from wsim.store import SqliteArtifactStore
from wsim.store.identity import UserRecord

NOT_FOUND = "RESOURCE_NOT_FOUND"
NOT_VALID = "SCHEMA_VALIDATION_ERROR"
NOT_SEMANTIC = "SEMANTIC_VALIDATION_ERROR"
FORBIDDEN = "FORBIDDEN"
CONFLICT = "ARTIFACT_INTEGRITY_ERROR"
#: What one call may carry of an export, how many events one push holds and one reading answers,
#: and how long a file name may be. Written here as numbers and not read from the tool, so that a
#: change in one of them is seen before anything else is.
ASSET_LIMIT_BYTES = 4 * 1024 * 1024
PUSH_LIMIT = 500
READ_LIMIT = 500
LONGEST_FILENAME = 128
#: How deep a document may be nested, in objects and arrays one inside the other.
DEEPEST = 64
#: How every account of these tests signs in.
PASSPHRASE = "the-passphrase-of-every-account-of-these-tests"
#: The address of a public host, written as a literal so that no name is ever resolved.
COLLECTOR = "93.184.216.34"
PUBLIC_URL = f"https://{COLLECTOR}/realtime/events"

#: The Binding Maps of the exports, and what each raw id is translated to.
LOSS_BINDING: dict[str, Any] = {
    "raw_to_node_id": {"node-a": "a", "node-b": "b"},
    "raw_to_interface_id": {"port-0": "rf0", "port-1": "rf0"},
}
RF_BINDING: dict[str, Any] = {"raw_to_node_id": {"node-a": "a", "node-b": "b"}}
WALK_BINDING: dict[str, Any] = {
    "raw_to_node_id": {"phone-1": "ue-1", "phone-2": "ue-2", "phone-3": "ue-3", "phone-4": "ue-4"}
}
VENDOR_BINDING: dict[str, Any] = {
    "raw_to_node_id": {"BS-1": "g1", "MS-7": "ue-1"},
    "raw_to_interface_id": {"0": "rf0", "2": "rf0"},
}
#: How the lab names the things it reports on, and the canonical nodes they are.
LAB_BINDING: dict[str, Any] = {"raw_to_node_id": {"dog-01": "node-dog-01", "rru-1": "node-rru-01"}}


# --------------------------------------------------------------------------
# What the tests run on
# --------------------------------------------------------------------------


def salt(tag: str) -> float:
    """A small offset of the test's own, to tell its export from every other test's.

    The platform keeps one copy of a file, so the same content is one asset whoever sends it and
    under whatever name: a second test that sent the same measurements would be refused as
    sending an asset that already exists. Every reading below is moved by its test's own offset.
    """
    return int(tag[:4], 16) / 1000.0


def loss_csv(tag: str) -> str:
    """The measured loss of one link, as the field tool wrote it: no reference signal power."""
    loss, later = 90.0 + salt(tag), 91.0 + salt(tag)
    return (
        "timestamp,src_node_id,dst_node_id,src_interface_id,dst_interface_id,path_loss_db\n"
        f"0.0,node-a,node-b,port-0,port-1,{loss:.3f}\n"
        f"0.1,node-a,node-b,port-0,port-1,{later:.3f}\n"
    )


def rf_csv(tag: str) -> str:
    """The same link, measured throughout: a reference signal power and a noise floor."""
    power, floor = -71.3 - salt(tag), -101.2 - salt(tag)
    return (
        "timestamp,src_node_id,dst_node_id,ref_signal_power_dbm,noise_plus_interference_dbm\n"
        f"0.0,node-a,node-b,{power:.3f},{floor:.3f}\n"
        f"0.1,node-a,node-b,{power - 0.7:.3f},{floor + 0.1:.3f}\n"
    )


def vendor_csv(tag: str) -> str:
    """A vendor radio's telemetry log, which the example plugin's data adapter reads."""
    power, floor = -71.3 - salt(tag), -101.2 - salt(tag)
    return (
        "time_ms,radio_a,radio_b,port_a,port_b,rssi_dbm,noise_dbm,snr_db\n"
        f"0,BS-1,MS-7,0,2,{power:.3f},{floor:.3f},{power - floor:.3f}\n"
        f"250,BS-1,MS-7,0,2,{power - 0.7:.3f},{floor + 0.1:.3f},{power - floor - 0.8:.3f}\n"
    )


def walk_records(tag: str) -> list[dict[str, Any]]:
    """Where two phones walked, one reading every half second."""
    return [
        {"timestamp": 0.0, "node_id": "phone-1", "x_m": 1.0, "y_m": 2.0, "z_m": 1.5},
        {
            "timestamp": 0.5,
            "node_id": "phone-1",
            "x_m": 2.0 + salt(tag),
            "y_m": 2.0,
            "z_m": 1.5,
            "yaw_deg": 10.0,
        },
        {"timestamp": 0.5, "node_id": "phone-2", "x_m": 3.0, "y_m": 4.0, "z_m": 1.5},
    ]


def walk_parquet(tag: str) -> bytes:
    """A walk of three phones, as a Parquet file: an export that is not text."""
    rows = [
        {
            "timestamp": step * 0.25,
            "node_id": f"phone-{phone}",
            "x_m": 1.0 + salt(tag),
            "y_m": 2.0,
            "z_m": 1.5,
        }
        for step in range(3)
        for phone in (2, 3, 4)
    ]
    written = io.BytesIO()
    pq.write_table(pa.Table.from_pylist(rows), written)
    return written.getvalue()


def stamp(offset: timedelta = timedelta()) -> str:
    """An instant ``offset`` from now, as the IDL writes it: to the millisecond, in UTC."""
    return (datetime.now(UTC) + offset).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def event(number: int, **changes: Any) -> dict[str, Any]:
    """A kinematics event of ``dog-01``, changed by ``changes``."""
    return {
        "event_id": f"evt-{number:06d}",
        "seq": number,
        "timestamp_utc": stamp(),
        "object_id": "dog-01",
        "event_type": "kinematics",
        "payload": {"position_m": [8.25, 3.4, 0.5]},
        **changes,
    }


def stream_config(stream_id: str, **changes: Any) -> dict[str, Any]:
    """The configuration of a stream of the lab, changed by ``changes``."""
    return {"stream_id": stream_id, "name": "The laboratory", "binding_map": LAB_BINDING, **changes}


def poller_config(poller_id: str, stream_id: str, **changes: Any) -> dict[str, Any]:
    """A poller at the public collector, disabled so that nothing is ever fetched from it."""
    return {
        "poller_id": poller_id,
        "stream_id": stream_id,
        "url": PUBLIC_URL,
        "poll_interval_ms": 1000.0,
        "timeout_ms": 2000,
        "enabled": False,
        **changes,
    }


@dataclass(frozen=True)
class Rig:
    """One gateway, the server whose tools are under test, and three accounts of that gateway."""

    service: GatewayService
    server: McpServer
    owner: UserRecord
    other: UserRecord
    admin: UserRecord

    def context(self, actor: UserRecord) -> McpContext:
        return McpContext(service=self.service, actor=actor)


@pytest.fixture(scope="module")
def rig(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Rig]:
    """A real gateway over a temporary store, and the server a transport builds once it wires the
    data tools in: the scene tools, the simulation tools, the real-scene tools, the composition
    tool and the four under test."""
    with SqliteArtifactStore(tmp_path_factory.mktemp("mcp-data") / "store") as store:
        service = GatewayService(store)
        try:
            server = McpServer()
            for register in (
                register_scene_tools,
                register_sim_tools,
                register_m3_tools,
                register_compose_tools,
                register_data_tools,
            ):
                register(server)
            admin = service.bootstrap_administrator("admin", PASSPHRASE)
            service.create_user(admin, "owner", PASSPHRASE, is_admin=False)
            service.create_user(admin, "other", PASSPHRASE, is_admin=False)
            signed_in = []
            for username in ("admin", "owner", "other"):
                session = service.sign_in(username, PASSPHRASE)
                actor = service.authenticate(session_id=session.session_id)
                assert actor is not None and actor.username == username
                signed_in.append(actor)
            yield Rig(service, server, signed_in[1], signed_in[2], signed_in[0])
        finally:
            service.close()


@pytest.fixture
def tag() -> str:
    """A short name of this test's own, so no two tests register one asset, stream or poller."""
    return uuid4().hex[:10]


@contextmanager
def staged_directories() -> Iterator[list[str]]:
    """While the block runs, every directory the platform stages an export in is noted."""
    made: list[str] = []
    real = tempfile.TemporaryDirectory

    def noting(*args: Any, **kwargs: Any) -> tempfile.TemporaryDirectory[str]:
        directory = real(*args, **kwargs)
        made.append(directory.name)
        return directory

    with patch.object(tempfile, "TemporaryDirectory", noting):
        yield made


# --------------------------------------------------------------------------
# Calling the tools
# --------------------------------------------------------------------------


def _call(rig: Rig, actor: UserRecord, tool: str, **arguments: Any) -> dict[str, Any]:
    """What ``tools/call`` answers ``actor``; a call the server itself refuses fails the test.

    The answer carries its payload twice, as text for a model and as data for a client, and the
    two must say the same thing.
    """
    message: dict[str, Any] = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": tool, "arguments": arguments},
    }
    answer = rig.server.handle_message(rig.context(actor), message)
    assert answer is not None and "result" in answer, answer
    result: dict[str, Any] = answer["result"]
    payload: dict[str, Any] = result["structuredContent"]
    text: str = result["content"][0]["text"]
    assert json.loads(text) == payload
    assert len(text.encode("utf-8")) <= DEFAULT_MAX_RESPONSE_BYTES
    return result


def _answer(rig: Rig, actor: UserRecord, tool: str, **arguments: Any) -> dict[str, Any]:
    """The payload of a call that succeeded."""
    result = _call(rig, actor, tool, **arguments)
    assert result["isError"] is False, result
    payload: dict[str, Any] = result["structuredContent"]
    return payload


def _refusal(
    rig: Rig, actor: UserRecord, tool: str, code: str, status: int, **arguments: Any
) -> dict[str, Any]:
    """The envelope of a call that was refused with ``code``, at the status its code stands for."""
    result = _call(rig, actor, tool, **arguments)
    assert result["isError"] is True, result
    payload: dict[str, Any] = result["structuredContent"]
    assert payload["error_code"] == code, payload
    assert payload["http_status"] == status, payload
    assert payload["message"] and payload["hint"]
    return payload


def _schema_error(
    rig: Rig, actor: UserRecord, tool: str, argument: str, reason: str, **arguments: Any
) -> dict[str, Any]:
    """The envelope of a call refused as the fault of the argument ``argument``, for ``reason``."""
    refused = _refusal(rig, actor, tool, NOT_VALID, 400, **arguments)
    assert refused["details"]["argument"] == argument, refused
    assert refused["details"]["reason"] == reason, refused
    return refused


def _listed(server: McpServer) -> dict[str, dict[str, Any]]:
    """The tools of ``server`` as ``tools/list`` answers them, by name."""
    return {tool["name"]: tool for tool in server.list_tools()}


def _asset_ids(rig: Rig, actor: UserRecord) -> set[tuple[str, str]]:
    """The versions of the assets ``actor`` lists, read through the tool that lists them."""
    listed = _answer(rig, actor, "manage_data_asset", action="list")
    return {(item["asset_id"], item["version"]) for item in listed["assets"]}


def _stream_ids(rig: Rig, actor: UserRecord) -> set[str]:
    """The streams ``actor`` lists, read through the tool that lists them."""
    listed = _answer(rig, actor, "manage_realtime_stream", action="list")
    return {item["config"]["stream_id"] for item in listed["streams"]}


def _poller_ids(rig: Rig) -> set[str]:
    """The pollers the gateway holds, read through the tool that lists them."""
    listed = _answer(rig, rig.admin, "manage_realtime_poller", action="list")
    return {item["poller_id"] for item in listed["pollers"]}


# --------------------------------------------------------------------------
# What is registered, and what its schema says
# --------------------------------------------------------------------------

#: The four tools, as ``tools/list`` names them: by name.
TOOLS = [
    "ingest_data_asset",
    "manage_data_asset",
    "manage_realtime_poller",
    "manage_realtime_stream",
]
#: The names of the data adapters the gateway's asset routes accept, each once and in the order
#: their own refusal lists them.
ADAPTERS = list(
    dict.fromkeys(
        (
            *BUILTIN_ADAPTERS,
            *sorted(kind.value for kind in ADAPTERS_BY_KIND),
            *sorted(official_plugins().data_adapters),
        )
    )
)


def test_the_four_tools_are_registered_under_their_names_on_every_server() -> None:
    first, second = McpServer(), McpServer()
    register_data_tools(first)
    register_data_tools(second)

    assert [tool["name"] for tool in first.list_tools()] == TOOLS
    assert second.list_tools() == first.list_tools()
    for tool in first.list_tools():
        assert tool["description"].strip(), tool["name"]


def test_the_tools_sit_beside_the_tools_a_transport_registers_without_a_name_clash(
    rig: Rig,
) -> None:
    """A transport builds one server for every tool module: the names do not meet, and the
    server still lists them all by name."""
    names = [tool["name"] for tool in rig.server.list_tools()]

    assert names == sorted(names)
    for name in TOOLS:
        assert names.count(name) == 1
    assert {"open_in_viewport", "list_scenes", "compose_scenario", "map_walk_csv"} <= set(names)


def test_the_ingest_schema_names_the_adapters_the_gateway_accepts_and_nothing_but_them() -> None:
    """An adapter is named by exactly the names the gateway's upload names one by, read from the
    registries that route reads when a server is built; a client that checks its call against the
    schema sends nothing the tool would refuse."""
    server = McpServer()
    register_data_tools(server)
    schema = _listed(server)["ingest_data_asset"]["inputSchema"]

    assert ADAPTERS == [
        "trajectory_attitude",
        "link_loss_or_snr",
        "interference_psd",
        "per_bler_table",
        "ephemeris",
        "archive_curve",
        "plugins_examples.vendor_telemetry",
    ]
    assert schema["properties"]["adapter"]["enum"] == ADAPTERS


def test_the_ingest_schema_declares_the_export_two_ways_and_what_registers_it() -> None:
    server = McpServer()
    register_data_tools(server)
    schema = _listed(server)["ingest_data_asset"]["inputSchema"]
    properties = schema["properties"]

    assert schema["type"] == "object"
    assert list(properties) == [
        "adapter",
        "asset_id",
        "version",
        "content",
        "content_base64",
        "filename",
        "binding_map",
        "alignment_policy",
    ]
    assert schema["required"] == ["adapter", "asset_id", "version", "binding_map"]
    for name, property_schema in properties.items():
        assert property_schema["description"].strip(), name
    # The export is sent one way or the other, so neither way is required on its own.
    assert "content" not in schema["required"] and "content_base64" not in schema["required"]
    assert {properties[name]["type"] for name in ("content", "content_base64")} == {"string"}
    filename = properties["filename"]
    assert {key: filename[key] for key in ("type", "maxLength", "default")} == {
        "type": "string",
        "maxLength": LONGEST_FILENAME,
        "default": "raw.csv",
    }
    # A contract is advertised by the contract's own schema, and what it defines stands at the
    # root of the tool's schema, where JSON Schema resolves it.
    assert sorted(properties["binding_map"]["properties"]) == [
        "raw_time_origin_iso",
        "raw_to_interface_id",
        "raw_to_node_id",
    ]
    assert sorted(properties["alignment_policy"]["properties"]) == [
        "epoch_offset_s",
        "gap_policy",
        "out_of_range_policy",
        "resample",
    ]
    assert "$defs" not in properties["alignment_policy"]
    assert set(schema["$defs"]) == {"GapPolicy", "OutOfRangePolicy", "ResampleRule"}
    # The tool registers an asset, so it does not say that it only reads.
    assert "annotations" not in _listed(server)["ingest_data_asset"]


def test_the_action_schemas_say_what_each_action_is_and_how_large_an_argument_may_be() -> None:
    server = McpServer()
    register_data_tools(server)
    listed = _listed(server)
    assets = listed["manage_data_asset"]["inputSchema"]
    streams = listed["manage_realtime_stream"]["inputSchema"]
    pollers = listed["manage_realtime_poller"]["inputSchema"]

    assert list(assets["properties"]) == ["action", "asset_id", "version"]
    assert assets["properties"]["action"]["enum"] == ["list", "meta"]
    assert streams["properties"]["action"]["enum"] == [
        "list",
        "save",
        "get",
        "push_events",
        "snapshot",
        "events",
        "rejections",
    ]
    assert list(streams["properties"]) == ["action", "stream_id", "config", "events", "limit"]
    assert pollers["properties"]["action"]["enum"] == ["list", "save", "delete"]
    assert list(pollers["properties"]) == ["action", "config", "poller_id"]
    for schema in (assets, streams, pollers):
        assert schema["type"] == "object" and schema["required"] == ["action"]
        for name, property_schema in schema["properties"].items():
            assert property_schema["description"].strip(), (name, property_schema)
        assert "\n- list:" in schema["properties"]["action"]["description"]
    events = streams["properties"]["events"]
    assert events["type"] == "array" and events["maxItems"] == PUSH_LIMIT
    assert events["items"]["required"] == [
        "event_id",
        "seq",
        "timestamp_utc",
        "object_id",
        "event_type",
    ]
    limit = streams["properties"]["limit"]
    assert {key: limit[key] for key in ("type", "minimum", "maximum", "default")} == {
        "type": "integer",
        "minimum": 1,
        "maximum": READ_LIMIT,
        "default": 100,
    }
    assert set(streams["$defs"]) == {"BindingMap", "RealtimeEventType", "RealtimeSourceKind"}
    assert sorted(pollers["properties"]["config"]["properties"]) == [
        "enabled",
        "headers",
        "poll_interval_ms",
        "poller_id",
        "stream_id",
        "timeout_ms",
        "url",
    ]
    # Only the asset tool changes nothing; the others store, push or remove.
    assert listed["manage_data_asset"]["annotations"] == {"readOnlyHint": True}
    for name in ("ingest_data_asset", "manage_realtime_stream", "manage_realtime_poller"):
        assert "annotations" not in listed[name], name
    # What only an Administrator may do says so, and so does the schema of the poller's headers.
    assert "Administrator" in listed["manage_realtime_poller"]["description"]
    assert "never says what they hold" in listed["manage_realtime_poller"]["description"]
    assert "never a path" in listed["ingest_data_asset"]["description"]


# --------------------------------------------------------------------------
# Ingesting an export, and staging it for the length of the call alone
# --------------------------------------------------------------------------


def ingested_by_the_platform(
    adapter: str,
    export: bytes,
    suffix: str,
    binding: dict[str, Any],
    policy: DataAlignmentPolicy | None = None,
) -> str:
    """The digest of ``export`` once the platform's own ingest has registered it in a store of its
    own: what ``wsim ingest`` answers for the very same bytes and the same policy."""
    with (
        tempfile.TemporaryDirectory() as own,
        SqliteArtifactStore(os.path.join(own, "platform")) as store,
        tempfile.TemporaryDirectory() as staging,
    ):
        raw = os.path.join(staging, f"raw{suffix}")
        with open(raw, "wb") as written:
            written.write(export)
        asset = ingest_asset(
            BUILTIN_ADAPTERS[adapter](),
            raw,
            "by-the-platform",
            "1.0.0",
            BindingMap.model_validate(binding),
            policy if policy is not None else DataAlignmentPolicy(),
            store,
        )
    return asset.sha256


def test_a_link_trace_sent_as_text_is_ingested_exactly_as_the_platform_would_ingest_it(
    rig: Rig, tag: str, tmp_path: Any
) -> None:
    """The export arrives as an argument of the call and as no path, is staged for the call alone,
    and the asset is the one the same bytes make by the platform's own ingest: one digest, the
    owner is the caller, and the caller finds it again by the tool that lists assets."""
    asset_id = f"{tag}-loss"
    with staged_directories() as staged:
        answer = _answer(
            rig,
            rig.owner,
            "ingest_data_asset",
            adapter="link_loss_or_snr",
            asset_id=asset_id,
            version="1.0.0",
            content=loss_csv(tag),
            filename="trace.csv",
            binding_map=LOSS_BINDING,
        )

    assert answer == {
        "asset_id": asset_id,
        "version": "1.0.0",
        "kind": "link_loss_or_snr",
        "sha256": ingested_by_the_platform(
            "link_loss_or_snr", loss_csv(tag).encode("utf-8"), ".csv", LOSS_BINDING
        ),
        "owner_user_id": rig.owner.user_id,
        "created_at": answer["created_at"],
        "has_reference_signal_power_s": False,
        "has_noise_plus_interference": False,
        "has_full_psd": False,
        "usable_as_measured_sinr_trace": False,
    }
    assert datetime.fromisoformat(answer["created_at"]).tzinfo is not None
    assert (asset_id, "1.0.0") in _asset_ids(rig, rig.owner)
    # Every directory the call staged the export in is gone once it has answered.
    assert staged and not any(os.path.exists(name) for name in staged)


def test_a_parquet_export_sent_as_base64_is_ingested_from_its_bytes(rig: Rig, tag: str) -> None:
    """An export that is not text arrives as Base64, and its file name says which format it is
    in: the adapters tell CSV, JSON and Parquet apart by the suffix of the file they read."""
    asset_id = f"{tag}-parquet"
    before = _asset_ids(rig, rig.owner)

    answer = _answer(
        rig,
        rig.owner,
        "ingest_data_asset",
        adapter="trajectory_attitude",
        asset_id=asset_id,
        version="2.1.0",
        content_base64=base64.b64encode(walk_parquet(tag)).decode("ascii"),
        filename="walk.parquet",
        binding_map=WALK_BINDING,
    )

    assert (answer["asset_id"], answer["version"], answer["kind"]) == (
        asset_id,
        "2.1.0",
        "trajectory_attitude",
    )
    assert _asset_ids(rig, rig.owner) - before == {(asset_id, "2.1.0")}


def test_the_same_export_sent_as_text_and_as_base64_is_the_same_asset(rig: Rig, tag: str) -> None:
    """The two ways of sending an export carry the same bytes, and the same bytes make one asset:
    registered again by whoever owns it, it is left as it is and answered as it was."""
    asset_id = f"{tag}-walk"
    document = json.dumps(walk_records(tag))

    as_text = _answer(
        rig,
        rig.owner,
        "ingest_data_asset",
        adapter="trajectory_attitude",
        asset_id=asset_id,
        version="1.0.0",
        content=document,
        filename="walk.json",
        binding_map=WALK_BINDING,
    )
    as_base64 = _answer(
        rig,
        rig.owner,
        "ingest_data_asset",
        adapter="trajectory_attitude",
        asset_id=asset_id,
        version="1.0.0",
        content_base64=base64.b64encode(document.encode("utf-8")).decode("ascii"),
        filename="walk.json",
        binding_map=WALK_BINDING,
    )

    assert as_text["kind"] == "trajectory_attitude"
    assert as_base64 == as_text
    assert {key for key in as_text if key.startswith("has_")} == {
        "has_full_psd",
        "has_noise_plus_interference",
        "has_reference_signal_power_s",
    }


def test_base64_may_be_wrapped_in_lines_as_a_tool_that_writes_a_file_wraps_it(
    rig: Rig, tag: str
) -> None:
    """The Base64 of an export as the ``base64`` command of a Linux system writes it: a line
    break every 76 characters. Line breaks and spaces hold nothing, and change nothing."""
    encoded = base64.b64encode(walk_parquet(tag)).decode("ascii")
    wrapped = "\n".join(encoded[step : step + 76] for step in range(0, len(encoded), 76))
    assert "\n" in wrapped
    asset_id = f"{tag}-wrapped"

    answer = _answer(
        rig,
        rig.owner,
        "ingest_data_asset",
        adapter="trajectory_attitude",
        asset_id=asset_id,
        version="1.0.0",
        content_base64=wrapped,
        filename="walk.parquet",
        binding_map=WALK_BINDING,
    )

    assert answer["asset_id"] == asset_id
    assert answer["kind"] == "trajectory_attitude"


def test_an_export_left_without_a_file_name_is_read_as_csv(rig: Rig, tag: str) -> None:
    """Where no file name is given the export is ``raw.csv``, and so CSV: a Parquet export has
    to name its file, as its format is told by the suffix."""
    unwrapped = _answer(
        rig,
        rig.owner,
        "ingest_data_asset",
        adapter="link_loss_or_snr",
        asset_id=f"{tag}-unnamed",
        version="1.0.0",
        content=rf_csv(tag),
        binding_map=RF_BINDING,
    )
    nameless_parquet = _refusal(
        rig,
        rig.owner,
        "ingest_data_asset",
        NOT_VALID,
        400,
        adapter="trajectory_attitude",
        asset_id=f"{tag}-nameless",
        version="1.0.0",
        content_base64=base64.b64encode(walk_parquet(tag)).decode("ascii"),
        binding_map=WALK_BINDING,
    )

    assert unwrapped["kind"] == "link_loss_or_snr"
    assert "raw.csv" in json.dumps(nameless_parquet)


def test_an_export_measured_throughout_is_usable_as_a_measured_sinr_trace(
    rig: Rig, tag: str
) -> None:
    """The flags are read off the data and not off the column names, by the gateway's own rule: a
    reference signal power throughout and a noise floor throughout are what lets a
    ``MEASURED_SINR_TRACE`` Radio Interface add a delta PSD over a measured trace."""
    measured = _answer(
        rig,
        rig.owner,
        "ingest_data_asset",
        adapter="link_loss_or_snr",
        asset_id=f"{tag}-measured",
        version="1.0.0",
        content=rf_csv(tag),
        binding_map=RF_BINDING,
    )
    loss_only = _answer(
        rig,
        rig.owner,
        "ingest_data_asset",
        adapter="link_loss_or_snr",
        asset_id=f"{tag}-loss-only",
        version="1.0.0",
        content=loss_csv(tag),
        binding_map=LOSS_BINDING,
    )

    assert measured["has_reference_signal_power_s"] is True
    assert measured["has_noise_plus_interference"] is True
    assert measured["has_full_psd"] is False
    assert measured["usable_as_measured_sinr_trace"] is True
    assert loss_only["usable_as_measured_sinr_trace"] is False


def test_an_export_is_ingested_by_a_plugin_data_adapter_under_its_plugin_id(
    rig: Rig, tag: str
) -> None:
    """A data adapter of an official plugin is named by its plugin id, as the gateway's upload
    names it, and makes the same kind of asset the platform's own adapter would."""
    answer = _answer(
        rig,
        rig.owner,
        "ingest_data_asset",
        adapter="plugins_examples.vendor_telemetry",
        asset_id=f"{tag}-vendor",
        version="1.0.0",
        content=vendor_csv(tag),
        binding_map=VENDOR_BINDING,
    )

    assert answer["kind"] == "link_loss_or_snr"
    assert answer["usable_as_measured_sinr_trace"] is True


def test_an_export_the_adapter_cannot_read_is_refused_and_stages_nothing_after_the_call(
    rig: Rig, tag: str
) -> None:
    """A directory the call made to stage the export in is gone whether the call succeeds or
    fails, and nothing reaches the store on a failure."""
    before = _asset_ids(rig, rig.owner)
    with staged_directories() as staged:
        refused = _refusal(
            rig,
            rig.owner,
            "ingest_data_asset",
            NOT_VALID,
            400,
            adapter="link_loss_or_snr",
            asset_id=f"{tag}-unreadable",
            version="1.0.0",
            content="timestamp,src_node_id,dst_node_id\n0.0,node-a,node-b\n",
            binding_map=LOSS_BINDING,
        )

    assert refused["details"]["reason"] == "no_measurement_columns"
    assert _asset_ids(rig, rig.owner) == before
    assert staged and not any(os.path.exists(name) for name in staged)


def test_a_refusal_of_the_adapter_names_the_export_by_its_file_name_and_no_directory(
    rig: Rig, tag: str
) -> None:
    """The adapter refuses an export by naming the file it read. Over this tool that file is
    staged in a directory of the host, so the refusal names the export by the file name the
    caller gave: no directory of the host is said, in the message or in the details."""
    with staged_directories() as staged:
        refused = _call(
            rig,
            rig.owner,
            "ingest_data_asset",
            adapter="link_loss_or_snr",
            asset_id=f"{tag}-garbage",
            version="1.0.0",
            content="this is no CSV of a link trace\n",
            filename="probe-walk.csv",
            binding_map=LOSS_BINDING,
        )

    said = json.dumps(refused)
    assert refused["isError"] is True
    assert "probe-walk.csv" in refused["structuredContent"]["message"]
    assert refused["structuredContent"]["details"]["uri"] == "probe-walk.csv"
    assert staged
    for directory in staged:
        assert directory not in said
        assert os.path.dirname(directory) not in said


def test_content_is_the_export_itself_and_never_a_path_to_one(rig: Rig, tag: str) -> None:
    """Nothing is read from the host. A path sent as content is text to ingest, and text of that
    shape is no export; sent as an argument of another name it is no argument of this tool at
    all, and the export is still missing."""
    before = _asset_ids(rig, rig.owner)

    as_text = _refusal(
        rig,
        rig.owner,
        "ingest_data_asset",
        NOT_VALID,
        400,
        adapter="link_loss_or_snr",
        asset_id=f"{tag}-hosts",
        version="1.0.0",
        content="/etc/hosts",
        binding_map=LOSS_BINDING,
    )
    _schema_error(
        rig,
        rig.owner,
        "ingest_data_asset",
        "content",
        "missing_argument",
        adapter="link_loss_or_snr",
        asset_id=f"{tag}-by-path",
        version="1.0.0",
        path="/etc/hosts",
        file_path="/etc/hosts",
        raw_uri="file:///etc/hosts",
        binding_map=LOSS_BINDING,
    )

    # The text of a path is no CSV the adapter can read: it is refused as any other text is,
    # by the name the caller did not give the file, and the file itself is never opened.
    assert as_text["details"] == {"uri": "raw.csv", "format": ".csv"}
    assert "could not be parsed" in as_text["message"]
    assert _asset_ids(rig, rig.owner) == before


def test_an_export_of_no_known_format_is_refused_by_its_file_name(rig: Rig, tag: str) -> None:
    """The adapters read CSV, JSON and Parquet, which they tell apart by the suffix of the file:
    an export named otherwise is refused (400) and nothing is registered."""
    before = _asset_ids(rig, rig.owner)

    refused = _refusal(
        rig,
        rig.owner,
        "ingest_data_asset",
        NOT_VALID,
        400,
        adapter="link_loss_or_snr",
        asset_id=f"{tag}-notes",
        version="1.0.0",
        content=loss_csv(tag),
        filename="notes.txt",
        binding_map=LOSS_BINDING,
    )

    assert refused["details"]["found_format"] == ".txt"
    assert refused["details"]["supported"] == [".csv", ".json", ".parquet"]
    assert _asset_ids(rig, rig.owner) == before


def test_an_export_whose_raw_ids_its_binding_map_leaves_out_is_refused_as_the_platform_refuses_it(
    rig: Rig, tag: str
) -> None:
    """A Binding Map that names any object names them all: an id the export gives that the map
    leaves out is the platform's own refusal (422), passed on with its status and its details."""
    before = _asset_ids(rig, rig.owner)

    refused = _refusal(
        rig,
        rig.owner,
        "ingest_data_asset",
        NOT_SEMANTIC,
        422,
        adapter="link_loss_or_snr",
        asset_id=f"{tag}-unmapped",
        version="1.0.0",
        content=loss_csv(tag),
        binding_map={
            "raw_to_node_id": {"node-a": "a", "node-b": "b"},
            "raw_to_interface_id": {"port-0": "rf0"},
        },
    )

    assert refused["details"]["raw_id"] == "port-1"
    assert "argument" not in refused["details"]  # the platform's own refusal, as it was raised
    assert _asset_ids(rig, rig.owner) == before


def test_the_same_content_under_another_users_name_is_refused_without_naming_the_first_asset(
    rig: Rig, tag: str
) -> None:
    """The platform keeps one copy of a file, so the same bytes are one asset whoever sends them.
    A second user who sends those bytes under an id of their own learns of the collision (409) and
    nothing about the asset that already holds them."""
    _answer(
        rig,
        rig.owner,
        "ingest_data_asset",
        adapter="link_loss_or_snr",
        asset_id=f"{tag}-first-users",
        version="1.0.0",
        content=rf_csv(tag),
        binding_map=RF_BINDING,
    )
    theirs = _asset_ids(rig, rig.other)

    refused = _refusal(
        rig,
        rig.other,
        "ingest_data_asset",
        CONFLICT,
        409,
        adapter="link_loss_or_snr",
        asset_id=f"{tag}-second-users",
        version="1.0.0",
        content=rf_csv(tag),
        binding_map=RF_BINDING,
    )

    assert refused["details"]["reason"] == "duplicate_content"
    assert refused["details"]["asset_id"] == f"{tag}-second-users"
    assert f"{tag}-first-users" not in json.dumps(refused)
    assert rig.owner.username not in json.dumps(refused)
    assert _asset_ids(rig, rig.other) == theirs


def test_an_alignment_policy_is_kept_as_sent_and_one_left_out_is_the_default(
    rig: Rig, tag: str
) -> None:
    """The policy moves the times of the export on the simulation clock; the platform's own
    ingest, given the same policy, makes the same asset, and the default policy moves them by
    nothing."""
    document = json.dumps(walk_records(tag))
    policy = {"epoch_offset_s": 12.5}

    aligned = _answer(
        rig,
        rig.owner,
        "ingest_data_asset",
        adapter="trajectory_attitude",
        asset_id=f"{tag}-aligned",
        version="1.0.0",
        content=document,
        filename="walk.json",
        binding_map=WALK_BINDING,
        alignment_policy=policy,
    )
    default = _answer(
        rig,
        rig.owner,
        "ingest_data_asset",
        adapter="trajectory_attitude",
        asset_id=f"{tag}-default",
        version="1.0.0",
        content=document,
        filename="walk.json",
        binding_map=WALK_BINDING,
        alignment_policy=None,
    )

    assert aligned["sha256"] == ingested_by_the_platform(
        "trajectory_attitude",
        document.encode("utf-8"),
        ".json",
        WALK_BINDING,
        DataAlignmentPolicy(epoch_offset_s=12.5),
    )
    assert default["sha256"] == ingested_by_the_platform(
        "trajectory_attitude", document.encode("utf-8"), ".json", WALK_BINDING
    )
    assert aligned["sha256"] != default["sha256"]
    assert policy == {"epoch_offset_s": 12.5}  # the caller's document is left as it was


def test_an_export_at_the_limit_is_taken_and_one_past_it_is_refused_before_it_is_read(
    rig: Rig, tag: str
) -> None:
    """The bound is measured in bytes once decoded, and not counted in characters: a character of
    another script takes more than one byte. An export at the bound is the adapter's to read; one
    past it is refused before anything is staged, and the refusal says only how large it may be."""
    before = _asset_ids(rig, rig.owner)
    at_limit = "x" * ASSET_LIMIT_BYTES
    past_limit = "x" * (ASSET_LIMIT_BYTES + 1)

    taken = _refusal(  # at the bound of its size, and so the adapter's to read and refuse
        rig,
        rig.owner,
        "ingest_data_asset",
        NOT_VALID,
        400,
        adapter="link_loss_or_snr",
        asset_id=f"{tag}-at-limit",
        version="1.0.0",
        content=at_limit,
        binding_map=LOSS_BINDING,
    )
    as_text = _schema_error(
        rig,
        rig.owner,
        "ingest_data_asset",
        "content",
        "asset_too_large",
        adapter="link_loss_or_snr",
        asset_id=f"{tag}-past-limit",
        version="1.0.0",
        content=past_limit,
        binding_map=LOSS_BINDING,
    )
    # Fewer characters than the bound, and more bytes: three of UTF-8 for every one of them.
    other_script = _schema_error(
        rig,
        rig.owner,
        "ingest_data_asset",
        "content",
        "asset_too_large",
        adapter="link_loss_or_snr",
        asset_id=f"{tag}-other-script",
        version="1.0.0",
        content="终" * (ASSET_LIMIT_BYTES // 3 + 1),
        binding_map=LOSS_BINDING,
    )

    assert taken["details"]["format"] == ".csv"  # the adapter's own refusal, and not the bound's
    assert "limit_bytes" not in taken["details"]
    for refused in (as_text, other_script):
        assert refused["details"]["limit_bytes"] == ASSET_LIMIT_BYTES
        assert "xxxx" not in json.dumps(refused)  # the export is never repeated back
    assert _asset_ids(rig, rig.owner) == before


def test_base64_at_the_limit_is_decoded_and_one_past_it_is_refused_before_it_is_decoded(
    rig: Rig, tag: str
) -> None:
    before = _asset_ids(rig, rig.owner)

    taken = _refusal(
        rig,
        rig.owner,
        "ingest_data_asset",
        NOT_VALID,
        400,
        adapter="link_loss_or_snr",
        asset_id=f"{tag}-at-limit",
        version="1.0.0",
        content_base64=base64.b64encode(b"x" * ASSET_LIMIT_BYTES).decode("ascii"),
        binding_map=LOSS_BINDING,
    )
    past = _schema_error(
        rig,
        rig.owner,
        "ingest_data_asset",
        "content_base64",
        "asset_too_large",
        adapter="link_loss_or_snr",
        asset_id=f"{tag}-past-limit",
        version="1.0.0",
        content_base64=base64.b64encode(b"x" * (ASSET_LIMIT_BYTES + 1)).decode("ascii"),
        binding_map=LOSS_BINDING,
    )

    assert taken["details"]["format"] == ".csv"  # the adapter's own refusal, and not the bound's
    assert "limit_bytes" not in taken["details"]
    assert past["details"]["limit_bytes"] == ASSET_LIMIT_BYTES
    assert _asset_ids(rig, rig.owner) == before


def test_an_argument_sent_as_null_is_an_argument_left_out_of_an_ingest(rig: Rig, tag: str) -> None:
    sent = _answer(
        rig,
        rig.owner,
        "ingest_data_asset",
        adapter="link_loss_or_snr",
        asset_id=f"{tag}-nulls",
        version="1.0.0",
        content=rf_csv(tag),
        binding_map=RF_BINDING,
    )
    nulled = _answer(
        rig,
        rig.owner,
        "ingest_data_asset",
        adapter="link_loss_or_snr",
        asset_id=f"{tag}-nulls",
        version="1.0.0",
        content=rf_csv(tag),
        content_base64=None,
        filename=None,
        binding_map=RF_BINDING,
        alignment_policy=None,
    )

    assert nulled == sent


# --------------------------------------------------------------------------
# Reading the assets
# --------------------------------------------------------------------------


def test_another_users_asset_is_not_found_and_nothing_says_whose_it_is(rig: Rig, tag: str) -> None:
    """An asset belongs to the user who ingested it. Another user is answered 404 for it, exactly
    as its owner is for a version that does not exist, and it is not in the list they read; an
    Administrator reads every asset."""
    asset_id = f"{tag}-private"
    _answer(
        rig,
        rig.owner,
        "ingest_data_asset",
        adapter="link_loss_or_snr",
        asset_id=asset_id,
        version="1.0.0",
        content=rf_csv(tag),
        binding_map=RF_BINDING,
    )

    hidden = _refusal(
        rig,
        rig.other,
        "manage_data_asset",
        NOT_FOUND,
        404,
        action="meta",
        asset_id=asset_id,
        version="1.0.0",
    )
    unknown = _refusal(
        rig,
        rig.owner,
        "manage_data_asset",
        NOT_FOUND,
        404,
        action="meta",
        asset_id=asset_id,
        version="9.9.9",
    )

    # The two answers say the same thing about an asset each caller may not read.
    assert hidden["error_code"] == unknown["error_code"]
    assert hidden["details"] == {"asset_id": asset_id, "version": "1.0.0"}
    assert rig.owner.user_id not in json.dumps(hidden)
    assert rig.owner.username not in json.dumps(hidden)
    assert (asset_id, "1.0.0") not in _asset_ids(rig, rig.other)
    assert (asset_id, "1.0.0") in _asset_ids(rig, rig.admin)
    read = _answer(
        rig, rig.admin, "manage_data_asset", action="meta", asset_id=asset_id, version="1.0.0"
    )
    assert read["asset_id"] == asset_id


def test_meta_answers_the_size_of_the_canonical_file_and_its_download_name_and_nothing_else(
    rig: Rig, tag: str
) -> None:
    """What ``meta`` answers is metadata: the asset, its version, how many bytes its canonical
    Parquet file holds, and the name the console downloads it under. The file is verified against
    its digest before its size is read, and where it lies on the host is not answered."""
    asset_id = f"{tag}-sized"
    _answer(
        rig,
        rig.owner,
        "ingest_data_asset",
        adapter="link_loss_or_snr",
        asset_id=asset_id,
        version="3.0.0",
        content=rf_csv(tag),
        binding_map=RF_BINDING,
    )
    canonical = rig.service.asset_file(rig.owner, asset_id, "3.0.0")

    answer = _answer(
        rig, rig.owner, "manage_data_asset", action="meta", asset_id=asset_id, version="3.0.0"
    )

    assert answer == {
        "asset_id": asset_id,
        "version": "3.0.0",
        "size_bytes": canonical.stat().st_size,
        "filename": f"{asset_id}-3.0.0.parquet",
    }
    assert answer["size_bytes"] > 0
    said = json.dumps(answer)
    assert str(canonical) not in said
    assert canonical.name not in said  # the name the store keeps the file under is not said either


def test_list_answers_each_asset_as_its_ingest_answered_it(rig: Rig, tag: str) -> None:
    ingested = [
        _answer(
            rig,
            rig.owner,
            "ingest_data_asset",
            adapter="link_loss_or_snr",
            asset_id=f"{tag}-{step}",
            version="1.0.0",
            content=rf_csv(tag) if step else loss_csv(tag),
            binding_map=RF_BINDING if step else LOSS_BINDING,
        )
        for step in (0, 1)
    ]

    listed = _answer(rig, rig.owner, "manage_data_asset", action="list")

    assert set(listed) == {"assets"}
    for answer in ingested:
        assert answer in listed["assets"]
    assert all(set(item) == set(ingested[0]) for item in listed["assets"])


def test_list_reads_no_asset_and_meta_reads_both_of_its_names(rig: Rig, tag: str) -> None:
    """An argument that the action does not read is refused and not ignored: a caller who sends
    an asset with ``list`` is not answered as if the list were of that asset alone."""
    before = _asset_ids(rig, rig.owner)

    for sent, at_fault in (
        ({"asset_id": f"{tag}-none"}, "asset_id"),
        ({"version": "1.0.0"}, "version"),
    ):
        refused = _schema_error(
            rig, rig.owner, "manage_data_asset", at_fault, "unread_argument", action="list", **sent
        )
        assert at_fault in refused["message"] and "list" in refused["message"]
    for sent, at_fault in (
        ({"asset_id": f"{tag}-none"}, "version"),
        ({"version": "1.0.0"}, "asset_id"),
    ):
        refused = _schema_error(
            rig, rig.owner, "manage_data_asset", at_fault, "missing_argument", action="meta", **sent
        )
        assert at_fault in refused["message"]
    assert _asset_ids(rig, rig.owner) == before


# --------------------------------------------------------------------------
# The realtime streams
# --------------------------------------------------------------------------


def saved_stream(rig: Rig, actor: UserRecord, stream_id: str, **changes: Any) -> dict[str, Any]:
    """A stream ``actor`` configured, as the tool answered it."""
    return _answer(
        rig,
        actor,
        "manage_realtime_stream",
        action="save",
        config=stream_config(stream_id, **changes),
    )


def test_a_stream_is_saved_listed_read_pushed_to_and_read_back(rig: Rig, tag: str) -> None:
    """The whole life of a stream through the tool: configured, listed and read; fed a batch of
    events by the one door through which events enter; and read back as it stands, as its newest
    events and as the events it refused."""
    stream_id = f"{tag}-lab"
    configured = stream_config(stream_id, name="Laboratory", stale_after_ms=2500.0)

    saved = _answer(rig, rig.owner, "manage_realtime_stream", action="save", config=configured)

    assert saved == {
        "config": RealtimeStreamConfig.model_validate(configured).model_dump(mode="json"),
        "created_at": saved["created_at"],
        "updated_at": saved["created_at"],
    }
    assert datetime.fromisoformat(saved["created_at"]).tzinfo is not None
    listed = _answer(rig, rig.owner, "manage_realtime_stream", action="list")
    assert set(listed) == {"streams"} and saved in listed["streams"]
    assert (
        _answer(rig, rig.owner, "manage_realtime_stream", action="get", stream_id=stream_id)
        == saved
    )

    pushed = _answer(
        rig,
        rig.owner,
        "manage_realtime_stream",
        action="push_events",
        stream_id=stream_id,
        events=[event(1), event(2)],
    )
    assert pushed == {
        "stream_id": stream_id,
        "received": 2,
        "live": 2,
        "stale": 0,
        "future": 0,
        "rejected": 0,
        "rejections": [],
    }

    snapshot = _answer(
        rig, rig.owner, "manage_realtime_stream", action="snapshot", stream_id=stream_id
    )
    assert {key: snapshot[key] for key in ("stream_id", "source_kind", "enabled")} == {
        "stream_id": stream_id,
        "source_kind": "live_field",
        "enabled": True,
    }
    assert {key: snapshot[key] for key in ("received", "live", "stale", "future", "rejected")} == {
        "received": 2,
        "live": 2,
        "stale": 0,
        "future": 0,
        "rejected": 0,
    }
    assert snapshot["last_event_timestamp_utc"] and snapshot["last_ingested_at_utc"]
    assert len(snapshot["entities"]) == 1
    dog = snapshot["entities"][0]
    assert {
        key: dog[key] for key in ("node_id", "stream_id", "interface_id", "status", "last_seq")
    } == {
        "node_id": "node-dog-01",
        "stream_id": stream_id,
        "interface_id": None,
        "status": "live",
        "last_seq": 2,
    }
    assert dog["position_m"] == [8.25, 3.4, 0.5]
    assert dog["payloads"] == {"kinematics": {"position_m": [8.25, 3.4, 0.5]}}

    read = _answer(rig, rig.owner, "manage_realtime_stream", action="events", stream_id=stream_id)
    assert read["stream_id"] == stream_id
    assert [item["event"]["seq"] for item in read["events"]] == [1, 2]  # the oldest first
    first = read["events"][0]
    assert {
        key: first[key]
        for key in ("index", "node_id", "interface_id", "status", "source_kind", "out_of_order")
    } == {
        "index": 0,
        "node_id": "node-dog-01",
        "interface_id": None,
        "status": "live",
        "source_kind": "live_field",
        "out_of_order": False,
    }
    assert first["event"]["event_id"] == "evt-000001"
    assert first["event_time_utc"] and first["ingested_at_utc"]
    refused = _answer(
        rig, rig.owner, "manage_realtime_stream", action="rejections", stream_id=stream_id
    )
    assert refused == {"stream_id": stream_id, "rejections": []}


def test_within_a_push_every_event_stands_alone(rig: Rig, tag: str) -> None:
    """As over HTTP: a malformed event is refused on its own and counted as rejected, and the
    events around it are taken in; each of the four statuses is counted once per event."""
    stream_id = f"{tag}-lab"
    saved_stream(rig, rig.owner, stream_id)
    one_hour_ago, in_a_minute = stamp(-timedelta(hours=1)), stamp(timedelta(minutes=1))

    pushed = _answer(
        rig,
        rig.owner,
        "manage_realtime_stream",
        action="push_events",
        stream_id=stream_id,
        events=[
            event(1),
            event(2, timestamp_utc=one_hour_ago),
            event(3, timestamp_utc=in_a_minute),
            event(4, seq=True),
            event(5, object_id="cat-09"),
        ],
    )

    assert {key: pushed[key] for key in ("received", "live", "stale", "future", "rejected")} == {
        "received": 5,
        "live": 1,
        "stale": 1,
        "future": 1,
        "rejected": 2,
    }
    assert [(item["index"], item["reason"]) for item in pushed["rejections"]] == [
        (3, "invalid_envelope"),
        (4, "unknown_object"),
    ]
    assert "boolean" in pushed["rejections"][0]["message"]
    assert pushed["rejections"][1]["event_id"] == "evt-000005"
    snapshot = _answer(
        rig, rig.owner, "manage_realtime_stream", action="snapshot", stream_id=stream_id
    )
    assert snapshot["received"] == 5 and snapshot["rejected"] == 2
    taken_in = _answer(
        rig, rig.owner, "manage_realtime_stream", action="events", stream_id=stream_id
    )
    assert [item["status"] for item in taken_in["events"]] == ["live", "stale", "future"]


def test_a_push_holds_at_most_500_events_and_a_reading_answers_at_most_500(
    rig: Rig, tag: str
) -> None:
    stream_id = f"{tag}-lab"
    saved_stream(rig, rig.owner, stream_id)

    taken = _answer(
        rig,
        rig.owner,
        "manage_realtime_stream",
        action="push_events",
        stream_id=stream_id,
        events=[event(step) for step in range(PUSH_LIMIT)],
    )
    refused = _schema_error(
        rig,
        rig.owner,
        "manage_realtime_stream",
        "events",
        "too_many_events",
        action="push_events",
        stream_id=stream_id,
        events=[event(step) for step in range(PUSH_LIMIT + 1)],
    )

    assert taken["received"] == PUSH_LIMIT and taken["live"] == PUSH_LIMIT
    assert refused["details"]["limit_events"] == PUSH_LIMIT
    assert refused["details"]["event_count"] == PUSH_LIMIT + 1
    snapshot = _answer(
        rig, rig.owner, "manage_realtime_stream", action="snapshot", stream_id=stream_id
    )
    assert snapshot["received"] == PUSH_LIMIT  # the larger push was refused whole, before any event
    one = _answer(
        rig, rig.owner, "manage_realtime_stream", action="events", stream_id=stream_id, limit=1
    )
    newest = _answer(
        rig,
        rig.owner,
        "manage_realtime_stream",
        action="events",
        stream_id=stream_id,
        limit=READ_LIMIT,
    )
    refused_none = _answer(
        rig,
        rig.owner,
        "manage_realtime_stream",
        action="rejections",
        stream_id=stream_id,
        limit=READ_LIMIT,
    )

    assert len(one["events"]) == 1 and one["events"][0]["event"]["seq"] == PUSH_LIMIT - 1
    # No answer carries more than the context budget holds: the server keeps the longest start of
    # the list that fits, and says how much it left out. What is kept is still in the order the
    # stream took the events in.
    assert newest["truncated"] is True
    assert 0 < len(newest["events"]) < PUSH_LIMIT
    assert newest["omitted_items"] == PUSH_LIMIT - len(newest["events"])
    assert [item["event"]["seq"] for item in newest["events"]] == list(range(len(newest["events"])))
    assert refused_none == {"stream_id": stream_id, "rejections": []}


def test_a_reading_answers_the_newest_events_oldest_first_and_no_more_than_limit(
    rig: Rig, tag: str
) -> None:
    stream_id = f"{tag}-lab"
    saved_stream(rig, rig.owner, stream_id)
    _answer(
        rig,
        rig.owner,
        "manage_realtime_stream",
        action="push_events",
        stream_id=stream_id,
        events=[event(1), event(2, seq="two"), event(3), event(4, event_type="no-such-type")],
    )

    newest_two = _answer(
        rig, rig.owner, "manage_realtime_stream", action="events", stream_id=stream_id, limit=2
    )
    both = _answer(
        rig, rig.owner, "manage_realtime_stream", action="rejections", stream_id=stream_id, limit=2
    )
    one = _answer(
        rig, rig.owner, "manage_realtime_stream", action="rejections", stream_id=stream_id, limit=1
    )
    default = _answer(
        rig, rig.owner, "manage_realtime_stream", action="events", stream_id=stream_id
    )

    assert [item["event"]["seq"] for item in newest_two["events"]] == [
        1,
        3,
    ]  # the newest two, oldest first
    assert [item["index"] for item in both["rejections"]] == [1, 3]
    assert one["rejections"] == both["rejections"][-1:]
    assert len(default["events"]) == 2  # 100 where no limit is sent, and only two were taken in


def test_another_users_stream_is_not_found_and_nothing_is_read_from_it_or_written_to_it(
    rig: Rig, tag: str
) -> None:
    """A stream belongs to the user who configured it. For every action that serves its data the
    stream is read as the asking user first, so another user's is not found (404): no event of
    theirs is taken in, and nothing is answered of it. An Administrator may read it."""
    stream_id = f"{tag}-lab"
    saved_stream(rig, rig.owner, stream_id, name="The owner's laboratory")
    for action, sent in (
        ("get", {}),
        ("push_events", {"events": [event(1)]}),
        ("snapshot", {}),
        ("events", {}),
        ("rejections", {}),
        ("save", {"config": stream_config(stream_id, name="Written by somebody else")}),
    ):
        refused = _refusal(
            rig,
            rig.other,
            "manage_realtime_stream",
            NOT_FOUND,
            404,
            action=action,
            # A stream is configured by the id inside its configuration, and named by stream_id
            # for every other action.
            **({"stream_id": stream_id} if action != "save" else {}),
            **sent,
        )
        assert refused["details"] == {"stream_id": stream_id}
        assert rig.owner.user_id not in refused["message"]
        assert "owner's" not in refused["message"]
    assert stream_id not in _stream_ids(rig, rig.other)
    snapshot = _answer(
        rig, rig.owner, "manage_realtime_stream", action="snapshot", stream_id=stream_id
    )
    assert snapshot["received"] == 0
    kept = _answer(rig, rig.owner, "manage_realtime_stream", action="get", stream_id=stream_id)
    assert kept["config"]["name"] == "The owner's laboratory"
    read = _answer(rig, rig.admin, "manage_realtime_stream", action="get", stream_id=stream_id)
    assert read == kept


def test_a_stream_that_is_not_configured_is_not_found(rig: Rig, tag: str) -> None:
    for action in ("get", "push_events", "snapshot", "events", "rejections"):
        sent = {"events": [event(1)]} if action == "push_events" else {}
        refused = _refusal(
            rig,
            rig.owner,
            "manage_realtime_stream",
            NOT_FOUND,
            404,
            action=action,
            stream_id=f"{tag}-never-configured",
            **sent,
        )
        assert refused["details"] == {"stream_id": f"{tag}-never-configured"}


def test_a_stream_that_exists_is_written_again_for_whoever_may_read_it_and_for_nobody_else(
    rig: Rig, tag: str
) -> None:
    """To configure a stream that exists is to write it again: whoever may read it may change its
    configuration, and its time of creation stays. Another user's stream is not found and is left
    exactly as it was."""
    stream_id = f"{tag}-lab"
    first = saved_stream(rig, rig.owner, stream_id)

    written_again = saved_stream(rig, rig.owner, stream_id, name="Renamed", stale_after_ms=2500.0)
    refused = _refusal(
        rig,
        rig.other,
        "manage_realtime_stream",
        NOT_FOUND,
        404,
        action="save",
        config=stream_config(stream_id, name="Taken over"),
    )

    assert written_again["created_at"] == first["created_at"]
    assert written_again["config"]["name"] == "Renamed"
    assert written_again["config"]["stale_after_ms"] == 2500.0
    assert refused["details"] == {"stream_id": stream_id}
    kept = _answer(rig, rig.owner, "manage_realtime_stream", action="get", stream_id=stream_id)
    assert kept == written_again


def test_a_disabled_stream_takes_no_events_in(rig: Rig, tag: str) -> None:
    """The platform's own refusal of a push to a stream that was switched off (422), passed on as
    it was raised."""
    stream_id = f"{tag}-lab"
    saved_stream(rig, rig.owner, stream_id, enabled=False)

    refused = _refusal(
        rig,
        rig.owner,
        "manage_realtime_stream",
        NOT_SEMANTIC,
        422,
        action="push_events",
        stream_id=stream_id,
        events=[event(1)],
    )

    assert refused["details"] == {"stream_id": stream_id, "reason": "stream_disabled"}


def test_a_stream_whose_time_origin_is_no_timestamp_is_refused_and_not_stored(
    rig: Rig, tag: str
) -> None:
    """A stream whose Binding Map names a time origin that is not a timestamp could never place
    an event in time. The store refuses it (400) before anything is written, as over HTTP."""
    stream_id = f"{tag}-lab"
    before = _stream_ids(rig, rig.owner)

    refused = _refusal(
        rig,
        rig.owner,
        "manage_realtime_stream",
        NOT_VALID,
        400,
        action="save",
        config=stream_config(stream_id, binding_map={"raw_time_origin_iso": "yesterday"}),
    )

    assert refused["details"] == {"field": "raw_time_origin_iso", "value": "yesterday"}
    assert _stream_ids(rig, rig.owner) == before


def test_a_list_that_two_events_share_is_no_cycle(rig: Rig, tag: str) -> None:
    """A cycle is an object that holds itself. A list that two events both carry, as no JSON text
    can make them, is not one: it is read once, and both events are taken in."""
    stream_id = f"{tag}-lab"
    saved_stream(rig, rig.owner, stream_id)
    position = [8.25, 3.4, 0.5]
    first = event(1, payload={"position_m": position})
    second = event(2, payload={"position_m": position})

    pushed = _answer(
        rig,
        rig.owner,
        "manage_realtime_stream",
        action="push_events",
        stream_id=stream_id,
        events=[first, second],
    )

    assert pushed["received"] == 2 and pushed["live"] == 2
    assert first["payload"]["position_m"] is position  # the caller's own list is left as it is


def test_a_document_nested_as_deep_as_any_the_platform_reads_is_read_to_its_end(
    rig: Rig, tag: str
) -> None:
    """The walk recurses not at all, so a document nested deep is read to its end and taken in.
    One nested more than 64 levels is refused (400) here, where the platform's own way of writing
    a document as JSON would fail on it."""
    stream_id = f"{tag}-lab"
    saved_stream(rig, rig.owner, stream_id)

    taken = _answer(
        rig,
        rig.owner,
        "manage_realtime_stream",
        action="push_events",
        stream_id=stream_id,
        events=[event(1, payload={"position_m": [1.0, 2.0, 3.0], "trace": nested(DEEPEST - 4)})],
    )
    refused = _schema_error(
        rig,
        rig.owner,
        "manage_realtime_stream",
        "events",
        "out_of_range",
        action="push_events",
        stream_id=stream_id,
        events=[event(2, payload={"position_m": [1.0, 2.0, 3.0], "trace": nested(DEEPEST)})],
    )

    assert taken["received"] == 1 and taken["live"] == 1
    assert refused["details"]["maximum"] == DEEPEST


def test_an_argument_sent_as_null_is_an_argument_left_out_of_a_stream_call(
    rig: Rig, tag: str
) -> None:
    stream_id = f"{tag}-lab"
    saved_stream(rig, rig.owner, stream_id)

    unsaid = _answer(rig, rig.owner, "manage_realtime_stream", action="get", stream_id=stream_id)
    nulled = _answer(
        rig,
        rig.owner,
        "manage_realtime_stream",
        action="get",
        stream_id=stream_id,
        config=None,
        events=None,
        limit=None,
    )

    assert nulled == unsaid


def test_an_argument_that_the_action_does_not_read_is_refused_and_not_ignored(
    rig: Rig, tag: str
) -> None:
    """The stream a ``save`` configures is named inside its configuration, and by ``stream_id``
    for every other action. A caller who sends both for one ``save`` is refused, and is not
    answered for a stream other than the one they named by the door."""
    stream_id = f"{tag}-lab"
    before = _stream_ids(rig, rig.owner)

    for action, sent, at_fault in (
        ("list", {"stream_id": stream_id}, "stream_id"),
        ("list", {"limit": 5}, "limit"),
        ("save", {"config": stream_config(stream_id), "stream_id": stream_id}, "stream_id"),
        ("get", {"stream_id": stream_id, "limit": 5}, "limit"),
        ("events", {"stream_id": stream_id, "config": stream_config(stream_id)}, "config"),
        ("rejections", {"stream_id": stream_id, "events": [event(1)]}, "events"),
    ):
        refused = _schema_error(
            rig,
            rig.owner,
            "manage_realtime_stream",
            at_fault,
            "unread_argument",
            action=action,
            **sent,
        )
        assert at_fault in refused["message"] and action in refused["message"]
    assert _stream_ids(rig, rig.owner) == before


# --------------------------------------------------------------------------
# The pollers
# --------------------------------------------------------------------------

#: What the authorization header of a poller holds. It must reach no answer and no audit record.
SECRET = "Bearer s3cr3t-token-9f2a"
HEADERS = {"Authorization": SECRET, "X-Site-Token": "tok-7"}
#: A user and a password carried in the address of a poller, which belong in its headers.
CREDENTIAL = "s3cr3t-token-9f2a"


def audited_pollers(rig: Rig, actor: UserRecord) -> list[Any]:
    """Every audit record about the pollers that names ``actor``, oldest first."""
    records = rig.service.list_audit(user_id=actor.user_id, action="realtime_pollers", limit=500)
    return [record.model_dump(mode="json") for record in reversed(records)]


@pytest.mark.parametrize("action", ["list", "save", "delete"])
def test_nobody_but_an_administrator_reads_or_changes_the_pollers(
    rig: Rig, tag: str, action: str
) -> None:
    """A poller makes the gateway send requests to an address, so every action about one is an
    Administrator's. Anybody else is refused (403) whatever they send; a refused attempt to set
    one up or to remove one is written to the audit record first, as it is over HTTP, and a
    refused read is not."""
    stream_id = f"{tag}-lab"
    saved_stream(rig, rig.other, stream_id)
    options: dict[str, dict[str, Any]] = {
        "list": {},
        "save": {"config": poller_config(f"{tag}-poller", stream_id, headers=dict(HEADERS))},
        "delete": {"poller_id": f"{tag}-poller"},
    }
    sent = options[action]
    pollers, audit = _poller_ids(rig), len(audited_pollers(rig, rig.owner))

    refused = _refusal(
        rig, rig.owner, "manage_realtime_poller", FORBIDDEN, 403, action=action, **sent
    )

    assert refused["details"] == {"reason": "administrators_only"}
    assert "Administrator" in refused["message"]
    assert _poller_ids(rig) == pollers
    expected = [] if action == "list" else [{"reason": "administrator_required"}]
    assert [record["detail"] for record in audited_pollers(rig, rig.owner)[audit:]] == expected
    # The caller is judged before anything is read of the arguments: an action that does not
    # exist is refused the same way, and never as a mistake in the argument.
    hostile = _refusal(
        rig, rig.owner, "manage_realtime_poller", FORBIDDEN, 403, action="no-such-action"
    )
    assert hostile["details"] == {"reason": "administrators_only"}
    written = audited_pollers(rig, rig.owner)
    assert [record["detail"] for record in written[audit:]] == [
        *expected,
        {"reason": "administrator_required"},
    ]
    assert SECRET not in json.dumps(written)
    assert SECRET not in json.dumps(refused)


def test_an_administrator_saves_lists_and_deletes_a_poller(rig: Rig, tag: str) -> None:
    """The poller is stored, starts the loop that runs the pollers, is listed and is removed; the
    stream it fetched for stays configured. The audit record names the poller, its stream and the
    names of its headers, and never what they hold."""
    stream_id = f"{tag}-lab"
    saved_stream(rig, rig.admin, stream_id)
    poller_id = f"{tag}-poller"
    audit = len(audited_pollers(rig, rig.admin))

    saved = _answer(
        rig,
        rig.admin,
        "manage_realtime_poller",
        action="save",
        config=poller_config(
            poller_id, stream_id, headers=dict(HEADERS), poll_interval_ms=250.0, timeout_ms=1500
        ),
    )

    assert saved == {
        "poller_id": poller_id,
        "stream_id": stream_id,
        "url": PUBLIC_URL,
        "poll_interval_ms": 250.0,
        "timeout_ms": 1500,
        "header_names": ["Authorization", "X-Site-Token"],
        "enabled": False,
        "created_at": saved["created_at"],
        "updated_at": saved["created_at"],
    }
    assert datetime.fromisoformat(saved["created_at"]).tzinfo is not None
    assert _poller_ids(rig) >= {poller_id}
    listed = _answer(rig, rig.admin, "manage_realtime_poller", action="list")
    assert set(listed) == {"pollers"} and saved in listed["pollers"]
    # The loop that fetches from the pollers is turning once there is one to run.
    assert rig.service.pollers.running

    written_again = _answer(
        rig,
        rig.admin,
        "manage_realtime_poller",
        action="save",
        config=poller_config(poller_id, stream_id, headers=dict(HEADERS), poll_interval_ms=500.0),
    )
    removed = _answer(
        rig, rig.admin, "manage_realtime_poller", action="delete", poller_id=poller_id
    )
    gone = _refusal(
        rig,
        rig.admin,
        "manage_realtime_poller",
        NOT_FOUND,
        404,
        action="delete",
        poller_id=poller_id,
    )

    assert written_again["created_at"] == saved["created_at"]
    assert written_again["poll_interval_ms"] == 500.0
    assert removed == written_again  # what was removed is what was stored, as it last stood
    assert poller_id not in _poller_ids(rig)
    assert gone["details"] == {"poller_id": poller_id}
    assert stream_id in _stream_ids(rig, rig.admin)
    written = audited_pollers(rig, rig.admin)
    assert [record["detail"] for record in written[audit:]] == [
        {
            "poller_id": poller_id,
            "stream_id": stream_id,
            "header_names": ["Authorization", "X-Site-Token"],
        },
        {
            "poller_id": poller_id,
            "stream_id": stream_id,
            "header_names": ["Authorization", "X-Site-Token"],
        },
        {"poller_id": poller_id, "stream_id": stream_id, "removed": True},
    ]
    assert SECRET not in json.dumps(written)
    assert SECRET not in json.dumps(saved) + json.dumps(listed) + json.dumps(removed)


#: An address a poller must not fetch from, and why the platform refuses it: the reason its
#: refusal names and the kind of address, where the address itself is what is refused.
UNSAFE_ADDRESSES: list[pytest.ParameterSet] = [
    pytest.param("http://127.0.0.1:8000/realtime/events", "loopback", id="loopback"),
    pytest.param("http://[::1]/events", "loopback", id="ipv6-loopback"),
    pytest.param("http://10.0.0.5/events", "private", id="private-network"),
    pytest.param("http://172.16.4.4/events", "private", id="another-private-network"),
    pytest.param("http://192.168.1.20/events", "private", id="home-network"),
    pytest.param(
        "http://169.254.169.254/latest/meta-data/", "link_local", id="cloud-metadata-address"
    ),
    pytest.param("http://100.64.0.1/events", "shared", id="shared-address-space"),
    pytest.param("http://0.0.0.0/events", "unspecified", id="unspecified-address"),
    pytest.param("http://224.0.0.1/events", "multicast", id="multicast"),
    pytest.param("http://192.0.2.1/events", "documentation", id="documentation-range"),
]


@pytest.mark.parametrize(("url", "kind"), UNSAFE_ADDRESSES)
def test_a_poller_is_refused_every_address_but_a_public_one_and_nothing_is_stored(
    rig: Rig, tag: str, url: str, kind: str
) -> None:
    """The guard against a poller that would make the gateway fetch from inside its own network:
    the loopback, a private network, a link-local address (the cloud metadata address among them)
    and the other ranges no poller may reach are refused (400) before anything is stored. The
    refusal names the host and the kind of address, and is the platform's own."""
    stream_id = f"{tag}-lab"
    saved_stream(rig, rig.admin, stream_id)
    pollers = _poller_ids(rig)

    refused = _refusal(
        rig,
        rig.admin,
        "manage_realtime_poller",
        NOT_VALID,
        400,
        action="save",
        config=poller_config(f"{tag}-poller", stream_id, url=url),
    )

    assert refused["details"]["reason"] == "blocked_address"
    assert refused["details"]["address_kind"] == kind
    assert "argument" not in refused["details"]  # the platform's own refusal, as it was raised
    assert _poller_ids(rig) == pollers


@pytest.mark.parametrize(
    "url",
    [
        pytest.param("ftp://93.184.216.34/events", id="ftp"),
        pytest.param("file:///etc/passwd", id="a-file-of-the-host"),
        pytest.param("gopher://93.184.216.34/events", id="gopher"),
        pytest.param(f"ws://{COLLECTOR}/events", id="websocket"),
        pytest.param("events", id="no-scheme"),
        pytest.param("https://", id="no-host"),
    ],
)
def test_a_poller_fetches_from_http_or_https_and_no_other_scheme(
    rig: Rig, tag: str, url: str
) -> None:
    stream_id = f"{tag}-lab"
    saved_stream(rig, rig.admin, stream_id)
    pollers = _poller_ids(rig)

    refused = _schema_error(
        rig,
        rig.admin,
        "manage_realtime_poller",
        "config",
        "malformed",
        action="save",
        config=poller_config(f"{tag}-poller", stream_id, url=url),
    )

    assert [error["field"] for error in refused["details"]["errors"]] == ["config.url"]
    assert _poller_ids(rig) == pollers


def test_an_address_that_carries_a_user_or_a_password_is_refused_and_never_repeated(
    rig: Rig, tag: str
) -> None:
    """The address of a poller is answered by every listing, so it is no place for a secret: an
    address that carries one is refused (400), and the refusal names neither the address nor what
    it carried."""
    stream_id = f"{tag}-lab"
    saved_stream(rig, rig.admin, stream_id)

    refused = _refusal(
        rig,
        rig.admin,
        "manage_realtime_poller",
        NOT_VALID,
        400,
        action="save",
        config=poller_config(
            f"{tag}-poller", stream_id, url=f"http://alice:{CREDENTIAL}@{COLLECTOR}/events"
        ),
    )

    assert refused["details"] == {"reason": "credentials_in_url"}
    assert CREDENTIAL not in json.dumps(refused) and "alice" not in refused["message"]


def test_a_poller_for_a_stream_that_is_not_configured_is_not_found_and_is_not_stored(
    rig: Rig, tag: str
) -> None:
    pollers = _poller_ids(rig)

    refused = _refusal(
        rig,
        rig.admin,
        "manage_realtime_poller",
        NOT_FOUND,
        404,
        action="save",
        config=poller_config(f"{tag}-poller", f"{tag}-never-configured"),
    )

    assert refused["details"] == {"stream_id": f"{tag}-never-configured"}
    assert _poller_ids(rig) == pollers


def test_a_header_that_cannot_be_sent_is_refused_and_names_the_header_alone(
    rig: Rig, tag: str
) -> None:
    """A carriage return inside a header would let one header carry another. The store refuses it
    (400) naming the header, and never what the header held."""
    stream_id = f"{tag}-lab"
    saved_stream(rig, rig.admin, stream_id)
    pollers = _poller_ids(rig)

    refused = _refusal(
        rig,
        rig.admin,
        "manage_realtime_poller",
        NOT_VALID,
        400,
        action="save",
        config=poller_config(
            f"{tag}-poller", stream_id, headers={"X-Site-Token": f"tok-7\r\n{SECRET}"}
        ),
    )

    assert refused["details"] == {
        "reason": "illegal_header",
        "header": "X-Site-Token",
        "part": "value",
    }
    assert SECRET not in json.dumps(refused) and "tok-7" not in refused["message"]
    assert _poller_ids(rig) == pollers


def test_an_argument_that_the_action_does_not_read_is_refused_and_not_ignored_by_the_pollers(
    rig: Rig, tag: str
) -> None:
    stream_id = f"{tag}-lab"
    saved_stream(rig, rig.admin, stream_id)
    pollers = _poller_ids(rig)

    for action, sent, at_fault in (
        ("list", {"poller_id": f"{tag}-poller"}, "poller_id"),
        ("list", {"config": poller_config(f"{tag}-poller", stream_id)}, "config"),
        ("save", {"poller_id": f"{tag}-poller"}, "poller_id"),
        ("delete", {"config": poller_config(f"{tag}-poller", stream_id)}, "config"),
    ):
        refused = _schema_error(
            rig,
            rig.admin,
            "manage_realtime_poller",
            at_fault,
            "unread_argument",
            action=action,
            **sent,
        )
        assert at_fault in refused["message"] and action in refused["message"]
    assert _poller_ids(rig) == pollers


# --------------------------------------------------------------------------
# The gateway's own routes, for the same things
# --------------------------------------------------------------------------


def console_of(rig: Rig, actor: UserRecord) -> httpx.Client:
    """The gateway's own application over the rig's service, as ``actor``'s console speaks to it:
    over HTTP, with the access token of that account."""
    _, token = rig.service.create_access_token(actor, actor.user_id, "parity")
    return httpx.Client(
        transport=ASGITransport(create_gateway_app(service=rig.service)),
        base_url="https://console.test",
        headers={"Authorization": f"Bearer {token}"},
    )


def test_the_stream_and_poller_tools_answer_what_the_gateways_own_routes_answer(
    rig: Rig, tag: str
) -> None:
    """The two realtime tools are adapters of the gateway's realtime routes. For one stream and
    one poller, a call answers what the route answers the same account over HTTP, and refuses
    the same way: the same documents, the same refusals with the same details."""
    stream_id, poller_id = f"{tag}-lab", f"{tag}-poller"
    events = [event(1), event(2, seq=True), event(3)]
    routes = f"/api/v1/realtime/streams/{stream_id}"

    with console_of(rig, rig.owner) as owner, console_of(rig, rig.admin) as administrator:
        written = owner.post("/api/v1/realtime/streams", json={"config": stream_config(stream_id)})
        pushed = owner.post(
            f"{routes}/events",
            content=json.dumps(events),
            headers={"content-type": "application/json"},
        )

        assert written.status_code == 201 and pushed.status_code == 200
        assert (
            _answer(rig, rig.owner, "manage_realtime_stream", action="get", stream_id=stream_id)
            == written.json()
        )
        assert (
            _answer(rig, rig.owner, "manage_realtime_stream", action="list")
            == owner.get("/api/v1/realtime/streams").json()
        )
        assert (
            _answer(
                rig,
                rig.owner,
                "manage_realtime_stream",
                action="push_events",
                stream_id=stream_id,
                events=events,
            )
            == pushed.json()
        )
        for action, query in (
            ("snapshot", "snapshot"),
            ("events", "events?limit=100"),
            ("rejections", "rejections?limit=100"),
        ):
            over_http = owner.get(f"{routes}/{query}")
            by_tool = _answer(
                rig, rig.owner, "manage_realtime_stream", action=action, stream_id=stream_id
            )

            assert over_http.status_code == 200
            assert by_tool == (
                over_http.json()
                if action == "snapshot"
                else {"stream_id": stream_id, action: over_http.json()}
            )

        refused = owner.get("/api/v1/realtime/pollers")
        by_tool = _refusal(rig, rig.owner, "manage_realtime_poller", FORBIDDEN, 403, action="list")

        assert refused.status_code == 403
        assert (by_tool["error_code"], by_tool["details"]) == (
            refused.json()["error_code"],
            refused.json()["details"],
        )
        stored = administrator.post(
            "/api/v1/realtime/pollers", json={"config": poller_config(poller_id, stream_id)}
        )
        saved = _answer(
            rig,
            rig.admin,
            "manage_realtime_poller",
            action="save",
            config=poller_config(poller_id, stream_id),
        )

        assert stored.status_code == 201
        # Written again by the tool, and nothing of it changed but when it was last written.
        without = {"updated_at"}
        assert {key: value for key, value in saved.items() if key not in without} == {
            key: value for key, value in stored.json().items() if key not in without
        }
        listed = administrator.get("/api/v1/realtime/pollers")
        assert listed.status_code == 200
        assert _answer(rig, rig.admin, "manage_realtime_poller", action="list") == listed.json()
        removed = _answer(
            rig, rig.admin, "manage_realtime_poller", action="delete", poller_id=poller_id
        )
        assert removed == saved
        assert administrator.get("/api/v1/realtime/pollers").json()["pollers"] == [
            one for one in listed.json()["pollers"] if one["poller_id"] != poller_id
        ]

    nowhere = poller_config(f"{poller_id}-nowhere", f"{tag}-never-configured")
    with console_of(rig, rig.admin) as administrator:
        missing = administrator.post("/api/v1/realtime/pollers", json={"config": nowhere})
    gone = _refusal(
        rig, rig.admin, "manage_realtime_poller", NOT_FOUND, 404, action="save", config=nowhere
    )

    assert missing.status_code == 404
    assert (gone["error_code"], gone["details"]) == (
        missing.json()["error_code"],
        missing.json()["details"],
    )


# --------------------------------------------------------------------------
# Arguments that cannot be read
# --------------------------------------------------------------------------


def holding_itself(document: dict[str, Any], key: str) -> dict[str, Any]:
    """``document`` holding itself under ``key``."""
    document[key] = document
    return document


def loop_holding_itself() -> list[Any]:
    """A list that holds itself."""
    loop: list[Any] = []
    loop.append(loop)
    return loop


def nested(depth: int, innermost: Any = 1.0) -> Any:
    """A list holding a list, ``depth`` lists one inside the other, around ``innermost``."""
    for _ in range(depth):
        innermost = [innermost]
    return innermost


def keyed_by_a_number(document: dict[str, Any]) -> dict[str | int, Any]:
    """``document`` with a key that is a number among its keys, as no JSON object has."""
    mixed: dict[str | int, Any] = {}
    mixed.update(document)
    mixed[7] = "x"
    return mixed


def a_valid_call(tool: str, tag: str) -> dict[str, Any]:
    """A call of ``tool`` with every argument as it should be, for a test that breaks one of
    them: whatever else is wrong, the refusal then names the argument that was broken."""
    if tool == "ingest_data_asset":
        return {
            "adapter": "link_loss_or_snr",
            "asset_id": f"{tag}-asset",
            "version": "1.0.0",
            "content": rf_csv(tag),
            "binding_map": RF_BINDING,
        }
    if tool == "manage_data_asset":
        return {"action": "meta", "asset_id": f"{tag}-asset", "version": "1.0.0"}
    if tool == "manage_realtime_stream":
        return {"action": "push_events", "stream_id": f"{tag}-lab", "events": [event(1)]}
    return {"action": "save", "config": poller_config(f"{tag}-poller", f"{tag}-lab")}


#: A whole number too long for any integer of 64 bits, and for any short message.
HUGE = 10**5000

#: What cannot be read as an argument, over the four tools: the tool, what the call sends in
#: place of one argument, the argument at fault and the reason its refusal names. No JSON text
#: carries a lone surrogate, a cycle or a number that is not finite: each can still reach a
#: handler, and is refused as the caller's own mistake.
UNREADABLE: list[pytest.ParameterSet] = [
    # -- a string that cannot be written as UTF-8, wherever it lies
    pytest.param(
        "ingest_data_asset",
        {"content": "a,\ud800\n"},
        "content",
        "not_utf8",
        id="surrogate-in-content",
    ),
    pytest.param(
        "ingest_data_asset",
        {"content": None, "content_base64": "aGVsbG8\ud800"},
        "content_base64",
        "not_utf8",
        id="surrogate-in-base64",
    ),
    pytest.param(
        "ingest_data_asset",
        {"filename": "walk\ud800.csv"},
        "filename",
        "not_utf8",
        id="surrogate-in-filename",
    ),
    pytest.param(
        "ingest_data_asset",
        {"asset_id": "a\ud800"},
        "asset_id",
        "not_utf8",
        id="surrogate-in-asset-id",
    ),
    pytest.param(
        "ingest_data_asset",
        {"binding_map": {"raw_to_node_id": {"a": "b\ud800"}}},
        "binding_map",
        "not_utf8",
        id="surrogate-in-binding-map",
    ),
    pytest.param(
        "manage_data_asset", {"asset_id": "a\ud800"}, "asset_id", "not_utf8", id="surrogate-in-meta"
    ),
    pytest.param(
        "manage_realtime_stream",
        lambda tag: {"events": [event(1, payload={"position_m": [1.0, "\udfff", 3.0]})]},
        "events",
        "not_utf8",
        id="surrogate-in-an-event",
    ),
    pytest.param(
        "manage_realtime_stream",
        {"stream_id": "s\ud800"},
        "stream_id",
        "not_utf8",
        id="surrogate-in-stream-id",
    ),
    pytest.param(
        "manage_realtime_poller",
        {"config": poller_config("p", "s", url="https://h/\ud800")},
        "config",
        "not_utf8",
        id="surrogate-in-poller-url",
    ),
    # -- an object or an array that holds itself
    pytest.param(
        "ingest_data_asset",
        lambda tag: {"binding_map": holding_itself({"raw_to_node_id": {}}, "itself")},
        "binding_map",
        "cyclic",
        id="cyclic-binding-map",
    ),
    pytest.param(
        "ingest_data_asset",
        lambda tag: {"alignment_policy": holding_itself({"epoch_offset_s": 0.0}, "itself")},
        "alignment_policy",
        "cyclic",
        id="cyclic-policy",
    ),
    pytest.param(
        "manage_realtime_stream",
        lambda tag: {"events": [holding_itself({}, "itself")]},
        "events",
        "cyclic",
        id="cyclic-event",
    ),
    pytest.param(
        "manage_realtime_stream",
        lambda tag: {"events": loop_holding_itself()},
        "events",
        "cyclic",
        id="cyclic-events-array",
    ),
    pytest.param(
        "manage_realtime_stream",
        lambda tag: {"events": [{"payload": {"a": {"b": loop_holding_itself()}}}]},
        "events",
        "cyclic",
        id="cyclic-two-levels-down",
    ),
    pytest.param(
        "manage_realtime_poller",
        lambda tag: {"config": holding_itself(poller_config("p", "s"), "headers")},
        "config",
        "cyclic",
        id="cyclic-poller",
    ),
    # -- a document nested deeper than any the platform reads
    pytest.param(
        "manage_realtime_stream",
        lambda tag: {"events": nested(200)},
        "events",
        "out_of_range",
        id="events-nested-too-deep",
    ),
    pytest.param(
        "manage_realtime_stream",
        lambda tag: {"events": nested(5000)},
        "events",
        "out_of_range",
        id="events-nested-thousands-deep",
    ),
    pytest.param(
        "ingest_data_asset",
        lambda tag: {"binding_map": {"raw_to_node_id": {"a": nested(200)}}},
        "binding_map",
        "out_of_range",
        id="binding-map-nested-too-deep",
    ),
    pytest.param(
        "manage_realtime_poller",
        lambda tag: {"config": {**poller_config("p", "s"), "headers": {"X": nested(200)}}},
        "config",
        "out_of_range",
        id="poller-nested-too-deep",
    ),
    # -- a whole number longer than an integer of 64 bits
    pytest.param(
        "ingest_data_asset",
        {"alignment_policy": {"epoch_offset_s": HUGE}},
        "alignment_policy",
        "out_of_range",
        id="huge-offset",
    ),
    pytest.param(
        "ingest_data_asset", {"adapter": HUGE}, "adapter", "wrong_type", id="huge-adapter"
    ),
    pytest.param(
        "ingest_data_asset", {"content": HUGE}, "content", "wrong_type", id="huge-content"
    ),
    pytest.param("manage_data_asset", {"action": HUGE}, "action", "wrong_type", id="huge-action"),
    pytest.param(
        "manage_realtime_stream",
        lambda tag: {"events": [event(1, seq=HUGE)]},
        "events",
        "out_of_range",
        id="huge-sequence-number",
    ),
    pytest.param(
        "manage_realtime_stream",
        {"action": "events", "events": None, "limit": HUGE},
        "limit",
        "out_of_range",
        id="huge-limit",
    ),
    pytest.param(
        "manage_realtime_poller",
        {"config": poller_config("p", "s", headers={"X-Count": HUGE})},
        "config",
        "out_of_range",
        id="huge-header-value",
    ),
    # -- a boolean where a number belongs, and the other way about
    pytest.param(
        "ingest_data_asset",
        {"alignment_policy": {"epoch_offset_s": True}},
        "alignment_policy.epoch_offset_s",
        "wrong_type",
        id="true-as-an-offset",
    ),
    pytest.param(
        "ingest_data_asset",
        {"alignment_policy": {"epoch_offset_s": "1.5"}},
        "alignment_policy.epoch_offset_s",
        "wrong_type",
        id="text-as-an-offset",
    ),
    pytest.param(
        "ingest_data_asset", {"adapter": True}, "adapter", "wrong_type", id="true-as-an-adapter"
    ),
    pytest.param(
        "manage_realtime_stream",
        {"action": "events", "events": None, "limit": True},
        "limit",
        "wrong_type",
        id="true-as-a-limit",
    ),
    pytest.param(
        "manage_realtime_stream",
        {"action": "events", "events": None, "limit": 1.0},
        "limit",
        "wrong_type",
        id="float-as-a-limit",
    ),
    pytest.param(
        "manage_realtime_stream",
        {
            "action": "save",
            "stream_id": None,
            "events": None,
            "config": stream_config("s", stale_after_ms=True),
        },
        "config.stale_after_ms",
        "wrong_type",
        id="true-as-stale-after",
    ),
    pytest.param(
        "manage_realtime_poller",
        {"config": poller_config("p", "s", timeout_ms=True)},
        "config.timeout_ms",
        "wrong_type",
        id="true-as-a-timeout",
    ),
    pytest.param(
        "manage_realtime_poller",
        {"config": poller_config("p", "s", poll_interval_ms=True)},
        "config.poll_interval_ms",
        "wrong_type",
        id="true-as-a-period",
    ),
    pytest.param(
        "manage_realtime_poller",
        {"config": poller_config("p", "s", enabled="no")},
        "config.enabled",
        "wrong_type",
        id="text-as-a-flag",
    ),
    pytest.param(
        "manage_realtime_poller",
        {"config": poller_config("p", "s", enabled=1)},
        "config.enabled",
        "wrong_type",
        id="one-as-a-flag",
    ),
    # -- a number that is NaN or infinite, a key that is not text, a value JSON has none
    pytest.param(
        "ingest_data_asset",
        {"alignment_policy": {"epoch_offset_s": float("nan")}},
        "alignment_policy",
        "not_finite_number",
        id="nan-offset",
    ),
    pytest.param(
        "ingest_data_asset",
        lambda tag: {"binding_map": keyed_by_a_number({})},
        "binding_map",
        "wrong_type",
        id="number-as-a-key-of-a-map",
    ),
    pytest.param(
        "manage_realtime_stream",
        lambda tag: {"events": [event(1, payload={"metrics": {"a": float("inf")}})]},
        "events",
        "not_finite_number",
        id="infinite-in-an-event",
    ),
    pytest.param(
        "manage_realtime_stream",
        lambda tag: {"events": [keyed_by_a_number(event(1))]},
        "events",
        "wrong_type",
        id="number-as-a-key-of-an-event",
    ),
    pytest.param(
        "manage_realtime_poller",
        {"config": poller_config("p", "s", poll_interval_ms=float("nan"))},
        "config",
        "not_finite_number",
        id="nan-period",
    ),
    # -- an action the tool does not have
    pytest.param(
        "manage_data_asset",
        {"action": "download"},
        "action",
        "not_one_of",
        id="unknown-action-assets",
    ),
    pytest.param(
        "manage_realtime_stream",
        {"action": "subscribe"},
        "action",
        "not_one_of",
        id="unknown-action-streams",
    ),
    pytest.param(
        "manage_realtime_poller",
        {"action": "pause"},
        "action",
        "not_one_of",
        id="unknown-action-pollers",
    ),
]


def _alarmed(signum: int, frame: FrameType | None) -> None:
    """What a call that has not answered in a minute raises, so that a test fails instead of
    hanging."""
    raise TimeoutError("the call did not answer within a minute")


@pytest.fixture
def impatient() -> Iterator[None]:
    """While the block runs, a call that does not answer within a minute fails the test."""
    earlier = signal.signal(signal.SIGALRM, _alarmed)
    signal.setitimer(signal.ITIMER_REAL, 60.0, 60.0)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0.0)
        signal.signal(signal.SIGALRM, earlier)


@pytest.mark.parametrize(("tool", "broken", "at_fault", "reason"), UNREADABLE)
def test_an_argument_that_cannot_be_read_is_refused_as_a_schema_error_and_stores_nothing(
    caplog: pytest.LogCaptureFixture,
    impatient: None,
    rig: Rig,
    tag: str,
    tool: str,
    broken: dict[str, Any] | Callable[[str], dict[str, Any]],
    at_fault: str,
    reason: str,
) -> None:
    """Whatever is wrong with an argument, the caller is answered 400 with the argument named, and
    never an internal error; nothing reaches the store; and no exception escapes the tool."""
    actor = rig.admin if tool == "manage_realtime_poller" else rig.owner
    change = broken(tag) if callable(broken) else broken
    assets, streams, pollers = (
        _asset_ids(rig, rig.owner),
        _stream_ids(rig, rig.owner),
        _poller_ids(rig),
    )

    with caplog.at_level(logging.ERROR, logger="wsim.mcp.registry"):
        refused = _schema_error(
            rig, actor, tool, at_fault, reason, **{**a_valid_call(tool, tag), **change}
        )

    assert refused["error_code"] == NOT_VALID and refused["http_status"] == 400
    assert refused["message"].isprintable() and len(refused["message"]) < 1000
    assert not [record for record in caplog.records if record.name == "wsim.mcp.registry"]
    assert (_asset_ids(rig, rig.owner), _stream_ids(rig, rig.owner), _poller_ids(rig)) == (
        assets,
        streams,
        pollers,
    )


def test_an_argument_that_is_missing_or_of_the_wrong_shape_is_refused_and_named(
    rig: Rig, tag: str
) -> None:
    """Each argument an action cannot do without, and the shapes a document argument may not
    take: refused with the argument named and why."""
    for tool, sent, at_fault, reason in (
        ("ingest_data_asset", {"adapter": None}, "adapter", "missing_argument"),
        ("ingest_data_asset", {"asset_id": None}, "asset_id", "missing_argument"),
        ("ingest_data_asset", {"version": None}, "version", "missing_argument"),
        ("ingest_data_asset", {"binding_map": None}, "binding_map", "missing_argument"),
        ("ingest_data_asset", {"binding_map": "{}"}, "binding_map", "wrong_type"),
        ("ingest_data_asset", {"binding_map": []}, "binding_map", "wrong_type"),
        (
            "ingest_data_asset",
            {"binding_map": {"raw_to_node_id": {"a": 1}}},
            "binding_map",
            "malformed",
        ),
        ("ingest_data_asset", {"alignment_policy": "step_hold"}, "alignment_policy", "wrong_type"),
        ("ingest_data_asset", {"adapter": "vendor_excel_2003"}, "adapter", "not_one_of"),
        ("ingest_data_asset", {"asset_id": " "}, "asset_id", "empty"),
        ("manage_data_asset", {"action": None}, "action", "missing_argument"),
        ("manage_data_asset", {"action": True}, "action", "wrong_type"),
        ("manage_data_asset", {"action": "meta", "version": None}, "version", "missing_argument"),
        ("manage_realtime_stream", {"action": None}, "action", "missing_argument"),
        (
            "manage_realtime_stream",
            {"action": "push_events", "events": None},
            "events",
            "missing_argument",
        ),
        (
            "manage_realtime_stream",
            {"action": "push_events", "events": "an event"},
            "events",
            "wrong_type",
        ),
        (
            "manage_realtime_stream",
            {"action": "push_events", "events": {"event": 1}},
            "events",
            "wrong_type",
        ),
        (
            "manage_realtime_stream",
            {"action": "get", "stream_id": None, "events": None},
            "stream_id",
            "missing_argument",
        ),
        (
            "manage_realtime_stream",
            {"action": "get", "stream_id": " ", "events": None},
            "stream_id",
            "empty",
        ),
        (
            "manage_realtime_stream",
            {"action": "save", "stream_id": None, "config": None, "events": None},
            "config",
            "missing_argument",
        ),
        (
            "manage_realtime_stream",
            {
                "action": "save",
                "stream_id": None,
                "config": stream_config("s", source_kind="nope"),
                "events": None,
            },
            "config",
            "malformed",
        ),
        (
            "manage_realtime_poller",
            {"action": "delete", "poller_id": None, "config": None},
            "poller_id",
            "missing_argument",
        ),
        (
            "manage_realtime_poller",
            {"action": "save", "config": None},
            "config",
            "missing_argument",
        ),
    ):
        refused = _schema_error(
            rig,
            rig.admin if tool == "manage_realtime_poller" else rig.owner,
            tool,
            at_fault,
            reason,
            **{**a_valid_call(tool, tag), **sent},
        )
        assert at_fault in refused["message"]
    unknown = _schema_error(
        rig,
        rig.owner,
        "ingest_data_asset",
        "adapter",
        "not_one_of",
        **{**a_valid_call("ingest_data_asset", tag), "adapter": "vendor_excel_2003"},
    )
    assert unknown["details"]["allowed"] == ADAPTERS


def test_an_export_sent_both_ways_or_neither_way_is_refused(rig: Rig, tag: str) -> None:
    before = _asset_ids(rig, rig.owner)
    call = a_valid_call("ingest_data_asset", tag)

    both = _schema_error(
        rig,
        rig.owner,
        "ingest_data_asset",
        "content_base64",
        "ambiguous_argument",
        **{**call, "content_base64": base64.b64encode(b"timestamp,src_node_id\n").decode("ascii")},
    )
    neither = _schema_error(
        rig,
        rig.owner,
        "ingest_data_asset",
        "content",
        "missing_argument",
        **{**call, "content": None},
    )

    assert "content" in both["message"]
    assert "content_base64" in neither["message"]
    assert _asset_ids(rig, rig.owner) == before


@pytest.mark.parametrize(
    ("name", "reason"),
    [
        pytest.param("../secret", "not_a_file_name", id="parent-directory"),
        pytest.param("traces/walk.csv", "not_a_file_name", id="slash"),
        pytest.param("traces\\walk.csv", "not_a_file_name", id="backslash"),
        pytest.param("..", "not_a_file_name", id="two-dots"),
        pytest.param(".", "not_a_file_name", id="this-directory"),
        pytest.param(".csv", "not_a_file_name", id="nothing-before-the-suffix"),
        pytest.param("walk..csv", "not_a_file_name", id="two-dots-inside"),
        pytest.param("/etc/passwd", "not_a_file_name", id="an-absolute-path"),
        pytest.param("walk\x00.csv", "control_character", id="a-null-character"),
        pytest.param("walk\n.csv", "control_character", id="a-line-break"),
    ],
)
def test_a_file_name_that_names_a_place_and_not_a_file_is_refused(
    rig: Rig, tag: str, name: str, reason: str
) -> None:
    before = _asset_ids(rig, rig.owner)

    refused = _schema_error(
        rig,
        rig.owner,
        "ingest_data_asset",
        "filename",
        reason,
        **{**a_valid_call("ingest_data_asset", tag), "filename": name},
    )

    assert refused["message"].isprintable()
    assert _asset_ids(rig, rig.owner) == before


def test_a_file_name_may_be_no_longer_than_128_characters_and_may_not_be_blank(
    rig: Rig, tag: str
) -> None:
    call = a_valid_call("ingest_data_asset", tag)

    longest = _refusal(  # of the right length, and refused for what it holds and not for its name
        rig,
        rig.owner,
        "ingest_data_asset",
        NOT_VALID,
        400,
        **{**call, "content": "x", "filename": "w" * (LONGEST_FILENAME - 4) + ".csv"},
    )
    too_long = _schema_error(
        rig,
        rig.owner,
        "ingest_data_asset",
        "filename",
        "out_of_range",
        **{**call, "filename": "w" * (LONGEST_FILENAME - 3) + ".csv"},
    )

    assert longest["details"]["uri"] == "w" * (LONGEST_FILENAME - 4) + ".csv"
    assert too_long["details"]["maximum"] == LONGEST_FILENAME
    for blank in ("", " ", "\t"):
        _schema_error(
            rig,
            rig.owner,
            "ingest_data_asset",
            "filename",
            "empty",
            **{**call, "filename": blank},
        )


@pytest.mark.parametrize("encoded", ["not base64!", "aGVsbG8", "a", "====", "aGVs bG8!", "€"])
def test_text_that_is_not_base64_is_refused_as_such(rig: Rig, tag: str, encoded: str) -> None:
    before = _asset_ids(rig, rig.owner)

    _schema_error(
        rig,
        rig.owner,
        "ingest_data_asset",
        "content_base64",
        "not_base64",
        **{
            **a_valid_call("ingest_data_asset", tag),
            "content": None,
            "content_base64": encoded,
        },
    )

    assert _asset_ids(rig, rig.owner) == before


def test_a_refusal_of_an_action_that_cannot_be_written_can_itself_be_written(
    rig: Rig, tag: str
) -> None:
    """The envelope of a refusal is JSON text, written twice. An action that cannot be written
    as UTF-8 is refused like any other unknown one, naming what is allowed; the refusal itself
    is written back as text, with the action spelled out as an escape."""
    call = a_valid_call("manage_realtime_stream", tag)

    refused = _schema_error(
        rig,
        rig.owner,
        "manage_realtime_stream",
        "action",
        "not_one_of",
        **{**call, "action": "\ud800"},
    )

    assert refused["details"]["allowed"] == [
        "list",
        "save",
        "get",
        "push_events",
        "snapshot",
        "events",
        "rejections",
    ]
    assert refused["message"].isprintable()
