"""Identifier conventions the compiler needs because the frozen contracts carry no explicit flags.

Four compile-time invariants depend on facts the frozen models do not record explicitly:

* whether a propagation model applies no synthetic path loss / fading (``passthrough``);
* whether a MAC primitive runs a receiver (forbidden on a ``JAMMER`` node);
* whether a MAC primitive is the one a station grants its uplink by (mounted at both ends of a
  link, or at neither);
* whether a ``windowed_event`` names a raw per-packet callback.

Each is derived from the identifier by a documented token rule, so engine builds, plugin authors,
and the compiler agree without a shared mutable registry. An identifier is split on every
non-alphanumeric character and compared case-insensitively (``mac.TX_Only.v1`` ≡
``mac.tx_only.v1``).
"""

from __future__ import annotations

import re


def _tokens(identifier: str) -> tuple[str, ...]:
    return tuple(token for token in re.split(r"[^a-z0-9]+", identifier.lower()) if token)


def _bigrams(tokens: tuple[str, ...]) -> set[tuple[str, str]]:
    return set(zip(tokens, tokens[1:], strict=False))


# --- propagation ---------------------------------------------------------------

_PASSTHROUGH_PROPAGATION_TOKENS = frozenset(
    {"identity", "measured", "none", "passthrough", "passthru", "replay"}
)
_PASSTHROUGH_PROPAGATION_BIGRAMS = frozenset({("pass", "through")})


def is_passthrough_propagation_model(model_type: str) -> bool:
    """True when a channel model applies no synthetic path loss or fading of its own."""
    tokens = _tokens(model_type)
    return bool(
        _PASSTHROUGH_PROPAGATION_TOKENS & set(tokens)
        or _PASSTHROUGH_PROPAGATION_BIGRAMS & _bigrams(tokens)
    )


# --- MAC primitives ------------------------------------------------------------

_RX_TOKENS = frozenset({"recv", "receiver", "rx", "transceiver"})
_TX_ONLY_TOKENS = frozenset(
    {"jam", "jammer", "sendonly", "transmit", "transmitonly", "tx", "txonly"}
)
# "no_rx", "rx_none", ... : an explicit statement that the primitive has no receiver.
_NO_RX_BIGRAMS = frozenset(
    {
        ("no", "recv"),
        ("no", "receiver"),
        ("no", "rx"),
        ("rx", "disabled"),
        ("rx", "none"),
        ("rx", "off"),
    }
)
_NO_RX_TOKENS = frozenset({"norecv", "noreceiver", "norx", "rxdisabled", "rxnone", "rxoff"})


#: The MAC by which a ``Base Station`` grants the blocks of its uplink to the terminals attached
#: to it, and by which those terminals wait for its grants. The reference engine declares it under
#: the same identifier (``wsim.engine_ref.capability.UL_GRANT_MAC``).
STATION_GRANTED_UPLINK_MAC = "mac.ul_grant.v1"


def is_station_granted_uplink_mac(primitive_id: str) -> bool:
    """True of the MAC a station grants its uplink by, which its terminals wait on."""
    return primitive_id == STATION_GRANTED_UPLINK_MAC


def is_rx_capable_mac(primitive_id: str) -> bool:
    """True when a MAC primitive runs a receiver.

    A general MAC transceives, so receive capability is the default. Only an explicit
    transmit-only marker (``mac.tx_only.v1``, ``mac.jammer.v1``) or an explicit "no receiver"
    marker (``mac.no_rx.v1``) makes a primitive transmit-only.
    """
    tokens = _tokens(primitive_id)
    if _NO_RX_TOKENS & set(tokens) or _NO_RX_BIGRAMS & _bigrams(tokens):
        return False
    if _RX_TOKENS & set(tokens):
        return True
    return not bool(_TX_ONLY_TOKENS & set(tokens))


# --- trigger event kinds --------------------------------------------------------

_PACKET_WORDS = ("packet", "packets", "pkt", "pkts")
# A preposition that binds a callback to each individual packet ...
_CALLBACK_PREPOSITIONS = ("each", "every", "on", "per")
# ... or a packet-level action performed on one packet at a time.
_PACKET_ACTIONS = (
    "arrival",
    "decode",
    "decoded",
    "drop",
    "dropped",
    "end",
    "recv",
    "received",
    "rx",
    "sent",
    "start",
    "tx",
)
# Token pairs whose adjacency names a per-packet callback.
_CALLBACK_BIGRAMS = frozenset(
    {(preposition, word) for preposition in _CALLBACK_PREPOSITIONS for word in _PACKET_WORDS}
    | {(word, action) for word in _PACKET_WORDS for action in _PACKET_ACTIONS}
    | {(action, word) for word in _PACKET_WORDS for action in ("rx", "tx")}
)
# The same pairs with the separator removed ("RxPacket", "perpacket", "packetrx").
_CALLBACK_COMPACT_FORMS = frozenset(before + after for before, after in _CALLBACK_BIGRAMS)


def is_raw_per_packet_trigger(event_kind: str) -> bool:
    """True when an ``event_kind`` names a raw per-packet callback rather than a windowed event.

    The *shape* of the name decides: a packet word bound to a per-packet preposition
    (``on_packet_rx``, ``per_packet``) or to a packet-level action (``packet_tx``,
    ``rx_pkt``) is a callback that fires once per packet. A statistic over packets
    (``packet_delivery_ratio_below_threshold``, ``packets_in_window_exceeded``) names no such
    callback and evaluates once per window, so it is accepted.
    """
    tokens = _tokens(event_kind)
    if _CALLBACK_BIGRAMS & _bigrams(tokens):
        return True
    compact = "".join(tokens)
    return any(form in compact for form in _CALLBACK_COMPACT_FORMS)


# --- the mobility of a satellite ------------------------------------------------

#: The one mobility primitive that is a ``Satellite Node``'s. A satellite's place follows from the
#: ``Constellation`` it claims a satellite of and from the simulation time, never from its
#: ``position_m``: the primitive takes no parameters, and the engine builds it per node (ADR-0015).
ORBIT_MOBILITY = "mob.orbit.v1"


def is_orbit_mobility(model_type: str) -> bool:
    """True when a mobility model is the mobility of an orbit (``mob.orbit.v1``)."""
    return model_type.lower() == ORBIT_MOBILITY
