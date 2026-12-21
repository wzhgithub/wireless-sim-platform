// The Unified Per-Packet Adjudication Chain: every drop carries a chain verdict.
#include <cmath>
#include <limits>
#include <memory>
#include <optional>
#include <vector>

#include "adjudication.hpp"
#include "errors.hpp"
#include "ir_fixtures.hpp"
#include "test_support.hpp"

namespace {

using namespace wsim_test;
using namespace wsim::engine;
using engine_error_code::kValidation;
using Outcome = PacketVerdict::Outcome;
using Policy = PerLookupTable::OutOfRangePolicy;

/// 0 dBi everywhere.
class Isotropic final : public AntennaGain {
  public:
    double gain_db(double, double) const override { return 0.0; }
};

/// A flat, distance-independent loss, so received powers are easy to check.
class FlatLoss final : public PathLoss {
  public:
    explicit FlatLoss(double loss_db) : loss_db_(loss_db) {}
    double path_loss_db(double, double) const override { return loss_db_; }

  private:
    double loss_db_;
};

class Passthrough final : public PathLoss {
  public:
    double path_loss_db(double, double) const override { return 0.0; }
    bool is_passthrough() const noexcept override { return true; }
};

const Isotropic kIsotropic;
/// A 20 dBm transmitter delivers -40 dBm.
const FlatLoss kLoss60{60.0};
/// Noise over 20 MHz at -174 dBm/Hz with a 5 dB noise figure: about -96 dBm.
const double kNoiseDbm = noise_dbm(20.0e6, 5.0, -174.0);

RadioView radio(std::size_t node, const char* node_id,
                ChannelAuthorityMode mode = ChannelAuthorityMode::PhysicalModel) {
    RadioView view;
    view.node_index = node;
    view.node_id = node_id;
    view.interface_id = "rf0";
    view.tx_power_dbm = 20.0;
    view.band_center_hz = 2.4e9;
    view.bandwidth_hz = 20.0e6;
    view.antenna = &kIsotropic;
    view.channel_mode = mode;
    return view;
}

/// An interference source with a fixed set of interferers, radiating over one time window.
class ScriptedInterference final : public InterferenceSource {
  public:
    std::vector<Interferer> active_interferers(std::size_t receiver, double time_s) const override {
        if (receiver != receiver_ || time_s < begin_s_ || time_s >= end_s_) {
            return {};
        }
        return interferers_;
    }

    /// Radiate `power_w` into `receiver` between `begin_s` and `end_s`.
    void radiate_into(std::size_t receiver, double begin_s, double end_s, double power_w,
                      bool jammer = false) {
        receiver_ = receiver;
        begin_s_ = begin_s;
        end_s_ = end_s;
        interferers_.push_back({std::size_t{99}, jammer, power_w});
    }

  private:
    std::size_t receiver_ = 0;
    double begin_s_ = 0.0;
    double end_s_ = 0.0;
    std::vector<Interferer> interferers_;
};

/// A chain, two co-channel radios `a` -> `b`, a packet on the air from 1.000 s to 1.004 s, and a
/// scripted interference source.
struct Harness {
    explicit Harness(UnifiedPerPacketAdjudicationChain::Settings settings = {})
        : chain([&] {
              if (settings.propagation == nullptr) {
                  settings.propagation = &kLoss60;
              }
              return settings;
          }()) {}

    PacketContext packet() { return PacketContext{0, 1, 1.0, 1.004, 0, false, crc}; }

    PacketVerdict run(const PerLookupTable* per_table = nullptr) {
        return chain.adjudicate(packet(), source, destination, per_table, interference);
    }

    UnifiedPerPacketAdjudicationChain chain;
    DeterministicRng crc{42, "phy/crc"};
    RadioView source = radio(0, "a");
    RadioView destination = radio(1, "b");
    ScriptedInterference interference;
};

/// The interference in watts that leaves a reception of `rx_dbm` with `sinr_db`.
double interference_for(double rx_dbm, double sinr_db) {
    return dbm_to_w(rx_dbm) / std::pow(10.0, sinr_db / 10.0) - dbm_to_w(kNoiseDbm);
}

WSIM_TEST(a_strong_signal_is_delivered_with_its_measurements) {
    Harness test;
    const PacketVerdict verdict = test.run();
    CHECK(verdict.delivered_hop());
    CHECK_EQ(verdict.failure_code(), "");
    CHECK_NEAR(verdict.rx_power_dbm(), -40.0, 1e-6);
    CHECK_NEAR(verdict.noise_dbm(), kNoiseDbm, 1e-9);
    CHECK_EQ(verdict.interference_dbm(), -std::numeric_limits<double>::infinity());  // no interferer
    CHECK_NEAR(verdict.effective_sinr_db(), 56.0, 0.01);
    CHECK(verdict.per() < 1e-6);
}

WSIM_TEST(mac_gates_reject_before_the_phy_stages_run) {
    Harness half_duplex;
    PacketContext transmitting = half_duplex.packet();
    transmitting.destination_transmitting = true;
    const auto blocked = half_duplex.chain.adjudicate(transmitting, half_duplex.source,
                                                      half_duplex.destination, nullptr,
                                                      half_duplex.interference);
    CHECK(blocked.mac_failure() == MacFailure::HalfDuplexBlocked);

    Harness asleep;
    asleep.destination.available = false;
    CHECK(asleep.run().mac_failure() == MacFailure::NodeFailed);

    Harness failed_source;
    failed_source.source.available = false;
    CHECK(failed_source.run().mac_failure() == MacFailure::NodeFailed);

    Harness transmit_only;
    transmit_only.destination.receive_capable = false;
    CHECK(transmit_only.run().mac_failure() == MacFailure::Unregistered);
    CHECK(transmit_only.chain.admit(0, transmit_only.source, 1, transmit_only.destination)
              .mac_failure() == MacFailure::Unregistered);

    Harness retuned;
    retuned.destination.band_center_hz = 5.8e9;
    CHECK(retuned.run().mac_failure() == MacFailure::LinkOutage);

    // A MAC verdict carries no PHY measurements, and only the chain can produce one.
    const PacketVerdict no_route = retuned.chain.reject(MacFailure::NoRoute);
    CHECK(no_route.outcome() == Outcome::MacFailure);
    CHECK_EQ(no_route.failure_code(), "NO_ROUTE");
    CHECK(std::isnan(no_route.effective_sinr_db()));
    CHECK(std::isnan(no_route.rx_power_dbm()));
    CHECK_EQ(failure_code(MacFailure::NoSlot), "NO_SLOT");
    CHECK_EQ(failure_code(PhyFailure::CrcFailed), "CRC_FAILED");
}

WSIM_TEST(an_interferer_lowers_the_sinr_and_can_block_reception) {
    // Interference equal to the wanted signal leaves about 0 dB.
    Harness noisy;
    noisy.interference.radiate_into(1, 0.0, 10.0, interference_for(-40.0, 0.0));
    const PacketVerdict verdict = noisy.run();
    CHECK_NEAR(verdict.effective_sinr_db(), 0.0, 1e-6);
    CHECK_NEAR(verdict.interference_dbm(), -40.0, 0.01);
    // 0 dB is above the decoding floor of mcs 0, so the PER curve (about 0.12) and then the CRC
    // draw decide, never a drop outside the chain.
    CHECK_NEAR(verdict.per(), 0.119, 0.002);
    CHECK(verdict.outcome() != Outcome::MacFailure);
}

WSIM_TEST(header_sync_fails_below_the_sync_threshold) {
    Harness test;
    test.interference.radiate_into(1, 0.0, 10.0, interference_for(-40.0, -6.0));
    const PacketVerdict verdict = test.run();
    CHECK_NEAR(verdict.effective_sinr_db(), -6.0, 1e-6);
    CHECK(verdict.phy_failure() == PhyFailure::HeaderSyncFailed);
    CHECK_EQ(verdict.failure_code(), "HEADER_SYNC_FAILED");
}

WSIM_TEST(the_crc_stage_draws_from_the_injected_stream) {
    // At exactly the SINR mcs 0 requires (-2 dB) the PER is 0.5, so the CRC draw decides.
    const auto adjudicate = [](std::int64_t seed, bool jamming) {
        Harness test;
        test.crc = DeterministicRng(seed, "phy/crc");
        test.interference.radiate_into(1, 0.0, 10.0, interference_for(-40.0, -2.0), jamming);
        return test.run();
    };
    const PacketVerdict first = adjudicate(42, false);
    CHECK_NEAR(first.effective_sinr_db(), -2.0, 1e-6);
    CHECK_NEAR(first.per(), 0.5, 1e-3);
    CHECK_EQ(adjudicate(42, false).outcome(), first.outcome());  // the same stream, the same verdict
    bool differs = false;
    for (std::int64_t seed = 0; seed < 64 && !differs; ++seed) {
        differs = adjudicate(seed, false).outcome() != first.outcome();
    }
    CHECK(differs);  // another seed takes the other branch at least once
}

WSIM_TEST(jamming_that_overpowers_the_signal_is_reported_as_dominant) {
    Harness jammed;
    jammed.interference.radiate_into(1, 0.0, 10.0, interference_for(-40.0, -6.0), /* jammer */ true);
    CHECK(jammed.run().phy_failure() == PhyFailure::JammingDominant);

    // The same power from a communicator is reported as the PHY failure it causes.
    Harness co_channel;
    co_channel.interference.radiate_into(1, 0.0, 10.0, interference_for(-40.0, -6.0));
    CHECK(co_channel.run().phy_failure() == PhyFailure::HeaderSyncFailed);

    // A jammer weaker than the wanted signal does not take the blame.
    Harness weak;
    weak.interference.radiate_into(1, 0.0, 10.0, interference_for(-40.0, 3.0), /* jammer */ true);
    const PacketVerdict verdict = weak.run();
    CHECK(verdict.phy_failure() != PhyFailure::JammingDominant);
}

WSIM_TEST(a_per_table_is_never_extrapolated_below_its_range) {
    const auto per = [](std::int32_t, double snr) { return snr < 5.0 ? 0.9 : 0.1; };
    const PerLookupTable table(per_table({0}, {0.0, 10.0}, per));

    Harness inside;
    inside.interference.radiate_into(1, 0.0, 10.0, interference_for(-40.0, 4.0));
    CHECK_NEAR(inside.run(&table).per(), 0.9 + (0.1 - 0.9) * 0.4, 1e-9);  // interpolated

    // Above the table a packet error rate only improves: the top row is used.
    Harness above;
    CHECK_NEAR(above.run(&table).per(), 0.1, 1e-9);

    // Below the table nothing measured applies: the run fails fast by default.
    Harness below;
    below.interference.radiate_into(1, 0.0, 10.0, interference_for(-40.0, -4.0));
    CHECK_THROWS_CODE(below.run(&table), kValidation);

    // ...unless the scenario opted into clamping, which the compiler grades as extrapolation.
    Harness clamped(UnifiedPerPacketAdjudicationChain::Settings{.per_below_range = Policy::ClampUnscaled});
    clamped.interference.radiate_into(1, 0.0, 10.0, interference_for(-40.0, -4.0));
    CHECK_NEAR(clamped.run(&table).per(), 0.9, 1e-9);
}

WSIM_TEST(chunked_sinr_follows_interference_over_the_packet) {
    // The same interferer over the whole packet, over its first half only, or never.
    Harness whole;
    whole.interference.radiate_into(1, 1.0, 1.004, interference_for(-40.0, 0.0));
    Harness half;
    half.interference.radiate_into(1, 1.0, 1.002, interference_for(-40.0, 0.0));
    Harness never;
    const double always = whole.run().effective_sinr_db();
    const double clean = never.run().effective_sinr_db();
    const PacketVerdict first = half.run();
    // EESM combines the chunks in the linear domain (1/SINR is averaged over them).
    const double expected = 10.0 * std::log10(2.0 / (1.0 / std::pow(10.0, clean / 10.0) +
                                                   1.0 / std::pow(10.0, always / 10.0)));
    CHECK_NEAR(first.effective_sinr_db(), expected, 0.01);
    CHECK(first.effective_sinr_db() < clean - 20.0);
    CHECK(first.interference_dbm() < whole.run().interference_dbm() - 2.5);  // averaged over time
}

std::unique_ptr<ChannelTraceTensor> trace_with(const std::vector<TraceRow>& rows) {
    return std::make_unique<ChannelTraceTensor>(channel_trace(rows));
}

UnifiedPerPacketAdjudicationChain::Settings measured_settings(
    const PathLoss& propagation, const ChannelTraceTensor* trace) {
    UnifiedPerPacketAdjudicationChain::Settings settings;
    settings.propagation = &propagation;
    settings.channel_trace = trace;
    return settings;
}

WSIM_TEST(measured_loss_trace_is_the_only_loss_authority) {
    Passthrough passthrough;
    // A measured loss until 1 s, then a gap in the trace.
    const std::vector<TraceRow> rows = {
        TraceRow("a", "rf0", "b", "rf0", 0.0, 90.0),
        TraceRow("a", "rf0", "b", "rf0", 1.0, std::nullopt, std::nullopt, std::nullopt, std::nullopt,
                 "unavailable"),
    };
    std::unique_ptr<ChannelTraceTensor> trace = trace_with(rows);

    // With a passthrough propagation model the received power follows the trace alone.
    Harness replay(measured_settings(passthrough, trace.get()));
    replay.destination.channel_mode = ChannelAuthorityMode::MeasuredLossTrace;
    PacketContext covered = replay.packet();
    covered.start_time_s = 0.5;  // step-hold: the sample taken at 0 s applies
    const PacketVerdict verdict =
        replay.chain.adjudicate(covered, replay.source, replay.destination, nullptr, replay.interference);
    CHECK(verdict.delivered_hop());
    CHECK_NEAR(verdict.rx_power_dbm(), 20.0 - 90.0, 1e-6);

    // Behind a synthetic propagation model the same trace would count the loss twice.
    Harness doubled(measured_settings(kLoss60, trace.get()));
    doubled.destination.channel_mode = ChannelAuthorityMode::MeasuredLossTrace;
    CHECK_THROWS_CODE(doubled.run(), kValidation);

    // Inside the gap there is no loss authority: DATA_GAP_UNAVAILABLE, never a guessed loss.
    Harness gap(measured_settings(passthrough, trace.get()));
    gap.destination.channel_mode = ChannelAuthorityMode::MeasuredLossTrace;
    const PacketVerdict missing = gap.run();  // the packet starts at 1 s, inside the gap
    CHECK(missing.phy_failure() == PhyFailure::DataGapUnavailable);
    CHECK_EQ(missing.failure_code(), "DATA_GAP_UNAVAILABLE");

    // Without any channel tensor a measured mode cannot be adjudicated at all.
    Harness none(measured_settings(passthrough, nullptr));
    none.destination.channel_mode = ChannelAuthorityMode::MeasuredLossTrace;
    CHECK_THROWS_CODE(none.run(), kValidation);
}

WSIM_TEST(measured_sinr_takes_dpsd_only_with_reference_power) {
    // S = -50 dBm and N+I = -90 dBm: a measured SINR of 40 dB.
    const TraceRow sample("a", "rf0", "b", "rf0", 0.0, std::nullopt, 40.0, -50.0, -90.0);
    std::unique_ptr<ChannelTraceTensor> trace = trace_with({sample});
    Passthrough passthrough;

    // No co-channel interferer: the trace alone decides.
    Harness quiet(measured_settings(passthrough, trace.get()));
    quiet.destination.channel_mode = ChannelAuthorityMode::MeasuredSinrTrace;
    CHECK_NEAR(quiet.run().effective_sinr_db(), 40.0, 1e-6);

    // ΔI equal to nine times the trace's N+I: 1/SINR_new = 1/SINR_old + ΔI/S leaves 30 dB.
    Harness superposed(measured_settings(passthrough, trace.get()));
    superposed.destination.channel_mode = ChannelAuthorityMode::MeasuredSinrTrace;
    superposed.interference.radiate_into(1, 0.0, 10.0, 9.0 * dbm_to_w(-90.0));
    CHECK_NEAR(superposed.run().effective_sinr_db(), 30.0, 1e-6);

    // A scalar-only SINR trace is fine on its own, but cannot take the superposition.
    const TraceRow scalar_only("a", "rf0", "b", "rf0", 0.0, std::nullopt, 40.0);
    std::unique_ptr<ChannelTraceTensor> scalar = trace_with({scalar_only});
    Harness blind(measured_settings(passthrough, scalar.get()));
    blind.destination.channel_mode = ChannelAuthorityMode::MeasuredSinrTrace;
    CHECK_NEAR(blind.run().effective_sinr_db(), 40.0, 1e-6);
    blind.interference.radiate_into(1, 0.0, 10.0, dbm_to_w(-90.0));
    CHECK_THROWS_CODE(blind.run(), kValidation);
}

WSIM_TEST(psd_samples_supply_noise_plus_interference_by_integration) {
    // A self-consistent sample: S = -50 dBm and, given as a PSD, two 1 MHz bins of -153 dBm/Hz
    // (about -93 dBm each), so N+I is about -90 dBm and the measured SINR is 40 dB.
    Fixture fixture(IrKind::ChannelTraceTensor);
    set(fixture.col("src_node_id"), "a");
    set(fixture.col("src_interface_id"), "rf0");
    set(fixture.col("dst_node_id"), "b");
    set(fixture.col("dst_interface_id"), "rf0");
    set(fixture.col("sim_time_s"), 0.0);
    set_null(fixture.col("path_loss_db"));
    set(fixture.col("sinr_db"), 40.0);
    set(fixture.col("ref_signal_power_dbm"), -50.0);
    set_null(fixture.col("noise_plus_interference_dbm"));
    set(fixture.col("ref_signal_psd_dbm_per_hz"), std::vector<double>({-153.0, -153.0}));
    set(fixture.col("noise_plus_interference_psd_dbm_per_hz"), std::vector<double>({-153.0, -153.0}));
    set(fixture.col("psd_freq_centers_hz"), std::vector<double>({2.39e9, 2.4e9}));
    set(fixture.col("psd_bin_bandwidth_hz"), std::vector<double>({1.0e6, 1.0e6}));
    set(fixture.col("sample_source"), "measured");
    const ChannelTraceTensor trace(std::move(fixture.table));

    const auto sample = trace.sample({"a", "rf0", "b", "rf0"}, 1.0);
    CHECK(sample.has_value() && sample->has_psd);
    CHECK(sample->noise_plus_interference_dbm.has_value());
    CHECK_NEAR(*sample->noise_plus_interference_dbm, -90.0, 0.02);

    // The chain superposes onto the PSD-derived N+I exactly as onto a scalar one.
    Passthrough passthrough;
    Harness superposed(measured_settings(passthrough, &trace));
    superposed.destination.channel_mode = ChannelAuthorityMode::MeasuredSinrTrace;
    superposed.interference.radiate_into(1, 0.0, 10.0, dbm_to_w(-90.0));
    CHECK_NEAR(superposed.run().effective_sinr_db(), 37.0, 0.01);
}

}  // namespace
