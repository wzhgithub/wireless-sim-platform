// EngineCapabilityManifest: the versioned self-description of an engine build (ADR-0008).
//
// The manifest is derived entirely from the ModelFactory registry and the knob table below, so a
// primitive can never be exported without being instantiable or vice versa. Its JSON matches the
// frozen `EngineCapabilityManifest` model of `wsim.contracts.models` exactly (no extra members).
#pragma once

#include <array>
#include <span>
#include <string>
#include <string_view>

#include "json.hpp"
#include "model_factory.hpp"

namespace wsim::engine {

/// Semantic version of the capability contract this engine publishes.
inline constexpr std::string_view kEngineCapabilityApi = "1.0.0";

/// The ns-3 baseline whose spectrum / mobility / antenna semantics this engine tracks.
inline constexpr std::string_view kNs3BaselineId = "ns3-3.43-wsim-1";

/// The frozen `CpuArch` values, in enum order.
inline constexpr std::array<std::string_view, 4> kCpuArchs{"linux/arm64", "linux/amd64",
                                                           "darwin/x86_64", "darwin/arm64"};

/// One Control Knob the engine implements: its value schema, the target level it addresses, the
/// boundary a commit takes effect at, and the graphs that must be recomputed afterwards.
struct KnobDefinition {
    std::string_view knob_id;
    std::string_view target_level;
    std::string_view apply_boundary;
    std::array<std::string_view, 2> dirty_graphs;
    std::size_t dirty_graph_count;
    /// JSON Schema of the values the knob accepts.
    std::string_view value_schema;
};

/// Every Control Knob the engine implements, sorted by `knob_id`. The manifest exporter and the
/// runtime's knob handler both read this one table.
std::span<const KnobDefinition> knob_definitions() noexcept;

/// The `CpuArch` value of the platform this binary was compiled for.
std::string_view native_cpu_arch();

/// Whether `cpu_arch` is one of the frozen `CpuArch` values.
bool is_cpu_arch(std::string_view cpu_arch) noexcept;

/// The Engine Capability Manifest of `factory` as it would be reported by a build for `cpu_arch`.
/// @throws EngineError `ENGINE_VALIDATION_ERROR` when `cpu_arch` is not a frozen `CpuArch` value.
json::Value export_capability_manifest(const ModelFactory& factory, std::string_view cpu_arch);

}  // namespace wsim::engine
