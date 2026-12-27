"""``EPHEMERIS``: a snapshot of two-line elements, turned into one canonical asset and read back.

The lines these tests read are made from the analytic model of orbits: a circular orbit of the
model is written as two-line elements, propagated by SGP4, and the places SGP4 gives must be the
places the model gives, as nearly as two theories of one orbit agree. No file of two-line elements
is committed (ADR-0015).
"""

from __future__ import annotations

import hashlib
import math
import time
import tracemalloc
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from sgp4.api import WGS72, Satrec, jday
from sgp4.exporter import export_tle
from typer.testing import CliRunner

from wsim.adapters import ADAPTERS_BY_KIND, TleEphemerisAdapter, adapter_for, ingest_asset
from wsim.adapters.ephemeris import (
    EPHEMERIS_COLUMNS,
    EPHEMERIS_FORMAT,
    greenwich_sidereal_time_deg,
    read_ephemeris_parquet,
    read_tle_snapshot,
)
from wsim.contracts import (
    BindingMap,
    CollectedDataAsset,
    DataAlignmentPolicy,
    DataAssetKind,
    ErrorEnvelope,
    SchemaValidationError,
    SemanticValidationError,
    canonical_json_bytes,
    sha256_bytes,
)
from wsim.engine_ref.orbits import (
    EARTH_RADIUS_M,
    circular_orbit_state,
    mean_motion_radps,
)
from wsim.store import SqliteArtifactStore
from wsim.store.parquet import read_canonical_parquet

#: The instant the simulation's time zero stands at.
ORIGIN_TEXT = "2026-12-26T00:00:00Z"
ORIGIN = datetime(2026, 12, 26, tzinfo=UTC)

#: Three satellites as the analytic model describes one: catalogue number, altitude in metres,
#: inclination, right ascension of the node and phase at the epoch, in degrees.
SAT_A = (90001, 550_000.0, 53.0, 30.0, 10.0)
SAT_B = (90002, 35_786_000.0, 0.0, 0.0, 120.0)
SAT_C = (90003, 1_200_000.0, 97.6, 200.0, 0.0)
NODE_IDS = {"90001": "sat-a", "90002": "sat-b", "90003": "sat-c"}


def two_line_elements(satellite: tuple[int, float, float, float, float]) -> str:
    """The two lines that say, as SGP4 reads them, the circular orbit the analytic model draws
    for ``satellite`` at the origin, with no drag and no eccentricity."""
    satnum, altitude_m, inclination_deg, raan_deg, phase_deg = satellite
    julian_date, fraction = jday(2026, 12, 26, 0, 0, 0.0)
    elements = Satrec()
    elements.sgp4init(
        WGS72,
        "i",
        satnum,
        # Days from the 31st of December 1949, which is where SGP4 counts its epochs from.
        julian_date + fraction - 2433281.5,
        0.0,
        0.0,
        0.0,
        0.0,
        0.0,
        math.radians(inclination_deg),
        math.radians(phase_deg),
        60.0 * mean_motion_radps(altitude_m),
        math.radians(raan_deg),
    )
    return "\n".join(export_tle(elements))


def snapshot(path: Path, *satellites: tuple[int, float, float, float, float]) -> Path:
    """A snapshot of ``satellites`` as a file of two-line elements, each under its name."""
    lines: list[str] = []
    for satellite in satellites:
        lines.append(f"SAT-{satellite[0]}")
        lines.append(two_line_elements(satellite))
    path.mkdir(parents=True, exist_ok=True)
    file = path / "snapshot.txt"
    file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return file


def binding(**changes: object) -> BindingMap:
    fields: dict[str, object] = {
        "raw_to_node_id": NODE_IDS,
        "raw_time_origin_iso": ORIGIN_TEXT,
    }
    return BindingMap.model_validate({**fields, **changes})


def convert(
    file: Path,
    out_dir: Path,
    adapter: TleEphemerisAdapter | None = None,
    policy: DataAlignmentPolicy | None = None,
    **binding_fields: object,
) -> CollectedDataAsset:
    return (adapter or TleEphemerisAdapter()).convert(
        str(file),
        "ephemeris-1",
        "1.0.0",
        binding(**binding_fields),
        policy or DataAlignmentPolicy(),
        out_dir,
    )


def places_of_model(
    satellite: tuple[int, float, float, float, float], sim_time_s: float
) -> np.ndarray:
    """Where the analytic model puts ``satellite`` at ``sim_time_s``, in the frame the adapter
    writes in.

    The model counts a right ascension from the Greenwich meridian as it stands at the origin,
    and the elements from the equinox; the angle between the two is the Earth's sidereal time."""
    _satnum, altitude_m, inclination_deg, raan_deg, phase_deg = satellite
    julian_date, fraction = jday(2026, 12, 26, 0, 0, 0.0)
    from_greenwich = raan_deg - greenwich_sidereal_time_deg(julian_date + fraction)
    return circular_orbit_state(
        altitude_m, inclination_deg, from_greenwich, phase_deg, sim_time_s
    ).position_m


# ---------------------------------------------------------------------------
# What a snapshot becomes
# ---------------------------------------------------------------------------


def test_a_snapshot_made_from_the_analytic_model_gives_the_places_of_the_model(
    tmp_path: Path,
) -> None:
    """SGP4 carries the flattening of the Earth's gravity, which the analytic circle does not, so
    the two drift apart by a few kilometres in ten minutes; a frame mistaken or a minute lost
    would put them thousands of kilometres apart."""
    file = snapshot(tmp_path, SAT_A, SAT_B, SAT_C)
    adapter = TleEphemerisAdapter(step_s=60.0, duration_s=600.0)

    asset = convert(file, tmp_path / "out", adapter)
    table = read_ephemeris_parquet(Path(asset.uri))

    for satellite, node_id in zip((SAT_A, SAT_B, SAT_C), ("sat-a", "sat-b", "sat-c"), strict=True):
        times, positions, _velocities = table.series(node_id)
        for sim_time_s, position in zip(times, positions, strict=True):
            modelled = places_of_model(satellite, float(sim_time_s))
            assert np.linalg.norm(position - modelled) < 50_000.0, (node_id, sim_time_s)


def test_every_satellite_is_written_under_the_node_the_binding_map_names_it(tmp_path: Path) -> None:
    file = snapshot(tmp_path, SAT_A, SAT_C)

    asset = convert(file, tmp_path / "out", TleEphemerisAdapter(step_s=30.0, duration_s=120.0))
    table = read_ephemeris_parquet(Path(asset.uri))

    assert table.node_ids == ("sat-a", "sat-c")
    assert table.table.num_rows == 2 * 5
    times, positions, _velocities = table.series("sat-a")
    assert times == pytest.approx((0.0, 30.0, 60.0, 90.0, 120.0))
    assert positions.shape == (5, 3)
    assert "of 2 two-line element sets" in asset.source_note


def test_the_velocity_of_each_row_carries_the_satellite_to_the_next_row(tmp_path: Path) -> None:
    file = snapshot(tmp_path, SAT_A, SAT_C)

    asset = convert(file, tmp_path / "out", TleEphemerisAdapter(step_s=1.0, duration_s=10.0))
    table = read_ephemeris_parquet(Path(asset.uri))

    for node_id in table.node_ids:
        times, positions, velocities = table.series(node_id)
        moved = positions[1:] - positions[:-1]
        assert moved == pytest.approx(velocities[1:] * np.diff(times)[:, None], rel=1e-3, abs=5.0)


def test_the_same_snapshot_gives_the_same_bytes_and_so_the_same_digest(tmp_path: Path) -> None:
    first_file = snapshot(tmp_path / "one", SAT_A, SAT_B)
    second_file = snapshot(tmp_path / "two", SAT_B, SAT_A)

    first = convert(first_file, tmp_path / "out-1")
    second = convert(second_file, tmp_path / "out-2")

    assert first.sha256 == second.sha256 == hashlib.sha256(Path(first.uri).read_bytes()).hexdigest()
    assert Path(first.uri).read_bytes() == Path(second.uri).read_bytes()


def test_the_asset_says_what_it_is_and_what_it_was_made_from(tmp_path: Path) -> None:
    file = snapshot(tmp_path, SAT_A)

    asset = convert(file, tmp_path / "out")

    assert asset.kind is DataAssetKind.EPHEMERIS
    assert (asset.asset_id, asset.version, asset.schema_version) == ("ephemeris-1", "1.0.0", "1.0")
    assert asset.unit_map == {
        "sim_time_s": "s",
        "x_m": "m",
        "y_m": "m",
        "z_m": "m",
        "vx_mps": "m/s",
        "vy_mps": "m/s",
        "vz_mps": "m/s",
    }
    assert not asset.has_reference_signal_power_s
    assert not asset.has_noise_plus_interference
    assert not asset.has_full_psd
    table, metadata = read_canonical_parquet(Path(asset.uri))
    assert table.schema.names == list(EPHEMERIS_COLUMNS)
    assert metadata["wsim.format"] == EPHEMERIS_FORMAT
    assert metadata["wsim.asset_kind"] == "ephemeris"
    assert metadata["wsim.frame"] == "earth_fixed"
    # The digest is of the element sets themselves, not of the file that holds them.
    elements = read_tle_snapshot(str(file))
    assert metadata["wsim.tle_snapshot_sha256"] == sha256_bytes(
        canonical_json_bytes(sorted(element.lines for element in elements))
    )
    assert metadata["wsim.tle_library"].startswith("sgp4 ")
    assert "two-line" in asset.source_note


def test_ingesting_the_same_snapshot_twice_leaves_one_object_in_the_store(tmp_path: Path) -> None:
    file = snapshot(tmp_path, SAT_A)
    with SqliteArtifactStore(tmp_path / "store") as store:
        first = ingest_asset(
            adapter_for(DataAssetKind.EPHEMERIS),
            str(file),
            "ephemeris-1",
            "1.0.0",
            binding(),
            DataAlignmentPolicy(),
            store,
        )
        second = ingest_asset(
            TleEphemerisAdapter(),
            str(file),
            "ephemeris-1",
            "1.0.0",
            binding(),
            DataAlignmentPolicy(),
            store,
        )

        assert (first.uri, first.sha256) == (second.uri, second.sha256)
        assert first.uri.startswith("objects/assets/")
        assert store.get_asset("ephemeris-1", "1.0.0") == first
        assert store.verify_file_sha256(first.uri, first.sha256).read_bytes() != b""


def test_the_platform_names_the_adapter_by_the_kind_of_the_asset() -> None:
    assert ADAPTERS_BY_KIND[DataAssetKind.EPHEMERIS] is TleEphemerisAdapter
    assert isinstance(adapter_for("ephemeris"), TleEphemerisAdapter)


#: The width of the terminal a command's help is drawn for in a test. Rich reads it from the
#: environment, and it is named here so that the test does not depend on the terminal that runs
#: it: in a narrow one a long word is cut short with an ellipsis, and no adapter would be named
#: in full.
HELP_WIDTH_COLUMNS = "120"


def help_as_one_line(text: str) -> str:
    """A command's help read as one line: the rules of its table are dropped, and its line breaks
    and padding become single spaces, so that a row of the table that wraps is read whole."""
    unwrapped = "".join(char for char in text if not "\u2500" <= char <= "\u257f")
    return " ".join(unwrapped.split())


def test_the_help_of_the_adapter_option_names_the_ephemeris_adapter_among_the_builtin_ones() -> (
    None
):
    """The help of ``wsim ingest --adapter`` lists the platform's own adapter for a snapshot of
    two-line elements, ``ephemeris``, after the four adapters the platform began with. What is
    asserted is the row of ``--adapter`` itself: the help of the file argument names an ephemeris
    as well, so the word alone is found in the help whether or not the option lists the adapter."""
    from wsim.cli.main import app

    explained = CliRunner().invoke(app, ["ingest", "--help"], env={"COLUMNS": HELP_WIDTH_COLUMNS})

    assert explained.exit_code == 0
    assert "per_bler_table | ephemeris" in help_as_one_line(explained.stdout)


def test_the_command_line_refuses_an_unknown_adapter_and_ingests_a_snapshot_with_a_known_one(
    tmp_path: Path,
) -> None:
    """``wsim ingest --adapter ephemeris`` ingests a snapshot of two-line elements through the
    command line and registers the asset the adapter makes, in a store of its own; an adapter the
    platform does not know is refused with a list that holds the ephemeris adapter."""
    from wsim.cli.main import app

    runner = CliRunner()
    file = snapshot(tmp_path, SAT_A, SAT_C)
    store_root = tmp_path / "store"
    ingested = runner.invoke(
        app,
        [
            "ingest",
            str(file),
            "--adapter",
            "ephemeris",
            "--asset-id",
            "ephemeris-1",
            "--binding",
            binding().model_dump_json(),
            "--store-root",
            str(store_root),
            "--json",
        ],
    )
    unknown = runner.invoke(
        app,
        [
            "ingest",
            str(file),
            "--adapter",
            "nope",
            "--asset-id",
            "x",
            "--binding",
            "{}",
            "--store-root",
            str(store_root),
            "--json",
        ],
    )

    assert ingested.exit_code == 0, ingested.output
    asset = CollectedDataAsset.model_validate_json(ingested.stdout)
    assert (asset.asset_id, asset.kind) == ("ephemeris-1", DataAssetKind.EPHEMERIS)
    with SqliteArtifactStore(store_root) as store:
        assert store.get_asset("ephemeris-1", "1.0.0") == asset
        table = read_ephemeris_parquet(store.verify_file_sha256(asset.uri, asset.sha256))
    assert table.node_ids == ("sat-a", "sat-c")

    assert unknown.exit_code == 1
    refused = ErrorEnvelope.model_validate_json(unknown.stdout)
    assert refused.error_code == "RESOURCE_NOT_FOUND"
    assert "ephemeris" in refused.details["known"]


# ---------------------------------------------------------------------------
# Time, and what is refused
# ---------------------------------------------------------------------------


def test_the_simulation_clock_stands_at_the_origin_the_binding_map_names(tmp_path: Path) -> None:
    """A row at simulation time zero is the satellite at the origin. With an epoch offset of
    −60 s the clock starts a minute later, so the first row is what the first asset has at 60 s."""
    file = snapshot(tmp_path, SAT_A)
    plain = read_ephemeris_parquet(Path(convert(file, tmp_path / "out-1").uri))
    shifted = read_ephemeris_parquet(
        Path(
            convert(file, tmp_path / "out-2", policy=DataAlignmentPolicy(epoch_offset_s=-60.0)).uri
        )
    )

    _times, shifted_positions, _velocities = shifted.series("sat-a")
    plain_times, plain_positions, _velocities = plain.series("sat-a")
    [at_sixty] = [index for index, time in enumerate(plain_times) if time == 60.0]
    assert shifted_positions[0] == pytest.approx(plain_positions[at_sixty], abs=1e-3)


@pytest.mark.parametrize(
    "other_spelling",
    ["2026-12-26T08:00:00+08:00", "2026-12-25T19:00:00-05:00", "2026-12-26T00:00:00+00:00"],
    ids=["eight hours east", "five hours west", "zero offset written out"],
)
def test_an_origin_written_with_an_offset_from_utc_names_the_same_instant(
    tmp_path: Path, other_spelling: str
) -> None:
    """The time origin is an instant, whatever clock it is written by. The same instant spelled
    with a time-zone offset puts every satellite where the UTC form does. An origin read by its
    local clock would stand whole hours from the instant it names, and a satellite at 550 km
    goes round its orbit in 95 minutes: nothing would be refused and everything would be
    misplaced."""
    file = snapshot(tmp_path, SAT_A, SAT_B, SAT_C)
    utc_form = read_ephemeris_parquet(Path(convert(file, tmp_path / "out-utc").uri))
    offset_form = read_ephemeris_parquet(
        Path(convert(file, tmp_path / "out-offset", raw_time_origin_iso=other_spelling).uri)
    )

    assert offset_form.node_ids == utc_form.node_ids
    for node_id in utc_form.node_ids:
        utc_times, utc_positions, utc_velocities = utc_form.series(node_id)
        times, positions, velocities = offset_form.series(node_id)
        assert times == pytest.approx(utc_times, abs=1e-9)
        assert positions == pytest.approx(utc_positions, abs=1e-6), other_spelling
        assert velocities == pytest.approx(utc_velocities, abs=1e-9), other_spelling


def test_a_snapshot_whose_time_zero_is_not_said_is_refused(tmp_path: Path) -> None:
    file = snapshot(tmp_path, SAT_A)

    with pytest.raises(SchemaValidationError) as refused:
        convert(file, tmp_path / "out", raw_time_origin_iso="")

    assert "raw_time_origin_iso" in str(refused.value)


def test_a_satellite_the_binding_map_does_not_name_is_refused_and_names_the_culprit(
    tmp_path: Path,
) -> None:
    file = snapshot(tmp_path, SAT_A, SAT_C)

    with pytest.raises(SemanticValidationError) as refused:
        convert(file, tmp_path / "out", raw_to_node_id={"90001": "sat-a"})

    assert "90003" in str(refused.value)


def test_a_binding_map_that_names_one_node_for_two_satellites_is_refused(tmp_path: Path) -> None:
    """A ``Satellite Node`` is in one place at one instant. A ``Binding Map`` that makes two
    satellites of the snapshot one node would write that node in two places at every sample, as
    one satellite that flickered between two orbits, and nothing in the table would say so. The
    import refuses the map before any orbit is propagated, naming the node and both the catalogue
    numbers."""
    file = snapshot(tmp_path, SAT_A, SAT_B, SAT_C)
    out_dir = tmp_path / "out"

    with pytest.raises(SchemaValidationError) as refused:
        convert(
            file,
            out_dir,
            raw_to_node_id={"90001": "sat-a", "90002": "sat-b", "90003": "sat-a"},
        )

    message = str(refused.value)
    assert "sat-a" in message
    assert "90001" in message and "90003" in message
    assert refused.value.details["reason"] == "satellites_share_a_node"
    assert refused.value.details["catalogue_numbers"] == ["90001", "90003"]
    assert not out_dir.exists()


def test_a_line_that_is_not_a_two_line_element_set_is_refused(tmp_path: Path) -> None:
    file = tmp_path / "snapshot.txt"
    file.write_text("SAT-A\nnot a two line element set\n0 0\n", encoding="utf-8")

    with pytest.raises(SchemaValidationError):
        convert(file, tmp_path / "out")


def test_a_snapshot_with_no_satellite_is_refused(tmp_path: Path) -> None:
    file = tmp_path / "snapshot.txt"
    file.write_text("\n \n", encoding="utf-8")

    with pytest.raises(SchemaValidationError):
        convert(file, tmp_path / "out")


def test_a_file_that_is_not_there_is_refused(tmp_path: Path) -> None:
    with pytest.raises(SchemaValidationError):
        convert(tmp_path / "missing.txt", tmp_path / "out")


def test_a_step_of_no_time_or_a_run_of_no_time_is_refused() -> None:
    with pytest.raises(ValueError):
        TleEphemerisAdapter(step_s=0.0)
    with pytest.raises(ValueError):
        TleEphemerisAdapter(duration_s=-1.0)


def test_reading_back_refuses_a_file_that_is_not_an_ephemeris(tmp_path: Path) -> None:
    other = tmp_path / "other.parquet"
    pq.write_table(pa.table({"node_id": ["x"]}), other)

    with pytest.raises(SchemaValidationError):
        read_ephemeris_parquet(other)
    with pytest.raises(SchemaValidationError):
        read_ephemeris_parquet(tmp_path / "missing.parquet")
    with pytest.raises(SchemaValidationError):
        read_ephemeris_parquet(tmp_path)


def test_a_geostationary_element_set_stays_over_the_park(tmp_path: Path) -> None:
    """An element set counts its place from the equinox, and the park is a third of the way round
    from it at the origin. The satellite whose elements say so stands over the park's meridian for
    the whole run, which it could not if the adapter had turned the Earth the wrong way or not
    at all."""
    julian_date, fraction = jday(2026, 12, 26, 0, 0, 0.0)
    over_the_park = (
        90002,
        35_786_000.0,
        0.0,
        0.0,
        120.0 + greenwich_sidereal_time_deg(julian_date + fraction),
    )
    file = snapshot(tmp_path, over_the_park)

    asset = convert(file, tmp_path / "out", TleEphemerisAdapter(step_s=600.0, duration_s=1800.0))
    table = read_ephemeris_parquet(Path(asset.uri))

    _times, positions, _velocities = table.series("sat-b")
    for position in positions:
        longitude_deg = math.degrees(math.atan2(position[1], position[0]))
        latitude_deg = math.degrees(math.asin(position[2] / math.hypot(*position)))
        assert longitude_deg == pytest.approx(120.0, abs=0.1)
        # Within a few kilometres of the equator: SGP4's orbit feels the Earth's flattening.
        assert latitude_deg == pytest.approx(0.0, abs=0.05)
        assert math.hypot(*position) == pytest.approx(EARTH_RADIUS_M + 35_786_000.0, rel=1e-3)


# ---------------------------------------------------------------------------
# The lines themselves
# ---------------------------------------------------------------------------


def test_a_set_is_read_under_its_catalogue_number_and_the_name_above_it(tmp_path: Path) -> None:
    file = snapshot(tmp_path, SAT_A)

    [element] = read_tle_snapshot(str(file))

    assert element.catalogue_number == "90001"
    assert element.name == "SAT-90001"
    assert element.satrec.satnum == 90001


def test_a_line_that_fails_its_checksum_is_refused(tmp_path: Path) -> None:
    good = two_line_elements(SAT_A).split("\n")
    tampered = good[0][:-1] + (str(int(good[0][-1]) + 1) if good[0][-1] != "9" else "0")
    file = tmp_path / "snapshot.txt"
    file.write_text("\n".join((tampered, good[1])) + "\n", encoding="utf-8")

    with pytest.raises(SchemaValidationError) as refused:
        convert(file, tmp_path / "out")

    assert refused.value.details["reason"] == "malformed_element_set"


def test_a_satellite_listed_twice_is_refused(tmp_path: Path) -> None:
    lines = two_line_elements(SAT_A)
    file = tmp_path / "snapshot.txt"
    file.write_text(f"{lines}\n{lines}\n", encoding="utf-8")

    with pytest.raises(SchemaValidationError) as refused:
        convert(file, tmp_path / "out")

    assert refused.value.details["reason"] == "duplicate_satellite"


def test_a_catalogue_number_is_read_without_its_leading_zeros(tmp_path: Path) -> None:
    """The columns of a line hold a catalogue number in five digits, so a small one is written
    with leading zeros. Its raw id is the number, without them."""
    small = (9001, 550_000.0, 53.0, 30.0, 10.0)
    file = snapshot(tmp_path, small)
    assert read_tle_snapshot(str(file))[0].lines[0].startswith("1 09001U")

    asset = convert(file, tmp_path / "out", raw_to_node_id={"9001": "sat-small"})

    assert asset.kind is DataAssetKind.EPHEMERIS
    assert read_ephemeris_parquet(Path(asset.uri)).node_ids == ("sat-small",)


def test_the_earth_has_turned_as_much_at_an_instant_as_the_almanacs_say() -> None:
    """Two checks of the sidereal time against the sky. At the epoch J2000.0 the Greenwich
    meridian is 280.46 degrees from the equinox, which is how the expression is defined; and at
    midnight around the autumn equinox, when the Sun stands twelve hours from the equinox, the
    meridian is back under the equinox."""
    assert greenwich_sidereal_time_deg(2451545.0) == pytest.approx(280.46061837, abs=1e-6)

    midnight, fraction = jday(2026, 9, 23, 0, 0, 0.0)
    turned = greenwich_sidereal_time_deg(midnight + fraction)
    assert min(turned, 360.0 - turned) < 2.0


# ---------------------------------------------------------------------------
# What the import costs
# ---------------------------------------------------------------------------

#: The import's budget, which ADR-0015 asks for ahead of every piece of satellite work: a
#: catalogue of ``BUDGET_SATELLITES`` satellites on the default grid is imported in under
#: ``BUDGET_SECONDS`` and, while it runs, Python allocates less than ``BUDGET_MEMORY_BYTES`` at
#: its peak. The catalogue is the size of the first orbital shell of Starlink; on the default grid
#: of one second over ten minutes it is 264,440 rows. Measured, the import takes under a second
#: and allocates 30 MB at its peak; holding every row as Python objects, as it once did, it
#: allocated 159 MB.
BUDGET_SATELLITES = 440
BUDGET_SECONDS = 10.0
BUDGET_MEMORY_BYTES = 70_000_000


def catalogue(count: int) -> tuple[tuple[int, float, float, float, float], ...]:
    """``count`` satellites as the first orbital shell of Starlink has them: at 550 km and 53°,
    each on a plane and at a place of its own."""
    return tuple(
        (70000 + index, 550_000.0, 53.0, (index * 5.0) % 360.0, (index * 7.3) % 360.0)
        for index in range(count)
    )


def test_the_import_of_a_catalogue_stays_within_its_budget_of_time_and_memory(
    tmp_path: Path,
) -> None:
    """A row of the table is 64 bytes of numbers. An import that keeps every row as Python
    objects until the file is written needs several times that for each, and a catalogue of
    Starlink's whole first generation would need gigabytes; the samples are gathered in arrays
    instead, and this test holds the import to what that costs."""
    file = snapshot(tmp_path, *catalogue(BUDGET_SATELLITES))
    node_ids = {str(70000 + index): f"sat-{index:04d}" for index in range(BUDGET_SATELLITES)}

    started = time.perf_counter()
    asset = convert(file, tmp_path / "out-timed", raw_to_node_id=node_ids)
    seconds = time.perf_counter() - started
    tracemalloc.start()
    try:
        convert(file, tmp_path / "out-traced", raw_to_node_id=node_ids)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    table = read_ephemeris_parquet(Path(asset.uri))
    assert table.table.num_rows == BUDGET_SATELLITES * 601
    assert len(table.node_ids) == BUDGET_SATELLITES
    assert seconds < BUDGET_SECONDS, f"the import took {seconds:.2f} s"
    assert peak < BUDGET_MEMORY_BYTES, f"the import allocated {peak / 1e6:.1f} MB at its peak"
