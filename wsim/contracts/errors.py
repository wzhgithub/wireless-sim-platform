"""Frozen domain exception hierarchy with stable machine error codes and HTTP status mapping."""

from typing import Any


class WsimError(Exception):
    """Base domain error across CLI, compiler, runner, store, and Remote Job Gateway."""

    error_code: str = "WSIM_ERROR"
    http_status: int = 500

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details: dict[str, Any] = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "error_code": self.error_code,
            "message": self.message,
            "details": self.details,
        }


class SchemaValidationError(WsimError):
    error_code = "SCHEMA_VALIDATION_ERROR"
    http_status = 400


class SemanticValidationError(WsimError):
    error_code = "SEMANTIC_VALIDATION_ERROR"
    http_status = 422


class CapabilityMismatchError(SemanticValidationError):
    error_code = "CAPABILITY_MISMATCH"
    http_status = 422


class ChannelAuthorityConflictError(SemanticValidationError):
    error_code = "CHANNEL_AUTHORITY_CONFLICT"
    http_status = 422


class TriggerPolicyViolationError(SemanticValidationError):
    error_code = "TRIGGER_POLICY_VIOLATION"
    http_status = 422


class SingleWriterConflictError(SemanticValidationError):
    error_code = "SINGLE_WRITER_CONFLICT"
    http_status = 422


class StageCycleError(SemanticValidationError):
    error_code = "STAGE_DAG_CYCLE"
    http_status = 422


class PresetMergeError(SemanticValidationError):
    error_code = "PRESET_MERGE_ERROR"
    http_status = 422


class DataGapError(SemanticValidationError):
    error_code = "DATA_GAP_FAIL_FAST"
    http_status = 422


class OutOfRangeError(SemanticValidationError):
    error_code = "OUT_OF_RANGE_FAIL_FAST"
    http_status = 422


class ArtifactIntegrityError(WsimError):
    error_code = "ARTIFACT_INTEGRITY_ERROR"
    http_status = 409


class IdempotencyConflictError(WsimError):
    error_code = "IDEMPOTENCY_CONFLICT"
    http_status = 409


class ResourceNotFoundError(WsimError):
    error_code = "RESOURCE_NOT_FOUND"
    http_status = 404


class UnauthenticatedError(WsimError):
    """The request named no credentials, or credentials that identify nobody (401)."""

    error_code = "UNAUTHENTICATED"
    http_status = 401


class ForbiddenError(WsimError):
    """The identified user asked for something it may not do (403)."""

    error_code = "FORBIDDEN"
    http_status = 403


class SiteBoundaryLockedError(ForbiddenError):
    """A request to change something that belongs to a Live Site, which is only ever read (403).

    The gateway answers with it, and writes an ``Audit Record``, when a request would change a
    node or an obstacle that the scene's ``SiteBoundaryConfig`` locks.
    """

    error_code = "SITE_BOUNDARY_LOCKED"
    http_status = 403


class EngineExecutionError(WsimError):
    error_code = "ENGINE_EXECUTION_ERROR"
    http_status = 500


class EngineUnavailableError(EngineExecutionError):
    """The engine a job asked for cannot be run on this host (503).

    Raised when a job names an engine backend that is not installed or cannot be started. The job
    fails as this error: it is never run by another engine in its place.
    """

    error_code = "ENGINE_UNAVAILABLE"
    http_status = 503


class ControlTimeoutError(WsimError):
    error_code = "CONTROL_TIMEOUT"
    http_status = 504
