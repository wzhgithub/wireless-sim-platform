// The discrete-event runtime of the standalone engine.
//
// `SimulationEngine` executes one `BuiltScenario`: traffic flows emit packets, the Logical Link
// graph routes them hop by hop, radios put them on the air under their MAC's discipline, and the
// Unified Per-Packet Adjudication Chain decides every reception, with interference summed from
// the transmitters of the Interference Coupling graph that are on the air.
//
// Control is tick-batched (ADR-0009): the Python side advances the engine with `run_until`, reads
// `snapshot`s, and hands over `KnobCommit`s; a commit takes effect no earlier than its
// `apply_at_s`, at the boundary its knob declares, and the dual graph is recomputed before the
// next adjudication. The engine never calls back into Python per packet.
//
// Everything the engine does is a pure function of (BuildPlan, Materialized IR, seed, commits):
// the event order is (time, sequence number), every container is ordered, and each random stream
// is `DeterministicRng(base_seed, stream_key)`.
#pragma once

#include <cstdint>
#include <deque>
#include <map>
#include <memory>
#include <optional>
#include <queue>
#include <set>
#include <string>
#include <vector>

#include "adjudication.hpp"
#include "capability_manifest.hpp"
#include "dual_graph.hpp"
#include "json.hpp"
#include "ns3_runtime.hpp"
#include "scenario.hpp"

namespace wsim::engine {

/// One scheduled Control Knob commit (the frozen `ScheduledKnobCommit`).
struct KnobCommit {
    double apply_at_s = 0.0;
    std::string target_id;
    std::string knob_id;
    json::Value value;
    /// The frozen `ApplyBoundary` spelling.
    std::string apply_boundary;
    std::string source_instance_id;
};

/// What became of a commit when the engine accepted it.
struct CommitResult {
    /// True when the new value was already in effect; false while it waits for its boundary.
    bool applied = false;
    /// When the value is (or was) scheduled to take effect.
    double effective_at_s = 0.0;
};

/// The engine's record of one packet event: the frozen `PacketEventRecord` fields.
struct PacketEvent {
    double sim_time_s = 0.0;
    std::string flow_id;
    std::string flow_packet_id;
    int hop_id = 0;
    std::string transmission_id;
    int attempt_id = 1;
    std::string src_node_id;
    std::string src_interface_id;
    std::string dst_node_id;
    std::string dst_interface_id;
    bool over_the_air = false;  // false for a packet the MAC gates rejected before transmission
    bool delivered_e2e = false; // this hop completed the packet's end-to-end delivery
    PacketVerdict verdict;

    json::Value to_json() const;
};

class SimulationEngine : private InterferenceSource {
  public:
    /// Build the scenario's world and schedule its traffic and faults. The adjudication chain is
    /// the scenario's own; in a build with ns-3 linked, ns-3 supplies the propagation loss model,
    /// the built-in antenna gains and the event clock.
    static std::unique_ptr<SimulationEngine> build(const BuiltScenario& scenario, std::int64_t seed);

    /// Releases the process-wide simulator state a linked ns-3 runtime holds.
    ~SimulationEngine();

    double sim_time_s() const noexcept { return sim_time_s_; }
    double duration_s() const noexcept { return duration_s_; }
    /// The clock has reached the end of the scenario.
    bool finished() const noexcept { return sim_time_s_ >= duration_s_; }

    /// Advance the clock to `min(target_time_s, duration_s)`, processing every event due.
    /// @throws EngineError `ENGINE_STATE_ERROR` when asked to step backwards.
    void run_until(double target_time_s);

    /// A `SimViewSnapshot` of one canonical target id (`node:`, `iface:`, `subnet:` or `global`).
    /// @throws EngineError `ENGINE_STATE_ERROR` for an unknown or malformed target.
    json::Value snapshot(const std::string& target_id) const;

    /// Accept a Control Knob commit and schedule it for its boundary.
    /// @throws EngineError `ENGINE_VALIDATION_ERROR` when the knob, target, boundary or value is
    /// not what the engine's manifest declares.
    CommitResult apply_knob(const KnobCommit& commit);

    /// The result of the run so far, as the engine reports it.
    json::Value collect() const;

    /// Statistics of the current Interference Coupling graph.
    std::size_t interference_edge_count() const noexcept { return coupling_.edge_count(); }
    std::size_t interference_evaluated_pairs() const noexcept { return coupling_.evaluated_pairs(); }
    std::size_t pending_commits() const noexcept;
    std::size_t applied_commits() const noexcept { return applied_commits_; }

  private:
    /// A jammer mounted on one Radio Interface.
    struct JammerRuntime {
        const JammerSpec* spec = nullptr;
        std::size_t radio = 0;
    };

    /// Events due within this margin of the target time are processed.
    static constexpr double kTimeEpsilonS = 1e-12;

    /// The first frame boundary at or after `time_s` for frames of `frame_s` seconds.
    static double next_boundary(double time_s, double frame_s);

    struct Node {
        const NodeSpec* spec = nullptr;
        bool failed = false;
        bool sleeping = false;
        std::vector<std::size_t> radios;
    };

    struct Radio {
        std::size_t node = 0;
        const RadioSpec* spec = nullptr;
        std::string id;  // "<node>/<interface>"
        double tx_power_dbm = 0.0;
        double band_center_hz = 0.0;
        std::deque<std::size_t> queue;        // packets waiting to be transmitted
        bool tx_scheduled = false;             // a TxStart event for this radio is pending
        std::optional<std::size_t> on_air;     // index of the transmission in progress
        std::vector<std::pair<double, double>> air_time;  // recent transmissions [start, end)
        DeterministicRng mac_rng{std::uint64_t{0}};
        std::optional<std::pair<double, double>> last_reception;  // (sinr_db, interference_dbm)
        double last_reception_time_s = -1.0;
    };

    struct Packet {
        std::size_t flow = 0;
        std::size_t index = 0;
        std::string flow_packet_id;
        double generated_at_s = 0.0;
        std::vector<std::size_t> route;  // link indices of the Logical Link graph
        std::size_t hop = 0;
    };

    struct Transmission {
        std::size_t packet = 0;
        std::size_t src_radio = 0;
        std::size_t dst_radio = 0;
        double start_s = 0.0;
        double end_s = 0.0;
        int attempt_id = 1;
    };

    struct Event {
        enum class Kind : std::uint8_t { PacketReady, TxStart, TxEnd, Commit };
        double time_s;
        std::uint64_t sequence;  // breaks ties in scheduling order
        Kind kind;
        std::size_t a;
        std::size_t b;
        // Later time first, so the queue's top is the earliest event.
        bool operator<(const Event& other) const {
            return time_s != other.time_s ? time_s > other.time_s : sequence > other.sequence;
        }
    };

    struct PendingCommit {
        KnobCommit commit;
        const KnobDefinition* knob = nullptr;
        std::size_t node = 0;    // for node-level knobs
        std::size_t radio = 0;   // for interface-level knobs
        std::string subnet;      // for subnet-level knobs
        bool applied = false;
        /// Instant the value took effect (valid once `applied`).
        double effective_at_s = 0.0;
    };


    SimulationEngine(const BuiltScenario& scenario, UnifiedPerPacketAdjudicationChain chain);

  public:
    // The engine hands out `this` as its own InterferenceSource: it cannot be copied or moved.
    SimulationEngine(const SimulationEngine&) = delete;
    SimulationEngine& operator=(const SimulationEngine&) = delete;

  private:
    // InterferenceSource
    std::vector<Interferer> active_interferers(std::size_t receiver, double time_s) const override;

    void refresh_views();
    void rebuild_graphs();
    void push_event(double time_s, Event::Kind kind, std::size_t a, std::size_t b);
    void schedule_tx(std::size_t radio, double from_s);
    bool on_air_during(std::size_t radio, double begin_s, double end_s) const;
    bool medium_busy(std::size_t radio, double time_s) const;
    void on_packet_ready(std::size_t flow, std::size_t packet);
    void on_tx_start(std::size_t radio);
    void on_tx_end(std::size_t transmission);
    void on_commit(std::size_t pending_index);
    void apply(PendingCommit& pending);
    double frame_duration_s(std::size_t node) const;
    json::Value aggregate(const std::vector<std::size_t>& nodes, const std::string& target_id,
                          std::optional<std::size_t> only_radio) const;

    double duration_s_ = 0.0;
    double sim_time_s_ = 0.0;
    std::int64_t seed_ = 0;
    const BuiltScenario* scenario_ = nullptr;
    UnifiedPerPacketAdjudicationChain chain_;
    DeterministicRng crc_rng_;
    /// The ns-3 world, in a build that links ns-3; otherwise null.
    std::unique_ptr<Ns3Runtime> ns3_;
    /// Adapters that route the chain's path loss and built-in antenna gains to ns-3.
    std::unique_ptr<PathLoss> ns3_path_loss_;
    std::vector<std::unique_ptr<AntennaGain>> ns3_antennas_;

    std::vector<Node> nodes_;
    std::vector<Radio> radios_;
    std::vector<JammerRuntime> jammers_;
    /// RadioView of `radios_[i]` at index `i`: what both graphs are rebuilt from.
    std::vector<RadioView> views_;
    std::map<std::string, std::size_t, std::less<>> node_index_;
    std::map<std::string, std::size_t, std::less<>> radio_index_;  // by "<node>/<interface>"
    const std::vector<LogicalLinkSpec>* links_ = nullptr;
    const std::vector<TrafficFlowSpec>* flows_ = nullptr;
    InterferencePruning pruning_;
    EnvironmentSpec environment_;
    double default_frame_duration_s_ = 0.01;
    std::map<std::string, double, std::less<>> subnet_frame_duration_s_;

    LogicalGraph logical_;
    InterferenceCouplingGraph coupling_;
    std::priority_queue<Event> events_;
    std::uint64_t next_sequence_ = 0;

    std::vector<Packet> packets_;
    std::vector<Transmission> transmissions_;
    std::vector<PacketEvent> events_log_;
    /// flow_packet_id -> the instant its source generated it
    std::map<std::string, double, std::less<>> generated_at_;
    /// flow_packet_id -> the instant its last hop was delivered
    std::map<std::string, double, std::less<>> delivered_packets_;
    std::vector<PendingCommit> pending_;
    std::size_t applied_commits_ = 0;
};

}  // namespace wsim::engine
