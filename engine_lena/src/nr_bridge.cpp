// nr_bridge.cpp — the bridge between wsim_lena_runner and ns-3 with the 5G-LENA module.
//
// What the bridge models and what it reports is set out at the top of nr_bridge.hpp.

#include "nr_bridge.hpp"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <set>
#include <utility>

namespace wsim_lena::nr {

NS_OBJECT_ENSURE_REGISTERED(FlowHeader);
NS_OBJECT_ENSURE_REGISTERED(FlowSource);
NS_OBJECT_ENSURE_REGISTERED(FlowSink);

namespace {

const char* kPropagation = "prop.nr_38901.v1";
const char* kMac = "mac.nr_ofdma.v1";
const char* kAntenna = "ant.isotropic.v1";

/// The member ``key`` of ``value``, which a plan cannot do without.
const Json& member(const Json& value, const char* key) {
  const Json* found = value.find(key);
  if (found == nullptr) {
    throw EngineError(error_code::kPrepareFailed,
                      std::string("the BuildPlan has no '") + key + "'");
  }
  return *found;
}

/// A refusal that says which model the scenario asked for and the engine does not have.
EngineError unimplemented(const std::string& what, const std::string& model_type) {
  return EngineError(error_code::kCapabilityMismatch, what,
                     Json::object().set("model_type", model_type));
}

/// The bandwidths in Hz of the FR1 carriers the module runs.
const std::set<double>& fr1_bandwidths() {
  static const std::set<double> bandwidths = {5e6,  10e6,  15e6,  20e6, 25e6,  30e6,
                                              40e6, 50e6,  60e6,  70e6, 80e6,  90e6,
                                              100e6};
  return bandwidths;
}

/// The TypeId name of the OFDMA scheduler a run asks for by its short name.
std::string scheduler_type(const std::string& name) {
  if (name == "RR") return "ns3::NrMacSchedulerOfdmaRR";
  if (name == "PF") return "ns3::NrMacSchedulerOfdmaPF";
  if (name == "MR") return "ns3::NrMacSchedulerOfdmaMR";
  throw EngineError(error_code::kPrepareFailed,
                    "the scheduler of a run is one of RR, PF and MR",
                    Json::object().set("scheduler", name));
}

/// ``number`` as six digits, as the platform writes the number of a packet in its flow.
std::string six_digits(std::uint32_t number) {
  std::string digits = std::to_string(number);
  return std::string(6 < digits.size() ? 0 : 6 - digits.size(), '0') + digits;
}

/// The A3 algorithm of one gNB, or null when the gNB was given another handover algorithm.
Ptr<NrA3RsrpHandoverAlgorithm> a3_of(Ptr<NrGnbNetDevice> device) {
  PointerValue value;
  device->GetAttribute("NrHandoverAlgorithm", value);
  return DynamicCast<NrA3RsrpHandoverAlgorithm>(value.Get<NrHandoverAlgorithm>());
}

}  // namespace

// ---------------------------------------------------------------------------
// The packets of a flow
// ---------------------------------------------------------------------------

TypeId FlowHeader::GetTypeId() {
  static TypeId id = TypeId("wsim::FlowHeader").SetParent<Header>().AddConstructor<FlowHeader>();
  return id;
}

void FlowHeader::Serialize(Buffer::Iterator start) const {
  start.WriteHtonU32(flow_);
  start.WriteHtonU32(sequence_);
}

std::uint32_t FlowHeader::Deserialize(Buffer::Iterator start) {
  flow_ = start.ReadNtohU32();
  sequence_ = start.ReadNtohU32();
  return GetSerializedSize();
}

void FlowHeader::Print(std::ostream& stream) const { stream << flow_ << '#' << sequence_; }

TypeId FlowSource::GetTypeId() {
  static TypeId id =
      TypeId("wsim::FlowSource").SetParent<Application>().AddConstructor<FlowSource>();
  return id;
}

FlowSource::FlowSource(std::uint32_t flow,
                       Ipv4Address destination,
                       std::uint16_t port,
                       std::uint32_t packet_bytes,
                       double packets_per_second,
                       bool poisson,
                       int64_t stream,
                       const Admitted& on_admitted)
    : flow_(flow),
      destination_(destination),
      port_(port),
      packet_bytes_(packet_bytes),
      mean_interval_s_(1.0 / packets_per_second),
      poisson_(poisson),
      on_admitted_(on_admitted) {
  random_ = CreateObject<UniformRandomVariable>();
  random_->SetStream(stream);  // its own deterministic stream, for a Poisson flow
}

void FlowSource::StartApplication() {
  if (socket_ == nullptr) {
    socket_ = Socket::CreateSocket(GetNode(), UdpSocketFactory::GetTypeId());
    socket_->Connect(InetSocketAddress(destination_, port_));
  }
  SendNext();
}

void FlowSource::StopApplication() {
  Simulator::Cancel(next_send_);
  if (socket_ != nullptr) {
    socket_->Close();
    socket_ = nullptr;
  }
}

void FlowSource::SendNext() {
  Ptr<Packet> packet = Create<Packet>(std::max<std::uint32_t>(packet_bytes_, 8) - 8);
  packet->AddHeader(FlowHeader(flow_, next_));
  // A socket that refuses the packet, because its send buffer is full, has lost it. The flow
  // admitted it all the same, which is what the platform's count of packets reports.
  static_cast<void>(socket_->Send(packet));
  if (on_admitted_) {
    on_admitted_(flow_, next_);
  }
  ++next_;
  const double gap =
      poisson_ ? -std::log(1.0 - random_->GetValue()) * mean_interval_s_ : mean_interval_s_;
  next_send_ = Simulator::Schedule(Seconds(gap), &FlowSource::SendNext, this);
}

TypeId FlowSink::GetTypeId() {
  static TypeId id =
      TypeId("wsim::FlowSink").SetParent<Application>().AddConstructor<FlowSink>();
  return id;
}

FlowSink::FlowSink(std::uint16_t port, const Arrived& on_arrived)
    : port_(port), on_arrived_(on_arrived) {}

void FlowSink::StartApplication() {
  if (socket_ == nullptr) {
    socket_ = Socket::CreateSocket(GetNode(), UdpSocketFactory::GetTypeId());
    socket_->Bind(InetSocketAddress(Ipv4Address::GetAny(), port_));
    socket_->SetRecvCallback(MakeCallback(&FlowSink::Receive, this));
  }
}

void FlowSink::StopApplication() {
  if (socket_ != nullptr) {
    socket_->Close();
    socket_ = nullptr;
  }
}

void FlowSink::Receive(Ptr<Socket> socket) {
  while (Ptr<Packet> packet = socket->Recv()) {
    FlowHeader header;
    if (packet->PeekHeader(header) && on_arrived_) {
      on_arrived_(header.flow(), header.sequence());
    }
  }
}

// ---------------------------------------------------------------------------
// Building the network
// ---------------------------------------------------------------------------

const std::map<std::string, std::string>& Bridge::knobs() {
  // Each Control Knob, and the level of the target it is written to.
  static const std::map<std::string, std::string> knobs = {
      {kTxPowerKnob, "interface"},
      {kHysteresisKnob, "global"},
      {kTimeToTriggerKnob, "global"},
      {kMinTimeOfStayKnob, "global"},
  };
  return knobs;
}

void Bridge::check_handover_values(const Parameters& parameters) {
  if (parameters.hysteresis_db < -15.0 || parameters.hysteresis_db > 15.0) {
    throw EngineError(error_code::kPrepareFailed,
                      "the hysteresis of event A3 is between -15 dB and 15 dB",
                      Json::object().set("hysteresis_db", parameters.hysteresis_db));
  }
  if (parameters.time_to_trigger_s < 0.0 || parameters.handover_min_time_of_stay_s < 0.0) {
    throw EngineError(error_code::kPrepareFailed,
                      "the time to trigger and the minimum time of stay of a handover are not"
                      " negative");
  }
}

Bridge::Profile Bridge::read_profile(const std::string& id, const Json& profile) const {
  Profile read;
  read.id = id;
  read.role = profile.string("role");
  if (read.role != "gateway" && read.role != "terminal") {
    throw EngineError(
        error_code::kPrepareFailed,
        "this engine gives a node the role of a gateway, which is a gNB, or of a terminal, which"
        " is a UE; profile '" +
            id + "' gives it the role of a " + read.role,
        Json::object().set("profile_id", id).set("role", read.role));
  }
  const Json& mobility = member(profile, "mobility");
  const std::string mobility_type = mobility.string("type");
  if (mobility_type == "mob.linear.v1") {
    const Json::Array& parts = member(member(mobility, "params"), "velocity_mps").items();
    if (parts.size() != 3) {
      throw EngineError(error_code::kPrepareFailed,
                        "velocity_mps names the three components of a velocity",
                        Json::object().set("profile_id", id));
    }
    read.velocity = Vector(parts[0].as_number(), parts[1].as_number(), parts[2].as_number());
  } else if (mobility_type != "mob.static.v1") {
    throw unimplemented("this engine moves a node as mob.static.v1 or mob.linear.v1, and profile '" +
                            id + "' names another mobility model",
                        mobility_type);
  }
  const Json::Array& interfaces = member(profile, "interfaces").items();
  if (interfaces.empty()) {
    throw EngineError(error_code::kPrepareFailed,
                      "profile '" + id + "' has no interface",
                      Json::object().set("profile_id", id));
  }
  for (const Json& radio : interfaces) {
    const std::string antenna = member(radio, "antenna").string("type");
    if (antenna != kAntenna) {
      throw unimplemented("this engine radiates through an isotropic antenna (ant.isotropic.v1)"
                          " and does not implement the antenna model profile '" +
                              id + "' names",
                          antenna);
    }
    const std::string mac = member(radio, "protocol_stack").string("type");
    if (mac != kMac) {
      throw unimplemented("this engine runs the NR OFDMA MAC (mac.nr_ofdma.v1) and does not"
                          " implement the protocol stack profile '" +
                              id + "' names",
                          mac);
    }
    const double center = radio.number("band_center_hz");
    const double bandwidth = radio.number("bandwidth_hz");
    if (read.bandwidth_hz > 0.0 &&
        (center != read.center_frequency_hz || bandwidth != read.bandwidth_hz)) {
      throw EngineError(error_code::kPrepareFailed,
                        "this engine runs one carrier; the interfaces of profile '" + id +
                            "' name more than one",
                        Json::object().set("profile_id", id));
    }
    read.center_frequency_hz = center;
    read.bandwidth_hz = bandwidth;
    read.tx_power_dbm = radio.number("tx_power_dbm");
  }
  return read;
}

Ptr<Node> Bridge::make_node(const std::string& id, const Json& spec, const Profile& profile) {
  const Json::Array& coordinates = member(spec, "position_m").items();
  if (coordinates.size() != 3) {
    throw EngineError(error_code::kPrepareFailed,
                      "position_m names the three coordinates of a position",
                      Json::object().set("node_id", id));
  }
  Ptr<Node> node = CreateObject<Node>();
  Ptr<ConstantVelocityMobilityModel> movement = CreateObject<ConstantVelocityMobilityModel>();
  movement->SetPosition(Vector(coordinates[0].as_number(), coordinates[1].as_number(),
                               coordinates[2].as_number()));
  movement->SetVelocity(profile.velocity);
  node->AggregateObject(movement);
  node_ids_.emplace(node->GetId(), id);
  return node;
}

void Bridge::set_tx_power(const std::string& node_id, double dbm) {
  const auto station = gnb_devices_.find(node_id);
  if (station != gnb_devices_.end()) {
    NrHelper::GetGnbPhy(station->second, 0)->SetTxPower(dbm);
    return;
  }
  NrHelper::GetUePhy(ue_devices_.at(node_id), 0)->SetTxPower(dbm);
}

Bridge::Counts Bridge::assemble(const Json& plan, const Parameters& parameters,
                                std::uint64_t seed) {
  release();
  parameters_ = parameters;
  RngSeedManager::SetSeed(1);
  RngSeedManager::SetRun(seed);  // the run's seed is the run number of every random stream

  // What the scenario asks of the models, and what the engine cannot give
  const Json& scenario = member(plan, "expanded_scenario");
  duration_s_ = member(scenario, "duration_s").as_number();
  const Json* materialized = plan.find("materialized_irs");
  if (materialized != nullptr && materialized->is_array() && !materialized->items().empty()) {
    throw unimplemented("this engine runs the models of ns-3 and 5G-LENA and reads no Materialized"
                        " IR, and the plan relies on some",
                        "materialized_ir");
  }
  const Json& propagation = member(member(scenario, "environment"), "propagation");
  if (propagation.string("type") != kPropagation) {
    throw unimplemented("this engine propagates with 3GPP TR 38.901 (prop.nr_38901.v1) and does"
                        " not implement the propagation model the scenario names",
                        propagation.string("type"));
  }
  const Json* asked = propagation.find("params");
  if (asked != nullptr) {
    const Json* channel_scenario = asked->find("scenario");
    if (channel_scenario != nullptr) {
      parameters_.scenario = channel_scenario->as_string();
    }
    const Json* scheduler = asked->find("scheduler");
    if (scheduler != nullptr) {
      parameters_.scheduler = scheduler->as_string();
    }
  }
  if (parameters_.scenario != "UMa" && parameters_.scenario != "UMi" &&
      parameters_.scenario != "RMa") {
    throw EngineError(error_code::kPrepareFailed,
                      "the TR 38.901 scenario of a run is UMa, UMi or RMa",
                      Json::object().set("scenario", parameters_.scenario));
  }
  check_handover_values(parameters_);
  const std::string scheduler_type_name = scheduler_type(parameters_.scheduler);

  const Json& profiles = member(scenario, "node_profiles");
  std::map<std::string, Profile> read;
  for (const auto& [profile_id, profile] : profiles.members()) {
    read.emplace(profile_id, read_profile(profile_id, profile));
  }
  Profile carrier;
  bool have_carrier = false;
  std::map<std::string, double> transmit_power_of;
  for (const auto& [id, spec] : member(scenario, "nodes").members()) {
    const auto profile = read.find(spec.string("profile_id"));
    if (profile == read.end()) {
      throw EngineError(error_code::kPrepareFailed,
                        "node '" + id + "' has no profile in the scenario",
                        Json::object().set("node_id", id));
    }
    Ptr<Node> node = make_node(id, spec, profile->second);
    transmit_power_of.emplace(id, profile->second.tx_power_dbm);
    if (profile->second.role == "gateway") {
      gnb_nodes_.emplace(id, node);
    } else {
      ue_nodes_.emplace(id, node);
    }
    if (have_carrier && (profile->second.center_frequency_hz != carrier.center_frequency_hz ||
                         profile->second.bandwidth_hz != carrier.bandwidth_hz)) {
      throw EngineError(error_code::kPrepareFailed,
                        "this engine runs one carrier; the interfaces of the scenario name more"
                        " than one",
                        Json::object().set("node_id", id));
    }
    carrier = profile->second;
    have_carrier = true;
  }
  if (gnb_nodes_.empty() || ue_nodes_.empty()) {
    throw EngineError(error_code::kPrepareFailed,
                      "a run needs at least one node of the role of a gateway, which is a gNB, and"
                      " one of the role of a terminal, which is a UE");
  }
  if (carrier.center_frequency_hz < 0.45e9 || carrier.center_frequency_hz >= 7.125e9 ||
      fr1_bandwidths().count(carrier.bandwidth_hz) == 0) {
    throw EngineError(error_code::kPrepareFailed,
                      "this engine runs one FR1 carrier whose bandwidth is one of 5, 10, 15, 20,"
                      " 25, 30, 40, 50, 60, 70, 80, 90 and 100 MHz",
                      Json::object()
                          .set("band_center_hz", carrier.center_frequency_hz)
                          .set("bandwidth_hz", carrier.bandwidth_hz));
  }

  // The core network, and the radio access network on the one carrier
  epc_ = CreateObject<NrPointToPointEpcHelper>();
  helper_ = CreateObject<NrHelper>();
  helper_->SetEpcHelper(epc_);
  const auto [remote_host, remote_address] =
      epc_->SetupRemoteHost("100Gb/s", 1500, Seconds(0));

  CcBwpCreator creator;
  OperationBandInfo band = creator.CreateOperationBandContiguousCc(
      CcBwpCreator::SimpleOperationBandConf(carrier.center_frequency_hz, carrier.bandwidth_hz, 1));
  Ptr<NrChannelHelper> channel = CreateObject<NrChannelHelper>();
  channel->ConfigureFactories(parameters_.scenario, "Default", "ThreeGpp");  // TR 38.901
  channel->AssignChannelsToBands({band});
  BandwidthPartInfoPtrVector parts = CcBwpCreator::GetAllBwps({band});

  helper_->SetSchedulerTypeId(TypeId::LookupByName(scheduler_type_name));
  helper_->SetAttribute("HandoverAlgorithm", StringValue("ns3::NrA3RsrpHandoverAlgorithm"));
  helper_->SetGnbPhyAttribute("Numerology", UintegerValue(numerology_));
  helper_->SetUePhyAttribute("Numerology", UintegerValue(numerology_));

  NodeContainer station_nodes;
  NodeContainer terminal_nodes;
  for (const auto& [id, node] : gnb_nodes_) {
    station_nodes.Add(node);
  }
  for (const auto& [id, node] : ue_nodes_) {
    terminal_nodes.Add(node);
  }
  NetDeviceContainer station_devices = helper_->InstallGnbDevice(station_nodes, parts);
  NetDeviceContainer terminal_devices = helper_->InstallUeDevice(terminal_nodes, parts);
  for (uint32_t index = 0; index < station_nodes.GetN(); ++index) {
    Ptr<Node> node = station_nodes.Get(index);
    Ptr<NrGnbNetDevice> device = DynamicCast<NrGnbNetDevice>(node->GetDevice(0));
    gnb_devices_.emplace(node_ids_.at(node->GetId()), device);
    gnb_of_cell_.emplace(device->GetCellId(), node_ids_.at(node->GetId()));
  }
  for (uint32_t index = 0; index < terminal_nodes.GetN(); ++index) {
    Ptr<Node> node = terminal_nodes.Get(index);
    ue_devices_.emplace(node_ids_.at(node->GetId()),
                        DynamicCast<NrUeNetDevice>(node->GetDevice(0)));
  }

  // An X2 interface between every two stations, for the handovers between them
  for (uint32_t first = 0; first < station_nodes.GetN(); ++first) {
    for (uint32_t second = first + 1; second < station_nodes.GetN(); ++second) {
      epc_->AddX2Interface(station_nodes.Get(first), station_nodes.Get(second));
    }
  }

  InternetStackHelper internet;
  internet.Install(terminal_nodes);
  Ipv4InterfaceContainer terminal_addresses = epc_->AssignUeIpv4Address(terminal_devices);
  Ipv4StaticRoutingHelper routing;
  for (uint32_t index = 0; index < terminal_nodes.GetN(); ++index) {
    Ptr<Node> node = terminal_nodes.Get(index);
    routing.GetStaticRouting(node->GetObject<Ipv4>())
        ->SetDefaultRoute(epc_->GetUeDefaultGatewayAddress(), 1);
    ue_addresses_.emplace(node_ids_.at(node->GetId()), terminal_addresses.GetAddress(index));
  }
  helper_->AttachToClosestGnb(terminal_devices, station_devices);

  for (const auto& [id, device] : gnb_devices_) {
    device->GetRrc()->SetAttribute("HandoverMinTimeOfStay",
                                   TimeValue(Seconds(parameters_.handover_min_time_of_stay_s)));
    Ptr<NrA3RsrpHandoverAlgorithm> algorithm = a3_of(device);
    if (algorithm == nullptr) {
      throw EngineError(error_code::kExecution,
                        "a gNB was not given the event A3 handover algorithm");
    }
    algorithm->SetAttribute("Hysteresis", DoubleValue(parameters_.hysteresis_db));
    algorithm->SetAttribute("TimeToTrigger", TimeValue(Seconds(parameters_.time_to_trigger_s)));
  }
  for (const auto& [id, device] : gnb_devices_) {
    set_tx_power(id, transmit_power_of.at(id));  // that of the node's own profile
  }
  for (const auto& [id, device] : ue_devices_) {
    set_tx_power(id, transmit_power_of.at(id));
  }

  // What the engine observes of the run
  Config::Connect("/NodeList/*/DeviceList/*/NrUeRrc/HandoverStart",
                  MakeCallback(&Bridge::on_handover_start, this));
  Config::Connect("/NodeList/*/DeviceList/*/NrUeRrc/HandoverEndOk",
                  MakeCallback(&Bridge::on_handover_end, this));
  Config::Connect("/NodeList/*/DeviceList/*/ComponentCarrierMapUe/*/NrUePhy/DlDataSinr",
                  MakeCallback(&Bridge::on_downlink_sinr, this));

  next_stream_ = helper_->AssignStreams(NetDeviceContainer(station_devices, terminal_devices), 1);
  install_traffic(scenario, remote_host, remote_address);
  Simulator::Stop(Seconds(duration_s_));  // nothing runs past the end of the scenario

  Counts counts;
  counts.nodes = static_cast<std::int64_t>(gnb_nodes_.size() + ue_nodes_.size());
  counts.gnbs = static_cast<std::int64_t>(gnb_nodes_.size());
  counts.ues = static_cast<std::int64_t>(ue_nodes_.size());
  return counts;
}

void Bridge::install_traffic(const Json& scenario,
                             Ptr<Node> remote_host,
                             Ipv4Address remote_address) {
  const Json* flows = scenario.find("traffic_flows");
  if (flows == nullptr) {
    return;
  }
  std::size_t next_port = 40000;
  for (const auto& [flow_id, flow] : flows->members()) {
    const std::string source = flow.string("src_node_id");
    const std::string destination = flow.string("dst_node_id");
    const bool source_is_terminal = ue_nodes_.count(source) > 0;
    const bool destination_is_terminal = ue_nodes_.count(destination) > 0;
    if ((!source_is_terminal && gnb_nodes_.count(source) == 0) ||
        (!destination_is_terminal && gnb_nodes_.count(destination) == 0)) {
      throw EngineError(error_code::kPrepareFailed,
                        "traffic flow '" + flow_id + "' joins a node that is not in the scenario",
                        Json::object().set("flow_id", flow_id));
    }
    const Json& model = member(flow, "model");
    const std::string type = model.string("type");
    const bool poisson = type == "traffic.poisson.v1";
    if (!poisson && type != "traffic.cbr.v1") {
      throw unimplemented("this engine sends the packets of a flow at a constant rate"
                          " (traffic.cbr.v1) or as a Poisson process (traffic.poisson.v1), and"
                          " does not implement the traffic model flow '" +
                              flow_id + "' names",
                          type);
    }
    const double rate = member(model, "params").number("rate_pps");
    const std::uint32_t bytes = static_cast<std::uint32_t>(flow.integer("packet_size_bytes"));
    if (rate <= 0.0 || bytes < 8) {
      throw EngineError(error_code::kPrepareFailed,
                        "traffic flow '" + flow_id +
                            "' needs a positive rate and packets of at least 8 bytes",
                        Json::object().set("flow_id", flow_id));
    }
    // The end of a flow that belongs to a gateway node is the remote host behind the core.
    Ptr<Node> sender = source_is_terminal ? ue_nodes_.at(source) : remote_host;
    Ptr<Node> receiver = destination_is_terminal ? ue_nodes_.at(destination) : remote_host;
    const Ipv4Address address =
        destination_is_terminal ? ue_addresses_.at(destination) : remote_address;
    const std::uint16_t port = static_cast<std::uint16_t>(next_port++);
    const std::size_t flow_index = flow_ids_.size();
    flow_ids_.push_back(flow_id);
    flow_endpoints_.emplace(flow_id, source + ">" + destination);

    auto arrived = [this, flow_index](std::uint32_t, std::uint32_t sequence) {
      for (auto packet = packets_.rbegin(); packet != packets_.rend(); ++packet) {
        if (packet->flow == flow_index && packet->sequence == sequence) {
          if (!packet->delivered) {  // the first arrival is the one that counts
            packet->delivered = true;
            packet->arrived = Simulator::Now();
          }
          return;
        }
      }
    };
    Ptr<FlowSink> sink = CreateObject<FlowSink>(port, arrived);
    receiver->AddApplication(sink);
    sink->SetStartTime(Seconds(0));

    auto admitted = [this, flow_index](std::uint32_t, std::uint32_t sequence) {
      Packet packet;
      packet.flow = flow_index;
      packet.sequence = sequence;
      packet.admitted = Simulator::Now();
      packets_.push_back(packet);
    };
    Ptr<FlowSource> source_application =
        CreateObject<FlowSource>(static_cast<std::uint32_t>(flow_index), address, port, bytes, rate,
                                 poisson, next_stream_++, admitted);
    sender->AddApplication(source_application);
    source_application->SetStartTime(Seconds(flow.number("start_s")));
    source_application->SetStopTime(Seconds(flow.number("stop_s")));

    if (flow.find("mcs") != nullptr) {
      warnings_.push_back(
          "flow '" + flow_id + "' names an MCS; the link adaptation of 5G-LENA chooses the"
          " modulation and coding of each transport block itself");
    }
  }
}

// ---------------------------------------------------------------------------
// Running
// ---------------------------------------------------------------------------

void Bridge::advance(double target_s,
                     double progress_interval_s,
                     const std::function<void(double)>& on_progress) {
  const double start = now();
  if (!(target_s > start)) {
    return;  // already there: the simulator is where the run left it
  }
  if (progress_interval_s > 0.0) {
    const double first = (std::floor(start / progress_interval_s) + 1.0) * progress_interval_s;
    for (double at = first; at < target_s; at += progress_interval_s) {
      Simulator::Schedule(Seconds(at - start), &Bridge::report_progress, this, at, on_progress);
    }
  }
  Simulator::Stop(Seconds(target_s - start));
  Simulator::Run();
}

void Bridge::report_progress(double at, const std::function<void(double)>& on_progress) {
  on_progress(at);
}

void Bridge::apply(const Json& commit) {
  const std::string knob_id = commit.string("knob_id");
  const std::string target_id = commit.string("target_id");
  const Json* value = commit.find("value");
  const auto known = knobs().find(knob_id);
  if (known == knobs().end()) {
    throw EngineError(error_code::kCapabilityMismatch,
                      "this engine has no Control Knob '" + knob_id + "'",
                      Json::object().set("knob_id", knob_id));
  }
  if (value == nullptr || !value->is_number() || !std::isfinite(value->as_number())) {
    throw EngineError(error_code::kSchemaValidation,
                      "the value of Control Knob '" + knob_id + "' is a finite number",
                      Json::object().set("knob_id", knob_id));
  }
  const double number = value->as_number();
  const double apply_at = commit.number("apply_at_s");
  if (apply_at > now()) {  // it takes effect at the instant the control plane chose
    Simulator::Schedule(Seconds(apply_at - now()), &Bridge::apply, this, commit);
    return;
  }
  if (knob_id == kTxPowerKnob) {
    const std::string prefix = "iface:";
    const std::size_t split = target_id.rfind(':');
    if (target_id.compare(0, prefix.size(), prefix) != 0 || split <= prefix.size()) {
      throw EngineError(error_code::kSchemaValidation,
                        "radio.tx_power_dbm is written to an interface, as iface:<node>:<interface>",
                        Json::object().set("target_id", target_id));
    }
    const std::string node_id = target_id.substr(prefix.size(), split - prefix.size());
    if (gnb_devices_.count(node_id) == 0 && ue_devices_.count(node_id) == 0) {
      throw EngineError(error_code::kSemanticValidation,
                        "no node of this run is named '" + node_id + "'",
                        Json::object().set("target_id", target_id));
    }
    set_tx_power(node_id, number);
  } else {
    check_handover_values(Parameters{parameters_.scenario, parameters_.scheduler,
                                     knob_id == kHysteresisKnob ? number : parameters_.hysteresis_db,
                                     knob_id == kTimeToTriggerKnob ? number
                                                                   : parameters_.time_to_trigger_s,
                                     knob_id == kMinTimeOfStayKnob ? number
                                                                   : parameters_.handover_min_time_of_stay_s});
    for (const auto& [id, device] : gnb_devices_) {
      if (knob_id == kMinTimeOfStayKnob) {
        device->GetRrc()->SetAttribute("HandoverMinTimeOfStay", TimeValue(Seconds(number)));
        continue;
      }
      Ptr<NrA3RsrpHandoverAlgorithm> algorithm = a3_of(device);
      if (algorithm == nullptr) {
        continue;
      }
      if (knob_id == kHysteresisKnob) {
        algorithm->SetAttribute("Hysteresis", DoubleValue(number));
      } else {
        algorithm->SetAttribute("TimeToTrigger", TimeValue(Seconds(number)));
      }
    }
  }
  Commit recorded;
  recorded.apply_at_s = apply_at;
  recorded.target_id = target_id;
  recorded.knob_id = knob_id;
  recorded.value = *value;
  commits_.push_back(recorded);
  note(Simulator::Now(), "knob_commit", target_id,
       Json::object().set("knob_id", knob_id).set("value", *value).set("apply_at_s", apply_at));
}

void Bridge::note(Time at, const std::string& kind, const std::string& target, Json payload) {
  events_.push_back(Event{at, kind, target, std::move(payload)});
}

void Bridge::on_handover_start(std::string path,
                               std::uint64_t imsi,
                               std::uint16_t cell_id,
                               std::uint16_t /*rnti*/,
                               std::uint16_t target_cell) {
  ++handovers_;
  const auto from = gnb_of_cell_.find(cell_id);
  const auto to = gnb_of_cell_.find(target_cell);
  note(Simulator::Now(), "handover_start", "node:" + node_of_path(path),
       Json::object()
           .set("from_gnb_id", from == gnb_of_cell_.end() ? std::string() : from->second)
           .set("to_gnb_id", to == gnb_of_cell_.end() ? std::string() : to->second)
           .set("imsi", imsi));
}

void Bridge::on_handover_end(std::string path,
                             std::uint64_t imsi,
                             std::uint16_t cell_id,
                             std::uint16_t /*rnti*/) {
  const auto station = gnb_of_cell_.find(cell_id);
  note(Simulator::Now(), "handover_end", "node:" + node_of_path(path),
       Json::object()
           .set("gnb_id", station == gnb_of_cell_.end() ? std::string() : station->second)
           .set("imsi", imsi));
}

void Bridge::on_downlink_sinr(std::string path,
                              std::uint16_t /*cell_id*/,
                              std::uint16_t /*rnti*/,
                              double sinr_db,
                              std::uint16_t /*bwp*/) {
  const std::string node = node_of_path(path);
  if (!node.empty()) {
    downlink_sinr_db_[node] = sinr_db;  // the latest transport block decides
  }
}

std::string Bridge::node_of_path(const std::string& path) const {
  // A trace source is addressed as /NodeList/<index>/DeviceList/...
  static const std::string marker = "/NodeList/";
  const std::size_t start = path.find(marker);
  if (start == std::string::npos) {
    return "";
  }
  const std::size_t digits = start + marker.size();
  std::uint32_t index = 0;
  std::size_t used = 0;
  for (; digits + used < path.size() && std::isdigit(static_cast<unsigned char>(path[digits + used]));
       ++used) {
    index = 10 * index + static_cast<std::uint32_t>(path[digits + used] - '0');
  }
  if (used == 0) {
    return "";
  }
  const auto named = node_ids_.find(index);
  return named == node_ids_.end() ? "" : named->second;
}

// ---------------------------------------------------------------------------
// What the run reports
// ---------------------------------------------------------------------------

bool Bridge::knows(const std::string& target_id) const {
  const std::string prefix = "node:";
  if (target_id.compare(0, prefix.size(), prefix) != 0) {
    return false;
  }
  const std::string id = target_id.substr(prefix.size());
  return gnb_nodes_.count(id) > 0 || ue_nodes_.count(id) > 0;
}

Json Bridge::view(const std::string& target_id) const {
  const std::string prefix = "node:";
  const std::string node_id =
      target_id.compare(0, prefix.size(), prefix) == 0 ? target_id.substr(prefix.size()) : "";
  const auto terminal = ue_devices_.find(node_id);
  const auto station = gnb_devices_.find(node_id);
  if (terminal == ue_devices_.end() && station == gnb_devices_.end()) {
    throw EngineError(error_code::kExecution,
                      "no node of this run is named '" + target_id + "'",
                      Json::object().set("target_id", target_id));
  }
  Ptr<Node> node =
      terminal != ue_devices_.end() ? ue_nodes_.at(node_id) : gnb_nodes_.at(node_id);
  Ptr<ConstantVelocityMobilityModel> movement = node->GetObject<ConstantVelocityMobilityModel>();
  const Vector position = movement->GetPosition();
  const Vector velocity = movement->GetVelocity();

  Json metrics = Json::object();
  Json state = Json::object();
  Json extra = Json::object();
  if (terminal != ue_devices_.end()) {
    Ptr<NrUeNetDevice> device = terminal->second;
    Ptr<NrUeRrc> rrc = device->GetRrc();
    const std::uint16_t cell = rrc->GetCellId();
    const auto sinr = downlink_sinr_db_.find(node_id);
    metrics.set("tx_power_dbm", NrHelper::GetUePhy(device, 0)->GetTxPower());
    if (sinr != downlink_sinr_db_.end()) {
      metrics.set("sinr_db", sinr->second);
    }
    const auto serving = gnb_of_cell_.find(cell);
    state.set("cell_id", static_cast<long long>(cell));
    state.set("rnti", static_cast<long long>(rrc->GetRnti()));
    state.set("imsi", static_cast<std::uint64_t>(device->GetImsi()));
    state.set("connected", rrc->GetState() == NrUeRrc::CONNECTED_NORMALLY);
    extra.set("serving_gnb_id",
              serving == gnb_of_cell_.end() ? std::string() : serving->second);
  } else {
    Ptr<NrGnbNetDevice> device = station->second;
    metrics.set("tx_power_dbm", NrHelper::GetGnbPhy(device, 0)->GetTxPower());
    state.set("cell_id", static_cast<long long>(device->GetCellId()));
    extra.set("serving_gnb_id", node_id);
  }
  // What the traces of the module do not report for one node at one instant is left empty.
  extra.set("neighbor_rsrp_dbm", Json::object());
  extra.set("prb_allocated", Json());
  extra.set("prb_used", Json());
  extra.set("position_m", Json::Array{position.x, position.y, position.z});
  extra.set("velocity_mps", std::sqrt(velocity.x * velocity.x + velocity.y * velocity.y +
                                      velocity.z * velocity.z));

  Json view = Json::object();
  view.set("sim_time_s", now());
  view.set("target_id", target_id);
  view.set("node_metrics", metrics);
  view.set("interface_state", state);
  view.set("queue_depth", 0);
  view.set("recent_sinr_db", downlink_sinr_db_.count(node_id) > 0
                                  ? Json(downlink_sinr_db_.at(node_id))
                                  : Json());
  view.set("active_neighbors", Json::array());
  view.set("extra", extra);
  return view;
}

Json Bridge::metrics() const {
  std::int64_t admitted = 0;
  std::int64_t delivered = 0;
  double delay_s = 0.0;
  for (const Packet& packet : packets_) {
    ++admitted;
    if (packet.delivered) {
      ++delivered;
      delay_s += (packet.arrived - packet.admitted).GetSeconds();
    }
  }
  double sinr_sum = 0.0;
  for (const auto& [node, sinr] : downlink_sinr_db_) {
    sinr_sum += sinr;
  }
  Json failures = Json::object();
  failures.set("LOW_SINR", admitted - delivered);
  Json metrics = Json::object();
  metrics.set("total_e2e_packets_sent", admitted);
  metrics.set("total_e2e_packets_delivered", delivered);
  metrics.set("e2e_delivery_ratio",
              admitted == 0 ? 0.0 : static_cast<double>(delivered) / static_cast<double>(admitted));
  // Each flow packet crosses the network once between its two nodes.
  metrics.set("total_hop_transmissions", admitted);
  metrics.set("total_hop_successes", delivered);
  metrics.set("mean_e2e_delay_ms",
              delivered == 0 ? 0.0 : 1000.0 * delay_s / static_cast<double>(delivered));
  metrics.set("mean_sinr_db",
              downlink_sinr_db_.empty()
                  ? Json()
                  : Json(sinr_sum / static_cast<double>(downlink_sinr_db_.size())));
  metrics.set("failure_reason_counts", failures);
  metrics.set("interference_edges_evaluated", 0);
  return metrics;
}

parquet::Table Bridge::packet_trace() const {
  parquet::Table table(canonical::packet_columns());
  for (const Packet& packet : packets_) {
    const std::string& flow_id = flow_ids_.at(packet.flow);
    const std::string& endpoints = flow_endpoints_.at(flow_id);
    const std::size_t split = endpoints.find('>');
    const std::string packet_id = flow_id + "#" + six_digits(packet.sequence);
    std::vector<parquet::Value> row;
    row.reserve(canonical::packet_columns().size());
    row.emplace_back(flow_id);
    row.emplace_back(packet_id);
    row.emplace_back(std::int32_t(0));  // hop_id
    row.emplace_back(packet_id + ".h0");
    row.emplace_back(std::int32_t(1));  // attempt_id
    row.emplace_back(packet.admitted.GetSeconds());
    row.emplace_back(endpoints.substr(0, split));
    row.emplace_back(std::string("nr0"));
    row.emplace_back(endpoints.substr(split + 1));
    row.emplace_back(std::string("nr0"));
    row.emplace_back(packet.delivered);
    row.emplace_back(packet.delivered);
    for (int column = 0; column < 5; ++column) {
      row.emplace_back();  // radio quantities the traces of the module do not report per packet
    }
    row.emplace_back(packet.delivered ? parquet::Value() : parquet::Value(std::string("LOW_SINR")));
    row.emplace_back(std::string());
    table.append(std::move(row));
  }
  return table;
}

parquet::Table Bridge::event_trace() const {
  parquet::Table table(canonical::event_columns());
  std::vector<const Event*> ordered;
  ordered.reserve(events_.size());
  for (const Event& event : events_) {
    ordered.push_back(&event);
  }
  std::stable_sort(ordered.begin(), ordered.end(),
                   [](const Event* first, const Event* second) {
                     return first->at < second->at;
                   });
  std::int64_t sequence = 0;
  for (const Event* event : ordered) {
    table.append({static_cast<std::int64_t>(sequence),
                  event->at.GetSeconds(),
                  event->kind,
                  event->target,
                  event->payload.dump()});
    ++sequence;
  }
  return table;
}

Json Bridge::recorded_commits() const {
  Json::Array recorded;
  for (const Commit& commit : commits_) {
    Json::Object entry;
    entry.emplace("apply_at_s", commit.apply_at_s);
    entry.emplace("target_id", commit.target_id);
    entry.emplace("knob_id", commit.knob_id);
    entry.emplace("value", commit.value);
    recorded.push_back(Json(std::move(entry)));
  }
  return Json(std::move(recorded));
}

void Bridge::replay(const Json& commits) {
  for (const Json& commit : commits.items()) {
    apply(commit);
  }
}

std::vector<std::string> Bridge::warnings() const {
  std::vector<std::string> all = warnings_;
  all.emplace_back(
      "the radio columns of the packet trace are null: the traces of 5G-LENA report the SINR of a"
      " transport block, not of one packet");
  all.emplace_back(
      "no PRB trace is written: the public trace of the scheduler reports the transport block of a"
      " scheduling, not the resource blocks it spans");
  all.emplace_back(
      "a flow packet that did not reach its destination is reported with the failure reason"
      " LOW_SINR: the error model of 5G-LENA fails a transport block because its effective SINR is"
      " too low for its modulation and coding, and the reason is not observed per packet");
  return all;
}

void Bridge::release() {
  Simulator::Destroy();
  helper_ = nullptr;
  epc_ = nullptr;
  gnb_nodes_.clear();
  ue_nodes_.clear();
  gnb_devices_.clear();
  ue_devices_.clear();
  node_ids_.clear();
  gnb_of_cell_.clear();
  ue_addresses_.clear();
  downlink_sinr_db_.clear();
  flow_ids_.clear();
  flow_endpoints_.clear();
  packets_.clear();
  events_.clear();
  commits_.clear();
  warnings_.clear();
  handovers_ = 0;
  next_stream_ = 1000;
}

}  // namespace wsim_lena::nr
