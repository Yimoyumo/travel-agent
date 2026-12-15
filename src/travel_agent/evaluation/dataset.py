"""Load and fingerprint the fixed evaluation task set."""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_TASKS_PATH = REPO_ROOT / "evaluation" / "tasks.json"

if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from evaluation.models import EvalCategory, EvalResult, EvalTask  # noqa: E402

__all__ = [
    "DEFAULT_TASKS_PATH",
    "EvalCategory",
    "EvalResult",
    "EvalTask",
    "REPO_ROOT",
    "dataset_version",
    "load_tasks",
]


def resolve_tasks_path(tasks_path: str | Path | None = None) -> Path:
    """Resolve an explicit or default evaluation task file."""

    if tasks_path is None:
        return DEFAULT_TASKS_PATH
    path = Path(tasks_path)
    if path.is_absolute():
        return path
    candidate = Path.cwd() / path
    if candidate.exists():
        return candidate
    return REPO_ROOT / path


def load_tasks(tasks_path: str | Path | None = None) -> list[EvalTask]:
    """Load and validate all evaluation tasks from JSON."""

    path = resolve_tasks_path(tasks_path)
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError(f"evaluation tasks must be a JSON list: {path}")
    return [EvalTask.model_validate(item) for item in raw]


def dataset_version(tasks_path: str | Path | None = None) -> str:
    """Return a stable content hash identifying the evaluation set version."""

    path = resolve_tasks_path(tasks_path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return f"sha256:{digest[:16]}"
