"""Checking ``Realtime Event``s one at a time, as the Real-Time Event IDL v1 defines them.

The IDL keeps the envelope of an event closed and its payload open. The envelope is the frozen
``RealtimeEvent``; what the five event types carry is checked here, when an event is taken in.
Events are checked one at a time, so one malformed event is refused on its own, with the reason,
and the rest of its batch is taken in all the same.

An event that is well formed is then placed in time and bound to a node.

**Time.** ``timestamp_utc`` must be ISO-8601 text of a UTC instant: a date, ``T``, a time to the
second, an optional fraction of a second, and ``Z`` or a numeric offset naming the zone. Text
that names no zone is refused, because it could be any hour of the day; text in any other form is
refused too. The event is ``live`` when it is neither older than ``stale_after_ms`` nor ahead of
the clock by more than ``future_tolerance_ms``, ``stale`` when it is that old, and ``future``
when it is that far ahead. When the ``Binding Map`` names a time origin, the event is also placed
on the simulation clock, as its distance in seconds from that origin.

**Binding.** ``object_id`` is the collector's own name for the thing reported on. A ``Binding
Map`` that names any object names them all: an object it does not name is refused, because an
implicit join between what a collector reports and a node of the scenario is what the ``Binding
Map`` exists to prevent. A map that names none is no mapping, and the id is already canonical.
``interface_id`` is translated the same way through ``raw_to_interface_id``.

**Payload.** Each event type must carry what the IDL defines for it:

- ``kinematics``: ``position_m``, three finite numbers; optionally ``velocity_mps`` and
  ``attitude_deg`` in the same form, a ``speed_mps`` that is zero or more, and a
  ``waypoint_index`` that is a whole number, zero or more.
- ``rf_measurement``: at least one of ``rsrp_dbm``, ``sinr_db`` and ``rx_power_dbm``; optionally
  ``rsrq_db``, ``interference_dbm``, ``noise_dbm``, a ``center_freq_hz`` above zero, a
  ``serving_cell_id``, and ``neighbors``, each with a ``cell_id`` and an ``rsrp_dbm``.
- ``link_topology``: an ``action`` that is ``handover``, ``link_up`` or ``link_down``; optionally
  ``serving_node_id``, ``previous_node_id``, ``peer_node_id``, ``peer_interface_id`` and
  ``reason``.
- ``fault_or_jammer``: an ``action`` that is ``node_down``, ``node_up``, ``link_outage``,
  ``link_restore``, ``jammer_on`` or ``jammer_off``; optionally ``tx_power_dbm``,
  ``center_freq_hz``, ``bandwidth_hz`` and ``note``.
- ``node_status``: ``metrics``, an object with at least one reading, each a finite number, text
  or a boolean; optionally ``queue_depth``, ``prb_used``, ``prb_total`` (whole numbers), a
  ``throughput_mbps`` that is zero or more, and a ``battery_pct`` from 0 to 100.

A number is a JSON number that is neither NaN nor infinite, and a boolean is not one. An optional
field that is ``null`` was not reported, which is the same as one that was left out. A field the
IDL does not define is kept as the collector wrote it, so that a collector is not held back.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from pydantic import ConfigDict, ValidationError

from wsim.contracts import (
    BindingMap,
    FrozenModel,
    RealtimeEvent,
    RealtimeEventStatus,
    RealtimeEventType,
    RejectedRealtimeEvent,
    SchemaValidationError,
)

#: Why the platform refused an event: its envelope is not a ``RealtimeEvent``.
REASON_ENVELOPE = "invalid_envelope"
#: Why the platform refused an event: ``timestamp_utc`` is not the text of a UTC instant.
REASON_TIMESTAMP = "invalid_timestamp"
#: Why the platform refused an event: the ``Binding Map`` does not name its ``object_id``.
REASON_UNKNOWN_OBJECT = "unknown_object"
#: Why the platform refused an event: the ``Binding Map`` does not name its ``interface_id``.
REASON_UNKNOWN_INTERFACE = "unknown_interface"
#: Why the platform refused an event: its payload is not what its event type requires.
REASON_PAYLOAD = "invalid_payload"

#: An instant as the IDL writes it: a date, ``T``, a time to the second, an optional fraction of
#: a second, and a zone — ``Z``, or an offset of hours and minutes.
_ISO_UTC = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?(?:Z|[+-]\d{2}:\d{2})")

#: How a message says what a refused field held, at its longest.
_SHOWN_LIMIT = 60


class AcceptedRealtimeEvent(FrozenModel):
    """A ``Realtime Event`` that is well formed, placed in time and bound to a node.

    ``event_time_utc`` is the instant ``timestamp_utc`` names, and ``sim_time_s`` is that instant
    on the simulation clock of the stream's ``Binding Map``, or ``None`` when the map names no
    time origin.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    index: int
    event: RealtimeEvent
    node_id: str
    interface_id: str | None
    event_time_utc: datetime
    sim_time_s: float | None
    status: RealtimeEventStatus


class Unparseable:
    """Text that should have held a JSON event and did not; ``error`` says where it broke."""

    __slots__ = ("error",)

    def __init__(self, error: str) -> None:
        self.error = error


Clock = Callable[[], datetime]


def parse_event_timestamp(text: str) -> datetime | None:
    """Read ``timestamp_utc`` as a UTC instant; ``None`` when it is not ISO-8601 UTC text."""
    if _ISO_UTC.fullmatch(text) is None:
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        # Shaped like an instant, but one that names no day of the calendar, such as month 13.
        return None
    return moment.astimezone(UTC)


def classify_event_time(
    event_time_utc: datetime,
    *,
    now_utc: datetime,
    stale_after_ms: float,
    future_tolerance_ms: float,
) -> RealtimeEventStatus:
    """Mark an instant ``live``, ``stale`` or ``future`` by its distance from ``now_utc``."""
    age_ms = (now_utc - event_time_utc).total_seconds() * 1_000.0
    if age_ms > stale_after_ms:
        return RealtimeEventStatus.STALE
    if -age_ms > future_tolerance_ms:
        return RealtimeEventStatus.FUTURE
    return RealtimeEventStatus.LIVE


def require_aware(moment: datetime, what: str) -> datetime:
    """Return ``moment`` as an instant that names its zone; refuse one that names none."""
    if moment.tzinfo is None or moment.tzinfo.utcoffset(moment) is None:
        raise SchemaValidationError(
            f"{what} must be an instant that names its time zone, such as UTC; {moment.isoformat()}"
            " names none",
            details={"field": what, "reason": "naive_datetime"},
        )
    return moment


def utc_text(moment: datetime) -> str:
    """An instant as the platform writes the ones it measures itself."""
    return moment.astimezone(UTC).isoformat().replace("+00:00", "Z")


def time_origin(binding: BindingMap) -> datetime | None:
    """The instant a ``Binding Map`` marks as simulation time zero; ``None`` when it marks none.

    Like the offline data adapters, the ingest reads an origin that names no zone as UTC.
    """
    if not binding.raw_time_origin_iso:
        return None
    try:
        origin = datetime.fromisoformat(binding.raw_time_origin_iso)
    except ValueError as exc:
        raise SchemaValidationError(
            "BindingMap.raw_time_origin_iso must be an ISO-8601 timestamp; it is"
            f" {binding.raw_time_origin_iso!r}",
            details={"field": "raw_time_origin_iso", "value": binding.raw_time_origin_iso},
        ) from exc
    return origin if origin.tzinfo is not None else origin.replace(tzinfo=UTC)


class RealtimeEventValidator:
    """Checks the events of one stream against the IDL and the stream's ``Binding Map``."""

    def __init__(
        self,
        binding: BindingMap | None = None,
        *,
        stale_after_ms: float = 10_000.0,
        future_tolerance_ms: float = 0.0,
    ) -> None:
        self._binding = binding if binding is not None else BindingMap()
        self._stale_after_ms = stale_after_ms
        self._future_tolerance_ms = future_tolerance_ms
        self._origin = time_origin(self._binding)

    def check(
        self, event: object, *, index: int, now_utc: datetime
    ) -> AcceptedRealtimeEvent | RejectedRealtimeEvent:
        """Check one event; return it bound, or the record that says why it was refused."""
        if isinstance(event, RealtimeEvent):
            model = event
        elif isinstance(event, Unparseable):
            return RejectedRealtimeEvent(
                index=index, reason=REASON_ENVELOPE, message=f"the event is not JSON: {event.error}"
            )
        elif isinstance(event, Mapping):
            # Read leniently, a boolean where the sequence number should be would become 0 or 1.
            if isinstance(event.get("seq"), bool):
                return RejectedRealtimeEvent(
                    index=index,
                    reason=REASON_ENVELOPE,
                    message="seq must be a whole number that is zero or more; it is a boolean",
                    **_named_in(event),
                )
            try:
                model = RealtimeEvent.model_validate(event)
            except ValidationError as exc:
                return _refused_envelope(index, event, exc)
        else:
            return RejectedRealtimeEvent(
                index=index,
                reason=REASON_ENVELOPE,
                message=f"an event must be a JSON object; it is {_shown(event)}",
            )

        for name in ("object_id", "interface_id"):
            value: str | None = getattr(model, name)
            if value is not None and not value.strip():
                return _refused(model, index, REASON_ENVELOPE, f"{name} is blank: it names nothing")

        moment = parse_event_timestamp(model.timestamp_utc)
        if moment is None:
            return _refused(
                model,
                index,
                REASON_TIMESTAMP,
                "timestamp_utc must be ISO-8601 text of a UTC instant, such as"
                " 2026-12-25T10:30:00.100Z or 2026-12-25T18:30:00.100+08:00; it is"
                f" {model.timestamp_utc!r}",
            )

        node_id = self._bind(model.object_id, "raw_to_node_id")
        if node_id is None:
            return _refused(
                model,
                index,
                REASON_UNKNOWN_OBJECT,
                f"object_id {model.object_id!r} is not named by BindingMap.raw_to_node_id,"
                " which names other objects and so names them all",
            )
        interface_id: str | None
        if model.interface_id is None:
            interface_id = None
        else:
            interface_id = self._bind(model.interface_id, "raw_to_interface_id")
            if interface_id is None:
                return _refused(
                    model,
                    index,
                    REASON_UNKNOWN_INTERFACE,
                    f"interface_id {model.interface_id!r} is not named by"
                    " BindingMap.raw_to_interface_id",
                )

        problem = _PAYLOAD_CHECKS[model.event_type](model.payload)
        if problem is not None:
            return _refused(
                model, index, REASON_PAYLOAD, f"a {model.event_type.value} event: {problem}"
            )

        return AcceptedRealtimeEvent(
            index=index,
            event=model,
            node_id=node_id,
            interface_id=interface_id,
            event_time_utc=moment,
            sim_time_s=None if self._origin is None else (moment - self._origin).total_seconds(),
            status=classify_event_time(
                moment,
                now_utc=now_utc,
                stale_after_ms=self._stale_after_ms,
                future_tolerance_ms=self._future_tolerance_ms,
            ),
        )

    def _bind(self, raw_id: str, field: str) -> str | None:
        """The canonical id a raw id is mapped to; ``None`` when a map that names some lacks it."""
        mapping: dict[str, str] = getattr(self._binding, field)
        return raw_id if not mapping else mapping.get(raw_id)


# ---------------------------------------------------------------------------
# what an event carries, by its type
# ---------------------------------------------------------------------------


def _refused(model: RealtimeEvent, index: int, reason: str, message: str) -> RejectedRealtimeEvent:
    return RejectedRealtimeEvent(
        index=index,
        event_id=model.event_id,
        object_id=model.object_id,
        reason=reason,
        message=message,
    )


def _refused_envelope(
    index: int, event: Mapping[str, object], refused: ValidationError
) -> RejectedRealtimeEvent:
    """The record of an event whose envelope is not a ``RealtimeEvent``, with what is wrong."""
    errors = refused.errors()
    first = errors[0]
    where = ".".join(str(part) for part in first["loc"]) or "the event"
    message = f"{where}: {first['msg']}"
    if len(errors) > 1:
        message += f" (and {len(errors) - 1} more)"
    return RejectedRealtimeEvent(
        index=index, reason=REASON_ENVELOPE, message=message, **_named_in(event)
    )


def _named_in(event: Mapping[str, object]) -> dict[str, str]:
    """The identifiers an event named, to repeat with the record that says it was refused, so
    that the panel can show which event of the batch was refused."""
    return {
        name: value
        for name in ("event_id", "object_id")
        if isinstance(value := event.get(name), str) and value.strip()
    }


def _is_number(value: object) -> bool:
    """Whether ``value`` is a JSON number that a float64 can hold, finite; a boolean is not one.

    Python holds an integer of any size, and JSON can carry one. An integer too large for a
    float64 is not a number an event can carry, and is refused like NaN or an infinity, rather
    than failing when it is turned into one.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(float(value))
    except OverflowError:
        return False


def _is_whole(value: object) -> bool:
    """Whether ``value`` is a number that is zero or more and has no fraction.

    A count is a number as :func:`_is_number` reads one: an integer too large for a float64 is
    not one, here or anywhere else.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not _is_number(value):
        return False
    return value >= 0 and value == int(value)


def _is_name(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _vector(value: object) -> tuple[float, float, float] | None:
    """``value`` as three finite numbers, or ``None`` when it is not that."""
    if (
        isinstance(value, (list, tuple))
        and len(value) == 3
        and all(_is_number(one) for one in value)
    ):
        x, y, z = value
        return (float(x), float(y), float(z))
    return None


def _shown(value: object) -> str:
    """What a refused field held, in a few words and never at length."""
    if value is None:
        return "missing"
    if isinstance(value, bool):
        return "a boolean"
    if isinstance(value, float) and not math.isfinite(value):
        return "a number that is NaN or infinite"
    if isinstance(value, str):
        return "text" if len(value) > _SHOWN_LIMIT else repr(value)
    if isinstance(value, (list, tuple)):
        return f"a list of {len(value)} items"
    if isinstance(value, Mapping):
        return "an object"
    if isinstance(value, (int, float)):
        return f"the number {value}"
    return f"a {type(value).__name__}"


def _problem(name: str, rule: str, payload: Mapping[str, Any]) -> str:
    return f"{name} must be {rule}; {name} is {_shown(payload.get(name))}"


def _kinematics(payload: dict[str, Any]) -> str | None:
    if _vector(payload.get("position_m")) is None:
        return _problem("position_m", "a list of three finite numbers [x, y, z]", payload)
    for name in ("velocity_mps", "attitude_deg"):
        if payload.get(name) is not None and _vector(payload[name]) is None:
            return _problem(name, "a list of three finite numbers [x, y, z]", payload)
    speed = payload.get("speed_mps")
    if speed is not None and not (_is_number(speed) and speed >= 0):
        return _problem("speed_mps", "a finite number that is zero or more", payload)
    waypoint = payload.get("waypoint_index")
    if waypoint is not None and not _is_whole(waypoint):
        return _problem("waypoint_index", "a whole number that is zero or more", payload)
    return None


_RF_MEASUREMENTS = ("rsrp_dbm", "sinr_db", "rx_power_dbm", "path_loss_db")
_RF_READINGS = ("rsrq_db", "interference_dbm", "noise_dbm")


def _rf_measurement(payload: dict[str, Any]) -> str | None:
    for name in (*_RF_MEASUREMENTS, *_RF_READINGS):
        value = payload.get(name)
        if value is not None and not _is_number(value):
            return _problem(name, "a finite number", payload)
    if all(payload.get(name) is None for name in _RF_MEASUREMENTS):
        return (
            "an rf_measurement event carries at least one of rsrp_dbm, sinr_db, rx_power_dbm and"
            " path_loss_db; it carries none"
        )
    frequency = payload.get("center_freq_hz")
    if frequency is not None and not (_is_number(frequency) and frequency > 0):
        return _problem("center_freq_hz", "a finite number greater than zero", payload)
    if not _optional_name(payload, "serving_cell_id"):
        return _problem("serving_cell_id", "a name that is not blank", payload)
    neighbors = payload.get("neighbors")
    if neighbors is None:
        return None
    if not isinstance(neighbors, list):
        return _problem("neighbors", "a list of neighbouring cells", payload)
    for position, neighbor in enumerate(neighbors):
        where = f"neighbors[{position}]"
        if not isinstance(neighbor, Mapping):
            return (
                f"{where} must be an object with a cell_id and an rsrp_dbm; it is"
                f" {_shown(neighbor)}"
            )
        if not _is_name(neighbor.get("cell_id")):
            return f"{where}.{_problem('cell_id', 'a name that is not blank', neighbor)}"
        if not _is_number(neighbor.get("rsrp_dbm")):
            return f"{where}.{_problem('rsrp_dbm', 'a finite number', neighbor)}"
        if not _optional_number(neighbor, "sinr_db"):
            return f"{where}.{_problem('sinr_db', 'a finite number', neighbor)}"
    return None


def _optional_number(values: Mapping[str, Any], name: str) -> bool:
    """Whether ``name`` is left out, or holds a number that is finite."""
    value = values.get(name)
    return value is None or _is_number(value)


def _optional_name(payload: Mapping[str, Any], name: str) -> bool:
    """Whether ``name`` is left out, or names something; a blank name names nothing."""
    value = payload.get(name)
    return value is None or _is_name(value)


_LINK_ACTIONS = ("handover", "link_up", "link_down")


def _link_topology(payload: dict[str, Any]) -> str | None:
    action = payload.get("action")
    if not isinstance(action, str) or action not in _LINK_ACTIONS:
        return f"action must be one of {', '.join(_LINK_ACTIONS)}; action is {_shown(action)}"
    for name in ("serving_node_id", "previous_node_id", "peer_node_id", "peer_interface_id"):
        if not _optional_name(payload, name):
            return _problem(name, "a name that is not blank", payload)
    reason = payload.get("reason")
    if reason is not None and not isinstance(reason, str):
        return _problem("reason", "text", payload)
    return None


_FAULT_ACTIONS = ("node_down", "node_up", "link_outage", "link_restore", "jammer_on", "jammer_off")


def _fault_or_jammer(payload: dict[str, Any]) -> str | None:
    action = payload.get("action")
    if not isinstance(action, str) or action not in _FAULT_ACTIONS:
        return f"action must be one of {', '.join(_FAULT_ACTIONS)}; action is {_shown(action)}"
    power = payload.get("tx_power_dbm")
    if power is not None and not _is_number(power):
        return _problem("tx_power_dbm", "a finite number", payload)
    for name in ("center_freq_hz", "bandwidth_hz"):
        value = payload.get(name)
        if value is not None and not (_is_number(value) and value > 0):
            return _problem(name, "a finite number greater than zero", payload)
    note = payload.get("note")
    if note is not None and not isinstance(note, str):
        return _problem("note", "text", payload)
    return None


def _node_status(payload: dict[str, Any]) -> str | None:
    metrics = payload.get("metrics")
    if not isinstance(metrics, Mapping) or not metrics:
        return f"metrics must be an object with at least one reading; metrics is {_shown(metrics)}"
    for name, value in metrics.items():
        if isinstance(value, (bool, str)):
            continue
        if not _is_number(value):
            shown = _shown(value)
            return (
                f"metrics[{name!r}] must be a finite number, text or a boolean;"
                f" metrics[{name!r}] is {shown}"
            )
    for name in ("queue_depth", "prb_used", "prb_total"):
        value = payload.get(name)
        if value is not None and not _is_whole(value):
            return _problem(name, "a whole number that is zero or more", payload)
    throughput = payload.get("throughput_mbps")
    if throughput is not None and not (_is_number(throughput) and throughput >= 0):
        return _problem("throughput_mbps", "a finite number that is zero or more", payload)
    battery = payload.get("battery_pct")
    if battery is not None and not (_is_number(battery) and 0 <= battery <= 100):
        return _problem("battery_pct", "a finite number from 0 to 100", payload)
    return None


_PAYLOAD_CHECKS: dict[RealtimeEventType, Callable[[dict[str, Any]], str | None]] = {
    RealtimeEventType.KINEMATICS: _kinematics,
    RealtimeEventType.RF_MEASUREMENT: _rf_measurement,
    RealtimeEventType.LINK_TOPOLOGY: _link_topology,
    RealtimeEventType.FAULT_OR_JAMMER: _fault_or_jammer,
    RealtimeEventType.NODE_STATUS: _node_status,
}
