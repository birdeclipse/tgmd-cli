"use strict";

const { spawn } = require("child_process");
const readline = require("readline");
const crypto = require("crypto");

const BANNER_TIMEOUT_MS = 5000;
const REQUEST_TIMEOUT_MS = 30000;
const SHUTDOWN_GRACE_MS = 2000;
const RESTART_WINDOW_MS = 60000;
const RESTART_LIMIT = 3;

class TgmdClient {
  constructor(opts = {}) {
    this.pythonPath = opts.pythonPath || process.env.TGMD_PYTHON || "python3";
    this.tgmdEntry = opts.tgmdEntry || process.env.TGMD_ENTRY || null;
    this.cwd = opts.cwd || process.cwd();
    this.logger = opts.logger || console;

    this.child = null;
    this.rl = null;
    this.ready = false;
    this.spawning = null;
    this.pending = new Map();
    this.restartTimestamps = [];
    this.shuttingDown = false;
  }

  _spawnArgs() {
    if (this.tgmdEntry) {
      return { cmd: this.tgmdEntry, args: ["serve"] };
    }
    return { cmd: this.pythonPath, args: ["-m", "tgmd_cli.cli", "serve"] };
  }

  async _spawn() {
    if (this.spawning) return this.spawning;

    this.spawning = new Promise((resolve, reject) => {
      const { cmd, args } = this._spawnArgs();
      this.logger.log(`[tgmd] spawning: ${cmd} ${args.join(" ")}`);

      const child = spawn(cmd, args, {
        cwd: this.cwd,
        stdio: ["pipe", "pipe", "pipe"],
        env: { ...process.env, PYTHONUNBUFFERED: "1" },
      });

      const rl = readline.createInterface({
        input: child.stdout,
        crlfDelay: Infinity,
      });

      let banner = false;
      const bannerTimer = setTimeout(() => {
        if (!banner) {
          this.logger.error("[tgmd] banner timeout");
          child.kill("SIGKILL");
          reject(new Error("tgmd banner timeout"));
        }
      }, BANNER_TIMEOUT_MS);

      rl.on("line", (line) => {
        if (!line.trim()) return;
        let msg;
        try {
          msg = JSON.parse(line);
        } catch (e) {
          this.logger.error(`[tgmd] non-JSON stdout: ${line}`);
          return;
        }
        if (!banner) {
          if (msg.ready === true && msg.schema === "1") {
            banner = true;
            clearTimeout(bannerTimer);
            this.child = child;
            this.rl = rl;
            this.ready = true;
            this.logger.log(`[tgmd] ready (version=${msg.version})`);
            resolve();
          } else {
            clearTimeout(bannerTimer);
            child.kill("SIGKILL");
            reject(new Error(`unexpected first line: ${line}`));
          }
          return;
        }
        this._onResponse(msg);
      });

      child.stderr.on("data", (chunk) => {
        const s = chunk.toString().trimEnd();
        if (s) this.logger.error(`[tgmd:stderr] ${s}`);
      });

      child.on("exit", (code, signal) => {
        this.logger.warn(`[tgmd] exited code=${code} signal=${signal}`);
        clearTimeout(bannerTimer);
        this._onChildExit();
      });

      child.on("error", (err) => {
        clearTimeout(bannerTimer);
        if (!banner) reject(err);
        else this.logger.error(`[tgmd] spawn error: ${err.message}`);
      });
    });

    try {
      await this.spawning;
    } finally {
      this.spawning = null;
    }
  }

  _onResponse(msg) {
    const rid = msg.request_id;
    if (!rid || !this.pending.has(rid)) {
      // bad_input without rid (e.g. unparseable line) — not actionable
      if (msg.ok === false) {
        this.logger.warn(`[tgmd] orphan error: ${msg.error}`);
      } else {
        this.logger.warn(`[tgmd] orphan response: ${JSON.stringify(msg).slice(0, 200)}`);
      }
      return;
    }
    const { resolve, reject, timer } = this.pending.get(rid);
    clearTimeout(timer);
    this.pending.delete(rid);

    if (msg.ok) {
      resolve((msg.items || []).map(decodeItem));
    } else {
      const err = new Error(msg.error || "tgmd error");
      err.kind = msg.error_kind || "render_error";
      reject(err);
    }
  }

  _onChildExit() {
    this.ready = false;
    const dead = this.child;
    this.child = null;
    this.rl = null;

    // Drain pending with render_error so callers can fall back.
    for (const [rid, { reject, timer }] of this.pending.entries()) {
      clearTimeout(timer);
      const e = new Error("tgmd daemon exited");
      e.kind = "render_error";
      reject(e);
    }
    this.pending.clear();

    if (this.shuttingDown) return;

    // Cap restart frequency.
    const now = Date.now();
    this.restartTimestamps = this.restartTimestamps.filter(
      (t) => now - t < RESTART_WINDOW_MS,
    );
    if (this.restartTimestamps.length >= RESTART_LIMIT) {
      this.logger.error(
        `[tgmd] restart limit hit (${RESTART_LIMIT}/${RESTART_WINDOW_MS}ms) — disabling`,
      );
      this.disabled = true;
    }
    void dead;
  }

  async render(markdown, opts = {}) {
    if (this.disabled) {
      const e = new Error("tgmd disabled after restart loop");
      e.kind = "render_error";
      throw e;
    }
    if (!this.ready) {
      this.restartTimestamps.push(Date.now());
      await this._spawn();
    }

    const rid = crypto.randomBytes(8).toString("hex");
    const req = {
      markdown,
      request_id: rid,
    };
    if (opts.maxMessageLength != null) req.max_message_length = opts.maxMessageLength;
    if (opts.latexEscape != null) req.latex_escape = opts.latexEscape;

    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        if (this.pending.delete(rid)) {
          const e = new Error(`tgmd request timeout (${REQUEST_TIMEOUT_MS}ms)`);
          e.kind = "render_error";
          reject(e);
        }
      }, REQUEST_TIMEOUT_MS);

      this.pending.set(rid, { resolve, reject, timer });

      try {
        this.child.stdin.write(JSON.stringify(req) + "\n");
      } catch (err) {
        clearTimeout(timer);
        this.pending.delete(rid);
        reject(err);
      }
    });
  }

  async shutdown() {
    this.shuttingDown = true;
    if (!this.child) return;
    try {
      this.child.stdin.write("quit\n");
      this.child.stdin.end();
    } catch (_) {}

    const child = this.child;
    await new Promise((resolve) => {
      const t = setTimeout(() => {
        try { child.kill("SIGKILL"); } catch (_) {}
        resolve();
      }, SHUTDOWN_GRACE_MS);
      child.once("exit", () => {
        clearTimeout(t);
        resolve();
      });
    });
  }
}

function decodeItem(it) {
  if (it.kind === "text") {
    return {
      kind: "text",
      text: it.text || "",
      entities: it.entities || [],
    };
  }
  return {
    kind: it.kind, // file | photo
    fileName: it.file_name,
    fileData: Buffer.from(it.file_data_b64 || "", "base64"),
    captionText: it.caption_text || undefined,
    captionEntities: it.caption_entities || [],
  };
}

/**
 * One-shot selfcheck: spawn `tgmd selfcheck`, parse stdout, return ok bool.
 * Doesn't share lifecycle with TgmdClient — used at startup.
 */
async function tgmdSelfcheck(opts = {}) {
  const pythonPath = opts.pythonPath || process.env.TGMD_PYTHON || "python3";
  const tgmdEntry = opts.tgmdEntry || process.env.TGMD_ENTRY || null;
  const { cmd, args } = tgmdEntry
    ? { cmd: tgmdEntry, args: ["selfcheck"] }
    : { cmd: pythonPath, args: ["-m", "tgmd_cli.cli", "selfcheck"] };

  return new Promise((resolve) => {
    const child = spawn(cmd, args, { stdio: ["ignore", "pipe", "pipe"] });
    let out = "";
    let err = "";
    child.stdout.on("data", (b) => { out += b.toString(); });
    child.stderr.on("data", (b) => { err += b.toString(); });
    child.on("error", (e) => resolve({ ok: false, reason: `spawn: ${e.message}` }));
    child.on("close", (code) => {
      const line = out.trim().split("\n").pop() || "";
      try {
        const j = JSON.parse(line);
        resolve({ ok: !!j.ok && code === 0, reason: j.error || err.trim() || null });
      } catch (_) {
        resolve({ ok: false, reason: err.trim() || `non-JSON output (code ${code})` });
      }
    });
  });
}

module.exports = { TgmdClient, tgmdSelfcheck };
