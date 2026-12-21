#include "ir_loader.hpp"

#include <algorithm>
#include <fstream>
#include <iterator>
#include <utility>

#include "errors.hpp"
#include "sha256.hpp"

namespace wsim::engine {

namespace {

namespace error = engine_error_code;
using json::Value;

constexpr std::string_view kIrMapFormat = "wsim-engine-ir-map/1";
constexpr std::string_view kJsonlFormat = "wsim-materialized-ir-jsonl/1";

EngineError validation_error(std::string message, Value details) {
    return EngineError(error::kValidation, std::move(message), std::move(details));
}

std::string read_file(const std::filesystem::path& path) {
    std::ifstream in(path, std::ios::binary);
    if (!in) {
        throw validation_error("cannot open '" + path.string() + "'",
                               Value::object_of({{"path", path.string()}}));
    }
    std::string data{std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>()};
    if (in.bad()) {
        throw validation_error("cannot read '" + path.string() + "'",
                               Value::object_of({{"path", path.string()}}));
    }
    return data;
}

/// Parse one JSON document, naming the file (and row) in the error when it is malformed.
Value parse_json(std::string_view text, const std::filesystem::path& file) {
    try {
        return Value::parse(text);
    } catch (const json::ParseError& parse_error) {
        throw validation_error("'" + file.string() + "' is not valid JSON: " + parse_error.what(),
                               Value::object_of({{"path", file.string()},
                                                 {"offset", static_cast<std::int64_t>(parse_error.offset())}}));
    }
}

/// Read and parse a file that must hold one JSON document.
Value read_json(const std::filesystem::path& path) {
    return parse_json(read_file(path), path);
}

const std::string& member_string(const Value& object, std::string_view key, std::string_view what) {
    const Value* value = object.find(key);
    if (value == nullptr || !value->is_string()) {
        throw validation_error("an " + std::string(what) + " entry needs a string member '" +
                                   std::string(key) + "'",
                               Value::object_of({{"member", key}}));
    }
    return value->as_string();
}

bool is_sha256_hex(std::string_view text) {
    return text.size() == 64 &&
           std::all_of(text.begin(), text.end(), [](char character) {
               return (character >= '0' && character <= '9') || (character >= 'a' && character <= 'f');
           });
}

/// Resolve a file name that must stay inside `dir`.
std::filesystem::path resolve_inside(const std::filesystem::path& dir, const std::string& name) {
    const std::filesystem::path relative(name);
    const std::string prefix = std::filesystem::path(dir).lexically_normal().string();
    const std::filesystem::path resolved = std::filesystem::path(prefix) / relative;
    if (relative.is_absolute() || name.empty() ||
        resolved.lexically_normal().string().rfind(prefix, 0) != 0) {
        throw validation_error("'" + name + "' does not name a file inside the Materialized IR directory",
                               Value::object_of({{"path", name}}));
    }
    return resolved;
}

/// Append one decoded value to a column.
void append(IrColumnData& column, const Value& value, const IrColumn& contract, std::size_t row) {
    const auto reject = [&](std::string_view expected) {
        throw validation_error(
            "column '" + std::string(contract.name) + "' of row " + std::to_string(row) +
                " must be " + std::string(expected) + ", found " +
                std::string(value.is_null() ? "null" : "another type"),
            Value::object_of({{"column", contract.name}, {"row", static_cast<std::int64_t>(row)}}));
    };
    if (value.is_null()) {
        if (!contract.nullable) {
            reject("present (the column is not nullable)");
        }
        switch (contract.type) {
            case IrColumnType::Float64:
                column.float64.push_back(0.0);
                break;
            case IrColumnType::Int32:
                column.int32.push_back(0);
                break;
            case IrColumnType::String:
                column.strings.push_back("");
                break;
            case IrColumnType::Float64List:
                if (column.list_offsets.empty()) {
                    column.list_offsets.push_back(0);
                }
                column.list_offsets.push_back(column.list_offsets.back());
                break;
        }
        column.present.push_back(0);
        return;
    }
    switch (contract.type) {
        case IrColumnType::Float64:
            if (!value.is_number()) {
                reject("a number");
            }
            column.float64.push_back(value.as_number());
            break;
        case IrColumnType::Int32:
            if (!value.is_integer()) {
                reject("an integer");
            }
            column.int32.push_back(static_cast<std::int32_t>(value.as_integer()));
            break;
        case IrColumnType::String:
            if (!value.is_string()) {
                reject("a string");
            }
            column.strings.push_back(value.as_string());
            break;
        case IrColumnType::Float64List: {
            if (!value.is_array()) {
                reject("an array of numbers");
            }
            if (column.list_offsets.empty()) {
                column.list_offsets.push_back(0);
            }
            for (const Value& element : value.as_array()) {
                if (!element.is_number()) {
                    reject("an array of numbers");
                }
                column.list_values.push_back(element.as_number());
            }
            column.list_offsets.push_back(static_cast<std::int32_t>(column.list_values.size()));
            break;
        }
    }
    column.present.push_back(1);
}

}  // namespace

// ---------------------------------------------------------------------------
// IrStore
// ---------------------------------------------------------------------------

IrStore IrStore::load(const std::filesystem::path& dir, const IrTableDecoder* parquet_decoder) {
    const std::filesystem::path map_path = dir / "ir_map.json";
    const Value map = read_json(map_path);
    if (!map.is_object() || map.find("format") == nullptr ||
        map.at("format").as_string() != kIrMapFormat) {
        throw validation_error("'" + map_path.string() + "' is not a Materialized IR map",
                               Value::object_of({{"expected_format", kIrMapFormat}}));
    }
    const Value* entries = map.find("ir");
    if (entries == nullptr || !entries->is_array()) {
        throw validation_error("'" + map_path.string() + "' has no 'ir' array",
                               Value::object_of({{"path", map_path.string()}}));
    }

    IrStore store;
    const JsonlIrDecoder mirror_decoder;
    for (const Value& entry : entries->as_array()) {
        if (!entry.is_object()) {
            throw validation_error("every entry of ir_map.json must be an object", Value::object());
        }
        IrArtifactInfo info;
        info.ir_id = member_string(entry, "ir_id", "ir");
        const std::string& kind_name = member_string(entry, "kind", "ir");
        const std::optional<IrKind> kind = ir_kind_from_name(kind_name);
        if (!kind.has_value()) {
            throw validation_error("Materialized IR '" + info.ir_id + "' declares unknown kind '" +
                                       kind_name + "'",
                                   Value::object_of({{"ir_id", info.ir_id}, {"kind", kind_name}}));
        }
        info.kind = *kind;
        info.ir_schema_version = member_string(entry, "ir_schema_version", "ir");
        if (info.ir_schema_version != kIrSchemaVersion) {
            throw validation_error(
                "Materialized IR '" + info.ir_id + "' declares ir_schema_version '" +
                    info.ir_schema_version + "', which this engine cannot read (it reads " +
                    std::string(kIrSchemaVersion) + ")",
                Value::object_of({{"ir_id", info.ir_id},
                                  {"ir_schema_version", info.ir_schema_version}}));
        }
        info.artifact_sha256 = member_string(entry, "artifact_sha256", "ir");
        info.path = resolve_inside(dir, member_string(entry, "path", "ir"));
        if (const Value* portable = entry.find("portable_path");
            portable != nullptr && !portable->is_null()) {
            if (!portable->is_string()) {
                throw validation_error("portable_path must be a string or null",
                                       Value::object_of({{"ir_id", info.ir_id}}));
            }
            info.portable_path = resolve_inside(dir, portable->as_string());
        }

        // The digest of the canonical file is checked whatever this build decodes.
        const std::string digest = sha256_hex(read_file(info.path));
        if (!is_sha256_hex(info.artifact_sha256) || digest != info.artifact_sha256) {
            throw validation_error(
                "Materialized IR '" + info.ir_id + "' does not match its declared sha256",
                Value::object_of({{"ir_id", info.ir_id},
                                  {"expected_sha256", info.artifact_sha256},
                                  {"found_sha256", digest},
                                  {"path", info.path.string()}}));
        }

        IrTable table;
        if (parquet_decoder != nullptr) {
            table = parquet_decoder->decode(info.path, info.kind);
        } else if (info.portable_path.has_value()) {
            table = mirror_decoder.decode(*info.portable_path, info.kind);
        } else {
            throw EngineError(
                error::kUnsupported,
                "Materialized IR '" + info.ir_id + "' is a Parquet file and this engine build has "
                "no Parquet reader; give the adapter a portable IR mirror (portable_path)",
                Value::object_of({{"ir_id", info.ir_id}, {"path", info.path.string()}}));
        }
        if (const auto violation = validate_ir_content(table)) {
            throw validation_error("invalid " + std::string(ir_kind_name(info.kind)) + " IR '" +
                                       info.ir_id + "': " + *violation,
                                   Value::object_of({{"ir_id", info.ir_id},
                                                     {"ir_kind", ir_kind_name(info.kind)}}));
        }
        // The key is taken before `info` is moved into the stored artifact: the arguments of a
        // call are evaluated in an unspecified order.
        const std::string key = info.ir_id;
        if (!store.artifacts_.emplace(key, IrArtifact{std::move(info), std::move(table)}).second) {
            throw validation_error("ir_map.json lists Materialized IR '" + info.ir_id + "' twice",
                                   Value::object_of({{"ir_id", info.ir_id}}));
        }
    }
    return store;
}

const IrArtifact* IrStore::find(std::string_view ir_id) const {
    const auto found = artifacts_.find(ir_id);
    return found == artifacts_.end() ? nullptr : &found->second;
}

std::vector<const IrArtifact*> IrStore::of_kind(IrKind kind) const {
    std::vector<const IrArtifact*> artifacts;
    for (const auto& [ir_id, artifact] : artifacts_) {
        if (artifact.info.kind == kind) {
            artifacts.push_back(&artifact);
        }
    }
    return artifacts;  // std::map iterates in ir_id order
}

// ---------------------------------------------------------------------------
// JsonlIrDecoder
// ---------------------------------------------------------------------------

IrTable JsonlIrDecoder::decode(const std::filesystem::path& file, IrKind kind) const {
    const std::string text = read_file(file);
    const std::size_t first_newline = text.find('\n');
    const std::string header_text = text.substr(0, first_newline);
    const Value header = parse_json(header_text, file);

    if (header.find("format") == nullptr || header.at("format").as_string() != kJsonlFormat) {
        throw validation_error("'" + file.string() + "' is not a portable Materialized IR mirror",
                               Value::object_of({{"expected_format", kJsonlFormat}}));
    }
    const std::string& declared_kind = member_string(header, "ir_kind", "mirror header");
    if (declared_kind != ir_kind_name(kind)) {
        throw validation_error("'" + file.string() + "' declares ir_kind '" + declared_kind +
                                   "', expected " + std::string(ir_kind_name(kind)),
                               Value::object_of({{"path", file.string()},
                                                 {"declared_kind", declared_kind},
                                                 {"expected_kind", ir_kind_name(kind)}}));
    }
    const std::string& version = member_string(header, "ir_schema_version", "mirror header");
    if (version != kIrSchemaVersion) {
        throw validation_error("'" + file.string() + "' declares ir_schema_version '" + version +
                                   "', which this engine cannot read (it reads " +
                                   std::string(kIrSchemaVersion) + ")",
                               Value::object_of({{"path", file.string()},
                                                 {"ir_schema_version", version}}));
    }
    const Value* names = header.find("columns");
    if (names == nullptr || !names->is_array()) {
        throw validation_error("the header of '" + file.string() + "' needs a 'columns' array",
                               Value::object_of({{"path", file.string()}}));
    }

    // The declared columns must satisfy the contract before a single value is read.
    const std::span<const IrColumn> contract = ir_columns(kind);
    std::vector<IrColumnHeader> headers;
    for (const Value& name : names->as_array()) {
        if (!name.is_string()) {
            throw validation_error("'columns' of '" + file.string() + "' must list column names",
                                   Value::object_of({{"path", file.string()}}));
        }
        IrColumnType type = IrColumnType::Float64;  // placeholder for a name that is not canonical
        for (const IrColumn& column : contract) {
            if (column.name == name.as_string()) {
                type = column.type;
            }
        }
        headers.push_back({name.as_string(), type, ""});
    }
    if (const auto issues = check_ir_layout(kind, headers); !issues.empty()) {
        std::string messages;
        for (const IrLayoutIssue& issue : issues) {
            messages += messages.empty() ? "" : "; ";
            messages += issue.message();
        }
        throw validation_error("the columns of '" + file.string() + "' break the " +
                                   std::string(ir_kind_name(kind)) + " format: " + messages,
                               Value::object_of({{"path", file.string()}, {"reason", "layout"}}));
    }

    IrTable table;
    table.kind = kind;
    for (const IrColumn& column : contract) {
        IrColumnData data;
        data.type = column.type;
        table.columns.push_back(std::move(data));
    }
    std::size_t row = 0;
    std::size_t position = first_newline == std::string::npos ? text.size() : first_newline;
    while (position < text.size()) {
        std::size_t end = text.find('\n', position);
        if (end == std::string::npos) {
            end = text.size();
        }
        std::string line = text.substr(position, end - position);
        position = end + 1;
        if (!line.empty() && line.back() == '\r') {
            line.pop_back();
        }
        if (line.find_first_not_of(" \t") == std::string::npos) {
            continue;  // blank line
        }
        const Value record = parse_json(line, file);
        if (!record.is_object()) {
            throw validation_error("row " + std::to_string(row) + " of '" + file.string() +
                                       "' must be a JSON object",
                                   Value::object_of({{"row", static_cast<std::int64_t>(row)}}));
        }
        for (std::size_t index = 0; index < contract.size(); ++index) {
            const Value* value = record.find(contract[index].name);
            if (value == nullptr) {
                throw validation_error("row " + std::to_string(row) + " of '" + file.string() +
                                           "' lacks column '" + std::string(contract[index].name) + "'",
                                       Value::object_of({{"row", static_cast<std::int64_t>(row)},
                                                         {"column", contract[index].name}}));
            }
            append(table.columns[index], *value, contract[index], row);
        }
        ++row;
    }
    return table;
}

}  // namespace wsim::engine
