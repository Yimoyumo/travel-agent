"""Structured payload extraction from LangChain and MCP result shapes."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic import BaseModel

from travel_agent.core.mapping import jsonable as _jsonable
from travel_agent.domain.enums import Capability
from travel_agent.tools.normalizing.provider_fields import _CAPABILITY_LIST_KEYS


def _try_parse_json_text(text: str) -> Any:
    """Parse JSON text or preserve the raw text in a wrapper mapping."""
    stripped = text.strip()
    if not stripped:
        return {"text": ""}
    try:
        return json.loads(stripped)
    except (TypeError, ValueError):
        return {"text": text}


def _parse_content_blocks(blocks: Any) -> Any:
    """Convert MCP/LangChain content blocks into a JSON-compatible payload."""
    if isinstance(blocks, str):
        return _try_parse_json_text(blocks)
    if isinstance(blocks, Mapping):
        blocks = [blocks]
    if not isinstance(blocks, Sequence):
        return _jsonable(blocks)

    texts: list[str] = []
    other_blocks: list[Any] = []
    for raw_block in blocks:
        block: Any = raw_block
        model_dump = getattr(block, "model_dump", None)
        if callable(model_dump):
            block = model_dump(mode="json")
        elif not isinstance(block, (Mapping, str)):
            block_type = getattr(block, "type", None)
            block_text = getattr(block, "text", None)
            if isinstance(block_text, str):
                block = {"type": block_type or "text", "text": block_text}
        if isinstance(block, Mapping) and block.get("type") in {
            "text",
            "input_text",
            "output_text",
        }:
            text = block.get("text")
            if isinstance(text, str):
                texts.append(text)
                continue
        if isinstance(block, str):
            texts.append(block)
            continue
        other_blocks.append(_jsonable(raw_block))

    if texts and not other_blocks:
        return _try_parse_json_text("\n".join(texts))
    if texts:
        parsed: Any = _try_parse_json_text("\n".join(texts))
        if isinstance(parsed, dict) and "content" not in parsed:
            parsed["content"] = other_blocks
            return parsed
        return {"text": "\n".join(texts), "content": other_blocks}
    return {"content": other_blocks}


def extract_structured_payload(raw: Any) -> Any:
    """Extract a JSON-compatible payload from LangChain/MCP result shapes.

    Supports direct dict/list payloads, JSON strings, LangChain ``ToolMessage``
    content blocks, and artifacts carrying ``structured_content``.
    """

    artifact = getattr(raw, "artifact", None)
    if isinstance(artifact, Mapping):
        structured = artifact.get("structured_content")
        if structured is not None:
            return _jsonable(structured)

    structured_content = getattr(raw, "structuredContent", None)
    if structured_content is None:
        structured_content = getattr(raw, "structured_content", None)
    if structured_content is not None:
        return _jsonable(structured_content)

    content = getattr(raw, "content", None)
    if content is not None and not isinstance(raw, (Mapping, list, tuple, str, bytes)):
        return _parse_content_blocks(content)

    if isinstance(raw, BaseModel):
        raw = raw.model_dump(mode="json")

    if isinstance(raw, str):
        return _try_parse_json_text(raw)

    if isinstance(raw, Mapping):
        structured = raw.get("structuredContent")
        if structured is None:
            structured = raw.get("structured_content")
        if structured is not None:
            return _jsonable(structured)
        if (
            "content" in raw
            and isinstance(raw["content"], (list, tuple, Mapping, str))
            and set(raw)
            <= {"content", "isError", "is_error", "structuredContent", "structured_content", "type"}
        ):
            return _parse_content_blocks(raw["content"])
        if raw.get("type") in {"text", "input_text", "output_text"} and "text" in raw:
            return _parse_content_blocks([raw])
        return _jsonable(raw)

    if isinstance(raw, (list, tuple)):
        if raw and all(
            isinstance(item, Mapping)
            and item.get("type") in {"text", "input_text", "output_text", "image", "resource"}
            for item in raw
        ):
            return _parse_content_blocks(list(raw))
        return _jsonable(raw)

    return _jsonable(raw)


def _find_items(payload: Any, capability: Capability, depth: int = 0) -> list[Any]:
    """Recursively locate result items in a provider payload."""
    if depth > 3:
        return []
    if isinstance(payload, list):
        return list(payload)
    if not isinstance(payload, Mapping):
        return []

    keys = _CAPABILITY_LIST_KEYS[capability]
    for key in keys:
        if key not in payload:
            continue
        value = payload[key]
        if isinstance(value, list):
            return list(value)
        if isinstance(value, Mapping):
            nested = _find_items(value, capability, depth + 1)
            if nested:
                return nested
            if key in {"weather", "route", "result", "poi", "data"} and key != "data":
                return [value]
    for value in payload.values():
        if isinstance(value, Mapping):
            nested = _find_items(value, capability, depth + 1)
            if nested:
                return nested

    item_like_keys = {
        "id",
        "name",
        "title",
        "origin",
        "destination",
        "city",
        "date",
        "train_no",
        "hotel_id",
        "poi_id",
    }
    if any(key in payload for key in item_like_keys):
        return [payload]
    return []
