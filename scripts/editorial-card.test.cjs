const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const templatePath = process.argv[2] || '.run/editorial-card-cleanup/staging/after.html';
const html = fs.readFileSync(templatePath, 'utf8');
const script = html.match(/<script>([\s\S]*)<\/script>/)?.[1];
assert.ok(script, 'staging card script exists');
new vm.Script(script.replace('/*__DATA__*/null', 'null'));

function payload(overrides = {}) {
  const articles = {
    a1: { id: 'a1', title: 'English Original Oracle data center report', url: 'https://example.com/a1', provider: 'finnhub', source: 'Reuters', published_at_utc: '2026-09-24T15:30:00Z', raw_text: 'The company announced a new project. A second sentence stays in the full detail.', related_symbols: ['ORCL'] },
    a2: { id: 'a2', title: 'Syndicated copy', url: 'javascript:alert(1)', provider: 'alpaca', source: 'Unknown wire', published_at_utc: '2026-09-24T15:31:00Z', raw_text: 'Second related report summary.', related_symbols: ['ORCL'] },
    a3: { id: 'a3', title: 'Another copy in same deduplicated group', url: 'https://example.com/a3', provider: 'fixture', source: 'Fixture', published_at_utc: '2026-09-24T15:32:00Z', raw_text: 'Duplicate copy.', related_symbols: ['ORCL'] },
  };
  const story = {
    story_id: 'story-1', kind: '公司报道', priority: 'urgent-internal', headline: 'English translated headline', what_happened: 'The company announced a new project. A second sentence should remain in details.', why_read: null,
    published_at: '2026-09-24T15:30:00Z', relations: [{ symbol: 'ORCL', type: 'DIRECT', evidence: { news_id: 'a1', field: 'title', quote: 'oracle quote evidence' } }],
    representative_article_id: 'a1', article_groups: [{ id: 'group-1', copy_count: 3, independent_confirmation_count: 1, reason: 'same syndicated item', article_ids: ['a1', 'a2', 'a3'] }],
    article_ids: ['a1', 'a2', 'a3'], claims: [{ news_id: 'a1', field: 'raw_text', quote: 'claim evidence preserved' }], recommendation_reason: 'dedupe before selection', event_basis: 'no causal inference', derived_key: 'other',
  };
  const base = {
    as_of: '2026-09-24T16:00:00Z', editorial_revision: 'fixture-r1', refresh: { mode: 'frozen_snapshot', initial_limit: 6 }, initial_limit: 6,
    symbols: ['ORCL'], groups: { tech: ['ORCL'] }, counts: { raw: 3, article_groups: 1, stories: 1, selected: 1 }, coverage_note: '', truncated: false,
    translation: { status: 'ok', texts: { [story.headline]: '甲公司发布数据中心计划', [articles.a1.title]: '甲公司数据中心报道', [story.what_happened]: '甲公司宣布一个新项目。第二句话留在详情中。' } },
    articles, stories: [story], excluded: [{ reason: 'internal diagnostic exclusion reason', article_ids: ['a2'] }],
  };
  return Object.assign(base, overrides);
}

function makePage(initial) {
  class Element {
    constructor(tag) { this.tagName = tag; this.children = []; this.dataset = {}; this.value = ''; this.textContent = ''; this.hidden = false; this.disabled = false; this.open = false; this.href = ''; this.rel = ''; this.target = ''; }
    append(...nodes) { this.children.push(...nodes); }
    replaceChildren(...nodes) { this.children = nodes; }
    get firstChild() { return this.children[0] || null; }
  }
  const ids = ['main','status','mode-note','refresh-status','check-updates','apply-update','translation-status','ticker','group','clear','count','samples','stories','more','raw'];
  const elements = Object.fromEntries(ids.map(id => [id, new Element(id === 'ticker' || id === 'group' ? 'select' : 'div')]));
  const listeners = { document: {}, window: {} };
  const walk = (node, out) => { out.push(node); for (const child of node.children) walk(child, out); };
  const document = { hidden: false, createElement: tag => new Element(tag), getElementById: id => elements[id], addEventListener: (name, fn) => { listeners.document[name] = fn; }, querySelectorAll: selector => { const all=[]; for(const node of Object.values(elements))walk(node,all); return selector==='details[data-state-key]'?all.filter(n=>n.tagName==='details'&&n.dataset.stateKey):[]; } };
  const window = { scrollY: 0, addEventListener: (name, fn) => { listeners.window[name] = fn; }, requestAnimationFrame: fn => fn(), scrollTo: () => {} };
  const context = vm.createContext({ document, window, URL, AbortController, fetch: async()=>({ok:true,json:async()=>initial}), setInterval:()=>1, clearInterval:()=>{}, setTimeout, clearTimeout, Date, Math, Object, Error, Promise, console });
  vm.runInContext(script.replace('/*__DATA__*/null', JSON.stringify(initial)), context);
  const find = (root, predicate) => { if(predicate(root))return root; for(const child of root.children){const hit=find(child,predicate);if(hit)return hit} return null };
  const visibleText = node => { if(node.tagName==='details'&&!node.open){const summary=node.children.find(c=>c.tagName==='summary');return summary?visibleText(summary):''} return (node.textContent||'')+' '+node.children.map(visibleText).join(' '); };
  const allText = node => (node.textContent||'')+' '+node.children.map(allText).join(' ');
  return { elements, find, visibleText, allText, document, listeners };
}

function caseWith(changes) { const p = payload(); Object.assign(p.stories[0], changes); return makePage(p); }

const page = makePage(payload());
const card = page.elements.stories.children[0];
const defaultText = page.visibleText(card);
assert.match(defaultText, /ORCL/);
assert.doesNotMatch(defaultText, /文章直接讨论|文中关联|内容主体/, 'relationship explanations stay in details');
const tags = []; const collectTags = n => { if(n.className === 'tag') tags.push(n); n.children.forEach(collectTags); }; collectTags(card);
assert.equal(tags.length, 1, 'only one type label on each card');
assert.match(defaultText, /公司事件/);
assert.match(defaultText, /发布时间/);
assert.match(defaultText, /甲公司发布数据中心计划/);
assert.match(defaultText, /甲公司宣布一个新项目/);
assert.match(defaultText, /阅读原文/);
assert.match(defaultText, /1 篇相关报道/, 'count is the number of existing deduplicated article groups, not source copies');
assert.match(defaultText, /Reuters/, 'default card includes its source name');
assert.doesNotMatch(defaultText, /English Original|原标题|priority|urgent-internal|DIRECT|Provider|News ID|news_id|数据中心英文/);
assert.doesNotMatch(defaultText, /dedupe before selection|claim evidence|原始候选 union|second sentence stays/);

const cardDetail = page.find(card, n => n.tagName === 'details' && n.dataset.stateKey === 'detail:story:story-1');
assert.ok(cardDetail, 'story detail has a stable scope-specific state key');
cardDetail.open = true;
const reportDetails = [];
const gatherReports = n => { if(n.tagName==='div'&&n.dataset.stateKey.startsWith('report:story:'))reportDetails.push(n); n.children.forEach(gatherReports); };
gatherReports(cardDetail);
assert.equal(reportDetails.length, 3, 'each article in the existing group is available in first-level detail');
const storyDiag = page.find(cardDetail, n => n.tagName==='details'&&n.dataset.stateKey==='diagnostics:story:story-1');
assert.ok(storyDiag);
storyDiag.open = true;
const fullText = page.allText(cardDetail);
for(const expected of ['English Original Oracle data center report','A second sentence stays in the full detail.','Reuters','作者：未知','DIRECT','oracle quote evidence','claim evidence preserved','finnhub','a1','ORCL','same syndicated item','dedupe before selection','no causal inference']) assert.ok(fullText.includes(expected), `expanded layers retain ${expected}`);
const unsafe = page.find(cardDetail, n => n.tagName==='span'&&String(n.textContent).includes('无有效原文链接'));
assert.ok(unsafe, 'javascript URL is rendered as a safe text fallback');
const safe = page.find(cardDetail, n => n.tagName==='a'&&n.href==='https://example.com/a1');
assert.ok(safe); assert.equal(safe.target,'_blank'); assert.equal(safe.rel,'noopener noreferrer');
const hiddenReason = page.visibleText(page.elements.raw);
assert.doesNotMatch(hiddenReason,/internal diagnostic exclusion reason/,'raw technical exclusion reason is collapsed');
const rawDiag = page.find(page.elements.raw,n=>n.tagName==='details'&&n.dataset.stateKey==='diagnostics:raw:a2');
assert.ok(rawDiag); rawDiag.open=true;
assert.match(page.allText(rawDiag),/internal diagnostic exclusion reason/);

for (const [kind, expected] of [['公司报道','公司事件'],['公司新闻','公司事件'],['公司事件','公司事件'],['媒体解读','媒体解读'],['行业影响','行业影响'],['机构动向','机构动向'],['监管政策','监管/政策'],['监管/政策','监管/政策'],['待核实','待核实'],['unrecognized-new-kind','待核实']]) {
  const mapped = caseWith({ kind });
  assert.match(mapped.visibleText(mapped.elements.stories.children[0]), new RegExp(expected));
}

for (const [why, shouldShow] of [
  ['A new contract changes the timeline for this company.',true],
  ['值得关注',false],
  ['The company announced a new project. A second sentence should remain in details.',false],
  ['English translated headline',false],
  ['公司宣布新项目',false],
  ['该事件可能影响公司，值得关注',false],
]) {
  const candidate=caseWith({why_read:why});
  const text=candidate.visibleText(candidate.elements.stories.children[0]);
  assert.equal(text.includes(why),shouldShow,`why_read visibility for ${why}`);
}

const noTranslation=payload(); noTranslation.translation={status:'unconfigured',texts:{}};
const fallback=makePage(noTranslation);
assert.match(fallback.visibleText(fallback.elements.stories.children[0]),/English translated headline/);
assert.doesNotMatch(fallback.visibleText(fallback.elements.stories.children[0]),/原标题/);

console.log('editorial-card.test.cjs: PASS (default hierarchy, type mapping, why_read suppression, deduplicated counts, two detail layers, scope keys, safe links, raw diagnostics)');

module.exports = { payload, makePage };
