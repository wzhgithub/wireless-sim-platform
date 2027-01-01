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

    def __init__(self, values: Any, device: Any, *, dtype: Any = None) -> None:
        np_dtype = np.bool_ if dtype == "bool" else np.float64
        if isinstance(values, np.ndarray) and dtype is None and values.dtype == np.bool_:
            np_dtype = np.bool_
        self.values = np.asarray(values, dtype=np_dtype)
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
        result = self.values[item]
        if isinstance(result, np.ndarray):
            return StandinTensor(result, self.device)
        return result

    def __len__(self) -> int:
        return len(self.values)

    def _unwrap(self, other: Any) -> Any:
        if isinstance(other, StandinTensor):
            if other.device != self.device:
                raise RuntimeError(
                    f"expected tensors on one device, found {self.device!r} and {other.device!r}"
                )
            return other.values
        return other

    def _with(self, other: Any, op: Any) -> StandinTensor:
        return StandinTensor(op(self.values, self._unwrap(other)), self.device)

    def __matmul__(self, other: StandinTensor) -> StandinTensor:
        return self._with(other, np.matmul)

    def __add__(self, other: Any) -> StandinTensor:
        return self._with(other, np.add)

    def __radd__(self, other: Any) -> StandinTensor:
        return StandinTensor(np.add(self._unwrap(other), self.values), self.device)

    def __sub__(self, other: Any) -> StandinTensor:
        return self._with(other, np.subtract)

    def __rsub__(self, other: Any) -> StandinTensor:
        return StandinTensor(np.subtract(self._unwrap(other), self.values), self.device)

    def __mul__(self, other: Any) -> StandinTensor:
        return self._with(other, np.multiply)

    def __rmul__(self, other: Any) -> StandinTensor:
        return StandinTensor(np.multiply(self._unwrap(other), self.values), self.device)

    def __truediv__(self, other: Any) -> StandinTensor:
        return self._with(other, np.divide)

    def __rtruediv__(self, other: Any) -> StandinTensor:
        return StandinTensor(np.divide(self._unwrap(other), self.values), self.device)

    def __lt__(self, other: Any) -> StandinTensor:
        return self._with(other, np.less)

    def __le__(self, other: Any) -> StandinTensor:
        return self._with(other, np.less_equal)

    def __gt__(self, other: Any) -> StandinTensor:
        return self._with(other, np.greater)

    def __ge__(self, other: Any) -> StandinTensor:
        return self._with(other, np.greater_equal)

    def __and__(self, other: Any) -> StandinTensor:
        return self._with(other, np.bitwise_and)

    def __or__(self, other: Any) -> StandinTensor:
        return self._with(other, np.bitwise_or)

    def __invert__(self) -> StandinTensor:
        return StandinTensor(np.logical_not(self.values), self.device)


def standin_torch(*, cuda: bool, calls: list[tuple[str, Any]]) -> Any:
    """A module standing in for ``torch``; it reports CUDA when ``cuda`` is true.

    Every tensor it makes, and every tensor moved to a device, reaches ``calls`` as
    ``(what, device)``, where ``what`` is ``"as_tensor"``, ``"from_numpy"`` or ``"to"``.
    """

    StandinTensor.moves = calls

    def as_tensor(values: Any, dtype: Any = None, device: Any = None) -> StandinTensor:
        calls.append(("as_tensor", device))
        return StandinTensor(values, device, dtype=dtype)

    def tensor(values: Any, dtype: Any = None, device: Any = None) -> StandinTensor:
        return StandinTensor(values, device, dtype=dtype)

    def from_numpy(values: Any) -> StandinTensor:
        calls.append(("from_numpy", None))
        return StandinTensor(values, None)

    def device(name: str) -> str:
        return f"torch.device({name!r})"

    def _vals(x: Any) -> Any:
        return x.values if isinstance(x, StandinTensor) else x

    def _dev(x: Any, y: Any = None) -> Any:
        if isinstance(x, StandinTensor):
            return x.device
        if isinstance(y, StandinTensor):
            return y.device
        return None

    module: Any = ModuleType("torch")
    module.__version__ = "0.0-standin"
    module.version = SimpleNamespace(cuda="99.0" if cuda else None)
    module.cuda = SimpleNamespace(
        is_available=lambda: cuda,
        get_device_name=lambda index: STANDIN_GPU,
        device_count=lambda: 1 if cuda else 0,
        empty_cache=lambda: None,
    )
    module.backends = SimpleNamespace(mps=SimpleNamespace(is_available=lambda: False))
    module.device = device
    module.as_tensor = as_tensor
    module.tensor = tensor
    module.from_numpy = from_numpy
    module.Tensor = StandinTensor
    module.float64 = "float64"
    module.bool = "bool"
    module.no_grad = contextlib.nullcontext
    module.inference_mode = contextlib.nullcontext
    module.tanh = lambda t: StandinTensor(np.tanh(t.values), t.device)
    module.maximum = lambda a, b: StandinTensor(np.maximum(_vals(a), _vals(b)), _dev(a, b))
    module.minimum = lambda a, b: StandinTensor(np.minimum(_vals(a), _vals(b)), _dev(a, b))
    module.log10 = lambda a: StandinTensor(np.log10(_vals(a)), _dev(a))
    module.full_like = lambda a, fill: StandinTensor(np.full_like(_vals(a), fill), _dev(a))
    module.where = lambda m, a, b: StandinTensor(np.where(_vals(m), _vals(a), _vals(b)), _dev(a, b))
    module.linalg = SimpleNamespace(
        vector_norm=lambda a, dim=-1: StandinTensor(np.linalg.norm(_vals(a), axis=dim), _dev(a))
    )
    module.dtype = SimpleNamespace(float64="float64", bool="bool")
    return module


def devices_of(calls: list[tuple[str, Any]], what: str) -> list[Any]:
    """The devices of the ``what`` calls among ``calls``, in order."""
    return [device for name, device in calls if name == what]


@pytest.fixture
def no_torch(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Make ``import torch`` fail, as on a host where the extra is not installed."""
    monkeypatch.setitem(sys.modules, "torch", None)
    yield
