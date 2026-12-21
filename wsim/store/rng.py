"""Deterministic, isolated RNG streams (AGENTS.md rule 2, shared-context §3).

Every stream owns a private ``numpy.random.Generator`` seeded with PCG64. The seed of a
stream is derived only from ``(base_seed, stream_key)`` through the settled rule

    int.from_bytes(sha256(f"{base_seed}:{stream_key}").digest()[:8], "big")

so a stream never depends on how many draws other streams (or its parent) have made.
Streams therefore stay reproducible no matter in which order, or by how many workers,
they are created. Nothing here touches ``random.*`` or the global NumPy generator.
"""

from __future__ import annotations

import hashlib
import operator

import numpy as np

from wsim.contracts.protocols import DeterministicRng

STREAM_KEY_SEPARATOR = "/"


def derive_stream_seed(base_seed: int, stream_key: str) -> int:
    """Return the PCG64 seed of a stream per the settled SHA-256 derivation rule."""
    seed = operator.index(base_seed)
    if not stream_key:
        raise ValueError("stream_key must be a non-empty string")
    digest = hashlib.sha256(f"{seed}:{stream_key}".encode()).digest()
    return int.from_bytes(digest[:8], "big")


class SeededRng:
    """One reproducible random stream, forkable into independent child streams.

    ``fork(sub_key)`` addresses the child as ``f"{stream_key}/{sub_key}"``. Child
    streams are derived from the same ``base_seed`` and their own key, so adding,
    removing, or drawing from siblings never shifts an existing stream.
    """

    def __init__(self, base_seed: int, stream_key: str) -> None:
        self._base_seed = operator.index(base_seed)
        self._stream_key = stream_key
        self._generator = np.random.Generator(
            np.random.PCG64(derive_stream_seed(base_seed, stream_key))
        )

    @property
    def stream_id(self) -> str:
        """Identity of the stream: its full ``stream_key`` path."""
        return self._stream_key

    def random(self) -> float:
        return float(self._generator.random())

    def uniform(self, low: float, high: float) -> float:
        return float(self._generator.uniform(low, high))

    def gauss(self, mu: float, sigma: float) -> float:
        return float(self._generator.normal(mu, sigma))

    def integers(self, low: int, high: int) -> int:
        """Draw an integer from the half-open interval ``[low, high)``."""
        return int(self._generator.integers(low, high))

    def fork(self, sub_key: str) -> DeterministicRng:
        if not sub_key:
            raise ValueError("sub_key must be a non-empty string")
        if STREAM_KEY_SEPARATOR in sub_key:
            raise ValueError(
                f"sub_key must not contain {STREAM_KEY_SEPARATOR!r}:"
                " it would alias another stream path"
            )
        return SeededRng(self._base_seed, f"{self._stream_key}{STREAM_KEY_SEPARATOR}{sub_key}")
