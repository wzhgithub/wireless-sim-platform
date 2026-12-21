#include "ir_decoders.hpp"

#include "build_info.hpp"
#include "ns3_runtime.hpp"

namespace wsim::engine {

#if WSIM_HAS_PARQUET
// Defined by the Arrow/Parquet backend in src/parquet/ir_parquet.cpp.
#else
std::unique_ptr<IrTableDecoder> make_parquet_ir_decoder() { return nullptr; }
#endif

#if WSIM_HAS_NS3
// Defined by the ns-3 backend in src/ns3/ns3_runtime.cpp.
#else
std::unique_ptr<Ns3Runtime> make_ns3_runtime(const BuiltScenario& /* scenario */,
                                            std::int64_t /* seed */) {
    return nullptr;
}
#endif

}  // namespace wsim::engine
