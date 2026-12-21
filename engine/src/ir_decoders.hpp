// Access to the Parquet Materialized IR decoder a build may carry.
#pragma once

#include <memory>

#include "ir_readers.hpp"

namespace wsim::engine {

/// The decoder of canonical Parquet Materialized IR files, or `nullptr` when this engine build
/// has no Parquet reader (`WSIM_WITH_PARQUET=OFF`) and needs the JSON-lines mirror instead.
std::unique_ptr<IrTableDecoder> make_parquet_ir_decoder();

}  // namespace wsim::engine
