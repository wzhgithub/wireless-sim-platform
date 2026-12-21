"""``Control Blackboard`` (ADR-0007): a scoped, single-writer store with immutable snapshots.

The blackboard is how one ``Control Stage`` hands custom intermediate results to the stages after
it at the same virtual timestamp. A value lives at ``(target_id, topic)``::

    blackboard.write("sensing", "iface:b:rf0", "spectrum_occupancy", {...})
    blackboard.get("iface:b:rf0", "spectrum_occupancy")

Single-writer ownership is decided at compile time: :attr:`BuildPlan.scoped_blackboard_owners`
maps ``"{target_id}::{topic}"`` to the one ``Plugin Binding`` instance that may write it. The
runtime store enforces exactly that map — an instance that writes a slot it does not own, on a
target outside its ``Control Scope``, or on a topic nobody declared raises
:class:`SingleWriterConflictError` before anything is stored, and a batch of writes is applied in
full or not at all.

Snapshots
---------
``snapshot()`` is a deep copy of the whole state, shaped ``{target_id: {topic: value}}`` — the
same shape a plugin returns as ``blackboard_writes``. :meth:`ScopedControlBlackboard.stage_snapshot`
freezes that copy into a :class:`FrozenBlackboard`: the read-only view a plugin receives while it
runs, which later writes (its own or those of a later stage) can never change. Values are copied
on the way in and on the way out, so no plugin can reach the store through an object it kept.

Every store owns its state: two blackboards built from the same plan never share values.
"""

from __future__ import annotations

import copy
from collections.abc import Mapping
from typing import Any

from wsim.compiler import blackboard_owner_key
from wsim.contracts import BuildPlan, SchemaValidationError, SingleWriterConflictError
from wsim.contracts.protocols import ReadOnlyBlackboard

__all__ = ["FrozenBlackboard", "ScopedControlBlackboard"]


def _is_mapping(value: Any) -> bool:
    return isinstance(value, Mapping)


class FrozenBlackboard(ReadOnlyBlackboard):
    """An immutable read-only view of one blackboard state: what a plugin sees of the store."""

    __slots__ = ("_state",)
    _state: dict[str, dict[str, Any]]

    def __init__(self, state: Mapping[str, Any]) -> None:
        object.__setattr__(self, "_state", copy.deepcopy(dict(state)))

    def get(self, target_id: str, topic: str, default: Any = None) -> Any:
        """The value stored at ``(target_id, topic)``, or ``default``; always a private copy."""
        topics = self._state.get(target_id)
        if topics is None or topic not in topics:
            return copy.deepcopy(default)
        return copy.deepcopy(topics[topic])

    def topics_of(self, target_id: str) -> tuple[str, ...]:
        """Every topic that carries a value for ``target_id``, in sorted order."""
        return tuple(sorted(self._state.get(target_id, {})))

    def snapshot(self) -> dict[str, Any]:
        """A deep copy of the whole state as ``{target_id: {topic: value}}``."""
        state: dict[str, Any] = copy.deepcopy(self._state)
        return state

    def __setattr__(self, name: str, value: Any) -> None:
        raise AttributeError(f"{type(self).__name__} is immutable")


class ScopedControlBlackboard(ReadOnlyBlackboard):
    """The ``Control Blackboard`` of one run, enforcing the plan's single-writer ownership.

    ``owners`` is ``BuildPlan.scoped_blackboard_owners``; :meth:`for_plan` is the usual way to
    build the store. A store without owners rejects every write: nothing may write a topic that
    no ``BuildPlan`` arbitrated.
    """

    def __init__(self, owners: Mapping[str, str] | None = None) -> None:
        self._owners: dict[str, str] = dict(owners or {})
        self._values: dict[str, dict[str, Any]] = {}
        self._committed_writes = 0

    @classmethod
    def for_plan(cls, plan: BuildPlan) -> ScopedControlBlackboard:
        """A blackboard whose single writers are those the ``BuildPlan`` arbitrated."""
        return cls(plan.scoped_blackboard_owners)

    # -- ownership -----------------------------------------------------------------

    @property
    def owners(self) -> dict[str, str]:
        """The ownership map in force: ``"{target_id}::{topic}" -> instance_id`` (a copy)."""
        return dict(self._owners)

    def owner_of(self, target_id: str, topic: str) -> str | None:
        """The instance that may write ``(target_id, topic)``, or ``None`` when nobody does."""
        return self._owners.get(blackboard_owner_key(target_id, topic))

    def require_writer(self, instance_id: str, target_id: str, topic: str) -> None:
        """Raise :class:`SingleWriterConflictError` unless ``instance_id`` owns the slot."""
        owner = self.owner_of(target_id, topic)
        if owner == instance_id:
            return
        raise SingleWriterConflictError(
            f"control policy binding '{instance_id}' cannot write Control Blackboard topic"
            f" '{topic}' on target '{target_id}': "
            + (
                f"it is written by '{owner}'"
                if owner is not None
                else "no control policy binding owns it on that target"
            ),
            details={
                "owner": owner,
                "claimant": instance_id,
                "topic": topic,
                "target_id": target_id,
            },
        )

    # -- writing -------------------------------------------------------------------

    def write(self, instance_id: str, target_id: str, topic: str, value: Any) -> None:
        """Store ``value`` at ``(target_id, topic)``; only the owner of the slot may."""
        self.require_writer(instance_id, target_id, topic)
        self._values.setdefault(target_id, {})[topic] = copy.deepcopy(value)
        self._committed_writes += 1

    def commit(self, instance_id: str, writes: Mapping[str, Any]) -> int:
        """Apply a plugin's ``blackboard_writes`` (``{target_id: {topic: value}}``) atomically.

        Returns the number of values stored. Every write is checked first, so a batch that
        contains one unauthorised or malformed write stores nothing.
        """
        if not _is_mapping(writes):
            raise SchemaValidationError(
                "blackboard_writes must map every target_id to its {topic: value} mapping",
                details={"reason": "invalid_blackboard_writes", "instance_id": instance_id},
            )
        pending: list[tuple[str, str, Any]] = []
        for target_id, topics in writes.items():
            if not isinstance(target_id, str) or not target_id:
                raise SchemaValidationError(
                    "blackboard_writes must be keyed by target_id, which names a non-empty string",
                    details={"reason": "invalid_blackboard_writes", "instance_id": instance_id},
                )
            if not _is_mapping(topics):
                raise SchemaValidationError(
                    f"blackboard_writes['{target_id}'] must map a topic to its value",
                    details={
                        "reason": "invalid_blackboard_writes",
                        "instance_id": instance_id,
                        "target_id": target_id,
                    },
                )
            for topic, value in topics.items():
                if not isinstance(topic, str) or not topic:
                    raise SchemaValidationError(
                        "a Control Blackboard topic must be a non-empty string",
                        details={
                            "reason": "invalid_blackboard_writes",
                            "instance_id": instance_id,
                            "target_id": target_id,
                        },
                    )
                self.require_writer(instance_id, target_id, topic)
                pending.append((target_id, topic, copy.deepcopy(value)))
        for target_id, topic, value in pending:
            self._values.setdefault(target_id, {})[topic] = value
        self._committed_writes += len(pending)
        return len(pending)

    def restore(self, snapshot: Mapping[str, Any]) -> int:
        """Load an already-authorised state (a ``snapshot()``), replacing the current one.

        Used by ``ACTION_LOG_REPLAY`` to rebuild the blackboard of a logged run. The values are
        loaded as recorded; the ownership map is unchanged and still governs every later write.
        """
        if not _is_mapping(snapshot) or not all(
            _is_mapping(topics) for topics in snapshot.values()
        ):
            raise SchemaValidationError(
                "a Control Blackboard snapshot maps every target_id to its {topic: value} mapping",
                details={"reason": "invalid_blackboard_snapshot"},
            )
        self._values = {str(target_id): dict(topics) for target_id, topics in snapshot.items()}
        self._committed_writes = sum(len(topics) for topics in self._values.values())
        return self._committed_writes

    # -- reading -------------------------------------------------------------------

    def get(self, target_id: str, topic: str, default: Any = None) -> Any:
        """The value stored at ``(target_id, topic)``, or ``default``; always a private copy."""
        topics = self._values.get(target_id)
        if topics is None or topic not in topics:
            return copy.deepcopy(default)
        return copy.deepcopy(topics[topic])

    def topics_of(self, target_id: str) -> tuple[str, ...]:
        """Every topic that carries a value for ``target_id``, in sorted order."""
        return tuple(sorted(self._values.get(target_id, {})))

    def snapshot(self) -> dict[str, Any]:
        """A deep copy of the whole state as ``{target_id: {topic: value}}``."""
        return copy.deepcopy(self._values)

    def stage_snapshot(self) -> FrozenBlackboard:
        """The immutable view of the current state that the next stage of this tick reads."""
        return FrozenBlackboard(self._values)

    @property
    def committed_writes(self) -> int:
        """How many values have been stored or loaded over this store's lifetime."""
        return self._committed_writes
