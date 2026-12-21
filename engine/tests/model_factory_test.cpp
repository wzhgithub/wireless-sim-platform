// ModelFactory registration and the Engine Capability Manifest derived from it.
#include <algorithm>
#include <memory>
#include <string>

#include "capability_manifest.hpp"
#include "model_factory.hpp"
#include "test_support.hpp"

namespace {

using wsim::engine::AntennaGain;
using wsim::engine::EngineModel;
using wsim::engine::EngineError;
using wsim::engine::MacBehavior;
using wsim::engine::ModelFactory;
using wsim::engine::PacketSchedule;
using wsim::engine::PathLoss;
using wsim::engine::PrimitiveCategory;
using wsim::engine::PrimitiveRegistry;
using wsim::engine::PrimitiveSpec;
using wsim::engine::Waveform;
using wsim::engine::as_role;
using wsim::engine::engine_error_code::kInternal;
using wsim::engine::engine_error_code::kValidation;
using wsim::engine::json::Value;

constexpr std::string_view kClosedObject = R"({"type": "object", "additionalProperties": false})";

WSIM_TEST(builtin_registry_holds_every_shipped_primitive_in_order) {
    const PrimitiveRegistry& registry = PrimitiveRegistry::builtins();
    const char* ids[] = {"ant.isotropic.v1",  "fault.permanent.v1", "jam.wideband.v1",
                         "mac.csma.v1",      "mac.tdma.v1",         "mac.tx_only.v1",
                         "mob.static.v1",    "prop.log_distance.v1", "prop.passthrough.v1",
                         "traffic.cbr.v1"};
    CHECK_EQ(registry.size(), sizeof(ids) / sizeof(ids[0]));
    for (const char* id : ids) {
        CHECK(registry.find(id, "1.0.0") != nullptr);
    }
    const auto all = registry.all();
    CHECK(std::is_sorted(all.begin(), all.end(), [](const PrimitiveSpec* left, const PrimitiveSpec* right) {
        return std::tie(left->primitive_id, left->version) <
               std::tie(right->primitive_id, right->version);
    }));
    CHECK_EQ(registry.find("mac.tdma.v1", "1.0.0")->category, PrimitiveCategory::Mac);
    CHECK_EQ(registry.find("jam.wideband.v1", "1.0.0")->category, PrimitiveCategory::Jammer);
}

WSIM_TEST(factory_builds_models_from_schema_validated_params) {
    const ModelFactory factory;
    const auto antenna = factory.create("ant.isotropic.v1", "1.0.0", Value::object());
    CHECK_EQ(as_role<AntennaGain>(*antenna).gain_db(90.0, 0.0), 0.0);

    const auto log_distance =
        factory.create("prop.log_distance.v1", "1.0.0", Value::parse(R"({"exponent": 3.0})"));
    CHECK_NEAR(as_role<PathLoss>(*log_distance).path_loss_db(100.0, 2.4e9), 60.0, 1e-9);
    CHECK_NEAR(as_role<PathLoss>(*log_distance).path_loss_db(0.5, 2.4e9), 0.0, 1e-9);

    const auto traffic =
        factory.create("traffic.cbr.v1", "1.0.0", Value::parse(R"({"rate_pps": 50.0})"));
    const auto times = as_role<PacketSchedule>(*traffic).packet_times_s(0.0, 1.0);
    CHECK_EQ(times.size(), std::size_t{50});
    CHECK_NEAR(times[1], 0.02, 1e-12);

    const auto jammer =
        factory.create("jam.wideband.v1", "1.0.0", Value::parse(R"({"duty_cycle": 0.5})"));
    CHECK(as_role<Waveform>(*jammer).is_radiating(0.0002, 0.0, std::nullopt));
    CHECK(!as_role<Waveform>(*jammer).is_radiating(0.0007, 0.0, std::nullopt));
    CHECK(!as_role<Waveform>(*jammer).is_radiating(0.5, 0.6, std::nullopt));

    const auto transmit_only = factory.create("mac.tx_only.v1", "1.0.0", Value::object());
    CHECK(!as_role<MacBehavior>(*transmit_only).capabilities().receive_capable);
    const auto csma = factory.create("mac.csma.v1", "1.0.0", Value::object());
    CHECK(as_role<MacBehavior>(*csma).capabilities().senses_medium);
}

WSIM_TEST(factory_rejects_unknown_primitives_and_invalid_params) {
    const ModelFactory factory;
    CHECK_THROWS_CODE(factory.create("ant.dipole.v1", "1.0.0", Value::object()), kValidation);
    CHECK_THROWS_CODE(factory.create("ant.isotropic.v1", "2.0.0", Value::object()), kValidation);
    CHECK_THROWS_CODE(factory.require("ant.isotropic.v1", "2.0.0"), kValidation);
    CHECK_THROWS_CODE(factory.create("prop.log_distance.v1", "1.0.0", Value::object()), kValidation);
    CHECK_THROWS_CODE(factory.create("prop.log_distance.v1", "1.0.0", Value::parse("{\"exponent\": 9.0}")), kValidation);
    CHECK_THROWS_CODE(factory.create("prop.log_distance.v1", "1.0.0", Value::parse("{\"exponent\": \"3\"}")), kValidation);
    CHECK_THROWS_CODE(factory.create("traffic.cbr.v1", "1.0.0", Value::parse("{\"rate_pps\": 1.0, \"extra\": true}")), kValidation);
    CHECK_THROWS_CODE(factory.create("traffic.cbr.v1", "1.0.0", Value::parse("{\"rate_pps\": 0.0}")), kValidation);
    CHECK_THROWS_CODE(factory.create("mac.tdma.v1", "1.0.0", Value()), kValidation);
    CHECK_THROWS_CODE(factory.create("mac.tdma.v1", "1.0.0", Value::array()), kValidation);
}

WSIM_TEST(a_new_primitive_needs_only_a_registration) {
    // What a later engine build does to add a primitive: define the model, register it in its
    // own translation unit. The factory, the manifest exporter and the runtime pick it up.
    class HelicalAntenna final : public EngineModel, public AntennaGain {
      public:
        explicit HelicalAntenna(const Value& params) : peak_db_(params.at("peak_db").as_number()) {}
        std::string_view primitive_id() const noexcept override { return "ant.helical.v1"; }
        std::string_view version() const noexcept override { return "0.1.0"; }
        double gain_db(double theta_deg, double /* phi_deg */) const override {
            return peak_db_ * std::cos(theta_deg * 3.141592653589793 / 180.0);
        }

      private:
        double peak_db_;
    };

    PrimitiveRegistry registry;
    registry.add(PrimitiveSpec{
        "ant.helical.v1",
        "0.1.0",
        PrimitiveCategory::Antenna,
        Value::parse(R"({"type": "object", "properties": {"peak_db": {"type": "number"}}, "required": ["peak_db"], "additionalProperties": false})"),
        [](const Value& params) -> std::unique_ptr<EngineModel> {
            return std::make_unique<HelicalAntenna>(params);
        },
    });
    const ModelFactory factory(registry);

    CHECK(factory.provides("ant.helical.v1", "0.1.0"));
    CHECK(!factory.provides("ant.isotropic.v1", "1.0.0"));  // a factory knows only its registry
    CHECK_NEAR(as_role<AntennaGain>(*factory.create("ant.helical.v1", "0.1.0", Value::parse("{\"peak_db\": 8.0}"))).gain_db(0.0, 0.0), 8.0, 1e-9);
    CHECK_THROWS_CODE(factory.create("ant.helical.v1", "0.1.0", Value::object()), kValidation);

    const Value manifest = wsim::engine::export_capability_manifest(factory, "linux/amd64");
    CHECK_EQ(manifest.at("primitives").size(), std::size_t{1});
    CHECK_EQ(manifest.at("primitives").at(0).at("primitive_id").as_string(), "ant.helical.v1");
    CHECK_EQ(manifest.at("primitives").at(0).at("version").as_string(), "0.1.0");
}

WSIM_TEST(registration_is_idempotent_but_never_conflicting) {
    const auto constructor = [](const Value&) -> std::unique_ptr<EngineModel> {
        class Dummy final : public EngineModel {
          public:
            std::string_view primitive_id() const noexcept override { return "phy.dummy.v1"; }
            std::string_view version() const noexcept override { return "1.0.0"; }
        };
        return std::make_unique<Dummy>();
    };
    PrimitiveRegistry registry;
    registry.add({"phy.dummy.v1", "1.0.0", PrimitiveCategory::Phy, Value::parse(kClosedObject), constructor});
    registry.add({"phy.dummy.v1", "1.0.0", PrimitiveCategory::Phy, Value::parse(kClosedObject), constructor});
    CHECK_EQ(registry.size(), std::size_t{1});
    CHECK_THROWS(registry.add({"phy.dummy.v1", "1.0.0", PrimitiveCategory::Channel, Value::parse(kClosedObject), constructor}),
                 wsim::engine::DuplicatePrimitiveError);
    CHECK_THROWS(registry.add({"", "1.0.0", PrimitiveCategory::Phy, Value::parse(kClosedObject), constructor}),
                 std::invalid_argument);
    CHECK_THROWS(registry.add({"phy.null.v1", "1.0.0", PrimitiveCategory::Phy, Value::parse(kClosedObject), nullptr}),
                 std::invalid_argument);
}

WSIM_TEST(a_primitive_without_its_category_role_fails_closed) {
    class Misfiled final : public EngineModel {
      public:
        std::string_view primitive_id() const noexcept override { return "ant.misfiled.v1"; }
        std::string_view version() const noexcept override { return "1.0.0"; }
    };
    PrimitiveRegistry registry;
    registry.add({"ant.misfiled.v1", "1.0.0", PrimitiveCategory::Antenna, Value::parse(kClosedObject),
                  [](const Value&) -> std::unique_ptr<EngineModel> { return std::make_unique<Misfiled>(); }});
    const ModelFactory factory(registry);
    const auto model = factory.create("ant.misfiled.v1", "1.0.0", Value::object());
    CHECK_THROWS_CODE(as_role<AntennaGain>(*model), kInternal);
}

WSIM_TEST(manifest_has_exactly_the_frozen_shape) {
    const Value manifest = wsim::engine::export_capability_manifest(ModelFactory(), "linux/arm64");
    CHECK_EQ(wsim_test::member_names(manifest), "cpu_arch,engine_capability_api,knobs,ns3_baseline_id,observables,primitives,supported_ir_versions");
    CHECK_EQ(manifest.at("cpu_arch").as_string(), "linux/arm64");
    CHECK_EQ(manifest.at("engine_capability_api").as_string(), "1.0.0");
    CHECK_EQ(manifest.at("supported_ir_versions").size(), std::size_t{4});
    CHECK_EQ(manifest.at("supported_ir_versions").at("per_lookup_table").as_string(), "1.0");
    CHECK_EQ(manifest.at("primitives").size(), PrimitiveRegistry::builtins().size());
    CHECK_EQ(manifest.at("observables").size(), std::size_t{3});
    CHECK_EQ(manifest.at("knobs").size(), std::size_t{5});
    for (const Value& knob : manifest.at("knobs").as_array()) {
        CHECK(knob.find("knob_id") && knob.find("target_level") && knob.find("apply_boundary") &&
              knob.find("dirty_graphs") && knob.find("value_json_schema"));
    }
}

WSIM_TEST(manifest_rejects_an_unknown_cpu_arch) {
    CHECK_THROWS_CODE(wsim::engine::export_capability_manifest(ModelFactory(), "linux/riscv64"), kValidation);
    CHECK(wsim::engine::is_cpu_arch(wsim::engine::native_cpu_arch()));
}

}  // namespace
