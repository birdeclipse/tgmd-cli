#!/usr/bin/env node
"use strict";

/**
 * No-LLM Telegram bot — proves the tgmd bridge works end-to-end with only a
 * Telegram bot token. Whatever the user types is treated as markdown and
 * echoed back rendered through tgmd.
 *
 * Required env:
 *   TELEGRAM_BOT_TOKEN   from @BotFather
 *
 * Optional env:
 *   TGMD_ENTRY           absolute path to a `tgmd` script (preferred)
 *   TGMD_PYTHON          python interpreter (default: python3) — used with -m tgmd_cli.cli
 *
 * Usage:
 *   TELEGRAM_BOT_TOKEN=… TGMD_ENTRY=…/.venv/bin/tgmd node echo-bot.js
 */

const TelegramBot = require("node-telegram-bot-api");
const { TgmdClient } = require("../tgmd-client");

const token = process.env.TELEGRAM_BOT_TOKEN;
if (!token) {
  console.error("TELEGRAM_BOT_TOKEN not set");
  process.exit(1);
}

const bot = new TelegramBot(token, { polling: true });
const tgmd = new TgmdClient({ logger: console });

bot.on("message", async (msg) => {
  const chatId = msg.chat.id;
  const text = msg.text;
  if (!text) return;
  if (text.startsWith("/start")) {
    await bot.sendMessage(
      chatId,
      "Send me any markdown and I'll render it back through tgmd. " +
      "Try **bold**, `code`, code blocks, $E=mc^2$, or 中文.",
    );
    return;
  }

  try {
    const items = await tgmd.render(text);
    if (items.length === 0) {
      await bot.sendMessage(chatId, "(nothing to render)");
      return;
    }
    for (const it of items) {
      if (it.kind === "text") {
        if (!it.text.trim()) continue;
        await bot.sendMessage(chatId, it.text, { entities: it.entities });
      } else if (it.kind === "file") {
        await bot.sendDocument(
          chatId, it.fileData,
          { caption: it.captionText, caption_entities: it.captionEntities },
          { filename: it.fileName, contentType: "text/plain; charset=utf-8" },
        );
      } else if (it.kind === "photo") {
        await bot.sendPhoto(
          chatId, it.fileData,
          { caption: it.captionText, caption_entities: it.captionEntities },
          { filename: it.fileName, contentType: "image/png" },
        );
      }
    }
  } catch (err) {
    console.error(`[echo-bot] render error: ${err.message}`);
    await bot.sendMessage(chatId, `render error: ${err.message}`);
  }
});

async function shutdown() {
  console.log("shutting down...");
  try { await bot.stopPolling(); } catch (_) {}
  await tgmd.shutdown();
  process.exit(0);
}
process.on("SIGTERM", shutdown);
process.on("SIGINT", shutdown);

console.log("tgmd echo-bot running on Telegram...");
