"""Tests for the JSON wire format. These are the contract with the
OpenClaw outbound hook — break them and the hook breaks."""

from __future__ import annotations

import json

import pytest

from tgmd_cli.core import RenderItem, RenderResponse
from tgmd_cli.serialization import (
    dumps,
    request_from_dict,
    response_to_dict,
)


def test_response_dict_includes_schema_version() -> None:
    """The hook may want to switch on schema version someday; never drop it."""
    resp = RenderResponse(ok=True)
    d = response_to_dict(resp)
    assert d["schema"] == "1"


def test_ok_response_has_items_not_error() -> None:
    resp = RenderResponse(
        ok=True, items=[RenderItem(kind="text", text="hi", entities=[])]
    )
    d = response_to_dict(resp)
    assert d["ok"] is True
    assert "items" in d
    assert "error" not in d
    assert "error_kind" not in d


def test_error_response_has_error_not_items() -> None:
    resp = RenderResponse(ok=False, error="boom", error_kind="bad_input")
    d = response_to_dict(resp)
    assert d["ok"] is False
    assert d["error"] == "boom"
    assert d["error_kind"] == "bad_input"
    assert "items" not in d


def test_request_id_included_when_set() -> None:
    resp = RenderResponse(ok=True, request_id="r-1")
    assert response_to_dict(resp)["request_id"] == "r-1"


def test_request_id_omitted_when_none() -> None:
    resp = RenderResponse(ok=True, request_id=None)
    assert "request_id" not in response_to_dict(resp)


def test_text_item_dropping_empty_entities() -> None:
    item = RenderItem(kind="text", text="hi", entities=[])
    d = response_to_dict(RenderResponse(ok=True, items=[item]))
    item_d = d["items"][0]
    assert item_d == {"kind": "text", "text": "hi"}


def test_file_item_includes_required_fields() -> None:
    item = RenderItem(
        kind="file",
        file_name="snippet.py",
        file_data_b64="cHJpbnQoMSk=",  # base64 of "print(1)"
        caption_text="A python snippet",
        caption_entities=[{"type": "italic", "offset": 0, "length": 1}],
    )
    d = response_to_dict(RenderResponse(ok=True, items=[item]))
    item_d = d["items"][0]
    assert item_d["kind"] == "file"
    assert item_d["file_name"] == "snippet.py"
    assert item_d["file_data_b64"] == "cHJpbnQoMSk="
    assert item_d["caption_text"] == "A python snippet"
    assert item_d["caption_entities"] == [{"type": "italic", "offset": 0, "length": 1}]


def test_file_item_omits_empty_caption() -> None:
    item = RenderItem(
        kind="file", file_name="x.py", file_data_b64="eA==", caption_text=None
    )
    d = response_to_dict(RenderResponse(ok=True, items=[item]))
    item_d = d["items"][0]
    assert "caption_text" not in item_d
    assert "caption_entities" not in item_d


def test_dumps_uses_compact_format() -> None:
    """No spaces between fields — keeps the wire smaller, and we never
    pretty-print across the IPC boundary."""
    s = dumps({"a": 1, "b": "x"})
    assert " " not in s


def test_dumps_preserves_cjk_unicode() -> None:
    """ensure_ascii=False — don't bloat CJK content into \\uXXXX escapes."""
    s = dumps({"text": "中文"})
    assert "中文" in s
    assert "\\u" not in s


def test_dumps_round_trip_produces_valid_json() -> None:
    payload = {"ok": True, "items": [{"kind": "text", "text": "héllo 中"}]}
    s = dumps(payload)
    assert json.loads(s) == payload


# --- request parsing --------------------------------------------------------


def test_request_from_dict_minimal() -> None:
    req = request_from_dict({"markdown": "hi"})
    assert req.markdown == "hi"
    assert req.max_message_length == 4000  # default
    assert req.latex_escape is True
    assert req.request_id is None


def test_request_from_dict_full() -> None:
    req = request_from_dict({
        "markdown": "**x**",
        "max_message_length": 2048,
        "latex_escape": False,
        "request_id": "abc",
    })
    assert req.markdown == "**x**"
    assert req.max_message_length == 2048
    assert req.latex_escape is False
    assert req.request_id == "abc"


def test_request_missing_markdown() -> None:
    with pytest.raises(ValueError, match="markdown"):
        request_from_dict({})


def test_request_wrong_type_for_markdown() -> None:
    with pytest.raises(ValueError, match="string"):
        request_from_dict({"markdown": 42})


def test_request_not_a_dict() -> None:
    with pytest.raises(ValueError):
        request_from_dict([1, 2, 3])  # type: ignore[arg-type]
