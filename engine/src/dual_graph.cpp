#include "dual_graph.hpp"

#include <algorithm>
#include <cmath>
#include <deque>
#include <limits>
#include <map>
#include <numbers>
#include <utility>

namespace wsim::engine {

bool bands_overlap(const RadioView& left, const RadioView& right) noexcept {
    return left.band_low_hz() < right.band_high_hz() && right.band_low_hz() < left.band_high_hz();
}

double in_band_fraction(const RadioView& transmitter, const RadioView& receiver) noexcept {
    const double overlap = std::min(transmitter.band_high_hz(), receiver.band_high_hz()) -
                           std::max(transmitter.band_low_hz(), receiver.band_low_hz());
    if (!(overlap > 0.0) || !(transmitter.bandwidth_hz > 0.0)) {
        return 0.0;
    }
    return std::min(1.0, overlap / transmitter.bandwidth_hz);
}

double noise_dbm(double bandwidth_hz, double noise_figure_db, double ambient_psd_dbm_hz) {
    return ambient_psd_dbm_hz + 10.0 * std::log10(bandwidth_hz) + noise_figure_db;
}

std::pair<double, double> direction_degrees(const Vec3& from, const Vec3& to) {
    const double dx = to.x - from.x;
    const double dy = to.y - from.y;
    const double dz = to.z - from.z;
    const double distance = std::sqrt(dx * dx + dy * dy + dz * dz);
    if (distance == 0.0) {
        return {0.0, 0.0};
    }
    constexpr double kRadiansToDegrees = 180.0 / std::numbers::pi;
    const double theta = std::acos(std::clamp(dz / distance, -1.0, 1.0)) * kRadiansToDegrees;
    double phi = std::atan2(dy, dx) * kRadiansToDegrees;
    if (phi < 0.0) {
        phi += 360.0;
    }
    return {theta, phi};
}

// ---------------------------------------------------------------------------
// LogicalGraph
// ---------------------------------------------------------------------------

void LogicalGraph::rebuild(std::span<const LogicalLinkSpec> specs,
                           std::span<const RadioView> radios) {
    std::map<std::pair<std::string_view, std::string_view>, std::size_t> radio_of;
    node_count_ = 0;
    for (std::size_t index = 0; index < radios.size(); ++index) {
        radio_of.emplace(std::make_pair(radios[index].node_id, radios[index].interface_id), index);
        node_count_ = std::max(node_count_, radios[index].node_index + 1);
    }

    links_.clear();
    links_.reserve(specs.size());
    for (const LogicalLinkSpec& spec : specs) {
        const auto source = radio_of.find(std::make_pair(spec.src_node_id, spec.src_interface_id));
        const auto destination =
            radio_of.find(std::make_pair(spec.dst_node_id, spec.dst_interface_id));
        if (source == radio_of.end() || destination == radio_of.end()) {
            // An endpoint is not mounted: the link can never carry traffic.
            links_.push_back({0, 0, 0, 0, false});
            continue;
        }
        const RadioView& src = radios[source->second];
        const RadioView& dst = radios[destination->second];
        // A link is up while both ends are in service and still share spectrum: a retuned radio
        // takes its links out of service until the other end follows.
        const bool up = src.available && dst.available && bands_overlap(src, dst);
        links_.push_back(
            {source->second, destination->second, src.node_index, dst.node_index, up});
    }

    outgoing_.assign(node_count_, {});
    for (std::size_t index = 0; index < links_.size(); ++index) {
        if (links_[index].up) {
            outgoing_[links_[index].src_node].push_back(index);
        }
    }
}

std::size_t LogicalGraph::up_count() const noexcept {
    return static_cast<std::size_t>(
        std::count_if(links_.begin(), links_.end(), [](const Link& link) { return link.up; }));
}

std::span<const std::size_t> LogicalGraph::outgoing(std::size_t node) const noexcept {
    return node < outgoing_.size() ? std::span<const std::size_t>(outgoing_[node])
                                   : std::span<const std::size_t>();
}

std::vector<std::size_t> LogicalGraph::route(std::size_t from, std::size_t to) const {
    if (from == to || from >= node_count_ || to >= node_count_) {
        return {};
    }
    constexpr std::size_t kNone = std::numeric_limits<std::size_t>::max();
    // Breadth-first search; `reached_by[node]` is the link that first reached the node.
    std::vector<std::size_t> reached_by(node_count_, kNone);
    std::vector<bool> visited(node_count_, false);
    std::deque<std::size_t> frontier{from};
    visited[from] = true;
    while (!frontier.empty() && !visited[to]) {
        const std::size_t node = frontier.front();
        frontier.pop_front();
        for (const std::size_t link : outgoing_[node]) {
            const std::size_t next = links_[link].dst_node;
            if (!visited[next]) {
                visited[next] = true;
                reached_by[next] = link;
                frontier.push_back(next);
            }
        }
    }
    if (!visited[to]) {
        return {};
    }
    std::vector<std::size_t> route;
    for (std::size_t node = to; node != from; node = links_[reached_by[node]].src_node) {
        route.push_back(reached_by[node]);
    }
    std::reverse(route.begin(), route.end());
    return route;
}

// ---------------------------------------------------------------------------
// InterferenceCouplingGraph
// ---------------------------------------------------------------------------

void InterferenceCouplingGraph::rebuild(std::span<const RadioView> radios,
                                        const PathLoss& propagation,
                                        const InterferencePruning& policy, double noise_figure_db,
                                        double ambient_psd_dbm_hz) {
    couplers_.assign(radios.size(), {});
    edge_count_ = 0;
    evaluated_pairs_ = 0;
    for (std::size_t receiver_index = 0; receiver_index < radios.size(); ++receiver_index) {
        const RadioView& receiver = radios[receiver_index];
        if (!receiver.receive_capable || !receiver.available) {
            continue;
        }
        const double noise = noise_dbm(receiver.bandwidth_hz, noise_figure_db, ambient_psd_dbm_hz);
        for (std::size_t transmitter_index = 0; transmitter_index < radios.size();
             ++transmitter_index) {
            const RadioView& transmitter = radios[transmitter_index];
            // A node never interferes with itself, and a node out of service does not radiate.
            if (transmitter.node_index == receiver.node_index || !transmitter.available) {
                continue;
            }
            if (policy.require_band_overlap && !bands_overlap(transmitter, receiver)) {
                continue;
            }
            const double distance = transmitter.position.distance_to(receiver.position);
            if (policy.max_distance_m.has_value() && distance > *policy.max_distance_m) {
                continue;
            }
            ++evaluated_pairs_;

            // Power of the transmitter as received inside the receiver's band.
            const auto [there_theta, there_phi] =
                direction_degrees(transmitter.position, receiver.position);
            const auto [back_theta, back_phi] =
                direction_degrees(receiver.position, transmitter.position);
            const double gains_db = transmitter.antenna->gain_db(there_theta, there_phi) +
                                    receiver.antenna->gain_db(back_theta, back_phi);
            const double path_loss_db = propagation.path_loss_db_between(
                transmitter.position, receiver.position, transmitter.band_center_hz);
            const double fraction = in_band_fraction(transmitter, receiver);
            double in_band_dbm = -std::numeric_limits<double>::infinity();
            if (fraction > 0.0) {
                in_band_dbm = transmitter.tx_power_dbm + gains_db - path_loss_db +
                              10.0 * std::log10(fraction);
            }
            const bool clears_interference_over_noise =
                in_band_dbm - noise >= policy.min_i_over_n_db;
            const bool clears_floor = !policy.min_rx_interference_dbm.has_value() ||
                                      in_band_dbm >= *policy.min_rx_interference_dbm;
            if (clears_interference_over_noise && clears_floor) {
                couplers_[receiver_index].push_back({transmitter_index, in_band_dbm});
                ++edge_count_;
            }
        }
    }
}

std::span<const InterferenceCouplingGraph::Coupling> InterferenceCouplingGraph::couplers_of(
    std::size_t receiver) const noexcept {
    return receiver < couplers_.size() ? std::span<const Coupling>(couplers_[receiver])
                                       : std::span<const Coupling>();
}

std::size_t InterferenceCouplingGraph::edge_count() const noexcept { return edge_count_; }

}  // namespace wsim::engine
