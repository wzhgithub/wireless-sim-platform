// Reading canonical Materialized IR Parquet files through Apache Arrow / Parquet C++
// (WSIM_WITH_PARQUET=ON).
//
// A canonical file is what `wsim.materializer.write_ir_parquet` wrote: file-level metadata names
// the format, the IR kind and the schema version, and the columns follow the contract of that
// kind. The decoder checks all three before reading a value, then turns each Arrow column into
// the engine's `IrColumnData`. Content validation and the typed readers are shared with the
// JSON-lines decoder and live in ir_readers.cpp / ir_lookups.cpp.
//
// Written against the Apache Arrow 16.1 C++ API (the version `engine/Dockerfile` installs).
#include <arrow/api.h>
#include <parquet/arrow/reader.h>

#include <cstddef>
#include <cstdint>
#include <filesystem>
#include <memory>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

#include "../build_info.hpp"
#include "../errors.hpp"
#include "../ir_decoders.hpp"

#if WSIM_HAS_PARQUET

namespace wsim::engine {

namespace {

namespace error = engine_error_code;
using json::Value;

/// Report a failure of the Parquet library while reading `file`.
[[noreturn]] void raise(const std::string& what, const std::filesystem::path& file,
                        const std::string& detail) {
    throw EngineError(error::kValidation,
                      "cannot read '" + file.string() + "' as a Materialized IR Parquet file: " +
                          what + (detail.empty() ? "" : ": " + detail),
                      Value::object_of({{"path", file.string()}}));
}

/// Turn an Arrow / Parquet failure into the engine's typed error.
void check(const arrow::Status& status, const char* what, const std::filesystem::path& file) {
    if (!status.ok()) {
        raise(what, file, status.message());
    }
}

/// A metadata value, or empty when `metadata` is absent or does not hold `key`.
std::string metadata_value(const std::shared_ptr<const arrow::KeyValueMetadata>& metadata,
                           std::string_view key) {
    if (metadata == nullptr) {
        return {};
    }
    arrow::Result<std::string> value = metadata->Get(key);
    return value.ok() ? std::move(value).ValueOrDie() : std::string();
}

/// The IrColumnType an Arrow field is stored as, or `std::nullopt` for a type no canonical
/// format uses.
std::optional<IrColumnType> column_type_of(const std::shared_ptr<arrow::DataType>& type) {
    switch (type->id()) {
        case arrow::Type::DOUBLE:
            return IrColumnType::Float64;
        case arrow::Type::INT32:
            return IrColumnType::Int32;
        case arrow::Type::STRING:
        case arrow::Type::LARGE_STRING:
            return IrColumnType::String;
        case arrow::Type::LIST: {
            const auto list = std::static_pointer_cast<arrow::ListType>(type);
            if (list->value_field()->type()->id() == arrow::Type::DOUBLE) {
                return IrColumnType::Float64List;
            }
            return std::nullopt;
        }
        default:
            return std::nullopt;
    }
}

class ParquetIrDecoder final : public IrTableDecoder {
  public:
    std::string_view format_name() const noexcept override { return "parquet"; }

    IrTable decode(const std::filesystem::path& file, IrKind kind) const override {
        parquet::arrow::FileReaderBuilder builder;
        check(builder.OpenFile(file.string()), "not a readable Parquet file", file);
        std::unique_ptr<parquet::arrow::FileReader> reader;
        check(builder.Build(&reader), "cannot open the Parquet reader", file);

        std::shared_ptr<arrow::Schema> schema;
        check(reader->GetSchema(&schema), "cannot read the schema", file);

        // File-level metadata must name a canonical Materialized IR of the expected kind.
        const std::string format = metadata_value(schema->metadata(), "wsim.format");
        const std::string declared_kind = metadata_value(schema->metadata(), "wsim.ir_kind");
        const std::string version = metadata_value(schema->metadata(), "wsim.ir_schema_version");
        if (format != kIrFormatId || declared_kind.empty()) {
            throw EngineError(
                error::kValidation,
                "'" + file.string() + "' is not a Materialized IR file: it carries no"
                    " 'wsim.ir_kind' file metadata",
                Value::object_of({{"path", file.string()}, {"reason", "not_materialized_ir"}}));
        }
        if (declared_kind != ir_kind_name(kind)) {
            throw EngineError(error::kValidation,
                              "'" + file.string() + "' declares ir_kind '" + declared_kind +
                                  "', expected " + std::string(ir_kind_name(kind)),
                              Value::object_of({{"path", file.string()},
                                                {"declared_kind", declared_kind},
                                                {"expected_kind", ir_kind_name(kind)},
                                                {"reason", "kind_mismatch"}}));
        }
        if (version != kIrSchemaVersion) {
            throw EngineError(error::kValidation,
                              "'" + file.string() + "' declares ir_schema_version '" + version +
                                  "', which this engine cannot read (it reads " +
                                  std::string(kIrSchemaVersion) + ")",
                              Value::object_of({{"path", file.string()},
                                                {"declared_ir_schema_version", version},
                                                {"reason", "ir_schema_version_mismatch"}}));
        }

        // Columns: names, Arrow types and declared units against the contract of the kind.
        const std::span<const IrColumn> contract = ir_columns(kind);
        std::vector<IrColumnHeader> headers;
        std::vector<std::size_t> contract_index;  // field position -> contract column
        for (const std::shared_ptr<arrow::Field>& field : schema->fields()) {
            const std::optional<IrColumnType> type = column_type_of(field->type());
            if (!type.has_value()) {
                raise("column '" + field->name() + "' has Arrow type '" + field->type()->name() +
                          "', which no canonical Materialized IR format uses",
                      file, "");
            }
            headers.push_back({field->name(), *type, metadata_value(field->metadata(), "unit")});
            std::size_t index = contract.size();
            for (std::size_t candidate = 0; candidate < contract.size(); ++candidate) {
                if (contract[candidate].name == field->name()) {
                    index = candidate;
                }
            }
            contract_index.push_back(index);
        }
        if (const auto issues = check_ir_layout(kind, headers); !issues.empty()) {
            std::string messages;
            for (const IrLayoutIssue& issue : issues) {
                messages += messages.empty() ? "" : "; ";
                messages += issue.message();
            }
            raise("the columns break the " + std::string(ir_kind_name(kind)) + " format", file,
                  messages);
        }

        std::shared_ptr<arrow::Table> table;
        check(reader->ReadTable(&table), "cannot read the table", file);

        IrTable result;
        result.kind = kind;
        for (const IrColumn& column : contract) {
            IrColumnData data;
            data.type = column.type;
            result.columns.push_back(std::move(data));
        }
        for (std::size_t position = 0; position < contract_index.size(); ++position) {
            const std::shared_ptr<arrow::ChunkedArray> column =
                table->column(static_cast<int>(position));
            IrColumnData& target = result.columns[contract_index[position]];
            for (int chunk = 0; chunk < column->num_chunks(); ++chunk) {
                append(target, column->chunk(chunk));
            }
        }
        return result;
    }

  private:
    /// Append every value of an Arrow array to the engine's column storage.
    static void append(IrColumnData& target, const std::shared_ptr<arrow::Array>& array) {
        for (int64_t index = 0; index < array->length(); ++index) {
            const bool present = !array->IsNull(index);
            switch (target.type) {
                case IrColumnType::Float64:
                    target.float64.push_back(
                        std::static_pointer_cast<arrow::DoubleArray>(array)->Value(index));
                    break;
                case IrColumnType::Int32:
                    target.int32.push_back(
                        std::static_pointer_cast<arrow::Int32Array>(array)->Value(index));
                    break;
                case IrColumnType::String:
                    target.strings.push_back(
                        std::static_pointer_cast<arrow::StringArray>(array)->GetString(index));
                    break;
                case IrColumnType::Float64List: {
                    const auto lists = std::static_pointer_cast<arrow::ListArray>(array);
                    const auto values =
                        std::static_pointer_cast<arrow::DoubleArray>(lists->values());
                    if (target.list_offsets.empty()) {
                        target.list_offsets.push_back(0);
                    }
                    if (present) {
                        const int64_t first = lists->value_offset(index);
                        const int64_t count = lists->value_length(index);
                        for (int64_t offset = 0; offset < count; ++offset) {
                            target.list_values.push_back(values->Value(first + offset));
                        }
                    }
                    target.list_offsets.push_back(
                        static_cast<std::int32_t>(target.list_values.size()));
                    break;
                }
            }
            target.present.push_back(present ? 1 : 0);
        }
    }
};

}  // namespace

std::unique_ptr<IrTableDecoder> make_parquet_ir_decoder() {
    return std::make_unique<ParquetIrDecoder>();
}

}  // namespace wsim::engine

#endif  // WSIM_HAS_PARQUET
