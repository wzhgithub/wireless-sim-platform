// Canonical target ids: the one spelling the compiler, the control plane and the engine share.
#include <optional>
#include <string>

#include "target_ids.hpp"
#include "test_support.hpp"

namespace {

using wsim::engine::TargetLevel;
using wsim::engine::is_canonical_target_id;
using wsim::engine::target_level_of;
using wsim::engine::target_level_name;

WSIM_TEST(canonical_target_ids_have_four_levels) {
    struct Case {
        const char* id;
        std::optional<TargetLevel> level;
    };
    const Case cases[] = {
        {"global", TargetLevel::Global},
        {"node:a", TargetLevel::Node},
        {"node:relay-1.core", TargetLevel::Node},
        {"iface:a:rf0", TargetLevel::Interface},
        {"iface:gw-2:backhaul-1", TargetLevel::Interface},
        {"subnet:alpha", TargetLevel::Subnet},
        {"", std::nullopt},
        {"Global", std::nullopt},
        {"node:", std::nullopt},
        {"node:a:b", std::nullopt},
        {"node:a b", std::nullopt},
        {"iface:a", std::nullopt},
        {"iface:a:", std::nullopt},
        {"iface::rf0", std::nullopt},
        {"subnet:", std::nullopt},
        {"nodes:a", std::nullopt},
        {"node", std::nullopt},
        {" node:a", std::nullopt},
    };
    for (const Case& item : cases) {
        CHECK_EQ(is_canonical_target_id(item.id), item.level.has_value());
        const auto level = target_level_of(item.id);
        CHECK_EQ(level.has_value(), item.level.has_value());
        if (level.has_value() && item.level.has_value()) {
            CHECK(*level == *item.level);
        }
    }
    CHECK_EQ(target_level_name(TargetLevel::Interface), "interface");
    CHECK_EQ(target_level_name(TargetLevel::Subnet), "subnet");
}

}  // namespace
