// The four canonical Materialized IR formats: column contracts, validators, and readers.
//
// This header is the C++ statement of what `wsim/materializer/ir_formats.py` defines in Python:
// the same four kinds, the same columns in the same order, with the same Arrow types,
// nullability and physical units. The two must stay aligned; `tests/test_engine_ns3` compares
// the lists below (and the binary's `--export-ir-contracts` output) against
// `ir_arrow_schema`, and the validators here enforce the same structural invariants as
// `validate_ir_table`, so a file the Python side accepts is one the engine accepts too.
//
// Decoding a file into an `IrTable` is a separate, pluggable step (`IrTableDecoder`): the
// dependency-free core reads the JSON-lines mirror, and a build with Apache Arrow reads the
// canonical Parquet file itself. Everything above the decoder — layout check, content
// validation, the typed readers and their lookups — is identical for both.
#pragma once

#include <array>
#include <cstdint>
#include <filesystem>
#include <map>
#include <optional>
#include <span>
#include <string>
#include <string_view>
#include <vector>

#include "json.hpp"
#include "models.hpp"

namespace wsim::engine {

/// `ir_schema_version` of every format this engine reads.
inline constexpr std::string_view kIrSchemaVersion = "1.0";

/// File-level metadata value `wsim.format` of every canonical Materialized IR file.
inline constexpr std::string_view kIrFormatId = "wsim-materialized-ir";

enum class IrKind : std::uint8_t { AntennaGainGrid, ChannelTraceTensor, PerLookupTable, DiscreteEventStream };

/// Every kind, in the order the frozen `MaterializedIrKind` enum lists them.
inline constexpr std::array<IrKind, 4> kIrKinds{IrKind::AntennaGainGrid, IrKind::ChannelTraceTensor,
                                                IrKind::PerLookupTable, IrKind::DiscreteEventStream};

/// The frozen enum spelling (`"antenna_gain_grid"`, ...).
std::string_view ir_kind_name(IrKind kind) noexcept;
std::optional<IrKind> ir_kind_from_name(std::string_view name) noexcept;

/// Arrow types the canonical formats use.
enum class IrColumnType : std::uint8_t { String, Float64, Int32, Float64List };

std::string_view ir_column_type_name(IrColumnType type) noexcept;

/// One canonical column: name, Arrow type, nullability, and physical unit when it has one.
struct IrColumn {
    std::string_view name;
    IrColumnType type;
    bool nullable;
    /// Empty when the column carries no physical unit.
    std::string_view unit;
};

// ---------------------------------------------------------------------------
// Column contracts — mirror of `_COLUMNS` in wsim/materializer/ir_formats.py
// ---------------------------------------------------------------------------

/// ANTENNA_GAIN_GRID: one row per direction, a complete grid ordered by `theta_deg`, `phi_deg`.
inline constexpr IrColumn kAntennaGainGridColumns[] = {
    {"theta_deg", IrColumnType::Float64, false, "deg"},
    {"phi_deg", IrColumnType::Float64, false, "deg"},
    {"gain_db", IrColumnType::Float64, false, "dB"},
};

/// CHANNEL_TRACE_TENSOR: one row per directed-link sample, ordered by the four endpoint
/// columns then `sim_time_s`.
inline constexpr IrColumn kChannelTraceTensorColumns[] = {
    {"src_node_id", IrColumnType::String, false, ""},
    {"src_interface_id", IrColumnType::String, false, ""},
    {"dst_node_id", IrColumnType::String, false, ""},
    {"dst_interface_id", IrColumnType::String, false, ""},
    {"sim_time_s", IrColumnType::Float64, false, "s"},
    {"path_loss_db", IrColumnType::Float64, true, "dB"},
    {"sinr_db", IrColumnType::Float64, true, "dB"},
    {"ref_signal_power_dbm", IrColumnType::Float64, true, "dBm"},
    {"noise_plus_interference_dbm", IrColumnType::Float64, true, "dBm"},
    {"ref_signal_psd_dbm_per_hz", IrColumnType::Float64List, true, "dBm/Hz"},
    {"noise_plus_interference_psd_dbm_per_hz", IrColumnType::Float64List, true, "dBm/Hz"},
    {"psd_freq_centers_hz", IrColumnType::Float64List, true, "Hz"},
    {"psd_bin_bandwidth_hz", IrColumnType::Float64List, true, "Hz"},
    {"sample_source", IrColumnType::String, false, ""},
};

/// PER_LOOKUP_TABLE: a complete rectangular grid ordered by `mcs`, then `snr_db`.
inline constexpr IrColumn kPerLookupTableColumns[] = {
    {"mcs", IrColumnType::Int32, false, ""},
    {"snr_db", IrColumnType::Float64, false, "dB"},
    {"per", IrColumnType::Float64, false, "dimensionless"},
};

/// DISCRETE_EVENT_STREAM: one row per event, ordered by `sim_time_s`, then `event_id`.
inline constexpr IrColumn kDiscreteEventStreamColumns[] = {
    {"event_id", IrColumnType::String, false, ""},
    {"event_kind", IrColumnType::String, false, ""},
    {"sim_time_s", IrColumnType::Float64, false, "s"},
    {"target_id", IrColumnType::String, false, ""},
    {"payload_json", IrColumnType::String, false, ""},
};

/// Columns that order the rows of a format; together they are unique in every format.
std::span<const std::string_view> ir_order_keys(IrKind kind) noexcept;

/// The canonical columns of `kind`, in order.
std::span<const IrColumn> ir_columns(IrKind kind) noexcept;

/// Every format as JSON: kind, schema version, order keys and columns
/// `{name, type, nullable, unit}`; the output of `--export-ir-contracts`.
json::Value export_ir_contracts();

// ---------------------------------------------------------------------------
// Decoded tables
// ---------------------------------------------------------------------------

/// One decoded column. Only the storage matching `type` is used.
struct IrColumnData {
    IrColumnType type = IrColumnType::Float64;
    /// Per row: 1 when a value is present, 0 when it is null. Empty means no nulls.
    std::vector<std::uint8_t> present;
    std::vector<double> float64;
    std::vector<std::int32_t> int32;
    std::vector<std::string> strings;
    /// Float64List: the values of every row concatenated, and `rows + 1` offsets.
    std::vector<double> list_values;
    std::vector<std::int32_t> list_offsets;

    std::size_t rows() const noexcept;
    bool is_null(std::size_t row) const { return !present.empty() && present[row] == 0; }
    double f64(std::size_t row) const { return float64[row]; }
    std::int32_t i32(std::size_t row) const { return int32[row]; }
    const std::string& str(std::size_t row) const { return strings[row]; }
    std::span<const double> f64_list(std::size_t row) const {
        return std::span<const double>(list_values).subspan(list_offsets[row],
                                                            list_offsets[row + 1] - list_offsets[row]);
    }
};

/// A decoded Materialized IR: its kind and its columns in canonical order.
struct IrTable {
    IrKind kind = IrKind::AntennaGainGrid;
    std::vector<IrColumnData> columns;

    std::size_t row_count() const { return columns.empty() ? 0 : columns.front().rows(); }
    const IrColumnData& column(std::string_view name) const;
};

// ---------------------------------------------------------------------------
// Validation
// ---------------------------------------------------------------------------

/// The columns a decoder found in a file, before any value is decoded.
struct IrColumnHeader {
    std::string name;
    IrColumnType type;
    /// Empty when the file does not declare a unit for the column.
    std::string unit;
};

/// Why a file's columns do not satisfy a format's contract.
struct IrLayoutIssue {
    enum class Reason : std::uint8_t {
        MissingColumn,
        UnknownColumn,
        TypeMismatch,
        UnitMismatch,
    };
    Reason reason;
    std::string column;
    std::string expected;
    std::string found;

    static std::string_view reason_name(Reason reason) noexcept;

    json::Value to_json() const;
    std::string message() const;
};

/// Check the columns of a file against the contract of `kind`. A unit a file does not declare is
/// accepted; a unit it declares must be the canonical one.
std::vector<IrLayoutIssue> check_ir_layout(IrKind kind, std::span<const IrColumnHeader> actual);

/// Enforce the structural invariants of the table's format (ranges, uniqueness, grid
/// completeness, PSD consistency, ...), as `validate_ir_table` does on the Python side.
/// @return the first violation, or `std::nullopt` when the table is valid.
std::optional<std::string> validate_ir_content(const IrTable& table);

// ---------------------------------------------------------------------------
// Readers
// ---------------------------------------------------------------------------

/// ANTENNA_GAIN_GRID read into a lookup. It fills an ANTENNA model slot exactly as a built-in
/// antenna primitive does.
class AntennaGainGrid : public AntennaGain {
  public:
    /// Validate and index `table`.
    /// @throws EngineError `ENGINE_VALIDATION_ERROR` when the table is not a valid grid.
    explicit AntennaGainGrid(IrTable table);

    /// Gain in dBi: bilinear interpolation between the four surrounding grid cells. `theta_deg`
    /// is clamped to the grid; `phi_deg` wraps around 360 degrees when the grid's outer phi
    /// columns are one step apart across the circle, and is clamped otherwise.
    double gain_db(double theta_deg, double phi_deg) const;

    std::size_t theta_count() const noexcept { return thetas_.size(); }
    std::size_t phi_count() const noexcept { return phis_.size(); }

  private:
    IrTable table_;
    std::vector<double> thetas_;
    std::vector<double> phis_;
    std::vector<double> gains_;  // row-major: [theta index][phi index]
    bool phi_periodic_ = false;
};

/// One CHANNEL_TRACE_TENSOR sample of a directed link.
struct ChannelSample {
    double sim_time_s = 0.0;
    std::optional<double> path_loss_db;
    std::optional<double> sinr_db;
    std::optional<double> ref_signal_power_dbm;
    /// Noise plus interference N+I in dBm: the sample's scalar when it has one, otherwise the
    /// integral of its noise-plus-interference PSD over the bins.
    std::optional<double> noise_plus_interference_dbm;
    /// Whether the sample carries the full PSD vectors.
    bool has_psd = false;
    std::string sample_source;
};

/// CHANNEL_TRACE_TENSOR indexed by directed link.
class ChannelTraceTensor {
  public:
    using LinkKey = std::array<std::string, 4>;  // src node, src interface, dst node, dst interface

    /// Validate and index `table`.
    /// @throws EngineError `ENGINE_VALIDATION_ERROR` on an invalid tensor.
    explicit ChannelTraceTensor(IrTable table);

    /// The latest sample of the link at or before `time_s` (step-hold), or `std::nullopt`
    /// before its first sample.
    std::optional<ChannelSample> sample(const LinkKey& link, double time_s) const;

    /// Every directed link the tensor carries, sorted.
    std::vector<LinkKey> links() const;

  private:
    IrTable table_;
    std::map<LinkKey, std::vector<std::size_t>> rows_by_link_;
};

/// PER_LOOKUP_TABLE read into a lookup.
class PerLookupTable {
  public:
    /// What a lookup outside the table's SNR range does.
    enum class OutOfRangePolicy : std::uint8_t { FailFast, ClampUnscaled };

    /// Validate and index `table`.
    /// @throws EngineError `ENGINE_VALIDATION_ERROR` on an invalid table.
    explicit PerLookupTable(IrTable table);

    /// Packet error rate at `(mcs, snr_db)`: linear interpolation between the neighbouring SNR
    /// grid points of the MCS row.
    /// @throws EngineError `ENGINE_VALIDATION_ERROR` when `mcs` is not in the table, or when
    /// `snr_db` is outside its range and the policy is `FailFast`.
    double per(std::int32_t mcs, double snr_db, OutOfRangePolicy policy) const;

    std::vector<std::int32_t> mcs_values() const;
    /// `(lowest, highest)` SNR every MCS row covers.
    std::pair<double, double> snr_range() const;

  private:
    IrTable table_;
    std::map<std::int32_t, std::vector<std::size_t>> rows_by_mcs_;  // ascending snr_db
    std::vector<double> snr_grid_;
};

/// One DISCRETE_EVENT_STREAM event.
struct DiscreteEvent {
    std::string event_id;
    std::string event_kind;
    double sim_time_s = 0.0;
    std::string target_id;
    json::Value payload;
};

/// DISCRETE_EVENT_STREAM in canonical order (`sim_time_s`, then `event_id`).
class DiscreteEventStream {
  public:
    /// Validate and index `table`.
    /// @throws EngineError `ENGINE_VALIDATION_ERROR` on an invalid stream.
    explicit DiscreteEventStream(IrTable table);

    const std::vector<DiscreteEvent>& events() const noexcept { return events_; }

    /// Events with `begin_s <= sim_time_s < end_s`.
    std::vector<std::reference_wrapper<const DiscreteEvent>> events_in(double begin_s,
                                                                       double end_s) const;

  private:
    IrTable table_;
    std::vector<DiscreteEvent> events_;
};

// ---------------------------------------------------------------------------
// Decoding
// ---------------------------------------------------------------------------

/// Turns a Materialized IR file into an `IrTable`, checking its layout against the contract.
class IrTableDecoder {
  public:
    virtual ~IrTableDecoder() = default;

    /// `"jsonl"`, `"parquet"`, ...: the format this decoder reads.
    virtual std::string_view format_name() const noexcept = 0;

    /// Decode `file` as `kind`.
    /// @throws EngineError `ENGINE_VALIDATION_ERROR` when the file is unreadable, is not of
    /// `kind`, or its columns break the contract.
    virtual IrTable decode(const std::filesystem::path& file, IrKind kind) const = 0;
};

}  // namespace wsim::engine
