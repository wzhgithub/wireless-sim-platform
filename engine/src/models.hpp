// The behaviors an Engine Primitive exposes to the runtime.
//
// A primitive class implements `EngineModel` plus the role interface that belongs to its
// PrimitiveCategory. The runtime depends on these roles only, never on a concrete model, which is
// what lets a model slot be filled by a built-in primitive or by data read from a Materialized IR
// (for example an antenna gain grid) without the adjudication code knowing which one it got.
#pragma once

#include <optional>
#include <string_view>
#include <vector>

#include "topology.hpp"

namespace wsim::engine {

/// Base of every model a `ModelFactory` builds.
class EngineModel {
  public:
    virtual ~EngineModel() = default;
    virtual std::string_view primitive_id() const noexcept = 0;
    virtual std::string_view version() const noexcept = 0;
};

/// ANTENNA: gain in dBi towards a direction, given as (theta from +z, phi from +x) in degrees in
/// the node's local frame.
class AntennaGain {
  public:
    virtual ~AntennaGain() = default;
    virtual double gain_db(double theta_deg, double phi_deg) const = 0;
};

/// CHANNEL: path loss in dB between two endpoints `distance_m` apart on `frequency_hz`.
class PathLoss {
  public:
    virtual ~PathLoss() = default;
    virtual double path_loss_db(double distance_m, double frequency_hz) const = 0;

    /// Loss between two positions. A model that depends on the distance alone gets it from the
    /// distance form; one that also depends on where the endpoints are overrides this.
    virtual double path_loss_db_between(const Vec3& from, const Vec3& to,
                                        double frequency_hz) const {
        return path_loss_db(from.distance_to(to), frequency_hz);
    }

    /// True for a model that applies no loss of its own. Only such a model may accompany a
    /// MEASURED_LOSS_TRACE Radio Interface, whose trace must stay the only loss authority.
    virtual bool is_passthrough() const noexcept { return false; }
};

/// MAC: what the protocol stack mounted on a Radio Interface does with packets.
struct MacCapabilities {
    /// Runs a receiver. A transmit-only stack never adjudicates a reception.
    bool receive_capable;
    /// Transmissions start on slot boundaries (TDMA) instead of as soon as the radio is free.
    bool slot_aligned_tx;
    /// Defers while another transmitter in its coupling set is on the air (CSMA).
    bool senses_medium;
    /// Duration of one slot or contention window in seconds.
    double timing_granularity_s;
};

class MacBehavior {
  public:
    virtual ~MacBehavior() = default;
    virtual MacCapabilities capabilities() const noexcept = 0;
};

/// TRAFFIC: the instants at which a source emits packets inside `[start_s, stop_s)`.
class PacketSchedule {
  public:
    virtual ~PacketSchedule() = default;
    virtual std::vector<double> packet_times_s(double start_s, double stop_s) const = 0;
};

/// JAMMER: whether the waveform radiates at `time_s` inside its activation window.
class Waveform {
  public:
    virtual ~Waveform() = default;
    virtual bool is_radiating(double time_s, double start_s, std::optional<double> stop_s) const = 0;
};

/// FAULT: whether the rule has taken a node out of service at `time_s`.
class FaultRule {
  public:
    virtual ~FaultRule() = default;
    virtual bool node_failed(double time_s) const = 0;
};

/// MOBILITY: the scaffold runtime places nodes from the BuildPlan and supports static models.
class Mobility {
  public:
    virtual ~Mobility() = default;
    virtual bool is_static() const noexcept = 0;
};

}  // namespace wsim::engine
