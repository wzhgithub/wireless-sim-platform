#include "ir_readers.hpp"

#include <algorithm>
#include <cmath>
#include <set>
#include <utility>

#include "errors.hpp"
#include "target_ids.hpp"

namespace wsim::engine {

namespace {

constexpr std::array<std::string_view, 4> kKindNames{
    "antenna_gain_grid", "channel_trace_tensor", "per_lookup_table", "discrete_event_stream"};
constexpr std::array<std::string_view, 4> kTypeNames{"string", "float64", "int32", "list<double>"};

constexpr std::array<std::string_view, 2> kAntennaOrderKeys{"theta_deg", "phi_deg"};
constexpr std::array<std::string_view, 5> kChannelOrderKeys{
    "src_node_id", "src_interface_id", "dst_node_id", "dst_interface_id", "sim_time_s"};
constexpr std::array<std::string_view, 2> kPerOrderKeys{"mcs", "snr_db"};
constexpr std::array<std::string_view, 2> kEventOrderKeys{"sim_time_s", "event_id"};

constexpr std::array<std::string_view, 4> kChannelScalarMeasurements{
    "path_loss_db", "sinr_db", "ref_signal_power_dbm", "noise_plus_interference_dbm"};
constexpr std::array<std::string_view, 4> kChannelPsdColumns{
    "ref_signal_psd_dbm_per_hz", "noise_plus_interference_psd_dbm_per_hz", "psd_freq_centers_hz",
    "psd_bin_bandwidth_hz"};
/// Sample sources that mark a sample as carrying no measurement of its own.
constexpr std::array<std::string_view, 2> kAbsentSampleSources{"fallback_model", "unavailable"};
constexpr std::array<std::string_view, 5> kSampleSources{"fallback_model", "hold_last", "measured",
                                                          "model", "unavailable"};

std::size_t kind_index(IrKind kind) noexcept { return static_cast<std::size_t>(kind); }

/// The value of a Float64 or Int32 column as a double.
double number_in(const IrColumnData& column, std::size_t row) {
    return column.type == IrColumnType::Int32 ? static_cast<double>(column.i32(row))
                                              : column.f64(row);
}

using Violation = std::optional<std::string>;

bool any_null(const IrColumnData& column) {
    return std::any_of(column.present.begin(), column.present.end(),
                       [](std::uint8_t flag) { return flag == 0; });
}

/// Every non-null value of the column is finite (nulls are allowed; nullability is checked
/// separately against the contract).
Violation require_finite(const IrTable& table, std::string_view name) {
    const IrColumnData& column = table.column(name);
    for (std::size_t row = 0; row < column.rows(); ++row) {
        if (!column.is_null(row) && !std::isfinite(column.f64(row))) {
            return "column " + std::string(name) + " must contain only finite values";
        }
    }
    return std::nullopt;
}

Violation require_non_empty(const IrTable& table, std::string_view name, std::string_view what) {
    const IrColumnData& column = table.column(name);
    for (std::size_t row = 0; row < table.row_count(); ++row) {
        if (column.str(row).empty()) {
            return "column " + std::string(name) + " must not be empty: " + std::string(what);
        }
    }
    return std::nullopt;
}

/// Require unique `(first, second)` cells covering every combination of both axes.
Violation check_rectangular_grid(const IrTable& table, std::string_view first,
                                 std::string_view second) {
    const IrColumnData& first_column = table.column(first);
    const IrColumnData& second_column = table.column(second);
    std::vector<std::pair<double, double>> cells;
    cells.reserve(table.row_count());
    for (std::size_t row = 0; row < table.row_count(); ++row) {
        cells.emplace_back(number_in(first_column, row), number_in(second_column, row));
    }
    std::sort(cells.begin(), cells.end());
    if (std::adjacent_find(cells.begin(), cells.end()) != cells.end()) {
        return "duplicate (" + std::string(first) + ", " + std::string(second) +
               ") cells: every grid cell must appear exactly once";
    }
    const auto first_unique =
        static_cast<std::size_t>(std::unique(cells.begin(), cells.end(),
                                             [](const auto& left, const auto& right) {
                                                 return left.first == right.first;
                                             }) -
                                 cells.begin());
    std::vector<double> second_values;
    second_values.reserve(cells.size());
    for (const auto& [first_value, second_value] : cells) {
        second_values.push_back(second_value);
    }
    std::sort(second_values.begin(), second_values.end());
    const auto second_unique =
        static_cast<std::size_t>(std::unique(second_values.begin(), second_values.end()) -
                                 second_values.begin());
    if (cells.size() != first_unique * second_unique) {
        return "the table is not a complete rectangular grid: " + std::to_string(cells.size()) +
               " rows for " + std::to_string(first_unique) + " x " + std::to_string(second_unique) +
               " = " + std::to_string(first_unique * second_unique) + " (" + std::string(first) +
               ", " + std::string(second) + ") cells";
    }
    return std::nullopt;
}

Violation validate_antenna_gain_grid(const IrTable& table) {
    for (const std::string_view name : {"theta_deg", "phi_deg", "gain_db"}) {
        if (auto violation = require_finite(table, name)) {
            return violation;
        }
    }
    const IrColumnData& theta = table.column("theta_deg");
    const IrColumnData& phi = table.column("phi_deg");
    double theta_lowest = theta.f64(0);
    double theta_highest = theta_lowest;
    double phi_lowest = phi.f64(0);
    double phi_highest = phi_lowest;
    for (std::size_t row = 1; row < table.row_count(); ++row) {
        theta_lowest = std::min(theta_lowest, theta.f64(row));
        theta_highest = std::max(theta_highest, theta.f64(row));
        phi_lowest = std::min(phi_lowest, phi.f64(row));
        phi_highest = std::max(phi_highest, phi.f64(row));
    }
    if (theta_lowest < 0.0 || theta_highest > 180.0) {
        return "column theta_deg must lie in [0, 180] degrees, found [" +
               json::format_double(theta_lowest) + ", " + json::format_double(theta_highest) + "]";
    }
    if (phi_lowest < 0.0 || phi_highest > 360.0) {
        return "column phi_deg must lie in [0, 360] degrees, found [" + json::format_double(phi_lowest) +
               ", " + json::format_double(phi_highest) + "]";
    }
    return check_rectangular_grid(table, "theta_deg", "phi_deg");
}

Violation validate_per_lookup_table(const IrTable& table) {
    const IrColumnData& mcs = table.column("mcs");
    double lowest_mcs = 0.0;
    for (std::size_t row = 0; row < table.row_count(); ++row) {
        lowest_mcs = row == 0 ? static_cast<double>(mcs.i32(row))
                              : std::min(lowest_mcs, static_cast<double>(mcs.i32(row)));
    }
    if (lowest_mcs < 0.0) {
        return "column mcs must be >= 0";
    }
    if (auto violation = require_finite(table, "snr_db")) {
        return violation;
    }
    if (auto violation = require_finite(table, "per")) {
        return violation;
    }
    const IrColumnData& per = table.column("per");
    double lowest = per.f64(0);
    double highest = lowest;
    for (std::size_t row = 1; row < table.row_count(); ++row) {
        lowest = std::min(lowest, per.f64(row));
        highest = std::max(highest, per.f64(row));
    }
    if (lowest < 0.0 || highest > 1.0) {
        return "column per is a probability and must lie in [0, 1], found [" +
               json::format_double(lowest) + ", " + json::format_double(highest) + "]";
    }
    return check_rectangular_grid(table, "mcs", "snr_db");
}

bool is_sample_source(const std::string& source) {
    return std::find(kSampleSources.begin(), kSampleSources.end(), source) != kSampleSources.end();
}

bool is_absent_source(const std::string& source) {
    return std::find(kAbsentSampleSources.begin(), kAbsentSampleSources.end(), source) !=
           kAbsentSampleSources.end();
}

Violation validate_channel_trace_tensor(const IrTable& table) {
    for (const std::string_view name : {"src_node_id", "dst_node_id"}) {
        if (auto violation = require_non_empty(table, name, "a trace sample needs both endpoints")) {
            return violation;
        }
    }
    if (auto violation = require_finite(table, "sim_time_s")) {
        return violation;
    }
    const IrColumnData& times = table.column("sim_time_s");
    const IrColumnData& sources = table.column("sample_source");
    const IrColumnData& src_node = table.column("src_node_id");
    const IrColumnData& src_iface = table.column("src_interface_id");
    const IrColumnData& dst_node = table.column("dst_node_id");
    const IrColumnData& dst_iface = table.column("dst_interface_id");
    std::set<std::tuple<std::string, std::string, std::string, std::string, double>> samples;
    for (std::size_t row = 0; row < table.row_count(); ++row) {
        if (times.f64(row) < 0.0) {
            return "column sim_time_s must be >= 0";
        }
        if (!is_sample_source(sources.str(row))) {
            return "column sample_source must be one of: fallback_model, hold_last, measured, "
                   "model, unavailable";
        }
        if (!samples
                 .emplace(src_node.str(row), src_iface.str(row), dst_node.str(row),
                          dst_iface.str(row), times.f64(row))
                 .second) {
            return "duplicate link samples: (src, dst, sim_time_s) must be unique";
        }
    }

    for (const std::string_view name : kChannelScalarMeasurements) {
        if (auto violation = require_finite(table, name)) {
            return violation;
        }
    }
    const auto present = [&](std::string_view name, std::size_t row) {
        return !table.column(name).is_null(row);
    };
    for (std::size_t row = 0; row < table.row_count(); ++row) {
        bool measured = false;
        for (const std::string_view name : kChannelScalarMeasurements) {
            measured = measured || present(name, row);
        }
        for (const std::string_view name : kChannelPsdColumns) {
            measured = measured || present(name, row);
        }
        const std::string& source = sources.str(row);
        if (is_absent_source(source) && measured) {
            return "rows with sample_source='" + source + "' must not carry measurements";
        }
        if (!is_absent_source(source) && !measured) {
            return "every available sample needs at least one measurement, but some rows are "
                   "available without any measurement";
        }
    }

    // The PSD columns are all null or all present in a row; psd_freq_centers_hz sets the bin count.
    const IrColumnData& axis = table.column("psd_freq_centers_hz");
    for (std::size_t row = 0; row < table.row_count(); ++row) {
        const bool has_psd = present("psd_freq_centers_hz", row);
        for (const std::string_view name : kChannelPsdColumns) {
            if (present(name, row) != has_psd) {
                return "the PSD columns must be either all null or all present in a row";
            }
        }
        if (!has_psd) {
            continue;
        }
        const std::span<const double> centers = axis.f64_list(row);
        if (centers.empty()) {
            return "PSD column psd_freq_centers_hz must hold at least one frequency bin";
        }
        for (const std::string_view name : kChannelPsdColumns) {
            const std::span<const double> values = table.column(name).f64_list(row);
            if (values.size() != centers.size()) {
                return "PSD column " + std::string(name) +
                       " must hold exactly one value per frequency bin, like psd_freq_centers_hz";
            }
            for (const double value : values) {
                if (!std::isfinite(value)) {
                    return "PSD column " + std::string(name) + " must contain only finite values";
                }
            }
        }
        for (const double bandwidth : table.column("psd_bin_bandwidth_hz").f64_list(row)) {
            if (!(bandwidth > 0.0)) {
                return "PSD column psd_bin_bandwidth_hz must be > 0 Hz in every bin";
            }
        }
        if (centers.front() <= 0.0) {
            return "PSD column psd_freq_centers_hz must be > 0 Hz and strictly increasing";
        }
        for (std::size_t bin = 1; bin < centers.size(); ++bin) {
            if (!(centers[bin] > centers[bin - 1])) {
                return "PSD column psd_freq_centers_hz must be > 0 Hz and strictly increasing";
            }
        }
    }
    return std::nullopt;
}

Violation validate_discrete_event_stream(const IrTable& table) {
    for (const std::string_view name : {"event_id", "event_kind"}) {
        if (auto violation = require_non_empty(table, name, "an event needs an id and a kind")) {
            return violation;
        }
    }
    if (auto violation = require_finite(table, "sim_time_s")) {
        return violation;
    }
    const IrColumnData& ids = table.column("event_id");
    const IrColumnData& times = table.column("sim_time_s");
    const IrColumnData& targets = table.column("target_id");
    const IrColumnData& payloads = table.column("payload_json");
    std::set<std::string> unique_ids;
    for (std::size_t row = 0; row < table.row_count(); ++row) {
        if (!unique_ids.insert(ids.str(row)).second) {
            return "duplicate event_id values";
        }
        if (times.f64(row) < 0.0) {
            return "column sim_time_s must be >= 0";
        }
        if (!is_canonical_target_id(targets.str(row))) {
            return "target_id '" + targets.str(row) +
                   "' is not a canonical target id (node:<id>, iface:<node>:<iface>, "
                   "subnet:<id>, or global)";
        }
        try {
            const json::Value payload = json::Value::parse(payloads.str(row));
            if (!payload.is_object()) {
                return "payload_json must encode a JSON object";
            }
        } catch (const json::ParseError& error) {
            return "payload_json is not valid JSON: " + std::string(error.what());
        }
    }
    return std::nullopt;
}

}  // namespace

// ---------------------------------------------------------------------------
// names and contracts
// ---------------------------------------------------------------------------

std::string_view ir_kind_name(IrKind kind) noexcept { return kKindNames[kind_index(kind)]; }

std::optional<IrKind> ir_kind_from_name(std::string_view name) noexcept {
    for (const IrKind kind : kIrKinds) {
        if (ir_kind_name(kind) == name) {
            return kind;
        }
    }
    return std::nullopt;
}

std::string_view ir_column_type_name(IrColumnType type) noexcept {
    return kTypeNames[static_cast<std::size_t>(type)];
}

std::span<const std::string_view> ir_order_keys(IrKind kind) noexcept {
    switch (kind) {
        case IrKind::AntennaGainGrid:
            return kAntennaOrderKeys;
        case IrKind::ChannelTraceTensor:
            return kChannelOrderKeys;
        case IrKind::PerLookupTable:
            return kPerOrderKeys;
        case IrKind::DiscreteEventStream:
            return kEventOrderKeys;
    }
    return {};
}

std::span<const IrColumn> ir_columns(IrKind kind) noexcept {
    switch (kind) {
        case IrKind::AntennaGainGrid:
            return kAntennaGainGridColumns;
        case IrKind::ChannelTraceTensor:
            return kChannelTraceTensorColumns;
        case IrKind::PerLookupTable:
            return kPerLookupTableColumns;
        case IrKind::DiscreteEventStream:
            return kDiscreteEventStreamColumns;
    }
    return {};
}

json::Value export_ir_contracts() {
    json::Value formats = json::Value::array();
    for (const IrKind kind : kIrKinds) {
        json::Value columns = json::Value::array();
        for (const IrColumn& column : ir_columns(kind)) {
            columns.push_back(json::Value::object_of({
                {"name", column.name},
                {"type", ir_column_type_name(column.type)},
                {"nullable", column.nullable},
                {"unit", column.unit},
            }));
        }
        json::Value order_keys = json::Value::array();
        for (const std::string_view key : ir_order_keys(kind)) {
            order_keys.push_back(key);
        }
        formats.push_back(json::Value::object_of({
            {"kind", ir_kind_name(kind)},
            {"ir_schema_version", kIrSchemaVersion},
            {"order_keys", std::move(order_keys)},
            {"columns", std::move(columns)},
        }));
    }
    return json::Value::object_of({
        {"format", "wsim-engine-ir-contracts/1"},
        {"ir_format_id", kIrFormatId},
        {"formats", std::move(formats)},
    });
}

// ---------------------------------------------------------------------------
// decoded tables
// ---------------------------------------------------------------------------

std::size_t IrColumnData::rows() const noexcept {
    switch (type) {
        case IrColumnType::String:
            return strings.size();
        case IrColumnType::Float64:
            return float64.size();
        case IrColumnType::Int32:
            return int32.size();
        case IrColumnType::Float64List:
            return list_offsets.empty() ? 0 : list_offsets.size() - 1;
    }
    return 0;
}

const IrColumnData& IrTable::column(std::string_view name) const {
    const std::span<const IrColumn> contract = ir_columns(kind);
    for (std::size_t index = 0; index < contract.size() && index < columns.size(); ++index) {
        if (contract[index].name == name) {
            return columns[index];
        }
    }
    throw std::out_of_range("IR of kind " + std::string(ir_kind_name(kind)) + " has no column '" +
                            std::string(name) + "'");
}

// ---------------------------------------------------------------------------
// validation
// ---------------------------------------------------------------------------

std::string_view IrLayoutIssue::reason_name(Reason reason) noexcept {
    switch (reason) {
        case Reason::MissingColumn:
            return "missing_column";
        case Reason::UnknownColumn:
            return "unknown_column";
        case Reason::TypeMismatch:
            return "type_mismatch";
        case Reason::UnitMismatch:
            return "unit_mismatch";
    }
    return "unknown";
}

json::Value IrLayoutIssue::to_json() const {
    return json::Value::object_of({
        {"reason", reason_name(reason)},
        {"column", column},
        {"expected", expected},
        {"found", found},
    });
}

std::string IrLayoutIssue::message() const {
    switch (reason) {
        case Reason::MissingColumn:
            return "missing required column '" + column + "'";
        case Reason::UnknownColumn:
            return "unknown column '" + column + "' is not part of the canonical format";
        case Reason::TypeMismatch:
            return "column '" + column + "' must have Arrow type " + expected + ", found " + found;
        case Reason::UnitMismatch:
            return "unit mismatch for column '" + column + "': expected '" + expected +
                   "', found '" + found + "'";
    }
    return "column '" + column + "' breaks the format";
}

std::vector<IrLayoutIssue> check_ir_layout(IrKind kind, std::span<const IrColumnHeader> actual) {
    std::vector<IrLayoutIssue> issues;
    const std::span<const IrColumn> contract = ir_columns(kind);
    for (const IrColumnHeader& column : actual) {
        const auto found =
            std::find_if(contract.begin(), contract.end(), [&](const IrColumn& candidate) {
                return candidate.name == column.name;
            });
        if (found == contract.end()) {
            issues.push_back({IrLayoutIssue::Reason::UnknownColumn, column.name, "", ""});
            continue;
        }
        const IrColumn& expected = *found;
        if (expected.type != column.type) {
            issues.push_back({IrLayoutIssue::Reason::TypeMismatch, column.name,
                              std::string(ir_column_type_name(expected.type)),
                              std::string(ir_column_type_name(column.type))});
        }
        // A file may leave a unit undeclared, but never declare a wrong one.
        if (!column.unit.empty() && column.unit != expected.unit) {
            issues.push_back({IrLayoutIssue::Reason::UnitMismatch, column.name,
                              std::string(expected.unit), column.unit});
        }
    }
    for (const IrColumn& column : contract) {
        const bool present = std::any_of(actual.begin(), actual.end(), [&](const IrColumnHeader& header) {
            return header.name == column.name;
        });
        if (!present) {
            issues.push_back({IrLayoutIssue::Reason::MissingColumn, std::string(column.name), "", ""});
        }
    }
    return issues;
}

std::optional<std::string> validate_ir_content(const IrTable& table) {
    const std::span<const IrColumn> contract = ir_columns(table.kind);
    if (table.columns.size() != contract.size()) {
        return "a " + std::string(ir_kind_name(table.kind)) + " IR has " +
               std::to_string(contract.size()) + " columns, found " +
               std::to_string(table.columns.size());
    }
    for (std::size_t index = 0; index < contract.size(); ++index) {
        const IrColumn& expected = contract[index];
        const IrColumnData& column = table.columns[index];
        if (column.type != expected.type) {
            return "column " + std::string(expected.name) + " must have Arrow type " +
                   std::string(ir_column_type_name(expected.type)) + ", found " +
                   std::string(ir_column_type_name(column.type));
        }
        if (!expected.nullable && any_null(column)) {
            return "column " + std::string(expected.name) + " must not contain nulls";
        }
        if (index > 0 && column.rows() != table.columns.front().rows()) {
            return "column " + std::string(expected.name) + " has " + std::to_string(column.rows()) +
                   " rows, the table has " + std::to_string(table.row_count());
        }
    }
    if (table.row_count() == 0 && table.kind != IrKind::DiscreteEventStream) {
        return "a " + std::string(ir_kind_name(table.kind)) + " IR must not be empty";
    }
    switch (table.kind) {
        case IrKind::AntennaGainGrid:
            return validate_antenna_gain_grid(table);
        case IrKind::ChannelTraceTensor:
            return validate_channel_trace_tensor(table);
        case IrKind::PerLookupTable:
            return validate_per_lookup_table(table);
        case IrKind::DiscreteEventStream:
            return validate_discrete_event_stream(table);
    }
    return std::string("unknown IR kind");
}

}  // namespace wsim::engine
