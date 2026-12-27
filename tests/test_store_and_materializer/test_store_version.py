"""The mark of the version that wrote a store (ADR-0016: restarts and upgrades).

The store carries, in its root, the version that last wrote it. A gateway refuses to open a store
a newer version wrote: that gateway's schema steps know nothing of what the newer version added,
and would write over it. A store written before the mark existed has none, and is taken to be of
the version that finds it. Everything here goes through the store's public opening: a root
directory given to :class:`SqliteArtifactStore`.
"""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

import wsim
from wsim.store import SqliteArtifactStore
from wsim.store.version import WRITTEN_BY_FILENAME, NewerStoreError

THIS = wsim.__version__


def _shift(version: str, *, by: int) -> str:
    """The version one patch release after ``version``, or one minor release before it."""
    numbers = [int(part) for part in version.split(".")]
    if by > 0:
        numbers[-1] += by
    else:
        # The last part that can stand losing one, so that no part goes below zero.
        place = max(index for index, number in enumerate(numbers) if number > 0)
        numbers[place] -= 1
        numbers[place + 1 :] = [0] * (len(numbers) - place - 1)
    return ".".join(str(number) for number in numbers)


NEWER = _shift(THIS, by=1)
OLDER = _shift(THIS, by=-1)


def written_by(root: Path) -> str | None:
    """The version the mark names, or ``None`` where the store carries no mark."""
    mark = root / WRITTEN_BY_FILENAME
    return None if not mark.exists() else mark.read_text(encoding="utf-8").strip()


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return tmp_path / "store"


def test_a_new_store_carries_the_mark_of_the_version_that_wrote_it(root: Path) -> None:
    with SqliteArtifactStore(root):
        pass

    assert written_by(root) == THIS


def test_a_store_without_a_mark_opens_and_is_taken_to_be_of_the_version_that_finds_it(
    root: Path,
) -> None:
    # A store from before the mark existed: written by the schema alone, with no mark beside it.
    with SqliteArtifactStore(root):
        pass
    (root / WRITTEN_BY_FILENAME).unlink()
    kept = root / "a-record-of-the-old-version"
    kept.write_bytes(b"record")

    with SqliteArtifactStore(root) as store:
        assert store.count_jobs() == 0

    assert written_by(root) == THIS
    assert kept.read_bytes() == b"record"


def test_a_store_marked_by_a_newer_version_is_refused_and_left_as_it_was(root: Path) -> None:
    with SqliteArtifactStore(root):
        pass
    (root / WRITTEN_BY_FILENAME).write_text(f"{NEWER}\n", encoding="utf-8")
    database = root / "authority.sqlite3"
    before = database.read_bytes()

    with pytest.raises(NewerStoreError) as refused, SqliteArtifactStore(root):
        pass

    assert NEWER in str(refused.value)
    assert THIS in str(refused.value)
    # Nothing of the older version is written over the newer version's store: not its mark,
    # not its database.
    assert written_by(root) == NEWER
    assert database.read_bytes() == before


def test_a_store_marked_by_an_older_version_opens_and_is_marked_as_written_by_this_one(
    root: Path,
) -> None:
    with SqliteArtifactStore(root):
        pass
    (root / WRITTEN_BY_FILENAME).write_text(f"{OLDER}\n", encoding="utf-8")

    with SqliteArtifactStore(root) as store:
        store.create_user("alice", "hash", is_admin=True)

    assert written_by(root) == THIS


def test_a_mark_that_names_no_version_is_refused(root: Path) -> None:
    with SqliteArtifactStore(root):
        pass
    (root / WRITTEN_BY_FILENAME).write_text("not a version\n", encoding="utf-8")

    with pytest.raises(NewerStoreError), SqliteArtifactStore(root):
        pass

    assert written_by(root) == "not a version"


def test_the_mark_travels_with_a_copy_of_the_store(root: Path) -> None:
    # A copy of the store is the store's own files: the mark is one of them, so a copy brought
    # back is known for the version that wrote it.
    with SqliteArtifactStore(root):
        pass
    copy = root.parent / "copy"
    shutil.copytree(root, copy)
    (copy / WRITTEN_BY_FILENAME).write_text(f"{NEWER}\n", encoding="utf-8")

    with pytest.raises(NewerStoreError), SqliteArtifactStore(copy):
        pass
    assert written_by(root) == THIS


def test_the_database_of_a_store_opens_as_it_did(root: Path) -> None:
    # The mark is a file beside the database; the database itself is the schema's, unchanged.
    with SqliteArtifactStore(root) as store:
        store.create_user("alice", "hash", is_admin=True)

    connection = sqlite3.connect(root / "authority.sqlite3")
    try:
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master")}
    finally:
        connection.close()
    assert "users" in tables
    assert not [name for name in tables if "version" in name.lower() or "mark" in name.lower()]
