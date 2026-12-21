// Builders of Materialized IR tables for the engine's self-tests.
#pragma once

#include <cstdint>
#include <optional>
#include <string>
#include <string_view>
#include <tuple>
#include <utility>
#include <vector>

#include "ir_readers.hpp"

namespace wsim_test {

namespace engine = wsim::engine;
using engine::IrColumnData;
using engine::IrColumnHeader;
using engine::IrKind;
using engine::IrTable;

/// A table under construction: empty columns of the right type, in canonical order.
struct Fixture {
    IrTable table;

    explicit Fixture(IrKind kind) {
        table.kind = kind;
        for (const engine::IrColumn& column : ir_columns(kind)) {
            IrColumnData data;
            data.type = column.type;
            table.columns.push_back(std::move(data));
        }
    }

    IrColumnData& col(std::string_view name) {
        const auto contract = ir_columns(table.kind);
        for (std::size_t index = 0; index < contract.size(); ++index) {
            if (contract[index].name == name) {
                return table.columns[index];
            }
        }
        throw std::out_of_range("no such column");
    }
};

inline void set(IrColumnData& column, double value) {
    column.float64.push_back(value);
    column.present.push_back(1);
}

inline void set(IrColumnData& column, std::int32_t value) {
    column.int32.push_back(value);
    column.present.push_back(1);
}

inline void set(IrColumnData& column, const char* value) {
    column.strings.push_back(value);
    column.present.push_back(1);
}

inline void set(IrColumnData& column, const std::vector<double>& values) {
    column.list_values.insert(column.list_values.end(), values.begin(), values.end());
    if (column.list_offsets.empty()) {
        column.list_offsets.push_back(0);
    }
    column.list_offsets.push_back(static_cast<std::int32_t>(column.list_values.size()));
    column.present.push_back(1);
}

inline void set_null(IrColumnData& column) {
    switch (column.type) {
        case engine::IrColumnType::Float64:
            column.float64.push_back(0.0);
            break;
        case engine::IrColumnType::Int32:
            column.int32.push_back(0);
            break;
        case engine::IrColumnType::String:
            column.strings.push_back("");
            break;
        case engine::IrColumnType::Float64List:
            if (column.list_offsets.empty()) {
                column.list_offsets.push_back(0);
            }
            column.list_offsets.push_back(column.list_offsets.back());
            break;
    }
    column.present.push_back(0);
}

using GainFunction = double (*)(double, double);

inline IrTable antenna_grid(const std::vector<double>& thetas, const std::vector<double>& phis,
                     GainFunction gain) {
    Fixture fixture(IrKind::AntennaGainGrid);
    for (const double theta : thetas) {
        for (const double phi : phis) {
            set(fixture.col("theta_deg"), theta);
            set(fixture.col("phi_deg"), phi);
            set(fixture.col("gain_db"), gain(theta, phi));
        }
    }
    return std::move(fixture.table);
}

using PerFunction = double (*)(std::int32_t, double);

inline IrTable per_table(const std::vector<std::int32_t>& mcs_values, const std::vector<double>& snrs,
                  PerFunction per) {
    Fixture fixture(IrKind::PerLookupTable);
    for (const std::int32_t mcs : mcs_values) {
        for (const double snr : snrs) {
            set(fixture.col("mcs"), mcs);
            set(fixture.col("snr_db"), snr);
            set(fixture.col("per"), per(mcs, snr));
        }
    }
    return std::move(fixture.table);
}

/// One row of a channel trace; measurements left out are null.
struct TraceRow {
    const char* src_node;
    const char* src_iface;
    const char* dst_node;
    const char* dst_iface;
    double time_s;
    std::optional<double> path_loss_db;
    std::optional<double> sinr_db;
    std::optional<double> ref_signal_power_dbm;
    std::optional<double> noise_plus_interference_dbm;
    const char* sample_source;
    /// When set: the PSD vectors of the row (the same list for every PSD column).
    std::optional<std::vector<double>> psd;

    TraceRow(const char* src, const char* src_if, const char* dst, const char* dst_if, double time,
             std::optional<double> loss = std::nullopt, std::optional<double> sinr = std::nullopt,
             std::optional<double> reference = std::nullopt,
             std::optional<double> noise = std::nullopt, const char* source = "model",
             std::optional<std::vector<double>> psd_values = std::nullopt)
        : src_node(src),
          src_iface(src_if),
          dst_node(dst),
          dst_iface(dst_if),
          time_s(time),
          path_loss_db(loss),
          sinr_db(sinr),
          ref_signal_power_dbm(reference),
          noise_plus_interference_dbm(noise),
          sample_source(source),
          psd(std::move(psd_values)) {}
};

inline IrTable channel_trace(const std::vector<TraceRow>& rows) {
    Fixture fixture(IrKind::ChannelTraceTensor);
    for (const TraceRow& row : rows) {
        set(fixture.col("src_node_id"), row.src_node);
        set(fixture.col("src_interface_id"), row.src_iface);
        set(fixture.col("dst_node_id"), row.dst_node);
        set(fixture.col("dst_interface_id"), row.dst_iface);
        set(fixture.col("sim_time_s"), row.time_s);
        const auto measurement = [&](std::string_view name, std::optional<double> value) {
            if (value.has_value()) {
                set(fixture.col(name), *value);
            } else {
                set_null(fixture.col(name));
            }
        };
        measurement("path_loss_db", row.path_loss_db);
        measurement("sinr_db", row.sinr_db);
        measurement("ref_signal_power_dbm", row.ref_signal_power_dbm);
        measurement("noise_plus_interference_dbm", row.noise_plus_interference_dbm);
        for (const std::string_view name : {"ref_signal_psd_dbm_per_hz",
                                            "noise_plus_interference_psd_dbm_per_hz",
                                            "psd_freq_centers_hz", "psd_bin_bandwidth_hz"}) {
            if (row.psd.has_value()) {
                set(fixture.col(name), *row.psd);
            } else {
                set_null(fixture.col(name));
            }
        }
        set(fixture.col("sample_source"), row.sample_source);
    }
    return std::move(fixture.table);
}

/// `(event_id, event_kind, sim_time_s, target_id, payload_json)`
using EventRow = std::tuple<const char*, const char*, double, const char*, const char*>;

inline IrTable event_stream(const std::vector<EventRow>& rows) {
    Fixture fixture(IrKind::DiscreteEventStream);
    for (const auto& [id, kind, time_s, target, payload] : rows) {
        set(fixture.col("event_id"), id);
        set(fixture.col("event_kind"), kind);
        set(fixture.col("sim_time_s"), time_s);
        set(fixture.col("target_id"), target);
        set(fixture.col("payload_json"), payload);
    }
    return std::move(fixture.table);
}

inline std::vector<IrColumnHeader> headers_of(IrKind kind, bool with_units) {
    std::vector<IrColumnHeader> headers;
    for (const engine::IrColumn& column : ir_columns(kind)) {
        headers.push_back({std::string(column.name), column.type,
                           with_units ? std::string(column.unit) : std::string()});
    }
    return headers;
}

}  // namespace wsim_test
