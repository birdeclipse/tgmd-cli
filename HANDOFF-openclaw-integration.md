# Integrating tgmd-cli into OpenClaw — Handoff for Claude Code

You (Claude Code) are picking up a partially-built integration. The Python side (`tgmd-cli`) is **done, tested, and committed**. Your job is the **Node.js side**: wire it into OpenClaw's Telegram outbound path.

Read this whole file before writing any code. It tells you what's already decided, what's open, and where the traps are.

---

## What exists already

A Python CLI named `tgmd` lives in this repo (or a sibling repo — verify with the user). It wraps [telegramify-markdown](https://github.com/sudoskys/telegramify-markdown) and exposes it over stdin/stdout. It's the bridge because OpenClaw is Node.js (grammY) and there's no Node.js port of telegramify-markdown with feature parity (LaTeX→Unicode, code-block→file extraction, Mermaid→PNG, length-aware splitting).

The CLI has three modes:

| Command | Use case | Latency |
|---|---|---|
| `tgmd render` | one-shot, raw markdown on stdin | ~85ms (cold start) |
| `tgmd render --json` | one-shot, full JSON envelope on stdin | ~85ms |
| `tgmd serve` | NDJSON daemon, line in / line out | ~2.6ms warm, ~61ms first request |
| `tgmd selfcheck` | smoke test, returns ok=true on success | ~85ms |

**Use `tgmd serve`.** The daemon mode is what makes this practical — spawning Python per message would add 85ms to every reply. Daemon-mode warm calls are essentially free.

---

## Wire format (schema "1") — DO NOT INVENT YOUR OWN

The CLI's contract is fixed. Every line into `tgmd serve` stdin is a JSON request. Every line out of stdout is a JSON response. UTF-8. Compact (no pretty-printing). Newline-terminated.

### Request

```json
{"markdown":"...", "max_message_length":4000, "latex_escape":true, "request_id":"opt"}
```

- `markdown` — required, string
- `max_message_length` — optional, default 4000 (Telegram's hard cap is 4096; the 96-char headroom is intentional)
- `latex_escape` — optional, default true
- `request_id` — optional, echoed back so you can correlate responses to outgoing messages

### Response (success)

```json
{"ok":true,"schema":"1","request_id":"opt","items":[
  {"kind":"text","text":"...","entities":[{"type":"bold","offset":0,"length":4}]},
  {"kind":"file","file_name":"snippet.py","file_data_b64":"...","caption_text":"..."},
  {"kind":"photo","file_name":"diagram.png","file_data_b64":"..."}
]}
```

`items` is ordered. Send them to Telegram in the same order or you'll break user reading flow.

- `kind: "text"` → call `bot.api.sendMessage(chatId, item.text, { entities: item.entities })`
- `kind: "file"` → call `bot.api.sendDocument(chatId, new InputFile(Buffer.from(item.file_data_b64, 'base64'), item.file_name), { caption: item.caption_text, caption_entities: item.caption_entities })`
- `kind: "photo"` → same as file but `sendPhoto`

**The single most important rule: do NOT also pass `parse_mode`.** entities and parse_mode are mutually exclusive in the Telegram Bot API. If you set both, Telegram silently ignores entities and falls back to parse_mode parsing, which destroys the whole point of this bridge.

### Response (error)

```json
{"ok":false,"schema":"1","request_id":"opt","error":"...","error_kind":"bad_input|render_error|import_error"}
```

`error_kind` semantics:
- `bad_input` — your request was malformed. Bug on the Node side. Log loudly.
- `render_error` — telegramify raised. Probably weird markdown. Fall back to plain text.
- `import_error` — telegramify-markdown isn't installed. Don't recover — surface to operator and shut down the channel.

### Startup banner

When `tgmd serve` starts, the FIRST line of stdout is:

```json
{"schema":"1","ready":true,"version":"0.1.0"}
```

Wait for this banner before sending any request. If you don't see it within ~5 seconds, something's wrong (Python missing, telegramify not installed, etc.) — kill the process and surface the error.

---

## Where in OpenClaw to plug in

The OpenClaw Telegram channel uses [grammY](https://grammy.dev) and has its own `textChunkLimit` / `chunkMode` for splitting long messages. **You are replacing that path for outbound messages, not adding a parallel one.**

The intercept point is the channel's "send agent reply" path — wherever the Telegram channel turns an agent text response into one or more `sendMessage` calls. In current OpenClaw layout this is in the Telegram channel adapter (search for `chunkMode`, `textChunkLimit`, or where outbound markdown gets formatted before going to grammY).

### Two integration shapes — pick based on what you find

**Shape A: middleware on the bot instance (preferred if grammY's API surface allows it)**

Wrap `bot.api` so `sendMessage(chatId, text, opts)` becomes "render via tgmd, then dispatch one-or-more sends." This is the cleanest because it transparently covers every code path that sends agent replies, including future ones.

**Shape B: explicit replacement at the chunking site**

Find the function that today does the chunking and replace its body with a call to the tgmd client. Less general but easier to land if the codebase doesn't have a clean middleware seam.

Walk the existing code first. Don't pick a shape until you've read the channel adapter. If you find an existing message-formatting hook OpenClaw already exposes for plugins, use that — don't fork the channel.

---

## What to build

Ship four things in this order:

### 1. `TgmdClient` class — the daemon manager

Owns the `tgmd serve` subprocess lifecycle. Single instance per gateway process.

Required behavior:

- **Spawn lazily** on first request, not at module load. Many users won't use Telegram and shouldn't pay the cost.
- **Wait for the banner** before resolving the first request. Banner timeout: 5 seconds. On timeout, kill the process and reject all pending requests.
- **Pipeline requests with `request_id` correlation.** You write requests and read responses sequentially (the daemon is sequential), but multiple agent turns can be in-flight when message edits / streaming come into play. Use a Map<request_id, {resolve, reject}> and match on the `request_id` field of each response line.
- **Line-buffered NDJSON parsing on stdout.** Use `readline.createInterface({ input: child.stdout })`. Do NOT try to parse stdout as a stream of bytes — newline framing is what makes the protocol work.
- **stderr → log.** Anything Python prints to stderr is operator-relevant. Pipe it to whatever logger OpenClaw uses.
- **Restart on crash.** If the child exits unexpectedly, mark it dead, drain pending requests with a `render_error`, and respawn lazily on the next request. Cap restart frequency (e.g., max 3 restarts per minute) to avoid restart loops on a broken Python install.
- **Graceful shutdown** on `SIGTERM`/`SIGINT`. Write `quit\n` to stdin, wait up to 2 seconds, then `SIGKILL`.

Public interface (suggested, adjust to OpenClaw's style):

```typescript
class TgmdClient {
  constructor(opts: { pythonPath?: string; tgmdPath?: string; logger: Logger });
  async render(markdown: string, opts?: { maxMessageLength?: number; latexEscape?: boolean }): Promise<RenderItem[]>;
  async shutdown(): Promise<void>;
}

type RenderItem =
  | { kind: 'text'; text: string; entities: MessageEntity[] }
  | { kind: 'file'; fileName: string; fileData: Buffer; captionText?: string; captionEntities?: MessageEntity[] }
  | { kind: 'photo'; fileName: string; fileData: Buffer; captionText?: string; captionEntities?: MessageEntity[] };
```

Internally the class deals with base64 — the public interface should hand callers `Buffer` so they can pass it straight to grammY's `InputFile`.

### 2. The send adapter

Takes a `RenderItem[]` and a chat target, dispatches the right grammY calls in order. Three things to get right:

- **Order is preserved.** Use `for...of` with `await`, not `Promise.all`. Telegram doesn't guarantee message order across concurrent sends.
- **Reply threading.** If the original message was a reply or a thread message, propagate `reply_parameters` to the FIRST item only. Subsequent items shouldn't all reply to the same parent.
- **Rate limiting.** Telegram limits bots to ~30 messages/second per bot, ~1/second per chat. A long markdown that explodes into 20 messages will hit this. Either pace the sends (sleep ~50ms between items in the same chat) or rely on grammY's auto-retry (it has one — check `apiThrottler` plugin).

### 3. Config wiring

Add a config section under `channels.telegram`:

```jsonc
{
  "channels": {
    "telegram": {
      "tgmd": {
        "enabled": true,
        "pythonPath": "python3",  // or absolute path
        "tgmdEntry": "tgmd",       // or absolute path to the script
        "maxMessageLength": 4000,
        "latexEscape": true,
        "fallbackOnError": "plain"  // "plain" = send original markdown as text on render_error; "drop" = swallow
      }
    }
  }
}
```

Default `enabled` to **false** unless you can autodetect that `tgmd` is on PATH. We don't want to break existing OpenClaw installs that don't have Python set up.

### 4. Selfcheck integration

On gateway startup, if `tgmd.enabled` is true, run `tgmd selfcheck` once (one-shot, not via the daemon). If it fails, log the error and disable the integration for this run — don't crash the whole gateway.

---

## What NOT to do

These are mistakes I (the previous Claude) considered and ruled out. Don't reopen them without reason.

- **Don't reimplement telegramify in TypeScript.** I checked — the npm packages named `telegramify-markdown` and `@vcc-community/telegramify-markdown` do not have feature parity. They handle MarkdownV2 string conversion but not the LaTeX→Unicode pipeline, code-block-as-file extraction, or Mermaid rendering. The user explicitly wanted all of these. The Python library is the source of truth.

- **Don't run `tgmd render` (one-shot mode) per message.** 85ms × every agent turn = noticeably laggy chat. Use `serve`.

- **Don't try to parse stdout as a stream of bytes.** Use readline with newline framing. The CLI guarantees one JSON object per line.

- **Don't preserve OpenClaw's existing chunking before calling tgmd.** That double-chunks. Pass the full agent response to tgmd, let it own splitting.

- **Don't set `parse_mode` anywhere on the rendered items.** Said this above. Saying it again because it's the #1 failure mode.

- **Don't swallow stderr from the Python child.** That's where useful diagnostics live (Mermaid renderer warnings, telegramify version mismatches).

---

## Edge cases the tests already proved out, so you don't need to retest

- Empty markdown input → `ok=true, items=[]` (or one empty text item). Adapter should skip empty items.
- CJK content (Chinese/Japanese/Korean) → preserved end-to-end, including in entities offsets (telegramify uses UTF-16 code units, which is what Telegram's API expects — matches without conversion).
- Bad JSON on stdin → daemon emits `bad_input` response, keeps running. Don't kill the daemon on individual request errors.
- Schema-valid request with missing `markdown` field → `bad_input`, request_id echoed back if it was in the request.

---

## Edge cases YOU need to handle on the Node side

- **A markdown that produces zero items** (rare but possible with whitespace-only input). Don't send a `sendMessage` with empty text — Telegram rejects it. Log and skip.
- **A `file` item with a giant `file_data_b64`** (>50MB after decoding). Telegram bot upload limit is 50MB. Either chunk further (not always possible) or fall back to sending the markdown as plain text with a note that the attachment was too large.
- **The daemon dies mid-request.** Pending Promises must reject, not hang forever. Wire timeouts (e.g., 30s per request) on every `render()` call, regardless of daemon health, as a safety net.
- **Concurrent sends to the same chat.** Telegram per-chat rate limit is strict. If Two agent turns finish at the same time and each produces 5 items, you'll send 10 messages to the same chat in <1s. Serialize per chat at minimum.

---

## Suggested implementation order

1. Read OpenClaw's Telegram channel adapter end-to-end. Find the chunking point. Decide Shape A vs B.
2. Write `TgmdClient` with no integration — just a Node script that spawns `tgmd serve`, sends one request, prints the result. Verify the wire format is what you expect.
3. Add request pipelining + correlation. Write a unit test that fires 5 concurrent `render()` calls and asserts they all resolve correctly.
4. Add crash recovery + restart limit. Test by `kill -9`-ing the child mid-request.
5. Wire `TgmdClient` into the channel adapter at the chunking point. Behind a config flag.
6. Send adapter (item → grammY call). Test with a markdown containing text, code, and (if you set up Mermaid) a diagram.
7. Selfcheck on startup. Logging. Documentation. Then ask the user to flip `enabled: true` and try it.

Don't try to ship steps 1-7 in one PR. Land step 2 alone first to validate the bridge works at all in their environment.

---

## What to ask the user before starting

- "Where is `tgmd-cli` checked out on your machine? I need the absolute path to the `tgmd` script to put in config defaults." (Likely `~/projects/tgmd-cli`, but confirm.)
- "Should this be merged into the OpenClaw repo, or live as an external plugin?" — affects packaging.
- "Do you want Mermaid enabled?" — Mermaid requires `pip install "telegramify-markdown[mermaid]"` plus playwright/chromium, which is a heavy dep. The user said "all features" earlier but they may want to defer Mermaid until the rest works.

---

## Reference for the wire format

If anything in this doc is ambiguous, the source of truth is `src/tgmd_cli/core.py` and `src/tgmd_cli/serialization.py` in the tgmd-cli repo. The `tests/test_serialization.py` file documents every field's presence/absence rules with executable assertions — read it before assuming what a response looks like.

The full test suite (39 tests, ~1 second) can be run with:

```bash
cd ~/projects/tgmd-cli
PYTHONPATH=src python -m pytest tests/ -v
```

If those pass, the Python side is healthy. Any integration failure after that is on the Node side.
