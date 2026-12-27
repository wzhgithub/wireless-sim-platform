"""The mark of the version that wrote a store (ADR-0016: restarts and upgrades).

The store carries, in its root, the version of the platform that last wrote it. A gateway refuses
to open a store a newer version wrote: its own schema steps know nothing of what the newer version
added, and writing over them would lose records. A store written before the mark existed carries
none, and is taken to be of the version that finds it; that version then marks it as its own.

The mark is a file beside the database, not a table in it: it is read before the database is
touched at all, so a refusal leaves the newer version's store exactly as it was, and it travels
with a copy of the store, which is the store's own files.
"""

from __future__ import annotations

import os
from pathlib import Path

from packaging.version import InvalidVersion, Version

import wsim
from wsim.contracts import WsimError

__all__ = [
    "WRITTEN_BY_FILENAME",
    "NewerStoreError",
    "mark_written_by",
    "refuse_newer_store",
    "version_that_wrote",
]

#: The file in the root of the store that names the version that wrote it.
WRITTEN_BY_FILENAME = "written-by-wsim.txt"


class NewerStoreError(WsimError):
    """The store was written by a version newer than the one asked to open it, or its mark names
    no version at all. Nothing of the store has been changed."""

    error_code = "STORE_WRITTEN_BY_NEWER_VERSION"


def version_that_wrote(root: Path) -> str | None:
    """The version the store under ``root`` says wrote it, or ``None`` when it carries no mark."""
    mark = root / WRITTEN_BY_FILENAME
    if not mark.is_file():
        return None
    return mark.read_text(encoding="utf-8").strip()


def mark_written_by(root: Path, version: str) -> None:
    """Record that ``version`` wrote the store under ``root``.

    Nothing is written when the mark already names ``version``. Otherwise the new mark is written
    to a file beside its place and moved over it, so that a gateway stopped while it writes
    leaves either the old mark or the new one, never half of either.
    """
    if version_that_wrote(root) == version:
        return
    mark = root / WRITTEN_BY_FILENAME
    temporary = mark.with_name(f"{WRITTEN_BY_FILENAME}.{os.getpid()}.tmp")
    temporary.write_text(f"{version}\n", encoding="utf-8")
    os.replace(temporary, mark)


def _parsed(text: str, *, where: str) -> Version:
    try:
        return Version(text)
    except InvalidVersion as error:
        raise NewerStoreError(
            f"the store's mark of the version that wrote it names no version: {text!r}",
            details={"written_by": text, "where": where, "this_version": wsim.__version__},
        ) from error


def refuse_newer_store(root: Path, version: str = wsim.__version__) -> None:
    """Raise :class:`NewerStoreError` when the store under ``root`` was written by a version newer
    than ``version``, or by one its mark does not name. A store without a mark is never refused.

    This runs before anything is opened or written in the store.
    """
    written_by = version_that_wrote(root)
    if written_by is None:
        return
    found = _parsed(written_by, where=str(root / WRITTEN_BY_FILENAME))
    opening = _parsed(version, where="this platform's version")
    if found > opening:
        raise NewerStoreError(
            f"the store at {root} was written by wsim {written_by}, which is newer than this"
            f" version ({version}); it is not opened, so that nothing of what that version wrote"
            " is lost",
            details={"written_by": written_by, "this_version": version, "store_root": str(root)},
        )
