#!/usr/bin/env node
"use strict";

/**
 * One-shot E2E send through the tgmd bridge to a real Telegram chat.
 * Renders a deliberately-complicated markdown payload (bold/italic, inline
 * code, fenced code block → file, LaTeX → unicode, CJK, lists, headings)
 * and dispatches each item with `entities` (no parse_mode) per the handoff.
 *
 * Required env:
 *   TELEGRAM_BOT_TOKEN
 *   TELEGRAM_CHAT_ID
 *
 * Optional env:
 *   TGMD_ENTRY    absolute path to `tgmd` (preferred)
 *   TGMD_PYTHON   python interpreter (used with -m tgmd_cli.cli) if no entry
 */

const TelegramBot = require("node-telegram-bot-api");
const { TgmdClient } = require("../tgmd-client");

const token = process.env.TELEGRAM_BOT_TOKEN;
const chatId = process.env.TELEGRAM_CHAT_ID;
if (!token || !chatId) {
  console.error("Set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID");
  process.exit(1);
}

// Polling=false: this script just makes outbound API calls, no listener.
const bot = new TelegramBot(token, { polling: false });
const tgmd = new TgmdClient({ logger: console });

const MARKDOWN = `# tgmd E2E — kitchen sink

This message exercises every feature path through the bridge.

**Inline:** *italic*, **bold**, ***bold-italic***, \`inline-code\`, ~~strike~~, [link](https://example.com).

**LaTeX → Unicode:**
- $E = mc^2$
- $\\alpha + \\beta \\le \\gamma$
- $\\sum_{i=0}^{n} i = \\frac{n(n+1)}{2}$

**CJK + emoji:** 你好世界 — 中文测试 🚀 こんにちは 안녕하세요

**Quote:**
> Quoted text spans
> multiple lines and should
> appear as blockquote entities.

**Numbered list:**
1. first item
2. second item with \`code\`
3. third item — *emphasised*

**Bulleted list:**
- alpha
- beta
- gamma

**A code block (long enough to be extracted as a file by telegramify-markdown):**

\`\`\`python
def fibonacci(n: int) -> list[int]:
    """Return the first n Fibonacci numbers."""
    out: list[int] = []
    a, b = 0, 1
    for _ in range(n):
        out.append(a)
        a, b = b, a + b
    return out


if __name__ == "__main__":
    for k in (5, 10, 20):
        print(f"fib({k}) = {fibonacci(k)}")
\`\`\`

**Table** (telegramify converts tables to Unicode):

| Col A | Col B | Col C |
|-------|-------|-------|
| one   | two   | three |
| four  | five  | six   |

**Done.** Ship it.
`;

(async () => {
  console.log("→ rendering via tgmd...");
  const items = await tgmd.render(MARKDOWN, { maxMessageLength: 4000 });
  console.log(`→ ${items.length} item(s):`);
  for (const it of items) {
    if (it.kind === "text") {
      console.log(`   text  len=${it.text.length} entities=${it.entities.length}`);
    } else {
      console.log(`   ${it.kind}  file=${it.fileName} bytes=${it.fileData.length} caption=${it.captionText?.length || 0}`);
    }
  }

  console.log("\n→ sending to Telegram chat_id=" + chatId);
  let firstSent = false;
  let n = 0;
  for (const it of items) {
    n++;
    try {
      if (it.kind === "text") {
        if (!it.text.trim()) {
          console.log(`   [${n}] skip empty text`);
          continue;
        }
        const r = await bot.sendMessage(chatId, it.text, { entities: it.entities });
        console.log(`   [${n}] text → message_id=${r.message_id}`);
      } else if (it.kind === "file") {
        const r = await bot.sendDocument(
          chatId, it.fileData,
          { caption: it.captionText, caption_entities: it.captionEntities },
          { filename: it.fileName, contentType: "text/plain; charset=utf-8" },
        );
        console.log(`   [${n}] file → message_id=${r.message_id} name=${it.fileName}`);
      } else if (it.kind === "photo") {
        const r = await bot.sendPhoto(
          chatId, it.fileData,
          { caption: it.captionText, caption_entities: it.captionEntities },
          { filename: it.fileName, contentType: "image/png" },
        );
        console.log(`   [${n}] photo → message_id=${r.message_id} name=${it.fileName}`);
      }
      firstSent = true;
      // Pace under per-chat rate limit.
      await new Promise((r) => setTimeout(r, 60));
    } catch (err) {
      console.error(`   [${n}] FAILED: ${err.message}`);
      console.error(err.response?.body || err);
      process.exitCode = 1;
    }
  }

  await tgmd.shutdown();
  console.log(firstSent ? "\nDONE." : "\nNothing was sent.");
  process.exit(process.exitCode || 0);
})().catch((err) => {
  console.error("UNEXPECTED:", err);
  process.exit(1);
});
