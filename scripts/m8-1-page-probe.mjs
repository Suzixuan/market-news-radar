// M8.1 page probe: load a page through CDP, measure key UI state, save a screenshot.
// Usage: node smoke-evidence/m8-1-page-probe.mjs <baseUrl> <path> <outJson> <outPng> [viewport]
import { spawn } from "node:child_process";
import { mkdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { randomUUID } from "node:crypto";

const BASE = process.argv[2] ?? "http://127.0.0.1:3001";
const PAGE = process.argv[3] ?? "/";
const OUT_JSON = process.argv[4] ?? "smoke-evidence/m8-1-page-probe.json";
const OUT_PNG = process.argv[5] ?? "";
const VIEWPORT = process.argv[6] ?? "1440x900";
const PORT = 9230;
const CHROME = "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
const PROFILE = join(tmpdir(), `mnr-m81-${randomUUID()}`);

const [width, height] = VIEWPORT.split("x").map((value) => Number(value));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const MEASURE = `(() => {
  const doc = document.documentElement;
  const text = (sel) => {
    const el = document.querySelector(sel);
    return el ? el.innerText.replace(/\\s+/g, ' ').trim() : null;
  };
  const count = (sel) => document.querySelectorAll(sel).length;
  const maxRight = Array.from(document.querySelectorAll('body *')).reduce((max, el) => {
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return max;
    return Math.max(max, r.right);
  }, 0);
  return {
    url: location.pathname,
    innerWidth: window.innerWidth,
    docScrollWidth: doc.scrollWidth,
    overflowX: doc.scrollWidth > window.innerWidth + 1,
    elementOverflowX: maxRight > window.innerWidth + 1,
    statusPill: text('.status-pill'),
    statusPillClass: (document.querySelector('.status-pill') || {}).className || null,
    newsRows: count('.ws-news-row'),
    firstHeadline: text('.ws-news-title'),
    firstSource: text('.ws-news-source'),
    cautionText: text('.caution'),
    systemModeText: text('.panel-flat .hint'),
    bodyText: document.body.innerText.replace(/\\s+/g, ' ').slice(0, 1200),
  };
})()`;

class Cdp {
  constructor(wsUrl) {
    this.ws = new WebSocket(wsUrl);
    this.id = 0;
    this.pending = new Map();
    this.loaded = 0;
  }
  async open() {
    await new Promise((resolve, reject) => {
      this.ws.onopen = resolve;
      this.ws.onerror = reject;
    });
    this.ws.onmessage = (event) => {
      const msg = JSON.parse(event.data);
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        msg.error ? reject(new Error(JSON.stringify(msg.error))) : resolve(msg.result);
      } else if (msg.method === "Page.loadEventFired") {
        this.loaded += 1;
      }
    };
  }
  send(method, params = {}) {
    const id = ++this.id;
    this.ws.send(JSON.stringify({ id, method, params }));
    return new Promise((resolve, reject) => this.pending.set(id, { resolve, reject }));
  }
  async evaluate(expression) {
    const result = await this.send("Runtime.evaluate", { expression, returnByValue: true });
    return result.result.value;
  }
}

async function waitForCdp() {
  for (let i = 0; i < 80; i++) {
    try {
      const res = await fetch(`http://127.0.0.1:${PORT}/json/version`);
      if (res.ok) return true;
    } catch {
      /* retry */
    }
    await sleep(250);
  }
  throw new Error("CDP not ready");
}

const chrome = spawn(
  CHROME,
  [
    "--headless=new",
    "--disable-gpu",
    "--hide-scrollbars",
    "--no-first-run",
    "--no-default-browser-check",
    `--remote-debugging-port=${PORT}`,
    `--user-data-dir=${PROFILE}`,
    "about:blank",
  ],
  { stdio: "ignore" },
);

let result = { url: null, error: null };
try {
  await waitForCdp();
  const created = await fetch(`http://127.0.0.1:${PORT}/json/new?about:blank`, {
    method: "PUT",
  }).then((r) => r.json());
  const cdp = new Cdp(created.webSocketDebuggerUrl);
  await cdp.open();
  await cdp.send("Page.enable");
  await cdp.send("Emulation.setDeviceMetricsOverride", {
    width,
    height,
    deviceScaleFactor: 1,
    mobile: width < 768,
  });
  const before = cdp.loaded;
  await cdp.send("Page.navigate", { url: `${BASE}${PAGE}` });
  for (let i = 0; i < 40 && cdp.loaded === before; i++) await sleep(150);
  await sleep(3000);
  result = await cdp.evaluate(MEASURE);
  if (OUT_PNG) {
    const shot = await cdp.send("Page.captureScreenshot", { format: "png", captureBeyondViewport: false });
    mkdirSync(dirname(OUT_PNG), { recursive: true });
    writeFileSync(OUT_PNG, Buffer.from(shot.data, "base64"));
  }
  cdp.ws.close();
  await fetch(`http://127.0.0.1:${PORT}/json/close/${created.id}`);
} catch (err) {
  result = { ...result, error: String(err.message ?? err) };
} finally {
  chrome.kill();
  await sleep(400);
  rmSync(PROFILE, { recursive: true, force: true });
}

mkdirSync(dirname(OUT_JSON), { recursive: true });
writeFileSync(OUT_JSON, JSON.stringify({ page: PAGE, viewport: VIEWPORT, ...result }, null, 2));
console.log(JSON.stringify(result));
process.exit(result.error ? 1 : 0);
