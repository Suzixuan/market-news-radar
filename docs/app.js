const groups = [
  { id: "ai", label: "AI 核心", symbols: ["NVDA", "MU", "PANW", "CRWV"] },
  { id: "optical", label: "光通信", symbols: ["LITE", "COHR"] },
];

const quotes = [
  { symbol: "NVDA", price: 176.42, change: 1.84, news: 2, catalyst: true, move: false },
  { symbol: "MU", price: 206.15, change: -4.77, news: 1, catalyst: true, move: true },
  { symbol: "PANW", price: 352.4, change: 3.1, news: 1, catalyst: true, move: false },
  { symbol: "CRWV", price: 124.62, change: 2.46, news: 1, catalyst: false, move: true },
  { symbol: "LITE", price: 168.3, change: -0.26, news: 2, catalyst: true, move: false },
  { symbol: "COHR", price: 91.74, change: -2.18, news: 1, catalyst: true, move: true },
];

const news = [
  {
    id: "n1", symbols: ["NVDA", "MU"],
    title: "示例：芯片公司上调数据中心收入指引",
    original: "Demo: Chipmaker Raises Data Center Revenue Outlook",
    source: "Demo Wire", time: "11:14", catalyst: "c1",
    summary: "固定示例展示 AI 基础设施需求如何与多只自选股关联。它不代表真实新闻，也不会请求外部接口。",
  },
  {
    id: "n2", symbols: ["LITE", "COHR"],
    title: "示例：光通信板块因 AI 集群需求受到关注",
    original: "Demo: Optical Networking Names Gain Attention on AI Cluster Demand",
    source: "Demo Market", time: "10:49", catalyst: "c2",
    summary: "固定示例用于演示同一事件关联多只股票，以及事件时影响快照的展示方式。",
  },
  {
    id: "n3", symbols: ["PANW"],
    title: "示例：网络安全公司公布平台整合计划",
    original: "Demo: Cybersecurity Company Announces Platform Consolidation Plan",
    source: "Demo Business", time: "10:46", catalyst: "c3",
    summary: "固定示例用于演示公司直接催化及其证据说明。",
  },
  {
    id: "n4", symbols: ["CRWV", "NVDA"],
    title: "示例：云算力供应商扩大长期基础设施协议",
    original: "Demo: Cloud Compute Provider Expands Long-Term Infrastructure Agreement",
    source: "Demo Tech", time: "10:20", catalyst: null,
    summary: "该条目保留在新闻流中，但没有通过催化质量门，因此不会出现在催化列表。",
  },
  {
    id: "n5", symbols: ["MU"],
    title: "示例：存储价格预期出现调整",
    original: "Demo: Memory Pricing Expectations Are Revised",
    source: "Demo Desk", time: "09:38", catalyst: null,
    summary: "该示例说明普通相关新闻与可验证催化事件会分开呈现。",
  },
];

const catalysts = [
  {
    id: "c1", type: "行业关联", title: "AI 基础设施需求指引改善",
    symbols: ["NVDA", "MU"], time: "11:16", impacts: { NVDA: 1.84, MU: -4.77 },
    summary: "示例事件把同一需求信号映射到相关股票，但保留每只股票不同的事件时影响。",
    evidence: ["固定示例新闻 n1", "股票关系来自演示数据集"],
  },
  {
    id: "c2", type: "板块联动", title: "AI 集群带动光通信需求预期",
    symbols: ["LITE", "COHR"], time: "10:52", impacts: { LITE: -0.26, COHR: -2.18 },
    summary: "示例事件展示板块层面的关联，不把相关性写成已经证实的单一涨跌原因。",
    evidence: ["固定示例新闻 n2", "事件时影响为静态样例"],
  },
  {
    id: "c3", type: "直接事件", title: "网络安全平台整合计划",
    symbols: ["PANW"], time: "10:48", impacts: { PANW: 3.1 },
    summary: "示例事件展示公司直接新闻与单一股票的关系。",
    evidence: ["固定示例新闻 n3"],
  },
];

const state = { group: "ai", symbol: null, newsId: null, catalystId: null, tab: "all", query: "" };
const byId = (id) => document.getElementById(id);
const fmtPct = (value) => `${value >= 0 ? "+" : ""}${value.toFixed(2)}%`;
const escapeHtml = (value) => String(value)
  .replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");

function renderGroups() {
  byId("group-select").innerHTML = [
    `<option value="all">全部（${quotes.length}）</option>`,
    ...groups.map((group) => `<option value="${group.id}">${group.label}（${group.symbols.length}）</option>`),
  ].join("");
  byId("group-select").value = state.group;
}

function visibleQuotes() {
  if (state.group === "all") return quotes;
  const group = groups.find((item) => item.id === state.group);
  return quotes.filter((item) => group?.symbols.includes(item.symbol));
}

function renderWatchlist() {
  const rows = visibleQuotes();
  byId("quote-summary").textContent = `${rows.length}/${quotes.length} 只示例行情`;
  byId("watchlist").innerHTML = rows.map((item) => `
    <li><button class="watch-row ${state.symbol === item.symbol ? "active" : ""}" type="button" data-symbol="${item.symbol}">
      <span class="watch-top">
        <span class="symbol">${item.symbol}</span>
        <span class="price">$${item.price.toFixed(2)}</span>
        <span class="change ${item.change >= 0 ? "up" : "down"}">${fmtPct(item.change)}</span>
      </span>
      <span class="marks">
        ${item.news ? `<span class="mark">新闻 ${item.news}</span>` : ""}
        ${item.catalyst ? '<span class="mark catalyst">催化</span>' : ""}
        ${item.move ? '<span class="mark move">异动</span>' : ""}
      </span>
    </button></li>`).join("");
  document.querySelectorAll("[data-symbol]").forEach((button) => {
    button.addEventListener("click", () => {
      const symbol = button.dataset.symbol;
      state.symbol = state.symbol === symbol ? null : symbol;
      state.newsId = null;
      state.catalystId = null;
      render();
    });
  });
}

function filteredNews() {
  const needle = state.query.trim().toLowerCase();
  return news.filter((item) => {
    if (state.symbol && !item.symbols.includes(state.symbol)) return false;
    if (state.tab === "catalyst" && !item.catalyst) return false;
    if (!needle) return true;
    return `${item.title} ${item.original} ${item.symbols.join(" ")}`.toLowerCase().includes(needle);
  });
}

function renderNews() {
  const items = filteredNews();
  byId("news-title").textContent = state.symbol ? `${state.symbol} 新闻` : "新闻流";
  byId("news-summary").textContent = `显示 ${items.length} 条 · 固定示例`;
  const clear = byId("clear-symbol");
  clear.classList.toggle("hidden", !state.symbol);
  clear.textContent = state.symbol ? `清除 ${state.symbol}` : "";
  document.querySelectorAll("[data-tab]").forEach((button) => button.classList.toggle("active", button.dataset.tab === state.tab));
  byId("news-list").innerHTML = items.length ? items.map((item) => `
    <li><button class="news-row ${state.newsId === item.id ? "active" : ""}" type="button" data-news="${item.id}">
      <span class="news-title">${escapeHtml(item.title)}</span>
      <span class="news-original">${escapeHtml(item.original)}</span>
      <span class="meta">
        ${item.symbols.map((symbol) => `<span class="chip">${symbol}</span>`).join("")}
        <span>${item.source}</span><span>${item.time}</span>
        ${item.catalyst ? '<span class="badge">有催化</span>' : ""}
      </span>
    </button></li>`).join("") : '<li class="empty">当前筛选下没有示例新闻。</li>';
  document.querySelectorAll("[data-news]").forEach((button) => {
    button.addEventListener("click", () => {
      state.newsId = button.dataset.news;
      state.catalystId = null;
      render();
    });
  });
}

function visibleCatalysts() {
  return catalysts.filter((item) => !state.symbol || item.symbols.includes(state.symbol));
}

function renderCatalysts() {
  const items = visibleCatalysts();
  byId("catalyst-summary").textContent = state.symbol ? `${state.symbol} · ${items.length} 条示例` : `${items.length} 条示例`;
  byId("catalyst-list").innerHTML = items.length ? items.map((item) => `
    <li><button class="catalyst-row ${state.catalystId === item.id ? "active" : ""}" type="button" data-catalyst="${item.id}">
      <span class="catalyst-top"><span class="badge">${item.type}</span><span class="catalyst-time">${item.time}</span></span>
      <span class="catalyst-title">${escapeHtml(item.title)}</span>
      <span class="impacts">${item.symbols.map((symbol) =>
        `<span class="impact">${symbol} <span class="${item.impacts[symbol] >= 0 ? "up" : "down"}">${fmtPct(item.impacts[symbol])}</span></span>`
      ).join("")}</span>
    </button></li>`).join("") : '<li class="empty">该股票当前没有示例催化事件。</li>';
  document.querySelectorAll("[data-catalyst]").forEach((button) => {
    button.addEventListener("click", () => {
      state.catalystId = button.dataset.catalyst;
      state.newsId = null;
      render();
    });
  });
}

function renderDetail() {
  const root = byId("detail-content");
  const selectedNews = news.find((item) => item.id === state.newsId);
  const selectedCatalyst = catalysts.find((item) => item.id === state.catalystId);
  const selectedQuote = quotes.find((item) => item.symbol === state.symbol);
  if (selectedNews) {
    root.innerHTML = `
      <p class="detail-kicker">新闻详情 · 固定示例</p>
      <h3>${escapeHtml(selectedNews.title)}</h3>
      <p class="detail-original">${escapeHtml(selectedNews.original)}</p>
      <p class="detail-copy">${escapeHtml(selectedNews.summary)}</p>
      <div class="metric-grid">
        <div class="metric"><span>关联股票</span><strong>${selectedNews.symbols.join(" · ")}</strong></div>
        <div class="metric"><span>示例来源</span><strong>${selectedNews.source}</strong></div>
      </div>
      <div class="evidence"><h4>数据边界</h4><ul><li>该内容只用于界面演示。</li><li>没有请求真实新闻或行情接口。</li></ul></div>`;
    return;
  }
  if (selectedCatalyst) {
    root.innerHTML = `
      <p class="detail-kicker">${selectedCatalyst.type} · 固定示例</p>
      <h3>${escapeHtml(selectedCatalyst.title)}</h3>
      <p class="detail-copy">${escapeHtml(selectedCatalyst.summary)}</p>
      <div class="metric-grid">${selectedCatalyst.symbols.map((symbol) =>
        `<div class="metric"><span>${symbol} 事件时影响</span><strong class="${selectedCatalyst.impacts[symbol] >= 0 ? "up" : "down"}">${fmtPct(selectedCatalyst.impacts[symbol])}</strong></div>`
      ).join("")}</div>
      <div class="evidence"><h4>演示证据</h4><ul>${selectedCatalyst.evidence.map((item) => `<li>${escapeHtml(item)}</li>`).join("")}</ul></div>`;
    return;
  }
  if (selectedQuote) {
    const related = news.filter((item) => item.symbols.includes(selectedQuote.symbol)).length;
    root.innerHTML = `
      <p class="detail-kicker">股票上下文 · 固定示例</p><h3>${selectedQuote.symbol}</h3>
      <p class="detail-copy">选择中栏新闻或催化事件，可在这里查看关联说明；再次点击股票可清除筛选。</p>
      <div class="metric-grid">
        <div class="metric"><span>示例价格</span><strong>$${selectedQuote.price.toFixed(2)}</strong></div>
        <div class="metric"><span>示例涨跌</span><strong class="${selectedQuote.change >= 0 ? "up" : "down"}">${fmtPct(selectedQuote.change)}</strong></div>
        <div class="metric"><span>相关新闻</span><strong>${related} 条</strong></div>
        <div class="metric"><span>运行模式</span><strong>静态演示</strong></div>
      </div>`;
    return;
  }
  root.innerHTML = '<div class="detail-empty"><p>从左侧选择股票，或从中间选择新闻与催化事件。<br />所有数字与内容均为固定示例。</p></div>';
}

function render() {
  renderWatchlist();
  renderNews();
  renderCatalysts();
  renderDetail();
}

byId("group-select").addEventListener("change", (event) => { state.group = event.target.value; renderWatchlist(); });
byId("news-search").addEventListener("input", (event) => { state.query = event.target.value; renderNews(); });
byId("clear-symbol").addEventListener("click", () => {
  state.symbol = null; state.newsId = null; state.catalystId = null; render();
});
document.querySelectorAll("[data-tab]").forEach((button) => {
  button.addEventListener("click", () => { state.tab = button.dataset.tab; renderNews(); });
});
document.querySelectorAll("[data-focus]").forEach((button) => {
  button.addEventListener("click", () => byId(button.dataset.focus)?.scrollIntoView({ behavior: "smooth" }));
});
renderGroups();
render();
