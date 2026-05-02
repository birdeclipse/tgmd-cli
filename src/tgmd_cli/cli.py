"""CLI entrypoint.

Usage:
    # One-shot: read full markdown from stdin, write JSON envelope to stdout.
    echo "**bold**" | tgmd render

    # Stream / daemon: NDJSON over stdin/stdout. One request line in,
    # one response line out, repeat. Exit on EOF or "quit" line.
    tgmd serve

    # Smoke check: does telegramify import and run on a trivial input?
    tgmd selfcheck

The stream mode is what amortizes Python startup cost across many messages.
The OpenClaw outbound hook is expected to keep one tgmd subprocess per
gateway and pipe NDJSON to it.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import traceback
from typing import TextIO

from . import __version__
from .core import RenderResponse, render
from .serialization import dumps, request_from_dict, response_to_dict


def _err_response(msg: str, kind: str, request_id: str | None = None) -> dict:
    return response_to_dict(
        RenderResponse(ok=False, request_id=request_id, error=msg, error_kind=kind)
    )


async def _cmd_render(args: argparse.Namespace, stdin: TextIO, stdout: TextIO) -> int:
    """One-shot: read either a JSON envelope (--json) or raw markdown,
    return one response."""
    raw = stdin.read()

    if args.json:
        try:
            req_dict = json.loads(raw)
            req = request_from_dict(req_dict)
        except (json.JSONDecodeError, ValueError) as e:
            stdout.write(dumps(_err_response(f"bad input: {e}", "bad_input")) + "\n")
            return 2
    else:
        # Raw markdown on stdin, options come from argv.
        from .core import RenderRequest

        req = RenderRequest(
            markdown=raw,
            max_message_length=args.max_length,
            latex_escape=not args.no_latex_escape,
        )

    resp = await render(req)
    stdout.write(dumps(response_to_dict(resp)) + "\n")
    stdout.flush()
    return 0 if resp.ok else 1


async def _cmd_serve(args: argparse.Namespace, stdin: TextIO, stdout: TextIO) -> int:
    """Daemon mode: NDJSON in, NDJSON out, line-buffered.

    Each line of stdin must be a complete JSON request. Each response is
    one line. EOF on stdin → graceful shutdown.

    We send a banner first so the parent knows we're alive — without this,
    a slow first import looks like a hang to the OpenClaw hook.
    """
    banner = {"schema": "1", "ready": True, "version": __version__}
    stdout.write(dumps(banner) + "\n")
    stdout.flush()

    # Read line by line. asyncio.to_thread keeps stdin reads non-blocking
    # so a future enhancement could process requests concurrently — for
    # now we keep it strictly sequential to preserve order, which matters
    # for streaming agent output.
    while True:
        line = await asyncio.to_thread(stdin.readline)
        if line == "":  # EOF
            return 0
        line = line.strip()
        if not line:
            continue
        if line == "quit":
            return 0

        # Two-phase parse: json.loads first (so we can salvage request_id
        # even if the schema is wrong), then request_from_dict.
        rid: str | None = None
        try:
            req_dict = json.loads(line)
        except json.JSONDecodeError as e:
            stdout.write(dumps(_err_response(f"bad json: {e}", "bad_input", None)) + "\n")
            stdout.flush()
            continue

        if isinstance(req_dict, dict):
            raw_rid = req_dict.get("request_id")
            if isinstance(raw_rid, str):
                rid = raw_rid

        try:
            req = request_from_dict(req_dict)
        except ValueError as e:
            stdout.write(dumps(_err_response(f"bad input: {e}", "bad_input", rid)) + "\n")
            stdout.flush()
            continue

        try:
            resp = await render(req)
        except Exception as e:
            # render() catches its own errors and returns ok=False; if we
            # land here something went wrong in our own code.
            tb = traceback.format_exc() if args.debug else ""
            msg = f"{type(e).__name__}: {e}" + (f"\n{tb}" if tb else "")
            stdout.write(dumps(_err_response(msg, "render_error", req.request_id)) + "\n")
            stdout.flush()
            continue

        stdout.write(dumps(response_to_dict(resp)) + "\n")
        stdout.flush()


async def _cmd_selfcheck(args: argparse.Namespace, stdin: TextIO, stdout: TextIO) -> int:
    """Verify the install. Useful for the OpenClaw hook to call once at
    startup and surface a clear error if Python deps are missing."""
    from .core import RenderRequest

    req = RenderRequest(markdown="**hello** `world`")
    resp = await render(req)
    stdout.write(dumps(response_to_dict(resp)) + "\n")
    stdout.flush()
    return 0 if resp.ok else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="tgmd",
        description="telegramify-markdown CLI bridge for OpenClaw",
    )
    p.add_argument("--version", action="version", version=f"tgmd {__version__}")
    p.add_argument("--debug", action="store_true", help="include tracebacks in errors")

    sub = p.add_subparsers(dest="cmd", required=True)

    p_render = sub.add_parser("render", help="one-shot: stdin → JSON response")
    p_render.add_argument(
        "--json", action="store_true",
        help="stdin is a full JSON request envelope (default: stdin is raw markdown)",
    )
    p_render.add_argument(
        "--max-length", type=int, default=4000,
        help="max chars per text chunk (default: 4000)",
    )
    p_render.add_argument(
        "--no-latex-escape", action="store_true",
        help="disable LaTeX → Unicode conversion",
    )

    sub.add_parser("serve", help="daemon: NDJSON in, NDJSON out")
    sub.add_parser("selfcheck", help="verify install with a trivial render")

    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    handlers = {
        "render": _cmd_render,
        "serve": _cmd_serve,
        "selfcheck": _cmd_selfcheck,
    }
    handler = handlers[args.cmd]
    return asyncio.run(handler(args, sys.stdin, sys.stdout))


if __name__ == "__main__":
    sys.exit(main())
