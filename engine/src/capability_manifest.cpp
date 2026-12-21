#include "capability_manifest.hpp"

#include "errors.hpp"

namespace wsim::engine {

namespace {

constexpr std::string_view kBooleanSchema = R"JSON({"type": "boolean"})JSON";

}  // namespace

/// Every knob the engine implements, sorted by `knob_id`.
constexpr KnobDefinition kKnobs[] = {
    {"global.min_i_over_n_db", "global", "immediate_with_chunk_split",
     {"interference_graph", ""}, 1, R"JSON({"type": "number"})JSON"},
    {"node.sleep", "node", "next_frame_boundary", {"logical_graph", ""}, 1, kBooleanSchema},
    {"radio.center_freq_hz", "interface", "next_frame_boundary",
     {"interference_graph", "logical_graph"}, 2,
     R"JSON({"type": "number", "exclusiveMinimum": 0.0})JSON"},
    {"radio.tx_power_dbm", "interface", "next_tx_boundary", {"interference_graph", ""}, 1,
     R"JSON({"type": "number", "minimum": 0.0})JSON"},
    {"subnet.frame_duration_s", "subnet", "next_frame_boundary", {"logical_graph", ""}, 1,
     R"JSON({"type": "number", "exclusiveMinimum": 0.0})JSON"},
};

std::span<const KnobDefinition> knob_definitions() noexcept { return kKnobs; }

namespace {

/// Observable state fields a Control Policy Plugin may read through a `SimViewSnapshot`.
constexpr std::string_view kObservables = R"JSON({
  "interference_dbm": {"type": "number"},
  "queue_depth": {"type": "integer", "minimum": 0},
  "sinr_db": {"type": "number"}
})JSON";

json::Value knob_json(const KnobDefinition& knob) {
    json::Value dirty = json::Value::array();
    for (std::size_t index = 0; index < knob.dirty_graph_count; ++index) {
        dirty.push_back(knob.dirty_graphs[index]);
    }
    return json::Value::object_of({
        {"knob_id", knob.knob_id},
        {"target_level", knob.target_level},
        {"apply_boundary", knob.apply_boundary},
        {"dirty_graphs", std::move(dirty)},
        {"value_json_schema", json::Value::parse(knob.value_schema)},
    });
}

}  // namespace

std::string_view native_cpu_arch() {
#if defined(__linux__) && defined(__aarch64__)
    return "linux/arm64";
#elif defined(__linux__) && (defined(__x86_64__) || defined(_M_X64))
    return "linux/amd64";
#elif defined(__APPLE__) && defined(__aarch64__)
    return "darwin/arm64";
#elif defined(__APPLE__) && (defined(__x86_64__) || defined(_M_X64))
    return "darwin/x86_64";
#else
#error "wsim_engine has no frozen CpuArch value for this platform"
#endif
}

bool is_cpu_arch(std::string_view cpu_arch) noexcept {
    for (const std::string_view candidate : kCpuArchs) {
        if (candidate == cpu_arch) {
            return true;
        }
    }
    return false;
}

json::Value export_capability_manifest(const ModelFactory& factory, std::string_view cpu_arch) {
    if (!is_cpu_arch(cpu_arch)) {
        json::Value known = json::Value::array();
        for (const std::string_view candidate : kCpuArchs) {
            known.push_back(candidate);
        }
        throw EngineError(engine_error_code::kValidation,
                          "'" + std::string(cpu_arch) + "' is not a frozen CpuArch value",
                          json::Value::object_of({{"cpu_arch", cpu_arch},
                                                  {"supported", std::move(known)}}));
    }

    json::Value primitives = json::Value::array();
    for (const PrimitiveSpec* spec : factory.registry().all()) {
        primitives.push_back(json::Value::object_of({
            {"primitive_id", spec->primitive_id},
            {"category", primitive_category_name(spec->category)},
            {"version", spec->version},
            {"params_json_schema", spec->params_json_schema},
        }));
    }

    json::Value knobs = json::Value::array();
    for (const KnobDefinition& knob : knob_definitions()) {
        knobs.push_back(knob_json(knob));
    }

    return json::Value::object_of({
        {"engine_capability_api", kEngineCapabilityApi},
        {"ns3_baseline_id", kNs3BaselineId},
        {"cpu_arch", cpu_arch},
        {"supported_ir_versions",
         json::Value::parse(R"JSON({
  "antenna_gain_grid": "1.0",
  "channel_trace_tensor": "1.0",
  "discrete_event_stream": "1.0",
  "per_lookup_table": "1.0"
})JSON")},
        {"primitives", std::move(primitives)},
        {"observables", json::Value::parse(kObservables)},
        {"knobs", std::move(knobs)},
    });
}

}  // namespace wsim::engine
