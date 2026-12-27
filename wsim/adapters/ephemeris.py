"""``EPHEMERIS``: the place of each satellite at each simulation time, imported from a snapshot of
two-line element sets.

A two-line element set is the form in which orbit catalogues publish a satellite's orbit: two
fixed-width lines that carry a catalogue number, the instant of the epoch, and the elements of the
orbit. A snapshot is many of them, each under an optional line naming the satellite. ADR-0015
lets a run take the places of its satellites from such a snapshot instead of from the analytic
model, and keeps the snapshot out of the repository: it is brought in as a ``Collected Data
Asset``, held by the digest of its content.

The raw input is a text file. Each set is read and propagated by SGP4 (the ``sgp4`` package,
python-sgp4), so the lines must be well formed: each has its checksum, and the two carry one
catalogue number. A satellite's raw id is its catalogue number as decimal digits, without leading
zeros; ``BindingMap.raw_to_node_id`` names the node each becomes, and an id the map does not name
is refused, as it is for every other kind of asset. So is a map that names one node for two
satellites of the snapshot: a ``Satellite Node`` is in one place at one instant.

A two-line element set is dated absolutely, by its epoch, and SGP4 propagates from that instant.
``BindingMap.raw_time_origin_iso`` therefore says at which instant the simulation's time zero
stands, and is required: without it no place can be put on the simulation's clock. It is an
ISO-8601 instant, and is read as one: the same instant spelled in any zone puts the satellites
where the UTC spelling does. The ``DataAlignmentPolicy`` is recorded with the asset: its
``epoch_offset_s`` moves the clock, and its resampling and out-of-range rules are for whoever
reads the table back.

The canonical asset is one Parquet table with the columns ``node_id``, ``sim_time_s``, ``x_m``,
``y_m``, ``z_m``, ``vx_mps``, ``vy_mps`` and ``vz_mps``: one row per satellite per sample, from
simulation time zero to the length of the run in steps of ``step_s``, sorted by node and by time.
Positions are in metres and velocities in metres per second, in the frame fixed to the Earth —
``z`` along the Earth's axis and ``x`` through the Greenwich meridian — which is the frame
``wsim.engine_ref.orbits`` gives places in. SGP4 gives places in a frame that does not turn with
the Earth; each is turned into the Earth-fixed one by the Greenwich sidereal time of its instant.
The file says what it is in its file-level metadata and records the digest of the snapshot it was
made from, so the same element sets always give the same bytes and the same ``sha256``,
whatever the order they are listed in.
"""

from __future__ import annotations

import math
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import pyarrow as pa
import pyarrow.compute
import pyarrow.parquet as pq
import sgp4
from sgp4.api import SGP4_ERRORS, Satrec, jday
from sgp4.io import compute_checksum

from wsim.adapters.alignment import parse_instant
from wsim.adapters.canonical import (
    ALIGNMENT_POLICY_KEY,
    ASSET_KIND_KEY,
    ASSET_SCHEMA_VERSION,
    ASSET_SCHEMA_VERSION_KEY,
    AUDIT_KEY,
    BINDING_MAP_KEY,
    map_raw_id,
    unit_map,
    validate_binding,
)
from wsim.adapters.raw import local_path
from wsim.contracts import (
    BindingMap,
    CollectedDataAsset,
    DataAlignmentPolicy,
    DataAssetKind,
    SchemaValidationError,
    canonical_json_bytes,
    sha256_bytes,
)
from wsim.materializer.ir_formats import IrColumn
from wsim.store.artifacts import sha256_of_file
from wsim.store.parquet import write_canonical_parquet

#: The ``wsim.format`` a canonical ephemeris carries in its file-level metadata.
EPHEMERIS_FORMAT = "wsim-ephemeris"
#: The ``wsim.schema_version`` a canonical ephemeris carries.
EPHEMERIS_SCHEMA_VERSION = "1.0"
FORMAT_KEY = "wsim.format"
SCHEMA_VERSION_KEY = "wsim.schema_version"
#: The key of the digest of the two-line element sets the asset was made from.
SNAPSHOT_DIGEST_KEY = "wsim.tle_snapshot_sha256"
LIBRARY_KEY = "wsim.tle_library"
FRAME_KEY = "wsim.frame"
#: The frame the places are given in: the one fixed to the Earth.
EARTH_FIXED_FRAME = "earth_fixed"

#: The angular velocity of the Earth's turning, in rad/s, as the sidereal time turns with it:
#: 360.98564736629 degrees in a day of 86,400 s, which is one turn in 86,164.0905 s.
EARTH_ANGULAR_VELOCITY_RADPS = math.radians(360.98564736629) / 86_400.0

EPHEMERIS_SCHEMA = pa.schema(
    [
        IrColumn("node_id", pa.string()).to_field(),
        IrColumn("sim_time_s", pa.float64(), unit="s").to_field(),
        IrColumn("x_m", pa.float64(), unit="m").to_field(),
        IrColumn("y_m", pa.float64(), unit="m").to_field(),
        IrColumn("z_m", pa.float64(), unit="m").to_field(),
        IrColumn("vx_mps", pa.float64(), unit="m/s").to_field(),
        IrColumn("vy_mps", pa.float64(), unit="m/s").to_field(),
        IrColumn("vz_mps", pa.float64(), unit="m/s").to_field(),
    ]
)
EPHEMERIS_COLUMNS = tuple(EPHEMERIS_SCHEMA.names)

#: The length of each of the two lines of an element set, and the columns its number occupies.
_TLE_LINE_LENGTH = 69
_SECONDS_A_DAY = 86_400.0
_POSITION_COLUMNS = ("x_m", "y_m", "z_m")
_VELOCITY_COLUMNS = ("vx_mps", "vy_mps", "vz_mps")


# ---------------------------------------------------------------------------
# the snapshot
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TwoLineElement:
    """One satellite of a snapshot, as SGP4 reads its two lines."""

    catalogue_number: str
    """The satellite's catalogue number as decimal digits without leading zeros: its raw id."""
    name: str
    """The line above the two in the file, without surrounding whitespace; empty without one."""
    lines: tuple[str, str]
    """The two lines themselves, as the file gives them."""
    satrec: Satrec


def _refused(uri: str, reason: str, message: str, **details: Any) -> SchemaValidationError:
    return SchemaValidationError(message, details={"uri": uri, "reason": reason, **details})


def _is_line_of(line: str, number: str) -> bool:
    return line.startswith(f"{number} ") and len(line) == _TLE_LINE_LENGTH


def _catalogue_number(line: str) -> str:
    """The catalogue number a line carries in its columns 3 to 7, without leading zeros."""
    digits = line[2:7]
    if not digits.strip().isdigit():
        raise ValueError(f"columns 3 to 7 hold a catalogue number, and hold {digits!r}")
    return str(int(digits))


def _check_line(line: str, number: str, where: str) -> None:
    if not _is_line_of(line, number):
        raise ValueError(
            f"the line at {where} is {len(line)} characters long and begins {line[:2]!r}; a line of"
            f" a two-line element set is {_TLE_LINE_LENGTH} characters long and begins"
            f" {number + ' '!r}"
        )
    if int(line[-1]) != compute_checksum(line):
        raise ValueError(f"the line at {where} fails its checksum: {line!r}")


def _numbered_lines(text: str) -> Iterator[tuple[int, str]]:
    """Every line of ``text`` that holds something, with its number, from one."""
    for number, raw in enumerate(text.split("\n"), start=1):
        line = raw.rstrip("\r")
        if line.strip():
            yield number, line


def read_tle_snapshot(raw_uri: str) -> tuple[TwoLineElement, ...]:
    """Every satellite of a snapshot of two-line elements, in the order the file lists them.

    The file is text. Each set is two lines, the first beginning ``1 `` and the second ``2 ``, and
    may stand under a line that names the satellite. Blank lines are skipped. A file that is not
    there, a line that is not where it should be or fails its checksum, two lines that carry two
    catalogue numbers, and a satellite listed twice are refused with
    :class:`SchemaValidationError`.
    """
    path = local_path(raw_uri)
    if not path.is_file():
        raise _refused(raw_uri, "missing_file", message=f"snapshot {raw_uri!r} not found")
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise _refused(
            raw_uri,
            "unreadable_file",
            message=f"snapshot {raw_uri!r} cannot be read as text: {exc}",
        ) from exc

    numbered = _numbered_lines(text)
    elements: list[TwoLineElement] = []
    listed_at: dict[str, int] = {}
    for line_number, line in numbered:
        name = ""
        if not _is_line_of(line, "1"):
            name, (line_number, line) = line.strip(), next(numbered, (line_number, ""))
            if not _is_line_of(line, "1"):
                raise _refused(
                    raw_uri,
                    "missing_element_set",
                    message=f"snapshot {raw_uri!r} names a satellite and gives no two-line element"
                    f" set for it before line {line_number}",
                )
        second_line_number, second_line = next(numbered, (line_number, ""))
        if not _is_line_of(second_line, "2"):
            raise _refused(
                raw_uri,
                "missing_second_line",
                message=f"snapshot {raw_uri!r} gives a first line at {line_number} and no second"
                " line after it",
            )
        try:
            _check_line(line, "1", f"line {line_number}")
            _check_line(second_line, "2", f"line {second_line_number}")
            catalogue_number = _catalogue_number(line)
            if catalogue_number != _catalogue_number(second_line):
                raise ValueError(
                    f"the lines at {line_number} and {second_line_number} carry two catalogue"
                    f" numbers: {catalogue_number} and {_catalogue_number(second_line)}"
                )
            satrec = Satrec.twoline2rv(line, second_line)
        except ValueError as exc:
            raise _refused(
                raw_uri, "malformed_element_set", message=f"snapshot {raw_uri!r}: {exc}"
            ) from exc
        if catalogue_number in listed_at:
            raise _refused(
                raw_uri,
                "duplicate_satellite",
                message=f"snapshot {raw_uri!r} lists satellite {catalogue_number} twice, at lines"
                f" {listed_at[catalogue_number]} and {line_number}",
            )
        listed_at[catalogue_number] = line_number
        elements.append(TwoLineElement(catalogue_number, name, (line, second_line), satrec))
    if not elements:
        raise _refused(
            raw_uri, "empty_snapshot", message=f"snapshot {raw_uri!r} holds no element set"
        )
    return tuple(elements)


# ---------------------------------------------------------------------------
# the turning of the Earth
# ---------------------------------------------------------------------------


def greenwich_sidereal_time_deg(julian_date: float) -> float:
    """The Greenwich mean sidereal time at ``julian_date``, in degrees in ``[0, 360)``.

    It is the angle through which the Earth has turned from the equinox of the date to the
    Greenwich meridian: the angle between the frame SGP4 gives places in and the one fixed to the
    Earth. The expression is the one the International Astronomical Union adopted in 1982, in
    which universal time stands in for the rotation of the Earth to well within a second of arc.
    """
    centuries = (julian_date - 2451545.0) / 36525.0
    degrees = (
        280.46061837
        + 360.98564736629 * (julian_date - 2451545.0)
        + 0.000387933 * centuries**2
        - centuries**3 / 38_710_000.0
    )
    return degrees % 360.0


def _column(samples: npt.NDArray[np.float64], axis: int) -> npt.NDArray[np.float64]:
    """One coordinate of ``samples`` — three numbers for each sample of each satellite, the
    satellites in the order of the table — as one flat column."""
    return np.ascontiguousarray(samples[..., axis]).reshape(-1)


def _julian_date(instant: datetime) -> tuple[float, float]:
    """The Julian date of ``instant`` — a datetime that knows its zone — as SGP4 takes it: a whole
    day and a fraction of a day.

    The instant is read by the clock of UTC, whatever zone it was written in. SGP4 dates an element
    set by UTC, and the origin has to meet it there: read by its own local clock, an origin
    written eight hours east of UTC would stand eight hours from the instant it names.
    """
    utc = instant.astimezone(UTC)
    whole, fraction = jday(
        utc.year,
        utc.month,
        utc.day,
        utc.hour,
        utc.minute,
        utc.second + utc.microsecond * 1e-6,
    )
    return float(whole), float(fraction)


# ---------------------------------------------------------------------------
# the adapter
# ---------------------------------------------------------------------------


def _refuse_a_node_shared_by_satellites(
    uri: str, elements: tuple[TwoLineElement, ...], node_ids: list[str]
) -> None:
    """Refuse a ``Binding Map`` that names one node for two satellites of the snapshot.

    Each satellite of ``elements`` is mapped to the node of the same place in ``node_ids``. Two
    satellites written under one node would put that node in two places at every sample, as one
    satellite that flickered between two orbits, and nothing in the table would say so. The
    refusal names the node and every catalogue number mapped to it.
    """
    satellites_of: dict[str, list[str]] = {}
    for element, node_id in zip(elements, node_ids, strict=True):
        satellites_of.setdefault(node_id, []).append(element.catalogue_number)
    for node_id, numbers in sorted(satellites_of.items()):
        if len(numbers) > 1:
            raise _refused(
                uri,
                "satellites_share_a_node",
                message=(
                    f"BindingMap.raw_to_node_id names one node for {len(numbers)} satellites of"
                    f" snapshot {uri!r}: node {node_id!r} is the node of catalogue numbers"
                    f" {', '.join(numbers)}. A Satellite Node is in one place at one instant;"
                    " name each satellite a node of its own"
                ),
                node_id=node_id,
                catalogue_numbers=numbers,
            )


class TleEphemerisAdapter:
    """Turn a snapshot of two-line elements into a canonical ``EPHEMERIS`` asset.

    ``step_s`` is the time between two samples of a satellite and ``duration_s`` the length of the
    run the ephemeris is made for: a satellite is written at every step from simulation time zero
    to ``duration_s``, both ends included. The defaults suit one pass of a low satellite.

    The ``Binding Map`` is read before any orbit is propagated. A satellite it does not name is
    refused, and so is a map that names one node for two satellites: the error is a
    :class:`SchemaValidationError` naming the node and the catalogue numbers.

    The memory the import needs follows the size of the table: its samples are gathered in arrays
    and written once, so a row costs its 64 bytes of numbers — twice that, at the peak, while the
    columns are laid out — and never a Python object of its own. A finer grid or a longer run
    multiplies the rows, and ``step_s`` and ``duration_s`` are there to choose both for a
    catalogue.
    """

    kind = DataAssetKind.EPHEMERIS

    def __init__(self, *, step_s: float = 1.0, duration_s: float = 600.0) -> None:
        if not math.isfinite(step_s) or step_s <= 0.0:
            raise ValueError(f"step_s is {step_s}, and must be a number greater than zero")
        if not math.isfinite(duration_s) or duration_s <= 0.0:
            raise ValueError(f"duration_s is {duration_s}, and must be a number greater than zero")
        self.step_s = float(step_s)
        self.duration_s = float(duration_s)

    def convert(
        self,
        raw_uri: str,
        asset_id: str,
        version: str,
        binding: BindingMap,
        policy: DataAlignmentPolicy,
        out_dir: Path,
    ) -> CollectedDataAsset:
        """Ingest ``raw_uri`` into a canonical Parquet asset staged under ``out_dir``."""
        validate_binding(binding)
        if not binding.raw_time_origin_iso:
            raise SchemaValidationError(
                "a snapshot of two-line elements is dated by the epoch of each of its sets, so"
                " BindingMap.raw_time_origin_iso must say at which instant the simulation's time"
                " zero stands",
                details={
                    "uri": raw_uri,
                    "reason": "no_time_origin",
                    "binding_field": "raw_time_origin_iso",
                },
            )
        elements = read_tle_snapshot(raw_uri)
        origin = parse_instant(binding.raw_time_origin_iso, what="BindingMap.raw_time_origin_iso")
        origin_jd, origin_fraction = _julian_date(origin)
        sample_count = int(math.floor(self.duration_s / self.step_s + 1e-9)) + 1
        # The digest is of the element sets and not of the file: two files that list the same
        # satellites in another order are the same snapshot, and give the same asset.
        snapshot_digest = sha256_bytes(
            canonical_json_bytes(sorted(element.lines for element in elements))
        )

        # Every satellite's node is named before any orbit is propagated.
        node_ids = [
            map_raw_id(
                element.catalogue_number,
                binding,
                binding_field="raw_to_node_id",
                column="catalogue number",
                row=row,
            )
            for row, element in enumerate(elements)
        ]
        # Every satellite its own node, before any orbit is propagated.
        _refuse_a_node_shared_by_satellites(raw_uri, elements, node_ids)
        # The satellites are propagated in the order of their nodes and each one's samples in the
        # order of time, so the table is ordered by node and by time and the order of the
        # snapshot's sets does not reach the file. The samples are gathered in arrays, which hold
        # the 64 bytes of numbers a row is, and never as a Python object for each row: a catalogue
        # of the size of Starlink's would otherwise need gigabytes before a byte is written.
        order = sorted(range(len(elements)), key=node_ids.__getitem__)
        sim_times_s = [sample * self.step_s for sample in range(sample_count)]
        positions_m = np.empty((len(elements), sample_count, 3), dtype=np.float64)
        velocities_mps = np.empty_like(positions_m)
        for row, index in enumerate(order):
            element = elements[index]
            for sample, sim_time_s in enumerate(sim_times_s):
                position, velocity = self._propagate(
                    element, origin_jd, origin_fraction, sim_time_s - policy.epoch_offset_s
                )
                positions_m[row, sample] = position
                velocities_mps[row, sample] = velocity

        audit = {
            "satellites": len(elements),
            "rows": len(elements) * sample_count,
            "step_s": self.step_s,
            "duration_s": self.duration_s,
            "sample_count": sample_count,
            "epoch_offset_s": policy.epoch_offset_s,
            "time_origin_iso": binding.raw_time_origin_iso,
            "satellite_numbers": sorted(element.catalogue_number for element in elements),
            "node_ids": sorted(set(node_ids)),
        }
        path = Path(out_dir) / f"{_safe(asset_id)}__{_safe(version)}.parquet"
        write_canonical_parquet(
            pa.table(
                {
                    "node_id": pa.array(
                        np.repeat([node_ids[index] for index in order], sample_count),
                        type=pa.string(),
                    ),
                    "sim_time_s": np.tile(sim_times_s, len(elements)),
                    **{
                        name: _column(positions_m, axis)
                        for axis, name in enumerate(_POSITION_COLUMNS)
                    },
                    **{
                        name: _column(velocities_mps, axis)
                        for axis, name in enumerate(_VELOCITY_COLUMNS)
                    },
                },
                schema=EPHEMERIS_SCHEMA,
            ),
            path,
            metadata={
                FORMAT_KEY: EPHEMERIS_FORMAT,
                SCHEMA_VERSION_KEY: EPHEMERIS_SCHEMA_VERSION,
                ASSET_KIND_KEY: self.kind.value,
                ASSET_SCHEMA_VERSION_KEY: ASSET_SCHEMA_VERSION,
                FRAME_KEY: EARTH_FIXED_FRAME,
                SNAPSHOT_DIGEST_KEY: snapshot_digest,
                LIBRARY_KEY: f"sgp4 {sgp4.__version__}",
                BINDING_MAP_KEY: canonical_json_bytes(binding).decode("utf-8"),
                ALIGNMENT_POLICY_KEY: canonical_json_bytes(policy).decode("utf-8"),
                AUDIT_KEY: canonical_json_bytes(audit).decode("utf-8"),
            },
        )
        return CollectedDataAsset(
            asset_id=asset_id,
            version=version,
            kind=self.kind,
            uri=str(path),
            sha256=sha256_of_file(path),
            schema_version=ASSET_SCHEMA_VERSION,
            unit_map=unit_map(EPHEMERIS_SCHEMA),
            source_note=(
                f"{self.kind.value} asset schema {ASSET_SCHEMA_VERSION}; format {EPHEMERIS_FORMAT}"
                f" {EPHEMERIS_SCHEMA_VERSION}; from a snapshot of {len(elements)} two-line element"
                f" sets of digest {snapshot_digest}; propagated by sgp4 {sgp4.__version__};"
                f" step_s={self.step_s:g}; duration_s={self.duration_s:g};"
                f" rows={len(elements) * sample_count}"
            ),
        )

    def _propagate(
        self, element: TwoLineElement, origin_jd: float, origin_fraction: float, seconds: float
    ) -> tuple[tuple[float, float, float], tuple[float, float, float]]:
        """The satellite's place ``seconds`` after the time origin, in metres, and its velocity, in
        metres per second, in the frame fixed to the Earth."""
        fraction = origin_fraction + seconds / _SECONDS_A_DAY
        error, position_km, velocity_km_per_s = element.satrec.sgp4(origin_jd, fraction)
        if error != 0 or position_km is None:
            raise SchemaValidationError(
                f"SGP4 could not propagate satellite {element.catalogue_number} to {seconds:g} s"
                f" after the time origin: {SGP4_ERRORS.get(error, error)!r}",
                details={
                    "catalogue_number": element.catalogue_number,
                    "seconds": seconds,
                    "sgp4_error": error,
                },
            )
        # SGP4 gives places in a frame that does not turn with the Earth; each is turned into the
        # Earth-fixed one by the Greenwich sidereal time of its instant.
        angle = math.radians(greenwich_sidereal_time_deg(origin_jd + fraction))
        cosine, sine = math.cos(angle), math.sin(angle)
        x_km, y_km, z_km = position_km
        vx, vy, vz = velocity_km_per_s
        x_m, y_m = 1000.0 * (cosine * x_km + sine * y_km), 1000.0 * (cosine * y_km - sine * x_km)
        # The frame turns with the Earth, so a point at rest in it moves in the frame SGP4 uses:
        # the Earth-fixed velocity is SGP4's less the velocity of the ground turning under the
        # satellite, which is the turning of the Earth carried by where the satellite is.
        return (
            (x_m, y_m, 1000.0 * z_km),
            (
                1000.0 * (cosine * vx + sine * vy) + EARTH_ANGULAR_VELOCITY_RADPS * y_m,
                1000.0 * (cosine * vy - sine * vx) - EARTH_ANGULAR_VELOCITY_RADPS * x_m,
                1000.0 * vz,
            ),
        )


def _safe(text: str) -> str:
    return (
        "".join(
            character if character.isalnum() or character in "._-" else "_" for character in text
        )
        or "x"
    )


# ---------------------------------------------------------------------------
# reading the canonical table back
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class EphemerisTable:
    """Every place a canonical ephemeris file holds, with what the file says about itself."""

    table: pa.Table
    metadata: dict[str, str]

    @property
    def node_ids(self) -> tuple[str, ...]:
        """The nodes the ephemeris gives places for, each named once, in order."""
        return tuple(dict.fromkeys(self.table.column("node_id").to_pylist()))

    def series(
        self, node_id: str
    ) -> tuple[npt.NDArray[np.float64], npt.NDArray[np.float64], npt.NDArray[np.float64]]:
        """The samples of ``node_id`` in time order: the simulation times, the positions in metres
        as rows ``x, y, z``, and the velocities in metres per second as rows likewise.

        :class:`KeyError` when the ephemeris holds no such node.
        """
        if node_id not in self.node_ids:
            raise KeyError(node_id)
        rows = self.table.filter(pyarrow.compute.equal(self.table.column("node_id"), node_id))
        times = np.asarray(rows.column("sim_time_s").to_numpy(), dtype=np.float64)
        positions = np.stack([rows.column(name).to_numpy() for name in _POSITION_COLUMNS], axis=1)
        velocities = np.stack([rows.column(name).to_numpy() for name in _VELOCITY_COLUMNS], axis=1)
        return times, positions, velocities


def read_ephemeris_parquet(path: Path) -> EphemerisTable:
    """Read a canonical ephemeris file back.

    A file that is missing, cannot be read as Parquet, is not an ephemeris as the adapter writes
    one, or holds no row, is refused with :class:`SchemaValidationError`.
    """
    where = str(path)
    if not path.is_file():
        raise _refused(where, "missing_file", message=f"ephemeris file {where!r} not found")
    try:
        table = pq.read_table(path)
    except (OSError, pa.ArrowException) as exc:
        raise _refused(
            where, "unreadable_file", message=f"file {where!r} cannot be read as Parquet: {exc}"
        ) from exc
    metadata = {
        key.decode("utf-8"): value.decode("utf-8")
        for key, value in (table.schema.metadata or {}).items()
    }
    if (
        metadata.get(FORMAT_KEY) != EPHEMERIS_FORMAT
        or metadata.get(SCHEMA_VERSION_KEY) != EPHEMERIS_SCHEMA_VERSION
        or table.schema.names != list(EPHEMERIS_COLUMNS)
        or [field.type for field in table.schema] != [field.type for field in EPHEMERIS_SCHEMA]
    ):
        raise _refused(
            where,
            "not_an_ephemeris",
            message=f"file {where!r} is not an ephemeris of format {EPHEMERIS_FORMAT}"
            f" {EPHEMERIS_SCHEMA_VERSION}",
        )
    if table.num_rows == 0:
        raise _refused(
            where,
            "empty_ephemeris",
            message=f"file {where!r} is shaped like an ephemeris but holds no row",
        )
    return EphemerisTable(table=table, metadata=metadata)
