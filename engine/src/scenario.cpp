#include "scenario.hpp"

#include <algorithm>
#include <utility>

#include "capability_manifest.hpp"
#include "errors.hpp"
#include "sha256.hpp"

namespace wsim::engine {

namespace {

namespace error = engine_error_code;
using json::Value;

[[noreturn]] void plan_error(std::string message, Value details) {
    throw EngineError(error::kValidation, "invalid BuildPlan: " + message, std::move(details));
}

[[noreturn]] void unsupported(std::string message, Value details) {
    throw EngineError(error::kUnsupported, std::move(message), std::move(details));
}

double number(const Value& object, std::string_view key) { return object.at(key).as_number(); }
std::int64_t integer(const Value& object, std::string_view key) { return object.at(key).as_integer(); }
const std::string& text(const Value& object, std::string_view key) { return object.at(key).as_string(); }
bool boolean(const Value& object, std::string_view key) { return object.at(key).as_bool(); }

/// A `{type, version, params}` model slot; a missing `params` is an empty object.
ModelSlot read_slot(const Value& value, std::string_view where) {
    if (!value.is_object() || value.find("type") == nullptr || value.find("version") == nullptr) {
        plan_error(std::string(where) + " is not a {type, version, params} model slot",
                   Value::object_of({{"where", where}}));
    }
    ModelSlot slot;
    slot.type = text(value, "type");
    slot.version = text(value, "version");
    const Value* params = value.find("params");
    slot.params = params == nullptr || params->is_null() ? Value::object() : *params;
    return slot;
}

std::vector<double> number_array(const Value& value, std::string_view where) {
    std::vector<double> numbers;
    for (const Value& item : value.as_array()) {
        numbers.push_back(item.as_number());
    }
    if (numbers.size() != 3) {
        plan_error(std::string(where) + " must hold three numbers", Value::object_of({{"where", where}}));
    }
    return numbers;
}

/// The one artifact of `kind` that a Materialized Plugin slot consumes.
const IrArtifact* unique_artifact(const IrStore* irs, IrKind kind, std::string_view slot_type,
                                  std::string_view where) {
    if (irs == nullptr) {
        plan_error(std::string(where) + " references Materialized Plugin '" + std::string(slot_type) +
                       "', but the run ships no Materialized IR",
                   Value::object_of({{"where", where}, {"required_ir_kind", ir_kind_name(kind)}}));
    }
    const std::vector<const IrArtifact*> candidates = irs->of_kind(kind);
    if (candidates.empty()) {
        plan_error(std::string(where) + " references Materialized Plugin '" + std::string(slot_type) +
                       "', but the run ships no " + std::string(ir_kind_name(kind)) + " artifact",
                   Value::object_of({{"where", where}, {"required_ir_kind", ir_kind_name(kind)}}));
    }
    if (candidates.size() > 1) {
        // BuildPlan does not record which artifact a slot consumed, so two artifacts of the same
        // kind cannot be told apart: fail closed instead of guessing.
        Value ids = Value::array();
        for (const IrArtifact* candidate : candidates) {
            ids.push_back(candidate->info.ir_id);
        }
        plan_error(std::string(where) + " references Materialized Plugin '" + std::string(slot_type) +
                       "', but the run ships several " + std::string(ir_kind_name(kind)) +
                       " artifacts and the BuildPlan does not say which one this slot uses",
                   Value::object_of({{"where", where}, {"candidates", std::move(ids)}}));
    }
    return candidates.front();
}

}  // namespace

std::string_view channel_authority_name(ChannelAuthorityMode mode) noexcept {
    switch (mode) {
        case ChannelAuthorityMode::PhysicalModel:
            return "physical_model";
        case ChannelAuthorityMode::MeasuredLossTrace:
            return "measured_loss_trace";
        case ChannelAuthorityMode::MeasuredSinrTrace:
            return "measured_sinr_trace";
    }
    return "";
}

std::optional<ChannelAuthorityMode> channel_authority_from_name(std::string_view name) noexcept {
    for (const ChannelAuthorityMode mode : {ChannelAuthorityMode::PhysicalModel,
                                            ChannelAuthorityMode::MeasuredLossTrace,
                                            ChannelAuthorityMode::MeasuredSinrTrace}) {
        if (channel_authority_name(mode) == name) {
            return mode;
        }
    }
    return std::nullopt;
}

const PerLookupTable* BuiltScenario::per_table(const std::string& ir_id) const {
    const auto found = per_tables_.find(ir_id);
    return found == per_tables_.end() ? nullptr : &found->second;
}

UnifiedPerPacketAdjudicationChain BuiltScenario::adjudication_chain() const {
    UnifiedPerPacketAdjudicationChain::Settings settings;
    settings.propagation = environment_.propagation;
    settings.channel_trace = channel_trace();
    settings.noise_figure_db = environment_.noise_figure_db;
    settings.ambient_psd_dbm_hz = environment_.ambient_psd_dbm_hz;
    settings.per_below_range = per_below_range_;
    return UnifiedPerPacketAdjudicationChain(settings);
}

std::string build_plan_digest_of(const json::Value& plan) {
    Value payload = plan;
    payload.as_object().erase("build_plan_digest");
    if (Value* artifacts = payload.find("materialized_irs");
        artifacts != nullptr && artifacts->is_array()) {
        for (Value& artifact : artifacts->as_array()) {
            artifact.as_object().erase("uri");
            artifact.as_object().erase("cache_hit");
        }
    }
    return sha256_hex(json::canonical(payload));
}

BuiltScenario BuiltScenario::build(const json::Value& plan, const IrStore* irs,
                                   const ModelFactory& factory) {
    if (!plan.is_object() || plan.find("expanded_scenario") == nullptr ||
        plan.find("build_plan_digest") == nullptr) {
        plan_error("the document is not a BuildPlan (it lacks 'expanded_scenario' and/or 'build_plan_digest')",
                   Value::object());
    }
    const std::string& declared = text(plan, "build_plan_digest");
    const std::string recomputed = build_plan_digest_of(plan);
    if (declared != recomputed) {
        plan_error("build_plan_digest mismatch: the plan file does not hash to the digest it was compiled with",
                   Value::object_of({{"declared", declared}, {"recomputed", recomputed}}));
    }
    if (const Value* api = plan.find("engine_capability_api");
        api != nullptr && api->as_string() != kEngineCapabilityApi) {
        plan_error("the plan targets engine capability API '" + api->as_string() +
                       "', but this engine provides '" + std::string(kEngineCapabilityApi) + "'",
                   Value::object_of({{"plan_api", api->as_string()}, {"engine_api", kEngineCapabilityApi}}));
    }

    BuiltScenario scenario;
    const Value& spec = plan.at("expanded_scenario");
    scenario.duration_s_ = number(spec, "duration_s");
    scenario.base_seed_ = integer(spec, "base_seed");
    scenario.environment_.noise_figure_db = number(spec.at("environment"), "noise_figure_db");
    scenario.environment_.ambient_psd_dbm_hz = number(spec.at("environment"), "ambient_psd_dbm_hz");

    const auto primitive = [&](const Value& value, PrimitiveCategory category,
                               std::string_view where) -> EngineModel& {
        const ModelSlot slot = read_slot(value, where);
        // `require` rejects a slot that names no registered primitive.
        const PrimitiveSpec& registered = factory.require(slot.type, slot.version);
        if (registered.category != category) {
            plan_error(std::string(where) + " references '" + slot.type + "', which is a " +
                           std::string(primitive_category_name(registered.category)) +
                           " primitive where a " + std::string(primitive_category_name(category)) +
                           " is required",
                       Value::object_of({{"where", where}, {"model_type", slot.type}}));
        }
        std::unique_ptr<EngineModel> model = factory.create(slot.type, slot.version, slot.params);
        EngineModel& reference = *model;
        scenario.models_.push_back(std::move(model));
        return reference;
    };
    const auto is_primitive = [&](const Value& value) {
        const ModelSlot slot = read_slot(value, "slot");
        return factory.registry().find(slot.type, slot.version) != nullptr;
    };

    try {
        // ---- environment -------------------------------------------------------
        const Value& propagation_slot = spec.at("environment").at("propagation");
        if (!is_primitive(propagation_slot)) {
            const ModelSlot slot = read_slot(propagation_slot, "environment.propagation");
            unsupported("environment.propagation references Materialized Plugin '" + slot.type +
                            "'; the runtime takes measured channels from a channel_trace_tensor "
                            "through the MEASURED_LOSS_TRACE / MEASURED_SINR_TRACE Channel "
                            "Authority Modes instead",
                        Value::object_of({{"model_type", slot.type}}));
        }
        scenario.environment_.propagation = &as_role<PathLoss>(
            primitive(propagation_slot, PrimitiveCategory::Channel, "environment.propagation"));
        if (const Value* exponent = propagation_slot.find("params");
            exponent != nullptr && exponent->is_object()) {
            if (const Value* value = exponent->find("exponent"); value != nullptr && value->is_number()) {
                scenario.propagation_exponent_ = value->as_number();
            }
            if (const Value* value = exponent->find("reference_distance_m");
                value != nullptr && value->is_number()) {
                scenario.propagation_reference_distance_m_ = value->as_number();
            }
        }

        // A data binding that clamps out-of-range lookups lets PER lookups clamp as well.
        if (const Value* bindings = spec.find("data_bindings");
            bindings != nullptr && bindings->is_array()) {
            for (const Value& binding : bindings->as_array()) {
                if (const Value* policy = binding.find("alignment");
                    policy != nullptr && policy->find("out_of_range_policy") != nullptr &&
                    policy->at("out_of_range_policy").as_string() == "clamp_unscaled") {
                    scenario.per_below_range_ = PerLookupTable::OutOfRangePolicy::ClampUnscaled;
                }
            }
        }

        // ---- interference pruning ----------------------------------------------
        const Value& pruning = spec.at("interference_pruning");
        scenario.pruning_.require_band_overlap = boolean(pruning, "require_band_overlap");
        scenario.pruning_.min_i_over_n_db = number(pruning, "min_i_over_n_db");
        if (const Value* floor = pruning.find("min_rx_interference_dbm"); !floor->is_null()) {
            scenario.pruning_.min_rx_interference_dbm = floor->as_number();
        }
        if (const Value* range = pruning.find("max_distance_m"); !range->is_null()) {
            scenario.pruning_.max_distance_m = range->as_number();
        }

        // ---- node profiles ------------------------------------------------------
        struct Profile {
            std::string role;
            std::vector<RadioSpec> radios;
        };
        std::map<std::string, Profile, std::less<>> profiles;
        bool needs_channel_trace = false;
        for (const auto& [profile_id, profile_value] : spec.at("node_profiles").as_object()) {
            const std::string mobility_where = "node_profiles['" + profile_id + "'].mobility";
            if (!is_primitive(profile_value.at("mobility"))) {
                unsupported(mobility_where + " references a Materialized Plugin; this runtime places nodes from their static positions",
                            Value::object_of({{"where", mobility_where}}));
            }
            if (!as_role<Mobility>(primitive(profile_value.at("mobility"), PrimitiveCategory::Mobility,
                                             mobility_where))
                     .is_static()) {
                unsupported("'" + mobility_where + "' is not a static mobility model; this runtime only places static nodes",
                            Value::object_of({{"where", mobility_where}}));
            }
            Profile profile;
            profile.role = text(profile_value, "role");
            for (const Value& interface : profile_value.at("interfaces").as_array()) {
                const std::string base = "node_profiles['" + profile_id + "'].interfaces['" +
                                         text(interface, "interface_id") + "']";
                RadioSpec radio;
                radio.interface_id = text(interface, "interface_id");
                radio.tx_power_dbm = number(interface, "tx_power_dbm");
                radio.band_center_hz = number(interface, "band_center_hz");
                radio.bandwidth_hz = number(interface, "bandwidth_hz");
                const std::string mode_name = text(interface, "channel_mode");
                const auto mode = channel_authority_from_name(mode_name);
                if (!mode.has_value()) {
                    plan_error(base + " declares unknown channel_mode '" + mode_name + "'",
                               Value::object_of({{"where", base}, {"channel_mode", mode_name}}));
                }
                radio.channel_mode = *mode;
                needs_channel_trace = needs_channel_trace || *mode != ChannelAuthorityMode::PhysicalModel;

                // Antenna: a built-in primitive, or an ANTENNA_GAIN_GRID a Materialized Plugin produced.
                const Value& antenna_slot = interface.at("antenna");
                if (is_primitive(antenna_slot)) {
                    EngineModel& model = primitive(antenna_slot, PrimitiveCategory::Antenna, base + ".antenna");
                    radio.antenna = std::shared_ptr<AntennaGain>(&as_role<AntennaGain>(model), [](AntennaGain*) {});
                    radio.antenna_primitive_id = model.primitive_id();
                } else {
                    const ModelSlot slot = read_slot(antenna_slot, base + ".antenna");
                    const IrArtifact* artifact =
                        unique_artifact(irs, IrKind::AntennaGainGrid, slot.type, base + ".antenna");
                    auto grid = std::make_shared<AntennaGainGrid>(artifact->table);
                    radio.antenna = grid;
                    scenario.antenna_grids_.push_back(std::move(grid));
                }

                // Protocol stack: only a built-in MAC primitive; the runtime has no stack-less path.
                const Value& stack_slot = interface.at("protocol_stack");
                if (!is_primitive(stack_slot)) {
                    const ModelSlot slot = read_slot(stack_slot, base + ".protocol_stack");
                    unsupported(base + ".protocol_stack references Materialized Plugin '" + slot.type +
                                    "'; protocol stacks are Engine Primitives (ADR-0001)",
                                Value::object_of({{"where", base + ".protocol_stack"}}));
                }
                EngineModel& mac = primitive(stack_slot, PrimitiveCategory::Mac, base + ".protocol_stack");
                radio.mac = &as_role<MacBehavior>(mac);

                if (const Value* reference = interface.find("per_table_ref");
                    reference != nullptr && !reference->is_null()) {
                    const IrArtifact* artifact = irs == nullptr ? nullptr : irs->find(reference->as_string());
                    if (artifact == nullptr || artifact->info.kind != IrKind::PerLookupTable) {
                        plan_error(base + ".per_table_ref names '" + reference->as_string() +
                                       "', which is not a per_lookup_table artifact of this run",
                                   Value::object_of({{"where", base}, {"per_table_ref", reference->as_string()}}));
                    }
                    radio.per_table_ref = artifact->info.ir_id;
                    scenario.per_tables_.try_emplace(artifact->info.ir_id, artifact->table);
                }
                profile.radios.push_back(std::move(radio));
            }
            profiles.emplace(profile_id, std::move(profile));
        }

        // A measured Channel Authority Mode reads the run's one channel trace tensor.
        if (needs_channel_trace) {
            const IrArtifact* artifact = unique_artifact(irs, IrKind::ChannelTraceTensor, "channel_mode",
                                                         "a MEASURED_* channel_mode");
            scenario.channel_trace_ = std::make_unique<ChannelTraceTensor>(artifact->table);
        }

        // ---- nodes ---------------------------------------------------------------
        for (const auto& [node_id, node_value] : spec.at("nodes").as_object()) {
            const auto profile = profiles.find(text(node_value, "profile_id"));
            if (profile == profiles.end()) {
                plan_error("node '" + node_id + "' references unknown Node Profile '" +
                               text(node_value, "profile_id") + "'",
                           Value::object_of({{"node_id", node_id}}));
            }
            NodeSpec node;
            node.node_id = node_id;
            node.role = profile->second.role;
            const std::vector<double> position = number_array(node_value.at("position_m"), "nodes['" + node_id + "'].position_m");
            node.position = {position[0], position[1], position[2]};
            for (const Value& subnet : node_value.at("subnet_ids").as_array()) {
                node.subnet_ids.push_back(subnet.as_string());
            }
            node.radios = profile->second.radios;
            scenario.nodes_.push_back(std::move(node));
        }
        std::sort(scenario.nodes_.begin(), scenario.nodes_.end(),
                  [](const NodeSpec& left, const NodeSpec& right) { return left.node_id < right.node_id; });

        // ---- logical links ---------------------------------------------------------
        for (const auto& [link_id, link_value] : spec.at("logical_links").as_object()) {
            LogicalLinkSpec link;
            link.link_id = link_id;
            link.src_node_id = text(link_value, "src_node_id");
            link.src_interface_id = text(link_value, "src_interface_id");
            link.dst_node_id = text(link_value, "dst_node_id");
            link.dst_interface_id = text(link_value, "dst_interface_id");
            scenario.links_.push_back(std::move(link));
        }
        std::sort(scenario.links_.begin(), scenario.links_.end(),
                  [](const LogicalLinkSpec& left, const LogicalLinkSpec& right) { return left.link_id < right.link_id; });

        // ---- traffic flows --------------------------------------------------------
        for (const auto& [flow_id, flow_value] : spec.at("traffic_flows").as_object()) {
            const std::string where = "traffic_flows['" + flow_id + "'].model";
            TrafficFlowSpec flow;
            flow.flow_id = flow_id;
            flow.src_node_id = text(flow_value, "src_node_id");
            flow.dst_node_id = text(flow_value, "dst_node_id");
            flow.start_s = number(flow_value, "start_s");
            flow.stop_s = number(flow_value, "stop_s");
            flow.packet_size_bytes = integer(flow_value, "packet_size_bytes");
            flow.mcs = static_cast<std::int32_t>(integer(flow_value, "mcs"));
            const Value& model_slot = flow_value.at("model");
            if (is_primitive(model_slot)) {
                flow.packet_times_s = as_role<PacketSchedule>(
                                          primitive(model_slot, PrimitiveCategory::Traffic, where))
                                          .packet_times_s(flow.start_s, flow.stop_s);
            } else {
                // A Materialized Plugin supplies the emission instants as a discrete event stream.
                const ModelSlot slot = read_slot(model_slot, where);
                const IrArtifact* artifact = unique_artifact(irs, IrKind::DiscreteEventStream, slot.type, where);
                const DiscreteEventStream stream(artifact->table);
                for (const DiscreteEvent& event : stream.events()) {
                    if (event.sim_time_s >= flow.start_s && event.sim_time_s < flow.stop_s) {
                        flow.packet_times_s.push_back(event.sim_time_s);
                    }
                }
            }
            std::sort(flow.packet_times_s.begin(), flow.packet_times_s.end());
            scenario.flows_.push_back(std::move(flow));
        }
        std::sort(scenario.flows_.begin(), scenario.flows_.end(),
                  [](const TrafficFlowSpec& left, const TrafficFlowSpec& right) { return left.flow_id < right.flow_id; });

        // ---- jammers ----------------------------------------------------------------
        for (const auto& [jammer_id, jammer_value] : spec.at("jammers").as_object()) {
            const std::string where = "jammers['" + jammer_id + "'].waveform";
            if (!is_primitive(jammer_value.at("waveform"))) {
                const ModelSlot slot = read_slot(jammer_value.at("waveform"), where);
                unsupported(where + " references Materialized Plugin '" + slot.type + "'; this runtime drives jammers with built-in waveform primitives",
                            Value::object_of({{"where", where}}));
            }
            JammerSpec jammer;
            jammer.jammer_id = jammer_id;
            jammer.node_id = text(jammer_value, "node_id");
            jammer.interface_id = text(jammer_value, "interface_id");
            jammer.start_s = number(jammer_value, "start_s");
            if (const Value* stop = jammer_value.find("stop_s"); stop != nullptr && !stop->is_null()) {
                jammer.stop_s = stop->as_number();
            }
            jammer.waveform = &as_role<Waveform>(primitive(jammer_value.at("waveform"), PrimitiveCategory::Jammer, where));
            scenario.jammers_.push_back(std::move(jammer));
        }
        std::sort(scenario.jammers_.begin(), scenario.jammers_.end(),
                  [](const JammerSpec& left, const JammerSpec& right) { return left.jammer_id < right.jammer_id; });

        // ---- faults --------------------------------------------------------------------
        for (const auto& [fault_id, fault_value] : spec.at("faults").as_object()) {
            const std::string where = "faults['" + fault_id + "'].rule";
            if (!is_primitive(fault_value.at("rule"))) {
                const ModelSlot slot = read_slot(fault_value.at("rule"), where);
                unsupported(where + " references Materialized Plugin '" + slot.type + "'; this runtime applies built-in fault rules",
                            Value::object_of({{"where", where}}));
            }
            FaultSpec fault;
            fault.fault_id = fault_id;
            const Value& scope = fault_value.at("target_scope");
            for (const Value& node : scope.at("node_ids").as_array()) {
                fault.scope.node_ids.push_back(node.as_string());
            }
            for (const Value& reference : scope.at("interface_refs").as_array()) {
                fault.scope.interface_refs.emplace_back(text(reference, "node_id"), text(reference, "interface_id"));
            }
            for (const Value& subnet : scope.at("subnet_ids").as_array()) {
                fault.scope.subnet_ids.push_back(subnet.as_string());
            }
            for (const Value& role : scope.at("roles").as_array()) {
                fault.scope.roles.push_back(role.as_string());
            }
            fault.scope.all_nodes = boolean(scope, "all_nodes");
            fault.rule = &as_role<FaultRule>(primitive(fault_value.at("rule"), PrimitiveCategory::Fault, where));
            scenario.faults_.push_back(std::move(fault));
        }
    } catch (const std::out_of_range& missing) {
        plan_error(std::string("missing member: ") + missing.what(), Value::object());
    } catch (const json::TypeError& wrong_type) {
        plan_error(std::string("malformed member: ") + wrong_type.what(), Value::object());
    }
    return scenario;
}

}  // namespace wsim::engine
