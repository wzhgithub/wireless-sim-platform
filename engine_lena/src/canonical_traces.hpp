// canonical_traces.hpp — the three traces a run writes, in the form the platform reads them.
//
// Every trace is held by the platform to a canonical Arrow schema (wsim/runtime/trace.py and
// wsim/engine_lena/results.py), field metadata included. Each ``k...ArrowSchema`` below is that
// schema as Arrow's own stream writer serializes it, in base64: the form in which a Parquet file
// stores it under the key "ARROW:schema", and the form Arrow restores it from when it reads. The
// file's own metadata is attached to the schema before it is serialized, because that is where
// Arrow reads a table's metadata back from: a reader of the file must see which kind of trace it
// holds. The column lists beside the schemas are the same schema as Parquet columns, in the same
// order.
//
// tests/test_engine_lena regenerates each schema from the platform's definition and compares it
// with what is written here, so the two cannot drift apart unnoticed.

#pragma once

#include <map>
#include <string>
#include <vector>

#include "parquet_writer.hpp"

namespace wsim_lena::canonical {

inline const std::vector<parquet::Column>& packet_columns() {
  static const std::vector<parquet::Column> columns = {
    {"flow_id", parquet::ColumnType::Utf8, false},
    {"flow_packet_id", parquet::ColumnType::Utf8, false},
    {"hop_id", parquet::ColumnType::Int32, false},
    {"transmission_id", parquet::ColumnType::Utf8, false},
    {"attempt_id", parquet::ColumnType::Int32, false},
    {"sim_time_s", parquet::ColumnType::Double, false},
    {"src_node_id", parquet::ColumnType::Utf8, false},
    {"src_interface_id", parquet::ColumnType::Utf8, false},
    {"dst_node_id", parquet::ColumnType::Utf8, false},
    {"dst_interface_id", parquet::ColumnType::Utf8, false},
    {"delivered_hop", parquet::ColumnType::Boolean, false},
    {"delivered_e2e", parquet::ColumnType::Boolean, false},
    {"rx_power_dbm", parquet::ColumnType::Double, true},
    {"interference_dbm", parquet::ColumnType::Double, true},
    {"noise_dbm", parquet::ColumnType::Double, true},
    {"effective_sinr_db", parquet::ColumnType::Double, true},
    {"per", parquet::ColumnType::Double, true},
    {"failure_reason", parquet::ColumnType::Utf8, true},
    {"rng_stream_id", parquet::ColumnType::Utf8, false},
  };
  return columns;
}

inline const char kPacketTraceArrowSchema[] =
    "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"
    "AAAAAAQABAAEAAAAAAAAAA==";

inline const std::vector<parquet::Column>& event_columns() {
  static const std::vector<parquet::Column> columns = {
    {"event_seq", parquet::ColumnType::Int64, false},
    {"sim_time_s", parquet::ColumnType::Double, false},
    {"event_kind", parquet::ColumnType::Utf8, false},
    {"target_id", parquet::ColumnType::Utf8, false},
    {"payload_json", parquet::ColumnType::Utf8, false},
  };
  return columns;
}

inline const char kEventTraceArrowSchema[] =
    "/////0gCAAAQAAAAAAAKAA4ABgAFAAgACgAAAAABBAAQAAAAAAAKAAwAAAAEAAgACgAAAKwAAAAEAAAAAwAAAHAAAAA8AAAA"
    "BAAAAHz+//8QAAAABAAAAAMAAAAxLjAAGQAAAHdzaW0udHJhY2Vfc2NoZW1hX3ZlcnNpb24AAACw/v//GAAAAAQAAAALAAAA"
    "ZXZlbnRfdHJhY2UADwAAAHdzaW0udHJhY2Vfa2luZADg/v//HAAAAAQAAAAOAAAAd3NpbS1ydW4tdHJhY2UAAAsAAAB3c2lt"
    "LmZvcm1hdAAFAAAAMAEAALQAAABsAAAAOAAAAAQAAAD0/v//AAAABRAAAAAgAAAABAAAAAAAAAAMAAAAcGF5bG9hZF9qc29u"
    "AAAAANT///8k////AAAABRAAAAAgAAAABAAAAAAAAAAJAAAAdGFyZ2V0X2lkAAAABAAEAAQAAABU////AAAABRAAAAAgAAAA"
    "BAAAAAAAAAAKAAAAZXZlbnRfa2luZAAABAAGAAQAAAAAABIAGAAIAAAABwAMAAAAEAAUABIAAAAAAAADFAAAAFQAAAAIAAAA"
    "GAAAAAAAAAAKAAAAc2ltX3RpbWVfcwAAAQAAAAwAAAAIAAwABAAIAAgAAAAQAAAABAAAAAEAAABzAAAABAAAAHVuaXQAAAYA"
    "CAAGAAYAAAAAAAIAEAAUAAgAAAAHAAwAAAAQABAAAAAAAAACEAAAACQAAAAEAAAAAAAAAAkAAABldmVudF9zZXEAAAAIAAwA"
    "CAAHAAgAAAAAAAABQAAAAA==";

inline const std::vector<parquet::Column>& prb_columns() {
  static const std::vector<parquet::Column> columns = {
    {"slot_index", parquet::ColumnType::Int64, false},
    {"node_id", parquet::ColumnType::Utf8, false},
    {"link_direction", parquet::ColumnType::Utf8, false},
    {"start_prb", parquet::ColumnType::Int64, false},
    {"prb_count", parquet::ColumnType::Int64, false},
  };
  return columns;
}

inline const char kPrbTraceArrowSchema[] =
    "/////ygDAAAQAAAAAAAKAA4ABgAFAAgACgAAAAABBAAQAAAAAAAKAAwAAAAEAAgACgAAAKwAAAAEAAAAAwAAAHAAAAA8AAAA"
    "BAAAAGT9//8QAAAABAAAAAMAAAAxLjAAGQAAAHdzaW0udHJhY2Vfc2NoZW1hX3ZlcnNpb24AAACY/f//GAAAAAQAAAAJAAAA"
    "cHJiX3RyYWNlAAAADwAAAHdzaW0udHJhY2Vfa2luZADI/f//HAAAAAQAAAAOAAAAd3NpbS1ydW4tdHJhY2UAAAsAAAB3c2lt"
    "LmZvcm1hdAAFAAAA0AEAAFQBAADkAAAAdAAAAAQAAABW/v//AAAAAhQAAABUAAAACAAAABgAAAAAAAAACQAAAHByYl9jb3Vu"
    "dAAAAAEAAAAEAAAARP7//xwAAAAEAAAADQAAAGRpbWVuc2lvbmxlc3MAAAAEAAAAdW5pdAAAAAA8/v//AAAAAUAAAADC/v//"
    "AAAAAhQAAABUAAAACAAAABgAAAAAAAAACQAAAHN0YXJ0X3ByYgAAAAEAAAAEAAAAsP7//xwAAAAEAAAADQAAAGRpbWVuc2lv"
    "bmxlc3MAAAAEAAAAdW5pdAAAAACo/v//AAAAAUAAAAAu////AAAABRQAAABcAAAACAAAABwAAAAAAAAADgAAAGxpbmtfZGly"
    "ZWN0aW9uAAABAAAABAAAACD///8cAAAABAAAAA0AAABkaW1lbnNpb25sZXNzAAAABAAAAHVuaXQAAAAABAAEAAQAAACa////"
    "AAAABRQAAABUAAAACAAAABQAAAAAAAAABwAAAG5vZGVfaWQAAQAAAAQAAACE////HAAAAAQAAAANAAAAZGltZW5zaW9ubGVz"
    "cwAAAAQAAAB1bml0AAAAAAQABgAEAAAAAAASABgACAAAAAcADAAAABAAFAASAAAAAAAAAhQAAABkAAAACAAAABgAAAAAAAAA"
    "CgAAAHNsb3RfaW5kZXgAAAEAAAAMAAAACAAMAAQACAAIAAAAHAAAAAQAAAANAAAAZGltZW5zaW9ubGVzcwAAAAQAAAB1bml0"
    "AAAAAAgADAAIAAcACAAAAAAAAAFAAAAA";

/// The file-level metadata of a canonical run trace, beside the schema.
inline std::map<std::string, std::string> trace_metadata(const char* kind) {
  return {{"wsim.format", "wsim-run-trace"},
          {"wsim.trace_kind", kind},
          {"wsim.trace_schema_version", "1.0"}};
}

inline constexpr char kPacketTraceKind[] = "packet_trace";
inline constexpr char kEventTraceKind[] = "event_trace";
inline constexpr char kPrbTraceKind[] = "prb_trace";

}  // namespace wsim_lena::canonical
