"""Black-box contract baseline tests for wsim.contracts and frozen SQLite DDL."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from wsim.contracts import (
    DB_SCHEMA_PATH,
    ApplyBoundary,
    ChannelAuthorityMode,
    ControlKnobSpec,
    CpuArch,
    DirtyGraphKind,
    EngineCapabilityManifest,
    EnvironmentSpec,
    HeterogeneousNodeSpec,
    KnobTargetLevel,
    MaterializedIrKind,
    ModelSpecRef,
    NodeProfile,
    NodeRole,
    PrimitiveCategory,
    PrimitiveSchema,
    RadioInterfaceSpec,
    ScenarioSpec,
    sha256_canonical,
)
from wsim.contracts.enums import LoadLevel

SCHEMAS_DIR = Path(__file__).resolve().parents[1] / "schemas"


def test_canonical_digest_independent_of_dict_insertion_order() -> None:
    a = {"b": 1, "a": {"y": 2, "x": 3}}
    b = {"a": {"x": 3, "y": 2}, "b": 1}
    assert sha256_canonical(a) == sha256_canonical(b)


def test_engine_capability_manifest_validates_against_exported_schema() -> None:
    manifest = EngineCapabilityManifest(
        engine_capability_api="1.0.0",
        ns3_baseline_id="ns3-3.43-wsim-1",
        cpu_arch=CpuArch.LINUX_AMD64,
        supported_ir_versions={
            MaterializedIrKind.ANTENNA_GAIN_GRID: "1.0",
            MaterializedIrKind.CHANNEL_TRACE_TENSOR: "1.0",
            MaterializedIrKind.PER_LOOKUP_TABLE: "1.0",
            MaterializedIrKind.DISCRETE_EVENT_STREAM: "1.0",
        },
        primitives=(
            PrimitiveSchema(
                primitive_id="mac.tdma.v1",
                category=PrimitiveCategory.MAC,
                version="1.0.0",
                params_json_schema={"type": "object"},
            ),
        ),
        observables={"sinr_db": {"type": "number"}},
        knobs=(
            ControlKnobSpec(
                knob_id="radio.center_freq_hz",
                value_json_schema={"type": "number", "minimum": 1e6},
                target_level=KnobTargetLevel.INTERFACE,
                apply_boundary=ApplyBoundary.NEXT_TX_BOUNDARY,
                dirty_graphs=(DirtyGraphKind.INTERFERENCE_GRAPH,),
            ),
        ),
    )
    schema = json.loads(
        (SCHEMAS_DIR / "engine_capability_manifest.schema.json").read_text(encoding="utf-8")
    )
    jsonschema.validate(instance=manifest.model_dump(mode="json"), schema=schema)


def test_scenario_spec_round_trip_and_schema_validation() -> None:
    spec = ScenarioSpec(
        scenario_id="smoke-64",
        duration_s=10.0,
        environment=EnvironmentSpec(
            propagation=ModelSpecRef(type="prop.log_distance.v1", version="1.0.0"),
        ),
        node_profiles={
            "term": NodeProfile(
                profile_id="term",
                role=NodeRole.TERMINAL,
                mobility=ModelSpecRef(type="mob.static.v1", version="1.0.0"),
                interfaces=(
                    RadioInterfaceSpec(
                        interface_id="rf0",
                        band_center_hz=2.4e9,
                        bandwidth_hz=20e6,
                        tx_power_dbm=20.0,
                        antenna=ModelSpecRef(type="ant.isotropic.v1", version="1.0.0"),
                        protocol_stack=ModelSpecRef(type="mac.tdma.v1", version="1.0.0"),
                        channel_mode=ChannelAuthorityMode.PHYSICAL_MODEL,
                    ),
                ),
            )
        },
        nodes={
            "n0": HeterogeneousNodeSpec(node_id="n0", profile_id="term", subnet_ids=("s0",)),
        },
    )
    restored = ScenarioSpec.model_validate_json(spec.model_dump_json())
    assert restored == spec
    schema = json.loads((SCHEMAS_DIR / "scenario_spec.schema.json").read_text(encoding="utf-8"))
    jsonschema.validate(instance=spec.model_dump(mode="json"), schema=schema)


def test_sqlite_ddl_enforces_foreign_keys_and_unique_constraints() -> None:
    conn = sqlite3.connect(":memory:")
    conn.executescript(DB_SCHEMA_PATH.read_text(encoding="utf-8"))

    tables = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    assert {
        "assets",
        "presets",
        "plugins",
        "materialization_cache",
        "build_plans",
        "experiments",
        "runs",
        "jobs",
        "users",
        "access_tokens",
        "sessions",
        "audit_records",
    }.issubset(tables)

    # The jobs table carries the submitting user, nullable for pre-console jobs.
    job_columns = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
    assert "submitted_by_user_id" in job_columns

    # So does the experiments table: an experiment is attributed to the user whose job produced it.
    experiment_columns = {row[1] for row in conn.execute("PRAGMA table_info(experiments)")}
    assert "submitted_by_user_id" in experiment_columns

    # Foreign key enforcement: inserting a run referencing a missing build_plan must fail
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """
            INSERT INTO runs (
                run_id, build_plan_digest, cpu_arch, replay_mode,
                status, termination_reason, confidence_level, manifest_json
            ) VALUES ('r1', 'missing_digest', 'linux/amd64', 'live_reexec',
                      'succeeded', 'completed', 'model_assumption', '{}')
            """
        )

    # Foreign key enforcement: a job's submitting user must exist
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """
            INSERT INTO jobs (
                job_id, idempotency_key, job_kind, status, submitted_by_user_id
            ) VALUES ('j0', 'idem-0', 'single_run', 'pending', 'missing-user')
            """
        )

    # Unique idempotency_key enforcement on jobs
    conn.execute(
        """
        INSERT INTO jobs (job_id, idempotency_key, job_kind, status)
        VALUES ('j1', 'idem-1', 'single_run', 'pending')
        """
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            """
            INSERT INTO jobs (job_id, idempotency_key, job_kind, status)
            VALUES ('j2', 'idem-1', 'single_run', 'pending')
            """
        )

    # Usernames are unique without regard to case
    conn.execute("INSERT INTO users (user_id, username, password_hash) VALUES ('u1', 'Alice', 'h')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO users (user_id, username, password_hash) VALUES ('u2', 'ALICE', 'h')"
        )

    # Access tokens belong to an existing user and are uniquely named by their hash
    conn.execute(
        "INSERT INTO access_tokens (token_id, user_id, token_hash, name)"
        " VALUES ('t1', 'u1', ?, 'cli')",
        ("a" * 64,),
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO access_tokens (token_id, user_id, token_hash, name)"
            " VALUES ('t2', 'missing-user', ?, 'cli')",
            ("b" * 64,),
        )

    # Audit records are append-only at the database level: no UPDATE, no DELETE
    conn.execute("INSERT INTO audit_records (action, outcome) VALUES ('sign_in', 'failure')")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("UPDATE audit_records SET outcome='success'")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM audit_records")
    assert conn.execute("SELECT outcome FROM audit_records").fetchone()[0] == "failure"

    # The submitting user of an experiment must exist, as a job's must
    conn.execute(
        "INSERT INTO experiments (experiment_id, scenario_ref, status, spec_json,"
        " submitted_by_user_id) VALUES ('e1', 's@1.0.0', 'succeeded', '{}', 'u1')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO experiments (experiment_id, scenario_ref, status, spec_json,"
            " submitted_by_user_id) VALUES ('e2', 's@1.0.0', 'succeeded', '{}', 'missing-user')"
        )

    # An asset's owner must exist: an asset ingested from the command line has none, and
    # the Web Console's uploader is a registered user
    asset_columns = {row[1] for row in conn.execute("PRAGMA table_info(assets)")}
    assert "owner_user_id" in asset_columns
    conn.execute(
        "INSERT INTO assets (asset_id, version, kind, sha256, uri, metadata_json,"
        " owner_user_id)"
        " VALUES ('asset-1', '1.0.0', 'link_loss_or_snr', ?, 'objects/assets/a.parquet', '{}',"
        " 'u1')",
        ("c" * 64,),
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO assets (asset_id, version, kind, sha256, uri, metadata_json,"
            " owner_user_id)"
            " VALUES ('asset-2', '1.0.0', 'link_loss_or_snr', ?, 'objects/assets/b.parquet',"
            " '{}', 'missing-user')",
            ("d" * 64,),
        )

    conn.close()


def test_upgrade_schema_attributes_experiments_on_a_database_from_an_earlier_release() -> None:
    """A database created before the console's experiment attribution reaches the current schema.

    The schema file only creates missing tables, so the new ``experiments.submitted_by_user_id``
    column reaches an existing database through the store's upgrade step — which must also create
    the column's index, since the column exists only after the ``ALTER TABLE``.
    """
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(
        """
        CREATE TABLE users (
            user_id TEXT PRIMARY KEY,
            username TEXT NOT NULL COLLATE NOCASE UNIQUE,
            password_hash TEXT NOT NULL,
            is_admin INTEGER NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        );
        CREATE TABLE jobs (
            job_id TEXT PRIMARY KEY,
            idempotency_key TEXT NOT NULL UNIQUE,
            job_kind TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        );
        CREATE TABLE experiments (
            experiment_id TEXT PRIMARY KEY,
            scenario_ref TEXT NOT NULL,
            status TEXT NOT NULL,
            spec_json TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
        );
        """
    )

    from wsim.store.identity import upgrade_schema

    upgrade_schema(conn)

    for table in ("jobs", "experiments"):
        columns = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        assert "submitted_by_user_id" in columns, table
    index_names = {
        row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='index'")
    }
    assert {"idx_jobs_submitted_by", "idx_experiments_submitted_by"}.issubset(index_names)

    # The added column enforces its foreign key, as it does in a database of the current schema
    conn.execute("INSERT INTO users (user_id, username, password_hash) VALUES ('u1', 'alice', 'h')")
    conn.execute(
        "INSERT INTO experiments (experiment_id, scenario_ref, status, spec_json,"
        " submitted_by_user_id) VALUES ('e1', 's@1.0.0', 'succeeded', '{}', 'u1')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO experiments (experiment_id, scenario_ref, status, spec_json,"
            " submitted_by_user_id) VALUES ('e2', 's@1.0.0', 'succeeded', '{}', 'missing-user')"
        )
    conn.close()


def _scenario_without_traffic(**fields: Any) -> ScenarioSpec:
    """The smallest valid scenario, with ``fields`` overriding its sections."""
    sections: dict[str, Any] = {
        "scenario_id": "load-level",
        "duration_s": 1.0,
        "environment": EnvironmentSpec(
            propagation=ModelSpecRef(type="prop.log_distance.v1", version="1.0.0"),
        ),
        "node_profiles": {
            "term": NodeProfile(
                profile_id="term",
                role=NodeRole.TERMINAL,
                mobility=ModelSpecRef(type="mob.static.v1", version="1.0.0"),
                interfaces=(
                    RadioInterfaceSpec(
                        interface_id="rf0",
                        band_center_hz=2.4e9,
                        bandwidth_hz=20e6,
                        tx_power_dbm=20.0,
                        antenna=ModelSpecRef(type="ant.isotropic.v1", version="1.0.0"),
                        protocol_stack=ModelSpecRef(type="mac.tdma.v1", version="1.0.0"),
                    ),
                ),
            )
        },
        "nodes": {"n0": HeterogeneousNodeSpec(node_id="n0", profile_id="term")},
    }
    sections.update(fields)
    return ScenarioSpec(**sections)


def test_a_scenario_states_its_load_level_or_leaves_it_unstated() -> None:
    """``load_level`` is the ``Load Level`` a scenario's traffic was built for (Q37): within
    capacity, at the edge, or over it. A scenario that says nothing about it is unstated, since the
    engine does not measure it; any other word is refused; and the exported schema says the same."""
    assert _scenario_without_traffic().load_level is None
    for level in LoadLevel:
        spec = _scenario_without_traffic(load_level=level)
        assert spec.load_level is level
        assert ScenarioSpec.model_validate_json(spec.model_dump_json()) == spec
    with pytest.raises(ValueError):
        _scenario_without_traffic(load_level="busy")
    schema = json.loads((SCHEMAS_DIR / "scenario_spec.schema.json").read_text(encoding="utf-8"))
    jsonschema.validate(
        instance=_scenario_without_traffic(load_level=LoadLevel.AT_THE_EDGE).model_dump(
            mode="json"
        ),
        schema=schema,
    )
    assert schema["properties"]["load_level"]["default"] is None
    assert schema["$defs"]["LoadLevel"]["enum"] == [level.value for level in LoadLevel]
