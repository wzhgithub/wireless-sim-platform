// Loading a run's Materialized IR directory: verification before decoding, decoding by mirror.
#include <filesystem>
#include <fstream>
#include <iterator>
#include <string>

#include "errors.hpp"
#include "ir_decoders.hpp"
#include "ir_loader.hpp"
#include "sha256.hpp"
#include "test_support.hpp"

namespace {

using namespace wsim_test;
using wsim::engine::IrStore;
using wsim::engine::engine_error_code::kUnsupported;
using wsim::engine::engine_error_code::kValidation;

/// A run directory holding one per_lookup_table artifact: its Parquet file, a mirror, and the map.
struct IrDirectory {
    std::filesystem::path dir;

    explicit IrDirectory(const std::filesystem::path& parent)
        : dir(parent / "ir") {
        std::filesystem::create_directories(dir);
        // The "Parquet" file stands in for the canonical file: the loader only hashes it here.
        write("0000.parquet", "canonical bytes of the artifact");
        write_map();
    }

    void write(const std::string& name, const std::string& text) {
        std::ofstream(dir / name, std::ios::trunc) << text;
    }

    std::filesystem::path mirror() const { return dir / "0000.jsonl"; }

    std::string canonical_digest() const {
        std::ifstream in(dir / "0000.parquet");
        const std::string bytes{std::istreambuf_iterator<char>(in), std::istreambuf_iterator<char>()};
        return wsim::engine::sha256_hex(bytes);
    }

    void write_map(const std::string& declared_digest = "", bool with_mirror = true) {
        const std::string digest =
            declared_digest.empty() ? canonical_digest() : declared_digest;
        write("ir_map.json",
              R"({"format": "wsim-engine-ir-map/1", "ir": [{"ir_id": "per_lookup_table:0123456789abcdef",)"
              R"( "kind": "per_lookup_table", "ir_schema_version": "1.0", "artifact_sha256": ")" +
                  digest + R"(", "path": "0000.parquet", "portable_path": )" +
                  (with_mirror ? R"("0000.jsonl")" : "null") + "}]}");
    }
};

const std::string kMirror =  // three rows of a complete 1 x 3 PER grid
    R"({"format": "wsim-materialized-ir-jsonl/1", "ir_kind": "per_lookup_table", "ir_schema_version": "1.0", "columns": ["mcs", "snr_db", "per"]})" "\n"
    R"({"mcs": 0, "snr_db": 0.0, "per": 0.9})" "\n"
    R"({"mcs": 0, "snr_db": 10.0, "per": 0.2})" "\n"
    R"({"mcs": 0, "snr_db": 20.0, "per": 0.0})" "\n";

WSIM_TEST(ir_store_loads_an_artifact_through_its_mirror) {
    const auto parent = std::filesystem::temp_directory_path() / "wsim-ir-loader-ok";
    std::filesystem::remove_all(parent);
    IrDirectory layout(parent);
    layout.write("0000.jsonl", kMirror);
    const IrStore store = IrStore::load(layout.dir, nullptr);
    CHECK_EQ(store.size(), std::size_t{1});
    // Found under its own id, of the declared kind, with the decoded rows.
    const auto* artifact = store.find("per_lookup_table:0123456789abcdef");
    CHECK(artifact != nullptr);
    CHECK_EQ(artifact->info.kind, wsim::engine::IrKind::PerLookupTable);
    CHECK_EQ(artifact->info.artifact_sha256, layout.canonical_digest());
    CHECK_EQ(artifact->table.row_count(), std::size_t{3});
    CHECK_EQ(store.of_kind(wsim::engine::IrKind::PerLookupTable).size(), std::size_t{1});
    CHECK(store.find("per_lookup_table:ffffffffffffffff") == nullptr);
    CHECK(store.of_kind(wsim::engine::IrKind::AntennaGainGrid).empty());
    std::filesystem::remove_all(parent);
}

WSIM_TEST(ir_store_refuses_an_artifact_that_does_not_match_its_digest) {
    const auto parent = std::filesystem::temp_directory_path() / "wsim-ir-loader-digest";
    std::filesystem::remove_all(parent);
    IrDirectory layout(parent);
    layout.write("0000.jsonl", kMirror);
    layout.write_map(std::string(64, '0'));  // declared digest: all zeros
    CHECK_THROWS_CODE(IrStore::load(layout.dir, nullptr), kValidation);
    std::filesystem::remove_all(parent);
}

WSIM_TEST(ir_store_needs_a_mirror_when_it_has_no_parquet_reader) {
    const auto parent = std::filesystem::temp_directory_path() / "wsim-ir-loader-mirror";
    std::filesystem::remove_all(parent);
    IrDirectory layout(parent);
    // No decoder, and a map that promises no mirror: the Parquet file cannot be read.
    layout.write_map("", false);
    CHECK_THROWS_CODE(IrStore::load(layout.dir, nullptr), kUnsupported);
    // A mirror that is promised but missing is a validation error, not something to fall back from.
    layout.write_map();
    CHECK_THROWS_CODE(IrStore::load(layout.dir, nullptr), kValidation);
    // With the mirror in place the artifact loads without any Parquet reader.
    layout.write("0000.jsonl", kMirror);
    CHECK_NO_THROW(IrStore::load(layout.dir, nullptr));
    std::filesystem::remove_all(parent);
}

WSIM_TEST(ir_store_refuses_a_malformed_map) {
    const auto parent = std::filesystem::temp_directory_path() / "wsim-ir-loader-map";
    std::filesystem::remove_all(parent);
    IrDirectory layout(parent);
    layout.write("0000.jsonl", kMirror);
    const std::string map = "ir_map.json";
    layout.write(map, R"({"format": "wsim-engine-ir-map/1", "ir": [{"ir_id": "x", "kind": "per_lookup_table", "ir_schema_version": "9.0", "artifact_sha256": ")" + layout.canonical_digest() + R"(", "path": "0000.parquet", "portable_path": "0000.jsonl"}]})");
    CHECK_THROWS_CODE(IrStore::load(layout.dir, nullptr), kValidation);  // version 9.0
    layout.write(map, "not json");
    CHECK_THROWS_CODE(IrStore::load(layout.dir, nullptr), kValidation);
    layout.write(map, R"({"format": "another-map/1", "ir": []})");
    CHECK_THROWS_CODE(IrStore::load(layout.dir, nullptr), kValidation);
    // A path must stay inside the directory.
    layout.write(map, R"({"format": "wsim-engine-ir-map/1", "ir": [{"ir_id": "x", "kind": "per_lookup_table", "ir_schema_version": "1.0", "artifact_sha256": ")" + layout.canonical_digest() + R"(", "path": "../outside.parquet", "portable_path": null}]})");
    CHECK_THROWS_CODE(IrStore::load(layout.dir, nullptr), kValidation);
    std::filesystem::remove_all(parent);
}

WSIM_TEST(ir_store_refuses_a_mirror_that_is_not_the_declared_kind) {
    const auto parent = std::filesystem::temp_directory_path() / "wsim-ir-loader-kind";
    std::filesystem::remove_all(parent);
    IrDirectory layout(parent);
    // The mirror says antenna_gain_grid while the map says per_lookup_table.
    layout.write("0000.jsonl",
                 R"({"format": "wsim-materialized-ir-jsonl/1", "ir_kind": "antenna_gain_grid", "ir_schema_version": "1.0", "columns": ["theta_deg", "phi_deg", "gain_db"]})" "\n"
                 R"({"theta_deg": 0.0, "phi_deg": 0.0, "gain_db": 1.0})" "\n");
    CHECK_THROWS_CODE(IrStore::load(layout.dir, nullptr), kValidation);
    std::filesystem::remove_all(parent);
}

}  // namespace
