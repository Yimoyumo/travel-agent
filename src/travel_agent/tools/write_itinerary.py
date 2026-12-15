"""The approved ``save-itinerary`` write tool with safe atomic package output."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, NoReturn

from pydantic import ValidationError

from travel_agent.agents.planner import compute_itinerary_content_hash
from travel_agent.config import Settings
from travel_agent.config import settings as default_settings
from travel_agent.domain.enums import ErrorLayer, OverwritePolicy
from travel_agent.domain.models import Evidence, Itinerary, SaveItineraryParams
from travel_agent.rendering import normalize_formats, render_package
from travel_agent.tools.base import (
    SideEffectLevel,
    ToolContext,
    ToolError,
    ToolFailure,
    ToolHandler,
    ToolSpec,
)
from travel_agent.tools.registry import RegisteredTool, ToolRegistry

SAVE_ITINERARY_TOOL_NAME = "save-itinerary"

SAVE_ITINERARY_PARAMETERS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": [
        "trip_id",
        "revision",
        "output_dir",
        "formats",
        "content_hash",
        "overwrite_policy",
    ],
    "properties": {
        "trip_id": {"type": "string"},
        "revision": {"type": "integer", "minimum": 1},
        "output_dir": {"type": "string"},
        "formats": {
            "type": "array",
            "items": {"type": "string"},
            "minItems": 1,
            "maxItems": 6,
        },
        "content_hash": {"type": "string"},
        "overwrite_policy": {
            "type": "string",
            "enum": ["reject_if_exists", "replace_same_revision"],
        },
    },
    "additionalProperties": False,
}


def create_write_tool_spec() -> ToolSpec:
    """Build the complete ToolSpec for the ``save-itinerary`` write tool."""

    return ToolSpec(
        name=SAVE_ITINERARY_TOOL_NAME,
        description=(
            "将用户已批准的行程渲染为交付包并原子写入配置输出根目录内的目录，"
            "返回写入文件与哈希；写操作需要 itinerary:write 权限和审批。"
        ),
        parameters_schema=SAVE_ITINERARY_PARAMETERS_SCHEMA,
        side_effect=SideEffectLevel.WRITE,
        timeout_seconds=10.0,
        max_results=6,
        result_items_key=None,
        cache_ttl_seconds=0,
        max_retries=0,
        required_scope="itinerary:write",
        requires_approval=True,
        version="1.0",
    )


def resolve_output_dir(output_dir: str, output_root: str | Path) -> Path:
    """Resolve ``output_dir`` and ensure it stays strictly inside ``output_root``.

    Relative paths may be supplied either relative to the current working
    directory (for example ``output/trip-1``) or relative to the configured
    output root (for example ``trip-1``). Explicit ``..`` segments, NUL bytes,
    paths outside the root and symlink escapes are rejected.
    """

    raw = output_dir.strip()
    if not raw:
        raise ValueError("output_dir must not be empty")
    if "\x00" in raw:
        raise ValueError("output_dir must not contain NUL bytes")

    root = Path(output_root).expanduser().resolve()
    path = Path(raw)
    if any(part == ".." for part in path.parts):
        raise ValueError("output_dir must not contain '..' path traversal segments")

    if path.is_absolute():
        candidate = path.resolve()
    else:
        cwd_candidate = (Path.cwd() / path).resolve()
        if _is_within(cwd_candidate, root):
            candidate = cwd_candidate
        elif path.parts and path.parts[0] == root.name:
            candidate = (root / Path(*path.parts[1:])).resolve()
        else:
            candidate = (root / path).resolve()

    if not _is_within(candidate, root):
        raise ValueError(
            f"output_dir must be inside configured output root {root}; got {candidate}"
        )
    if candidate == root:
        raise ValueError("output_dir must be a subdirectory of the configured output root")
    return candidate


def _is_within(candidate: Path, root: Path) -> bool:
    try:
        candidate.relative_to(root)
    except ValueError:
        return False
    return candidate != root


def create_write_itinerary_handler(
    output_root: str | Path | None = None,
    *,
    itinerary: Itinerary | None = None,
    evidence: Sequence[Evidence] | None = None,
    settings: Settings | None = None,
) -> ToolHandler:
    """Create the handler used by the gateway for ``save-itinerary``.

    The itinerary and evidence may be bound here or supplied per call in
    ``ToolContext.metadata`` (keys ``itinerary`` and ``evidence``). Bound
    records take precedence when provided.
    """

    resolved_output_root = (
        output_root
        if output_root is not None
        else (settings if settings is not None else default_settings).output_dir
    )
    bound_itinerary = itinerary
    bound_evidence = list(evidence) if evidence is not None else None

    def handler(params: dict[str, Any], context: ToolContext) -> dict[str, Any]:
        parsed = _parse_params(params)
        source_itinerary, source_evidence = _resolve_documents(
            parsed,
            context,
            bound_itinerary=bound_itinerary,
            bound_evidence=bound_evidence,
        )
        _validate_documents(parsed, source_itinerary)
        try:
            formats = normalize_formats(parsed.formats)
        except ValueError as exc:
            _fail(ErrorLayer.PARAMETER, "invalid_formats", str(exc))
        try:
            target = resolve_output_dir(parsed.output_dir, resolved_output_root)
        except ValueError as exc:
            _fail(
                ErrorLayer.PARAMETER,
                "invalid_output_dir",
                f"输出目录不安全: {exc}",
                details={
                    "output_dir": parsed.output_dir,
                    "output_root": str(Path(resolved_output_root).expanduser().resolve()),
                },
            )

        replaced = _validate_overwrite_target(target, parsed)
        try:
            files = render_package(
                source_itinerary,
                source_evidence,
                formats=formats,
                content_hash=parsed.content_hash,
            )
        except ValueError as exc:
            _fail(ErrorLayer.PARAMETER, "render_error", str(exc))
        try:
            _write_package_atomic(target, files)
        except OSError as exc:
            _fail(
                ErrorLayer.EXECUTION,
                "write_failed",
                f"写入交付包失败: {exc}",
                retryable=False,
                details={"output_dir": str(target), "error_type": type(exc).__name__},
            )

        hashes = {
            name: _sha256_prefixed(content.encode("utf-8"))
            for name, content in files.items()
        }
        return {
            "trip_id": parsed.trip_id,
            "revision": parsed.revision,
            "output_dir": str(target),
            "formats": formats,
            "content_hash": parsed.content_hash,
            "overwrite_policy": parsed.overwrite_policy.value,
            "replaced": replaced,
            "files": list(files),
            "hashes": hashes,
            "manifest_hash": hashes["manifest.json"],
        }

    return handler


def register_write_tool(
    registry: ToolRegistry,
    output_root: str | Path | ToolHandler | None = None,
    handler: ToolHandler | None = None,
    *,
    itinerary: Itinerary | None = None,
    evidence: Sequence[Evidence] | None = None,
    settings: Settings | None = None,
    replace: bool = False,
) -> RegisteredTool:
    """Register the ``save-itinerary`` write tool in a ToolRegistry.

    Callers may provide a custom ``handler`` or let this function construct the
    default handler from ``output_root``/``settings`` and optional bound data.
    A handler may also be passed as the second positional argument. The
    registered tool must still be invoked through :class:`ToolGateway` so
    approval, scope, idempotency and audit protections apply.
    """

    resolved_output_root: str | Path | None
    if handler is None and not isinstance(output_root, (str, Path)) and callable(output_root):
        handler = output_root
        resolved_output_root = None
    else:
        resolved_output_root = output_root if isinstance(output_root, (str, Path)) else None
    resolved_handler = (
        handler
        if handler is not None
        else create_write_itinerary_handler(
            output_root=resolved_output_root,
            itinerary=itinerary,
            evidence=evidence,
            settings=settings,
        )
    )
    return registry.register(
        create_write_tool_spec(),
        resolved_handler,
        replace=replace,
    )


def _parse_params(params: Mapping[str, Any]) -> SaveItineraryParams:
    try:
        return SaveItineraryParams.model_validate(dict(params))
    except ValidationError as exc:
        _fail(
            ErrorLayer.PARAMETER,
            "invalid_parameters",
            f"save-itinerary 参数无效: {exc.errors()[0].get('msg', str(exc))}",
            details={"errors": exc.errors(include_url=False)},
        )


def _resolve_documents(
    params: SaveItineraryParams,
    context: ToolContext,
    *,
    bound_itinerary: Itinerary | None,
    bound_evidence: list[Evidence] | None,
) -> tuple[Itinerary, list[Evidence]]:
    metadata = context.metadata or {}
    state = metadata.get("state")
    state_map = state if isinstance(state, Mapping) else {}

    itinerary: Itinerary
    if bound_itinerary is not None:
        itinerary = bound_itinerary
    else:
        raw_itinerary = metadata.get("itinerary", state_map.get("itinerary"))
        if raw_itinerary is None:
            _fail(
                ErrorLayer.PARAMETER,
                "missing_itinerary",
                f"save-itinerary 缺少行程数据: {params.trip_id} revision {params.revision}",
            )
        try:
            if isinstance(raw_itinerary, Itinerary):
                itinerary = raw_itinerary
            else:
                itinerary = Itinerary.model_validate(raw_itinerary)
        except ValidationError as exc:
            _fail(
                ErrorLayer.PARAMETER,
                "invalid_itinerary",
                f"行程数据无法解析: {exc.errors()[0].get('msg', str(exc))}",
                details={"errors": exc.errors(include_url=False)},
            )

    evidence: list[Evidence]
    if bound_evidence is not None:
        evidence = list(bound_evidence)
    else:
        raw_evidence = metadata.get("evidence", state_map.get("evidence", []))
        if raw_evidence is None:
            raw_evidence = []
        if not isinstance(raw_evidence, (list, tuple)):
            _fail(
                ErrorLayer.PARAMETER,
                "invalid_evidence",
                "evidence 数据必须是列表",
            )
        parsed_evidence: list[Evidence] = []
        for entry in raw_evidence:
            try:
                if isinstance(entry, Evidence):
                    parsed_evidence.append(entry)
                else:
                    parsed_evidence.append(Evidence.model_validate(entry))
            except ValidationError as exc:
                _fail(
                    ErrorLayer.PARAMETER,
                    "invalid_evidence",
                    f"证据数据无法解析: {exc.errors()[0].get('msg', str(exc))}",
                    details={"errors": exc.errors(include_url=False)},
                )
        evidence = parsed_evidence
    return itinerary, evidence


def _validate_documents(params: SaveItineraryParams, itinerary: Itinerary) -> None:
    if itinerary.trip_id != params.trip_id:
        _fail(
            ErrorLayer.PARAMETER,
            "trip_id_mismatch",
            f"参数 trip_id={params.trip_id} 与行程 trip_id={itinerary.trip_id} 不一致",
            details={"params_trip_id": params.trip_id, "itinerary_trip_id": itinerary.trip_id},
        )
    if itinerary.revision != params.revision:
        _fail(
            ErrorLayer.PARAMETER,
            "revision_mismatch",
            f"参数 revision={params.revision} 与行程 revision={itinerary.revision} 不一致",
            details={
                "params_revision": params.revision,
                "itinerary_revision": itinerary.revision,
            },
        )
    actual_hash = compute_itinerary_content_hash(itinerary)
    if actual_hash != params.content_hash:
        _fail(
            ErrorLayer.PARAMETER,
            "content_hash_mismatch",
            "content_hash 与当前行程内容不一致，请重新校验与审批",
            details={
                "expected_content_hash": params.content_hash,
                "actual_content_hash": actual_hash,
            },
        )


def _validate_overwrite_target(target: Path, params: SaveItineraryParams) -> bool:
    if not target.exists():
        return False
    if params.overwrite_policy is OverwritePolicy.REJECT_IF_EXISTS:
        _fail(
            ErrorLayer.EXECUTION,
            "output_exists",
            f"输出目录已存在且策略为 reject_if_exists: {target}",
            retryable=False,
            details={"output_dir": str(target)},
        )
    if not target.is_dir():
        _fail(
            ErrorLayer.EXECUTION,
            "overwrite_conflict",
            f"输出路径已存在但不是目录: {target}",
            retryable=False,
            details={"output_dir": str(target), "reason": "not_a_directory"},
        )
    try:
        entries = list(target.iterdir())
    except OSError as exc:
        _fail(
            ErrorLayer.EXECUTION,
            "overwrite_conflict",
            f"无法检查已存在的输出目录: {exc}",
            retryable=False,
            details={"output_dir": str(target), "reason": "unreadable_directory"},
        )
    if not entries:
        return True
    manifest_path = target / "manifest.json"
    if not manifest_path.is_file():
        _fail(
            ErrorLayer.EXECUTION,
            "overwrite_conflict",
            "已有输出目录缺少 manifest.json，无法确认是否为同一目录包",
            retryable=False,
            details={"output_dir": str(target), "reason": "missing_manifest"},
        )
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        _fail(
            ErrorLayer.EXECUTION,
            "overwrite_conflict",
            f"已有 manifest.json 无法读取: {exc}",
            retryable=False,
            details={"output_dir": str(target), "reason": "invalid_manifest"},
        )
    if not isinstance(manifest, dict):
        _fail(
            ErrorLayer.EXECUTION,
            "overwrite_conflict",
            "已有 manifest.json 不是对象",
            retryable=False,
            details={"output_dir": str(target), "reason": "invalid_manifest"},
        )
    existing_trip = manifest.get("trip_id")
    existing_revision = manifest.get("revision")
    if existing_trip != params.trip_id:
        _fail(
            ErrorLayer.EXECUTION,
            "overwrite_conflict",
            "replace_same_revision 只允许替换同一 trip_id 的交付包",
            retryable=False,
            details={
                "output_dir": str(target),
                "reason": "trip_id_mismatch",
                "existing_trip_id": existing_trip,
                "params_trip_id": params.trip_id,
            },
        )
    if existing_revision != params.revision:
        _fail(
            ErrorLayer.EXECUTION,
            "overwrite_conflict",
            "replace_same_revision 只允许替换同一 revision 的交付包",
            retryable=False,
            details={
                "output_dir": str(target),
                "reason": "revision_mismatch",
                "existing_revision": existing_revision,
                "params_revision": params.revision,
            },
        )
    return True


def _write_package_atomic(target: Path, files: Mapping[str, str]) -> None:
    """Stage every file in a sibling temp directory and swap it into place."""

    target.parent.mkdir(parents=True, exist_ok=True)
    staging_path = Path(
        tempfile.mkdtemp(prefix=f".{target.name}.tmp-", dir=str(target.parent))
    )
    staging: Path | None = staging_path
    backup: Path | None = None
    try:
        for name, content in files.items():
            _write_staged_file(staging_path, name, content)
        if target.exists():
            backup = Path(
                tempfile.mkdtemp(prefix=f".{target.name}.bak-", dir=str(target.parent))
            )
            backup.rmdir()
            os.replace(target, backup)
            try:
                os.replace(staging_path, target)
            except Exception:
                if not target.exists() and backup.exists():
                    os.replace(backup, target)
                backup = None
                raise
            staging = None
            shutil.rmtree(backup, ignore_errors=True)
            backup = None
        else:
            os.replace(staging_path, target)
            staging = None
    finally:
        if staging is not None and staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        if backup is not None and backup.exists():
            if not target.exists():
                os.replace(backup, target)
            else:
                shutil.rmtree(backup, ignore_errors=True)


def _write_staged_file(directory: Path, name: str, content: str) -> None:
    path = directory / name
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())


def _sha256_prefixed(data: bytes) -> str:
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


def _fail(
    layer: ErrorLayer,
    code: str,
    message: str,
    *,
    retryable: bool = False,
    details: dict[str, Any] | None = None,
) -> NoReturn:
    raise ToolFailure(
        ToolError(
            layer=layer,
            code=code,
            message=message,
            retryable=retryable,
            details=details or {},
        )
    )


__all__ = [
    "SAVE_ITINERARY_PARAMETERS_SCHEMA",
    "SAVE_ITINERARY_TOOL_NAME",
    "create_write_itinerary_handler",
    "create_write_tool_spec",
    "register_write_tool",
    "resolve_output_dir",
]
