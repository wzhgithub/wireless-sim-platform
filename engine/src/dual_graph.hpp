// The dual graph: sparse Logical Links versus pruned physical Interference Coupling (ADR-0004).
//
// Two graphs describe a scenario and they are built independently:
//
// * `LogicalGraph` holds the Logical Links — the planned communication relationships (about 2N
//   edges for N nodes) used for access, routing and relay.
// * `InterferenceCouplingGraph` holds the physical couplings: every transmitter (communication
//   radio or jammer) that can raise the interference at a receiver above the pruning threshold,
//   whether or not a Logical Link connects them.
//
// The coupling pruner takes no Logical Link as input. That is deliberate: pruning interference
// down to the sparse link graph would make non-communicating co-channel transmitters and jammers
// vanish from SINR adjudication (AGENTS.md rule 3).
#pragma once

#include <cstddef>
#include <cstdint>
#include <optional>
#include <span>
#include <string_view>
#include <vector>

#include "models.hpp"
#include "topology.hpp"

namespace wsim::engine {

/// Read-only view of one Radio Interface's state as both graphs see it. The runtime fills one
/// entry per Radio Interface and refreshes it whenever a Control Knob changes a radio.
struct RadioView {
    std::size_t node_index = 0;  // index of the owning node in the runtime's node array
    std::string_view node_id;
    std::string_view interface_id;
    Vec3 position;
    double tx_power_dbm = 0.0;
    double band_center_hz = 0.0;
    double bandwidth_hz = 0.0;
    const AntennaGain* antenna = nullptr;
    /// False for a transmit-only protocol stack: the radio has no receiver to disturb.
    bool receive_capable = true;
    /// False while the node is failed or asleep.
    bool available = true;
    /// True for a jammer's Radio Interface.
    bool jammer = false;
    /// Where this radio takes the authority over its received signal from.
    ChannelAuthorityMode channel_mode = ChannelAuthorityMode::PhysicalModel;

    double band_low_hz() const noexcept { return band_center_hz - bandwidth_hz / 2.0; }
    double band_high_hz() const noexcept { return band_center_hz + bandwidth_hz / 2.0; }
};

/// Whether the bands `[center - width/2, center + width/2]` of two radios share spectrum.
bool bands_overlap(const RadioView& left, const RadioView& right) noexcept;

/// The fraction of `transmitter`'s radiated power that falls inside `receiver`'s band, for a
/// transmitter whose power is spread flat over its own band (0 when the bands do not overlap).
double in_band_fraction(const RadioView& transmitter, const RadioView& receiver) noexcept;

/// Thermal noise in dBm over `bandwidth_hz` for the environment's ambient PSD and noise figure.
double noise_dbm(double bandwidth_hz, double noise_figure_db, double ambient_psd_dbm_hz);

/// The angles from `from` towards `to`, in the (theta, phi) degrees an `AntennaGain` takes.
std::pair<double, double> direction_degrees(const Vec3& from, const Vec3& to);

/// The sparse graph of Logical Links.
class LogicalGraph {
  public:
    struct Link {
        std::size_t src_radio;  // indices into the RadioView array
        std::size_t dst_radio;
        std::size_t src_node;   // indices into the runtime's node array
        std::size_t dst_node;
        /// False while the link cannot carry traffic: its endpoints no longer share spectrum, or
        /// an endpoint's node is failed or asleep.
        bool up = true;
    };

    /// Rebuild from the scenario's links (sorted by `link_id`) and the current radio state.
    void rebuild(std::span<const LogicalLinkSpec> specs, std::span<const RadioView> radios);

    /// Entry `i` belongs to `scenario.logical_links()[i]`.
    std::span<const Link> links() const noexcept { return links_; }
    std::size_t up_count() const noexcept;

    /// Indices of the links that leave `node` (in `link_id` order).
    std::span<const std::size_t> outgoing(std::size_t node) const noexcept;

    /// The hop-minimal route from `from` to `to` as link indices: a breadth-first search whose
    /// neighbours are visited in `link_id` order, so the same graph always yields the same
    /// route. Empty when the nodes are the same or no route of up links exists.
    std::vector<std::size_t> route(std::size_t from, std::size_t to) const;

  private:
    std::vector<Link> links_;
    std::vector<std::vector<std::size_t>> outgoing_;  // per node: link indices
    std::size_t node_count_ = 0;
};

/// Which graphs a Control Knob commit dirtied (the frozen `DirtyGraphKind` values).
enum class DirtyGraph : std::uint8_t { Logical, Interference };

/// The Interference Coupling graph: transmitter -> receiver pairs that pass the pruning policy.
class InterferenceCouplingGraph {
  public:
    struct Coupling {
        std::size_t transmitter;  // index into the RadioView array
        /// Power of the transmitter's full band received at the receiver, in dBm.
        double interference_dbm;
    };

    /// Re-evaluate every (transmitter, receiver) pair for the current radio state. Logical Links
    /// play no part: a pair couples when its bands overlap (unless the policy waives that), it is
    /// within range, and the transmitter's power received inside the receiver's band clears both
    /// the `I/N` threshold and any absolute received-power floor.
    void rebuild(std::span<const RadioView> radios, const PathLoss& propagation,
                 const InterferencePruning& policy, double noise_figure_db, double ambient_psd_dbm_hz);

    /// Transmitters coupled into `receiver`, in transmitter index order.
    std::span<const Coupling> couplers_of(std::size_t receiver) const noexcept;

    std::size_t edge_count() const noexcept;
    /// Candidate pairs of distinct nodes that share spectrum (or are exempt from that check) and
    /// lie within range — the pairs the power threshold was evaluated on.
    std::size_t evaluated_pairs() const noexcept { return evaluated_pairs_; }

  private:
    std::vector<std::vector<Coupling>> couplers_;  // per receiver
    std::size_t edge_count_ = 0;
    std::size_t evaluated_pairs_ = 0;
};

}  // namespace wsim::engine
