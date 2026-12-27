"""Export and verify frozen JSON Schemas generated from wsim.contracts models."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pydantic import BaseModel

from wsim.contracts.constellation import Constellation
from wsim.contracts.ipc import TickBatchRequest, TickBatchResponse
from wsim.contracts.models import (
    BuildPlan,
    CollectedDataAsset,
    EngineCapabilityManifest,
    ExperimentSpec,
    MaterializedIrArtifact,
    PluginManifest,
    RunManifest,
    ScenarioPreset,
    ScenarioSpec,
)
from wsim.contracts.realtime import RealtimeEventBatch
from wsim.contracts.twin import (
    AlgorithmBenchmarkResult,
    PlaybackFrame,
    TerminologyProfile,
    TwinSceneBundle,
    TwinVenue,
)

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS_DIR = ROOT / "schemas"

EXPORT_TARGETS: dict[str, type[BaseModel]] = {
    "engine_capability_manifest.schema.json": EngineCapabilityManifest,
    "scenario_spec.schema.json": ScenarioSpec,
    "scenario_preset.schema.json": ScenarioPreset,
    "plugin_manifest.schema.json": PluginManifest,
    "collected_data_asset.schema.json": CollectedDataAsset,
    "materialized_ir.schema.json": MaterializedIrArtifact,
    "build_plan.schema.json": BuildPlan,
    "run_manifest.schema.json": RunManifest,
    "experiment_spec.schema.json": ExperimentSpec,
    "tick_batch_request.schema.json": TickBatchRequest,
    "tick_batch_response.schema.json": TickBatchResponse,
    # The Digital Twin (ADR-0013)
    "twin_venue.schema.json": TwinVenue,
    "twin_scene_bundle.schema.json": TwinSceneBundle,
    "realtime_event_batch.schema.json": RealtimeEventBatch,
    "playback_frame.schema.json": PlaybackFrame,
    "algorithm_benchmark_result.schema.json": AlgorithmBenchmarkResult,
    "terminology_profile.schema.json": TerminologyProfile,
    # The satellites: a Constellation is a document apart from the ScenarioSpec, as a Twin Venue is
    # (ADR-0015)
    "constellation.schema.json": Constellation,
}


def render_schema(model: type[BaseModel]) -> str:
    schema = model.model_json_schema()
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Export or check frozen JSON Schemas.")
    parser.add_argument("--check", action="store_true", help="Fail if schemas/ drifts from models.")
    args = parser.parse_args()

    SCHEMAS_DIR.mkdir(parents=True, exist_ok=True)
    drifted: list[str] = []

    for filename, model in EXPORT_TARGETS.items():
        path = SCHEMAS_DIR / filename
        expected = render_schema(model)
        if args.check:
            if not path.exists() or path.read_text(encoding="utf-8") != expected:
                drifted.append(filename)
        else:
            path.write_text(expected, encoding="utf-8")

    if args.check and drifted:
        print(f"Schema drift detected: {', '.join(drifted)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
