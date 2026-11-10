// Phase C workspace probe: load a workspace page through CDP, measure the four modules,
// optionally run the stock -> news -> catalyst -> close -> switch-stock chain, and save a screenshot.
//
// Usage:
//   node scripts/phase-c-workspace-probe.mjs <baseUrl> <path> <outJson> [outPng] [viewport] [flow]
//   node scripts/phase-c-workspace-probe.mjs http://127.0.0.1:3031 / .run/pc.json shot.png 1920x1080 chain
//
// flow: none（默认，只测量）| chain（联动链与旧详情残留检查）
// 只读取真实页面状态，不写入任何数据；截图仅用于证据冻结。
import { spawn } from "node:child_process";
import { mkdirSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import { randomUUID } from "node:crypto";

const BASE = process.argv[2] ?? "http://127.0.0.1:3031";
const PAGE = process.argv[3] ?? "/";
const OUT_JSON = process.argv[4] ?? ".run/phase-c-workspace-probe.json";
const OUT_PNG = process.argv[5] ?? "";
const VIEWPORT = process.argv[6] ?? "1920x1080";
const FLOW = process.argv[7] ?? "none";
const PORT = 9231;
const CHROME = "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe";
const PROFILE = join(tmpdir(), `mnr-pc-${randomUUID()}`);

const [width, height] = VIEWPORT.split("x").map((value) => Number(value));
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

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
  const box = (sel) => {
    const el = document.querySelector(sel);
    if (!el) return null;
    const r = el.getBoundingClientRect();
    return {
      left: Math.round(r.left),
      width: Math.round(r.width),
      top: Math.round(r.top),
      height: Math.round(r.height),
      bottom: Math.round(r.bottom),
    };
  };
  const inViewport = (sel) => Array.from(document.querySelectorAll(sel)).filter((el) => {
    const r = el.getBoundingClientRect();
    return r.height > 0 && r.top >= 0 && r.bottom <= window.innerHeight + 1;
  }).length;
  // 视口 ∩ 滚动容器 的裁剪交集：只有整行同时落在两者内才算“完整可见”（初始 scrollTop=0）。
  const cropVisible = (sel, paneSel) => {
    const pane = document.querySelector(paneSel);
    if (!pane) return 0;
    const pr = pane.getBoundingClientRect();
    return Array.from(document.querySelectorAll(sel)).filter((el) => {
      const r = el.getBoundingClientRect();
      if (r.height <= 0) return false;
      const top = Math.max(r.top, pr.top, 0);
      const bottom = Math.min(r.bottom, pr.bottom, window.innerHeight);
      return bottom - top >= r.height - 1;
    }).length;
  };
  const paneScroll = (sel) => {
    const el = document.querySelector(sel);
    if (!el) return null;
    return {
      overflowY: getComputedStyle(el).overflowY,
      clientHeight: el.clientHeight,
      scrollHeight: el.scrollHeight,
      scrollTop: el.scrollTop,
    };
  };
  const panes = Array.from(document.querySelectorAll('.ws-pane, .ws-detail-slot .ws-pane')).map((el) => el.className);
  return {
    url: location.pathname,
    innerWidth: window.innerWidth,
    innerHeight: window.innerHeight,
    docScrollWidth: doc.scrollWidth,
    docScrollHeight: doc.scrollHeight,
    pageScrollHeight: Math.max(doc.scrollHeight, document.body.scrollHeight),
    scrollY: Math.round(window.scrollY),
    overflowX: doc.scrollWidth > window.innerWidth + 1,
    elementOverflowX: maxRight > window.innerWidth + 1,
    paneOrder: panes,
    paneBoxes: {
      watchlist: box('.ws-pane-watchlist'),
      news: box('.ws-pane-news'),
      catalyst: box('.ws-pane-catalyst'),
      detail: box('.ws-pane-detail'),
      topline: box('.ws-topline'),
      main: box('.app-main-wide') || box('.app-main'),
    },
    paneScroll: {
      watchlist: paneScroll('.ws-pane-watchlist'),
      news: paneScroll('.ws-pane-news'),
      catalyst: paneScroll('.ws-pane-catalyst'),
      detail: paneScroll('.ws-pane-detail'),
    },
    counts: {
      watchRows: count('.ws-wl-row'),
      watchRowsInView: inViewport('.ws-wl-row'),
      newsRows: count('.ws-news-row'),
      newsRowsInView: inViewport('.ws-news-row'),
      catalystRows: count('.ws-cat-row'),
      catalystRowsInView: inViewport('.ws-cat-row'),
      pressableRows: count('[aria-pressed]'),
    },
    cropVisible: {
      watch: cropVisible('.ws-wl-row', '.ws-pane-watchlist'),
      news: cropVisible('.ws-news-row', '.ws-pane-news'),
      catalyst: cropVisible('.ws-cat-row', '.ws-pane-catalyst'),
    },
    selected: {
      symbol: text('.ws-wl-row-active .ws-wl-symbol'),
      newsTitle: text('.ws-news-row-active .ws-news-title'),
      catalystHeadline: text('.ws-cat-row-active .ws-cat-headline'),
    },
    paneTitles: Array.from(document.querySelectorAll('.ws-pane-title')).map((el) => el.innerText.trim()),
    catalystMeta: text('.ws-pane-catalyst .ws-pane-meta'),
    catalystHeadlines: Array.from(document.querySelectorAll('.ws-cat-headline')).map((el) => el.innerText.trim()),
    catalystEmpty: text('.ws-pane-catalyst .ws-pane-empty'),
    catalystError: (() => {
      const el = document.querySelector('.ws-pane-catalyst .inline-error');
      return el ? el.innerText.replace(/\\s+/g, ' ').trim() : null;
    })(),
    newsMeta: text('.ws-pane-news .ws-pane-meta'),
    detailAria: (document.querySelector('.ws-pane-detail') || {}).getAttribute
      ? document.querySelector('.ws-pane-detail').getAttribute('aria-label')
      : null,
    detailHeadline: text('.ws-detail-headline'),
    detailEmpty: text('.ws-pane-empty'),
    detailPrice: text('.ws-detail-last'),
    errorText: text('.inline-error') || text('[role="alert"]'),
    cautionText: text('.caution'),
    statusPill: text('.status-pill'),
    bodyText: document.body.innerText.replace(/\\s+/g, ' ').slice(0, 600),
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
    const result = await this.send("Runtime.evaluate", {
      expression,
      returnByValue: true,
      awaitPromise: true,
    });
    if (result.exceptionDetails) {
      throw new Error(result.exceptionDetails.text ?? "evaluate failed");
    }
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

/** 联动链：股票 → 新闻 → 催化 → 关闭 → 换股票。全部通过真实 DOM 点击驱动。 */
async function runChain(cdp, onStep, startSymbolArg) {
  const click = async (selector, index = 0) =>
    cdp.evaluate(`(() => {
      const el = document.querySelectorAll(${JSON.stringify(selector)})[${index}];
      if (!el) return null;
      const label = el.innerText.replace(/\\s+/g, ' ').trim().slice(0, 80);
      el.click();
      return label;
    })()`);
  const wait = () => sleep(1200);

  const selectAllGroups = () =>
    cdp.evaluate(`(() => {
      const select = document.querySelector('.ws-wl-group-control select');
      if (!select) return null;
      select.value = 'all';
      select.dispatchEvent(new Event('change', { bubbles: true }));
      return select.value;
    })()`);

  const clickSymbol = (symbol) =>
    cdp.evaluate(`(() => {
      const wanted = ${JSON.stringify(symbol)}.toUpperCase();
      const row = Array.from(document.querySelectorAll('.ws-wl-row')).find(
        (el) => ((el.querySelector('.ws-wl-symbol') || {}).innerText || '').trim().toUpperCase() === wanted,
      );
      if (!row) return null;
      row.click();
      return row.innerText.replace(/\\s+/g, ' ').trim().slice(0, 60);
    })()`);

  // 给定起始 ticker 时先切到“全部”分组，用真实点击选中它，保证链接场景从指定股票开始。
  const startSymbol = startSymbolArg;
  if (startSymbol) {
    await selectAllGroups();
    await sleep(1000);
  }
  const firstSymbol = startSymbol ? await clickSymbol(startSymbol) : await click(".ws-wl-row", 0);
  await wait();
  onStep("symbol", { clicked: firstSymbol }, await cdp.evaluate(MEASURE));

  const firstNews = await click(".ws-news-row .ws-news-hit", 0);
  await wait();
  onStep("news", { clicked: firstNews }, await cdp.evaluate(MEASURE));

  const firstCatalyst = await click(".ws-cat-row", 0);
  await wait();
  onStep("catalyst", { clicked: firstCatalyst }, await cdp.evaluate(MEASURE));

  const cleared = await cdp.evaluate(`(() => {
    const btn = document.querySelector('.ws-pane-detail .text-btn');
    if (!btn) return null;
    btn.click();
    return btn.innerText.trim();
  })()`);
  await wait();
  onStep("clear-detail", { clicked: cleared }, await cdp.evaluate(MEASURE));

  const secondSymbol = startSymbol
    ? await cdp.evaluate(`(() => {
        const rows = Array.from(document.querySelectorAll('.ws-wl-row'));
        const active = rows.findIndex((el) => el.className.includes('ws-wl-row-active'));
        const next = rows[(active + 1) % rows.length];
        if (!next) return null;
        const label = next.innerText.replace(/\\s+/g, ' ').trim().slice(0, 60);
        next.click();
        return label;
      })()`)
    : await click(".ws-wl-row", 1);
  await wait();
  onStep("switch-symbol", { clicked: secondSymbol }, await cdp.evaluate(MEASURE));
  return { startSymbol: startSymbol ?? null, firstSymbol, firstNews, firstCatalyst, cleared, secondSymbol };
}

/** 逐股票矩阵：把分组切到“全部”，依次选中指定 ticker 并记录催化栏/新闻栏真实状态。 */
async function runMatrix(cdp, symbols, onStep) {
  const switched = await cdp.evaluate(`(() => {
    const select = document.querySelector('.ws-wl-group-control select');
    if (!select) return null;
    select.value = 'all';
    select.dispatchEvent(new Event('change', { bubbles: true }));
    return select.value;
  })()`);
  await sleep(1000);
  const results = [];
  for (const symbol of symbols) {
    const clicked = await cdp.evaluate(`(() => {
      const wanted = ${JSON.stringify(symbol)}.toUpperCase();
      const row = Array.from(document.querySelectorAll('.ws-wl-row')).find(
        (el) => ((el.querySelector('.ws-wl-symbol') || {}).innerText || '').trim().toUpperCase() === wanted,
      );
      if (!row) return null;
      row.click();
      return row.innerText.replace(/\\s+/g, ' ').trim().slice(0, 60);
    })()`);
    await sleep(1400);
    const snapshot = await cdp.evaluate(MEASURE);
    results.push({ symbol, clicked, ...snapshot });
    onStep(symbol, { clicked }, snapshot);
  }
  return { groupSwitch: switched, results };
}

/**
 * 有失败判别力的断言流程（R2）：首屏密度 / 页面纵向高度 / 详情定位。
 * 任一项不达标时本脚本以非零退出码结束；只读取真实渲染，不写任何数据。
 */
async function runAssertions(cdp, onStep) {
  const checks = [];
  const add = (name, pass, detail) => {
    checks.push({ name, pass: Boolean(pass), detail });
  };
  const clickFirst = (selector) =>
    cdp.evaluate(`(() => {
      const el = document.querySelector(${JSON.stringify(selector)});
      if (!el) return null;
      const label = el.innerText.replace(/\\s+/g, ' ').trim().slice(0, 80);
      el.click();
      return label;
    })()`);
  const wide = width >= 1280;

  const initial = await cdp.evaluate(MEASURE);
  onStep("initial", {}, initial);

  if (wide) {
    add(
      "no-page-scroll",
      initial.pageScrollHeight <= height + 2,
      { pageScrollHeight: initial.pageScrollHeight, viewport: height },
    );
    // 首屏密度硬门槛按 PM 完成标准只在 1920×1080（height >= 1000）判定；
    // 其它宽视口只要求不整页滚动、无横向溢出与各栏独立滚动，不另立阈值。
    if (height >= 1000) {
      add("news-fully-visible>=10", initial.cropVisible.news >= 10, initial.cropVisible);
      add("watch-fully-visible>=10", initial.cropVisible.watch >= 10, initial.cropVisible);
      add(
        "catalyst-fully-visible>=4",
        initial.counts.catalystRows === 0 || initial.cropVisible.catalyst >= 4,
        { ...initial.cropVisible, catalystRows: initial.counts.catalystRows },
      );
    }
  }
  add("no-horizontal-overflow", !initial.overflowX && !initial.elementOverflowX, {
    overflowX: initial.overflowX,
    elementOverflowX: initial.elementOverflowX,
  });
  add(
    "panes-have-independent-scroll",
    ["news", "watchlist", "catalyst", "detail"].every((key) => {
      const pane = initial.paneScroll?.[key];
      return !pane || pane.overflowY === "auto" || pane.overflowY === "scroll";
    }),
    initial.paneScroll,
  );

  const newsClicked = await clickFirst(".ws-news-row .ws-news-hit");
  await sleep(1800);
  const afterNews = await cdp.evaluate(MEASURE);
  onStep("news-click", { clicked: newsClicked }, afterNews);
  add(
    "detail-visible-after-news-click",
    Boolean(
      afterNews.paneBoxes?.detail &&
        afterNews.paneBoxes.detail.height > 40 &&
        afterNews.paneBoxes.detail.top >= 0 &&
        afterNews.paneBoxes.detail.top < height - 80,
    ),
    {
      detailBox: afterNews.paneBoxes?.detail ?? null,
      scrollY: afterNews.scrollY,
      detailAria: afterNews.detailAria,
    },
  );
  add(
    "news-detail-content-present",
    afterNews.detailAria === "新闻详情" && Boolean(afterNews.detailHeadline),
    { detailAria: afterNews.detailAria, detailHeadline: afterNews.detailHeadline },
  );
  if (wide) {
    add("no-page-scroll-after-news-click", afterNews.scrollY === 0, { scrollY: afterNews.scrollY });
  }

  if (initial.counts.catalystRows > 0) {
    const catalystClicked = await clickFirst(".ws-cat-row");
    await sleep(1800);
    const afterCatalyst = await cdp.evaluate(MEASURE);
    onStep("catalyst-click", { clicked: catalystClicked }, afterCatalyst);
    add(
      "detail-visible-after-catalyst-click",
      Boolean(
        afterCatalyst.paneBoxes?.detail &&
          afterCatalyst.paneBoxes.detail.height > 40 &&
          afterCatalyst.paneBoxes.detail.top >= 0 &&
          afterCatalyst.paneBoxes.detail.top < height - 80,
      ),
      {
        detailBox: afterCatalyst.paneBoxes?.detail ?? null,
        scrollY: afterCatalyst.scrollY,
        detailAria: afterCatalyst.detailAria,
      },
    );
    add(
      "catalyst-detail-content-present",
      afterCatalyst.detailAria === "催化事件详情" && Boolean(afterCatalyst.detailHeadline),
      { detailAria: afterCatalyst.detailAria, detailHeadline: afterCatalyst.detailHeadline },
    );
    if (wide) {
      add("no-page-scroll-after-catalyst-click", afterCatalyst.scrollY === 0, {
        scrollY: afterCatalyst.scrollY,
      });
    }
  }

  return { checks, initial, afterNews };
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

const result = { page: PAGE, viewport: VIEWPORT, flow: FLOW, error: null, steps: [] };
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
  await sleep(3500);
  result.initial = await cdp.evaluate(MEASURE);
  if (FLOW === "chain") {
    result.clicked = await runChain(
      cdp,
      (name, payload, snapshot) => {
        result.steps.push({ step: name, ...payload, snapshot });
      },
      process.argv[8] ? process.argv[8].trim() : null,
    );
  } else if (FLOW === "matrix") {
    const symbols = (process.argv[8] ?? "NVDA,MU,LITE,INTC").split(",").map((s) => s.trim()).filter(Boolean);
    result.symbols = symbols;
    result.clicked = await runMatrix(cdp, symbols, (name, payload, snapshot) => {
      result.steps.push({ step: name, ...payload, snapshot });
    });
  } else if (FLOW === "watch") {
    // 用于断连/恢复：先记录加载时刻状态，等待期间外部恢复后端，再记录稳定后状态。
    const seconds = Number(process.argv[8] ?? 25);
    result.watchSeconds = seconds;
    result.recovered = await (async () => {
      await sleep(seconds * 1000);
      return cdp.evaluate(MEASURE);
    })();
  } else if (FLOW === "assert") {
    result.assertions = await runAssertions(cdp, (name, payload, snapshot) => {
      result.steps.push({ step: name, ...payload, snapshot });
    });
    result.checks = result.assertions.checks;
  }
  if (OUT_PNG) {
    const shot = await cdp.send("Page.captureScreenshot", {
      format: "png",
      captureBeyondViewport: false,
    });
    mkdirSync(dirname(OUT_PNG), { recursive: true });
    writeFileSync(OUT_PNG, Buffer.from(shot.data, "base64"));
  }
  await cdp.send("Page.captureScreenshot").catch(() => null);
  cdp.ws.close();
  await fetch(`http://127.0.0.1:${PORT}/json/close/${created.id}`);
} catch (err) {
  result.error = String(err?.message ?? err);
} finally {
  chrome.kill();
  await sleep(400);
  rmSync(PROFILE, { recursive: true, force: true });
  mkdirSync(dirname(OUT_JSON), { recursive: true });
  writeFileSync(OUT_JSON, JSON.stringify(result, null, 2));
  console.log(JSON.stringify({
    page: result.page,
    viewport: result.viewport,
    error: result.error,
    initial: result.initial
      ? {
          overflowX: result.initial.overflowX,
          elementOverflowX: result.initial.elementOverflowX,
          counts: result.initial.counts,
          cropVisible: result.initial.cropVisible,
          pageScrollHeight: result.initial.pageScrollHeight,
          scrollY: result.initial.scrollY,
          paneTitles: result.initial.paneTitles,
          paneBoxes: result.initial.paneBoxes,
          catalystMeta: result.initial.catalystMeta,
        }
      : null,
    checks: result.checks ?? null,
    steps: result.steps.map((step) => ({
      step: step.step,
      clicked: step.clicked,
      detailAria: step.snapshot?.detailAria ?? null,
      detailHeadline: step.snapshot?.detailHeadline ?? null,
      symbol: step.snapshot?.selected?.symbol ?? null,
      catalyst: step.snapshot?.selected?.catalystHeadline ?? null,
      catalystMeta: step.snapshot?.catalystMeta ?? null,
      catalystHeadlines: step.snapshot?.catalystHeadlines ?? null,
      catalystEmpty: step.snapshot?.catalystEmpty ?? null,
      newsMeta: step.snapshot?.newsMeta ?? null,
    })),
    recovered: result.recovered
      ? {
          counts: result.recovered.counts,
          catalystMeta: result.recovered.catalystMeta,
          catalystError: result.recovered.catalystError,
          errorText: result.recovered.errorText,
          statusPill: result.recovered.statusPill,
        }
      : null,
  }));
}
const failedChecks = (result.checks ?? []).filter((check) => !check.pass);
if (failedChecks.length > 0) {
  console.error(`[probe] FAILED checks: ${failedChecks.map((check) => check.name).join(", ")}`);
}
process.exit(result.error || failedChecks.length > 0 ? 1 : 0);
