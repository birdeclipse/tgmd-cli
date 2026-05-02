# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

`tgmd-cli` — a thin CLI bridge around [`telegramify-markdown`](https://pypi.org/project/telegramify-markdown/). It converts Markdown into the JSON envelope the OpenClaw outbound hook needs to call Telegram's Bot API (`sendMessage` / `sendDocument` / `sendPhoto`) with pre-computed `entities`. The CLI is the IPC seam — Python does the rendering, the host process (Node/Go OpenClaw hook) does the network.

## Layout

```
src/tgmd_cli/      # Python package — cli.py, core.py, serialization.py, __init__.py
tests/             # pytest tests for the Python side
node/              # Node client (the consumer-facing half of the bridge)
  tgmd-client.js   # TgmdClient class, no runtime deps
  test-bridge.js   # bridge smoke test, no API keys, no Telegram network
  package.json
  examples/        # standalone consumer demos
    echo-bot.js    # no-LLM Telegram bot — needs only TELEGRAM_BOT_TOKEN
    package.json
  scripts/smoke.sh # runs pytest + bridge test, both halves at once
pyproject.toml     # Python entry point: tgmd = tgmd_cli.cli:main
```

`test_cli.py` shells out via `subprocess.run([python, "-m", "tgmd_cli.cli", ...])` with `PYTHONPATH=src`, so editable install is not strictly needed for those tests but is required for the `tgmd` console-script form.

**The bridge has zero LLM dependency.** Both the Python CLI and the Node client are pure markdown-to-Telegram-API converters. Any LLM is in the consumer, not the bridge.

## Common commands

```bash
# install (editable) + test deps
pip install -e ".[test]"
# or with the optional Mermaid renderer
pip install -e ".[test,mermaid]"

# run all tests (asyncio_mode=auto, so async test fns work without decorator)
pytest

# single test
pytest tests/test_core.py::test_plain_text_no_formatting -xvs

# CLI smoke
echo "**bold**" | tgmd render
tgmd selfcheck
tgmd serve   # NDJSON daemon
```

## Node bridge (`node/`)

`TgmdClient` (in `node/tgmd-client.js`) is a daemon manager: lazy spawn of `tgmd serve`, 5s banner wait, NDJSON readline, `request_id`-keyed pending Map, 30s per-request timeout, restart cap (3 per minute), graceful shutdown via `quit\n` + 2s SIGKILL fallback. `tgmdSelfcheck()` is exported as a one-shot helper.

Public `render()` returns `RenderItem[]` where text items carry `{ text, entities }` and file/photo items carry `{ fileName, fileData: Buffer, captionText, captionEntities }` — already decoded so callers pass the Buffer straight to `sendDocument`/`sendPhoto`.

### Consumers

Two examples, neither part of the bridge:

- **`node/examples/echo-bot.js`** — no-LLM. Reflects user-typed markdown back through tgmd. Needs only `TELEGRAM_BOT_TOKEN`. This is the canonical "does the bridge work?" demo.
- **`~/projects/awesome-openclaw-agents/quickstart/bot.js`** — LLM-driven (Anthropic). Imports `TgmdClient` from this repo via relative path, replaces the original `parse_mode:"Markdown"` send call with the rendered-items loop, falls back to plain text on render error (never `parse_mode`).

### Verify with no API keys

```bash
bash node/scripts/smoke.sh
# runs pytest (39) + node test-bridge.js (6 sections), all green
```

The Node side resolves `tgmd` via `TGMD_ENTRY` (preferred, absolute path to a `tgmd` script) or `TGMD_PYTHON` (interpreter, used with `-m tgmd_cli.cli`). `smoke.sh` auto-picks `.venv/bin/tgmd` when present.

## Architecture

Three files, strict separation:

- **`core.py`** — pure async logic. `render(RenderRequest) -> RenderResponse`. No I/O, no argparse. `telegramify_markdown` is **imported lazily inside `render()`** for three reasons spelled out in the code: keep `--help`/`--version` cheap, allow tests to patch before import, and isolate the optional Mermaid extra. Errors are **never** raised across the boundary — they become `ok=False` responses with `error_kind ∈ {"import_error", "render_error", "bad_input"}`.
- **`serialization.py`** — wire format. `response_to_dict` drops None/empty fields to keep NDJSON small. `dumps` uses `ensure_ascii=False` + compact separators (CJK-heavy primary use case). `request_from_dict` raises `ValueError` on bad shape, which the CLI translates into a `bad_input` response.
- **`cli.py`** — three subcommands: `render` (one-shot), `serve` (NDJSON daemon, the cost-amortizing path), `selfcheck` (install verification). `serve` writes a `{"schema":"1","ready":true,...}` banner first so the parent process can detect the slow first import as ready vs. hung. Request order is preserved (sequential await loop) — important for streaming agent output.

### Wire contract (schema "1")

Request:
```json
{"markdown": "...", "max_message_length": 4000, "latex_escape": true, "request_id": "optional-echo"}
```

Response on success:
```json
{"ok": true, "schema": "1", "request_id": "...", "items": [{"kind": "text"|"file"|"photo", ...}]}
```

For `kind: "text"`, the host calls `sendMessage(text, entities=...)`. For `file`/`photo`, `file_data_b64` is base64; decode and call `sendDocument`/`sendPhoto`. Pass `entities` straight through — **do not also set `parse_mode`**, that's the whole point of pre-computing entities.

`request_id` is for stream-mode correlation: the daemon echoes it back so the host can route concurrent responses (today `serve` is sequential, but the field is part of the contract).

### Operational note

`max_message_length` defaults to 4000, which is 96 chars under Telegram's 4096 limit — the headroom matters because Telegram counts UTF-16 code units, not characters, so emoji and CJK can push a 4000-char Python string past 4096 on the wire.
