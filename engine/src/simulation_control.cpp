// The discrete-event runtime: Control Knob commits, read-only views, and the run result.
#include <algorithm>
#include <cmath>
#include <set>
#include <utility>

#include "capability_manifest.hpp"
#include "errors.hpp"
#include "json_schema.hpp"
#include "simulation.hpp"
#include "target_ids.hpp"

namespace wsim::engine {

namespace {

namespace error = engine_error_code;
using json::Value;

/// A finite double as JSON, anything else as null.
Value number_or_null(double value) {
    return std::isfinite(value) ? Value(value) : Value(nullptr);
}

}  // namespace

json::Value PacketEvent::to_json() const {
    const bool phy_stages_ran = std::isfinite(verdict.effective_sinr_db());
    return Value::object_of({
        {"sim_time_s", sim_time_s},
        {"lineage",
         Value::object_of({
             {"flow_id", flow_id},
             {"flow_packet_id", flow_packet_id},
             {"hop_id", static_cast<std::int64_t>(hop_id)},
             {"transmission_id", transmission_id},
             {"attempt_id", static_cast<std::int64_t>(attempt_id)},
         })},
        {"src_node_id", src_node_id},
        {"src_interface_id", src_interface_id},
        {"dst_node_id", dst_node_id},
        {"dst_interface_id", dst_interface_id},
        {"delivered_hop", verdict.delivered_hop()},
        {"delivered_e2e", delivered_e2e},
        {"rx_power_dbm", number_or_null(verdict.rx_power_dbm())},
        {"interference_dbm", number_or_null(verdict.interference_dbm())},
        {"noise_dbm", number_or_null(verdict.noise_dbm())},
        {"effective_sinr_db", number_or_null(verdict.effective_sinr_db())},
        {"per", number_or_null(verdict.per())},
        {"failure_reason", verdict.delivered_hop() ? Value(nullptr) : Value(verdict.failure_code())},
        {"rng_stream_id", phy_stages_ran ? Value("phy/crc") : Value("")},
    });
}

// ---------------------------------------------------------------------------
// Control Knob commits
// ---------------------------------------------------------------------------

std::size_t SimulationEngine::pending_commits() const noexcept {
    return static_cast<std::size_t>(std::count_if(
        pending_.begin(), pending_.end(), [](const PendingCommit& pending) { return !pending.applied; }));
}

double SimulationEngine::frame_duration_s(std::size_t node) const {
    double frame_s = default_frame_duration_s_;
    for (const std::string& subnet : nodes_[node].spec->subnet_ids) {
        const auto found = subnet_frame_duration_s_.find(subnet);
        if (found != subnet_frame_duration_s_.end()) {
            frame_s = std::min(frame_s, found->second);
        }
    }
    return frame_s;
}

CommitResult SimulationEngine::apply_knob(const KnobCommit& commit) {
    const auto level = target_level_of(commit.target_id);
    if (!level.has_value()) {
        throw EngineError(
            error::kValidation,
            "'" + commit.target_id + "' is not a canonical target id (node:<id>, iface:<node>:<iface>,"
                                    " subnet:<id> or global)",
            Value::object_of({{"target_id", commit.target_id}}));
    }
    const KnobDefinition* knob = nullptr;
    Value known = Value::array();
    for (const KnobDefinition& candidate : knob_definitions()) {
        if (candidate.knob_id == commit.knob_id) {
            knob = &candidate;
        } else {
            known.push_back(candidate.knob_id);
        }
    }
    if (knob == nullptr) {
        throw EngineError(error::kValidation, "unknown Control Knob '" + commit.knob_id + "'",
                          Value::object_of({{"knob_id", commit.knob_id}, {"known_knobs", std::move(known)}}));
    }
    if (target_level_name(*level) != knob->target_level) {
        throw EngineError(error::kValidation,
                          "Control Knob '" + commit.knob_id + "' addresses the " +
                              std::string(knob->target_level) + " level, but target '" +
                              commit.target_id + "' is a " +
                              std::string(target_level_name(*level)) + " target",
                          Value::object_of({{"knob_id", commit.knob_id},
                                            {"target_id", commit.target_id}}));
    }
    if (commit.apply_boundary != knob->apply_boundary) {
        throw EngineError(error::kValidation,
                          "the commit of Control Knob '" + commit.knob_id +
                              "' declares apply_boundary '" + commit.apply_boundary +
                              "', but the engine applies that knob at '" +
                              std::string(knob->apply_boundary) + "'",
                          Value::object_of({{"knob_id", commit.knob_id},
                                            {"declared", commit.apply_boundary},
                                            {"expected", knob->apply_boundary}}));
    }
    if (!std::isfinite(commit.apply_at_s) || commit.apply_at_s < 0.0) {
        throw EngineError(error::kValidation,
                          "apply_at_s must be a finite, non-negative number, found " +
                              json::format_double(commit.apply_at_s),
                          Value::object_of({{"knob_id", commit.knob_id}}));
    }
    if (commit.source_instance_id.empty()) {
        throw EngineError(error::kValidation,
                          "a commit of Control Knob '" + commit.knob_id +
                              "' needs the instance id of the Control Policy Plugin that wrote it",
                          Value::object_of({{"knob_id", commit.knob_id}}));
    }
    if (const auto violation = json_schema::validate(commit.value, Value::parse(knob->value_schema))) {
        throw EngineError(error::kValidation,
                          "the value written to Control Knob '" + commit.knob_id +
                              "' failed its schema: " + *violation,
                          Value::object_of({{"knob_id", commit.knob_id}}));
    }

    PendingCommit pending;
    pending.commit = commit;
    pending.knob = knob;
    std::size_t frame_node = 0;
    switch (*level) {
        case TargetLevel::Node: {
            const std::string node_id = commit.target_id.substr(std::string_view("node:").size());
            const auto found = node_index_.find(node_id);
            if (found == node_index_.end()) {
                throw EngineError(error::kValidation, "no node '" + node_id + "' in this scenario",
                                  Value::object_of({{"target_id", commit.target_id}}));
            }
            pending.node = found->second;
            frame_node = pending.node;
            break;
        }
        case TargetLevel::Interface: {
            const std::string rest = commit.target_id.substr(std::string_view("iface:").size());
            const std::size_t separator = rest.find(':');
            const auto found = radio_index_.find(rest.substr(0, separator) + "/" + rest.substr(separator + 1));
            if (found == radio_index_.end()) {
                throw EngineError(error::kValidation,
                                  "no Radio Interface '" + commit.target_id.substr(std::string_view("iface:").size()) + "' in this scenario",
                                  Value::object_of({{"target_id", commit.target_id}}));
            }
            pending.radio = found->second;
            frame_node = radios_[pending.radio].node;
            break;
        }
        case TargetLevel::Subnet:
            pending.subnet = commit.target_id.substr(std::string_view("subnet:").size());
            break;
        case TargetLevel::Global:
            break;
    }

    // When the value can take effect at the earliest, for the caller's information.
    double earliest_s = commit.apply_at_s;
    if (knob->apply_boundary == "next_frame_boundary") {
        double frame_s = default_frame_duration_s_;
        if (*level == TargetLevel::Subnet) {
            const auto found = subnet_frame_duration_s_.find(pending.subnet);
            frame_s = found == subnet_frame_duration_s_.end() ? default_frame_duration_s_ : found->second;
        } else {
            frame_s = frame_duration_s(frame_node);
        }
        earliest_s = next_boundary(commit.apply_at_s, frame_s);
    }

    pending.effective_at_s = earliest_s;
    pending_.push_back(std::move(pending));
    const std::size_t index = pending_.size() - 1;
    push_event(commit.apply_at_s, Event::Kind::Commit, index, 0);
    // Whatever is due at the current instant, this commit included, takes effect right away.
    run_until(sim_time_s_);
    PendingCommit& scheduled = pending_[index];
    if (!scheduled.applied && scheduled.knob->apply_boundary == "next_tx_boundary") {
        if (radios_[scheduled.radio].on_air.has_value()) {
            scheduled.effective_at_s = transmissions_[*radios_[scheduled.radio].on_air].end_s;
        }
    }
    return CommitResult{scheduled.applied, scheduled.effective_at_s};
}

void SimulationEngine::on_commit(std::size_t index) {
    PendingCommit& pending = pending_[index];
    if (pending.applied) {
        return;
    }
    const double now_s = sim_time_s_;
    double effective_s = now_s;
    const std::string_view boundary = pending.knob->apply_boundary;
    if (boundary == "next_frame_boundary") {
        effective_s = next_boundary(now_s, frame_duration_s(pending.node));
    } else if (boundary == "next_tx_boundary") {
        // A radio in the middle of a transmission finishes it with the old value.
        const Radio& radio = radios_[pending.radio];
        if (radio.on_air.has_value()) {
            effective_s = transmissions_[*radio.on_air].end_s;
        }
    }
    if (effective_s > now_s + kTimeEpsilonS) {
        push_event(effective_s, Event::Kind::Commit, index, 0);
        return;
    }
    pending.effective_at_s = now_s;
    apply(pending);
}

void SimulationEngine::apply(PendingCommit& pending) {
    const Value& value = pending.commit.value;
    const std::string_view knob_id = pending.knob->knob_id;
    if (knob_id == "radio.tx_power_dbm") {
        radios_[pending.radio].tx_power_dbm = value.as_number();
    } else if (knob_id == "radio.center_freq_hz") {
        radios_[pending.radio].band_center_hz = value.as_number();
    } else if (knob_id == "node.sleep") {
        Node& node = nodes_[pending.node];
        node.sleeping = value.as_bool();
        if (!node.sleeping) {  // a waking node resumes whatever queued while it slept
            for (const std::size_t radio : node.radios) {
                schedule_tx(radio, sim_time_s_);
            }
        }
    } else if (knob_id == "subnet.frame_duration_s") {
        subnet_frame_duration_s_[pending.subnet] = value.as_number();
    } else if (knob_id == "global.min_i_over_n_db") {
        pruning_.min_i_over_n_db = value.as_number();
    }
    // The graphs the knob dirties are recomputed before the next adjudication.
    refresh_views();
    rebuild_graphs();
    pending.applied = true;
    ++applied_commits_;
}

// ---------------------------------------------------------------------------
// read-only views
// ---------------------------------------------------------------------------

json::Value SimulationEngine::snapshot(const std::string& target_id) const {
    const auto level = target_level_of(target_id);
    if (!level.has_value()) {
        throw EngineError(error::kState, "'" + target_id + "' is not a canonical target id",
                          Value::object_of({{"target_id", target_id}}));
    }
    std::vector<std::size_t> members;
    std::optional<std::size_t> only_radio;
    switch (*level) {
        case TargetLevel::Global:
            for (std::size_t node = 0; node < nodes_.size(); ++node) {
                members.push_back(node);
            }
            break;
        case TargetLevel::Node: {
            const auto found = node_index_.find(target_id.substr(std::string_view("node:").size()));
            if (found == node_index_.end()) {
                throw EngineError(error::kState, "no node '" + target_id.substr(std::string_view("node:").size()) + "' in this scenario",
                                  Value::object_of({{"target_id", target_id}}));
            }
            members.push_back(found->second);
            break;
        }
        case TargetLevel::Interface: {
            const std::string rest = target_id.substr(std::string_view("iface:").size());
            const std::size_t separator = rest.find(':');
            const auto found = radio_index_.find(rest.substr(0, separator) + "/" + rest.substr(separator + 1));
            if (found == radio_index_.end()) {
                throw EngineError(error::kState,
                                  "no Radio Interface '" + target_id.substr(std::string_view("iface:").size()) + "' in this scenario",
                                  Value::object_of({{"target_id", target_id}}));
            }
            only_radio = found->second;
            members.push_back(radios_[found->second].node);
            break;
        }
        case TargetLevel::Subnet: {
            const std::string subnet = target_id.substr(std::string_view("subnet:").size());
            for (std::size_t node = 0; node < nodes_.size(); ++node) {
                const std::vector<std::string>& subnets = nodes_[node].spec->subnet_ids;
                if (std::find(subnets.begin(), subnets.end(), subnet) != subnets.end()) {
                    members.push_back(node);
                }
            }
            if (members.empty()) {
                throw EngineError(error::kState, "no node belongs to subnet '" + subnet + "'",
                                  Value::object_of({{"target_id", target_id}}));
            }
            break;
        }
    }
    return aggregate(members, target_id, only_radio);
}

json::Value SimulationEngine::aggregate(const std::vector<std::size_t>& members,
                                        const std::string& target_id,
                                        std::optional<std::size_t> only_radio) const {
    std::set<std::string> member_ids;
    for (const std::size_t node : members) {
        member_ids.insert(nodes_[node].spec->node_id);
    }
    Value interface_state = Value::object();
    Value active_neighbors = Value::array();
    std::set<std::string> neighbor_ids;
    std::size_t queue_depth = 0;
    std::optional<std::pair<double, double>> recent;
    double recent_time_s = -1.0;
    for (const std::size_t node : members) {
        const Node& runtime = nodes_[node];
        for (const std::size_t radio_index : runtime.radios) {
            if (only_radio.has_value() && *only_radio != radio_index) {
                continue;
            }
            const Radio& radio = radios_[radio_index];
            queue_depth += radio.queue.size();
            interface_state.set(radio.id,
                                Value::object_of({
                                    {"tx_power_dbm", radio.tx_power_dbm},
                                    {"band_center_hz", radio.band_center_hz},
                                    {"bandwidth_hz", radio.spec->bandwidth_hz},
                                    {"channel_mode", channel_authority_name(radio.spec->channel_mode)},
                                    {"queue_depth", static_cast<std::int64_t>(radio.queue.size())},
                                    {"transmitting", radio.on_air.has_value()},
                                    {"failed", runtime.failed},
                                    {"sleeping", runtime.sleeping},
                                }));
            if (radio.last_reception.has_value() && radio.last_reception_time_s > recent_time_s) {
                recent = radio.last_reception;
                recent_time_s = radio.last_reception_time_s;
            }
        }
    }
    // Neighbours over up Logical Links, in either direction.
    const auto links = logical_.links();
    for (std::size_t index = 0; index < links.size(); ++index) {
        if (!links[index].up) {
            continue;
        }
        const std::string& source = nodes_[links[index].src_node].spec->node_id;
        const std::string& destination = nodes_[links[index].dst_node].spec->node_id;
        if (member_ids.count(source) != 0 && member_ids.count(destination) == 0) {
            neighbor_ids.insert(destination);
        }
        if (member_ids.count(destination) != 0 && member_ids.count(source) == 0) {
            neighbor_ids.insert(source);
        }
    }
    for (const std::string& neighbor : neighbor_ids) {
        active_neighbors.push_back(neighbor);
    }

    Value node_metrics = Value::object_of({{"queue_depth", static_cast<std::int64_t>(queue_depth)}});
    // A reception with no interferer at all measures an interference of -inf, which has no JSON
    // spelling: such a measurement is simply not reported.
    if (recent.has_value()) {
        if (std::isfinite(recent->first)) {
            node_metrics.set("sinr_db", recent->first);
        }
        if (std::isfinite(recent->second)) {
            node_metrics.set("interference_dbm", recent->second);
        }
    }
    return Value::object_of({
        {"sim_time_s", sim_time_s_},
        {"target_id", target_id},
        {"node_metrics", std::move(node_metrics)},
        {"interface_state", std::move(interface_state)},
        {"queue_depth", static_cast<std::int64_t>(queue_depth)},
        {"recent_sinr_db", recent.has_value() ? number_or_null(recent->first) : Value(nullptr)},
        {"recent_interference_dbm", recent.has_value() ? number_or_null(recent->second) : Value(nullptr)},
        {"active_neighbors", std::move(active_neighbors)},
    });
}

// ---------------------------------------------------------------------------
// the run result
// ---------------------------------------------------------------------------

json::Value SimulationEngine::collect() const {
    // Packets generated so far: every scheduled emission instant up to the current time.
    std::int64_t packets_sent = 0;
    for (const TrafficFlowSpec& flow : *flows_) {
        packets_sent += static_cast<std::int64_t>(
            std::upper_bound(flow.packet_times_s.begin(), flow.packet_times_s.end(), sim_time_s_ + kTimeEpsilonS) -
            flow.packet_times_s.begin());
    }

    std::int64_t hop_transmissions = 0;
    std::int64_t hop_successes = 0;
    double sinr_sum = 0.0;
    std::int64_t sinr_samples = 0;
    std::map<std::string, std::int64_t, std::less<>> failure_counts;
    for (const PacketEvent& event : events_log_) {
        if (event.over_the_air) {
            ++hop_transmissions;
            hop_successes += event.verdict.delivered_hop() ? 1 : 0;
        }
        if (!event.verdict.delivered_hop()) {
            ++failure_counts[std::string(event.verdict.failure_code())];
        }
        if (std::isfinite(event.verdict.effective_sinr_db())) {
            sinr_sum += event.verdict.effective_sinr_db();
            ++sinr_samples;
        }
    }

    double delay_sum_s = 0.0;
    for (const auto& [flow_packet_id, arrival_s] : delivered_packets_) {
        const auto generated = generated_at_.find(flow_packet_id);
        delay_sum_s += arrival_s - generated->second;
    }

    Value failures = Value::object();
    for (const auto& [code, count] : failure_counts) {
        failures.set(code, count);
    }
    Value metrics = Value::object_of({
        {"total_e2e_packets_sent", packets_sent},
        {"total_e2e_packets_delivered", static_cast<std::int64_t>(delivered_packets_.size())},
        {"e2e_delivery_ratio",
         packets_sent > 0 ? static_cast<double>(delivered_packets_.size()) / static_cast<double>(packets_sent)
                          : 0.0},
        {"total_hop_transmissions", hop_transmissions},
        {"total_hop_successes", hop_successes},
        {"mean_e2e_delay_ms", delivered_packets_.empty()
                                  ? 0.0
                                  : delay_sum_s * 1000.0 / static_cast<double>(delivered_packets_.size())},
        {"mean_sinr_db", sinr_samples > 0 ? Value(sinr_sum / static_cast<double>(sinr_samples))
                                          : Value(nullptr)},
        {"failure_reason_counts", std::move(failures)},
        {"interference_edges_evaluated", static_cast<std::int64_t>(coupling_.evaluated_pairs())},
        {"control_decisions_count", static_cast<std::int64_t>(applied_commits_)},
        {"control_fallback_count", std::int64_t{0}},
    });

    Value records = Value::array();
    for (const PacketEvent& event : events_log_) {
        records.push_back(event.to_json());
    }
    return Value::object_of({
        {"sim_time_s", sim_time_s_},
        {"termination_reason", finished() ? Value("completed") : Value("stopped_early")},
        {"metrics_summary", std::move(metrics)},
        {"packet_records", std::move(records)},
    });
}

}  // namespace wsim::engine
