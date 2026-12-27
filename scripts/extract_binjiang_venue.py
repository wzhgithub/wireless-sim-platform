"""Extract the venue the reference page embeds and write it beside the park's builders.

The Digital Twin's park, 滨江科创园, is built from the geometry of the reference page
``docs/reference/twin-console/数字孪生实验室_滨江科创园.html`` (ADR-0014). The page holds the place
as one JSON document in a ``script`` block of its own, beside blocks that carry its textures as
images. This script reads that one block — without decoding the images, which are megabytes — and
writes the document to ``presets_examples/venues/data/binjiang_riverfront.json``, where
``presets_examples/venues/campus_binjiang.py`` reads it. The builders never read the page
themselves: the gateway's image carries the package and not ``docs/``.

The page is kept unchanged, so running this again writes the same file. With ``--check`` nothing
is written, and the exit status says whether the file is still what the page holds.

    uv run python scripts/extract_binjiang_venue.py
    uv run python scripts/extract_binjiang_venue.py --check

Before anything is written, the document is checked for what the builders assume of it: its
identifier, that every site stands on the roof it names, and that every terminal is placed on a
route or at a fixed point.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
REFERENCE_PAGE = ROOT / "docs" / "reference" / "twin-console" / "数字孪生实验室_滨江科创园.html"
DATA_FILE = ROOT / "presets_examples" / "venues" / "data" / "binjiang_riverfront.json"

#: The ``id`` of the page's ``script`` block that holds the document, and the document's own
#: ``id``: the place is ``riverfront-v1``, version 1 of the riverfront district.
BLOCK_ID = "cfg"
DOCUMENT_ID = "riverfront-v1"

#: What the builders read of each record, by the section of the document that holds it.
RECORD_FIELDS: dict[str, tuple[str, ...]] = {
    "buildings": ("id", "x", "z", "w", "d", "h", "core"),
    "sites": ("id", "district", "x", "z", "h", "roof"),
    "users": ("id", "kind", "route", "phase", "speed", "service", "xy"),
}

TERMINAL_KINDS = ("walk", "car", "cam")


class DocumentError(Exception):
    """The page's document is not one the park's builders can read as they expect."""


def read_block(page: Path, block_id: str) -> str:
    """The text of the page's ``script`` block of that id.

    The page keeps a block on one line, so the line is found by the block's opening tag and the
    block cut out of it; the rest of the line, which holds the textures, is never decoded.
    """
    opener = f'<script type="application/octet-stream" id="{block_id}">'
    with page.open(encoding="utf-8") as handle:
        for line in handle:
            start = line.find(opener)
            if start >= 0:
                body = start + len(opener)
                return line[body : line.find("</script>", body)]
    raise DocumentError(f"{page.name} holds no script block whose id is {block_id!r}")


def load_document(page: Path) -> dict[str, Any]:
    """The venue document of the reference page."""
    document = json.loads(read_block(page, BLOCK_ID))
    if not isinstance(document, dict):
        raise DocumentError(f"the block {BLOCK_ID!r} of {page.name} is not a JSON object")
    return document


def _records(document: dict[str, Any], section: str) -> list[dict[str, Any]]:
    """The records of one section of the document, each with the fields the builders read."""
    records = document.get(section)
    if not isinstance(records, list):
        raise DocumentError(f"the document's {section!r} is not a list")
    fields = RECORD_FIELDS[section]
    for index, record in enumerate(records):
        if not isinstance(record, dict) or any(field not in record for field in fields):
            raise DocumentError(
                f"{section}[{index}] is not a record with the fields {', '.join(fields)}"
            )
    return records


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_point(value: Any) -> bool:
    return (
        isinstance(value, list) and len(value) == 2 and all(_is_number(member) for member in value)
    )


def check_document(document: dict[str, Any]) -> None:
    """Refuse a document the builders cannot read as they read this one.

    The counts of the place — its buildings, sites, routes and terminals — are not checked here:
    the tests of the venue hold them. What is checked is what the builders assume everywhere: the
    identifier, the fields of every record, that a site stands on the roof it names, and that a
    terminal is placed where its kind is placed.
    """
    if document.get("id") != DOCUMENT_ID:
        raise DocumentError(f"the document's id is not {DOCUMENT_ID!r}")
    if not isinstance(document.get("name"), str) or not isinstance(document.get("seed"), int):
        raise DocumentError("the document has no name or no seed")
    for key in ("bounds", "streetsX", "streetsZ"):
        values = document.get(key)
        if not isinstance(values, list) or not values or not all(_is_number(v) for v in values):
            raise DocumentError(f"the document's {key!r} is not a list of numbers")
    parks = document.get("parks")
    if not isinstance(parks, list) or not all(
        isinstance(park, list) and len(park) == 3 and all(_is_number(v) for v in park[:2])
        for park in parks
    ):
        raise DocumentError("the document's 'parks' are not centres with a style")
    trees = document.get("trees")
    if not isinstance(trees, list) or not all(
        isinstance(tree, list) and len(tree) == 4 and _is_number(tree[2]) and tree[2] > 0
        for tree in trees
    ):
        raise DocumentError("the document's 'trees' are not a place, a height and a kind")

    buildings = _records(document, "buildings")
    for index, record in enumerate(buildings):
        if not all(_is_number(record[field]) for field in ("x", "z", "w", "d", "h")):
            raise DocumentError(f"buildings[{index}] is not placed with numbers")
        if not isinstance(record["core"], bool):
            raise DocumentError(f"buildings[{index}] does not say whether it is in the core")
    identifiers = [record["id"] for record in buildings]
    if len(set(identifiers)) != len(identifiers):
        raise DocumentError("two buildings of the document share an id")
    footprints = {record["id"]: record for record in buildings}
    for site in _records(document, "sites"):
        roof = footprints.get(site["roof"])
        if roof is None or not roof["core"]:
            raise DocumentError(f"the site {site['id']!r} does not stand on a core building")
        if not (
            abs(site["x"] - roof["x"]) <= roof["w"] / 2
            and abs(site["z"] - roof["z"]) <= roof["d"] / 2
        ):
            raise DocumentError(f"the site {site['id']!r} stands off the roof it names")

    routes = document.get("routes")
    if not isinstance(routes, list) or not routes:
        raise DocumentError("the document's 'routes' is not a list of routes")
    route_ids: set[str] = set()
    for index, entry in enumerate(routes):
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("id"), str)
            or not isinstance(entry.get("points"), list)
            or len(entry["points"]) < 3
            or not all(_is_point(point) for point in entry["points"])
        ):
            raise DocumentError(f"routes[{index}] is not a loop of at least three points")
        route_ids.add(entry["id"])
    for index, user in enumerate(_records(document, "users")):
        if user["kind"] not in TERMINAL_KINDS:
            raise DocumentError(f"users[{index}] is of a kind the builders do not place")
        if user["kind"] == "cam":
            if not _is_point(user["xy"]):
                raise DocumentError(f"users[{index}] is a fixed terminal without a point")
        elif not (
            isinstance(user["route"], int)
            and 0 <= user["route"] < len(routes)
            and _is_number(user["phase"])
            and _is_number(user["speed"])
            and user["speed"] > 0
        ):
            raise DocumentError(f"users[{index}] is not placed on a route by a phase")
    if len(route_ids) != len(routes):
        raise DocumentError("two routes of the document share an id")


def render(document: dict[str, Any], page_sha256: str) -> str:
    """The data file as text: where the document came from, and the document as the page has it."""
    provenance = {
        "page": REFERENCE_PAGE.relative_to(ROOT).as_posix(),
        "block_id": BLOCK_ID,
        "page_sha256": page_sha256,
        "document_id": DOCUMENT_ID,
        "document_name": document["name"],
        "document_seed": document["seed"],
    }
    shipped: dict[str, Any] = {"source": provenance, "venue": document}
    return json.dumps(shipped, ensure_ascii=False, indent=1) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Write the venue document of the reference page beside the park's builders."
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="change nothing; exit with 1 if the data file differs from what the page holds",
    )
    args = parser.parse_args(argv)

    try:
        document = load_document(REFERENCE_PAGE)
        check_document(document)
    except DocumentError as error:
        print(f"{REFERENCE_PAGE.name}: {error}", file=sys.stderr)
        return 2
    expected = render(document, hashlib.sha256(REFERENCE_PAGE.read_bytes()).hexdigest())
    shown = DATA_FILE.relative_to(ROOT).as_posix()

    if args.check:
        if DATA_FILE.is_file() and DATA_FILE.read_text(encoding="utf-8") == expected:
            print(f"{shown} is the venue document of {REFERENCE_PAGE.name}")
            return 0
        print(f"{shown} differs from the venue document of {REFERENCE_PAGE.name}", file=sys.stderr)
        return 1

    DATA_FILE.parent.mkdir(parents=True, exist_ok=True)
    DATA_FILE.write_text(expected, encoding="utf-8")
    print(f"wrote {shown} from the block {BLOCK_ID!r} of {REFERENCE_PAGE.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
