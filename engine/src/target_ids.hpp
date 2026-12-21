// Canonical target ids shared by the compiler, the control plane and the engine.
#pragma once

#include <cstdint>
#include <optional>
#include <string>
#include <string_view>

namespace wsim::engine {

/// Levels a target id can address, in the frozen `KnobTargetLevel` spelling.
enum class TargetLevel : std::uint8_t { Node, Interface, Subnet, Global };

/// `node:<id>`, `iface:<node>:<iface>`, `subnet:<id>` or `global`.
inline constexpr std::string_view target_level_name(TargetLevel level) noexcept {
    switch (level) {
        case TargetLevel::Node:
            return "node";
        case TargetLevel::Interface:
            return "interface";
        case TargetLevel::Subnet:
            return "subnet";
        case TargetLevel::Global:
            return "global";
    }
    return "";
}

namespace detail {

/// A segment is one or more characters other than ':' and ASCII whitespace.
inline bool is_id_segment(std::string_view text) {
    if (text.empty()) {
        return false;
    }
    for (const char character : text) {
        if (character == ':' || character == ' ' || (character >= '\t' && character <= '\r')) {
            return false;
        }
    }
    return true;
}

}  // namespace detail

/// Whether `id` has the canonical target form the compiler's scope expansion emits. This mirrors
/// the `target_id` pattern of `wsim/materializer/ir_formats.py`.
inline bool is_canonical_target_id(std::string_view id) noexcept {
    if (id == "global") {
        return true;
    }
    constexpr std::string_view kNode = "node:";
    constexpr std::string_view kSubnet = "subnet:";
    constexpr std::string_view kInterface = "iface:";
    if (id.starts_with(kNode)) {
        return detail::is_id_segment(id.substr(kNode.size()));
    }
    if (id.starts_with(kSubnet)) {
        return detail::is_id_segment(id.substr(kSubnet.size()));
    }
    if (id.starts_with(kInterface)) {
        const std::string_view rest = id.substr(kInterface.size());
        const std::size_t separator = rest.find(':');
        return separator != std::string_view::npos &&
               detail::is_id_segment(rest.substr(0, separator)) &&
               detail::is_id_segment(rest.substr(separator + 1));
    }
    return false;
}

/// The level `id` addresses; `std::nullopt` when `id` is not canonical.
inline std::optional<TargetLevel> target_level_of(std::string_view id) noexcept {
    if (!is_canonical_target_id(id)) {
        return std::nullopt;
    }
    if (id == "global") {
        return TargetLevel::Global;
    }
    if (id.starts_with("node:")) {
        return TargetLevel::Node;
    }
    if (id.starts_with("iface:")) {
        return TargetLevel::Interface;
    }
    return TargetLevel::Subnet;
}

}  // namespace wsim::engine
