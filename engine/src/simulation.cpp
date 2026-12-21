// The discrete-event runtime: building the world, the event loop, and interference.
#include "simulation.hpp"

#include <algorithm>
#include <cmath>
#include <tuple>
#include <utility>

#include "errors.hpp"
#include "target_ids.hpp"

namespace wsim::engine {

namespace {

namespace error = engine_error_code;
using json::Value;

/// Propagation loss delegated to the ns-3 runtime (a build with ns-3 linked).
class Ns3DelegatedPathLoss final : public PathLoss {
  public:
    explicit Ns3DelegatedPathLoss(const Ns3Runtime& runtime) : runtime_(runtime) {}
    double path_loss_db(double distance_m, double /* frequency_hz */) const override {
        return path_loss_db_between(Vec3{}, Vec3{distance_m, 0.0, 0.0}, 0.0);
    }
    double path_loss_db_between(const Vec3& from, const Vec3& to, double) const override {
        return runtime_.path_loss_db(from, to);
    }

  private:
    const Ns3Runtime& runtime_;
};

/// The gain of a built-in antenna, delegated to the ns-3 runtime's antenna model.
class Ns3DelegatedAntenna final : public AntennaGain {
  public:
    Ns3DelegatedAntenna(const Ns3Runtime& runtime, std::size_t node, std::string interface)
        : runtime_(runtime), node_(node), interface_(std::move(interface)) {}
    double gain_db(double theta_deg, double phi_deg) const override {
        return runtime_.antenna_gain_db(node_, interface_, theta_deg, phi_deg);
    }

  private:
    const Ns3Runtime& runtime_;
    std::size_t node_;
    std::string interface_;
};

/// Transmission intervals remembered per radio for half-duplex and medium-busy checks.
constexpr std::size_t kRememberedTransmissions = 16;

template <typename Range, typename Value>
bool contains(const Range& range, const Value& value) {
    return std::find(range.begin(), range.end(), value) != range.end();
}

}  // namespace

// ---------------------------------------------------------------------------
// building the world
// ---------------------------------------------------------------------------

// The first frame boundary at or after `time_s` for frames of `frame_s` seconds.
double SimulationEngine::next_boundary(double time_s, double frame_s) {
    if (!(frame_s > 0.0)) {
        return time_s;
    }
    const double position = time_s / frame_s;
    const double nearest = std::round(position);
    const double tolerance = 1e-9 * std::max(1.0, std::abs(position));
    if (std::abs(position - nearest) <= tolerance) {
        return time_s;
    }
    return std::ceil(position) * frame_s;
}

SimulationEngine::SimulationEngine(const BuiltScenario& scenario,
                                   UnifiedPerPacketAdjudicationChain chain)
    : duration_s_(scenario.duration_s()),
      scenario_(&scenario),
      chain_(std::move(chain)),
      crc_rng_(0, "phy/crc") {}

SimulationEngine::~SimulationEngine() {
    if (ns3_ != nullptr) {
        ns3_->shutdown();
    }
}

std::unique_ptr<SimulationEngine> SimulationEngine::build(const BuiltScenario& scenario,
                                                          std::int64_t seed) {
    auto engine = std::unique_ptr<SimulationEngine>(new SimulationEngine(
        scenario, UnifiedPerPacketAdjudicationChain(scenario.adjudication_chain())));
    engine->seed_ = seed;
    engine->crc_rng_ = DeterministicRng(seed, "phy/crc");

    // With ns-3 linked, its models are authoritative for the propagation loss and for the gain
    // of built-in antennas. A pattern a Materialized IR supplies stays the IR's.
    engine->ns3_ = make_ns3_runtime(scenario, seed);
    if (engine->ns3_ != nullptr) {
        engine->ns3_path_loss_ = std::make_unique<Ns3DelegatedPathLoss>(*engine->ns3_);
        if (!scenario.environment().propagation->is_passthrough()) {
            UnifiedPerPacketAdjudicationChain::Settings settings = engine->chain_.settings();
            settings.propagation = engine->ns3_path_loss_.get();
            engine->chain_ = UnifiedPerPacketAdjudicationChain(settings);
        }
        for (std::size_t node = 0; node < scenario.nodes().size(); ++node) {
            for (const RadioSpec& radio : scenario.nodes()[node].radios) {
                if (radio.antenna_primitive_id.empty()) {
                    engine->ns3_antennas_.push_back(nullptr);
                } else {
                    engine->ns3_antennas_.push_back(std::make_unique<Ns3DelegatedAntenna>(
                        *engine->ns3_, node, radio.interface_id));
                }
            }
        }
    }

    for (const NodeSpec& spec : scenario.nodes()) {
        Node node;
        node.spec = &spec;
        const std::size_t node_index = engine->nodes_.size();
        for (const RadioSpec& radio : spec.radios) {
            Radio runtime;
            runtime.node = node_index;
            runtime.spec = &radio;
            runtime.id = spec.node_id + "/" + radio.interface_id;
            runtime.tx_power_dbm = radio.tx_power_dbm;
            runtime.band_center_hz = radio.band_center_hz;
            runtime.mac_rng = DeterministicRng(seed, "mac/" + runtime.id);
            const std::string& id = runtime.id;
            if (!engine->radio_index_.emplace(id, engine->radios_.size()).second) {
                throw EngineError(error::kValidation,
                                  "Radio Interface '" + id + "' is mounted twice",
                                  Value::object_of({{"interface", id}}));
            }
            node.radios.push_back(engine->radios_.size());
            engine->radios_.push_back(std::move(runtime));
        }
        engine->node_index_.emplace(spec.node_id, node_index);
        engine->nodes_.push_back(std::move(node));
    }

    // Faults take their scope's nodes out of service before the first event.
    for (const FaultSpec& fault : scenario.faults()) {
        if (!fault.rule->node_failed(0.0)) {
            continue;
        }
        for (Node& node : engine->nodes_) {
            const NodeSpec& spec = *node.spec;
            bool in_scope = fault.scope.all_nodes || contains(fault.scope.node_ids, spec.node_id) ||
                            contains(fault.scope.roles, spec.role);
            for (const std::string& subnet : spec.subnet_ids) {
                in_scope = in_scope || contains(fault.scope.subnet_ids, subnet);
            }
            for (const auto& [reference_node, reference_interface] : fault.scope.interface_refs) {
                in_scope = in_scope || reference_node == spec.node_id;
            }
            node.failed = node.failed || in_scope;
        }
    }

    for (const JammerSpec& jammer : scenario.jammers()) {
        const std::string id = jammer.node_id + "/" + jammer.interface_id;
        const auto radio = engine->radio_index_.find(id);
        if (radio == engine->radio_index_.end()) {
            throw EngineError(error::kValidation,
                              "jammer '" + jammer.jammer_id + "' is mounted on Radio Interface '" +
                                  id + "', which no node has",
                              Value::object_of({{"jammer_id", jammer.jammer_id}, {"interface", id}}));
        }
        engine->jammers_.push_back(JammerRuntime{&jammer, radio->second});
    }

    engine->links_ = &scenario.logical_links();
    engine->flows_ = &scenario.traffic_flows();
    engine->pruning_ = scenario.interference_pruning();
    engine->environment_ = scenario.environment();
    engine->refresh_views();
    engine->rebuild_graphs();

    const std::size_t flow_count = scenario.traffic_flows().size();
    for (std::size_t flow = 0; flow < flow_count; ++flow) {
        const std::vector<double>& times = scenario.traffic_flows()[flow].packet_times_s;
        for (std::size_t packet = 0; packet < times.size(); ++packet) {
            engine->push_event(times[packet], Event::Kind::PacketReady, flow, packet);
        }
    }
    return engine;
}

void SimulationEngine::refresh_views() {
    views_.clear();
    views_.reserve(radios_.size());
    for (const Radio& radio : radios_) {
        const Node& node = nodes_[radio.node];
        RadioView view;
        view.node_index = radio.node;
        view.node_id = node.spec->node_id;
        view.interface_id = radio.spec->interface_id;
        view.position = node.spec->position;
        view.tx_power_dbm = radio.tx_power_dbm;
        view.band_center_hz = radio.band_center_hz;
        view.bandwidth_hz = radio.spec->bandwidth_hz;
        view.antenna = radio.spec->antenna.get();
        const std::size_t radio_index = static_cast<std::size_t>(&radio - radios_.data());
        if (radio_index < ns3_antennas_.size() && ns3_antennas_[radio_index] != nullptr) {
            view.antenna = ns3_antennas_[radio_index].get();
        }
        view.receive_capable = radio.spec->mac->capabilities().receive_capable;
        view.available = !node.failed && !node.sleeping;
        view.jammer = false;
        view.channel_mode = radio.spec->channel_mode;
        views_.push_back(view);
    }
}

void SimulationEngine::rebuild_graphs() {
    // Both graphs are rebuilt from the same fresh radio state: a knob names the graphs it is
    // known to dirty, and recomputing the other one too can only be conservative.
    logical_.rebuild(*links_, views_);
    coupling_.rebuild(views_, *chain_.settings().propagation, pruning_, environment_.noise_figure_db,
                      environment_.ambient_psd_dbm_hz);
}

// ---------------------------------------------------------------------------
// the event loop
// ---------------------------------------------------------------------------

void SimulationEngine::push_event(double time_s, Event::Kind kind, std::size_t a, std::size_t b) {
    events_.push(Event{time_s, next_sequence_++, kind, a, b});
}

void SimulationEngine::run_until(double target_time_s) {
    if (!std::isfinite(target_time_s) || target_time_s < 0.0) {
        throw EngineError(error::kState, "target_time_s must be a finite, non-negative number",
                          Value::object_of({{"target_time_s", target_time_s}}));
    }
    if (target_time_s < sim_time_s_) {
        throw EngineError(error::kState,
                          "cannot step backwards: the engine is at " +
                              json::format_double(sim_time_s_) + " s and was asked for " +
                              json::format_double(target_time_s) + " s",
                          Value::object_of({{"sim_time_s", sim_time_s_},
                                            {"target_time_s", target_time_s}}));
    }
    const double stop_s = std::min(target_time_s, duration_s_);
    while (!events_.empty() && events_.top().time_s <= stop_s + SimulationEngine::kTimeEpsilonS) {
        const Event event = events_.top();
        events_.pop();
        sim_time_s_ = std::max(sim_time_s_, event.time_s);
        switch (event.kind) {
            case Event::Kind::PacketReady:
                on_packet_ready(event.a, event.b);
                break;
            case Event::Kind::TxStart:
                on_tx_start(event.a);
                break;
            case Event::Kind::TxEnd:
                on_tx_end(event.a);
                break;
            case Event::Kind::Commit:
                on_commit(event.a);
                break;
        }
    }
    sim_time_s_ = std::max(sim_time_s_, stop_s);
    if (ns3_ != nullptr) {
        ns3_->run_until(stop_s);  // the ns-3 event clock advances with the engine's
    }
}

bool SimulationEngine::on_air_during(std::size_t radio, double begin_s, double end_s) const {
    for (const auto& [start_s, finish_s] : radios_[radio].air_time) {
        if (start_s < end_s && begin_s < finish_s) {
            return true;
        }
    }
    return false;
}

bool SimulationEngine::medium_busy(std::size_t radio, double time_s) const {
    for (const auto& coupling : coupling_.couplers_of(radio)) {
        if (on_air_during(coupling.transmitter, time_s, time_s)) {
            return true;
        }
    }
    return false;
}

void SimulationEngine::schedule_tx(std::size_t radio, double from_s) {
    Radio& runtime = radios_[radio];
    if (runtime.on_air.has_value() || runtime.tx_scheduled || runtime.queue.empty()) {
        return;
    }
    const MacCapabilities capabilities = runtime.spec->mac->capabilities();
    const double start_s =
        capabilities.slot_aligned_tx ? next_boundary(from_s, capabilities.timing_granularity_s) : from_s;
    runtime.tx_scheduled = true;
    push_event(start_s, Event::Kind::TxStart, radio, 0);
}

void SimulationEngine::on_packet_ready(std::size_t flow, std::size_t packet_index) {
    const TrafficFlowSpec& spec = (*flows_)[flow];
    Packet packet;
    packet.flow = flow;
    packet.index = packet_index;
    packet.flow_packet_id = spec.flow_id + ":" + std::to_string(packet_index);
    packet.generated_at_s = sim_time_s_;

    PacketEvent event;
    event.sim_time_s = sim_time_s_;
    event.flow_id = spec.flow_id;
    event.flow_packet_id = packet.flow_packet_id;
    event.src_node_id = spec.src_node_id;
    event.dst_node_id = spec.dst_node_id;

    const auto source = node_index_.find(spec.src_node_id);
    const auto destination = node_index_.find(spec.dst_node_id);
    if (source == node_index_.end() || destination == node_index_.end()) {
        event.verdict = chain_.reject(MacFailure::Unregistered);
        events_log_.push_back(std::move(event));
        return;
    }
    // The Logical Link graph decides how a packet travels; the Interference Coupling graph
    // plays no part in routing.
    packet.route = logical_.route(source->second, destination->second);
    if (packet.route.empty()) {
        event.verdict = chain_.reject(MacFailure::NoRoute);
        events_log_.push_back(std::move(event));
        return;
    }
    const LogicalGraph::Link& first = logical_.links()[packet.route.front()];
    event.src_interface_id = radios_[first.src_radio].spec->interface_id;
    event.dst_interface_id = radios_[first.dst_radio].spec->interface_id;
    event.verdict = chain_.admit(first.src_radio, views_[first.src_radio], first.dst_radio,
                                 views_[first.dst_radio]);
    if (!event.verdict.delivered_hop()) {
        events_log_.push_back(std::move(event));
        return;
    }
    generated_at_.emplace(packet.flow_packet_id, packet.generated_at_s);
    radios_[first.src_radio].queue.push_back(packets_.size());
    packets_.push_back(std::move(packet));
    schedule_tx(first.src_radio, sim_time_s_);
}

void SimulationEngine::on_tx_start(std::size_t radio) {
    Radio& runtime = radios_[radio];
    if (runtime.queue.empty() || runtime.on_air.has_value() || !views_[radio].available) {
        runtime.tx_scheduled = false;  // a waking node re-arms its queue through its knob commit
        return;
    }
    const MacCapabilities capabilities = runtime.spec->mac->capabilities();
    if (capabilities.senses_medium && medium_busy(radio, sim_time_s_)) {
        // CSMA: defer by a backoff drawn from the radio's own stream and sense again.
        push_event(sim_time_s_ + runtime.mac_rng.uniform(0.0, capabilities.timing_granularity_s),
                   Event::Kind::TxStart, radio, 0);
        return;
    }
    const std::size_t packet_index = runtime.queue.front();
    runtime.queue.pop_front();
    const Packet& packet = packets_[packet_index];
    const LogicalGraph::Link& link = logical_.links()[packet.route[packet.hop]];
    const std::int64_t bits = (*flows_)[packet.flow].packet_size_bytes * 8;
    const double end_s = sim_time_s_ + static_cast<double>(bits) / phy_rate_bps((*flows_)[packet.flow].mcs);

    Transmission transmission;
    transmission.packet = packet_index;
    transmission.src_radio = radio;
    transmission.dst_radio = link.dst_radio;
    transmission.start_s = sim_time_s_;
    transmission.end_s = end_s;
    transmissions_.push_back(transmission);
    runtime.on_air = transmissions_.size() - 1;
    runtime.tx_scheduled = false;
    runtime.air_time.emplace_back(sim_time_s_, end_s);
    if (runtime.air_time.size() > kRememberedTransmissions) {
        runtime.air_time.erase(runtime.air_time.begin(),
                               runtime.air_time.begin() +
                                   static_cast<std::ptrdiff_t>(runtime.air_time.size() -
                                                               kRememberedTransmissions));
    }
    push_event(end_s, Event::Kind::TxEnd, transmissions_.size() - 1, 0);
}

void SimulationEngine::on_tx_end(std::size_t transmission_index) {
    // Copied: `transmissions_` may grow while this reception is forwarded.
    const Transmission transmission = transmissions_[transmission_index];
    radios_[transmission.src_radio].on_air.reset();

    Packet& packet = packets_[transmission.packet];
    const TrafficFlowSpec& flow = (*flows_)[packet.flow];
    const Radio& receiver = radios_[transmission.dst_radio];
    const PerLookupTable* per_table =
        receiver.spec->per_table_ref.has_value() ? scenario_->per_table(*receiver.spec->per_table_ref)
                                                 : nullptr;
    PacketContext context{transmission.src_radio,
                          transmission.dst_radio,
                          transmission.start_s,
                          transmission.end_s,
                          flow.mcs,
                          on_air_during(transmission.dst_radio, transmission.start_s,
                                        transmission.end_s),
                          crc_rng_};

    PacketEvent event;
    event.sim_time_s = transmission.end_s;
    event.flow_id = flow.flow_id;
    event.flow_packet_id = packet.flow_packet_id;
    event.hop_id = static_cast<int>(packet.hop);
    event.transmission_id =
        packet.flow_packet_id + ":h" + std::to_string(packet.hop) + ":a1";
    event.src_node_id = nodes_[radios_[transmission.src_radio].node].spec->node_id;
    event.src_interface_id = radios_[transmission.src_radio].spec->interface_id;
    event.dst_node_id = nodes_[radios_[transmission.dst_radio].node].spec->node_id;
    event.dst_interface_id = radios_[transmission.dst_radio].spec->interface_id;
    event.over_the_air = true;

    event.verdict = chain_.adjudicate(context, views_[transmission.src_radio],
                                      views_[transmission.dst_radio], per_table, *this);
    if (std::isfinite(event.verdict.effective_sinr_db())) {
        Radio& receiving_radio = radios_[transmission.dst_radio];
        receiving_radio.last_reception = {event.verdict.effective_sinr_db(),
                                          event.verdict.interference_dbm()};
        receiving_radio.last_reception_time_s = event.sim_time_s;
    }
    events_log_.push_back(std::move(event));

    if (!events_log_.back().verdict.delivered_hop()) {
        schedule_tx(transmission.src_radio, sim_time_s_);
        return;
    }
    if (packet.hop + 1 < packet.route.size()) {
        // A relay forwards the packet over the next Logical Link of its route.
        packet.hop += 1;
        const LogicalGraph::Link& next = logical_.links()[packet.route[packet.hop]];
        PacketVerdict forward = chain_.admit(next.src_radio, views_[next.src_radio], next.dst_radio,
                                             views_[next.dst_radio]);
        if (forward.delivered_hop()) {
            radios_[next.src_radio].queue.push_back(transmission.packet);
            schedule_tx(next.src_radio, sim_time_s_);
        } else {
            PacketEvent rejected;
            rejected.sim_time_s = sim_time_s_;
            rejected.flow_id = flow.flow_id;
            rejected.flow_packet_id = packet.flow_packet_id;
            rejected.hop_id = static_cast<int>(packet.hop);
            rejected.src_node_id = nodes_[radios_[next.src_radio].node].spec->node_id;
            rejected.src_interface_id = radios_[next.src_radio].spec->interface_id;
            rejected.dst_node_id = nodes_[radios_[next.dst_radio].node].spec->node_id;
            rejected.dst_interface_id = radios_[next.dst_radio].spec->interface_id;
            rejected.verdict = forward;
            events_log_.push_back(std::move(rejected));
        }
    } else {
        // End to end. A flow packet is counted as delivered once, however it arrives.
        delivered_packets_.emplace(packet.flow_packet_id, sim_time_s_);
        events_log_.back().delivered_e2e = true;
    }
    schedule_tx(transmission.src_radio, sim_time_s_);
}

// ---------------------------------------------------------------------------
// interference
// ---------------------------------------------------------------------------

std::vector<Interferer> SimulationEngine::active_interferers(std::size_t receiver,
                                                             double time_s) const {
    std::vector<Interferer> active;
    for (const auto& coupling : coupling_.couplers_of(receiver)) {
        bool radiating = on_air_during(coupling.transmitter, time_s, time_s);
        bool jammer = false;
        for (const JammerRuntime& runtime : jammers_) {
            if (runtime.radio == coupling.transmitter &&
                runtime.spec->waveform->is_radiating(time_s, runtime.spec->start_s,
                                                     runtime.spec->stop_s)) {
                radiating = true;
                jammer = true;
            }
        }
        if (radiating) {
            active.push_back({coupling.transmitter, jammer, dbm_to_w(coupling.interference_dbm)});
        }
    }
    return active;
}

}  // namespace wsim::engine
