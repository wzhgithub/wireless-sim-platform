"""The park of 滨江科创园 is built from the venue document of the reference page.

``scripts/extract_binjiang_venue.py`` copies that document from the page into the package, beside
the builders that read it. These tests hold the copy to the page, and the script to refusing a
document the builders could not read as they read this one.
"""

from __future__ import annotations

import copy
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from presets_examples.venues.campus_binjiang import reference_document
from scripts.extract_binjiang_venue import (
    REFERENCE_PAGE,
    DocumentError,
    check_document,
    load_document,
)

REPOSITORY = Path(__file__).resolve().parents[2]
SCRIPT = REPOSITORY / "scripts" / "extract_binjiang_venue.py"


@pytest.fixture(scope="module")
def document() -> dict[str, Any]:
    """The venue document as the page holds it."""
    return load_document(REFERENCE_PAGE)


def test_the_park_data_is_the_venue_document_of_the_reference_page() -> None:
    """The copy beside the builders is what the page holds: the script, asked only to check,
    finds nothing to change."""
    checked = subprocess.run(
        [sys.executable, str(SCRIPT), "--check"],
        capture_output=True,
        text=True,
        cwd=REPOSITORY,
        check=False,
    )

    assert checked.returncode == 0, checked.stderr


def test_the_page_holds_the_place_as_one_document_by_its_own_names(
    document: dict[str, Any],
) -> None:
    assert document["id"] == "riverfront-v1"
    assert document["name"] == "滨江科创园"
    assert document["seed"] == 261218
    assert document["units"] == "metres, Y up, X east, Z south, district centre is origin"
    assert document["bounds"] == [-400, -288, 400, 288]
    assert list(document) == [
        "id",
        "name",
        "seed",
        "units",
        "bounds",
        "radio",
        "streetsX",
        "streetsZ",
        "parks",
        "buildings",
        "trees",
        "sites",
        "routes",
        "users",
    ]
    # The page's document is one the script accepts as it is.
    check_document(document)


def test_a_document_whose_site_stands_off_its_roof_is_refused(document: dict[str, Any]) -> None:
    """A base station is placed on the roof its site names; a site that stands elsewhere is not
    one the builders can read."""
    other = copy.deepcopy(document)
    other["sites"][2]["x"] += 1000.0

    with pytest.raises(DocumentError, match="stands off the roof"):
        check_document(other)


def test_a_document_whose_terminal_names_no_route_is_refused(document: dict[str, Any]) -> None:
    other = copy.deepcopy(document)
    other["users"][0]["route"] = len(other["routes"])

    with pytest.raises(DocumentError, match="not placed on a route"):
        check_document(other)


def test_a_document_of_another_place_is_refused(document: dict[str, Any]) -> None:
    other = copy.deepcopy(document)
    other["id"] = "another-place"

    with pytest.raises(DocumentError, match="id is not"):
        check_document(other)


def test_the_builders_read_the_page_document_from_the_copy() -> None:
    """The park's builders read the copy shipped beside them, and the copy is the page's document
    whole: the same sections, by the same numbers."""
    assert reference_document() == load_document(REFERENCE_PAGE)
