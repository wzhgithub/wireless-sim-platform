"""Content-addressed, immutable object files.

Objects live under ``<store-root>/objects/<category>/<first two hex digits>/<sha256><suffix>``
and are addressed by that store-relative POSIX path (the ``uri`` stored in SQLite and in
every artifact record). Because the file name is the digest of its content, an object can
never be overwritten with different content; the only way an existing object can disagree
with its address is corruption or tampering, and that is always reported, never repaired
silently.

``sha256`` is verified both on write (before an object is reused or a record is registered)
and on read (whenever an object is handed out), so tampered bytes can never be consumed.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

from wsim.contracts import ArtifactIntegrityError

OBJECTS_DIRNAME = "objects"
_CHUNK_SIZE_BYTES = 1 << 20
_CATEGORY_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]*")
_SUFFIX_PATTERN = re.compile(r"\.[a-z0-9]+")
_SHA256_PATTERN = re.compile(r"[0-9a-f]{64}")


def sha256_of_file(path: Path) -> str:
    """Hash a file in bounded memory."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_CHUNK_SIZE_BYTES):
            digest.update(chunk)
    return digest.hexdigest()


def _absolute_local_path(uri: str) -> Path | None:
    """Interpret ``uri`` as an absolute path or ``file://`` URL, else return ``None``."""
    if uri.startswith("file://"):
        parts = urlsplit(uri)
        if parts.netloc not in ("", "localhost") or parts.query or parts.fragment:
            raise ArtifactIntegrityError(
                f"unsupported file URI {uri!r}", details={"uri": uri, "reason": "unsafe_uri"}
            )
        return Path(unquote(parts.path))
    candidate = Path(uri)
    return candidate if candidate.is_absolute() else None


class ContentAddressedFiles:
    """The object namespace of one store root. Instances hold no mutable state."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def put(self, category: str, data: bytes, suffix: str) -> tuple[str, str]:
        """Write immutable bytes under ``category``; return ``(uri, sha256)``.

        Re-putting identical content is a no-op that returns the existing address. If an
        object already occupies that address but no longer hashes to it, the store is
        corrupted and :class:`ArtifactIntegrityError` is raised instead of overwriting.
        """
        if not _CATEGORY_PATTERN.fullmatch(category):
            raise ValueError(
                f"invalid artifact category {category!r}: use lowercase letters, digits, '_' or '-'"
            )
        if not _SUFFIX_PATTERN.fullmatch(suffix):
            raise ValueError(f"invalid artifact suffix {suffix!r}: expected '.<lowercase>'")

        digest = hashlib.sha256(data).hexdigest()
        path = self._object_path(category, digest, suffix)
        if path.exists():
            self._assert_intact(path, self.uri_for(category, digest, suffix), digest)
        else:
            self._write_atomically(path, data)
        return self.uri_for(category, digest, suffix), digest

    def verify(self, uri: str, expected_sha256: str) -> Path:
        """Return the local path of ``uri`` after confirming its content digest."""
        if not _SHA256_PATTERN.fullmatch(expected_sha256.lower()):
            raise ArtifactIntegrityError(
                f"malformed sha256 {expected_sha256!r} for artifact {uri!r}",
                details={
                    "uri": uri,
                    "expected_sha256": expected_sha256,
                    "reason": "malformed_sha256",
                },
            )
        path = self.resolve(uri)
        if not path.is_file():
            raise ArtifactIntegrityError(
                f"artifact file is missing: {uri!r}",
                details={"uri": uri, "expected_sha256": expected_sha256, "reason": "missing"},
            )
        self._assert_intact(path, uri, expected_sha256.lower())
        return path

    def resolve(self, uri: str) -> Path:
        """Map a store-relative URI (or an absolute local path) to a filesystem path."""
        absolute = _absolute_local_path(uri)
        if absolute is not None:
            return absolute
        relative = PurePosixPath(uri)
        if (
            not uri
            or relative.is_absolute()
            or ".." in relative.parts
            or any(ord(character) < 32 for character in uri)
        ):
            raise ArtifactIntegrityError(
                f"unsafe artifact uri {uri!r}: it must stay inside the store",
                details={"uri": uri, "reason": "unsafe_uri"},
            )
        return self._root.joinpath(*relative.parts)

    def uri_for(self, category: str, digest: str, suffix: str) -> str:
        return f"{OBJECTS_DIRNAME}/{category}/{digest[:2]}/{digest}{suffix}"

    def _object_path(self, category: str, digest: str, suffix: str) -> Path:
        return self.resolve(self.uri_for(category, digest, suffix))

    def _assert_intact(self, path: Path, uri: str, expected_sha256: str) -> None:
        actual = sha256_of_file(path)
        if actual != expected_sha256:
            raise ArtifactIntegrityError(
                f"artifact digest mismatch for {uri!r}: expected {expected_sha256}, found {actual}"
                " (the stored object is tampered or corrupted)",
                details={
                    "uri": uri,
                    "expected_sha256": expected_sha256,
                    "actual_sha256": actual,
                    "path": str(path),
                    "reason": "digest_mismatch",
                },
            )

    @staticmethod
    def _write_atomically(path: Path, data: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb", dir=path.parent, prefix=".incoming-", delete=False
            ) as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(handle.name, path)
        except BaseException:
            Path(handle.name).unlink(missing_ok=True)
            raise
