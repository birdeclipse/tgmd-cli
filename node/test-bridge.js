#!/usr/bin/env node
"use strict";

/**
 * E2E bridge smoke test. Spawns the tgmd daemon via TgmdClient, fires several
 * markdown payloads in parallel, asserts schema. No Telegram network calls.
 *
 * Usage:
 *   TGMD_ENTRY=/abs/path/to/tgmd node test-tgmd-bridge.js
 *   # or
 *   TGMD_PYTHON=/abs/path/to/python3 node test-tgmd-bridge.js
 */

const { TgmdClient, tgmdSelfcheck } = require("./tgmd-client");

const FAILURES = [];
function check(name, cond, detail) {
  if (cond) {
    console.log(`  ✓ ${name}`);
  } else {
    console.log(`  ✗ ${name} ${detail ? "— " + detail : ""}`);
    FAILURES.push(name);
  }
}

(async () => {
  console.log("[1/5] selfcheck");
  const sc = await tgmdSelfcheck();
  check("selfcheck ok", sc.ok, sc.reason);
  if (!sc.ok) {
    console.error("aborting — bridge not healthy");
    process.exit(1);
  }

  const client = new TgmdClient({ logger: console });

  console.log("[2/5] simple bold");
  {
    const items = await client.render("**hello world**");
    check("one item returned", items.length === 1);
    check("text kind", items[0].kind === "text");
    check("text stripped of **", items[0].text === "hello world");
    check("bold entity", items[0].entities.some((e) => e.type === "bold"));
  }

  console.log("[3/5] CJK + LaTeX");
  {
    const md = "Math `x = 1`. CJK 中文测试. LaTeX $E=mc^2$";
    const items = await client.render(md);
    check(">=1 item", items.length >= 1);
    check("CJK preserved", items[0].text.includes("中文测试"));
    check("LaTeX → unicode (E=mc²)", items[0].text.includes("E=mc²"));
    check("code entity present", items[0].entities.some((e) => e.type === "code"));
  }

  console.log("[4/5] code block extraction");
  {
    const md =
      "Here is some Python:\n\n```python\nprint('hello from a long code block')\nfor i in range(100):\n    pass\n```\n\nDone.";
    const items = await client.render(md);
    const file = items.find((i) => i.kind === "file");
    check("a file item was extracted", !!file);
    if (file) {
      check("file is a Buffer", Buffer.isBuffer(file.fileData));
      check("file has filename", typeof file.fileName === "string" && file.fileName.length > 0);
      check("file content non-empty", file.fileData.length > 0);
    }
  }

  console.log("[5/5] concurrent requests with rid correlation");
  {
    const promises = [];
    for (let i = 0; i < 10; i++) {
      promises.push(client.render(`payload _${i}_ with **bold-${i}**`));
    }
    const results = await Promise.all(promises);
    check("all 10 resolved", results.length === 10);
    let allMatch = true;
    for (let i = 0; i < 10; i++) {
      const text = results[i][0]?.text || "";
      if (!text.includes(`payload ${i}`) || !text.includes(`bold-${i}`)) {
        allMatch = false;
        console.log(`    mismatch at i=${i}: ${JSON.stringify(text)}`);
      }
    }
    check("each response matches its request_id payload", allMatch);
  }

  console.log("[6/6] empty markdown");
  {
    const items = await client.render("   \n\n   ");
    check("whitespace-only renders without throwing", Array.isArray(items));
  }

  await client.shutdown();

  if (FAILURES.length) {
    console.error(`\nFAILED: ${FAILURES.length} check(s):\n  - ${FAILURES.join("\n  - ")}`);
    process.exit(1);
  }
  console.log("\nALL CHECKS PASSED");
  process.exit(0);
})().catch((err) => {
  console.error("\nUnexpected error:", err);
  process.exit(1);
});
