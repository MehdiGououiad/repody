import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { parseEnv } from "node:util";

export const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");

/** Absolute path of `name` on PATH (Windows prefers the `.exe` hit), or null. */
export function findExecutable(name) {
  const isWin = process.platform === "win32";
  const result = spawnSync(isWin ? "where.exe" : "which", [name], {
    encoding: "utf8",
    shell: false,
  });
  if (result.status !== 0) return null;
  const lines = (result.stdout || "")
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
  return (isWin && lines.find((line) => line.toLowerCase().endsWith(".exe"))) || lines[0] || null;
}

/** Name usable with `spawn(…, { shell: false })` - Windows needs the full path for shims. */
export function resolveExecutable(name) {
  if (process.platform !== "win32") return name;
  return findExecutable(name) || name;
}

/** `[command, args]` for `uv run --directory backend [--extra otel] …` (dev tools come from the dev group). */
export function uvBackend(args, { dev = false } = {}) {
  const extras = dev ? ["--extra", "otel"] : [];
  return [
    resolveExecutable("uv"),
    ["run", "--directory", path.join(ROOT, "backend"), ...extras, ...args],
  ];
}

/** Run from the repo root by default and exit with the child's status unless `allowFail`. */
export function run(cmd, args, opts = {}) {
  const result = spawnSync(cmd, args, {
    cwd: opts.cwd ?? ROOT,
    encoding: "utf8",
    stdio: opts.inherit ? "inherit" : ["ignore", "pipe", "pipe"],
    shell: false,
    env: { ...process.env, ...opts.env },
  });
  if (result.status !== 0 && !opts.allowFail) {
    if (!opts.inherit) {
      if (result.stdout?.trim()) process.stderr.write(result.stdout);
      if (result.stderr?.trim()) process.stderr.write(result.stderr);
    }
    process.exit(result.status ?? 1);
  }
  return result;
}

/** `node deploy/scripts/llama-serve.mjs <cmd>` (host NuExtract) with inherited output. */
export function llamaServe(cmd, opts = {}) {
  return run(process.execPath, ["deploy/scripts/llama-serve.mjs", cmd], {
    inherit: true,
    ...opts,
  });
}

export function copyIfMissing(src, dest) {
  if (fs.existsSync(dest)) return false;
  if (!fs.existsSync(src)) {
    console.warn(`warn: missing template ${path.relative(ROOT, src)}`);
    return false;
  }
  fs.mkdirSync(path.dirname(dest), { recursive: true });
  fs.copyFileSync(src, dest);
  console.log(`created ${path.relative(ROOT, dest)}`);
  return true;
}

/** Parse a .env file with Node's built-in dotenv parser (util.parseEnv); {} when missing. */
export function parseEnvFile(filePath) {
  return fs.existsSync(filePath) ? parseEnv(fs.readFileSync(filePath, "utf8")) : {};
}

export async function fetchProbe(url, timeoutMs = 5000, init = {}) {
  const started = Date.now();
  try {
    const res = await fetch(url, {
      ...init,
      signal: init.signal ?? AbortSignal.timeout(timeoutMs),
    });
    const text = await res.text();
    return {
      ok: res.ok,
      status: res.status,
      ms: Date.now() - started,
      detail: text.slice(0, 160).replace(/\s+/g, " ").trim(),
    };
  } catch (error) {
    return {
      ok: false,
      status: 0,
      ms: Date.now() - started,
      detail: error instanceof Error ? error.message : String(error),
    };
  }
}

/** GET `url`; body is parsed JSON when possible, else raw text. */
export async function fetchJson(url) {
  const res = await fetch(url);
  const text = await res.text();
  let body;
  try {
    body = JSON.parse(text);
  } catch {
    body = text;
  }
  return { ok: res.ok, status: res.status, body };
}

/** Poll a local llama-server until `/v1/models` answers (models can take minutes to load). */
export async function waitForLlamaServer(port, { timeoutMs = 600_000 } = {}) {
  const started = Date.now();
  while (Date.now() - started < timeoutMs) {
    try {
      const { ok } = await fetchJson(`http://127.0.0.1:${port}/v1/models`);
      if (ok) return true;
    } catch {
      // retry
    }
    await new Promise((r) => setTimeout(r, 3000));
  }
  return false;
}
