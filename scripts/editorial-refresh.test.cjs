const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const html = fs.readFileSync('frontend/preview/editorial.html', 'utf8');
const script = html.match(/<script>([\s\S]*)<\/script>/)?.[1];
assert.ok(script, 'inline preview script exists');
new vm.Script(script.replace('/*__DATA__*/null', 'null'));

function payload(revision, headline = revision, mode = 'dynamic_repository') {
  return {
    as_of: revision,
    editorial_revision: revision,
    refresh: { mode, editorial_revision: revision, checked_at: '2026-09-24T10:00:00Z', last_successful_sync: null },
    initial_limit: 6,
    symbols: ['NVDA'], groups: { ai: ['NVDA'] }, group_labels: { ai: 'AI' },
    counts: { raw: 1, article_groups: 1, stories: 1, selected: 1 },
    coverage_note: 'fixture', truncated: false,
    translation: { status: 'ok', texts: {} },
    articles: { a1: { id: 'a1', title: headline, url: 'https://example.com/a1', provider: 'fixture', source: 'fixture', published_at_utc: revision, raw_text: 'fixture', related_symbols: ['NVDA'] } },
    stories: [{ story_id: 's1', kind: 'news', priority: 'normal', published_at: revision,
      relations: [{ symbol: 'NVDA', type: 'DIRECT', evidence: { news_id: 'a1', field: 'title', quote: headline } }],
      headline, what_happened: headline, representative_article_id: 'a1', article_groups: [{ id: 'g1', copy_count: 1, reason: 'fixture', article_ids: ['a1'] }],
      article_ids: ['a1'], claims: [], recommendation_reason: 'fixture', event_basis: 'fixture', derived_key: 'other' }],
    excluded: [],
  };
}

function makePage(initial) {
  class Element {
    constructor(tag) { this.tagName = tag; this.children = []; this.dataset = {}; this.value = ''; this.textContent = ''; this.hidden = false; this.disabled = false; this.open = false; }
    append(...nodes) { this.children.push(...nodes); }
    replaceChildren(...nodes) { this.children = nodes; }
    get firstChild() { return this.children[0] || null; }
  }
  const ids = ['main', 'status', 'mode-note', 'refresh-status', 'check-updates', 'apply-update', 'translation-status', 'ticker', 'group', 'clear', 'count', 'samples', 'stories', 'more', 'raw'];
  const elements = Object.fromEntries(ids.map(id => [id, new Element(id === 'ticker' || id === 'group' ? 'select' : 'div')]));
  const staticDetails = ['samples', 'raw-section'].map(key => { const d = new Element('details'); d.dataset.stateKey = key; return d; });
  const listeners = { document: {}, window: {} }, intervals = new Map(), timeouts = new Map();
  let nextTimer = 1;
  let fetchImpl = async () => ({ ok: true, json: async () => initial });
  let fetchCount = 0;
  const walk = (node, out) => { out.push(node); for (const child of node.children) walk(child, out); };
  const document = {
    hidden: false,
    createElement: tag => new Element(tag),
    getElementById: id => elements[id],
    addEventListener: (name, fn) => { listeners.document[name] = fn; },
    querySelectorAll: selector => { const all = [...staticDetails]; for (const node of Object.values(elements)) walk(node, all); return selector === 'details[data-state-key]' ? all.filter(n => n.tagName === 'details' && n.dataset.stateKey) : []; },
  };
  const window = {
    scrollY: 240, addEventListener: (name, fn) => { listeners.window[name] = fn; },
    requestAnimationFrame: fn => fn(), scrollTo: (x, y) => { window.scrollY = y; },
  };
  const context = vm.createContext({
    document, window, URL, AbortController,
    fetch: (...args) => { fetchCount++; return fetchImpl(...args); },
    setInterval: (fn, ms) => { const id = nextTimer++; intervals.set(id, { fn, ms }); return id; },
    clearInterval: id => intervals.delete(id),
    setTimeout: (fn, ms) => { const id = nextTimer++; timeouts.set(id, { fn, ms }); return id; },
    clearTimeout: id => timeouts.delete(id),
    Date, Math, Object, Error, Promise,
  });
  vm.runInContext(script.replace('/*__DATA__*/null', JSON.stringify(initial)), context);
  const textOf = node => node.textContent + node.children.map(textOf).join(' ');
  return {
    elements, intervals, timeouts, listeners, document, window,
    setFetch(fn) { fetchImpl = fn; }, get fetchCount() { return fetchCount; },
    textOf, click: async id => { const result = elements[id].onclick?.(); if (result?.then) await result; },
    triggerInterval() { [...intervals.values()][0]?.fn(); },
  };
}

async function main() {
  const page = makePage(payload('r1', 'headline r1'));
  assert.equal([...page.intervals.values()][0].ms, 60000, 'polling interval is 60 seconds');
  const originalCard = page.elements.stories.children[0];
  page.setFetch(async () => ({ ok: true, json: async () => payload('r1', 'ignored same-revision data') }));
  await page.click('check-updates');
  assert.equal(page.elements.stories.children[0], originalCard, 'same revision updates status without rerendering content');
  assert.equal(page.elements['apply-update'].hidden, true, 'same revision does not show an update prompt');

  page.setFetch(async () => ({ ok: true, json: async () => payload('r2', 'headline r2') }));
  await page.click('check-updates');
  assert.equal(page.elements['apply-update'].hidden, false, 'changed revision waits for user application');
  assert.match(page.textOf(page.elements.stories), /headline r1/, 'pending payload leaves visible content intact');
  page.setFetch(async () => ({ ok: true, json: async () => payload('r3', 'headline r3') }));
  await page.click('check-updates');
  page.elements.ticker.value = 'NVDA';
  page.elements.group.value = 'ai';
  page.document.querySelectorAll('details[data-state-key]').forEach(d => { d.open = true; });
  await page.click('apply-update');
  assert.equal(page.elements.ticker.value, 'NVDA', 'apply retains ticker');
  assert.equal(page.elements.group.value, 'ai', 'apply retains group');
  assert.equal(page.window.scrollY, 240, 'apply retains scroll position');
  assert.ok(page.document.querySelectorAll('details[data-state-key]').every(d => d.open), 'apply retains expanded evidence');
  assert.match(page.textOf(page.elements.stories), /headline r3/, 'latest pending revision replaces the whole rendered payload');
  assert.doesNotMatch(page.textOf(page.elements.stories), /headline r2/, 'older pending revision is discarded');

  page.setFetch(async () => ({ ok: true, json: async () => payload('r4', 'headline r4') }));
  await page.click('check-updates');
  page.setFetch(async () => ({ ok: true, json: async () => payload('r3', 'ignored revert body') }));
  await page.click('check-updates');
  assert.equal(page.elements['apply-update'].hidden, true, 'return to current revision clears stale pending update');

  page.setFetch(async () => { throw new Error('offline'); });
  await page.click('check-updates');
  assert.match(page.textOf(page.elements.stories), /headline r3/, 'failed check retains the current content');
  assert.match(page.elements['refresh-status'].textContent, /检查失败/);
  assert.match(page.elements['refresh-status'].textContent, /上游上次成功同步：未知/);

  const beforeReentry = page.fetchCount;
  let resolveFetch;
  page.setFetch(() => new Promise(resolve => { resolveFetch = resolve; }));
  const first = page.elements['check-updates'].onclick();
  const second = page.elements['check-updates'].onclick();
  assert.equal(page.fetchCount, beforeReentry + 1, 'only one in-flight request is allowed');
  assert.equal(page.elements['check-updates'].disabled, true, 'button reflects in-flight request');
  resolveFetch({ ok: true, json: async () => payload('r3') });
  await Promise.all([first, second]);
  assert.equal(page.elements['check-updates'].disabled, false, 'button is restored after the request');

  const beforeHidden = page.fetchCount;
  page.document.hidden = true;
  page.triggerInterval();
  assert.equal(page.fetchCount, beforeHidden, 'hidden page stops interval checks');
  page.document.hidden = false;
  page.setFetch(async () => ({ ok: true, json: async () => payload('r3') }));
  await page.listeners.document.visibilitychange();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(page.fetchCount, beforeHidden + 1, 'visible transition checks immediately and restarts polling');
  const beforeOnline = page.fetchCount;
  await page.listeners.window.online();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(page.fetchCount, beforeOnline + 1, 'online transition checks immediately');

  const frozen = makePage(payload('frozen', 'frozen headline', 'frozen_snapshot'));
  assert.equal(frozen.intervals.size, 0, 'frozen payload does not start polling');
  assert.equal(frozen.elements['check-updates'].hidden, true, 'frozen payload hides manual refresh');
  const beforeFrozen = frozen.fetchCount;
  await frozen.listeners.window.online();
  assert.equal(frozen.fetchCount, beforeFrozen, 'frozen payload does not request updates');

  const timeoutPage = makePage(payload('timeout-base'));
  let requestSignal;
  timeoutPage.setFetch((_url, options) => { requestSignal = options.signal; return new Promise(() => {}); });
  const request = timeoutPage.elements['check-updates'].onclick();
  const timeout = [...timeoutPage.timeouts.values()].find(timer => timer.ms === 8000);
  assert.ok(timeout, 'request installs a bounded timeout');
  timeout.fn();
  await request;
  assert.equal(requestSignal.aborted, true, 'timeout aborts the fetch');
  assert.equal(timeoutPage.elements['check-updates'].disabled, false, 'timeout restores the check button');
  assert.match(timeoutPage.elements['refresh-status'].textContent, /检查失败/);
  console.log('editorial-refresh.test.cjs: PASS (frozen, interval, visibility, online, no reentry, same revision, pending apply/overwrite/revert, offline retention)');
}

main().catch(error => { console.error(error); process.exitCode = 1; });
