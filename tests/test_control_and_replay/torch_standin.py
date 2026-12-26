"""A stand-in for PyTorch, for the tests of the device a ``Control Policy Plugin`` is handed.

This machine has no NVIDIA GPU, so the path that leads to one is proved with a module put where
``import torch`` looks. The stand-in answers the questions the platform's device detection asks —
is CUDA available, what is the device called, is Apple's MPS there — and provides just enough of
the tensor interface for a policy to compute a batch on the device it was handed. Every tensor it
makes, and every tensor moved to a device, is written to a log the test holds, so a test can say
where a batch was computed without a device being present.
"""

from __future__ import annotations

import contextlib
import sys
from collections.abc import Iterator
from types import ModuleType, SimpleNamespace
from typing import Any

import numpy as np
import pytest

#: The device name the stand-in reports for CUDA: unlike any this machine could really have.
STANDIN_GPU = "NVIDIA Stand-In 9000"


class StandinTensor:
    """An array on a device. Like a torch tensor, it computes only with tensors on that device."""

    #: Where the stand-in that made a tensor records every move to a device.
    moves: list[tuple[str, Any]] | None = None

    def __init__(self, values: Any, device: Any) -> None:
        self.values = np.asarray(values, dtype=np.float64)
        self.device = device

    def to(self, device: Any) -> StandinTensor:
        if self.moves is not None:
            self.moves.append(("to", device))
        return StandinTensor(self.values, device)

    def cpu(self) -> StandinTensor:
        return self

    def numpy(self) -> np.ndarray:
        return self.values

    def __getitem__(self, item: Any) -> Any:
        return self.values[item]

    def __len__(self) -> int:
        return len(self.values)

    def _with(self, other: StandinTensor, result: np.ndarray) -> StandinTensor:
        if other.device != self.device:
            raise RuntimeError(
                f"expected tensors on one device, found {self.device!r} and {other.device!r}"
            )
        return StandinTensor(result, self.device)

    def __matmul__(self, other: StandinTensor) -> StandinTensor:
        return self._with(other, self.values @ other.values)

    def __add__(self, other: StandinTensor) -> StandinTensor:
        return self._with(other, self.values + other.values)


def standin_torch(*, cuda: bool, calls: list[tuple[str, Any]]) -> Any:
    """A module standing in for ``torch``; it reports CUDA when ``cuda`` is true.

    Every tensor it makes, and every tensor moved to a device, reaches ``calls`` as
    ``(what, device)``, where ``what`` is ``"as_tensor"``, ``"from_numpy"`` or ``"to"``.
    """

    StandinTensor.moves = calls

    def as_tensor(values: Any, dtype: Any = None, device: Any = None) -> StandinTensor:
        calls.append(("as_tensor", device))
        return StandinTensor(values, device)

    def from_numpy(values: Any) -> StandinTensor:
        calls.append(("from_numpy", None))
        return StandinTensor(values, None)

    def device(name: str) -> str:
        return f"torch.device({name!r})"

    module: Any = ModuleType("torch")
    module.__version__ = "0.0-standin"
    module.version = SimpleNamespace(cuda="99.0" if cuda else None)
    module.cuda = SimpleNamespace(
        is_available=lambda: cuda, get_device_name=lambda index: STANDIN_GPU
    )
    module.backends = SimpleNamespace(mps=SimpleNamespace(is_available=lambda: False))
    module.device = device
    module.as_tensor = as_tensor
    module.from_numpy = from_numpy
    module.Tensor = StandinTensor
    module.float64 = "float64"
    module.no_grad = contextlib.nullcontext
    module.inference_mode = contextlib.nullcontext
    module.tanh = lambda tensor: StandinTensor(np.tanh(tensor.values), tensor.device)
    module.dtype = SimpleNamespace(float64="float64")
    return module


def devices_of(calls: list[tuple[str, Any]], what: str) -> list[Any]:
    """The devices of the ``what`` calls among ``calls``, in order."""
    return [device for name, device in calls if name == what]


@pytest.fixture
def no_torch(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Make ``import torch`` fail, as on a host where the extra is not installed."""
    monkeypatch.setitem(sys.modules, "torch", None)
    yield
