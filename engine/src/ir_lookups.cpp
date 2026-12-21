// The four typed Materialized IR readers: validated tables turned into lookups.
#include <algorithm>
#include <cmath>
#include <tuple>
#include <utility>

#include "errors.hpp"
#include "ir_readers.hpp"
#include "target_ids.hpp"

namespace wsim::engine {

namespace {

/// Reject a table that breaks its format's contract.
[[noreturn]] void invalid_table(IrKind kind, const std::string& violation) {
    throw EngineError(engine_error_code::kValidation,
                      "invalid " + std::string(ir_kind_name(kind)) + " IR: " + violation,
                      json::Value::object_of({{"ir_kind", ir_kind_name(kind)}}));
}

/// Require `table` to be a valid IR of `kind`.
void require_valid(const IrTable& table, IrKind kind) {
    if (table.kind != kind) {
        throw EngineError(engine_error_code::kValidation,
                          "expected a " + std::string(ir_kind_name(kind)) + " IR, found " +
                              std::string(ir_kind_name(table.kind)),
                          json::Value::object_of(
                              {{"expected_kind", ir_kind_name(kind)},
                               {"found_kind", ir_kind_name(table.kind)}}));
    }
    if (const auto violation = validate_ir_content(table)) {
        invalid_table(kind, *violation);
    }
}

/// Two neighbouring knots of an axis and the weight of the value towards `upper`. An exact hit or
/// a clamped end has `lower == upper`.
struct Knots {
    std::size_t lower;
    std::size_t upper;
    double weight;
};

/// The knots around `value` on an ascending axis; values beyond the ends use the end knot.
Knots locate_clamped(const std::vector<double>& axis, double value) {
    const std::size_t last = axis.size() - 1;
    if (!std::isfinite(value) || axis.size() == 1 || value <= axis.front()) {
        return {0, 0, 0.0};
    }
    if (value >= axis.back()) {
        return {last, last, 0.0};
    }
    const auto upper = static_cast<std::size_t>(
        std::lower_bound(axis.begin(), axis.end(), value) - axis.begin());
    if (axis[upper] == value) {
        return {upper, upper, 0.0};
    }
    const std::size_t lower = upper - 1;
    return {lower, upper, (value - axis[lower]) / (axis[upper] - axis[lower])};
}

/// Like `locate_clamped`, for an axis that repeats every `period`: a value past the last knot
/// interpolates towards the first knot one period later.
Knots locate_periodic(const std::vector<double>& axis, double value, double period) {
    if (axis.size() == 1 || !std::isfinite(value)) {
        return {0, 0, 0.0};
    }
    double offset = std::fmod(value - axis.front(), period);
    if (offset < 0.0) {
        offset += period;
    }
    const double wrapped = axis.front() + offset;  // within [first, first + period)
    if (wrapped <= axis.back()) {
        return locate_clamped(axis, wrapped);
    }
    const std::size_t last = axis.size() - 1;
    return {last, 0, (wrapped - axis.back()) / (axis.front() + period - axis.back())};
}

}  // namespace

// ---------------------------------------------------------------------------
// ANTENNA_GAIN_GRID
// ---------------------------------------------------------------------------

AntennaGainGrid::AntennaGainGrid(IrTable table) : table_(std::move(table)) {
    require_valid(table_, IrKind::AntennaGainGrid);
    const IrColumnData& theta = table_.column("theta_deg");
    const IrColumnData& phi = table_.column("phi_deg");
    const IrColumnData& gain = table_.column("gain_db");
    thetas_.reserve(table_.row_count());
    phis_.reserve(table_.row_count());
    for (std::size_t row = 0; row < table_.row_count(); ++row) {
        thetas_.push_back(theta.f64(row));
        phis_.push_back(phi.f64(row));
    }
    std::sort(thetas_.begin(), thetas_.end());
    thetas_.erase(std::unique(thetas_.begin(), thetas_.end()), thetas_.end());
    std::sort(phis_.begin(), phis_.end());
    phis_.erase(std::unique(phis_.begin(), phis_.end()), phis_.end());

    gains_.assign(thetas_.size() * phis_.size(), 0.0);
    const auto index_of = [](const std::vector<double>& axis, double value) {
        return static_cast<std::size_t>(std::lower_bound(axis.begin(), axis.end(), value) -
                                        axis.begin());
    };
    for (std::size_t row = 0; row < table_.row_count(); ++row) {
        gains_[index_of(thetas_, theta.f64(row)) * phis_.size() + index_of(phis_, phi.f64(row))] =
            gain.f64(row);
    }

    // The grid covers the full circle when a single step bridges the gap from its last phi
    // column back to its first; otherwise phi lookups are clamped to the grid.
    double smallest_step = phis_.size() > 1 ? phis_[1] - phis_[0] : 360.0;
    for (std::size_t index = 2; index < phis_.size(); ++index) {
        smallest_step = std::min(smallest_step, phis_[index] - phis_[index - 1]);
    }
    phi_periodic_ = 360.0 - (phis_.back() - phis_.front()) <= 1.5 * smallest_step;
}

double AntennaGainGrid::gain_db(double theta_deg, double phi_deg) const {
    const Knots theta = locate_clamped(thetas_, theta_deg);
    const Knots phi = phi_periodic_ ? locate_periodic(phis_, phi_deg, 360.0)
                                    : locate_clamped(phis_, phi_deg);
    const std::size_t width = phis_.size();
    const double to_upper_theta = theta.weight;
    const double to_upper_phi = phi.weight;
    const double at_lower_theta = 1.0 - to_upper_theta;
    const double at_lower_phi = 1.0 - to_upper_phi;
    return at_lower_theta * at_lower_phi * gains_[theta.lower * width + phi.lower] +
           at_lower_theta * to_upper_phi * gains_[theta.lower * width + phi.upper] +
           to_upper_theta * at_lower_phi * gains_[theta.upper * width + phi.lower] +
           to_upper_theta * to_upper_phi * gains_[theta.upper * width + phi.upper];
}

// ---------------------------------------------------------------------------
// CHANNEL_TRACE_TENSOR
// ---------------------------------------------------------------------------

namespace {

ChannelTraceTensor::LinkKey link_key(const IrTable& table, std::size_t row) {
    return {table.column("src_node_id").str(row), table.column("src_interface_id").str(row),
            table.column("dst_node_id").str(row), table.column("dst_interface_id").str(row)};
}

}  // namespace

ChannelTraceTensor::ChannelTraceTensor(IrTable table) : table_(std::move(table)) {
    require_valid(table_, IrKind::ChannelTraceTensor);
    const IrColumnData& times = table_.column("sim_time_s");
    for (std::size_t row = 0; row < table_.row_count(); ++row) {
        rows_by_link_[link_key(table_, row)].push_back(row);
    }
    for (auto& [link, rows] : rows_by_link_) {
        std::sort(rows.begin(), rows.end(),
                  [&](std::size_t left, std::size_t right) { return times.f64(left) < times.f64(right); });
    }
}

std::optional<ChannelSample> ChannelTraceTensor::sample(const LinkKey& link,
                                                        double time_s) const {
    const auto found = rows_by_link_.find(link);
    if (found == rows_by_link_.end()) {
        return std::nullopt;
    }
    const IrColumnData& times = table_.column("sim_time_s");
    const std::vector<std::size_t>& rows = found->second;
    const auto after = std::upper_bound(rows.begin(), rows.end(), time_s,
                                        [&](double value, std::size_t row) {
                                            return value < times.f64(row);
                                        });
    if (after == rows.begin()) {
        return std::nullopt;  // the link has no sample at or before `time_s`
    }
    const std::size_t row = *std::prev(after);
    const auto measurement = [&](std::string_view name) -> std::optional<double> {
        const IrColumnData& column = table_.column(name);
        return column.is_null(row) ? std::nullopt : std::optional<double>(column.f64(row));
    };
    ChannelSample sample;
    sample.sim_time_s = times.f64(row);
    sample.path_loss_db = measurement("path_loss_db");
    sample.sinr_db = measurement("sinr_db");
    sample.ref_signal_power_dbm = measurement("ref_signal_power_dbm");
    sample.noise_plus_interference_dbm = measurement("noise_plus_interference_dbm");
    sample.has_psd = !table_.column("psd_freq_centers_hz").is_null(row);
    if (sample.has_psd && !sample.noise_plus_interference_dbm.has_value()) {
        // No scalar N+I: integrate the noise-plus-interference PSD over the bins instead.
        const std::span<const double> psd =
            table_.column("noise_plus_interference_psd_dbm_per_hz").f64_list(row);
        const std::span<const double> widths = table_.column("psd_bin_bandwidth_hz").f64_list(row);
        double watts = 0.0;
        for (std::size_t bin = 0; bin < psd.size(); ++bin) {
            watts += std::pow(10.0, psd[bin] / 10.0) / 1000.0 * widths[bin];
        }
        sample.noise_plus_interference_dbm =
            watts > 0.0 ? 10.0 * std::log10(watts) + 30.0 : 0.0;
    }
    sample.sample_source = table_.column("sample_source").str(row);
    return sample;
}

std::vector<ChannelTraceTensor::LinkKey> ChannelTraceTensor::links() const {
    std::vector<LinkKey> links;
    links.reserve(rows_by_link_.size());
    for (const auto& [link, rows] : rows_by_link_) {
        links.push_back(link);
    }
    return links;  // std::map iterates in key order
}

// ---------------------------------------------------------------------------
// PER_LOOKUP_TABLE
// ---------------------------------------------------------------------------

PerLookupTable::PerLookupTable(IrTable table) : table_(std::move(table)) {
    require_valid(table_, IrKind::PerLookupTable);
    const IrColumnData& mcs = table_.column("mcs");
    const IrColumnData& snr = table_.column("snr_db");
    for (std::size_t row = 0; row < table_.row_count(); ++row) {
        rows_by_mcs_[mcs.i32(row)].push_back(row);
    }
    for (auto& [mcs_value, rows] : rows_by_mcs_) {
        std::sort(rows.begin(), rows.end(),
                  [&](std::size_t left, std::size_t right) { return snr.f64(left) < snr.f64(right); });
    }
    snr_grid_.assign(snr.float64.begin(), snr.float64.end());
    std::sort(snr_grid_.begin(), snr_grid_.end());
    snr_grid_.erase(std::unique(snr_grid_.begin(), snr_grid_.end()), snr_grid_.end());
}

std::vector<std::int32_t> PerLookupTable::mcs_values() const {
    std::vector<std::int32_t> values;
    values.reserve(rows_by_mcs_.size());
    for (const auto& [mcs, rows] : rows_by_mcs_) {
        values.push_back(mcs);
    }
    return values;
}

std::pair<double, double> PerLookupTable::snr_range() const {
    return {snr_grid_.front(), snr_grid_.back()};
}

double PerLookupTable::per(std::int32_t mcs, double snr_db, OutOfRangePolicy policy) const {
    const IrColumnData& snr = table_.column("snr_db");
    const IrColumnData& rate = table_.column("per");
    const auto row = rows_by_mcs_.find(mcs);
    if (row == rows_by_mcs_.end()) {
        // A missing MCS row is never substituted: the PER curve of another modulation says
        // nothing about this one, whatever the out-of-range policy is.
        throw EngineError(engine_error_code::kValidation,
                          "PER lookup out of range: mcs " + std::to_string(mcs) +
                              " is not in the table, which covers mcs " +
                              std::to_string(rows_by_mcs_.begin()->first) + ".." +
                              std::to_string(rows_by_mcs_.rbegin()->first),
                          json::Value::object_of({{"ir_kind", ir_kind_name(IrKind::PerLookupTable)},
                                                  {"mcs", mcs},
                                                  {"snr_db", snr_db}}));
    }
    const std::vector<std::size_t>& rows = row->second;
    const double lowest = snr_grid_.front();
    const double highest = snr_grid_.back();
    if (!std::isfinite(snr_db) || snr_db < lowest || snr_db > highest) {
        if (policy == OutOfRangePolicy::FailFast) {
            throw EngineError(
                engine_error_code::kValidation,
                "PER lookup out of range: snr_db " + json::format_double(snr_db) +
                    " lies outside the table's range " + json::format_double(lowest) + ".." +
                    json::format_double(highest),
                json::Value::object_of({{"ir_kind", ir_kind_name(IrKind::PerLookupTable)},
                                        {"mcs", mcs},
                                        {"snr_db", snr_db},
                                        {"snr_min_db", lowest},
                                        {"snr_max_db", highest}}));
        }
        snr_db = std::clamp(snr_db, lowest, highest);
    }
    if (rows.size() == 1) {
        return rate.f64(rows.front());
    }
    const auto upper = std::upper_bound(
        rows.begin(), rows.end(), snr_db,
        [&](double value, std::size_t index) { return value < snr.f64(index); });
    if (upper == rows.begin()) {
        return rate.f64(rows.front());
    }
    if (upper == rows.end()) {
        return rate.f64(rows.back());
    }
    const std::size_t high = *upper;
    const std::size_t low = *std::prev(upper);
    const double weight = (snr_db - snr.f64(low)) / (snr.f64(high) - snr.f64(low));
    return (1.0 - weight) * rate.f64(low) + weight * rate.f64(high);
}

// ---------------------------------------------------------------------------
// DISCRETE_EVENT_STREAM
// ---------------------------------------------------------------------------

DiscreteEventStream::DiscreteEventStream(IrTable table) : table_(std::move(table)) {
    require_valid(table_, IrKind::DiscreteEventStream);
    events_.reserve(table_.row_count());
    for (std::size_t row = 0; row < table_.row_count(); ++row) {
        DiscreteEvent event;
        event.event_id = table_.column("event_id").str(row);
        event.event_kind = table_.column("event_kind").str(row);
        event.sim_time_s = table_.column("sim_time_s").f64(row);
        event.target_id = table_.column("target_id").str(row);
        event.payload = json::Value::parse(table_.column("payload_json").str(row));
        events_.push_back(std::move(event));
    }
    std::sort(events_.begin(), events_.end(), [](const DiscreteEvent& left, const DiscreteEvent& right) {
        return std::tie(left.sim_time_s, left.event_id) < std::tie(right.sim_time_s, right.event_id);
    });
}

std::vector<std::reference_wrapper<const DiscreteEvent>> DiscreteEventStream::events_in(
    double begin_s, double end_s) const {
    std::vector<std::reference_wrapper<const DiscreteEvent>> window;
    const auto first = std::lower_bound(events_.begin(), events_.end(), begin_s,
                                        [](const DiscreteEvent& event, double time_s) {
                                            return event.sim_time_s < time_s;
                                        });
    for (auto event = first; event != events_.end() && event->sim_time_s < end_s; ++event) {
        window.push_back(std::cref(*event));
    }
    return window;
}

}  // namespace wsim::engine
