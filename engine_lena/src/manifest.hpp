// manifest.hpp — the Engine Capability Manifest of the ns-3 + 5G-LENA engine.
//
// The manifest has the frozen form of wsim.contracts.EngineCapabilityManifest and declares only
// what the engine really has: the platform refuses a scenario that names anything else before a
// run starts. The primitives the engine shares with the Python engine — the two ways a node
// moves, the isotropic antenna and the two kinds of traffic — carry the parameter schemas of the
// Python engine's manifest, so that one scenario means the same on both.
//
// This file depends on the C++ standard library only, like protocol.hpp.

#pragma once

#include <string>

#include "protocol.hpp"

namespace wsim_lena::manifest {

/// The Engine Capability Manifest of this engine build.
///
/// ``cpu_arch`` is one of the two architectures the image is built for, as the platform names
/// it, and ``lena_version`` the release of 5G-LENA the engine was built from.
inline Json capability_manifest(const std::string& cpu_arch, const std::string& lena_version) {
  Json manifest = Json::parse(R"JSON({
    "engine_capability_api": "1.1.0",
    "ns3_baseline_id": "ns3-5g-lena",
    "cpu_arch": "",
    "supported_ir_versions": {},
    "primitives": [
      {
        "primitive_id": "mob.static.v1",
        "category": "mobility",
        "version": "1.0.0",
        "params_json_schema": {
          "type": "object", "properties": {}, "required": [], "additionalProperties": false
        }
      },
      {
        "primitive_id": "mob.linear.v1",
        "category": "mobility",
        "version": "1.0.0",
        "params_json_schema": {
          "type": "object",
          "properties": {
            "velocity_mps": {"type": "array", "items": {"type": "number"}, "minItems": 3, "maxItems": 3}
          },
          "required": ["velocity_mps"],
          "additionalProperties": false
        }
      },
      {
        "primitive_id": "ant.isotropic.v1",
        "category": "antenna",
        "version": "1.0.0",
        "params_json_schema": {
          "type": "object", "properties": {}, "required": [], "additionalProperties": false
        }
      },
      {
        "primitive_id": "prop.nr_38901.v1",
        "category": "channel",
        "version": "1.0.0",
        "params_json_schema": {
          "type": "object",
          "properties": {
            "scenario": {"type": "string", "enum": ["UMa", "UMi", "RMa"]},
            "scheduler": {"type": "string", "enum": ["RR", "PF", "MR"]},
            "hysteresis_db": {"type": "number", "minimum": -15, "maximum": 15},
            "time_to_trigger_s": {"type": "number", "minimum": 0},
            "handover_min_time_of_stay_s": {"type": "number", "minimum": 0}
          },
          "required": [],
          "additionalProperties": false
        }
      },
      {
        "primitive_id": "mac.nr_ofdma.v1",
        "category": "mac",
        "version": "1.0.0",
        "params_json_schema": {
          "type": "object", "properties": {}, "required": [], "additionalProperties": false
        }
      },
      {
        "primitive_id": "traffic.cbr.v1",
        "category": "traffic",
        "version": "1.0.0",
        "params_json_schema": {
          "type": "object",
          "properties": {"rate_pps": {"type": "number", "exclusiveMinimum": 0}},
          "required": ["rate_pps"],
          "additionalProperties": false
        }
      },
      {
        "primitive_id": "traffic.poisson.v1",
        "category": "traffic",
        "version": "1.0.0",
        "params_json_schema": {
          "type": "object",
          "properties": {"rate_pps": {"type": "number", "exclusiveMinimum": 0}},
          "required": ["rate_pps"],
          "additionalProperties": false
        }
      }
    ],
    "observables": {
      "serving_cell_id": {"type": "integer", "description": "Cell of the station that serves a terminal."},
      "sinr_db": {"type": "number", "description": "SINR of the latest downlink transport block a terminal received."},
      "tx_power_dbm": {"type": "number", "description": "Transmit power of the node's radio interface."}
    },
    "knobs": [
      {
        "knob_id": "radio.tx_power_dbm",
        "value_json_schema": {"type": "number"},
        "target_level": "interface",
        "apply_boundary": "next_tx_boundary",
        "dirty_graphs": ["interference_graph"]
      },
      {
        "knob_id": "handover.hysteresis_db",
        "value_json_schema": {"type": "number", "minimum": -15, "maximum": 15},
        "target_level": "global",
        "apply_boundary": "immediate_with_chunk_split",
        "dirty_graphs": []
      },
      {
        "knob_id": "handover.time_to_trigger_s",
        "value_json_schema": {"type": "number", "minimum": 0},
        "target_level": "global",
        "apply_boundary": "immediate_with_chunk_split",
        "dirty_graphs": []
      },
      {
        "knob_id": "handover.min_time_of_stay_s",
        "value_json_schema": {"type": "number", "minimum": 0},
        "target_level": "global",
        "apply_boundary": "immediate_with_chunk_split",
        "dirty_graphs": []
      }
    ]
  })JSON");
  manifest.set("cpu_arch", cpu_arch);
  manifest.set("ns3_baseline_id", "ns3-5g-lena-" + lena_version);
  return manifest;
}

}  // namespace wsim_lena::manifest
