// nr_bridge.hpp — a BuildPlan assembled on ns-3 with the 5G-LENA module.
//
// This is the only part of the runner that includes ns-3. It is written against the releases
// deploy/Dockerfile.ns3-lena pins, ns-3.49 and 5G-LENA v5.4, and follows their examples.
//
// What it models
//   * A node whose profile has the role of a gateway is a gNB; a node with the role of a
//     terminal is a UE. Terminals attach to the nearest gNB.
//   * The interfaces of the scenario name the one carrier the network runs on, by their center
//     frequency and bandwidth. The channel is 3GPP TR 38.901 (UMa, UMi or RMa), the MAC is an
//     OFDMA scheduler that allocates Physical Resource Blocks (round robin, proportional fair
//     or maximum rate), and handover is 3GPP event A3 over an X2 interface between every pair
//     of gNBs, with the hysteresis, the time to trigger and the minimum time of stay of the run.
//   * A traffic flow is a sequence of UDP packets that the runner numbers itself, sent from its
//     source node to its destination node. The end of a flow that belongs to a gateway node is
//     the remote host behind the core network, as in the examples of the module.
//   * A terminal moves as its profile says: it stands still, or moves at a constant velocity.
//   * A checkpoint is honored by running the same plan again, with the same seed, up to the
//     instant of the checkpoint. The simulator is deterministic, so the run is where it was.
//
// What it reports
//   * The summary counts each flow packet: how many a source admitted, how many reached their
//     destination, and how long those took.
//   * The packet trace holds one row for every flow packet, with whether it was delivered.
//   * The event trace holds every handover and every Control Knob commit.
//
// What it leaves out rather than report what it cannot observe
//   * The radio quantities of one packet (receive power, interference, noise, SINR, error
//     rate). The traces of the module report the SINR of a transport block, not of a packet
//     carried in one, so those columns of the packet trace are null.
//   * A PRB trace. The public trace of the scheduler reports a scheduling's transport block but
//     not the resource blocks it spans, and a span worked out from a block size would be an
//     estimate. None is written until the module reports the spans themselves.

#pragma once

#include <cstddef>
#include <cstdint>
#include <functional>
#include <map>
#include <ostream>
#include <string>
#include <vector>

#include "canonical_traces.hpp"
#include "protocol.hpp"

#include "ns3/antenna-module.h"
#include "ns3/applications-module.h"
#include "ns3/core-module.h"
#include "ns3/internet-module.h"
#include "ns3/mobility-module.h"
#include "ns3/nr-module.h"
#include "ns3/point-to-point-module.h"

namespace wsim_lena::nr {

using namespace ns3;

/// Identifies a packet across the network: the flow it belongs to and its number in that flow.
class FlowHeader : public Header {
 public:
  FlowHeader() = default;
  FlowHeader(std::uint32_t flow, std::uint32_t sequence) : flow_(flow), sequence_(sequence) {}

  static TypeId GetTypeId();
  TypeId GetInstanceTypeId() const override { return GetTypeId(); }

  std::uint32_t GetSerializedSize() const override { return 8; }
  void Serialize(Buffer::Iterator start) const override;
  std::uint32_t Deserialize(Buffer::Iterator start) override;
  void Print(std::ostream& stream) const override;

  std::uint32_t flow() const { return flow_; }
  std::uint32_t sequence() const { return sequence_; }

 private:
  std::uint32_t flow_ = 0;
  std::uint32_t sequence_ = 0;
};

/// Sends the packets of one flow, at a constant rate or as a Poisson process.
class FlowSource : public Application {
 public:
  /// Called with the flow and the number of every packet the source admits.
  using Admitted = std::function<void(std::uint32_t, std::uint32_t)>;

  FlowSource() = default;
  FlowSource(std::uint32_t flow,
             Ipv4Address destination,
             std::uint16_t port,
             std::uint32_t packet_bytes,
             double packets_per_second,
             bool poisson,
             int64_t stream,
             const Admitted& on_admitted);

  static TypeId GetTypeId();

 private:
  void StartApplication() override;
  void StopApplication() override;
  void SendNext();

  std::uint32_t flow_ = 0;
  Ipv4Address destination_;
  std::uint16_t port_ = 0;
  std::uint32_t packet_bytes_ = 0;
  double mean_interval_s_ = 0.0;
  bool poisson_ = false;
  Admitted on_admitted_;
  Ptr<UniformRandomVariable> random_;
  Ptr<Socket> socket_;
  std::uint32_t next_ = 0;
  EventId next_send_;
};

/// Receives the packets that reach a node, and reports the flow and number of each.
class FlowSink : public Application {
 public:
  /// Called with the flow and the number of a packet that arrived.
  using Arrived = std::function<void(std::uint32_t, std::uint32_t)>;

  FlowSink() = default;
  FlowSink(std::uint16_t port, const Arrived& on_arrived);

  static TypeId GetTypeId();

 private:
  void StartApplication() override;
  void StopApplication() override;
  void Receive(Ptr<Socket> socket);

  std::uint16_t port_ = 0;
  Arrived on_arrived_;
  Ptr<Socket> socket_;
};

/// One network of a BuildPlan on the simulator, and what the run did on it.
class Bridge {
 public:
  /// What a run asks of the models the engine has of its own.
  struct Parameters {
    std::string scenario = "UMa";  // the TR 38.901 scenario: UMa, UMi or RMa
    std::string scheduler = "RR";  // the OFDMA scheduler: RR, PF or MR
    double hysteresis_db = 3.0;
    double time_to_trigger_s = 0.256;
    double handover_min_time_of_stay_s = 0.0;
  };

  /// How many nodes, stations and terminals the run has.
  struct Counts {
    std::int64_t nodes = 0;
    std::int64_t gnbs = 0;
    std::int64_t ues = 0;
  };

  /// One flow packet, from the moment its source admitted it.
  struct Packet {
    std::size_t flow = 0;
    std::uint32_t sequence = 0;
    Time admitted;
    bool delivered = false;
    Time arrived;
  };

  /// One engine event, for the event trace of the run.
  struct Event {
    Time at;
    std::string kind;
    std::string target;
    Json payload;
  };

  /// A Control Knob commit the engine was given, to apply again when a run resumes.
  struct Commit {
    double apply_at_s = 0.0;
    std::string target_id;
    std::string knob_id;
    Json value;
  };

  static constexpr const char* kTxPowerKnob = "radio.tx_power_dbm";
  static constexpr const char* kHysteresisKnob = "handover.hysteresis_db";
  static constexpr const char* kTimeToTriggerKnob = "handover.time_to_trigger_s";
  static constexpr const char* kMinTimeOfStayKnob = "handover.min_time_of_stay_s";

  /// The Control Knobs this engine has, with the id of the target they are written to.
  static const std::map<std::string, std::string>& knobs();

  /// Build the network of ``plan``. The simulator is at virtual time 0 afterwards.
  Counts assemble(const Json& plan, const Parameters& parameters, std::uint64_t seed);

  /// Run until virtual time reaches ``target_s``. Nothing happens if it is already there.
  void advance(double target_s,
               double progress_interval_s,
               const std::function<void(double)>& on_progress);

  /// Apply one Control Knob commit, as the ``apply_knob`` request carries it.
  void apply(const Json& commit);

  /// Whether ``target_id`` names a node of the run, as ``node:<id>``.
  bool knows(const std::string& target_id) const;

  /// A view of one node of the run, with the members of the platform's SimViewSnapshot.
  Json view(const std::string& target_id) const;

  /// The commits the engine was given, as a checkpoint records them.
  Json recorded_commits() const;

  /// Give the commits of a checkpoint back to the engine, to apply at their instants.
  void replay(const Json& commits);

  /// Release the network and everything the simulator holds.
  void release();

  double now() const { return Simulator::Now().GetSeconds(); }
  double duration() const { return duration_s_; }
  /// How long one slot of the carrier lasts, in seconds.
  double slot_duration_s() const { return 0.001 / static_cast<double>(1U << numerology_); }
  std::int64_t handovers() const { return static_cast<std::int64_t>(handovers_); }
  const std::vector<Packet>& packets() const { return packets_; }
  const std::vector<std::string>& flow_ids() const { return flow_ids_; }
  const std::map<std::string, std::string>& flows() const { return flow_endpoints_; }

  /// The run's packet trace: one row for every flow packet its sources admitted so far.
  parquet::Table packet_trace() const;
  /// The run's event trace, in virtual-time order.
  parquet::Table event_trace() const;
  /// The run's metrics, in the fields of the platform's SimulationMetricsSummary.
  Json metrics() const;
  /// What the engine left out of what it reports, each with its reason.
  std::vector<std::string> warnings() const;

 private:
  /// What one profile of the scenario says about a node, as far as the engine uses it.
  struct Profile {
    std::string role;
    std::string id;
    Vector velocity{0.0, 0.0, 0.0};
    double center_frequency_hz = 0.0;
    double bandwidth_hz = 0.0;
    double tx_power_dbm = 0.0;
  };

  Ptr<Node> make_node(const std::string& id, const Json& spec, const Profile& profile);
  Profile read_profile(const std::string& id, const Json& profile) const;
  void install_traffic(const Json& scenario, Ptr<Node> remote_host, Ipv4Address remote_address);
  void note(Time at, const std::string& kind, const std::string& target, Json payload);
  void report_progress(double at, const std::function<void(double)>& on_progress);
  void set_tx_power(const std::string& node_id, double dbm);

  void on_handover_start(std::string path,
                         std::uint64_t imsi,
                         std::uint16_t cell_id,
                         std::uint16_t rnti,
                         std::uint16_t target_cell);
  void on_handover_end(std::string path,
                       std::uint64_t imsi,
                       std::uint16_t cell_id,
                       std::uint16_t rnti);
  void on_downlink_sinr(std::string path,
                        std::uint16_t cell_id,
                        std::uint16_t rnti,
                        double sinr_db,
                        std::uint16_t bwp);

  /// The id of the node a trace source's path addresses, or "" when it addresses none.
  std::string node_of_path(const std::string& path) const;
  static void check_handover_values(const Parameters& parameters);

  Parameters parameters_;
  double duration_s_ = 0.0;
  std::uint8_t numerology_ = 1;  // 15 kHz x 2^numerology is the spacing of the subcarriers

  // The network
  Ptr<NrHelper> helper_;
  Ptr<NrPointToPointEpcHelper> epc_;
  std::map<std::string, Ptr<Node>> gnb_nodes_;
  std::map<std::string, Ptr<Node>> ue_nodes_;
  std::map<std::string, Ptr<NrGnbNetDevice>> gnb_devices_;
  std::map<std::string, Ptr<NrUeNetDevice>> ue_devices_;
  std::map<std::uint32_t, std::string> node_ids_;  // by the index of the node in NodeList
  std::map<std::uint16_t, std::string> gnb_of_cell_;
  std::map<std::string, Ipv4Address> ue_addresses_;
  std::map<std::string, double> downlink_sinr_db_;
  std::vector<std::string> flow_ids_;
  std::map<std::string, std::string> flow_endpoints_;  // flow id -> "source>destination"
  int64_t next_stream_ = 1000;

  // What the run did
  std::vector<Packet> packets_;
  std::vector<Event> events_;
  std::vector<Commit> commits_;
  std::vector<std::string> warnings_;
  std::size_t handovers_ = 0;
};

}  // namespace wsim_lena::nr
