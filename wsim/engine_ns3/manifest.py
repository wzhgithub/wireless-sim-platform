"""Engine Capability Manifests: validation, discovery, and the bundled reference build.

A manifest is the engine's own description of what it can do (ADR-0008), and the compiler binds
scenarios against it, so one is trusted only after it has been checked twice: against the frozen
JSON Schema and the frozen Pydantic model, and then for the two rules a schema cannot state — the
capability API must be a version, and no primitive or knob may be declared twice with different
content.

A manifest comes from one of three places:

* :func:`export_capability_manifest` asks an engine — a binary or an image — for the manifest of
  the build that will actually run;
* an explicit ``Ns3BackendConfig.manifest_path`` names a file exported earlier;
* :func:`load_bundled_capability_manifest` reads the manifest of the reference build that ships
  with the platform (``engine/capability_manifest.json``), for compiling on a host that has no
  engine, such as an authoring workstation submitting work elsewhere.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from packaging.version import InvalidVersion, Version
from pydantic import ValidationError

from wsim.compiler import validate_against_schema
from wsim.contracts import (
    EngineCapabilityManifest,
    EngineExecutionError,
    ResourceNotFoundError,
    SchemaValidationError,
)
from wsim.engine_ns3.backend import (
    Ns3BackendConfig,
    build_engine_export_command,
    docker_export_manifest_command,
)
from wsim.engine_ns3.process import excerpt, run_to_completion

_REPO_ROOT = Path(__file__).resolve().parents[2]

#: The Engine Capability Manifest of the reference engine build, exported from ``engine/src``.
BUNDLED_MANIFEST_PATH = _REPO_ROOT / "engine" / "capability_manifest.json"

_FROZEN_SCHEMA_PATH = _REPO_ROOT / "schemas" / "engine_capability_manifest.schema.json"


def _frozen_schema() -> dict[str, Any]:
    """The frozen JSON Schema of the manifest.

    It is read from the checked-in ``schemas/`` directory. An installed package that ships
    without that directory falls back to the schema the frozen model generates, which
    ``make schema-check`` holds identical to the file.
    """
    try:
        document = json.loads(_FROZEN_SCHEMA_PATH.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return EngineCapabilityManifest.model_json_schema()
    except (OSError, ValueError) as error:
        raise SchemaValidationError(
            "the frozen Engine Capability Manifest schema cannot be read",
            details={"path": str(_FROZEN_SCHEMA_PATH), "cause": str(error)},
        ) from error
    if not isinstance(document, dict):
        raise SchemaValidationError(
            "the frozen Engine Capability Manifest schema is not a JSON object",
            details={"path": str(_FROZEN_SCHEMA_PATH)},
        )
    return document


def _invalid(source: str, message: str, **details: Any) -> SchemaValidationError:
    return SchemaValidationError(
        f"Engine Capability Manifest from {source} is invalid: {message}", details=details
    )


def load_capability_manifest(document: object, *, source: str) -> EngineCapabilityManifest:
    """Validate a manifest document and return it as the frozen model.

    `source` names where the document came from and starts every error message.
    @raises SchemaValidationError: when the document breaks the JSON Schema, the Pydantic model,
        or the rules a schema cannot state.
    """
    if not isinstance(document, dict):
        raise _invalid(source, "expected a JSON object", found=type(document).__name__)
    validate_against_schema(
        document, _frozen_schema(), subject=f"Engine Capability Manifest from {source}"
    )
    try:
        manifest = EngineCapabilityManifest.model_validate(document)
    except ValidationError as error:
        raise _invalid(
            source,
            "it does not fit the frozen EngineCapabilityManifest model",
            errors=_errors_of(error),
        ) from error

    try:
        Version(manifest.engine_capability_api)
    except InvalidVersion as error:
        raise _invalid(
            source,
            f"engine_capability_api {manifest.engine_capability_api!r} is not a version",
            engine_capability_api=manifest.engine_capability_api,
        ) from error
    primitives: dict[tuple[str, str], str] = {}
    for primitive in manifest.primitives:
        key = (primitive.primitive_id, primitive.version)
        declared = primitive.model_dump_json()
        if primitives.setdefault(key, declared) != declared:
            raise _invalid(
                source,
                f"engine primitive {key[0]}@{key[1]} is declared twice with different content",
                primitive_id=key[0],
                version=key[1],
            )
    knobs: dict[str, str] = {}
    for knob in manifest.knobs:
        declared = knob.model_dump_json()
        if knobs.setdefault(knob.knob_id, declared) != declared:
            raise _invalid(
                source,
                f"engine knob {knob.knob_id!r} is declared twice with different content",
                knob_id=knob.knob_id,
            )
    return manifest


def _errors_of(error: ValidationError) -> list[dict[str, Any]]:
    """Pydantic's errors reduced to what can be put in an error's ``details``."""
    return [
        {"path": list(item["loc"]), "message": item["msg"], "type": item["type"]}
        for item in error.errors()
    ]


def load_manifest_file(path: Path) -> EngineCapabilityManifest:
    """Read and validate a manifest exported to a file.

    @raises ResourceNotFoundError: when the file does not exist.
    @raises SchemaValidationError: when the file is not JSON or holds an invalid manifest.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as error:
        raise ResourceNotFoundError(
            f"Engine Capability Manifest file '{path}' was not found", details={"path": str(path)}
        ) from error
    except OSError as error:
        raise SchemaValidationError(
            f"Engine Capability Manifest file '{path}' cannot be read",
            details={"path": str(path), "cause": str(error)},
        ) from error
    try:
        document = json.loads(text)
    except ValueError as error:
        raise SchemaValidationError(
            f"Engine Capability Manifest file '{path}' is not valid JSON: {error}",
            details={"path": str(path)},
        ) from error
    return load_capability_manifest(document, source=f"'{path}'")


def load_bundled_capability_manifest() -> EngineCapabilityManifest:
    """The manifest of the reference engine build that ships with the platform.

    @raises ResourceNotFoundError: when the platform is installed without its ``engine/``
        directory.
    """
    return load_manifest_file(BUNDLED_MANIFEST_PATH)


def export_capability_manifest(
    config: Ns3BackendConfig,
) -> tuple[EngineCapabilityManifest, list[str]]:
    """Ask the engine that `config` addresses to export its manifest; return it and the argv used.

    @raises EngineExecutionError: when the engine cannot be started, fails, or does not answer
        in time.
    @raises SchemaValidationError: when what it prints is not a valid manifest.
    """
    argv = (
        build_engine_export_command(config)
        if config.mode == "binary"
        else docker_export_manifest_command(config)
    )
    code, stdout, stderr = run_to_completion(
        argv, timeout_s=config.timeout_s, terminate_grace_s=config.terminate_grace_s
    )
    if code != 0:
        raise EngineExecutionError(
            f"the engine exited before answering '--export-manifest' "
            f"(exit code {code}): it did not export its Engine Capability Manifest",
            details={
                "reason": "engine_exited",
                "command": "--export-manifest",
                "exit_code": code,
                "argv": argv,
                "stderr": excerpt(stderr),
            },
        )
    try:
        document = json.loads(stdout)
    except ValueError as error:
        raise SchemaValidationError(
            "the engine did not print a JSON Engine Capability Manifest",
            details={
                "source": argv[0],
                "stdout": excerpt(stdout),
                "stderr": excerpt(stderr),
            },
        ) from error
    return load_capability_manifest(document, source=f"'{argv[0]}'"), argv


__all__ = [
    "BUNDLED_MANIFEST_PATH",
    "export_capability_manifest",
    "load_bundled_capability_manifest",
    "load_capability_manifest",
    "load_manifest_file",
]
