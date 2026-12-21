// Dual graph: Logical Links route, Interference Coupling is pruned independently (ADR-0004).
#include <string>

#include "dual_graph.hpp"
#include "test_support.hpp"

namespace {

using namespace wsim::engine;

/// 0 dBi everywhere.
class Isotropic final : public AntennaGain {
  public:
    double gain_db(double, double) const override { return 0.0; }
};

const Isotropic kIsotropic;

/// Free-space-like loss so that numbers in the tests are easy to reason about: 60 dB at 100 m,
/// doubling with the square of the distance (exponent 2, reference 1 m).
class InverseSquare final : public PathLoss {
  public:
    double path_loss_db(double distance_m, double) const override {
        return 20.0 * std::log10(std::max(distance_m, 1.0));
    }
};

RadioView radio(std::size_t node, const char* node_id, const char* interface_id, Vec3 position,
                double center_hz, double tx_power_dbm) {
    RadioView view;
    view.node_index = node;
    view.node_id = node_id;
    view.interface_id = interface_id;
    view.position = position;
    view.tx_power_dbm = tx_power_dbm;
    view.band_center_hz = center_hz;
    view.bandwidth_hz = 20.0e6;
    view.antenna = &kIsotropic;
    return view;
}

const Vec3 kOrigin;
const Vec3 kFarAway{1000.0, 0.0, 0.0};

/// A Logical Link between two nodes' `rf0` interfaces.
LogicalLinkSpec link(const char* link_id, const char* src_node, const char* dst_node) {
    LogicalLinkSpec spec;
    spec.link_id = link_id;
    spec.src_node_id = src_node;
    spec.src_interface_id = "rf0";
    spec.dst_node_id = dst_node;
    spec.dst_interface_id = "rf0";
    return spec;
}

std::vector<RadioView> three_cochannel_radios() {
    return {
        radio(0, "a", "rf0", kOrigin, 2.4e9, 20.0),
        radio(1, "b", "rf0", Vec3{100.0, 0.0, 0.0}, 2.4e9, 20.0),
        radio(2, "c", "rf0", Vec3{0.0, 100.0, 0.0}, 2.4e9, 20.0),
    };
}

/// Noise over 20 MHz at -174 dBm/Hz and a 5 dB noise figure is about -96 dBm.
constexpr double kNoiseFigureDb = 5.0;
constexpr double kAmbientDbmHz = -174.0;

WSIM_TEST(interference_coupling_needs_no_logical_link) {
    // Three co-channel radios with no Logical Link between any of them: each still disturbs the
    // others, because coupling is a physical property and not a topology one.
    InterferenceCouplingGraph coupling;
    coupling.rebuild(three_cochannel_radios(), InverseSquare(), InterferencePruning{},
                     kNoiseFigureDb, kAmbientDbmHz);
    CHECK_EQ(coupling.edge_count(), std::size_t{6});  // every ordered pair of distinct nodes
    CHECK_EQ(coupling.evaluated_pairs(), std::size_t{6});
    CHECK_EQ(coupling.couplers_of(0).size(), std::size_t{2});
    // 20 dBm over 100 m (40 dB loss): -20 dBm, far above the -96 dBm noise floor.
    CHECK_NEAR(coupling.couplers_of(1)[0].interference_dbm, -20.0, 1e-6);
}

WSIM_TEST(lowering_the_in_threshold_adds_distant_couplings) {
    std::vector<RadioView> radios = three_cochannel_radios();
    // Everyone transmits -20 dBm. The a-b pairs (100 m, 40 dB of loss) deliver -60 dBm, 36 dB
    // above the -96 dBm noise; the pairs with c (1 km, 60 dB of loss) deliver -80 dBm, 16 dB
    // above it.
    radios[2].position = kFarAway;
    for (RadioView& view : radios) {
        view.tx_power_dbm = -20.0;
    }
    InterferencePruning strict;
    strict.min_i_over_n_db = 30.0;
    InterferenceCouplingGraph coupling;
    coupling.rebuild(radios, InverseSquare(), strict, kNoiseFigureDb, kAmbientDbmHz);
    CHECK_EQ(coupling.edge_count(), std::size_t{2});  // only a <-> b
    CHECK_EQ(coupling.evaluated_pairs(), std::size_t{6});  // every pair was still evaluated

    InterferencePruning lenient;
    lenient.min_i_over_n_db = 10.0;
    coupling.rebuild(radios, InverseSquare(), lenient, kNoiseFigureDb, kAmbientDbmHz);
    CHECK_EQ(coupling.edge_count(), std::size_t{6});  // the distant radio now couples too
}

WSIM_TEST(coupling_pruning_applies_every_policy_filter) {
    std::vector<RadioView> radios = three_cochannel_radios();
    radios[2].band_center_hz = 5.8e9;  // no spectrum shared with the other two

    InterferencePruning policy;
    policy.require_band_overlap = true;
    InterferenceCouplingGraph coupling;
    coupling.rebuild(radios, InverseSquare(), policy, kNoiseFigureDb, kAmbientDbmHz);
    CHECK_EQ(coupling.edge_count(), std::size_t{2});

    // Waiving band overlap evaluates the pair but cannot couple it: none of the transmitter's
    // power lands inside the receiver's band.
    policy.require_band_overlap = false;
    coupling.rebuild(radios, InverseSquare(), policy, kNoiseFigureDb, kAmbientDbmHz);
    CHECK_EQ(coupling.edge_count(), std::size_t{2});
    CHECK_EQ(coupling.evaluated_pairs(), std::size_t{6});

    // A received-power floor and a range bound each remove the remaining couplings.
    radios[2].band_center_hz = 2.4e9;
    policy.require_band_overlap = true;
    policy.min_rx_interference_dbm = -10.0;
    coupling.rebuild(radios, InverseSquare(), policy, kNoiseFigureDb, kAmbientDbmHz);
    CHECK_EQ(coupling.edge_count(), std::size_t{0});
    policy.min_rx_interference_dbm.reset();
    policy.max_distance_m = 50.0;
    coupling.rebuild(radios, InverseSquare(), policy, kNoiseFigureDb, kAmbientDbmHz);
    CHECK_EQ(coupling.edge_count(), std::size_t{0});
}

WSIM_TEST(a_partial_band_overlap_couples_only_the_shared_spectrum) {
    std::vector<RadioView> radios = three_cochannel_radios();
    // The transmitter is 40 MHz wide and overlaps only the upper half of the receiver's band.
    radios[0].bandwidth_hz = 40.0e6;
    CHECK_NEAR(in_band_fraction(radios[0], radios[1]), 0.5, 1e-12);
    InterferenceCouplingGraph coupling;
    coupling.rebuild(radios, InverseSquare(), InterferencePruning{}, kNoiseFigureDb, kAmbientDbmHz);
    // -20 dBm over the whole band, half of it in band: -23 dBm.
    CHECK_NEAR(coupling.couplers_of(1)[0].interference_dbm, -20.0 + 10.0 * std::log10(0.5), 1e-6);
    CHECK(!bands_overlap(radios[0], radio(9, "x", "rf0", kOrigin, 5.8e9, 20.0)));
}

WSIM_TEST(out_of_service_radios_neither_couple_nor_receive) {
    std::vector<RadioView> radios = three_cochannel_radios();
    radios[1].available = false;  // failed or asleep
    radios[2].receive_capable = false;  // a transmit-only stack has no receiver
    InterferenceCouplingGraph coupling;
    coupling.rebuild(radios, InverseSquare(), InterferencePruning{}, kNoiseFigureDb, kAmbientDbmHz);
    CHECK_EQ(coupling.edge_count(), std::size_t{1});  // only a -> c survives
    CHECK(coupling.couplers_of(1).empty());
    CHECK(coupling.couplers_of(2).empty());
}

WSIM_TEST(logical_links_route_over_the_fewest_hops) {
    std::vector<RadioView> radios = {
        radio(0, "a", "rf0", kOrigin, 2.4e9, 20.0),      radio(1, "b", "rf0", kOrigin, 2.4e9, 20.0),
        radio(2, "c", "rf0", kOrigin, 2.4e9, 20.0),      radio(3, "d", "rf0", kOrigin, 2.4e9, 20.0),
    };
    // a - b - c - d, plus a shortcut a - c. Links are given sorted by link_id.
    const std::vector<LogicalLinkSpec> links = {
        link("a-b", "a", "b"), link("a-c", "a", "c"), link("b-c", "b", "c"), link("c-d", "c", "d"),
    };
    LogicalGraph graph;
    graph.rebuild(links, radios);
    CHECK_EQ(graph.up_count(), std::size_t{4});
    const auto route = graph.route(0, 3);
    CHECK_EQ(route.size(), std::size_t{2});  // a - c - d, not a - b - c - d
    CHECK_EQ(route[0], std::size_t{1});
    CHECK_EQ(route[1], std::size_t{3});
    CHECK(graph.route(3, 0).empty());   // links are directed
    CHECK(graph.route(0, 0).empty());
    CHECK(graph.route(0, 2) == std::vector<std::size_t>({1}));
}

WSIM_TEST(a_retuned_radio_takes_its_links_out_of_service) {
    std::vector<RadioView> radios = {
        radio(0, "a", "rf0", kOrigin, 2.4e9, 20.0),
        radio(1, "b", "rf0", kOrigin, 5.8e9, 20.0),
        radio(2, "c", "rf0", kOrigin, 2.4e9, 20.0),
    };
    const std::vector<LogicalLinkSpec> links = {link("a-b", "a", "b"), link("a-c", "a", "c")};
    LogicalGraph graph;
    graph.rebuild(links, radios);
    CHECK_EQ(graph.up_count(), std::size_t{1});  // a-b shares no spectrum
    radios[1].band_center_hz = 2.4e9;            // the radio.center_freq_hz knob
    graph.rebuild(links, radios);
    CHECK_EQ(graph.up_count(), std::size_t{2});
    radios[2].available = false;                 // node.sleep or a fault
    graph.rebuild(links, radios);
    CHECK_EQ(graph.up_count(), std::size_t{1});
}

}  // namespace
