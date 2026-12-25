"""Seam S3 — glTF and GLB appearance models: what the store accepts, and where it keeps them.

An imported model is drawn in the console's 3D viewport and is served back to browsers, so
only a glTF 2.0 document is stored: a GLB container with its header whole and its JSON chunk
readable, or a ``.gltf`` JSON file. Anything else — a web page, a corrupted container, a
document of another version — is refused before any of it reaches the object store.
"""

from __future__ import annotations

import hashlib
import struct
from collections.abc import Mapping
from pathlib import Path

import pytest

from wsim.contracts import ArtifactIntegrityError, ResourceNotFoundError, SchemaValidationError
from wsim.store import SqliteArtifactStore
from wsim.store.twin_store import GLTF_CATEGORY, MAX_GLTF_BYTES, TwinStore

GLTF_2 = b'{"asset":{"version":"2.0"},"scenes":[{"nodes":[0]}],"nodes":[{"mesh":0}],"meshes":[]}'
MIB = 1024 * 1024


def glb(document: bytes = GLTF_2, *, binary: bytes = b"") -> bytes:
    """A GLB: the 12-byte header, a JSON chunk padded with spaces, and an optional BIN chunk."""
    json_chunk = document + b" " * (-len(document) % 4)
    bin_chunk = binary + b"\x00" * (-len(binary) % 4)
    total = 12 + 8 + len(json_chunk) + (8 + len(bin_chunk) if binary else 0)
    header = b"glTF" + struct.pack("<II", 2, total)
    chunks = struct.pack("<I", len(json_chunk)) + b"JSON" + json_chunk
    if binary:
        chunks += struct.pack("<I", len(bin_chunk)) + b"BIN\x00" + bin_chunk
    return header + chunks


def stored_objects(artifact_store: SqliteArtifactStore) -> list[str]:
    folder = artifact_store.root / "objects" / GLTF_CATEGORY
    return sorted(str(path.relative_to(artifact_store.root)) for path in folder.rglob("*.*"))


def nothing_is_stored(artifact_store: SqliteArtifactStore) -> bool:
    return not artifact_store.root.joinpath("objects", GLTF_CATEGORY).exists()


# -- what is stored ---------------------------------------------------------------


def test_a_glb_is_stored_by_the_digest_of_its_bytes_under_the_gltf_category(
    twin: TwinStore, artifact_store: SqliteArtifactStore
) -> None:
    model = glb(binary=b"\x00\x01\x02\x03")

    uri, digest = twin.put_gltf_asset(model, "robot-dog.glb")

    assert digest == hashlib.sha256(model).hexdigest()
    assert uri == f"objects/gltf/{digest[:2]}/{digest}.glb"
    assert stored_objects(artifact_store) == [uri]
    assert twin.read_gltf_asset(uri, digest) == model


def test_a_gltf_json_file_is_stored_by_the_digest_of_its_bytes(
    twin: TwinStore, artifact_store: SqliteArtifactStore
) -> None:
    document = b'{\n  "asset": { "version": "2.0" },\n  "extras": {"name": "rack"}\n}'

    uri, digest = twin.put_gltf_asset(document, "equipment-rack.gltf")

    assert digest == hashlib.sha256(document).hexdigest()
    assert uri == f"objects/gltf/{digest[:2]}/{digest}.gltf"
    assert twin.read_gltf_asset(uri, digest) == document


def test_the_same_model_is_stored_once_whatever_its_file_was_called(twin: TwinStore) -> None:
    model = glb()

    first = twin.put_gltf_asset(model, "dog.glb")
    again = twin.put_gltf_asset(model, "DOG.GLB")
    other_name = twin.put_gltf_asset(model, "robot-dog.glb")

    assert again == first
    assert other_name == first


def test_an_asset_is_kept_across_the_store_being_closed_and_opened_again(
    store_root: Path,
) -> None:
    model = glb()
    with SqliteArtifactStore(store_root) as store, TwinStore(store) as twin:
        uri, digest = twin.put_gltf_asset(model, "dog.glb")

    with SqliteArtifactStore(store_root) as store, TwinStore(store) as reopened:
        assert reopened.read_gltf_asset(uri, digest) == model


def test_an_asset_of_exactly_32_mib_is_stored(twin: TwinStore) -> None:
    document = GLTF_2 + b" " * (MAX_GLTF_BYTES - len(GLTF_2))
    assert len(document) == 32 * MIB

    uri, digest = twin.put_gltf_asset(document, "large.gltf")

    assert digest == hashlib.sha256(document).hexdigest()
    assert len(twin.read_gltf_asset(uri, digest)) == 32 * MIB


def test_a_gltf_file_may_begin_with_a_byte_order_mark(twin: TwinStore) -> None:
    """Editors on Windows write one; the document after it is the same glTF."""
    document = b"\xef\xbb\xbf" + GLTF_2

    uri, digest = twin.put_gltf_asset(document, "model.gltf")

    assert twin.read_gltf_asset(uri, digest) == document


# -- reading an asset -------------------------------------------------------------


def test_an_asset_is_read_only_under_the_digest_it_was_stored_with(twin: TwinStore) -> None:
    uri, _ = twin.put_gltf_asset(glb(), "dog.glb")

    with pytest.raises(ArtifactIntegrityError) as refused:
        twin.read_gltf_asset(uri, "0" * 64)

    assert refused.value.http_status == 409


@pytest.mark.parametrize(
    "uri",
    [
        "objects/gltf/00/" + "0" * 64 + ".glb",
        "objects/gltf/00/" + "0" * 64 + ".exe",
        "objects/assets/00/" + "0" * 64 + ".parquet",
        "/etc/passwd",
        "../../etc/passwd",
    ],
    ids=["not_stored", "not_gltf_or_glb", "another_category", "absolute_path", "traversal"],
)
def test_no_asset_is_read_from_an_address_that_is_no_stored_gltf_object(
    twin: TwinStore, uri: str
) -> None:
    """An address alone never names an asset: only the store's own glTF objects are read."""
    with pytest.raises(ResourceNotFoundError) as refused:
        twin.read_gltf_asset(uri, "0" * 64)

    assert refused.value.http_status == 404


# -- a GLB whose header is not whole ---------------------------------------------


@pytest.mark.parametrize(
    ("model", "reason"),
    [
        (b"glTF" + struct.pack("<II", 1, 20) + b"\x00" * 8, "unsupported_version"),
        (b"glTF" + struct.pack("<II", 3, 20) + b"\x00" * 8, "unsupported_version"),
        (b"GLTF" + struct.pack("<II", 2, 20) + b"\x00" * 8, "corrupt_header"),
        (b"", "corrupt_header"),
        (b"glTF\x02\x00\x00\x00", "corrupt_header"),
    ],
    ids=["version_1", "version_3", "other_magic", "empty", "truncated_header"],
)
def test_a_glb_whose_header_is_not_whole_is_refused(
    twin: TwinStore, artifact_store: SqliteArtifactStore, model: bytes, reason: str
) -> None:
    with pytest.raises(SchemaValidationError) as refused:
        twin.put_gltf_asset(model, "model.glb")

    assert refused.value.http_status == 400
    assert refused.value.details["reason"] == reason
    assert nothing_is_stored(artifact_store)


@pytest.mark.parametrize("by", [-4, 1000], ids=["shorter", "longer"])
def test_a_glb_whose_declared_length_is_not_its_own_is_refused(twin: TwinStore, by: int) -> None:
    whole = glb()
    model = whole[:8] + struct.pack("<I", len(whole) + by) + whole[12:]

    with pytest.raises(SchemaValidationError) as refused:
        twin.put_gltf_asset(model, "model.glb")

    assert refused.value.http_status == 400
    assert refused.value.details["reason"] == "length_mismatch"


@pytest.mark.parametrize(
    "model",
    [
        b"glTF" + struct.pack("<II", 2, 12),
        b"glTF" + struct.pack("<II", 2, 28) + struct.pack("<I", 8) + b"BIN\x00" + b"\x00" * 8,
        b"glTF" + struct.pack("<II", 2, 28) + struct.pack("<I", 1000) + b"JSON" + b'{"asset":',
        glb(b'{"asset":{"version":"2.0"}')[:-1] + b"\x00",
        glb(b"<script>alert(1)</script>"),
        glb(b'{"asset":{"version":"1.0"}}'),
        glb(b"[]"),
    ],
    ids=[
        "no_json_chunk",
        "binary_chunk_first",
        "chunk_past_the_end",
        "unreadable_json_chunk",
        "script_in_the_json_chunk",
        "another_version",
        "not_an_object",
    ],
)
def test_a_glb_whose_json_chunk_is_not_a_gltf_2_document_is_refused(
    twin: TwinStore, artifact_store: SqliteArtifactStore, model: bytes
) -> None:
    """The container may be whole and hold nothing a glTF loader can draw."""
    with pytest.raises(SchemaValidationError) as refused:
        twin.put_gltf_asset(model, "model.glb")

    assert refused.value.http_status == 400
    assert nothing_is_stored(artifact_store)


# -- a .gltf file that is no glTF 2.0 JSON document -------------------------------


@pytest.mark.parametrize(
    "document",
    [
        b'{"asset":{"version":"1.0"}}',
        b'{"asset":{}}',
        b'{"asset":"2.0"}',
        b"{}",
        b"[]",
        b'<html><body><script>alert("x")</script></body></html>',
        b'<?xml version="1.0"?><model/>',
        b"\xff\xfe\x00g",
        b"",
        b'{"asset":{"version":"2.0"}} trailing',
    ],
    ids=[
        "another_version",
        "no_version",
        "asset_not_an_object",
        "no_asset",
        "not_an_object",
        "html_script",
        "xml",
        "not_utf8",
        "empty",
        "trailing_garbage",
    ],
)
def test_a_gltf_file_that_is_not_a_gltf_2_json_document_is_refused(
    twin: TwinStore, artifact_store: SqliteArtifactStore, document: bytes
) -> None:
    with pytest.raises(SchemaValidationError) as refused:
        twin.put_gltf_asset(document, "model.gltf")

    assert refused.value.http_status == 400
    assert nothing_is_stored(artifact_store)


def test_a_file_named_gltf_that_holds_a_glb_is_refused_and_the_other_way_round(
    twin: TwinStore,
) -> None:
    """The name says which of the two forms of glTF the bytes should be in."""
    with pytest.raises(SchemaValidationError):
        twin.put_gltf_asset(glb(), "model.gltf")
    with pytest.raises(SchemaValidationError):
        twin.put_gltf_asset(GLTF_2, "model.glb")


@pytest.mark.parametrize("filename", ["model.obj", "model", "model.glb.txt", "model.html", ""])
def test_a_file_that_is_neither_glb_nor_gltf_is_refused(twin: TwinStore, filename: str) -> None:
    with pytest.raises(SchemaValidationError) as refused:
        twin.put_gltf_asset(glb(), filename)

    assert refused.value.http_status == 400
    assert refused.value.details["reason"] == "unsupported_filename"


def test_an_asset_larger_than_32_mib_is_refused_before_any_of_it_is_read(twin: TwinStore) -> None:
    too_large = GLTF_2 + b" " * (32 * MIB + 1 - len(GLTF_2))

    with pytest.raises(SchemaValidationError) as refused:
        twin.put_gltf_asset(too_large, "model.gltf")

    assert refused.value.http_status == 400
    assert refused.value.details["reason"] == "too_large"
    assert refused.value.details["size_bytes"] == 32 * MIB + 1


# -- values JSON has no way to write -----------------------------------------------


@pytest.mark.parametrize(
    "number",
    ["NaN", "Infinity", "-Infinity", "1e999"],
    ids=["nan", "infinity", "-infinity", "too_large_for_a_float"],
)
def test_a_gltf_document_holding_a_number_that_is_not_finite_is_refused(
    twin: TwinStore, artifact_store: SqliteArtifactStore, number: str
) -> None:
    """Python reads ``NaN`` and ``Infinity`` where JSON has no such words, and a number too
    large for a float as an infinity. Stored, either would be a value nothing else can read."""
    document = (
        f'{{"asset":{{"version":"2.0"}},"nodes":[{{"translation":[{number},0,0]}}]}}'.encode()
    )

    with pytest.raises(SchemaValidationError) as refused:
        twin.put_gltf_asset(document, "model.gltf")

    assert refused.value.http_status == 400
    assert nothing_is_stored(artifact_store)


@pytest.mark.parametrize("number", ["NaN", "Infinity"], ids=["nan", "infinity"])
def test_a_glb_whose_json_chunk_holds_a_number_that_is_not_finite_is_refused(
    twin: TwinStore, artifact_store: SqliteArtifactStore, number: str
) -> None:
    document = f'{{"asset":{{"version":"2.0"}},"translation":[{number},0,0]}}'.encode()

    with pytest.raises(SchemaValidationError) as refused:
        twin.put_gltf_asset(glb(document), "model.glb")

    assert refused.value.http_status == 400
    assert nothing_is_stored(artifact_store)


#: Documents whose text holds a surrogate that no second half completes. JSON writes one as
#: an escape, and Python reads that escape into a string that is not text: it could never be
#: written out again as UTF-8.
LONE_SURROGATES: Mapping[str, bytes] = {
    "a_high_surrogate_alone": b'{"asset":{"version":"2.0"},"nodes":[{"name":"\\ud800"}]}',
    "a_low_surrogate_alone": b'{"asset":{"version":"2.0"},"nodes":[{"name":"\\udc00"}]}',
    "a_surrogate_before_an_ordinary_character": (
        b'{"asset":{"version":"2.0"},"nodes":[{"name":"\\ud800A"}]}'
    ),
    "a_surrogate_as_a_name": b'{"asset":{"version":"2.0"},"nodes":{"\\ud800": 1}}',
}


@pytest.mark.parametrize("document", list(LONE_SURROGATES.values()), ids=list(LONE_SURROGATES))
@pytest.mark.parametrize("as_glb", [False, True], ids=["gltf", "glb"])
def test_a_document_holding_an_unpaired_surrogate_is_refused(
    twin: TwinStore, artifact_store: SqliteArtifactStore, document: bytes, as_glb: bool
) -> None:
    model = glb(document) if as_glb else document

    with pytest.raises(SchemaValidationError) as refused:
        twin.put_gltf_asset(model, "model.glb" if as_glb else "model.gltf")

    assert refused.value.http_status == 400
    assert nothing_is_stored(artifact_store)


@pytest.mark.parametrize(
    "name",
    ["\\ud83d\\ude00", "\U0001f600"],
    ids=["as_an_escaped_pair", "written_in_utf8"],
)
def test_a_character_outside_the_basic_plane_is_kept_whatever_way_it_is_written(
    twin: TwinStore, name: str
) -> None:
    """Only a surrogate without its other half is refused: a pair is how JSON writes a
    character outside the basic plane."""
    document = f'{{"asset":{{"version":"2.0"}},"nodes":[{{"name":"{name}"}}]}}'.encode()

    uri, digest = twin.put_gltf_asset(document, "model.gltf")

    assert twin.read_gltf_asset(uri, digest) == document
