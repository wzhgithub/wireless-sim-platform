"""Fixtures of the enhanced reference engine tests: a real store and a scratch directory."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from wsim.store import SqliteArtifactStore


@pytest.fixture
def store(tmp_path: Path) -> Iterator[SqliteArtifactStore]:
    """An authoritative store with nothing registered yet."""
    with SqliteArtifactStore(tmp_path / "store") as opened:
        yield opened


@pytest.fixture
def work_dir(tmp_path: Path) -> Path:
    """A scratch directory for canonical IR files before they are archived."""
    directory = tmp_path / "work"
    directory.mkdir()
    return directory
