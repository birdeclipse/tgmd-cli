"""End-to-end CLI tests. We invoke the real Python module via subprocess
to make sure stdin/stdout buffering and argument parsing behave correctly.

These are slower than unit tests (one full Python startup each) but they
catch real-world problems that mocked-out tests miss — line buffering,
unicode handling on stdout, exit codes, NDJSON framing.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest


# Run the CLI as a module so we don't need an editable install.
CLI_CMD = [sys.executable, "-m", "tgmd_cli.cli"]


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """Make sure src/ is importable for the subprocess."""
    import os

    src_dir = str(Path(__file__).parent.parent / "src")
    existing = os.environ.get("PYTHONPATH", "")
    new_path = src_dir + (":" + existing if existing else "")
    return {**os.environ, "PYTHONPATH": new_path}


# --- one-shot render --------------------------------------------------------


def test_render_raw_markdown_on_stdin(env: dict[str, str]) -> None:
    proc = subprocess.run(
        CLI_CMD + ["render"],
        input="**bold**",
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert proc.returncode == 0, f"stderr: {proc.stderr}"
    resp = json.loads(proc.stdout.strip())
    assert resp["ok"] is True
    assert resp["schema"] == "1"
    assert len(resp["items"]) == 1
    assert resp["items"][0]["kind"] == "text"
    assert resp["items"][0]["text"] == "bold"


def test_render_json_envelope_on_stdin(env: dict[str, str]) -> None:
    payload = json.dumps(
        {
            "markdown": "hi",
            "max_message_length": 1000,
            "request_id": "r-42",
        }
    )
    proc = subprocess.run(
        CLI_CMD + ["render", "--json"],
        input=payload,
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert proc.returncode == 0
    resp = json.loads(proc.stdout.strip())
    assert resp["ok"] is True
    assert resp["request_id"] == "r-42"


def test_render_bad_json_envelope_returns_bad_input(env: dict[str, str]) -> None:
    proc = subprocess.run(
        CLI_CMD + ["render", "--json"],
        input="not valid json {",
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    # exit code 2 = bad input (Unix convention for usage errors)
    assert proc.returncode == 2
    resp = json.loads(proc.stdout.strip())
    assert resp["ok"] is False
    assert resp["error_kind"] == "bad_input"


def test_render_cjk_roundtrip(env: dict[str, str]) -> None:
    """Make sure stdin (utf-8) → CLI → stdout (utf-8) preserves CJK."""
    proc = subprocess.run(
        CLI_CMD + ["render"],
        input="**重要** 中文测试",
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert proc.returncode == 0
    resp = json.loads(proc.stdout.strip())
    assert resp["ok"] is True
    text = resp["items"][0]["text"]
    assert "重要" in text
    assert "中文测试" in text


# --- selfcheck --------------------------------------------------------------


def test_selfcheck_succeeds(env: dict[str, str]) -> None:
    proc = subprocess.run(
        CLI_CMD + ["selfcheck"],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
    )
    assert proc.returncode == 0
    resp = json.loads(proc.stdout.strip())
    assert resp["ok"] is True
    # Make sure selfcheck actually invoked the renderer — there should be
    # at least one item produced from the test input.
    assert len(resp["items"]) >= 1
    # And the test input contains formatting, so we expect entities.
    text_items = [i for i in resp["items"] if i["kind"] == "text"]
    assert text_items, "selfcheck should produce a text item"
    assert text_items[0].get("entities"), (
        "selfcheck input has formatting, so output should have entities"
    )


# --- stream mode ------------------------------------------------------------


def test_serve_banner_then_handles_two_requests(env: dict[str, str]) -> None:
    """Daemon mode: open subprocess, feed two requests, expect two responses
    (plus the startup banner). This is the path OpenClaw would use."""
    proc = subprocess.Popen(
        CLI_CMD + ["serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,  # line-buffered
        env=env,
    )
    assert proc.stdin and proc.stdout

    try:
        # Banner first.
        banner_line = proc.stdout.readline()
        banner = json.loads(banner_line)
        assert banner.get("ready") is True
        assert banner.get("schema") == "1"

        # First request.
        proc.stdin.write(json.dumps({"markdown": "**a**", "request_id": "1"}) + "\n")
        proc.stdin.flush()
        resp1 = json.loads(proc.stdout.readline())
        assert resp1["ok"] is True
        assert resp1["request_id"] == "1"
        assert resp1["items"][0]["text"] == "a"

        # Second request — proves the process kept its imports warm.
        proc.stdin.write(json.dumps({"markdown": "_b_", "request_id": "2"}) + "\n")
        proc.stdin.flush()
        resp2 = json.loads(proc.stdout.readline())
        assert resp2["ok"] is True
        assert resp2["request_id"] == "2"

        # Clean shutdown via "quit" sentinel.
        proc.stdin.write("quit\n")
        proc.stdin.flush()
        proc.wait(timeout=10)
        assert proc.returncode == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_serve_eof_clean_shutdown(env: dict[str, str]) -> None:
    """Closing stdin should make serve exit 0."""
    proc = subprocess.Popen(
        CLI_CMD + ["serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
        env=env,
    )
    assert proc.stdin and proc.stdout

    try:
        # Wait for banner.
        banner_line = proc.stdout.readline()
        assert json.loads(banner_line)["ready"] is True

        # Close stdin → EOF → graceful exit.
        proc.stdin.close()
        proc.wait(timeout=10)
        assert proc.returncode == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_serve_bad_input_does_not_kill_daemon(env: dict[str, str]) -> None:
    """A malformed request line should produce an error response but the
    daemon must keep running for the next request. This is critical —
    without it, one bad message takes down the whole channel."""
    proc = subprocess.Popen(
        CLI_CMD + ["serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
        env=env,
    )
    assert proc.stdin and proc.stdout

    try:
        # Drop the banner.
        proc.stdout.readline()

        # Send garbage.
        proc.stdin.write("not json at all\n")
        proc.stdin.flush()
        err_resp = json.loads(proc.stdout.readline())
        assert err_resp["ok"] is False
        assert err_resp["error_kind"] == "bad_input"

        # Daemon should still answer a follow-up request normally.
        proc.stdin.write(json.dumps({"markdown": "hi", "request_id": "after"}) + "\n")
        proc.stdin.flush()
        ok_resp = json.loads(proc.stdout.readline())
        assert ok_resp["ok"] is True
        assert ok_resp["request_id"] == "after"

        proc.stdin.write("quit\n")
        proc.stdin.flush()
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_serve_correlates_request_id_on_error(env: dict[str, str]) -> None:
    """When an error happens, the response must echo the request_id so the
    NDJSON-pipelined client can match it to the right outgoing request."""
    proc = subprocess.Popen(
        CLI_CMD + ["serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
        env=env,
    )
    assert proc.stdin and proc.stdout

    try:
        proc.stdout.readline()  # banner

        # Send a bad-but-parseable request (max_message_length too small).
        proc.stdin.write(
            json.dumps({"markdown": "hi", "max_message_length": 5, "request_id": "rid-x"})
            + "\n"
        )
        proc.stdin.flush()
        resp = json.loads(proc.stdout.readline())
        assert resp["ok"] is False
        assert resp["request_id"] == "rid-x"

        proc.stdin.write("quit\n")
        proc.stdin.flush()
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def test_serve_correlates_request_id_on_schema_error(env: dict[str, str]) -> None:
    """Schema-valid JSON but missing required field — we should still
    echo the request_id, because we got far enough to parse it."""
    proc = subprocess.Popen(
        CLI_CMD + ["serve"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
        env=env,
    )
    assert proc.stdin and proc.stdout

    try:
        proc.stdout.readline()  # banner

        # Valid JSON object, but missing the "markdown" field.
        proc.stdin.write(json.dumps({"request_id": "rid-q"}) + "\n")
        proc.stdin.flush()
        resp = json.loads(proc.stdout.readline())
        assert resp["ok"] is False
        assert resp["error_kind"] == "bad_input"
        assert resp["request_id"] == "rid-q"

        proc.stdin.write("quit\n")
        proc.stdin.flush()
        proc.wait(timeout=10)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
