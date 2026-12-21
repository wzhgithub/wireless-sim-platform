// The discrete-event runtime: routing, relaying, determinism, tick-batched stepping and knobs.
#include <cstdint>
#include <memory>
#include <string>
#include <string_view>

#include "errors.hpp"
#include "plan_fixtures.hpp"
#include "simulation.hpp"
#include "test_support.hpp"

namespace {

using namespace wsim_test;
using namespace wsim::engine;
using engine_error_code::kState;
using engine_error_code::kValidation;
using json::Value;

/// A scenario and the engine running it. The scenario outlives the engine, which refers to it.
struct Run {
    explicit Run(const PlanBuilder& builder, std::int64_t seed = 42)
        : scenario(builder.build()),
          engine(SimulationEngine::build(scenario, seed)) {}

    BuiltScenario scenario;
    std::unique_ptr<SimulationEngine> engine;
};

/// a -> b -> c, one 50 pps flow from a to c over 0.2 s (10 packets).
PlanBuilder relay_line() {
    return PlanBuilder{}
        .duration(0.2)
        .node("a", 0.0)
        .node("b", 300.0)
        .node("c", 600.0)
        .link("ab", "a", "b")
        .link("bc", "b", "c")
        .flow("f", "a", "c", 50.0, 0.2);
}

KnobCommit commit(double apply_at_s, const std::string& target_id, const std::string& knob_id,
                  Value value, const std::string& boundary) {
    KnobCommit commit;
    commit.apply_at_s = apply_at_s;
    commit.target_id = target_id;
    commit.knob_id = knob_id;
    commit.value = std::move(value);
    commit.apply_boundary = boundary;
    commit.source_instance_id = "policy";
    return commit;
}

std::int64_t metric(const Value& result, std::string_view key) {
    return result.at("metrics_summary").at(key).as_integer();
}

/// How many packet records ended with a failure code.
std::int64_t failures(const Value& result, std::string_view code) {
    const Value* count = result.at("metrics_summary").at("failure_reason_counts").find(code);
    return count == nullptr ? 0 : count->as_integer();
}

/// Transmit power of `node`'s `rf0` radio, as its snapshot reports it.
double tx_power_of(const Run& run, const std::string& node) {
    return run.engine->snapshot("iface:" + node + ":rf0")
        .at("interface_state")
        .at(node + "/rf0")
        .at("tx_power_dbm")
        .as_number();
}

WSIM_TEST(relays_carry_packets_end_to_end_with_lineage) {
    Run run(relay_line());
    run.engine->run_until(0.2);
    const Value result = run.engine->collect();
    CHECK_EQ(metric(result, "total_e2e_packets_sent"), 10);
    CHECK_EQ(metric(result, "total_e2e_packets_delivered"), 10);
    CHECK_EQ(metric(result, "total_hop_transmissions"), 20);
    CHECK_EQ(metric(result, "total_hop_successes"), 20);
    CHECK_NEAR(result.at("metrics_summary").at("e2e_delivery_ratio").as_number(), 1.0, 1e-12);
    CHECK(result.at("metrics_summary").at("mean_e2e_delay_ms").as_number() > 4.0);
    CHECK_EQ(result.at("termination_reason").as_string(), "completed");
    CHECK(result.at("metrics_summary").at("mean_sinr_db").as_number() > 30.0);

    // Every record carries its lineage; a packet is "delivered_e2e" on its last hop only.
    std::int64_t final_hops = 0;
    for (const Value& record : result.at("packet_records").as_array()) {
        const Value& lineage = record.at("lineage");
        CHECK(lineage.at("flow_packet_id").as_string().rfind("f:", 0) == 0);
        CHECK_EQ(lineage.at("attempt_id").as_integer(), 1);
        CHECK_EQ(lineage.at("transmission_id").as_string(),
                 lineage.at("flow_packet_id").as_string() + ":h" +
                     std::to_string(lineage.at("hop_id").as_integer()) + ":a1");
        CHECK(record.at("delivered_hop").as_bool());
        CHECK(record.at("failure_reason").is_null());
        CHECK_EQ(record.at("rng_stream_id").as_string(), "phy/crc");
        final_hops += record.at("delivered_e2e").as_bool() ? 1 : 0;
        if (lineage.at("hop_id").as_integer() == 0) {
            CHECK(record.at("delivered_e2e").is_bool() && !record.at("delivered_e2e").as_bool());
        }
    }
    CHECK_EQ(final_hops, 10);
}

WSIM_TEST(runs_are_reproducible_per_seed) {
    // A link at the edge of coverage, so the CRC draw decides many receptions.
    const PlanBuilder builder = PlanBuilder{}
                                    .duration(1.0)
                                    .node("a", 0.0)
                                    .node("b", 8577.0)
                                    .link("ab", "a", "b")
                                    .flow("f", "a", "b", 50.0, 1.0);
    Run first(builder, 42);
    Run again(builder, 42);
    Run other(builder, 43);
    first.engine->run_until(1.0);
    again.engine->run_until(1.0);
    other.engine->run_until(1.0);
    const Value result = first.engine->collect();
    const std::string reference = json::canonical(result);
    CHECK_EQ(json::canonical(again.engine->collect()), reference);  // the same seed, the same run
    CHECK(json::canonical(other.engine->collect()) != reference);   // another seed, another run
    CHECK(metric(result, "total_e2e_packets_delivered") > 0);
    CHECK(metric(result, "total_e2e_packets_delivered") < metric(result, "total_e2e_packets_sent"));
    CHECK(result.at("metrics_summary").at("failure_reason_counts").find("CRC_FAILED") != nullptr);
}

WSIM_TEST(stepping_in_pieces_matches_one_pass) {
    // Tick-batched control steps the engine piecewise; without commits that must change nothing.
    Run whole(relay_line());
    Run pieces(relay_line());
    whole.engine->run_until(1.0);
    for (const double target : {0.07, 0.2, 0.55, 1.0}) {
        pieces.engine->run_until(target);
    }
    CHECK_EQ(json::canonical(pieces.engine->collect()), json::canonical(whole.engine->collect()));
    CHECK_NEAR(pieces.engine->sim_time_s(), 0.2, 1e-12);  // never past the scenario's end
    CHECK(pieces.engine->finished());
}

WSIM_TEST(without_a_route_a_packet_never_reaches_the_air) {
    // c can be reached from b, but nothing connects a to the rest: a MAC-class failure.
    Run run(PlanBuilder{}
                .duration(0.06)
                .node("a", 0.0)
                .node("b", 300.0)
                .node("c", 600.0)
                .link("bc", "b", "c")
                .flow("f", "a", "c", 50.0, 0.06));
    run.engine->run_until(0.06);
    const Value result = run.engine->collect();
    CHECK_EQ(metric(result, "total_e2e_packets_sent"), 3);
    CHECK_EQ(metric(result, "total_hop_transmissions"), 0);
    CHECK_EQ(failures(result, "NO_ROUTE"), 3);
    for (const Value& record : result.at("packet_records").as_array()) {
        CHECK(!record.at("delivered_hop").as_bool());
        CHECK(record.at("effective_sinr_db").is_null());
        CHECK(record.at("rx_power_dbm").is_null());
    }
}

WSIM_TEST(a_jammer_outside_the_logical_graph_still_jams) {
    // The jammer shares no Logical Link with a or b. Pruning interference down to the link graph
    // would make it disappear; the engine still adjudicates with it (ADR-0004).
    const PlanBuilder builder = PlanBuilder{}
                                    .duration(0.1)
                                    .node("a", 0.0)
                                    .node("b", 300.0)
                                    .link("ab", "a", "b")
                                    .flow("f", "a", "b", 50.0, 0.1);
    Run clean(builder);
    clean.engine->run_until(0.1);
    CHECK_EQ(metric(clean.engine->collect(), "total_e2e_packets_delivered"), 5);
    CHECK_EQ(clean.engine->interference_edge_count(), std::size_t{2});

    PlanBuilder jammed_plan = builder;
    Run jammed(jammed_plan.jammer("j", 600.0, 0.0, 1.0));
    jammed.engine->run_until(0.1);
    const Value result = jammed.engine->collect();
    // a <-> b, plus the jammer into each of them (a transmit-only radio has no receiver to disturb).
    CHECK_EQ(jammed.engine->interference_edge_count(), std::size_t{4});
    CHECK_EQ(jammed.engine->interference_evaluated_pairs(), std::size_t{4});
    CHECK(metric(result, "total_e2e_packets_delivered") < 5);
    CHECK(failures(result, "JAMMING_DOMINANT") > 0);
    for (const Value& record : result.at("packet_records").as_array()) {
        if (!record.at("delivered_hop").as_bool()) {
            CHECK(record.at("failure_reason").as_string() == "JAMMING_DOMINANT");
        }
    }

    // A jammer with a zero duty cycle never radiates: the run is the clean one.
    PlanBuilder silent_plan = builder;
    Run silent(silent_plan.jammer("j", 600.0, 0.0, 0.0));
    silent.engine->run_until(0.1);
    CHECK_EQ(json::canonical(silent.engine->collect().at("packet_records")),
             json::canonical(clean.engine->collect().at("packet_records")));
}

WSIM_TEST(a_fault_takes_its_node_out_of_service) {
    Run run(relay_line().fault("b-offline", "b"));
    run.engine->run_until(0.2);
    const Value result = run.engine->collect();
    CHECK_EQ(failures(result, "NO_ROUTE"), 10);
    CHECK(run.engine->snapshot("node:b").at("interface_state").at("b/rf0").at("failed").as_bool());
}

WSIM_TEST(an_immediate_knob_takes_effect_at_once) {
    Run run(relay_line());
    CHECK_EQ(run.engine->interference_edge_count(), std::size_t{6});
    const CommitResult raised = run.engine->apply_knob(
        commit(0.0, "global", "global.min_i_over_n_db", 100.0, "immediate_with_chunk_split"));
    CHECK(raised.applied);
    CHECK_EQ(run.engine->interference_edge_count(), std::size_t{0});
    const CommitResult lowered = run.engine->apply_knob(
        commit(0.0, "global", "global.min_i_over_n_db", -10.0, "immediate_with_chunk_split"));
    CHECK(lowered.applied);
    CHECK_EQ(run.engine->interference_edge_count(), std::size_t{6});
    CHECK_EQ(run.engine->applied_commits(), std::size_t{2});
}

WSIM_TEST(a_knob_waits_for_the_transmission_in_progress) {
    // next_tx_boundary: a radio in the middle of sending finishes that packet with the old value.
    Run run(relay_line());
    run.engine->run_until(0.002);  // radio a is on the air with its first packet (0 .. 4.096 ms)
    CHECK(run.engine->snapshot("iface:a:rf0").at("interface_state").at("a/rf0").at("transmitting").as_bool());
    const CommitResult result = run.engine->apply_knob(
        commit(0.002, "iface:a:rf0", "radio.tx_power_dbm", 5.0, "next_tx_boundary"));
    CHECK(!result.applied);
    CHECK_NEAR(result.effective_at_s, 0.004096, 1e-9);
    CHECK_NEAR(tx_power_of(run, "a"), 20.0, 1e-9);
    CHECK_EQ(run.engine->pending_commits(), std::size_t{1});

    run.engine->run_until(result.effective_at_s + 0.0001);
    CHECK_EQ(run.engine->pending_commits(), std::size_t{0});
    CHECK_NEAR(tx_power_of(run, "a"), 5.0, 1e-9);
    // Only that radio changed.
    CHECK_NEAR(tx_power_of(run, "b"), 20.0, 1e-9);
}

WSIM_TEST(a_frame_aligned_knob_waits_for_the_frame_boundary) {
    Run run(relay_line());
    const CommitResult asleep = run.engine->apply_knob(
        commit(0.0123, "node:b", "node.sleep", true, "next_frame_boundary"));
    CHECK(!asleep.applied);
    CHECK_NEAR(asleep.effective_at_s, 0.02, 1e-9);  // the next 10 ms frame boundary

    run.engine->run_until(0.0199);
    CHECK_EQ(run.engine->pending_commits(), std::size_t{1});
    run.engine->run_until(0.02);
    CHECK_EQ(run.engine->pending_commits(), std::size_t{0});
    CHECK(run.engine->snapshot("node:b").at("interface_state").at("b/rf0").at("sleeping").as_bool());
    // With b asleep its links are down: a no longer has a neighbour and later packets have no route.
    CHECK(run.engine->snapshot("node:a").at("active_neighbors").as_array().empty());
    run.engine->run_until(0.1);
    CHECK(failures(run.engine->collect(), "NO_ROUTE") > 0);

    // Waking the node restores its links and the packets queued while it slept are sent.
    const CommitResult awake =
        run.engine->apply_knob(commit(0.1, "node:b", "node.sleep", false, "next_frame_boundary"));
    CHECK(awake.applied);  // 0.1 s is itself a frame boundary
    CHECK(!run.engine->snapshot("node:a").at("active_neighbors").as_array().empty());
}

WSIM_TEST(a_retuned_radio_takes_its_links_out_of_service) {
    Run run(relay_line());
    run.engine->run_until(0.05);
    const CommitResult retuned = run.engine->apply_knob(commit(
        0.05, "iface:b:rf0", "radio.center_freq_hz", 5.8e9, "next_frame_boundary"));
    CHECK(retuned.applied);
    const std::int64_t delivered_before = metric(run.engine->collect(), "total_e2e_packets_delivered");
    run.engine->run_until(0.1);
    const Value result = run.engine->collect();
    CHECK_EQ(metric(result, "total_e2e_packets_delivered"), delivered_before);  // nothing gets through
    CHECK(failures(result, "NO_ROUTE") > 0);
}

WSIM_TEST(commits_that_break_the_manifest_are_refused) {
    Run run(relay_line());
    const auto refused = [&](KnobCommit bad) {
        CHECK_THROWS_CODE(run.engine->apply_knob(bad), kValidation);
    };
    refused(commit(0.0, "node:a", "radio.tx_power_dbm", 5.0, "next_tx_boundary"));  // interface-level knob
    refused(commit(0.0, "iface:a:rf0", "node.sleep", true, "next_frame_boundary"));  // node-level knob
    refused(commit(0.0, "iface:a:rf0", "radio.tx_power_dbm", 5.0, "next_frame_boundary"));  // wrong boundary
    refused(commit(0.0, "iface:a:rf0", "radio.tx_power_dbm", -5.0, "next_tx_boundary"));  // below the schema
    refused(commit(0.0, "iface:a:rf0", "radio.tx_power_dbm", "high", "next_tx_boundary"));
    refused(commit(0.0, "iface:a:rf0", "radio.no_such_knob", 1.0, "next_tx_boundary"));
    refused(commit(0.0, "iface:zz:rf0", "radio.tx_power_dbm", 5.0, "next_tx_boundary"));
    refused(commit(0.0, "node:nobody", "node.sleep", true, "next_frame_boundary"));
    refused(commit(-1.0, "node:a", "node.sleep", true, "next_frame_boundary"));
    KnobCommit anonymous = commit(0.0, "node:a", "node.sleep", true, "next_frame_boundary");
    anonymous.source_instance_id = "";
    refused(anonymous);
    CHECK_EQ(run.engine->pending_commits(), std::size_t{0});  // nothing was scheduled

    // The engine's state is guarded separately from its inputs.
    CHECK_THROWS_CODE(run.engine->run_until(-1.0), kState);
    run.engine->run_until(0.05);
    CHECK_THROWS_CODE(run.engine->run_until(0.01), kState);  // stepping backwards
    CHECK_THROWS_CODE(run.engine->snapshot("node:nobody"), kState);
    CHECK_THROWS_CODE(run.engine->snapshot("bogus"), kState);
    CHECK_THROWS_CODE(run.engine->snapshot("node:"), kState);
}

WSIM_TEST(snapshots_expose_the_state_a_policy_needs) {
    Run run(relay_line());
    run.engine->run_until(0.003);
    const Value sending = run.engine->snapshot("iface:a:rf0");
    CHECK_NEAR(sending.at("sim_time_s").as_number(), 0.003, 1e-12);
    CHECK(sending.at("interface_state").at("a/rf0").at("transmitting").as_bool());
    CHECK(sending.at("recent_sinr_db").is_null());  // nothing has been received yet
    CHECK_EQ(sending.at("node_metrics").size(), std::size_t{1});  // queue_depth only
    CHECK_EQ(run.engine->snapshot("node:b").at("active_neighbors"), Value::array_of({"a", "c"}));

    run.engine->run_until(0.012);  // b has received the first packet
    const Value received = run.engine->snapshot("iface:b:rf0");
    CHECK(received.at("recent_sinr_db").is_number());
    CHECK(received.at("node_metrics").find("sinr_db") != nullptr);
    CHECK(received.at("node_metrics").at("queue_depth").is_integer());

    const Value global = run.engine->snapshot("global");
    CHECK_EQ(global.at("interface_state").size(), std::size_t{3});
    CHECK(global.at("queue_depth").is_integer());
    CHECK(run.engine->snapshot("node:a").at("interface_state").size() == std::size_t{1});
}

WSIM_TEST(a_plan_edited_after_compilation_is_refused) {
    const PlanBuilder builder = relay_line();
    Value plan = builder.plan();
    plan["expanded_scenario"].set("duration_s", 0.3);
    CHECK_THROWS_CODE(BuiltScenario::build(plan, nullptr, ModelFactory()), kValidation);
    plan.set("build_plan_digest", build_plan_digest_of(plan));
    CHECK_NO_THROW(BuiltScenario::build(plan, nullptr, ModelFactory()));  // re-hashed, it is whole again
}

}  // namespace
