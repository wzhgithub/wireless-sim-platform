// Plain topology value types shared by the scenario, the dual graph and the adjudication chain.
#pragma once

#include <cmath>
#include <cstdint>
#include <optional>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

namespace wsim::engine {

struct Vec3 {
    double x = 0.0;
    double y = 0.0;
    double z = 0.0;

    double distance_to(const Vec3& other) const noexcept {
        const double dx = x - other.x;
        const double dy = y - other.y;
        const double dz = z - other.z;
        return std::sqrt(dx * dx + dy * dy + dz * dz);
    }
};

/// One Logical Link of the scenario: a planned communication relationship between two Radio
/// Interfaces. Entry `i` of the scenario's list is link `i` in both graphs.
struct LogicalLinkSpec {
    std::string link_id;
    std::string src_node_id;
    std::string src_interface_id;
    std::string dst_node_id;
    std::string dst_interface_id;
};

/// The frozen `ChannelAuthorityMode` values.
enum class ChannelAuthorityMode : std::uint8_t { PhysicalModel, MeasuredLossTrace, MeasuredSinrTrace };

std::string_view channel_authority_name(ChannelAuthorityMode mode) noexcept;
std::optional<ChannelAuthorityMode> channel_authority_from_name(std::string_view name) noexcept;

/// The frozen `InterferencePruningPolicy`.
struct InterferencePruning {
    bool require_band_overlap = true;
    std::optional<double> min_rx_interference_dbm;
    double min_i_over_n_db = -10.0;
    std::optional<double> max_distance_m;
};

/// The frozen `ControlScope`: which nodes a fault (or any scoped rule) covers.
struct ControlScope {
    std::vector<std::string> node_ids;
    std::vector<std::pair<std::string, std::string>> interface_refs;  // (node, interface)
    std::vector<std::string> subnet_ids;
    std::vector<std::string> roles;
    bool all_nodes = false;
};

}  // namespace wsim::engine
