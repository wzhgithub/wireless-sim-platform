// MAC primitives: the protocol stack mounted on a Radio Interface.
//
// All three transmit as soon as their discipline allows and differ in discipline only:
// `mac.tdma.v1` starts transmissions on slot boundaries, `mac.csma.v1` defers while another
// transmitter of its coupling set is on the air, and `mac.tx_only.v1` has no receiver at all,
// which is the only stack a JAMMER node may mount.
#include "primitive_support.hpp"

namespace wsim::engine::primitives {
namespace {

MacCapabilities read_capabilities(const json::Value& params, std::string_view timing_key,
                                  double default_timing_s, bool receive_capable,
                                  bool slot_aligned_tx, bool senses_medium) {
    const json::Value* timing = params.find(timing_key);
    return MacCapabilities{receive_capable, slot_aligned_tx, senses_medium,
                           timing == nullptr ? default_timing_s : timing->as_number()};
}

class TdmaMac final : public TaggedModel, public MacBehavior {
  public:
    explicit TdmaMac(const json::Value& params)
        : TaggedModel("mac.tdma.v1"),
          capabilities_(read_capabilities(params, "slot_duration_s", kDefaultSlotS,
                                          /* receive_capable */ true, /* slot_aligned_tx */ true,
                                          /* senses_medium */ false)) {}

    MacCapabilities capabilities() const noexcept override { return capabilities_; }

  private:
    static constexpr double kDefaultSlotS = 0.001;
    MacCapabilities capabilities_;
};

constexpr std::string_view kTdmaSchema = R"JSON({
  "type": "object",
  "properties": {"slot_duration_s": {"type": "number", "exclusiveMinimum": 0.0}},
  "additionalProperties": false
})JSON";

WSIM_ENGINE_PRIMITIVE(registered_tdma, "mac.tdma.v1", PrimitiveCategory::Mac, TdmaMac,
                      kTdmaSchema);

class CsmaMac final : public TaggedModel, public MacBehavior {
  public:
    explicit CsmaMac(const json::Value& params)
        : TaggedModel("mac.csma.v1"),
          capabilities_(read_capabilities(params, "contention_window_s", kDefaultWindowS,
                                          /* receive_capable */ true, /* slot_aligned_tx */ false,
                                          /* senses_medium */ true)) {}

    MacCapabilities capabilities() const noexcept override { return capabilities_; }

  private:
    static constexpr double kDefaultWindowS = 0.0005;
    MacCapabilities capabilities_;
};

constexpr std::string_view kCsmaSchema = R"JSON({
  "type": "object",
  "properties": {"contention_window_s": {"type": "number", "exclusiveMinimum": 0.0}},
  "additionalProperties": false
})JSON";

WSIM_ENGINE_PRIMITIVE(registered_csma, "mac.csma.v1", PrimitiveCategory::Mac, CsmaMac,
                      kCsmaSchema);

class TxOnlyMac final : public TaggedModel, public MacBehavior {
  public:
    explicit TxOnlyMac(const json::Value& /* params */) : TaggedModel("mac.tx_only.v1") {}

    MacCapabilities capabilities() const noexcept override {
        return MacCapabilities{/* receive_capable */ false, /* slot_aligned_tx */ false,
                               /* senses_medium */ false, /* timing_granularity_s */ 0.0};
    }
};

constexpr std::string_view kTxOnlySchema = R"JSON({
  "type": "object",
  "additionalProperties": false
})JSON";

WSIM_ENGINE_PRIMITIVE(registered_tx_only, "mac.tx_only.v1", PrimitiveCategory::Mac, TxOnlyMac,
                      kTxOnlySchema);

}  // namespace
}  // namespace wsim::engine::primitives
