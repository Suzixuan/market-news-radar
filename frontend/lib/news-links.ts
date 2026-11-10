/**
 * M8 纯函数：可证明关系的推导（不猜、不推断）。
 *
 * 只使用现有 API 的真实字段：
 * - `NewsItem.related_symbols`：provider 返回的关联代码（**可为空数组**）；
 * - `CatalystEvent.news_item_ids` / `symbols`：NewsItem ↔ CatalystEvent 的精确集合关系；
 * - `MarketEvent.evidence[].news_id` + `MarketEvent.symbol`：该次调查把新闻作为证据引用，
 *   因此可证明该新闻与 `symbol` 相关（不展示旧 MarketEvent 语义）。
 *
 * “可证明与自选股相关” = 以上三者之一命中，绝不使用标题/关键词猜测。
 */

import type {
  CatalystEventData,
  MarketEventData,
  NewsItemData,
  QuoteRow,
} from "@/lib/api";

export interface CatalystLink {
  eventId: string;
  headline: string;
  symbols: string[];
  publishedAtUtc: string;
}

export interface NewsLinks {
  /** news.id → 可证明关联的 CatalystEvent（用于“有催化”标记/筛选）。 */
  catalystByNewsId: Map<string, CatalystLink>;
  /** news.id → 可证明关联的 symbol 集合（related_symbols ∪ 催化 ∪ evidence）。 */
  symbolsByNewsId: Map<string, Set<string>>;
}

export function buildNewsLinks(
  catalystEvents: CatalystEventData[],
  marketEvents: MarketEventData[],
): NewsLinks {
  const catalystByNewsId = new Map<string, CatalystLink>();
  const symbolsByNewsId = new Map<string, Set<string>>();

  const addSymbol = (newsId: string, symbol: string) => {
    const upper = symbol.trim().toUpperCase();
    if (!upper) return;
    const bucket = symbolsByNewsId.get(newsId) ?? new Set<string>();
    bucket.add(upper);
    symbolsByNewsId.set(newsId, bucket);
  };

  for (const event of catalystEvents) {
    const link: CatalystLink = {
      eventId: event.id,
      headline: event.headline,
      symbols: event.symbols.map((s) => s.trim().toUpperCase()).filter(Boolean),
      publishedAtUtc: event.published_at_utc,
    };
    for (const newsId of event.news_item_ids ?? []) {
      if (!catalystByNewsId.has(newsId)) catalystByNewsId.set(newsId, link);
      for (const symbol of link.symbols) addSymbol(newsId, symbol);
    }
  }

  for (const event of marketEvents) {
    for (const ref of event.evidence ?? []) {
      if (ref.news_id) addSymbol(ref.news_id, event.symbol);
    }
  }

  return { catalystByNewsId, symbolsByNewsId };
}

/** 当前自选股代码（来自 `/api/quotes` 顺序，真实 API 返回的顺序即配置顺序）。 */
export function watchlistSymbols(quoteRows: QuoteRow[]): string[] {
  return quoteRows.map((row) => row.symbol.trim().toUpperCase()).filter(Boolean);
}

/** 某条新闻可证明关联的 symbol（provider 字段 + 催化事件 + 调查证据，去重、保持稳定顺序）。 */
export function symbolsForNews(item: NewsItemData, links: NewsLinks): string[] {
  const result: string[] = [];
  const push = (symbol: string | null | undefined) => {
    const upper = (symbol ?? "").trim().toUpperCase();
    if (upper && !result.includes(upper)) result.push(upper);
  };
  for (const symbol of item.related_symbols ?? []) push(symbol);
  for (const symbol of links.symbolsByNewsId.get(item.id) ?? []) push(symbol);
  return result;
}

export function isWatchlistRelated(
  item: NewsItemData,
  links: NewsLinks,
  watchlist: string[],
): boolean {
  if (watchlist.length === 0) return false;
  const set = new Set(watchlist);
  return symbolsForNews(item, links).some((symbol) => set.has(symbol));
}

/** 本地过滤：只匹配当前已加载的标题（大小写不敏感），不触发任何网络搜索。 */
export function matchesQuery(item: NewsItemData, query: string): boolean {
  const needle = query.trim().toLowerCase();
  if (!needle) return true;
  return item.title.toLowerCase().includes(needle);
}

/** 来源展示：后端在缺失来源时写入内部占位 `unknown`，不得当作真实媒体名显示。 */
export function sourceLabel(source: string | null | undefined): string {
  const text = (source ?? "").trim();
  if (!text || text.toLowerCase() === "unknown") return "未知来源";
  return text;
}

/** 该 symbol 的可证明 CatalystEvent（`symbols` 精确包含）。 */
export function catalystsForSymbol(
  catalystEvents: CatalystEventData[],
  symbol: string,
): CatalystEventData[] {
  const upper = symbol.trim().toUpperCase();
  if (!upper) return [];
  return catalystEvents.filter((event) =>
    (event.symbols ?? []).some((s) => s.trim().toUpperCase() === upper),
  );
}
