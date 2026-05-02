"""Pure conversion functions. No I/O. No CLI concerns. Easy to unit-test."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from typing import Any, Iterable, Literal

# We import lazily inside functions so that:
#   1. `tgmd --help` and `tgmd --version` don't pay the import cost.
#   2. Tests that mock the underlying library can patch before import.
#   3. Mermaid extra failure doesn't poison non-Mermaid usage.


SchemaVersion = Literal["1"]
SCHEMA_VERSION: SchemaVersion = "1"


@dataclass
class RenderRequest:
    """Single conversion request. Keep this minimal — the OpenClaw hook
    layer is what knows about chat IDs, reply targets, etc."""

    markdown: str
    max_message_length: int = 4000  # leave 96 chars headroom under TG's 4096
    latex_escape: bool = True
    request_id: str | None = None  # echoed back for stream-mode correlation


@dataclass
class RenderItem:
    """One output item in the rendered sequence.

    `kind` mirrors telegramify's ContentType but in a stable string form:
      - "text":  send via sendMessage(text, entities=...)
      - "file":  send via sendDocument(file_name, file_data, caption=...)
      - "photo": send via sendPhoto(file_name, file_data, caption=...)

    For file/photo, file_data is base64-encoded so the JSON envelope is safe.
    For text, entities is a list of dicts ready for the Telegram Bot API
    `entities` parameter — pass them as-is, do NOT also set parse_mode.
    """

    kind: Literal["text", "file", "photo"]
    text: str | None = None  # for kind="text"
    entities: list[dict[str, Any]] = field(default_factory=list)
    file_name: str | None = None  # for file/photo
    file_data_b64: str | None = None  # for file/photo
    caption_text: str | None = None  # for file/photo
    caption_entities: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class RenderResponse:
    """Top-level JSON envelope. `ok=False` carries `error` instead of items."""

    ok: bool
    schema: SchemaVersion = SCHEMA_VERSION
    request_id: str | None = None
    items: list[RenderItem] = field(default_factory=list)
    error: str | None = None  # human-readable, on ok=False
    error_kind: str | None = None  # machine-readable: "import_error", "render_error", "bad_input"


def _entities_to_dicts(entities: Iterable[Any]) -> list[dict[str, Any]]:
    """telegramify returns objects with .to_dict(). Defensive: also handle
    plain dicts in case a future version changes the API."""
    out: list[dict[str, Any]] = []
    for e in entities or []:
        if hasattr(e, "to_dict"):
            out.append(e.to_dict())
        elif isinstance(e, dict):
            out.append(dict(e))
        else:
            # Best-effort — skip unknown shapes rather than crash the whole render.
            continue
    return out


async def render(req: RenderRequest) -> RenderResponse:
    """Run telegramify and convert its output to a JSON-safe envelope.

    Async because telegramify() is async (Mermaid rendering uses
    an async pipeline even when no Mermaid is present).
    """

    if not isinstance(req.markdown, str):
        return RenderResponse(
            ok=False,
            request_id=req.request_id,
            error="markdown must be a string",
            error_kind="bad_input",
        )

    if req.max_message_length < 100:
        # Telegram won't accept tiny chunks well; this is almost always a bug.
        return RenderResponse(
            ok=False,
            request_id=req.request_id,
            error="max_message_length must be >= 100",
            error_kind="bad_input",
        )

    try:
        from telegramify_markdown import telegramify
        from telegramify_markdown.content import ContentType
    except ImportError as e:
        return RenderResponse(
            ok=False,
            request_id=req.request_id,
            error=f"telegramify-markdown not installed: {e}",
            error_kind="import_error",
        )

    try:
        results = await telegramify(
            req.markdown,
            max_message_length=req.max_message_length,
            latex_escape=req.latex_escape,
        )
    except Exception as e:
        # Don't leak full tracebacks across the IPC boundary by default;
        # the CLI layer adds them when --debug is set.
        return RenderResponse(
            ok=False,
            request_id=req.request_id,
            error=f"{type(e).__name__}: {e}",
            error_kind="render_error",
        )

    items: list[RenderItem] = []
    for r in results:
        if r.content_type == ContentType.TEXT:
            items.append(
                RenderItem(
                    kind="text",
                    text=r.text,
                    entities=_entities_to_dicts(r.entities),
                )
            )
        elif r.content_type == ContentType.FILE:
            items.append(
                RenderItem(
                    kind="file",
                    file_name=r.file_name,
                    file_data_b64=base64.b64encode(r.file_data).decode("ascii"),
                    caption_text=r.caption_text or None,
                    caption_entities=_entities_to_dicts(r.caption_entities),
                )
            )
        elif r.content_type == ContentType.PHOTO:
            items.append(
                RenderItem(
                    kind="photo",
                    file_name=r.file_name,
                    file_data_b64=base64.b64encode(r.file_data).decode("ascii"),
                    caption_text=r.caption_text or None,
                    caption_entities=_entities_to_dicts(r.caption_entities),
                )
            )
        else:
            # Future-proofing: skip unknown content_type rather than crash.
            # The hook will simply not see this item.
            continue

    return RenderResponse(ok=True, request_id=req.request_id, items=items)
