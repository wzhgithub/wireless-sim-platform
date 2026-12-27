"""``SharedGpuInferencePool``: one bounded pool of inference slots shared by every Runner.

Many concurrent Runners must not each claim a GPU: one CUDA context per Runner exhausts VRAM
(ADR-0009). The pool inverts that — Runners submit whole :class:`~wsim.contracts.TickBatchRequest`
objects and at most ``max_slots`` of them are being served at any instant, whatever number of
Runners is submitting.

How the bound is kept
---------------------
A slot is a permit plus a private set of policy objects. ``submit_batch`` takes a permit from a
counting semaphore bounded by ``max_slots`` — waiting at most the request's ``timeout_ms`` for one
— and only then runs the policy. Each slot owns its *own* instance of every registered policy
(built by the policy's factory the first time that slot serves it), so two batches in flight never
touch the same policy object, and no state is shared between slots.

A policy that computes with a model
-----------------------------------
A policy says so by offering ``bind_device`` (:mod:`wsim.gpu_pool.model_policy`). The pool hands
it, on every slot it is built on, the device the host has — ``model_device``, CUDA where PyTorch
reports it and the CPU elsewhere (:func:`~wsim.gpu_pool.model_compute_device`) — before its first
batch, and the batch is computed there, inside the slot's permit like any other. On a host without
the device the same policy computes on the CPU; a policy whose actions are quantised therefore
computes the same actions on both. What was handed to each policy is kept in ``model_policies()``,
which a run's manifest records (``RunManifest.model_policies``).

Determinism
-----------
The pool holds nothing of a run. A request carries its own views, state, blackboard snapshot and
RNG seeds, and is served through the same :func:`~wsim.runtime.control_bridge.invoke_tick_batch`
every isolation mode uses, so a batch's response is a function of the batch alone: it does not
depend on which slot served it, on what else was in flight, or on the order in which a crowded
pool dispatched its callers. ``GpuPoolStats`` counts what was served; it never feeds back into it.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping

from wsim.contracts import (
    ControlPolicyPlugin,
    ResourceNotFoundError,
    WsimError,
)
from wsim.contracts.errors import ControlTimeoutError
from wsim.contracts.ipc import GpuPoolStats, TickBatchRequest, TickBatchResponse, WorkerHealth
from wsim.contracts.protocols import GpuInferencePool
from wsim.gpu_pool.device import ComputeDevice, detect_compute_device, model_compute_device
from wsim.gpu_pool.model_policy import ModelPolicyBinding, hand_device
from wsim.runtime.control_bridge import invoke_tick_batch

PolicyFactory = Callable[[], ControlPolicyPlugin]
"""Builds one policy instance. A policy class is a factory; each pool slot calls it once."""


class _Slot:
    """One permit of the pool together with the policy objects that belong to it."""

    __slots__ = ("index", "policies")

    def __init__(self, index: int) -> None:
        self.index = index
        self.policies: dict[tuple[str, str], ControlPolicyPlugin] = {}


class SharedGpuInferencePool(GpuInferencePool):
    """A bounded pool that serves tick batches for every Runner that holds it.

    Register policies with ``policies={("plugin_id", "version"): factory}`` or
    :meth:`register_policy`; the key is the ``(plugin_id, plugin_version)`` a request names. One
    pool is meant to be shared: create it once (for example with ``max_slots`` set to
    ``ExperimentSpec.gpu_worker_slots``), pass it to every ``TickBatchedControlBridge`` that runs a
    ``shared_gpu_pool`` plugin, and :meth:`close` it when the last run is over.
    """

    def __init__(
        self,
        max_slots: int,
        *,
        policies: Mapping[tuple[str, str], PolicyFactory] = {},
        device: ComputeDevice | None = None,
        pool_id: str = "wsim-gpu-pool",
    ) -> None:
        if not isinstance(max_slots, int) or isinstance(max_slots, bool) or max_slots < 1:
            raise ValueError("max_slots must be a positive integer")
        self.max_slots = max_slots
        self.pool_id = pool_id
        #: What this host offers, for provenance: the accelerator PyTorch reports, MPS included.
        self.device = device if device is not None else detect_compute_device()
        #: The device a policy that computes with a model is handed here: CUDA, else the CPU.
        self.model_device = model_compute_device(self.device)
        self._factories: dict[tuple[str, str], PolicyFactory] = dict(policies)
        self._model_policies: dict[tuple[str, str], ModelPolicyBinding] = {}
        self._slots = [_Slot(index) for index in range(max_slots)]
        self._free: list[_Slot] = list(reversed(self._slots))
        self._permits = threading.BoundedSemaphore(max_slots)
        # One lock for the free-slot list and the statistics, so a reader of stats() never sees a
        # slot taken but not counted, or counted but not taken.
        self._lock = threading.Lock()
        self._active = 0
        self._peak = 0
        self._batches_served = 0
        self._targets_served = 0
        self._closed = False

    def __repr__(self) -> str:
        stats = self.stats()
        return (
            f"{type(self).__name__}({self.pool_id!r}, max_slots={self.max_slots},"
            f" active={stats.active_slots}, served={stats.total_batches_served},"
            f" device={self.device.device!r})"
        )

    # -- registration -----------------------------------------------------------

    def register_policy(self, plugin_id: str, plugin_version: str, factory: PolicyFactory) -> None:
        """Serve requests for ``plugin_id@plugin_version`` with instances built by ``factory``."""
        with self._lock:
            if self._closed:
                raise WsimError(
                    f"inference pool {self.pool_id!r} is closed and takes no new policy",
                    details={"reason": "pool_closed", "pool_id": self.pool_id},
                )
            self._factories[(plugin_id, plugin_version)] = factory
            self._model_policies.pop((plugin_id, plugin_version), None)
            for slot in self._slots:  # already-built instances belong to the previous registration
                slot.policies.pop((plugin_id, plugin_version), None)

    # -- GpuInferencePool -------------------------------------------------------

    def submit_batch(
        self, request: TickBatchRequest, *, timeout_s: float | None = None
    ) -> TickBatchResponse:
        """Serve ``request`` on one slot, waiting at most ``timeout_s`` (default: the request's own
        ``timeout_ms``) for a slot to become free.

        Raises :class:`ControlTimeoutError` when every slot stays busy for that long. Whatever the
        policy raises propagates to the caller and leaves no slot held.
        """
        with self._lock:
            if self._closed:
                raise WsimError(
                    f"inference pool {self.pool_id!r} is closed",
                    details={"reason": "pool_closed", "pool_id": self.pool_id},
                )
        factory = self._factory_for(request)
        budget_s = request.timeout_ms / 1000.0 if timeout_s is None else timeout_s
        if not budget_s > 0.0:
            raise ValueError("timeout_s must be positive: the pool never waits without a bound")
        if not self._permits.acquire(timeout=budget_s):
            raise ControlTimeoutError(
                f"inference pool {self.pool_id!r} had no free slot for {request.request_id} within"
                f" {budget_s * 1000.0:g} ms ({self.max_slots} slot(s) busy)",
                details={
                    "reason": "pool_saturated",
                    "request_id": request.request_id,
                    "instance_id": request.instance_id,
                    "max_slots": self.max_slots,
                },
            )
        slot = self._take_slot()
        try:
            policy = self._policy_of(slot, request, factory)
            response = invoke_tick_batch(policy, request)
            if response.request_id != request.request_id:
                raise WsimError(
                    f"the policy for '{request.plugin_id}@{request.plugin_version}' answered"
                    f" {request.request_id} under the id {response.request_id!r}",
                    details={"reason": "response_id_mismatch", "request_id": request.request_id},
                )
            targets = len(request.target_views)
        finally:
            self._release_slot(slot)
        with self._lock:
            self._batches_served += 1
            self._targets_served += targets
        return response.model_copy(update={"worker_slot_id": f"slot-{slot.index}"})

    def model_policies(self) -> dict[tuple[str, str], ModelPolicyBinding]:
        """Every policy of the pool that computes with a model, by ``(plugin_id, plugin_version)``,
        with the device it was handed and the digest of the weights it declared.

        A policy appears once a slot has built it, which is the first batch served for it.
        """
        with self._lock:
            return dict(self._model_policies)

    def stats(self) -> GpuPoolStats:
        """A consistent snapshot of the pool's counters."""
        with self._lock:
            return GpuPoolStats(
                max_slots=self.max_slots,
                active_slots=self._active,
                peak_concurrent_slots=self._peak,
                total_batches_served=self._batches_served,
                total_targets_served=self._targets_served,
            )

    def health(self) -> WorkerHealth:
        """The pool as a gateway health probe would report it."""
        stats = self.stats()
        return WorkerHealth(
            worker_id=self.pool_id,
            ready=not self._closed,
            device=self.device.device,
            active_requests=stats.active_slots,
            total_requests=stats.total_batches_served,
        )

    def close(self) -> None:
        """Stop accepting batches. Batches already in flight finish; the pool cannot be reused."""
        with self._lock:
            self._closed = True

    # -- internals --------------------------------------------------------------

    def _factory_for(self, request: TickBatchRequest) -> PolicyFactory:
        key = (request.plugin_id, request.plugin_version)
        with self._lock:
            factory = self._factories.get(key)
        if factory is None:
            raise ResourceNotFoundError(
                f"no policy is registered for plugin '{key[0]}@{key[1]}' in inference pool"
                f" {self.pool_id!r}; register it with register_policy() or the policies argument",
                details={
                    "plugin_id": key[0],
                    "plugin_version": key[1],
                    "pool_id": self.pool_id,
                    "reason": "policy_not_registered",
                },
            )
        return factory

    def _take_slot(self) -> _Slot:
        with self._lock:
            slot = self._free.pop()
            self._active += 1
            self._peak = max(self._peak, self._active)
            return slot

    def _release_slot(self, slot: _Slot) -> None:
        """Give a held slot back: to the free list first, then to the permit count."""
        with self._lock:
            self._free.append(slot)
            self._active -= 1
        self._permits.release()

    def _policy_of(
        self, slot: _Slot, request: TickBatchRequest, factory: PolicyFactory
    ) -> ControlPolicyPlugin:
        """The slot's own instance of the requested policy, built on the slot's first use of it."""
        key = (request.plugin_id, request.plugin_version)
        policy = slot.policies.get(key)
        if policy is None:
            try:
                policy = factory()
            except Exception as error:
                raise WsimError(
                    f"the policy registered for '{key[0]}@{key[1]}' could not be instantiated:"
                    f" {type(error).__name__}: {error}",
                    details={
                        "reason": "policy_instantiation_failed",
                        "plugin_id": key[0],
                        "plugin_version": key[1],
                    },
                ) from error
            if not (
                callable(getattr(policy, "on_tick_batch", None))
                and callable(getattr(policy, "fallback_batch", None))
            ):
                raise WsimError(
                    f"the factory registered for '{key[0]}@{key[1]}' did not build a"
                    " ControlPolicyPlugin",
                    details={"reason": "not_a_control_policy_plugin", "plugin_id": key[0]},
                )
            # A model policy takes the device before its first batch, here as on every slot.
            handed = hand_device(policy, self.model_device)
            if handed is not None:
                with self._lock:
                    self._model_policies[key] = handed
            slot.policies[key] = policy
        return policy
