// A BuildPlan turned into runtime objects.
//
// `BuiltScenario::build` is the only way a plan enters the engine. It
//
// * recomputes `build_plan_digest` over the canonical JSON of the plan, exactly as
//   `wsim.compiler.build_plan_digest_payload` defines it, and refuses a plan that does not
//   match, so a file edited after compilation never runs;
// * resolves every `{type, version, params}` model slot through the `ModelFactory`, validating
//   params against the published schema;
// * binds the Materialized IR artifacts the plan needs (a PER table by `per_table_ref`, and a
//   Materialized Plugin slot to the one artifact of the kind that slot consumes).
#pragma once

#include <cmath>
#include <cstdint>
#include <map>
#include <memory>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include "adjudication.hpp"
#include "ir_loader.hpp"
#include "json.hpp"
#include "model_factory.hpp"
#include "models.hpp"
#include "topology.hpp"

namespace wsim::engine {

/// A `{type, version, params}` model slot of a BuildPlan.
struct ModelSlot {
    std::string type;
    std::string version;
    json::Value params;
};

/// One Radio Interface of a node profile.
struct RadioSpec {
    std::string interface_id;
    double tx_power_dbm = 0.0;
    double band_center_hz = 0.0;
    double bandwidth_hz = 0.0;
    ChannelAuthorityMode channel_mode = ChannelAuthorityMode::PhysicalModel;
    std::shared_ptr<AntennaGain> antenna;
    /// `primitive_id` of a built-in antenna; empty when a Materialized IR supplies the pattern.
    std::string antenna_primitive_id;
    const MacBehavior* mac = nullptr;
    /// `ir_id` of the PER_LOOKUP_TABLE this interface adjudicates with, when it has one.
    std::optional<std::string> per_table_ref;
};

struct NodeSpec {
    std::string node_id;
    std::string role;
    Vec3 position;
    std::vector<std::string> subnet_ids;
    std::vector<RadioSpec> radios;
};

/// A traffic flow with its packet emission instants already resolved.
struct TrafficFlowSpec {
    std::string flow_id;
    std::string src_node_id;
    std::string dst_node_id;
    double start_s = 0.0;
    double stop_s = 0.0;
    std::int64_t packet_size_bytes = 0;
    std::int32_t mcs = 0;
    /// Ascending instants inside `[start_s, stop_s)`.
    std::vector<double> packet_times_s;
};

struct JammerSpec {
    std::string jammer_id;
    std::string node_id;
    std::string interface_id;
    double start_s = 0.0;
    std::optional<double> stop_s;
    const Waveform* waveform = nullptr;
};

struct FaultSpec {
    std::string fault_id;
    ControlScope scope;
    const FaultRule* rule = nullptr;
};

struct EnvironmentSpec {
    const PathLoss* propagation = nullptr;
    double noise_figure_db = 5.0;
    double ambient_psd_dbm_hz = -174.0;
};

/// `sha256_canonical` of a BuildPlan over everything that defines it, which is what
/// `wsim.compiler.compile_scenario` stores in `build_plan_digest`: the plan without its digest
/// and without the call-local `uri` and `cache_hit` of its Materialized IR artifacts.
std::string build_plan_digest_of(const json::Value& plan);

class BuiltScenario {
  public:
    /// Verify `plan` against its digest and resolve it.
    /// `irs` are the Materialized IR artifacts shipped with the run (none when null).
    /// @throws EngineError `ENGINE_VALIDATION_ERROR` for a digest mismatch, an unknown model, a
    /// slot no artifact backs, or a scenario this runtime cannot execute; `ENGINE_UNSUPPORTED`
    /// for a model kind only the ns-3-linked runtime provides.
    static BuiltScenario build(const json::Value& plan, const IrStore* irs, const ModelFactory& factory);

    double duration_s() const noexcept { return duration_s_; }
    std::int64_t base_seed() const noexcept { return base_seed_; }
    const EnvironmentSpec& environment() const noexcept { return environment_; }
    const InterferencePruning& interference_pruning() const noexcept { return pruning_; }
    const std::vector<NodeSpec>& nodes() const noexcept { return nodes_; }
    const std::vector<LogicalLinkSpec>& logical_links() const noexcept { return links_; }
    const std::vector<TrafficFlowSpec>& traffic_flows() const noexcept { return flows_; }
    const std::vector<JammerSpec>& jammers() const noexcept { return jammers_; }
    const std::vector<FaultSpec>& faults() const noexcept { return faults_; }
    /// The measured channel tensor, when the run shipped exactly one.
    const ChannelTraceTensor* channel_trace() const noexcept { return channel_trace_.get(); }
    /// PER tables by `ir_id`.
    const PerLookupTable* per_table(const std::string& ir_id) const;

    /// What a PER lookup below its table's SNR range does: the scenario allows clamping when any
    /// of its data bindings does (the compiler grades such a scenario as extrapolated).
    PerLookupTable::OutOfRangePolicy per_below_range() const noexcept { return per_below_range_; }

    /// Exponent of the log-distance propagation model (3.0 unless the model slot says otherwise).
    double propagation_exponent() const noexcept { return propagation_exponent_; }
    /// Reference distance in metres of the log-distance propagation model.
    double propagation_reference_distance_m() const noexcept { return propagation_reference_distance_m_; }

    /// The adjudication chain for this scenario's environment and channel data.
    UnifiedPerPacketAdjudicationChain adjudication_chain() const;

  private:
    BuiltScenario() = default;

    double duration_s_ = 0.0;
    std::int64_t base_seed_ = 0;
    EnvironmentSpec environment_;
    InterferencePruning pruning_;
    std::vector<NodeSpec> nodes_;
    std::vector<LogicalLinkSpec> links_;
    std::vector<TrafficFlowSpec> flows_;
    std::vector<JammerSpec> jammers_;
    std::vector<FaultSpec> faults_;
    /// Keeps every model instance, antenna grid and reader alive for the run.
    std::vector<std::unique_ptr<EngineModel>> models_;
    std::vector<std::shared_ptr<AntennaGain>> antenna_grids_;
    std::map<std::string, PerLookupTable, std::less<>> per_tables_;
    std::unique_ptr<ChannelTraceTensor> channel_trace_;
    PerLookupTable::OutOfRangePolicy per_below_range_ = PerLookupTable::OutOfRangePolicy::FailFast;
    double propagation_exponent_ = 3.0;
    double propagation_reference_distance_m_ = 1.0;
};

}  // namespace wsim::engine
