"""``ControlPolicyPlugin`` classes hosted in real worker processes by the ``SUBPROCESS_IPC`` tests.

This module is imported by the test process and, separately, by each isolated worker process
through its ``entrypoint`` (``tests.test_control_and_replay.worker_plugins:<Class>``). It must
therefore stay import-safe: no test framework, no fixtures, nothing but the plugin contract.

Only the plugins named ``Hanging`` read a clock; they exist to exceed their timeout budget.
"""

from __future__ import annotations

import os
import time
from typing import Any

from wsim.contracts import ControlAction
from wsim.contracts.models import SimViewSnapshot
from wsim.contracts.protocols import DeterministicRng, ReadOnlyBlackboard

TX_POWER = "radio.tx_power_dbm"

Answer = tuple[dict[str, ControlAction], dict[str, Any], dict[str, Any]]


def _stamp(*parts: Any) -> str:
    return ";".join(str(part) for part in parts)


class WorkerInfoPolicy:
    """CENTRALIZED: reports the process it runs in and counts its ticks in its platform-held state.

    Its actions carry no knob write; their ``reason`` is the audit record the test reads back.
    """

    def on_tick_batch(
        self,
        sim_time_s: float,
        target_views: dict[str, SimViewSnapshot],
        target_states: dict[str, Any],
        blackboard_in: ReadOnlyBlackboard,
        target_rngs: dict[str, DeterministicRng],
        params: dict[str, Any],
    ) -> Answer:
        del blackboard_in
        state = dict(next(iter(target_states.values()), {}))
        state["ticks"] = state.get("ticks", 0) + 1
        state["pid"] = os.getpid()
        stamp = _stamp("pid", os.getpid(), "ppid", os.getppid(), "ticks", state["ticks"])
        actions = {
            target_id: ControlAction(target_id=target_id, reason=stamp)
            for target_id in target_views
            if target_id.startswith("iface:")
        }
        key = next(iter(target_states), None)
        return actions, ({key: state} if key is not None else {}), {}

    def fallback_batch(
        self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
    ) -> dict[str, ControlAction]:
        return {}


class PerTargetCounterPolicy:
    """PER_TARGET: every target counts its own ticks in the state the platform holds for it."""

    def on_tick_batch(
        self,
        sim_time_s: float,
        target_views: dict[str, SimViewSnapshot],
        target_states: dict[str, Any],
        blackboard_in: ReadOnlyBlackboard,
        target_rngs: dict[str, DeterministicRng],
        params: dict[str, Any],
    ) -> Answer:
        del blackboard_in, params
        states: dict[str, Any] = {}
        actions: dict[str, ControlAction] = {}
        for target_id, rng in target_rngs.items():
            state = dict(target_states.get(target_id, {}))
            state["ticks"] = state.get("ticks", 0) + 1
            state["draws"] = state.get("draws", 0.0) + rng.random()
            states[target_id] = state
            if target_id.startswith("iface:"):
                actions[target_id] = ControlAction(
                    target_id=target_id,
                    reason=_stamp("pid", os.getpid(), "ticks", state["ticks"]),
                )
        return actions, states, {}

    def fallback_batch(
        self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
    ) -> dict[str, ControlAction]:
        return {}


class SteppedPowerPolicy:
    """Writes a fixed transmit power on every Radio Interface; the reference policy of GC-5."""

    power_dbm = 26.0

    def on_tick_batch(
        self,
        sim_time_s: float,
        target_views: dict[str, SimViewSnapshot],
        target_states: dict[str, Any],
        blackboard_in: ReadOnlyBlackboard,
        target_rngs: dict[str, DeterministicRng],
        params: dict[str, Any],
    ) -> Answer:
        del sim_time_s, target_states, blackboard_in, target_rngs, params
        return (
            {
                target_id: ControlAction(
                    target_id=target_id, knob_writes={TX_POWER: self.power_dbm}, reason="step"
                )
                for target_id in target_views
                if target_id.startswith("iface:")
            },
            {},
            {},
        )

    def fallback_batch(
        self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
    ) -> dict[str, ControlAction]:
        return {}


class RngPowerPolicy(SteppedPowerPolicy):
    """Writes a power derived from the platform-injected RNG.

    The value ends up in the packet trace (received power follows transmit power), so comparing
    runs proves whether two isolation modes drew the same random numbers.
    """

    def on_tick_batch(
        self,
        sim_time_s: float,
        target_views: dict[str, SimViewSnapshot],
        target_states: dict[str, Any],
        blackboard_in: ReadOnlyBlackboard,
        target_rngs: dict[str, DeterministicRng],
        params: dict[str, Any],
    ) -> Answer:
        del sim_time_s, target_states, blackboard_in, params
        key = next(iter(target_rngs))
        power_dbm = 15.0 + target_rngs[key].random()
        return (
            {
                target_id: ControlAction(
                    target_id=target_id, knob_writes={TX_POWER: power_dbm}, reason="rng"
                )
                for target_id in target_views
                if target_id.startswith("iface:")
            },
            {},
            {},
        )


class NoisyPowerPolicy(SteppedPowerPolicy):
    """The same policy gone non-deterministic: it reads the wall clock, which a real policy must
    never do (ADR-0005). It exists to show that replay does not depend on the live plugin."""

    def on_tick_batch(
        self,
        sim_time_s: float,
        target_views: dict[str, SimViewSnapshot],
        target_states: dict[str, Any],
        blackboard_in: ReadOnlyBlackboard,
        target_rngs: dict[str, DeterministicRng],
        params: dict[str, Any],
    ) -> Answer:
        actions, states, writes = super().on_tick_batch(
            sim_time_s, target_views, target_states, blackboard_in, target_rngs, params
        )
        noise = time.time() % 1.0
        for action in actions.values():
            action = action.model_copy(update={"knob_writes": {TX_POWER: 20.0 + noise}})
            actions[action.target_id] = action
        return actions, states, writes


class DyingPolicy(WorkerInfoPolicy):
    """Ends its own process with ``os._exit`` on every tick: a crash, not a Python exception."""

    def on_tick_batch(self, *args: Any) -> Answer:
        os._exit(3)


class HangingPolicy:
    """Sleeps far past any sane ``timeout_ms``. Its fallback is a pure, immediate safe action."""

    hang_s = 2.0

    def on_tick_batch(self, *args: Any) -> Answer:
        time.sleep(self.hang_s)
        return {}, {}, {}

    def fallback_batch(
        self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
    ) -> dict[str, ControlAction]:
        return {
            target_id: ControlAction(
                target_id=target_id, knob_writes={TX_POWER: 1.0}, reason="safe hold"
            )
            for target_id in target_ids
            if target_id.startswith("iface:")
        }


class CrashingPolicy:
    """Raises on every tick; its ``fallback_batch`` (run where the plugin lives) answers instead."""

    def on_tick_batch(self, *args: Any) -> Answer:
        raise RuntimeError("worker plugin exploded")

    def fallback_batch(
        self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
    ) -> dict[str, ControlAction]:
        return {
            target_id: ControlAction(
                target_id=target_id, knob_writes={TX_POWER: 5.0}, reason="fallback where it crashed"
            )
            for target_id in target_ids
            if target_id.startswith("iface:")
        }


class ChattyPolicy:
    """Writes to stdout and stderr from Python and from the C level while it decides."""

    def on_tick_batch(
        self,
        sim_time_s: float,
        target_views: dict[str, SimViewSnapshot],
        target_states: dict[str, Any],
        blackboard_in: ReadOnlyBlackboard,
        target_rngs: dict[str, DeterministicRng],
        params: dict[str, Any],
    ) -> Answer:
        del blackboard_in, target_rngs
        for _ in range(3):
            print("not json { neither an envelope")
            os.write(1, b"raw bytes on fd 1\n")
            print("diagnostics belong on stderr", file=__import__("sys").stderr)
        return {}, {}, {}

    def fallback_batch(
        self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
    ) -> dict[str, ControlAction]:
        return {}


class NumpyPolicy:
    """Returns knob values that are NumPy scalars, as a vectorized policy naturally would."""

    def on_tick_batch(
        self,
        sim_time_s: float,
        target_views: dict[str, SimViewSnapshot],
        target_states: dict[str, Any],
        blackboard_in: ReadOnlyBlackboard,
        target_rngs: dict[str, DeterministicRng],
        params: dict[str, Any],
    ) -> Answer:
        del blackboard_in, target_states
        import numpy as np

        actions = {
            target_id: ControlAction(
                target_id=target_id,
                knob_writes={TX_POWER: np.float64(20.5), "radio.mcs": np.int64(3)},
                reason="numpy scalars",
            )
            for target_id in target_views
            if target_id.startswith("iface:")
        }
        return actions, {}, {}

    def fallback_batch(
        self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
    ) -> dict[str, ControlAction]:
        return {}


class WorkerModelPolicy:
    """A policy that computes with a model: it takes the device the worker hands it and names
    that device in the ``reason`` of every action, for the test to read back."""

    model_sha256 = "c" * 64

    def __init__(self) -> None:
        self.handed: str | None = None

    def bind_device(self, device: Any) -> None:
        self.handed = f"{device.backend}:{device.device}:{device.torch_device()}"

    def on_tick_batch(
        self,
        sim_time_s: float,
        target_views: dict[str, SimViewSnapshot],
        target_states: dict[str, Any],
        blackboard_in: ReadOnlyBlackboard,
        target_rngs: dict[str, DeterministicRng],
        params: dict[str, Any],
    ) -> Answer:
        del blackboard_in, target_rngs, params, target_states
        assert self.handed is not None, (
            "the worker hands a model policy its device before any batch"
        )
        actions = {
            target_id: ControlAction(target_id=target_id, reason=self.handed)
            for target_id in target_views
            if target_id.startswith("iface:")
        }
        return actions, {}, {}

    def fallback_batch(
        self, sim_time_s: float, target_ids: tuple[str, ...], reason: str
    ) -> dict[str, ControlAction]:
        return {}
