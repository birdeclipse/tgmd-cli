"""Unit tests for tgmd_cli.core.render — the only place where logic lives.

These tests use the real telegramify-markdown library because it's the
contract we care about. If the upstream library changes shape, these
tests should fail loudly and we update the adapter.
"""

from __future__ import annotations

import base64

import pytest

from tgmd_cli.core import RenderRequest, render


# --- Happy paths ------------------------------------------------------------


async def test_plain_text_no_formatting() -> None:
    resp = await render(RenderRequest(markdown="hello world"))
    assert resp.ok
    assert len(resp.items) == 1
    item = resp.items[0]
    assert item.kind == "text"
    assert item.text == "hello world"
    assert item.entities == []  # no formatting → no entities


async def test_bold_italic_code_produces_entities() -> None:
    resp = await render(RenderRequest(markdown="**bold** _italic_ `code`"))
    assert resp.ok
    assert len(resp.items) == 1
    item = resp.items[0]
    assert item.kind == "text"
    # Entity types should include the three we used.
    types = {e["type"] for e in item.entities}
    assert "bold" in types
    assert "italic" in types
    assert "code" in types
    # Each entity has the canonical Telegram fields.
    for e in item.entities:
        assert "type" in e
        assert "offset" in e
        assert "length" in e
        assert isinstance(e["offset"], int)
        assert isinstance(e["length"], int)


async def test_code_block_extracted_as_file() -> None:
    """telegramify pulls fenced code blocks into separate file items.
    This is how the OpenClaw hook will know to send a sendDocument."""
    md = "Some intro text.\n\n```python\nprint('hello')\nprint('world')\n```\n"
    resp = await render(RenderRequest(markdown=md))
    assert resp.ok

    kinds = [item.kind for item in resp.items]
    # We expect at least one text and one file item, in that order.
    assert "text" in kinds
    assert "file" in kinds
    assert kinds.index("text") < kinds.index("file")

    file_item = next(i for i in resp.items if i.kind == "file")
    assert file_item.file_name is not None
    assert file_item.file_data_b64 is not None
    # Round-trip the base64 to make sure it's valid and contains our code.
    decoded = base64.b64decode(file_item.file_data_b64).decode("utf-8")
    assert "print('hello')" in decoded


async def test_latex_escaped_to_unicode() -> None:
    """latex_escape=True (default) converts \\(...\\) to Unicode.
    We don't pin the exact transform — we just verify it changes the text
    when LaTeX is present and we ASK for escaping."""
    md_with_latex = r"Energy is \(E = mc^2\) per Einstein."
    resp_on = await render(RenderRequest(markdown=md_with_latex, latex_escape=True))
    resp_off = await render(RenderRequest(markdown=md_with_latex, latex_escape=False))
    assert resp_on.ok and resp_off.ok
    text_on = resp_on.items[0].text or ""
    text_off = resp_off.items[0].text or ""
    # With escaping on, the raw \( \) markers should not appear verbatim.
    # With escaping off, behavior is library-defined; we just check the
    # outputs differ, which proves the flag is wired.
    assert text_on != text_off


async def test_long_text_split_into_multiple_chunks() -> None:
    """Long markdown should produce multiple text items below max_message_length."""
    # Build a doc that's clearly longer than 1000 chars but with paragraph
    # boundaries to split on.
    paragraph = "This is a sentence with some **bold** text. " * 8
    md = "\n\n".join(paragraph for _ in range(10))
    assert len(md) > 3000

    resp = await render(RenderRequest(markdown=md, max_message_length=1000))
    assert resp.ok

    text_items = [i for i in resp.items if i.kind == "text"]
    assert len(text_items) >= 2, f"expected split, got {len(text_items)} chunks"
    for item in text_items:
        # telegramify counts UTF-16 code units; for our ASCII input this
        # equals character count. Each chunk should be at or below the
        # limit (telegramify can go slightly over only if a single token
        # exceeds the limit, which our input doesn't have).
        assert item.text is not None
        assert len(item.text) <= 1000, (
            f"chunk size {len(item.text)} exceeded max_message_length=1000"
        )


async def test_request_id_echoed() -> None:
    resp = await render(RenderRequest(markdown="hi", request_id="abc-123"))
    assert resp.ok
    assert resp.request_id == "abc-123"


# --- Error paths ------------------------------------------------------------


async def test_non_string_markdown_rejected() -> None:
    # mypy would catch this, but JSON inputs from the wire don't have types.
    bad = RenderRequest(markdown=12345)  # type: ignore[arg-type]
    resp = await render(bad)
    assert not resp.ok
    assert resp.error_kind == "bad_input"
    assert "string" in (resp.error or "").lower()


async def test_too_small_max_length_rejected() -> None:
    resp = await render(RenderRequest(markdown="hi", max_message_length=10))
    assert not resp.ok
    assert resp.error_kind == "bad_input"


async def test_request_id_returned_on_error() -> None:
    """Errors must echo request_id so the stream-mode client can correlate."""
    resp = await render(
        RenderRequest(markdown="x", max_message_length=5, request_id="rid-7")
    )
    assert not resp.ok
    assert resp.request_id == "rid-7"


# --- Empty / edge inputs ----------------------------------------------------


async def test_empty_markdown() -> None:
    """Empty input shouldn't crash; it should produce an empty (or
    whitespace-only) result. The hook can decide whether to send anything."""
    resp = await render(RenderRequest(markdown=""))
    assert resp.ok
    # Either no items, or a single empty text item — both acceptable.
    assert all(
        i.kind != "text" or (i.text or "").strip() == ""
        for i in resp.items
    )


async def test_only_whitespace_markdown() -> None:
    resp = await render(RenderRequest(markdown="   \n\n  "))
    assert resp.ok  # don't crash


async def test_only_code_block() -> None:
    """A document that is *only* a code block should still produce something
    (a file item, in current telegramify behavior)."""
    md = "```python\nprint(1)\n```"
    resp = await render(RenderRequest(markdown=md))
    assert resp.ok
    # At least one item; the file extraction is what matters.
    assert any(i.kind == "file" for i in resp.items)


async def test_cjk_content_preserved() -> None:
    """Yuxun's primary use case is bilingual — make sure CJK survives."""
    md = "**重要**: 这是一段中文 with English mixed in."
    resp = await render(RenderRequest(markdown=md))
    assert resp.ok
    item = resp.items[0]
    assert item.kind == "text"
    assert "重要" in (item.text or "")
    assert "中文" in (item.text or "")
