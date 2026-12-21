// The Unified Per-Packet Adjudication Chain (ADR-0004, ADR-0006).
//
// Every reception decision is made here and nowhere else. The chain runs, in order:
//
//   MAC gates -> channel authority -> antenna gain -> interference superposition
//   -> chunked SINR / EESM -> header sync -> PER lookup -> CRC
//
// and returns a `PacketVerdict`. A verdict that reports a failure can only be created by the
// chain (its constructors are private), so no code path can drop a packet with a reason of its
// own, and MAC / topology failures and PHY failures are separate enumerations that can never be
// confused (AGENTS.md rule 3).
//
// Two stages are seams. `InterferenceSource` supplies the interference entering superposition:
// the standalone runtime sums the transmitters of the Interference Coupling graph that are on
// the air; an ns-3-backed build can read a spectrum channel instead. `PerModel` supplies the
// error-rate lookup: a built-in curve, or the PER_LOOKUP_TABLE a scenario binds.
#pragma once

#include <cmath>
#include <cstddef>
#include <cstdint>
#include <memory>
#include <optional>
#include <string_view>
#include <vector>

#include "dual_graph.hpp"
#include "ir_readers.hpp"
#include "models.hpp"
#include "rng.hpp"

namespace wsim::engine {

/// Topology / MAC class codes: the packet never reached the PHY stages.
enum class MacFailure : std::uint8_t {
    Unregistered,
    NoRoute,
    NoSlot,
    HalfDuplexBlocked,
    LinkOutage,
    NodeFailed,
};

/// PHY stages of the chain.
enum class PhyFailure : std::uint8_t {
    HeaderSyncFailed,
    LowSinr,
    JammingDominant,
    CrcFailed,
    DataGapUnavailable,
};

/// The frozen `FailureReasonCode` spelling (`"NO_ROUTE"`, `"LOW_SINR"`, ...).
std::string_view failure_code(MacFailure failure) noexcept;
std::string_view failure_code(PhyFailure failure) noexcept;

/// The outcome of the chain for one packet.
class PacketVerdict {
  public:
    enum class Outcome : std::uint8_t { Delivered, MacFailure, PhyFailure };

    Outcome outcome() const noexcept { return outcome_; }
    bool delivered_hop() const noexcept { return outcome_ == Outcome::Delivered; }
    std::optional<MacFailure> mac_failure() const noexcept {
        return outcome_ == Outcome::MacFailure ? std::optional<MacFailure>(mac_failure_)
                                               : std::nullopt;
    }
    std::optional<PhyFailure> phy_failure() const noexcept {
        return outcome_ == Outcome::PhyFailure ? std::optional<PhyFailure>(phy_failure_)
                                               : std::nullopt;
    }
    /// The failure code, or empty for a delivered packet.
    std::string_view failure_code() const noexcept;

    // PHY measurements. They are NaN when the PHY stages did not run (a MAC gate rejected the
    // packet); the runtime reports those as null.
    double rx_power_dbm() const noexcept { return rx_power_dbm_; }
    double interference_dbm() const noexcept { return interference_dbm_; }
    double noise_dbm() const noexcept { return noise_dbm_; }
    double effective_sinr_db() const noexcept { return effective_sinr_db_; }
    double per() const noexcept { return per_; }

  private:
    friend class UnifiedPerPacketAdjudicationChain;

  public:
    /// The neutral verdict, "delivered", for structures that hold a verdict before the chain has
    /// run. A verdict that reports a failure cannot be built outside the chain.
    PacketVerdict() = default;

  private:
    Outcome outcome_ = Outcome::Delivered;
    MacFailure mac_failure_ = MacFailure::NoRoute;
    PhyFailure phy_failure_ = PhyFailure::LowSinr;
    double rx_power_dbm_ = std::nan("");
    double interference_dbm_ = std::nan("");
    double noise_dbm_ = std::nan("");
    double effective_sinr_db_ = std::nan("");
    double per_ = std::nan("");
};

/// One transmitter that is on the air and coupled into a receiver.
struct Interferer {
    std::size_t transmitter;  // index into the RadioView array
    bool jammer;
    /// Its power inside the receiver's band, in watts.
    double power_w;
};

/// Hook: the interference PSD superposition input of the chain.
class InterferenceSource {
  public:
    virtual ~InterferenceSource() = default;

    /// Transmitters coupled into `receiver` (a RadioView index) that radiate at `time_s`. The
    /// set comes from the Interference Coupling graph, never from the Logical Link graph.
    virtual std::vector<Interferer> active_interferers(std::size_t receiver, double time_s) const = 0;
};

/// Hook: packet error rate at an effective SINR.
class PerModel {
  public:
    /// `failure` is set when the signal cannot support the MCS at all; otherwise `per` is the
    /// probability with which the CRC stage rejects the packet.
    struct Result {
        std::optional<PhyFailure> failure;
        double per = 1.0;
    };

    virtual ~PerModel() = default;
    virtual Result per(std::int32_t mcs, double sinr_db) const = 0;
};

/// The curve a scenario without a PER table adjudicates with. It is a placeholder that stands in
/// for a validated error model: PER is logistic around the SINR an MCS requires.
class BuiltinPerModel final : public PerModel {
  public:
    Result per(std::int32_t mcs, double sinr_db) const override;

    /// SINR at which the logistic curve gives a PER of 0.5 for `mcs`.
    static double required_sinr_db(std::int32_t mcs) noexcept;
};

/// Adjudicates with a bound PER_LOOKUP_TABLE. A lookup below the table's SNR range is refused
/// unless the scenario opted into clamping, because nothing measured says what the error rate is
/// there. Above the range the top row is used: a packet error rate never rises with SNR, so the
/// best measured rate bounds a stronger signal.
class TablePerModel final : public PerModel {
  public:
    TablePerModel(const PerLookupTable& table, PerLookupTable::OutOfRangePolicy below_range) noexcept
        : table_(table), below_range_(below_range) {}
    Result per(std::int32_t mcs, double sinr_db) const override;

  private:
    const PerLookupTable& table_;
    PerLookupTable::OutOfRangePolicy below_range_;
};

/// Over-the-air duration: the scaffold maps an MCS onto `1 Mbit/s * (mcs + 1)`.
double phy_rate_bps(std::int32_t mcs) noexcept;

/// What the chain needs to know about one packet on the air.
struct PacketContext {
    std::size_t source;        // RadioView index of the transmitting radio
    std::size_t destination;   // RadioView index of the receiving radio
    double start_time_s;
    double end_time_s;
    std::int32_t mcs;
    /// The receiving radio is itself transmitting during the packet (half-duplex radios cannot
    /// receive while they transmit).
    bool destination_transmitting;
    /// Stream the CRC stage draws from.
    DeterministicRng& crc_rng;
};

class UnifiedPerPacketAdjudicationChain {
  public:
    struct Settings {
        const PathLoss* propagation = nullptr;
        /// The measured channel tensor; a MEASURED_* Radio Interface cannot be adjudicated without it.
        const ChannelTraceTensor* channel_trace = nullptr;
        double noise_figure_db = 5.0;
        double ambient_psd_dbm_hz = -174.0;
        /// Number of chunks the packet is divided into for chunked SINR and EESM.
        std::size_t chunks = 10;
        /// What a PER lookup below the table's range does; the scenario sets it from the
        /// out-of-range policies of its data bindings.
        PerLookupTable::OutOfRangePolicy per_below_range = PerLookupTable::OutOfRangePolicy::FailFast;
        /// Below this effective SINR the receiver cannot synchronise to the header.
        double header_sync_threshold_db = -5.0;
    };

    explicit UnifiedPerPacketAdjudicationChain(Settings settings)
        : settings_(settings), builtin_per_(std::make_unique<BuiltinPerModel>()) {}

    const Settings& settings() const noexcept { return settings_; }

    /// MAC-class rejection of a packet that is not put on the air at all (for example because
    /// the Logical Link graph offers no route): the only way to obtain such a verdict.
    PacketVerdict reject(MacFailure failure) const;

    /// Whether `source` may hand a packet to `destination` over the air.
    PacketVerdict admit(std::size_t source, const RadioView& source_radio, std::size_t destination,
                        const RadioView& destination_radio) const;

    /// Adjudicate the reception of `packet` in the current radio state.
    /// @throws EngineError `ENGINE_VALIDATION_ERROR` when a measured Channel Authority Mode is
    /// combined with a synthetic propagation model (double-counted loss), or when co-channel
    /// interference has to be superposed on a MEASURED_SINR_TRACE sample that lacks the inputs
    /// the superposition needs.
    PacketVerdict adjudicate(const PacketContext& packet, const RadioView& source,
                             const RadioView& destination, const PerLookupTable* per_table,
                             const InterferenceSource& interference) const;

  private:
    Settings settings_;
    std::unique_ptr<PerModel> builtin_per_;
};

/// Watts from dBm.
double dbm_to_w(double dbm) noexcept;
/// dBm from watts (`-inf` for zero).
double w_to_dbm(double watts) noexcept;

}  // namespace wsim::engine
