# tgmd-cli — telegramify-markdown bridge

A small two-language bridge that converts arbitrary Markdown into Telegram Bot API call shapes (`sendMessage` / `sendDocument` / `sendPhoto` with pre-computed `entities` — **never** `parse_mode`). Useful when the host process is Node.js but the rendering library you want is Python ([`telegramify-markdown`](https://github.com/sudoskys/telegramify-markdown)).

**Zero LLM dependency.** Markdown in, Telegram-ready items out. Any LLM is in the consumer, not in this bridge.

## What's in the box

```
src/tgmd_cli/        Python CLI: `tgmd render` / `tgmd serve` (NDJSON daemon) / `tgmd selfcheck`
tests/               39 pytest tests covering wire format, errors, CLI subprocess
node/
  tgmd-client.js     Node client — daemon manager, request_id correlation, restart cap, no runtime deps
  test-bridge.js     6-section bridge smoke (no API keys, no Telegram network)
  examples/
    echo-bot.js      No-LLM Telegram bot — needs only TELEGRAM_BOT_TOKEN
    e2e-live-send.js One-shot live-send harness (kitchen-sink markdown payload)
  scripts/smoke.sh   Runs pytest + node bridge test
pyproject.toml       Python entry point: tgmd = tgmd_cli.cli:main
```

## Wire contract (schema "1")

Request (one JSON object per stdin line in `serve` mode):

```json
{"markdown":"...", "max_message_length":4000, "latex_escape":true, "request_id":"opt"}
```

Response — text/file/photo `items[]`, ordered. `entities` is ready to pass straight through to `sendMessage(..., {entities})`. Code blocks long enough to split out come back as `kind:"file"` with `file_data_b64`. Mermaid blocks (with the `mermaid` extra) come back as `kind:"photo"`.

Full spec lives in [`HANDOFF-openclaw-integration.md`](./HANDOFF-openclaw-integration.md).

## Install — Python side

```bash
git clone git@github.com:birdeclipse/tgmd-cli.git
cd tgmd-cli

python3 -m venv .venv
.venv/bin/pip install -e ".[test]"
# or with the optional Mermaid renderer:
.venv/bin/pip install -e ".[test,mermaid]"

# Verify
.venv/bin/pytest tests/ -q       # 39 passed
.venv/bin/tgmd selfcheck         # → {"ok":true,...}
```

The `tgmd` script ends up at `.venv/bin/tgmd`. Note that path — it's what the Node side wants.

## Install — Node bridge

```bash
# (the bridge has zero runtime deps; nothing to install for the client itself)
TGMD_ENTRY=$PWD/.venv/bin/tgmd node node/test-bridge.js   # → ALL CHECKS PASSED
# or run the combined smoke
bash node/scripts/smoke.sh
```

## OpenClaw integration

There are two ways to wire tgmd into an OpenClaw Telegram channel. Pick one based on whether you want to stay LLM-free.

### A. No-LLM end-to-end (echo bot)

The fastest way to verify the bridge actually reaches Telegram, with no API keys beyond the bot token. Whatever the user types is rendered through tgmd and echoed back.

```bash
cd node/examples
npm install                       # pulls node-telegram-bot-api only

TELEGRAM_BOT_TOKEN=…  \
TGMD_ENTRY=$HOME/projects/tgmd-cli/.venv/bin/tgmd \
  node echo-bot.js
```

Open the bot in Telegram, `/start`, then send any markdown. You should see it come back with bold/italic/code/CJK/LaTeX rendered, and any long fenced code block delivered as a `.py`/`.txt` document.

### B. LLM-driven OpenClaw quickstart bot

The [awesome-openclaw-agents](https://github.com/mergisi/awesome-openclaw-agents) `quickstart/bot.js` is a thin Anthropic-driven Telegram bot. To swap its `parse_mode:"Markdown"` send path for tgmd:

1. Clone tgmd-cli next to `awesome-openclaw-agents` (the demo references it via relative path):

   ```text
   ~/projects/
     tgmd-cli/                    ← this repo (or a clone of it)
     awesome-openclaw-agents/
       quickstart/
   ```

2. Install + venv tgmd-cli (Python install above).

3. In `quickstart/bot.js`, add at the top:

   ```js
   const { TgmdClient } = require("../../tgmd-cli/node/tgmd-client");
   const tgmd = new TgmdClient({ logger: console });
   ```

4. Replace the existing `bot.sendMessage(chatId, reply, { parse_mode: "Markdown" })` call with a loop that walks rendered items and dispatches them. A complete reference implementation lives at [`node/examples/e2e-live-send.js`](./node/examples/e2e-live-send.js); copy its inner item loop into your `bot.js`.

5. Set the env var so the bridge can find the Python CLI:

   ```bash
   export TGMD_ENTRY=$HOME/projects/tgmd-cli/.venv/bin/tgmd
   ```

6. Run as normal:

   ```bash
   cd ~/projects/awesome-openclaw-agents/quickstart
   npm install
   TELEGRAM_BOT_TOKEN=… ANTHROPIC_API_KEY=… node bot.js
   ```

### Critical rules (failing these breaks the whole bridge)

- **Never** also set `parse_mode` when sending an item with `entities`. Telegram silently drops `entities` if both are present. The whole point of this bridge is pre-computed entities.
- For `kind: "file"` / `"photo"`, pass `contentType` explicitly to `node-telegram-bot-api`'s `sendDocument`/`sendPhoto` (e.g., `"text/plain; charset=utf-8"` for code-block files, `"image/png"` for Mermaid). Otherwise the lib's MIME-from-magic-bytes detector throws on plain text Buffers.
- Wait for the daemon banner (`{"schema":"1","ready":true,...}`) before sending any request. The included `TgmdClient` does this for you.

## Configuration knobs

Read by both `TgmdClient` and the example bots; all optional.

| Env var | Default | Meaning |
|---|---|---|
| `TGMD_ENTRY` | unset | Absolute path to a `tgmd` script. Preferred over `TGMD_PYTHON`. |
| `TGMD_PYTHON` | `python3` | Python interpreter used with `-m tgmd_cli.cli` if `TGMD_ENTRY` unset. |
| `TELEGRAM_BOT_TOKEN` | — | Required for any of the example bots. |
| `TELEGRAM_CHAT_ID` | — | Required for `e2e-live-send.js` only. |

## Verifying changes

After any modification, run:

```bash
bash node/scripts/smoke.sh
```

This runs the Python pytest suite (39 tests) and the Node bridge smoke (6 sections) without any network or API keys.

For a real round trip to Telegram (token required):

```bash
cd node/examples
npm install
TELEGRAM_BOT_TOKEN=… TELEGRAM_CHAT_ID=… \
  TGMD_ENTRY=$PWD/../../.venv/bin/tgmd \
  node e2e-live-send.js
```

Sends a deliberately complicated markdown payload (headings, bold/italic/strike/code, lists, blockquote, table, LaTeX, CJK, fenced code block) and prints each `message_id`.

## License

MIT
