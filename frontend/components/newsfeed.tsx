"use client";

import Link from "next/link";
import { useEffect, useMemo, useState } from "react";

import { fmtTradeTime, safeExternalUrl } from "@/components/format";
import { providerStateLabel } from "@/components/presentation";
import { InlineError } from "@/components/status";
import {
  buildNewsLinks,
  isWatchlistRelated,
  matchesQuery,
  sourceLabel,
  symbolsForNews,
  watchlistSymbols,
} from "@/lib/news-links";
import { useMarketFeed } from "@/lib/use-market-feed";
import { useNewsTranslations } from "@/lib/use-news-translations";
import { fetchTickerNews, type TickerNewsResponse } from "@/lib/api";

export type NewsTab = "focus" | "related" | "all" | "catalyst";

/**
 * 工作台中栏：真实 NewsItem 新闻流（`GET /api/news`）。
 *
 * 首要验收点：**CatalystEvent 不是新闻可见性的准入条件**。
 * - `全部`（默认）= API 返回的全部真实 NewsItem，保持后端 `published_at_utc DESC` 顺序；
 * - `有催化` = 仅 CatalystEvent.news_item_ids 可精确证明关联的条目；
 * - 无催化的新闻照常出现在 `全部`，只在这一点上被“标记/筛选”。
 *
 * 只做本地过滤（当前已加载内容）与真实字段展示，不猜 ticker、不猜来源、不猜时间。
 */
export default function Newsfeed(props: {
  selectedSymbol: string | null;
  selectedNewsId: string | null;
  tab: NewsTab;
  query: string;
  onSelectNews: (newsId: string) => void;
  onClearSymbol: () => void;
  onTabChange: (tab: NewsTab) => void;
  onQueryChange: (query: string) => void;
}) {
  const feed = useMarketFeed();
  const newsProvider = feed.newsProvider;
  const [tickerRequest, setTickerRequest] = useState<{
    key: string;
    data: TickerNewsResponse | null;
    error: boolean;
  }>({ key: "", data: null, error: false });
  const tickerView = props.tab === "related" || props.tab === "all" ? props.tab : "focus";
  const tickerKey = props.selectedSymbol ? `${props.selectedSymbol}:${tickerView}` : "";
  const tickerData = tickerRequest.key === tickerKey ? tickerRequest.data : null;
  const tickerError = tickerRequest.key === tickerKey && tickerRequest.error;
  const tickerLoading = Boolean(props.selectedSymbol) && tickerRequest.key !== tickerKey;

  useEffect(() => {
    if (!props.selectedSymbol) {
      return;
    }
    const controller = new AbortController();
    const requestKey = tickerKey;
    void fetchTickerNews(props.selectedSymbol, tickerView, controller.signal).then(
      (data) => {
        setTickerRequest({ key: requestKey, data, error: false });
      },
      () => {
        if (!controller.signal.aborted) {
          setTickerRequest({ key: requestKey, data: null, error: true });
        }
      },
    );
    return () => controller.abort();
  }, [props.selectedSymbol, tickerKey, tickerView]);

  const { links, watchlist, relatedCount } = useMemo(() => {
    const built = buildNewsLinks(feed.catalystEvents, feed.marketEvents);
    const symbols = watchlistSymbols(feed.quoteRows);
    return {
      links: built,
      watchlist: symbols,
      relatedCount: feed.newsItems.filter((item) =>
        isWatchlistRelated(item, built, symbols),
      ).length,
    };
  }, [feed.catalystEvents, feed.marketEvents, feed.newsItems, feed.quoteRows]);

  const visible = useMemo(() => {
    if (props.selectedSymbol) {
      return (tickerData?.news ?? []).filter((item) => matchesQuery(item, props.query));
    }
    const symbolFilter = props.selectedSymbol?.trim().toUpperCase() ?? null;
    return feed.newsItems.filter((item) => {
      if (props.tab === "catalyst" && !links.catalystByNewsId.has(item.id)) return false;
      if (symbolFilter && !symbolsForNews(item, links).includes(symbolFilter)) return false;
      return matchesQuery(item, props.query);
    });
  }, [feed.newsItems, links, props.query, props.selectedSymbol, props.tab, tickerData]);

  const catalystCount = useMemo(
    () => feed.newsItems.filter((item) => links.catalystByNewsId.has(item.id)).length,
    [feed.newsItems, links],
  );
  const { translations, status: translationStatus } = useNewsTranslations(
    visible.map((item) => item.title),
  );

  const degradedStates = [
    newsProvider?.search,
    newsProvider?.flash,
  ]
    .filter((status) => status && status.state !== "connected" && status.state !== "ok")
    .map((status) => status!);
  const degradedReason = degradedStates.find((status) => status.last_error)?.last_error ?? null;

  // M8.1：缺凭证必须明说（不得用 mock 内容代替真实新闻）
  const credentialMissing = (feed.providerOverview?.providers ?? []).some(
    (entry) => entry.selected && entry.status === "credentials_missing",
  );

  const emptyText = (() => {
    if (props.selectedSymbol && tickerLoading) return "正在按相关性整理新闻…";
    if (props.selectedSymbol && tickerError) return "重点新闻接口暂不可用。";
    if (!feed.loaded) return "加载中…";
    if (!feed.newsOk) return "新闻接口暂不可用，无法读取新闻。";
    if (feed.newsItems.length === 0) {
      return "当前没有可用新闻（数据库暂无新闻记录；不会用占位内容填充）。";
    }
    if (props.tab === "catalyst") return "当前没有关联催化事件的新闻。";
    if (props.selectedSymbol) {
      if (props.tab === "focus") return `${props.selectedSymbol} 当前没有重点新闻。`;
      if (props.tab === "related") return `${props.selectedSymbol} 当前没有关联或市场背景新闻。`;
      return `${props.selectedSymbol} 当前窗口没有原始关联新闻。`;
    }
    if (props.query.trim()) return "没有匹配当前关键字的已加载新闻。";
    return "当前没有可用新闻。";
  })();

  return (
    <section className="ws-pane ws-pane-news" aria-label="新闻流">
      <header className="ws-pane-head">
        <div className="ws-pane-head-main">
          <h2 className="ws-pane-title">
            {props.selectedSymbol ? `${props.selectedSymbol} 新闻` : "新闻流"}
          </h2>
          <span className="ws-pane-meta">
            {props.selectedSymbol && tickerData ? (
              <>24h：重点 {tickerData.direct_count} · 关联 {tickerData.related_count + tickerData.broad_count} · 原始 {tickerData.raw_count}</>
            ) : (
              <>已加载 {feed.newsItems.length} 条新闻 · 关联自选股 {relatedCount} 条 · 有催化 {catalystCount} 条</>
            )}
          </span>
        </div>
        {props.selectedSymbol ? (
          <button type="button" className="text-btn" onClick={props.onClearSymbol}>
            清除 {props.selectedSymbol} 过滤
          </button>
        ) : null}
      </header>

      <div className="ws-news-controls">
        <div className="filter-group" role="tablist" aria-label="新闻流筛选">
          {props.selectedSymbol ? (
            <>
              <button type="button" role="tab" aria-selected={props.tab === "focus"}
                className={props.tab === "focus" ? "filter-btn filter-btn-active" : "filter-btn"}
                onClick={() => props.onTabChange("focus")}>重点</button>
              <button type="button" role="tab" aria-selected={props.tab === "related"}
                className={props.tab === "related" ? "filter-btn filter-btn-active" : "filter-btn"}
                onClick={() => props.onTabChange("related")}>关联</button>
              <button type="button" role="tab" aria-selected={props.tab === "all"}
                className={props.tab === "all" ? "filter-btn filter-btn-active" : "filter-btn"}
                onClick={() => props.onTabChange("all")}>全部</button>
            </>
          ) : (
          <>
          <button
            type="button"
            role="tab"
            aria-selected={props.tab === "all"}
            className={props.tab === "all" ? "filter-btn filter-btn-active" : "filter-btn"}
            onClick={() => props.onTabChange("all")}
          >
            全部
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={props.tab === "catalyst"}
            className={props.tab === "catalyst" ? "filter-btn filter-btn-active" : "filter-btn"}
            onClick={() => props.onTabChange("catalyst")}
          >
            有催化
          </button>
          </>
          )}
        </div>
        <input
          type="search"
          className="ws-search"
          value={props.query}
          onChange={(event) => props.onQueryChange(event.target.value)}
          placeholder="过滤已加载的新闻标题…"
          aria-label="在当前已加载内容中过滤新闻标题"
        />
      </div>

      <p className="ws-news-note">
        原始新闻全部保留；“有催化”只按可验证关联标记；输入框只过滤当前已加载内容。
      </p>

      {translationStatus === "unconfigured" ? (
        <p className="hint" role="status">
          中文翻译尚未配置，当前保留英文原题。
        </p>
      ) : translationStatus === "degraded" ? (
        <p className="caution" role="status">
          中文翻译暂不可用，新闻流继续显示英文原题。
        </p>
      ) : null}

      {feed.providerOverview?.mode === "mock" ? (
        <p className="caution" role="status">
          开发 Mock 数据（非实时）：新闻与行情均为离线测试数据，不是真实市场数据。
        </p>
      ) : null}

      {credentialMissing ? (
        <p className="caution" role="status">
          未配置数据源凭证：云端新闻/行情 Provider 缺少 API key，因此当前没有新闻可显示，
          也不会用 Mock 数据代替。（<Link href="/system">系统状态</Link>）
        </p>
      ) : null}

      {feed.connection === "disconnected" ? (
        <InlineError text="后端不可用：新闻流显示受限数据" onRetry={feed.retry} />
      ) : null}

      {degradedStates.length > 0 ? (
        <p className="caution" role="status">
          数据覆盖受限：{degradedStates.map((status) => providerStateLabel(status.state)).join(" · ")}
          {degradedReason ? ` — ${degradedReason.slice(0, 160)}` : ""}（
          <Link href="/system">系统状态</Link>）
        </p>
      ) : null}

      {!feed.newsOk ? (
        <InlineError text="新闻接口 /api/news 暂不可用" onRetry={feed.retry} />
      ) : null}

      {visible.length === 0 ? (
        <div className="ws-pane-body">
          <p className="ws-pane-empty">{emptyText}</p>
        </div>
      ) : (
        <ul className="ws-news-list">
          {visible.map((item) => {
            const url = safeExternalUrl(item.url);
            const selected = props.selectedNewsId === item.id;
            const symbols = symbolsForNews(item, links);
            const catalyst = links.catalystByNewsId.get(item.id) ?? null;
            return (
              <li key={item.id} className={selected ? "ws-news-row ws-news-row-active" : "ws-news-row"}>
                <button
                  type="button"
                  className="ws-news-hit"
                  aria-pressed={selected}
                  onClick={() => props.onSelectNews(item.id)}
                >
                  <span className="ws-news-title">{translations[item.title] ?? item.title}</span>
                  {translations[item.title] ? (
                    <span className="ws-news-title-original">{item.title}</span>
                  ) : null}
                  <span className="ws-news-meta">
                    {symbols.map((symbol) => (
                      <span
                        key={symbol}
                        className={
                          watchlist.includes(symbol)
                            ? "ws-chip ws-chip-watch"
                            : "ws-chip"
                        }
                      >
                        {symbol}
                      </span>
                    ))}
                    <span className="ws-news-source">{sourceLabel(item.source)}</span>
                    <time
                      className="ws-news-time"
                      dateTime={item.published_at_utc}
                      title="数据源返回的发布时间"
                    >
                      {fmtTradeTime(item.published_at_utc)}
                    </time>
                    {catalyst ? (
                      <span className="badge badge-ok" title={`关联催化事件：${catalyst.headline}`}>
                        有催化
                      </span>
                    ) : null}
                  </span>
                </button>
                {url ? (
                  <a
                    className="ws-news-link"
                    href={url}
                    target="_blank"
                    rel="noopener noreferrer"
                    onClick={(event) => event.stopPropagation()}
                  >
                    原文 ↗
                  </a>
                ) : null}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
