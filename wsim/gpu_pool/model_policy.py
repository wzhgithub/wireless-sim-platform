"""The interface by which a ``Control Policy Plugin`` says it computes with a model (ADR-0016).

A policy that computes with a model is a ``ControlPolicyPlugin`` as every other — tick-batched,
quantised in its actions, reading no clock and no unseeded generator — that adds one method::

    class MyPolicy:
        def bind_device(self, device: ComputeDevice) -> None:
            # Move the weights to ``device.torch_device()`` (None where PyTorch is not installed).
            ...

        model_sha256 = "..."  # optional: the content digest of the weights

The platform then hands it, through the :class:`~wsim.gpu_pool.SharedGpuInferencePool`, the device
the host has (:func:`~wsim.gpu_pool.model_compute_device`): CUDA where PyTorch reports it and the
CPU elsewhere. On a host without the device, the same policy computes on the CPU; its actions are
quantised — an integer index, a value on a fixed grid — so that they are the same on both.

Nothing here imports PyTorch. What a policy does with the device is its own: this module only
recognises a model policy and hands the device over.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from wsim.contracts import WsimError
from wsim.contracts.errors import SchemaValidationError
from wsim.gpu_pool.device import ComputeDevice

__all__ = [
    "ModelPolicy",
    "ModelPolicyBinding",
    "computes_with_model",
    "hand_device",
    "model_sha256_of",
]


@runtime_checkable
class ModelPolicy(Protocol):
    """What a ``ControlPolicyPlugin`` adds to say that it computes its batch with a model."""

    def bind_device(self, device: ComputeDevice) -> None:
        """Take the device the host has: move the weights there, ready for the first batch.

        Called once for every policy object the platform builds, before its first batch. It may
        raise when the model cannot run on that device; the batch is then not computed on it.
        A copy the platform keeps only to answer a pooled or isolated policy's fallbacks never
        computes a batch, and is handed the CPU of the host instead of its device.
        """
        ...


@dataclass(frozen=True)
class ModelPolicyBinding:
    """What a model policy was handed: the device, and the digest of the weights it declared."""

    device: ComputeDevice
    model_sha256: str | None = None


def computes_with_model(policy: object) -> bool:
    """Whether ``policy`` says it computes with a model, by offering ``bind_device``."""
    return callable(getattr(policy, "bind_device", None))


def model_sha256_of(policy: object) -> str | None:
    """The digest of the weights ``policy`` declares with ``model_sha256``, when it declares one.

    A declared digest is checked to be a SHA-256: a run's manifest records it as what the run
    computed with, and a value that cannot be one would make the record say nothing.

    @raises SchemaValidationError: when the policy declares a digest that is not a SHA-256.
    """
    declared = getattr(policy, "model_sha256", None)
    if declared is None:
        return None
    if (
        not isinstance(declared, str)
        or len(declared) != 64
        or any(character not in "0123456789abcdef" for character in declared)
    ):
        raise SchemaValidationError(
            f"{type(policy).__name__} declares model_sha256={declared!r}, which is not the SHA-256"
            " of any weights",
            details={"reason": "malformed_model_sha256", "model_sha256": str(declared)},
        )
    return declared


def hand_device(policy: Any, device: ComputeDevice) -> ModelPolicyBinding | None:
    """Hand ``device`` to ``policy`` when it computes with a model; ``None`` when it does not.

    Returns what was handed: the device, and the digest of the weights the policy declares.

    @raises WsimError: when the policy refuses the device, so that no batch is computed on a
        device the policy did not take.
    """
    if not computes_with_model(policy):
        return None
    try:
        policy.bind_device(device)
    except Exception as error:
        raise WsimError(
            f"{type(policy).__name__} could not take the device it was handed"
            f" ({device.backend}:{device.device}): {type(error).__name__}: {error}",
            details={
                "reason": "model_device_refused",
                "backend": device.backend,
                "device": device.device,
            },
        ) from error
    return ModelPolicyBinding(device=device, model_sha256=model_sha256_of(policy))
