// parquet_writer.hpp — a small writer of Parquet files in the canonical form the platform reads.
//
// The platform reads a run's traces back with Apache Arrow and holds each to a canonical schema
// (wsim/runtime/trace.py), field metadata included. Arrow restores that schema from the
// "ARROW:schema" entry of a file's own metadata, so a writer that does not link Arrow has to do
// two things: store that entry, which canonical_traces.hpp carries for each trace exactly as the
// platform's definition of the schema produces it, and write the columns in Parquet's format —
// Thrift's compact protocol for the metadata, PLAIN encoding for the values, no compression.
//
// The file depends on the C++ standard library only. The engine image therefore needs no Arrow,
// which keeps it small and lets it build for linux/amd64 and linux/arm64 alike.
// tests/test_engine_lena compiles this file and reads what it writes with the platform's readers.

#pragma once

#include <cerrno>
#include <cstdint>
#include <iterator>
#include <cstdio>
#include <cstring>
#include <map>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

#include "protocol.hpp"

namespace wsim_lena::parquet {

/// The Arrow types a canonical trace is made of.
enum class ColumnType { Boolean, Int32, Int64, Double, Utf8 };

struct Column {
  std::string name;
  ColumnType type;
  bool optional;  // false: every row carries a value
};

/// One cell: a value of its column's type, or absent.
class Value {
 public:
  enum class Kind { Absent, Boolean, Int32, Int64, Double, Utf8 };

  Value() = default;
  Value(bool value) : kind_(Kind::Boolean), boolean_(value) {}
  Value(std::int32_t value) : kind_(Kind::Int32), integer_(value) {}
  Value(std::int64_t value) : kind_(Kind::Int64), integer_(value) {}
  Value(double value) : kind_(Kind::Double), number_(value) {}
  Value(std::string value) : kind_(Kind::Utf8), text_(std::move(value)) {}

  Kind kind() const { return kind_; }
  bool present() const { return kind_ != Kind::Absent; }
  bool boolean() const { return boolean_; }
  std::int64_t integer() const { return integer_; }
  double number() const { return number_; }
  const std::string& text() const { return text_; }

 private:
  Kind kind_ = Kind::Absent;
  bool boolean_ = false;
  std::int64_t integer_ = 0;
  double number_ = 0.0;
  std::string text_;
};

namespace thrift {

// Thrift compact protocol: the encoding of Parquet's metadata structures.

constexpr std::uint8_t kBooleanTrue = 1;
constexpr std::uint8_t kBooleanFalse = 2;
constexpr std::uint8_t kI32 = 5;
constexpr std::uint8_t kI64 = 6;
constexpr std::uint8_t kBinary = 8;
constexpr std::uint8_t kList = 9;
constexpr std::uint8_t kStruct = 12;

inline void put_byte(std::string& out, std::uint8_t value) {
  out += static_cast<char>(value);
}

inline void put_varint(std::string& out, std::uint64_t value) {
  while (value >= 0x80) {
    put_byte(out, static_cast<std::uint8_t>(value) | 0x80);
    value >>= 7;
  }
  put_byte(out, static_cast<std::uint8_t>(value));
}

inline void put_zigzag(std::string& out, std::int64_t value) {
  const auto bits = static_cast<std::uint64_t>(value);
  put_varint(out, (bits << 1) ^ static_cast<std::uint64_t>(value >> 63));
}

inline void put_binary(std::string& out, std::string_view value) {
  put_varint(out, value.size());
  out.append(value);
}

inline void put_u32_le(std::string& out, std::uint32_t value) {
  for (int shift = 0; shift < 32; shift += 8) {
    put_byte(out, static_cast<std::uint8_t>(value >> shift));
  }
}

/// Writes the fields of one Thrift struct, in any order of field id.
class StructWriter {
 public:
  explicit StructWriter(std::string& out) : out_(out) {}

  void i32(std::int16_t id, std::int32_t value) {
    begin(id, kI32);
    put_zigzag(out_, value);
  }

  void i64(std::int16_t id, std::int64_t value) {
    begin(id, kI64);
    put_zigzag(out_, value);
  }

  void boolean(std::int16_t id, bool value) { begin(id, value ? kBooleanTrue : kBooleanFalse); }

  void binary(std::int16_t id, std::string_view value) {
    begin(id, kBinary);
    put_binary(out_, value);
  }

  /// A list whose elements are 32-bit integers.
  void i32_list(std::int16_t id, const std::vector<std::int32_t>& values) {
    begin(id, kList);
    list_header(kI32, values.size());
    for (std::int32_t value : values) {
      put_zigzag(out_, value);
    }
  }

  /// A list whose elements are strings.
  void binary_list(std::int16_t id, const std::vector<std::string>& values) {
    begin(id, kList);
    list_header(kBinary, values.size());
    for (const std::string& value : values) {
      put_binary(out_, value);
    }
  }

  /// A list whose elements are structs. ``fill`` writes the fields of element ``index``.
  template <typename Fill>
  void struct_list(std::int16_t id, std::size_t size, Fill fill) {
    begin(id, kList);
    list_header(kStruct, size);
    for (std::size_t index = 0; index < size; ++index) {
      StructWriter element(out_);
      fill(index, element);
      element.stop();
    }
  }

  /// A member that is itself a struct. ``fill`` writes its fields.
  template <typename Fill>
  void structure(std::int16_t id, Fill fill) {
    begin(id, kStruct);
    StructWriter member(out_);
    fill(member);
    member.stop();
  }

  /// The end of the struct.
  void stop() { put_byte(out_, 0); }

 private:
  void begin(std::int16_t id, std::uint8_t type) {
    const std::int16_t delta = static_cast<std::int16_t>(id - last_id_);
    if (delta >= 1 && delta <= 15) {
      put_byte(out_, static_cast<std::uint8_t>((delta << 4) | type));
    } else {
      put_byte(out_, type);
      put_zigzag(out_, id);
    }
    last_id_ = id;
  }

  void list_header(std::uint8_t elementType, std::size_t size) {
    if (size < 15) {
      put_byte(out_, static_cast<std::uint8_t>((size << 4) | elementType));
    } else {
      put_byte(out_, static_cast<std::uint8_t>(0xf0 | elementType));
      put_varint(out_, size);
    }
  }

  std::string& out_;
  std::int16_t last_id_ = 0;
};

}  // namespace thrift

// Parquet's own enumerations, by their values in parquet.thrift.
namespace parquet_format {
constexpr std::int32_t kBoolean = 0;
constexpr std::int32_t kInt32 = 1;
constexpr std::int32_t kInt64 = 2;
constexpr std::int32_t kDouble = 5;
constexpr std::int32_t kByteArray = 6;
constexpr std::int32_t kRequired = 0;
constexpr std::int32_t kOptional = 1;
constexpr std::int32_t kUtf8 = 0;        // ConvertedType
constexpr std::int32_t kPlain = 0;       // Encoding
constexpr std::int32_t kRle = 3;         // Encoding
constexpr std::int32_t kUncompressed = 0;  // CompressionCodec
constexpr std::int32_t kDataPage = 0;    // PageType
}  // namespace parquet_format

inline std::int32_t physical_type(ColumnType type) {
  switch (type) {
    case ColumnType::Boolean:
      return parquet_format::kBoolean;
    case ColumnType::Int32:
      return parquet_format::kInt32;
    case ColumnType::Int64:
      return parquet_format::kInt64;
    case ColumnType::Double:
      return parquet_format::kDouble;
    case ColumnType::Utf8:
      return parquet_format::kByteArray;
  }
  return parquet_format::kByteArray;
}

namespace detail {

/// The values that are present, in PLAIN encoding.
inline std::string encode_values(ColumnType type, const std::vector<Value>& values) {
  std::string out;
  unsigned char bits = 0;
  int used = 0;
  for (const Value& value : values) {
    if (!value.present()) {
      continue;
    }
    switch (type) {
      case ColumnType::Boolean:
        if (value.boolean()) {
          bits = static_cast<unsigned char>(bits | (1U << used));
        }
        if (++used == 8) {
          out += static_cast<char>(bits);
          bits = 0;
          used = 0;
        }
        break;
      case ColumnType::Int32: {
        const auto raw = static_cast<std::uint32_t>(value.integer());
        thrift::put_u32_le(out, raw);
        break;
      }
      case ColumnType::Int64: {
        const auto raw = static_cast<std::uint64_t>(value.integer());
        for (int shift = 0; shift < 64; shift += 8) {
          thrift::put_byte(out, static_cast<std::uint8_t>(raw >> shift));
        }
        break;
      }
      case ColumnType::Double: {
        double number = value.number();
        std::uint64_t bits64 = 0;  // the IEEE 754 bits, written little-endian
        std::memcpy(&bits64, &number, sizeof bits64);
        for (int shift = 0; shift < 64; shift += 8) {
          thrift::put_byte(out, static_cast<std::uint8_t>(bits64 >> shift));
        }
        break;
      }
      case ColumnType::Utf8:
        thrift::put_u32_le(out, static_cast<std::uint32_t>(value.text().size()));
        out.append(value.text());
        break;
    }
  }
  if (type == ColumnType::Boolean && used > 0) {
    out += static_cast<char>(bits);
  }
  return out;
}

/// Which rows carry a value: one definition level per row, in RLE runs.
///
/// A run is a varint count with its low bit clear, followed by the level repeated in as many
/// bytes as its bit width needs (one, for a column that is either present or null). The other
/// kind of run, a bit-packed group of eight values, has the low bit set; it is not used here.
inline std::string encode_definition_levels(const std::vector<Value>& values) {
  std::string out;
  std::size_t index = 0;
  while (index < values.size()) {
    const bool present = values[index].present();
    std::size_t run = 1;
    while (index + run < values.size() && values[index + run].present() == present) {
      ++run;
    }
    thrift::put_varint(out, static_cast<std::uint64_t>(run) << 1);  // the count of an RLE run
    thrift::put_byte(out, present ? 1 : 0);
    index += run;
  }
  return out;
}

inline std::string encode_page(const Column& column, const std::vector<Value>& values) {
  std::string page;
  if (column.optional) {
    const std::string levels = encode_definition_levels(values);
    thrift::put_u32_le(page, static_cast<std::uint32_t>(levels.size()));  // as a V1 page needs
    page += levels;
  }
  page += encode_values(column.type, values);
  return page;
}

inline std::string encode_page_header(const std::string& page, std::size_t num_values) {
  std::string out;
  thrift::StructWriter header(out);
  header.i32(1, parquet_format::kDataPage);  // type
  header.i32(2, static_cast<std::int32_t>(page.size()));  // uncompressed_page_size
  header.i32(3, static_cast<std::int32_t>(page.size()));  // compressed_page_size
  header.structure(5, [&](thrift::StructWriter& data_page) {
    data_page.i32(1, static_cast<std::int32_t>(num_values));  // num_values
    data_page.i32(2, parquet_format::kPlain);                // encoding
    data_page.i32(3, parquet_format::kRle);                  // definition_level_encoding
    data_page.i32(4, parquet_format::kRle);                  // repetition_level_encoding
  });
  header.stop();
  return out;
}

}  // namespace detail

/// A column table on its way to a Parquet file: the columns and their rows.
class Table {
 public:
  explicit Table(std::vector<Column> columns) : columns_(std::move(columns)) {
    if (columns_.empty()) {
      throw std::invalid_argument("a Parquet table needs at least one column");
    }
    cells_.resize(columns_.size());
  }

  const std::vector<Column>& columns() const { return columns_; }
  std::size_t rows() const { return rows_; }

  /// Add one row. It must hold exactly one cell for each column.
  void append(std::vector<Value> row) {
    if (row.size() != columns_.size()) {
      throw std::invalid_argument("a row holds " + std::to_string(row.size()) + " cells for " +
                                  std::to_string(columns_.size()) + " columns");
    }
    for (std::size_t index = 0; index < row.size(); ++index) {
      cells_[index].push_back(std::move(row[index]));
    }
    ++rows_;
  }

  /// Write the table to ``path`` as one row group of uncompressed PLAIN pages.
  ///
  /// ``arrow_schema_base64`` is the platform's Arrow schema of this trace, as the base64 text
  /// Arrow itself stores, and ``metadata`` the file-level key/value metadata beside it. Throws
  /// std::runtime_error when the file cannot be written.
  void write(
      const std::string& path,
      std::string_view arrow_schema_base64,
      const std::map<std::string, std::string>& metadata) const {
    struct Chunk {
      std::int64_t data_page_offset = 0;
      std::int64_t total_size = 0;
    };
    std::string file = "PAR1";
    std::vector<Chunk> chunks;
    for (std::size_t index = 0; index < columns_.size(); ++index) {
      const std::string page = detail::encode_page(columns_[index], cells_[index]);
      const std::string header = detail::encode_page_header(page, rows_);
      Chunk chunk;
      chunk.data_page_offset = static_cast<std::int64_t>(file.size());
      chunk.total_size = static_cast<std::int64_t>(page.size() + header.size());
      file += header;
      file += page;
      chunks.push_back(chunk);
    }

    std::string footer;
    {
      thrift::StructWriter meta(footer);
      meta.i32(1, 2);  // version
      meta.struct_list(2, columns_.size() + 1, [&](std::size_t index, thrift::StructWriter& element) {
        if (index == 0) {  // the root of the schema
          element.binary(4, "schema");  // name
          element.i32(5, static_cast<std::int32_t>(columns_.size()));  // num_children
          return;
        }
        const Column& column = columns_[index - 1];
        element.i32(1, physical_type(column.type));  // type
        element.i32(3, column.optional ? parquet_format::kOptional : parquet_format::kRequired);
        element.binary(4, column.name);
        if (column.type == ColumnType::Utf8) {
          element.i32(6, parquet_format::kUtf8);  // converted_type
        }
      });
      meta.i64(3, static_cast<std::int64_t>(rows_));  // num_rows
      std::int64_t total_bytes = 0;
      for (const Chunk& chunk : chunks) {
        total_bytes += chunk.total_size;
      }
      meta.struct_list(4, 1, [&](std::size_t, thrift::StructWriter& group) {
        group.struct_list(1, columns_.size(), [&](std::size_t index, thrift::StructWriter& column) {
          const Column& definition = columns_[index];
          const Chunk& chunk = chunks[index];
          column.i64(2, chunk.data_page_offset);  // file_offset
          column.structure(3, [&](thrift::StructWriter& about) {  // meta_data
            about.i32(1, physical_type(definition.type));  // type
            about.i32_list(2, {parquet_format::kPlain, parquet_format::kRle});  // encodings
            about.binary_list(3, {definition.name});  // path_in_schema
            about.i32(4, parquet_format::kUncompressed);  // codec
            about.i64(5, static_cast<std::int64_t>(rows_));  // num_values
            about.i64(6, chunk.total_size);                // total_uncompressed_size
            about.i64(7, chunk.total_size);                // total_compressed_size
            about.i64(9, chunk.data_page_offset);          // data_page_offset
          });
        });
        group.i64(2, total_bytes);                      // total_byte_size
        group.i64(3, static_cast<std::int64_t>(rows_));  // num_rows
      });
      std::map<std::string, std::string> entries(metadata);
      // Arrow stores its schema in this entry as base64 text and decodes it when it reads.
      entries.emplace("ARROW:schema", std::string(arrow_schema_base64));
      meta.struct_list(5, entries.size(), [&](std::size_t index, thrift::StructWriter& entry) {
        auto position = entries.begin();
        std::advance(position, index);
        entry.binary(1, position->first);   // key
        entry.binary(2, position->second);  // value
      });
      meta.binary(6, "wsim-lena-runner parquet-writer/1");  // created_by
      meta.stop();
    }
    file += footer;
    thrift::put_u32_le(file, static_cast<std::uint32_t>(footer.size()));
    file += "PAR1";

    std::FILE* output = std::fopen(path.c_str(), "wb");
    if (output == nullptr) {
      throw std::runtime_error("cannot open '" + path + "' for writing: " + std::strerror(errno));
    }
    const std::size_t written = std::fwrite(file.data(), 1, file.size(), output);
    const bool failed = written != file.size() || std::fflush(output) != 0;
    std::fclose(output);
    if (failed) {
      throw std::runtime_error("cannot write '" + path + "'");
    }
  }

 private:
  std::vector<Column> columns_;
  std::vector<std::vector<Value>> cells_;
  std::size_t rows_ = 0;
};

}  // namespace wsim_lena::parquet
