"""Safe resolution of approved delivery package files."""

from __future__ import annotations

from pathlib import Path

from travel_agent.api.errors import PackageNotFoundError
from travel_agent.api.schemas import PackageView


def resolve_package_file_path(package: PackageView, filename: str) -> Path:
    """Resolve one package file while rejecting traversal and unknown names."""

    if not filename or Path(filename).name != filename or "/" in filename or "\\" in filename:
        raise PackageNotFoundError(f"非法的交付包文件名: {filename}")
    if filename not in package.files:
        raise PackageNotFoundError(f"交付包文件不存在: {filename}")
    target = Path(package.output_dir).resolve()
    candidate = (target / filename).resolve()
    if candidate.parent != target or not candidate.is_file():
        raise PackageNotFoundError(f"交付包文件不存在: {filename}")
    return candidate


__all__ = ["resolve_package_file_path"]
