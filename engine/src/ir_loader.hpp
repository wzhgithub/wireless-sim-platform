// Loading Materialized IR files for one run.
//
// The Python adapter ships a run's Materialized IR as a directory:
//
//   ir_map.json   one entry per artifact: ir_id, kind, ir_schema_version, artifact_sha256 and
//                 the file names below, relative to this directory
//   NNNN.parquet  the canonical file; its sha256 is artifact_sha256
//   NNNN.jsonl    the portable mirror of the same rows, when the adapter was asked for one
//
// `IrStore::load` verifies the digest of every canonical file before anything is decoded, so a
// truncated or tampered artifact never reaches the runtime. Which file is *decoded* depends on
// the build: one with a Parquet decoder reads the canonical file, any other reads the mirror.
#pragma once

#include <filesystem>
#include <map>
#include <optional>
#include <string>
#include <string_view>
#include <vector>

#include "ir_readers.hpp"

namespace wsim::engine {

/// What `ir_map.json` declares about one artifact, plus where its files live.
struct IrArtifactInfo {
    std::string ir_id;
    IrKind kind = IrKind::AntennaGainGrid;
    std::string ir_schema_version;
    std::string artifact_sha256;
    std::filesystem::path path;             // the canonical (Parquet) file
    std::optional<std::filesystem::path> portable_path;  // the JSON-lines mirror, if any
};

/// A declared artifact together with its decoded, validated table.
struct IrArtifact {
    IrArtifactInfo info;
    IrTable table;
};

/// The Materialized IR artifacts of one run, addressable by `ir_id`.
class IrStore {
  public:
    /// Read `<dir>/ir_map.json`, verify and decode every artifact it lists.
    /// `parquet_decoder` decodes canonical files; when it is null, an artifact needs a mirror.
    /// @throws EngineError `ENGINE_VALIDATION_ERROR` for a malformed map, an unreadable file, a
    /// digest mismatch or an invalid IR; `ENGINE_UNSUPPORTED` when a Parquet-only artifact cannot
    /// be decoded by this build.
    static IrStore load(const std::filesystem::path& dir, const IrTableDecoder* parquet_decoder);

    std::size_t size() const noexcept { return artifacts_.size(); }
    /// `nullptr` when no artifact has that id.
    const IrArtifact* find(std::string_view ir_id) const;
    /// Artifacts of `kind`, sorted by `ir_id`.
    std::vector<const IrArtifact*> of_kind(IrKind kind) const;

  private:
    std::map<std::string, IrArtifact, std::less<>> artifacts_;
};

/// Decodes the JSON-lines portable mirror: a header line naming the format, kind, schema version
/// and columns, then one JSON object per row. Values are checked against the column contract of
/// the kind, so a mirror can never introduce a column or a type the canonical format lacks.
class JsonlIrDecoder final : public IrTableDecoder {
  public:
    std::string_view format_name() const noexcept override { return "jsonl"; }
    IrTable decode(const std::filesystem::path& file, IrKind kind) const override;
};

}  // namespace wsim::engine
