"""``ControlPolicyPlugin`` examples: sensing, anti-jamming hopping, per-target MARL power.

Three reference policies show the three shapes a tick-batched control policy takes. All of them
are pure functions of the batch they are given — the views, the state the platform holds for them,
the ``Control Blackboard`` snapshot, their RNGs and their parameters — and keep nothing between
batches outside the state they return.

``SpectrumSensingPolicy`` — stage ``sensing``, ``centralized``
    Estimates, for every Radio Interface in its ``Control Scope``, whether the channel it listens
    on is jammed, and publishes the estimate to the ``Control Blackboard``. It writes no knob: it
    is the upstream half of a two-stage loop.

``AntiJammingHopPolicy`` — stage ``spectrum_control``, ``centralized``
    Reads those estimates *at the same virtual timestamp* and moves every co-channel Radio
    Interface in its scope onto a clear frequency — both ends of a link together, so the link
    survives. Its decisions take effect ``decision_delay_s`` (``Δt``) later.

``PerTargetMarlPowerPolicy`` — ``per_target``
    One power / MCS controller per Radio Interface, evaluated for the whole batch in a single
    vectorised pass over a fixed-weight network. It runs unchanged in ``in_process``,
    ``subprocess_ipc`` and ``shared_gpu_pool`` isolation.

Determinism: no policy reads a clock or an unseeded generator. The only random numbers are drawn
from the per-target sub-RNGs the platform injects.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import numpy as np

from wsim.contracts import (
    ControlAction,
    ControlExecutionMode,
    DeterministicRng,
    ExecutionIsolation,
    PluginKind,
    PluginManifest,
    SchemaValidationError,
    SimViewSnapshot,
    StagePlacement,
    sha256_canonical,
)
from wsim.contracts.protocols import ReadOnlyBlackboard
from wsim.gpu_pool import DeterministicMlp, stack_observations
from wsim.runtime import CENTRALIZED_STATE_KEY

#: ``plugin_id`` of each reference policy, for the manifest and the plugin registry.
SPECTRUM_SENSING = "plugins_examples.spectrum_sensing"
ANTI_JAMMING_HOP = "plugins_examples.anti_jamming_hop"
PER_TARGET_MARL_POWER = "plugins_examples.per_target_marl_power"
PLUGIN_VERSION = "1.0.0"
#: The ``Control Blackboard`` topic the sensing stage writes and the hop stage reads.
OCCUPANCY_TOPIC = "spectrum_occupancy"

CENTER_FREQ_KNOB = "radio.center_freq_hz"
TX_POWER_KNOB = "radio.tx_power_dbm"
MCS_KNOB = "radio.mcs"

#: Control knobs a MARL agent may choose from, as MCS indices.
MCS_CHOICES = 5
#: Seed of the fixed-weight network: the stand-in for a trained checkpoint.
NETWORK_SEED = 2_025_101
OBSERVABLES = ("sinr_db", "interference_dbm", "packet_error_ratio", "queue_depth")

DEPENDENCIES = {"requirements": ["numpy>=2.0"]}


def _number(params: Mapping[str, Any], name: str, default: float) -> float:
    value = params.get(name, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise SchemaValidationError(
            f"parameter '{name}' must be a number, found {value!r}",
            details={"reason": "invalid_parameter", "parameter": name},
        )
    return float(value)


def _central_state(target_states: Mapping[str, Any]) -> dict[str, Any]:
    """The one state a ``centralized`` policy is given; copied, never the platform's object."""
    return dict(target_states.get(CENTRALIZED_STATE_KEY, {}))


def _interface_views(
    target_views: Mapping[str, SimViewSnapshot],
) -> list[tuple[str, SimViewSnapshot]]:
    """``(target_id, view)`` of the Radio Interfaces of a batch, in target-id order."""
    return [(key, view) for key, view in target_views.items() if key.startswith("iface:")]


class SpectrumSensingPolicy:
    """``sensing`` stage: publishes a per-Radio-Interface jamming estimate to the blackboard.

    An interface is *jammed* when the interference of its most recent reception reaches the noise
    floor by ``jamming_i_over_n_db`` (``I/N`` in dB). The estimate names the band that was jammed —
    the channel the interface was operating on — so a later stage knows what to avoid.

    The engine reports the interference of the *most recent* reception and the *current* channel
    separately. Right after a hop the two refer to different channels, so a naive estimate would
    blame the new channel for interference measured on the old one. The policy therefore remembers
    each interface's channel from its previous batch and, when the channel has changed since,
    publishes a *stale* estimate that is not flagged as jammed: no reception on the new channel has
    been adjudicated yet.
    """

    def on_tick_batch(
        self,
        sim_time_s: float,
        target_views: dict[str, SimViewSnapshot],
        target_states: dict[str, Any],
        blackboard_in: ReadOnlyBlackboard,
        target_rngs: dict[str, DeterministicRng],
        params: dict[str, Any],
    ) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
        del blackboard_in, target_rngs  # sensing looks at the spectrum, not at other stages
        bandwidth_hz = _number(params, "bandwidth_hz", 20e6)
        margin_db = _number(params, "jamming_i_over_n_db", 0.0)
        state = _central_state(target_states)
        channels: dict[str, Any] = dict(state.get("channels", {}))
        estimates: dict[str, Any] = {}
        for target_id, view in _interface_views(target_views):
            metrics = view.node_metrics
            interference, noise = metrics.get("interference_dbm"), metrics.get("noise_dbm")
            i_over_n = None if interference is None or noise is None else interference - noise
            center_hz = metrics.get("center_freq_hz")
            previous_hz = channels.get(target_id)
            # Interference is that of the most recent reception; when the interface has changed
            # channel since the previous batch, that reception was on the old channel.
            stale = previous_hz is not None and center_hz is not None and previous_hz != center_hz
            jammed = not stale and i_over_n is not None and i_over_n >= margin_db
            channels[target_id] = center_hz
            estimates[target_id] = {
                OCCUPANCY_TOPIC: {
                    "observed_at_s": sim_time_s,
                    "center_freq_hz": center_hz,
                    "interference_dbm": interference,
                    "sinr_db": metrics.get("sinr_db"),
                    "i_over_n_db": i_over_n,
                    "jammed": jammed,
                    "stale": stale,
                    "jammed_band_hz": (
                        [center_hz - bandwidth_hz / 2.0, center_hz + bandwidth_hz / 2.0]
                        if jammed and center_hz is not None
                        else None
                    ),
                }
            }
        state["batches"] = state.get("batches", 0) + 1
        state["channels"] = channels
        state["jammed_interfaces"] = sum(
            1 for estimate in estimates.values() if estimate[OCCUPANCY_TOPIC]["jammed"]
        )
        return {}, {CENTRALIZED_STATE_KEY: state}, estimates

    def fallback_batch(
        self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
    ) -> dict[str, ControlAction]:
        """Sensing writes no knob, so its fallback is to publish nothing and decide nothing."""
        return {}


class AntiJammingHopPolicy:
    """``spectrum_control`` stage: hops every co-channel victim off the band a jammer occupies.

    Whenever an upstream stage reports a jammed band, each Radio Interface in scope that currently
    operates inside such a band is moved to the first frequency of ``hop_sequence_hz`` that is clear
    of every jammed band. Both ends of a link are therefore hopped together. An interface that is
    not on a jammed band — including one that was already hopped — is left alone, which is why the
    policy needs no memory of its previous decisions.
    """

    def on_tick_batch(
        self,
        sim_time_s: float,
        target_views: dict[str, SimViewSnapshot],
        target_states: dict[str, Any],
        blackboard_in: ReadOnlyBlackboard,
        target_rngs: dict[str, DeterministicRng],
        params: dict[str, Any],
    ) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
        del target_rngs
        bandwidth_hz = _number(params, "bandwidth_hz", 20e6)
        sequence = [float(value) for value in params.get("hop_sequence_hz", (2.43e9, 2.47e9))]
        jammed_bands: list[tuple[float, float]] = []
        for target_id, _ in _interface_views(target_views):
            estimate = blackboard_in.get(target_id, OCCUPANCY_TOPIC)
            if not isinstance(estimate, dict) or not estimate.get("jammed"):
                continue
            band = estimate.get("jammed_band_hz")
            if band:
                jammed_bands.append((float(band[0]), float(band[1])))

        actions: dict[str, ControlAction] = {}
        for target_id, view in _interface_views(target_views):
            center_hz = view.node_metrics.get("center_freq_hz")
            if center_hz is None:
                continue
            channel = (center_hz - bandwidth_hz / 2.0, center_hz + bandwidth_hz / 2.0)
            if not any(_overlaps(channel, band) for band in jammed_bands):
                continue  # not a victim of the reported jamming: leave it where it is
            clear_hz = next(
                (
                    frequency
                    for frequency in sequence
                    if frequency != center_hz
                    and not any(
                        _overlaps(
                            (frequency - bandwidth_hz / 2.0, frequency + bandwidth_hz / 2.0), band
                        )
                        for band in jammed_bands
                    )
                ),
                None,
            )
            if clear_hz is not None:
                actions[target_id] = ControlAction(
                    target_id=target_id,
                    knob_writes={CENTER_FREQ_KNOB: clear_hz},
                    reason=f"hopped off jammed band {channel[0]:g}-{channel[1]:g} Hz",
                )
        state = _central_state(target_states)
        state["hops"] = state.get("hops", 0) + len(actions)
        state["last_decision_at_s"] = sim_time_s
        return actions, {CENTRALIZED_STATE_KEY: state}, {}

    def fallback_batch(
        self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
    ) -> dict[str, ControlAction]:
        """A missed hop decision keeps the current frequencies: never move blind."""
        return {}


def _overlaps(first: tuple[float, float], second: tuple[float, float]) -> bool:
    return first[0] < second[1] and second[0] < first[1]


class PerTargetMarlPowerPolicy:
    """``per_target``: a power / MCS agent per Radio Interface, evaluated as one vectorised batch.

    Every agent sees only its own interface — SINR, interference, error ratio and queue depth —
    and keeps its own state: the transmit power it last commanded. Its MCS is the index the
    fixed-weight network scores highest for its observation, with an ``exploration_epsilon`` chance
    of a uniform random choice drawn from its own sub-RNG; its transmit power follows the SINR
    error in quantised steps towards ``target_sinr_db``. Both actions are quantised (an integer
    MCS, power on a fixed dB grid), so they are the same on a CPU and on an accelerator.

    The network is built once per policy object. Each ``shared_gpu_pool`` slot owns its own
    instance, and the weights depend only on ``NETWORK_SEED``, so every slot computes the same.
    """

    def __init__(self, network: DeterministicMlp | None = None) -> None:
        self._network = network or DeterministicMlp(
            (len(OBSERVABLES), 16, MCS_CHOICES),
            base_seed=NETWORK_SEED,
            stream_key="plugins_examples/per_target_marl_power/weights",
        )

    @property
    def network(self) -> DeterministicMlp:
        """The fixed-weight network that scores the MCS choices."""
        return self._network

    def on_tick_batch(
        self,
        sim_time_s: float,
        target_views: dict[str, SimViewSnapshot],
        target_states: dict[str, Any],
        blackboard_in: ReadOnlyBlackboard,
        target_rngs: dict[str, DeterministicRng],
        params: dict[str, Any],
    ) -> tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]:
        del blackboard_in, sim_time_s
        target_sinr_db = _number(params, "target_sinr_db", 12.0)
        step_db = _number(params, "power_step_db", 1.0)
        minimum_dbm = _number(params, "min_tx_power_dbm", 0.0)
        maximum_dbm = _number(params, "max_tx_power_dbm", 30.0)
        epsilon = _number(params, "exploration_epsilon", 0.1)
        initial_dbm = _number(params, "initial_tx_power_dbm", 20.0)
        interfaces = _interface_views(target_views)
        if not interfaces:
            return {}, {}, {}

        # One matrix for the whole batch, one vectorised pass: (targets, MCS choices).
        observations, mask = stack_observations(dict(interfaces), OBSERVABLES)
        logits = np.asarray(self._network(observations * mask))
        actions: dict[str, ControlAction] = {}
        states: dict[str, Any] = {}
        for row, (target_id, _) in enumerate(interfaces):
            rng = target_rngs[target_id]
            state = dict(target_states[target_id])
            greedy = int(np.argmax(logits[row]))
            mcs = rng.integers(0, MCS_CHOICES) if rng.random() < epsilon else greedy
            previous_dbm = float(state.get("tx_power_dbm", initial_dbm))
            sinr_db = observations[row, 0] if mask[row, 0] else None
            power_dbm = previous_dbm
            if sinr_db is not None:
                # Proportional control in whole steps of ``power_step_db``, at most 3 per decision.
                correction = step_db * float(
                    np.clip(round((sinr_db - target_sinr_db) / step_db), -3, 3)
                )
                power_dbm = min(max(previous_dbm - correction, minimum_dbm), maximum_dbm)
            state["tx_power_dbm"] = power_dbm
            state["decisions"] = state.get("decisions", 0) + 1
            states[target_id] = state
            actions[target_id] = ControlAction(
                target_id=target_id,
                knob_writes={TX_POWER_KNOB: power_dbm, MCS_KNOB: mcs},
                reason=f"mcs={mcs} sinr_db={None if sinr_db is None else round(float(sinr_db), 3)}",
            )
        return actions, states, {}

    def fallback_batch(
        self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
    ) -> dict[str, ControlAction]:
        """Keep every interface on its current power and MCS: a missed decision changes nothing."""
        return {}


# ---------------------------------------------------------------------------
# Manifests
# ---------------------------------------------------------------------------

_SENSING_CONFIG: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "bandwidth_hz": {"type": "number", "exclusiveMinimum": 0},
        "jamming_i_over_n_db": {"type": "number"},
    },
}

_HOP_CONFIG: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "bandwidth_hz": {"type": "number", "exclusiveMinimum": 0},
        "hop_sequence_hz": {
            "type": "array",
            "minItems": 1,
            "items": {"type": "number", "exclusiveMinimum": 0},
        },
    },
}

_MARL_CONFIG: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "target_sinr_db": {"type": "number"},
        "power_step_db": {"type": "number", "exclusiveMinimum": 0},
        "min_tx_power_dbm": {"type": "number"},
        "max_tx_power_dbm": {"type": "number"},
        "exploration_epsilon": {"type": "number", "minimum": 0, "maximum": 1},
        "initial_tx_power_dbm": {"type": "number"},
    },
}


def _lock_hash() -> str:
    return sha256_canonical(DEPENDENCIES)


def spectrum_sensing_manifest() -> PluginManifest:
    """The ``sensing``-stage policy that owns ``spectrum_occupancy`` over its ``Control Scope``."""
    return PluginManifest(
        plugin_id=SPECTRUM_SENSING,
        version=PLUGIN_VERSION,
        kind=PluginKind.CONTROL_POLICY,
        entrypoint="plugins_examples.control_policies:SpectrumSensingPolicy",
        dependencies_lock_hash=_lock_hash(),
        config_schema=_SENSING_CONFIG,
        requires_observables=("interference_dbm", "noise_dbm", "sinr_db", "center_freq_hz"),
        execution_mode=ControlExecutionMode.CENTRALIZED,
        stage=StagePlacement(stage_name="sensing"),
        writes_blackboard_topics=(OCCUPANCY_TOPIC,),
    )


def anti_jamming_hop_manifest(
    *,
    decision_delay_s: float = 0.05,
    isolation: ExecutionIsolation = ExecutionIsolation.IN_PROCESS,
) -> PluginManifest:
    """The ``spectrum_control``-stage hop policy: reads the estimates, owns the frequency."""
    return PluginManifest(
        plugin_id=ANTI_JAMMING_HOP,
        version=PLUGIN_VERSION,
        kind=PluginKind.CONTROL_POLICY,
        entrypoint="plugins_examples.control_policies:AntiJammingHopPolicy",
        dependencies_lock_hash=_lock_hash(),
        config_schema=_HOP_CONFIG,
        requires_observables=("center_freq_hz",),
        requires_knobs=(CENTER_FREQ_KNOB,),
        isolation=isolation,
        execution_mode=ControlExecutionMode.CENTRALIZED,
        stage=StagePlacement(stage_name="spectrum_control"),
        reads_blackboard_topics=(OCCUPANCY_TOPIC,),
        writes_knobs=(CENTER_FREQ_KNOB,),
        decision_delay_s=decision_delay_s,
    )


def per_target_marl_power_manifest(
    *, isolation: ExecutionIsolation = ExecutionIsolation.SHARED_GPU_POOL
) -> PluginManifest:
    """The ``per_target`` power / MCS controller; ``shared_gpu_pool`` by default."""
    return PluginManifest(
        plugin_id=PER_TARGET_MARL_POWER,
        version=PLUGIN_VERSION,
        kind=PluginKind.CONTROL_POLICY,
        entrypoint="plugins_examples.control_policies:PerTargetMarlPowerPolicy",
        dependencies_lock_hash=_lock_hash(),
        config_schema=_MARL_CONFIG,
        requires_observables=OBSERVABLES,
        requires_knobs=(TX_POWER_KNOB, MCS_KNOB),
        isolation=isolation,
        execution_mode=ControlExecutionMode.PER_TARGET,
        stage=StagePlacement(stage_name="spectrum_control"),
        writes_knobs=(TX_POWER_KNOB, MCS_KNOB),
        requires_gpu=False,  # deterministic on the CPU/NumPy backend; a GPU pool is optional
    )


__all__ = [
    "ANTI_JAMMING_HOP",
    "CENTER_FREQ_KNOB",
    "MCS_CHOICES",
    "MCS_KNOB",
    "NETWORK_SEED",
    "OCCUPANCY_TOPIC",
    "OBSERVABLES",
    "PER_TARGET_MARL_POWER",
    "PLUGIN_VERSION",
    "SPECTRUM_SENSING",
    "TX_POWER_KNOB",
    "AntiJammingHopPolicy",
    "PerTargetMarlPowerPolicy",
    "SpectrumSensingPolicy",
    "anti_jamming_hop_manifest",
    "per_target_marl_power_manifest",
    "spectrum_sensing_manifest",
]
