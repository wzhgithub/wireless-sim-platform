// Builders of BuildPlan documents for the engine's self-tests.
#pragma once

#include <string>
#include <utility>
#include <vector>

#include "json.hpp"
#include "model_factory.hpp"
#include "scenario.hpp"

namespace wsim_test {

namespace json = wsim::engine::json;

/// Builds a BuildPlan document with the shape `wsim.compiler.compile_scenario` emits, carrying a
/// correct `build_plan_digest`, so the engine accepts it exactly as it accepts a compiled plan.
class PlanBuilder {
  public:
    PlanBuilder() {
        json::Value profiles = json::Value::object();
        profiles.set("terminal", profile("terminal", "terminal", "mac.tdma.v1", 20.0, 2.4e9, 20.0e6));
        profiles.set("jammer", profile("jammer", "jammer", "mac.tx_only.v1", 30.0, 2.4e9, 60.0e6));
        profiles.set("relay", profile("relay", "relay", "mac.tdma.v1", 20.0, 2.4e9, 20.0e6));
        spec_.set("node_profiles", std::move(profiles));
        spec_.set("environment",
                  json::Value::object_of({{"propagation", slot("prop.log_distance.v1", "exponent", 3.0)},
                                          {"noise_figure_db", 5.0},
                                          {"ambient_psd_dbm_hz", -174.0}}));
        spec_.set("interference_pruning",
                  json::Value::object_of({{"require_band_overlap", true},
                                          {"min_rx_interference_dbm", nullptr},
                                          {"min_i_over_n_db", -10.0},
                                          {"max_distance_m", nullptr}}));
        spec_.set("jammers", json::Value::object());
        spec_.set("faults", json::Value::object());
    }

    PlanBuilder& duration(double seconds) {
        spec_.set("duration_s", seconds);
        return *this;
    }

    /// A node mounting the `terminal` profile (one TDMA radio on 2.4 GHz).
    PlanBuilder& node(const std::string& node_id, double x, double y = 0.0,
                      const std::string& profile_id = "terminal") {
        nodes_.set(node_id, json::Value::object_of({{"node_id", node_id},
                                                   {"profile_id", profile_id},
                                                   {"subnet_ids", json::Value::array()},
                                                   {"position_m", json::Value::array_of({x, y, 1.0})},
                                                   {"metadata", json::Value::object()}}));
        return *this;
    }

    PlanBuilder& link(const std::string& link_id, const std::string& src, const std::string& dst) {
        links_.set(link_id, json::Value::object_of({{"link_id", link_id},
                                                   {"src_node_id", src},
                                                   {"src_interface_id", "rf0"},
                                                   {"dst_node_id", dst},
                                                   {"dst_interface_id", "rf0"},
                                                   {"link_role", "access"}}));
        return *this;
    }

    /// A constant-bit-rate flow of 512-byte packets at `rate_pps`, from 0 s to `stop_s`.
    PlanBuilder& flow(const std::string& flow_id, const std::string& src, const std::string& dst,
                      double rate_pps, double stop_s) {
        flows_.set(flow_id, json::Value::object_of({{"flow_id", flow_id},
                                                   {"src_node_id", src},
                                                   {"dst_node_id", dst},
                                                   {"model", slot("traffic.cbr.v1", "rate_pps", rate_pps)},
                                                   {"start_s", 0.0},
                                                   {"stop_s", stop_s},
                                                   {"packet_size_bytes", 512},
                                                   {"mcs", 0}}));
        return *this;
    }

    /// A wideband jammer node radiating with `duty_cycle`.
    PlanBuilder& jammer(const std::string& jammer_id, double x, double y, double duty_cycle) {
        node(jammer_id, x, y, "jammer");
        spec_["jammers"]
            .set(jammer_id, json::Value::object_of({{"jammer_id", jammer_id},
                                                   {"node_id", jammer_id},
                                                   {"interface_id", "rf0"},
                                                   {"waveform", slot("jam.wideband.v1", "duty_cycle", duty_cycle)},
                                                   {"start_s", 0.0},
                                                   {"stop_s", nullptr}}));
        return *this;
    }

    PlanBuilder& fault(const std::string& fault_id, const std::string& node_id) {
        spec_["faults"]
            .set(fault_id, json::Value::object_of({{"fault_id", fault_id},
                                                 {"target_scope",
                                                  json::Value::object_of({
                                                      {"node_ids", json::Value::array_of({node_id})},
                                                      {"interface_refs", json::Value::array()},
                                                      {"subnet_ids", json::Value::array()},
                                                      {"roles", json::Value::array()},
                                                      {"all_nodes", false},
                                                  })},
                                                 {"rule", slot("fault.permanent.v1")}}));
        return *this;
    }

    /// The plan document, with its digest computed the way the compiler computes it.
    json::Value plan() const {
        json::Value spec = spec_;
        spec.set("scenario_id", "self-test");
        spec.set("version", "1.0.0");
        spec.set("preset_refs", json::Value::array());
        spec.set("nodes", nodes_);
        spec.set("logical_links", links_);
        spec.set("traffic_flows", flows_);
        spec.set("data_bindings", json::Value::array());
        spec.set("plugin_bindings", json::Value::object());
        spec.set("remove_ids", json::Value::object());
        spec.set("output_level", "sampled_trace");
        spec.set("base_seed", 42);
        json::Value plan = json::Value::object_of({
            {"build_plan_digest", std::string(64, '0')},
            {"scenario_canonical_digest", std::string(64, '0')},
            {"engine_capability_api", "1.0.0"},
            {"expanded_scenario", std::move(spec)},
            {"creation_order", json::Value::array()},
            {"resolved_plugins", json::Value::array()},
            {"resolved_assets", json::Value::array()},
            {"materialized_irs", json::Value::array()},
            {"control_dag", json::Value::array()},
            {"scoped_knob_owners", json::Value::object()},
            {"scoped_blackboard_owners", json::Value::object()},
            {"confidence_level", "model_assumption"},
        });
        plan.set("build_plan_digest", wsim::engine::build_plan_digest_of(plan));
        return plan;
    }

    wsim::engine::BuiltScenario build() const {
        return wsim::engine::BuiltScenario::build(plan(), nullptr, wsim::engine::ModelFactory());
    }

  private:
    /// A model slot with one numeric parameter.
    static json::Value slot(const std::string& type, const std::string& key, double value) {
        return json::Value::object_of(
            {{"type", type}, {"version", "1.0.0"}, {"params", json::Value::object_of({{key, value}})}});
    }

    static json::Value slot(const std::string& type) {
        return json::Value::object_of({{"type", type}, {"version", "1.0.0"}, {"params", json::Value::object()}});
    }

    static json::Value profile(const std::string& profile_id, const std::string& role,
                               const std::string& stack, double tx_power_dbm, double center_hz,
                               double bandwidth_hz) {
        return json::Value::object_of({
            {"profile_id", profile_id},
            {"role", role},
            {"mobility", slot("mob.static.v1")},
            {"interfaces",
             json::Value::array_of({json::Value::object_of(
                 {{"interface_id", "rf0"},
                  {"band_center_hz", center_hz},
                  {"bandwidth_hz", bandwidth_hz},
                  {"tx_power_dbm", tx_power_dbm},
                  {"antenna", slot("ant.isotropic.v1")},
                  {"protocol_stack", slot(stack)},
                  {"per_table_ref", nullptr},
                  {"channel_mode", "physical_model"},
                  {"extra_protocol_stacks", json::Value::array()}})})},
        });
    }

    json::Value spec_ = json::Value::object_of({{"duration_s", 1.0}});
    json::Value nodes_ = json::Value::object();
    json::Value links_ = json::Value::object();
    json::Value flows_ = json::Value::object();
};

}  // namespace wsim_test
