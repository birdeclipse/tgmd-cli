"""JSON serialization. Kept separate so tests can exercise the wire format
without going through stdin/stdout."""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import Any

from .core import RenderItem, RenderRequest, RenderResponse


def response_to_dict(resp: RenderResponse) -> dict[str, Any]:
    """Convert RenderResponse to a dict suitable for json.dumps.

    Drops fields that are None or default-empty to keep the wire small —
    the hook should treat missing keys as defaults.
    """
    d: dict[str, Any] = {
        "ok": resp.ok,
        "schema": resp.schema,
    }
    if resp.request_id is not None:
        d["request_id"] = resp.request_id
    if resp.ok:
        d["items"] = [_item_to_dict(i) for i in resp.items]
    else:
        d["error"] = resp.error
        d["error_kind"] = resp.error_kind
    return d


def _item_to_dict(item: RenderItem) -> dict[str, Any]:
    d: dict[str, Any] = {"kind": item.kind}
    if item.kind == "text":
        d["text"] = item.text
        if item.entities:
            d["entities"] = item.entities
    else:  # file or photo
        d["file_name"] = item.file_name
        d["file_data_b64"] = item.file_data_b64
        if item.caption_text:
            d["caption_text"] = item.caption_text
        if item.caption_entities:
            d["caption_entities"] = item.caption_entities
    return d


def request_from_dict(d: dict[str, Any]) -> RenderRequest:
    """Parse a request dict. Raises ValueError on missing required field
    or wrong type — the CLI layer catches this and emits a bad_input
    response."""
    if not isinstance(d, dict):
        raise ValueError("request must be a JSON object")
    if "markdown" not in d:
        raise ValueError("request missing required field: markdown")
    md = d["markdown"]
    if not isinstance(md, str):
        raise ValueError("markdown must be a string")

    return RenderRequest(
        markdown=md,
        max_message_length=int(d.get("max_message_length", 4000)),
        latex_escape=bool(d.get("latex_escape", True)),
        request_id=d.get("request_id"),
    )


def dumps(d: dict[str, Any]) -> str:
    """Compact JSON for the wire. ensure_ascii=False keeps the payload
    small for CJK-heavy content (Yuxun's primary use case is bilingual)."""
    return json.dumps(d, ensure_ascii=False, separators=(",", ":"))
