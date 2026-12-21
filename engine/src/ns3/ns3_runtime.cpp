// The ns-3-backed runtime (WSIM_WITH_NS3=ON): built only inside the ns-3 engine image.
//
// ns-3.43 is itself a C++20 code base. This translation unit is the only place the engine touches
// it. It mirrors a BuiltScenario into an ns-3 world and lets the standalone runtime delegate the
// models ns-3 is authoritative for:
//
// * Spectrum: a `MultiModelSpectrumChannel` carrying the scenario's log-distance propagation
//   loss model, whose `CalcRxPower` the adjudication chain uses for path loss.
// * Mobility: one ns-3 node per HeterogeneousNode at the position its spec declares.
// * Antenna: an `IsotropicAntennaModel` per Radio Interface whose `GetGainDb` the chain queries.
// * The ns-3 event clock, seeded from the run seed and advanced in step with the engine's clock.
//
// Everything else (routing, MAC discipline, interference bookkeeping, the adjudication chain
// itself) stays the data-driven C++ core described in the other sources.
#include <map>
#include <memory>
#include <numbers>
#include <utility>
#include <vector>

#include "../build_info.hpp"
#include "../ns3_runtime.hpp"

#if WSIM_HAS_NS3

#include "ns3/antenna-module.h"
#include "ns3/core-module.h"
#include "ns3/mobility-module.h"
#include "ns3/propagation-module.h"
#include "ns3/spectrum-module.h"

namespace wsim::engine {

namespace {

using ns3::CreateObject;
using ns3::DoubleValue;
using ns3::Ptr;

class Ns3World final : public Ns3Runtime {
  public:
    Ns3World(const BuiltScenario& scenario, std::int64_t seed) {
        // ns-3's own random streams are seeded from the run seed, as the engine's are.
        ns3::RngSeedManager::SetSeed(static_cast<std::uint32_t>(seed & 0xFFFFFFFFU));
        ns3::RngSeedManager::SetRun(1);

        channel_ = CreateObject<ns3::MultiModelSpectrumChannel>();
        loss_model_ = CreateObject<ns3::LogDistancePropagationLossModel>();
        // 0 dB at the reference distance, so the model reads 10 * n * log10(d / d0) like the
        // engine's own CHANNEL primitive.
        loss_model_->SetAttribute("Exponent", DoubleValue(scenario.propagation_exponent()));
        loss_model_->SetAttribute("ReferenceDistance", DoubleValue(scenario.propagation_reference_distance_m()));
        loss_model_->SetAttribute("ReferenceLoss", DoubleValue(0.0));
        channel_->AddPropagationLossModel(loss_model_);

        std::size_t node_index = 0;
        for (const NodeSpec& spec : scenario.nodes()) {
            Ptr<ns3::Node> node = CreateObject<ns3::Node>();
            Ptr<ns3::ConstantPositionMobilityModel> mobility =
                CreateObject<ns3::ConstantPositionMobilityModel>();
            mobility->SetPosition(ns3::Vector(spec.position.x, spec.position.y, spec.position.z));
            node->AggregateObject(mobility);
            for (const RadioSpec& radio : spec.radios) {
                antennas_.emplace(std::make_pair(node_index, radio.interface_id),
                                  CreateObject<ns3::IsotropicAntennaModel>());
            }
            nodes_.Add(node);
            ++node_index;
        }
    }

    ~Ns3World() override { shutdown(); }

    void run_until(double time_s) override {
        if (time_s <= clock_s_ || shut_down_) {
            return;
        }
        ns3::Simulator::Stop(ns3::Seconds(time_s));
        ns3::Simulator::Run();  // resumes the clock where the previous Run() left it
        clock_s_ = time_s;
    }

    void shutdown() override {
        if (!shut_down_) {
            ns3::Simulator::Destroy();
            shut_down_ = true;
        }
    }

    double antenna_gain_db(std::size_t node, std::string_view interface, double theta_deg,
                           double phi_deg) const override {
        const auto antenna = antennas_.find(std::make_pair(node, std::string(interface)));
        if (antenna == antennas_.end()) {
            return 0.0;
        }
        constexpr double kDegreesToRadians = std::numbers::pi / 180.0;
        // ns3::Angles takes (azimuth, inclination) in radians.
        return antenna->second->GetGainDb(ns3::Angles(phi_deg * kDegreesToRadians,
                                                      theta_deg * kDegreesToRadians));
    }

    double path_loss_db(const Vec3& from, const Vec3& to) const override {
        // Two throw-away positions: the propagation loss model only reads the endpoints.
        Ptr<ns3::ConstantPositionMobilityModel> transmitter =
            CreateObject<ns3::ConstantPositionMobilityModel>();
        Ptr<ns3::ConstantPositionMobilityModel> receiver =
            CreateObject<ns3::ConstantPositionMobilityModel>();
        transmitter->SetPosition(ns3::Vector(from.x, from.y, from.z));
        receiver->SetPosition(ns3::Vector(to.x, to.y, to.z));
        const double tx_power_dbm = 0.0;
        return tx_power_dbm - loss_model_->CalcRxPower(tx_power_dbm, transmitter, receiver);
    }

  private:
    ns3::NodeContainer nodes_;
    Ptr<ns3::SpectrumChannel> channel_;
    Ptr<ns3::PropagationLossModel> loss_model_;
    std::map<std::pair<std::size_t, std::string>, Ptr<ns3::AntennaModel>> antennas_;
    double clock_s_ = 0.0;
    bool shut_down_ = false;
};

}  // namespace

std::unique_ptr<Ns3Runtime> make_ns3_runtime(const BuiltScenario& scenario, std::int64_t seed) {
    return std::make_unique<Ns3World>(scenario, seed);
}

}  // namespace wsim::engine

#endif  // WSIM_HAS_NS3
