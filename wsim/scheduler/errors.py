"""Typed domain errors carried as ``ErrorEnvelope`` records, and back again.

A ``WsimError`` becomes an :class:`~wsim.contracts.ErrorEnvelope` wherever it must be stored or
travel — a failed run of an experiment, a finished job, an HTTP response — because an envelope is
plain data that survives a process boundary and a restart. :func:`error_from_envelope` turns such a
record back into the typed error, so a caller that only sees the record can still handle the
failure by class.
"""

from __future__ import annotations

from wsim.contracts import ErrorEnvelope, WsimError

__all__ = ["envelope_of", "error_from_envelope"]

#: ``error_code`` of the envelope that records an exception from outside the domain hierarchy.
UNEXPECTED_ERROR = WsimError.error_code


def envelope_of(error: BaseException) -> ErrorEnvelope:
    """The ``ErrorEnvelope`` that records ``error``.

    A ``WsimError`` keeps its own code, message and details. Any other exception is recorded under
    the base code, with the exception's type in its details: nothing a run raises is ever lost.
    """
    if isinstance(error, WsimError):
        return ErrorEnvelope(
            error_code=error.error_code, message=error.message, details=dict(error.details)
        )
    return ErrorEnvelope(
        error_code=UNEXPECTED_ERROR,
        message=f"{type(error).__name__}: {error}",
        details={"exception": type(error).__name__, "reason": "unexpected_exception"},
    )


def error_from_envelope(envelope: ErrorEnvelope) -> WsimError:
    """The typed domain error ``envelope`` records.

    The code of every class of the frozen hierarchy maps back to that class. A code the hierarchy
    does not know — an error recorded by another build — gives the base :class:`WsimError`, with
    the code kept in its details.
    """
    error_class = _error_classes().get(envelope.error_code, WsimError)
    details = dict(envelope.details)
    if error_class is WsimError and envelope.error_code != WsimError.error_code:
        details["error_code"] = envelope.error_code
    return error_class(envelope.message, details=details)


def _error_classes() -> dict[str, type[WsimError]]:
    classes: dict[str, type[WsimError]] = {}

    def visit(base: type[WsimError]) -> None:
        for subclass in base.__subclasses__():
            classes.setdefault(subclass.error_code, subclass)
            visit(subclass)

    visit(WsimError)
    return classes
