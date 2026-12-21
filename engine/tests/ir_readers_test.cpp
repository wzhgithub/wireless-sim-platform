// Materialized IR: column contracts, layout and content validation, and the typed readers.
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <string>
#include <string_view>
#include <tuple>
#include <utility>
#include <vector>

#include "errors.hpp"
#include "ir_fixtures.hpp"
#include "ir_readers.hpp"
#include "test_support.hpp"

namespace {

using namespace wsim_test;
using wsim::engine::AntennaGainGrid;
using wsim::engine::ChannelTraceTensor;
using wsim::engine::DiscreteEventStream;
using wsim::engine::IrColumnData;
using wsim::engine::IrColumnHeader;
using wsim::engine::IrKind;
using wsim::engine::IrLayoutIssue;
using wsim::engine::IrTable;
using wsim::engine::PerLookupTable;
using wsim::engine::check_ir_layout;
using wsim::engine::engine_error_code::kValidation;
using wsim::engine::ir_column_type_name;
using wsim::engine::ir_columns;
using wsim::engine::ir_kind_from_name;
using wsim::engine::ir_kind_name;
using wsim::engine::ir_order_keys;
using wsim::engine::validate_ir_content;
using Policy = PerLookupTable::OutOfRangePolicy;

// ---------------------------------------------------------------------------
// table builders
// ---------------------------------------------------------------------------

// ---------------------------------------------------------------------------
// contracts
// ---------------------------------------------------------------------------

WSIM_TEST(ir_contracts_declare_the_four_canonical_formats) {
    CHECK_EQ(ir_columns(IrKind::AntennaGainGrid).size(), std::size_t{3});
    CHECK_EQ(ir_columns(IrKind::ChannelTraceTensor).size(), std::size_t{14});
    CHECK_EQ(ir_columns(IrKind::PerLookupTable).size(), std::size_t{3});
    CHECK_EQ(ir_columns(IrKind::DiscreteEventStream).size(), std::size_t{5});
    CHECK_EQ(ir_kind_name(IrKind::ChannelTraceTensor), "channel_trace_tensor");
    CHECK(ir_kind_from_name("per_lookup_table") == IrKind::PerLookupTable);
    CHECK(!ir_kind_from_name("PerLookupTable").has_value());
    CHECK_EQ(ir_order_keys(IrKind::ChannelTraceTensor).size(), std::size_t{5});
    CHECK_EQ(ir_column_type_name(ir_columns(IrKind::ChannelTraceTensor)[9].type), "list<double>");
    CHECK_EQ(wsim::engine::kIrSchemaVersion, "1.0");
}

WSIM_TEST(ir_contracts_export_is_machine_readable) {
    const auto contracts = wsim::engine::export_ir_contracts();
    CHECK_EQ(contracts.at("format").as_string(), "wsim-engine-ir-contracts/1");
    CHECK_EQ(contracts.at("formats").size(), std::size_t{4});
    const auto& per = contracts.at("formats").at(2);
    CHECK_EQ(per.at("kind").as_string(), "per_lookup_table");
    CHECK_EQ(per.at("columns").at(2).at("name").as_string(), "per");
    CHECK_EQ(per.at("columns").at(2).at("unit").as_string(), "dimensionless");
    CHECK_EQ(per.at("columns").at(2).at("type").as_string(), "float64");
}

// ---------------------------------------------------------------------------
// layout and content validation
// ---------------------------------------------------------------------------

WSIM_TEST(layout_check_accepts_the_contract_with_or_without_units) {
    for (const IrKind kind : wsim::engine::kIrKinds) {
        CHECK(check_ir_layout(kind, headers_of(kind, true)).empty());
        CHECK(check_ir_layout(kind, headers_of(kind, false)).empty());  // units are optional
    }
}

WSIM_TEST(layout_check_reports_every_way_a_file_can_drift) {
    auto headers = headers_of(IrKind::AntennaGainGrid, true);
    headers.erase(headers.begin() + 1);  // phi_deg missing
    headers.push_back({"gain_linear", wsim::engine::IrColumnType::Float64, ""});
    headers[0].unit = "rad";  // declared with the wrong unit
    headers[1].type = wsim::engine::IrColumnType::String;  // gain_db mistyped
    const auto issues = check_ir_layout(IrKind::AntennaGainGrid, headers);
    std::size_t reasons[4] = {};
    for (const IrLayoutIssue& issue : issues) {
        reasons[static_cast<std::size_t>(issue.reason)] += 1;
    }
    CHECK_EQ(reasons[static_cast<std::size_t>(IrLayoutIssue::Reason::MissingColumn)], std::size_t{1});
    CHECK_EQ(reasons[static_cast<std::size_t>(IrLayoutIssue::Reason::UnknownColumn)], std::size_t{1});
    CHECK_EQ(reasons[static_cast<std::size_t>(IrLayoutIssue::Reason::TypeMismatch)], std::size_t{1});
    CHECK_EQ(reasons[static_cast<std::size_t>(IrLayoutIssue::Reason::UnitMismatch)], std::size_t{1});
    CHECK_EQ(issues.size(), std::size_t{4});
    bool readably_reported = false;
    for (const IrLayoutIssue& issue : issues) {
        readably_reported = readably_reported ||
                            issue.message() == "unit mismatch for column 'theta_deg': expected 'deg', found 'rad'";
    }
    CHECK(readably_reported);
}

WSIM_TEST(antenna_grid_interpolates_clamps_and_wraps) {
    const auto gain = [](double theta, double phi) { return theta + phi / 1000.0; };

    const AntennaGainGrid grid(antenna_grid({0.0, 90.0, 180.0}, {0.0, 180.0, 360.0}, gain));
    CHECK_EQ(grid.theta_count(), std::size_t{3});
    CHECK_EQ(grid.phi_count(), std::size_t{3});
    CHECK_NEAR(grid.gain_db(90.0, 180.0), 90.18, 1e-9);   // a grid cell
    CHECK_NEAR(grid.gain_db(45.0, 90.0), 45.09, 1e-9);    // bilinear midpoint
    CHECK_NEAR(grid.gain_db(-30.0, 0.0), 0.0, 1e-9);      // theta clamped to the grid
    CHECK_NEAR(grid.gain_db(250.0, 180.0), 180.18, 1e-9);
    // phi spans the full circle (0 .. 360), so lookups wrap around.
    CHECK_NEAR(grid.gain_db(90.0, 270.0), 90.27, 1e-9);
    CHECK_NEAR(grid.gain_db(90.0, 90.0 + 360.0), 90.09, 1e-9);

    const AntennaGainGrid sector(antenna_grid({0.0, 180.0}, {0.0, 90.0}, gain));
    CHECK_NEAR(sector.gain_db(90.0, 180.0), 90.09, 1e-9);  // phi clamped to the last column
}

WSIM_TEST(antenna_grid_rejects_tables_that_break_the_format) {
    const auto gain = [](double, double) { return 1.0; };
    CHECK_NO_THROW(AntennaGainGrid(antenna_grid({0.0, 90.0, 180.0}, {0.0}, gain)));  // a valid 3x1 grid
    // A missing cell: two theta values but the second only at one phi.
    Fixture incomplete(IrKind::AntennaGainGrid);
    set(incomplete.col("theta_deg"), 0.0);
    set(incomplete.col("phi_deg"), 0.0);
    set(incomplete.col("gain_db"), 1.0);
    set(incomplete.col("theta_deg"), 90.0);
    set(incomplete.col("phi_deg"), 90.0);
    set(incomplete.col("gain_db"), 2.0);
    CHECK_THROWS_CODE(AntennaGainGrid(std::move(incomplete.table)), kValidation);

    Fixture out_of_range(IrKind::AntennaGainGrid);
    set(out_of_range.col("theta_deg"), 0.0);
    set(out_of_range.col("phi_deg"), 400.0);
    set(out_of_range.col("gain_db"), 1.0);
    CHECK_THROWS_CODE(AntennaGainGrid(std::move(out_of_range.table)), kValidation);

    Fixture duplicate(IrKind::AntennaGainGrid);
    for (int index = 0; index < 2; ++index) {
        set(duplicate.col("theta_deg"), 0.0);
        set(duplicate.col("phi_deg"), 0.0);
        set(duplicate.col("gain_db"), 1.0);
    }
    CHECK_THROWS_CODE(AntennaGainGrid(std::move(duplicate.table)), kValidation);

    CHECK_THROWS_CODE(AntennaGainGrid(Fixture(IrKind::AntennaGainGrid).table), kValidation);  // empty
    Fixture null_gain(IrKind::AntennaGainGrid);
    set(null_gain.col("theta_deg"), 0.0);
    set(null_gain.col("phi_deg"), 0.0);
    set_null(null_gain.col("gain_db"));
    CHECK_THROWS_CODE(AntennaGainGrid(std::move(null_gain.table)), kValidation);
    // A table of another kind is refused before anything is read.
    CHECK_THROWS_CODE(AntennaGainGrid(Fixture(IrKind::PerLookupTable).table), kValidation);
}

WSIM_TEST(per_table_interpolates_and_honours_the_out_of_range_policy) {
    const auto per = [](std::int32_t mcs, double snr) {
        return mcs == 0 ? (10.0 - snr) / 20.0 : (16.0 - snr) / 26.0;
    };
    const PerLookupTable table(per_table({0, 1}, {-10.0, 0.0, 10.0}, per));
    CHECK_NEAR(table.per(0, 0.0, Policy::FailFast), 0.5, 1e-12);
    CHECK_NEAR(table.per(0, -5.0, Policy::FailFast), 0.75, 1e-12);  // halfway between -10 and 0
    CHECK_NEAR(table.per(1, 10.0, Policy::FailFast), 6.0 / 26.0, 1e-12);
    CHECK_THROWS_CODE(table.per(0, -10.1, Policy::FailFast), kValidation);
    CHECK_THROWS_CODE(table.per(0, 10.1, Policy::FailFast), kValidation);
    CHECK_NEAR(table.per(0, -50.0, Policy::ClampUnscaled), 1.0, 1e-12);  // clamped to the edge
    // A missing MCS row is never substituted, whatever the policy.
    CHECK_THROWS_CODE(table.per(2, 0.0, Policy::ClampUnscaled), kValidation);
    CHECK(table.mcs_values() == std::vector<std::int32_t>({0, 1}));
    CHECK_NEAR(table.snr_range().first, -10.0, 1e-12);
}

WSIM_TEST(per_table_rejects_tables_that_break_the_format) {
    const auto per = [](std::int32_t, double) { return 0.5; };
    const auto impossible = [](std::int32_t, double) { return 1.5; };
    CHECK_THROWS_CODE(PerLookupTable(per_table({0}, {-10.0, 0.0}, impossible)), kValidation);
    CHECK_THROWS_CODE(PerLookupTable(per_table({-1}, {0.0}, per)), kValidation);
    CHECK_NO_THROW(PerLookupTable(per_table({0, 1}, {0.0, 10.0}, per)));  // a complete 2x2 grid
    // Incomplete: each MCS at only one SNR point.
    Fixture incomplete(IrKind::PerLookupTable);
    set(incomplete.col("mcs"), 0);
    set(incomplete.col("snr_db"), 0.0);
    set(incomplete.col("per"), 0.5);
    set(incomplete.col("mcs"), 1);
    set(incomplete.col("snr_db"), 10.0);
    set(incomplete.col("per"), 0.5);
    CHECK_THROWS_CODE(PerLookupTable(std::move(incomplete.table)), kValidation);
}

WSIM_TEST(channel_trace_holds_the_last_sample_of_a_link) {
    const ChannelTraceTensor tensor(channel_trace({
        {"a", "rf0", "b", "rf0", 1.0, 80.0, 12.0, std::nullopt, std::nullopt, "measured"},
        {"a", "rf0", "b", "rf0", 3.0, std::nullopt, std::nullopt, std::nullopt, std::nullopt, "unavailable"},
        {"c", "rf0", "b", "rf0", 2.0, 90.0, std::nullopt, std::nullopt, std::nullopt, "model"},
    }));
    const ChannelTraceTensor::LinkKey ab = {"a", "rf0", "b", "rf0"};
    CHECK(!tensor.sample(ab, 0.5).has_value());  // before the first sample
    const auto held = tensor.sample(ab, 2.5);
    CHECK(held && held->path_loss_db == 80.0 && held->sinr_db == 12.0 && held->sim_time_s == 1.0);
    const auto gap = tensor.sample(ab, 3.0);
    CHECK(gap && !gap->path_loss_db.has_value() && gap->sample_source == "unavailable");
    CHECK_EQ(tensor.links().size(), std::size_t{2});
}

WSIM_TEST(channel_trace_rejects_tables_that_break_the_format) {
    const TraceRow valid("a", "rf0", "b", "rf0", 1.0, 80.0);
    CHECK_THROWS_CODE(ChannelTraceTensor(channel_trace({{"", "rf0", "b", "rf0", 1.0, 80.0}})), kValidation);
    CHECK_THROWS_CODE(ChannelTraceTensor(channel_trace({{"a", "rf0", "b", "rf0", 1.0, 80.0, std::nullopt, std::nullopt, std::nullopt, "guessed"}})), kValidation);
    CHECK_THROWS_CODE(ChannelTraceTensor(channel_trace({valid, valid})), kValidation);  // duplicate sample
    // A sample marked unavailable must not carry a measurement.
    CHECK_THROWS_CODE(ChannelTraceTensor(channel_trace({{"a", "rf0", "b", "rf0", 1.0, 80.0, std::nullopt, std::nullopt, std::nullopt, "unavailable"}})), kValidation);
    // An available sample needs at least one measurement.
    CHECK_THROWS_CODE(ChannelTraceTensor(channel_trace({{"a", "rf0", "b", "rf0", 1.0}})), kValidation);
    CHECK_THROWS_CODE(ChannelTraceTensor(channel_trace({{"a", "rf0", "b", "rf0", -1.0, 80.0}})), kValidation);
    CHECK_THROWS_CODE(ChannelTraceTensor(channel_trace({})), kValidation);  // must not be empty
    // The PSD columns are all-or-nothing per row.
    Fixture half_psd(IrKind::ChannelTraceTensor);
    set(half_psd.col("src_node_id"), "a");
    set(half_psd.col("src_interface_id"), "rf0");
    set(half_psd.col("dst_node_id"), "b");
    set(half_psd.col("dst_interface_id"), "rf0");
    set(half_psd.col("sim_time_s"), 1.0);
    for (const std::string_view name : {"path_loss_db", "sinr_db", "ref_signal_power_dbm", "noise_plus_interference_dbm"}) {
        set_null(half_psd.col(name));
    }
    set(half_psd.col("ref_signal_psd_dbm_per_hz"), std::vector<double>({1.0, 2.0}));
    for (const std::string_view name : {"noise_plus_interference_psd_dbm_per_hz", "psd_freq_centers_hz", "psd_bin_bandwidth_hz"}) {
        set_null(half_psd.col(name));
    }
    set(half_psd.col("sample_source"), "measured");
    CHECK_THROWS_CODE(ChannelTraceTensor(std::move(half_psd.table)), kValidation);
}

WSIM_TEST(event_stream_is_canonically_ordered_and_windows_are_half_open) {
    const DiscreteEventStream stream(event_stream({
        {"e2", "tx", 1.0, "node:a", R"({"bytes": 100})"},
        {"e1", "tx", 1.0, "iface:b:rf0", R"({"bytes": 100})"},
        {"e3", "fault", 2.0, "global", "{}"},
        {"e0", "tx", 0.5, "node:a", "{}"},
    }));
    CHECK_EQ(stream.events().size(), std::size_t{4});
    CHECK_EQ(stream.events()[0].event_id, "e0");  // (sim_time_s, event_id) order
    CHECK_EQ(stream.events()[1].event_id, "e1");
    CHECK_EQ(stream.events()[2].event_id, "e2");
    CHECK_EQ(stream.events()[1].payload.at("bytes").as_integer(), 100);
    CHECK_EQ(stream.events().back().payload.size(), std::size_t{0});
    CHECK_EQ(stream.events_in(1.0, 2.0).size(), std::size_t{2});
    CHECK_EQ(stream.events_in(2.0, 3.0).size(), std::size_t{1});
    CHECK_EQ(stream.events_in(2.0, 2.0).size(), std::size_t{0});
    // An empty stream is a valid stream.
    CHECK_EQ(DiscreteEventStream(event_stream({})).events().size(), std::size_t{0});
}

WSIM_TEST(event_stream_rejects_tables_that_break_the_format) {
    CHECK_THROWS_CODE(DiscreteEventStream(event_stream({{"e1", "tx", 1.0, "node:a:extra", "{}"}})), kValidation);
    CHECK_THROWS_CODE(DiscreteEventStream(event_stream({{"e1", "tx", 1.0, "node:", "{}"}})), kValidation);
    CHECK_THROWS_CODE(DiscreteEventStream(event_stream({{"e1", "tx", 1.0, "node:a", "[1]"}})), kValidation);
    CHECK_THROWS_CODE(DiscreteEventStream(event_stream({{"e1", "tx", 1.0, "node:a", "{"}})), kValidation);
    CHECK_THROWS_CODE(DiscreteEventStream(event_stream({{"e1", "tx", 1.0, "node:a", "{}"}, {"e1", "tx", 2.0, "node:a", "{}"}})), kValidation);
    CHECK_THROWS_CODE(DiscreteEventStream(event_stream({{"e1", "", 1.0, "node:a", "{}"}})), kValidation);
    CHECK_THROWS_CODE(DiscreteEventStream(event_stream({{"e1", "tx", -1.0, "node:a", "{}"}})), kValidation);
    CHECK_NO_THROW(DiscreteEventStream(event_stream({{"e1", "tx", 1.0, "node:a", "{}"}})));
}

WSIM_TEST(content_validation_names_the_broken_column) {
    Fixture table(IrKind::PerLookupTable);
    set(table.col("mcs"), 0);
    set(table.col("snr_db"), 0.0);
    set(table.col("per"), std::nan(""));
    const auto violation = validate_ir_content(table.table);
    CHECK(violation && violation->find("column per must contain only finite values") != std::string::npos);
}

}  // namespace
