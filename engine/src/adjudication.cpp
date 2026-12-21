#include "adjudication.hpp"

#include <algorithm>
#include <array>
#include <limits>
#include <utility>

#include "errors.hpp"

namespace wsim::engine {

namespace {

constexpr std::array<std::string_view, 6> kMacCodes{"UNREGISTERED",       "NO_ROUTE",  "NO_SLOT",
                                                    "HALF_DUPLEX_BLOCKED", "LINK_OUTAGE", "NODE_FAILED"};
constexpr std::array<std::string_view, 5> kPhyCodes{"HEADER_SYNC_FAILED", "LOW_SINR",
                                                    "JAMMING_DOMINANT", "CRC_FAILED",
                                                    "DATA_GAP_UNAVAILABLE"};

/// A measured sample the chain can adjudicate with, or a `DataGapUnavailable` verdict.
struct MeasuredSignal {
    std::optional<double> path_loss_db;
    std::optional<double> sinr_linear;
    /// Reference signal power S(t) in watts; absent when the trace does not carry it.
    std::optional<double> reference_signal_w;
    /// Noise plus interference N+I of the trace in watts (a scalar or the integral of its PSD).
    std::optional<double> noise_plus_interference_w;
    bool usable = false;
};

MeasuredSignal measured_signal(const ChannelTraceTensor* trace, const RadioView& source,
                               const RadioView& destination, double time_s) {
    if (trace == nullptr) {
        throw EngineError(
            engine_error_code::kValidation,
            "Radio Interface '" + std::string(destination.node_id) + "/" +
                std::string(destination.interface_id) +
                "' uses a measured Channel Authority Mode, but the run ships no "
                "channel_trace_tensor Materialized IR",
            json::Value::object_of(
                {{"channel_mode", channel_authority_name(destination.channel_mode)}}));
    }
    MeasuredSignal signal;
    const auto sample = trace->sample(
        {std::string(source.node_id), std::string(source.interface_id),
         std::string(destination.node_id), std::string(destination.interface_id)},
        time_s);
    // A sample that carries no measurement (a gap in the trace) leaves the signal unusable.
    if (!sample.has_value() || sample->sample_source == "unavailable" ||
        sample->sample_source == "fallback_model") {
        return signal;
    }
    signal.path_loss_db = sample->path_loss_db;
    if (sample->sinr_db.has_value()) {
        signal.sinr_linear = std::pow(10.0, *sample->sinr_db / 10.0);
    }
    if (sample->ref_signal_power_dbm.has_value()) {
        signal.reference_signal_w = dbm_to_w(*sample->ref_signal_power_dbm);
    }
    if (sample->noise_plus_interference_dbm.has_value()) {
        signal.noise_plus_interference_w = dbm_to_w(*sample->noise_plus_interference_dbm);
    }
    signal.usable = true;
    return signal;
}

}  // namespace

std::string_view failure_code(MacFailure failure) noexcept {
    return kMacCodes[static_cast<std::size_t>(failure)];
}

std::string_view failure_code(PhyFailure failure) noexcept {
    return kPhyCodes[static_cast<std::size_t>(failure)];
}

std::string_view PacketVerdict::failure_code() const noexcept {
    switch (outcome_) {
        case Outcome::Delivered:
            return {};
        case Outcome::MacFailure:
            return wsim::engine::failure_code(mac_failure_);
        case Outcome::PhyFailure:
            return wsim::engine::failure_code(phy_failure_);
    }
    return {};
}

double dbm_to_w(double dbm) noexcept { return std::pow(10.0, dbm / 10.0) / 1000.0; }

double w_to_dbm(double watts) noexcept {
    return watts > 0.0 ? 10.0 * std::log10(watts) + 30.0 : -std::numeric_limits<double>::infinity();
}

double phy_rate_bps(std::int32_t mcs) noexcept { return 1.0e6 * static_cast<double>(mcs + 1); }

PerModel::Result BuiltinPerModel::per(std::int32_t mcs, double sinr_db) const {
    constexpr double kSteepness = 1.0;       // per dB
    constexpr double kDecodingFloorDb = 6.0; // below (required - this) the MCS cannot be decoded
    const double required = required_sinr_db(mcs);
    if (sinr_db < required - kDecodingFloorDb) {
        return {PhyFailure::LowSinr, 1.0};
    }
    return {std::nullopt, 1.0 / (1.0 + std::exp((sinr_db - required) * kSteepness))};
}

double BuiltinPerModel::required_sinr_db(std::int32_t mcs) noexcept {
    return -2.0 + 3.0 * static_cast<double>(std::max<std::int32_t>(0, mcs));
}

PerModel::Result TablePerModel::per(std::int32_t mcs, double sinr_db) const {
    const double highest = table_.snr_range().second;
    if (std::isfinite(sinr_db) && sinr_db > highest) {
        sinr_db = highest;
    }
    // A lookup the table does not cover is a configuration error and stops the run: the engine
    // never invents an error rate by extrapolating beyond measured data.
    return {std::nullopt, table_.per(mcs, sinr_db, below_range_)};
}

PacketVerdict UnifiedPerPacketAdjudicationChain::reject(MacFailure failure) const {
    PacketVerdict verdict;
    verdict.outcome_ = PacketVerdict::Outcome::MacFailure;
    verdict.mac_failure_ = failure;
    return verdict;
}

PacketVerdict UnifiedPerPacketAdjudicationChain::admit(std::size_t /* source */, const RadioView& source_radio,
                                                       std::size_t /* destination */,
                                                       const RadioView& destination_radio) const {
    if (!source_radio.available) {
        return reject(MacFailure::NodeFailed);
    }
    if (!destination_radio.receive_capable) {
        return reject(MacFailure::Unregistered);
    }
    PacketVerdict verdict;
    return verdict;
}

PacketVerdict UnifiedPerPacketAdjudicationChain::adjudicate(
    const PacketContext& packet, const RadioView& source, const RadioView& destination,
    const PerLookupTable* per_table, const InterferenceSource& interference) const {
    PacketVerdict verdict;

    // --- MAC gates: reasons a packet never reaches the PHY stages.
    if (!source.available) {
        return reject(MacFailure::NodeFailed);
    }
    if (!destination.available) {
        return reject(MacFailure::NodeFailed);
    }
    if (!destination.receive_capable) {
        return reject(MacFailure::Unregistered);
    }
    if (!bands_overlap(source, destination)) {
        return reject(MacFailure::LinkOutage);
    }
    if (packet.destination_transmitting) {
        return reject(MacFailure::HalfDuplexBlocked);
    }

    // --- Channel authority and antenna gain: the wanted signal at the receiver.
    const auto [there_theta, there_phi] = direction_degrees(source.position, destination.position);
    const auto [back_theta, back_phi] = direction_degrees(destination.position, source.position);
    const double antenna_db = source.antenna->gain_db(there_theta, there_phi) +
                              destination.antenna->gain_db(back_theta, back_phi);
    const double noise_w = dbm_to_w(
        noise_dbm(destination.bandwidth_hz, settings_.noise_figure_db, settings_.ambient_psd_dbm_hz));

    MeasuredSignal measured;
    double signal_w = 0.0;
    switch (destination.channel_mode) {
        case ChannelAuthorityMode::PhysicalModel:
            signal_w = dbm_to_w(source.tx_power_dbm + antenna_db -
                                settings_.propagation->path_loss_db_between(
                                    source.position, destination.position, source.band_center_hz));
            break;
        case ChannelAuthorityMode::MeasuredLossTrace: {
            // The trace is the only loss authority on the link (ADR-0006).
            if (settings_.propagation->is_passthrough() == false) {
                throw EngineError(
                    engine_error_code::kValidation,
                    "Radio Interface '" + std::string(destination.node_id) + "/" +
                        std::string(destination.interface_id) +
                        "' uses ChannelAuthorityMode MEASURED_LOSS_TRACE together with a synthetic "
                        "propagation model; the measured loss would be counted twice",
                    json::Value::object_of(
                        {{"channel_mode", channel_authority_name(ChannelAuthorityMode::MeasuredLossTrace)},
                         {"interface", std::string(destination.node_id) + "/" + std::string(destination.interface_id)}}));
            }
            measured = measured_signal(settings_.channel_trace, source, destination, packet.start_time_s);
            if (!measured.path_loss_db.has_value()) {
                verdict.outcome_ = PacketVerdict::Outcome::PhyFailure;
                verdict.phy_failure_ = PhyFailure::DataGapUnavailable;
                return verdict;
            }
            signal_w = dbm_to_w(source.tx_power_dbm + antenna_db - *measured.path_loss_db);
            break;
        }
        case ChannelAuthorityMode::MeasuredSinrTrace:
            measured = measured_signal(settings_.channel_trace, source, destination, packet.start_time_s);
            if (!measured.sinr_linear.has_value()) {
                verdict.outcome_ = PacketVerdict::Outcome::PhyFailure;
                verdict.phy_failure_ = PhyFailure::DataGapUnavailable;
                return verdict;
            }
            signal_w = measured.reference_signal_w.value_or(0.0);
            break;
    }

    // --- Interference superposition and chunked SINR / EESM.
    const std::size_t chunks = std::max<std::size_t>(1, settings_.chunks);
    const double duration_s = packet.end_time_s - packet.start_time_s;
    double inverse_sinr_sum = 0.0;
    double interference_w = 0.0;
    double jamming_w = 0.0;
    for (std::size_t chunk = 0; chunk < chunks; ++chunk) {
        const double time_s =
            packet.start_time_s + duration_s * (static_cast<double>(chunk) + 0.5) / static_cast<double>(chunks);
        double chunk_interference_w = 0.0;
        double chunk_jamming_w = 0.0;
        for (const Interferer& interferer : interference.active_interferers(packet.destination, time_s)) {
            if (interferer.transmitter == packet.source) {
                continue;  // the wanted transmitter of this packet is not interference for it
            }
            chunk_interference_w += interferer.power_w;
            if (interferer.jammer) {
                chunk_jamming_w += interferer.power_w;
            }
        }
        interference_w += chunk_interference_w / static_cast<double>(chunks);
        jamming_w += chunk_jamming_w / static_cast<double>(chunks);

        double sinr_linear = 0.0;
        if (measured.sinr_linear.has_value()) {
            if (chunk_interference_w == 0.0) {
                sinr_linear = *measured.sinr_linear;  // nothing to superpose: the trace alone decides
            } else {
                // ΔPSD superposition: 1/SINR_new = 1/SINR_old + ΔI/S. It needs the reference signal
                // power S(t) and the trace's own N+I (or PSD); a scalar-only SINR trace cannot take it.
                if (!measured.reference_signal_w.has_value() ||
                    !measured.noise_plus_interference_w.has_value()) {
                    throw EngineError(
                        engine_error_code::kValidation,
                        "Radio Interface '" + std::string(destination.node_id) + "/" +
                            std::string(destination.interface_id) + "' adjudicates from a "
                            "MEASURED_SINR_TRACE under co-channel interference, but its trace sample "
                            "lacks reference signal power S(t) and noise-plus-interference, so ΔPSD "
                            "cannot be superposed",
                        json::Value::object_of(
                            {{"channel_mode", channel_authority_name(ChannelAuthorityMode::MeasuredSinrTrace)},
                             {"interface", std::string(destination.node_id) + "/" + std::string(destination.interface_id)},
                             {"sim_time_s", packet.start_time_s}}));
                }
                sinr_linear = *measured.reference_signal_w /
                              (*measured.noise_plus_interference_w + chunk_interference_w);
            }
        } else {
            sinr_linear = signal_w / (chunk_interference_w + noise_w);
        }
        inverse_sinr_sum += 1.0 / sinr_linear;
    }
    const double effective_sinr_db = -10.0 * std::log10(inverse_sinr_sum / static_cast<double>(chunks));

    verdict.rx_power_dbm_ = w_to_dbm(signal_w);
    verdict.interference_dbm_ = w_to_dbm(interference_w);
    verdict.noise_dbm_ = w_to_dbm(noise_w);
    verdict.effective_sinr_db_ = effective_sinr_db;
    verdict.per_ = 1.0;

    // --- Header synchronisation.
    if (effective_sinr_db < settings_.header_sync_threshold_db) {
        verdict.outcome_ = PacketVerdict::Outcome::PhyFailure;
        verdict.phy_failure_ = PhyFailure::HeaderSyncFailed;
    } else {
        // --- PER lookup and CRC.
        const PerModel::Result result =
            per_table != nullptr
                ? TablePerModel(*per_table, settings_.per_below_range).per(packet.mcs, effective_sinr_db)
                : builtin_per_->per(packet.mcs, effective_sinr_db);
        verdict.per_ = result.per;
        if (result.failure.has_value()) {
            verdict.outcome_ = PacketVerdict::Outcome::PhyFailure;
            verdict.phy_failure_ = *result.failure;
        } else if (packet.crc_rng.random() < result.per) {
            verdict.outcome_ = PacketVerdict::Outcome::PhyFailure;
            verdict.phy_failure_ = PhyFailure::CrcFailed;
        }
    }

    // --- Jamming dominance: a packet lost in the PHY stages whose jammer interference exceeds
    // both the wanted signal and every other interferer is attributed to jamming.
    if (verdict.outcome_ == PacketVerdict::Outcome::PhyFailure &&
        verdict.phy_failure_ != PhyFailure::DataGapUnavailable) {
        const double other_interference_w = interference_w - jamming_w;
        const double wanted_w = measured.reference_signal_w.value_or(signal_w);
        if (jamming_w > 0.0 && jamming_w > other_interference_w && jamming_w > wanted_w) {
            verdict.phy_failure_ = PhyFailure::JammingDominant;
        }
    }
    return verdict;
}

}  // namespace wsim::engine
