"use client";
import CatalystHeadline from "@/components/catalyst-headline";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { fmtPct, fmtPrice, fmtTradeTime, percentSign, safeExternalUrl } from "@/components/format";
import {
  catalystQualityLabel,
  catalystQualityTone,
  incidentStatusLabel,
  incidentStatusTone,
  moveTypeLabel,
  QUOTE_UNAVAILABLE_LABEL,
} from "@/components/presentation";
import { EmptyState, InlineError } from "@/components/status";
import {
  fetchCatalystEvent,
  type CatalystEventDetailResponse,
} from "@/lib/api";
import {
  buildNewsLinks,
  sourceLabel,
  symbolsForNews,
} from "@/lib/news-links";
import { useMarketFeed } from "@/lib/use-market-feed";
import { useNewsTranslations } from "@/lib/use-news-translations";
import { workspaceCatalysts } from "@/lib/workspace-state";

const QUALITY_LABEL = {
  DIRECT_EVENT: "直接事件",
  SYMPATHY: "联动影响",
  MARKET_CONTEXT: "市场背景",
  TRADING_ACTIVITY: "交易活动",
  EXPLANATION_ARTICLE: "异动解释",
} as const;

import type { WorkspaceSelection } from "@/lib/workspace-state";

type DetailState = "loading" | "ok" | "notfound" | "error";

/**
 * 工作台右栏：ticker / NewsItem / CatalystEvent 三种真实模式。
 *
 * - 未选择：只提示“选择左侧股票或新闻查看详情”，不放占位事实；
 * - ticker：真实行情 + 仅可证明的催化/异动；新闻列表只在中栏展示，避免重复；
 * - NewsItem：标题/代码/来源/时间/可证明关联事件；`raw_text` 仅作为 provider 原文展示；
 * - CatalystEvent：真实 headline/summary/symbols/冻结影响快照/来源新闻；
 *   实时行情不混入（保持 M7 冻结快照口径）。
 */
export default function DetailPanel(props: {
  selectedSymbol: string | null;
  selection: WorkspaceSelection;
  onSelectCatalyst: (catalystEventId: string) => void;
  onClear: () => void;
}) {
  const feed = useMarketFeed();

  if (props.selection?.kind === "news") {
    return (
      <NewsDetail
        newsId={props.selection.id}
        onSelectCatalyst={props.onSelectCatalyst}
        onClear={props.onClear}
      />
    );
  }
  if (props.selection?.kind === "catalyst") {
    return <CatalystDetail catalystEventId={props.selection.id} onClear={props.onClear} />;
  }
  if (props.selectedSymbol) {
    return (
      <TickerDetail symbol={props.selectedSymbol} onSelectCatalyst={props.onSelectCatalyst} onClear={props.onClear} />
    );
  }

  return (
    <aside className="ws-pane ws-pane-detail" aria-label="详情">
      <header className="ws-pane-head">
        <h2 className="ws-pane-title">详情</h2>
      </header>
      <p className="ws-pane-empty">选择左侧股票或新闻查看详情</p>
      <p className="ws-pane-foot">
        当前已加载 {feed.newsItems.length} 条新闻 · {feed.catalystEvents.length} 个催化事件 ·{" "}
        {feed.activeIncidentCount} 个进行中异动
      </p>
    </aside>
  );
}

function TickerDetail(props: {
  symbol: string;
  onSelectCatalyst: (catalystEventId: string) => void;
  onClear: () => void;
}) {
  const feed = useMarketFeed();
  const row = feed.quoteRows.find(
    (item) => item.symbol.trim().toUpperCase() === props.symbol.trim().toUpperCase(),
  );
  const quote = row?.quote ?? null;
  // 与「为什么异动」同一口径：只有该 ticker 的 DIRECT / SYMPATHY 才算当前股票事件。
  const catalysts = workspaceCatalysts(feed.catalystEvents, props.symbol);
  const incidents = feed.incidents.filter(
    (item) =>
      item.symbol.trim().toUpperCase() === props.symbol.trim().toUpperCase() &&
      item.lifecycle_status === "ACTIVE",
  );

  return (
    <aside className="ws-pane ws-pane-detail" aria-label="股票详情">
      <header className="ws-pane-head">
        <h2 className="ws-pane-title">{props.symbol}</h2>
        <button type="button" className="text-btn" onClick={props.onClear}>
          清除选择
        </button>
      </header>

      <div className="ws-detail-price">
        <span className="ws-detail-last">{quote ? fmtPrice(quote.last_price) : QUOTE_UNAVAILABLE_LABEL}</span>
        <span className={`ws-detail-chg ${percentSign(row?.change_day_pct)}`}>
          {quote ? fmtPct(row?.change_day_pct) : "—"}
        </span>
      </div>
      <p className="hint">
        数据源行情时间 {quote?.source_time_utc ? fmtTradeTime(quote.source_time_utc) : "未知"}（
        {row?.available ? "最近返回值，非逐笔实时" : QUOTE_UNAVAILABLE_LABEL}）
      </p>

      <section className="ws-detail-block" aria-label="催化事件">
        <h3 className="ws-detail-subtitle">催化事件</h3>
        {catalysts.length === 0 ? (
          <p className="hint">当前没有与该代码关联的催化事件。</p>
        ) : (
          <ul className="ws-detail-list">
            {catalysts.map((event) => (
              <li key={event.id}>
                <button
                  type="button"
                  className="ws-detail-row"
                  onClick={() => props.onSelectCatalyst(event.id)}
                >
                  <span className={`badge badge-${catalystQualityTone(event.quality_type)}`}>
                    {event.symbol_relations?.[props.symbol] === "DIRECT" ? "直接事件" :
                      event.symbol_relations?.[props.symbol] === "SYMPATHY" ? "联动影响" :
                      QUALITY_LABEL[event.quality_type]}
                  </span>
                  <span className="ws-detail-row-title"><CatalystHeadline title={event.headline} /></span>
                  <time className="ws-detail-row-time" dateTime={event.published_at_utc}>
                    {fmtTradeTime(event.published_at_utc)}
                  </time>
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="ws-detail-block" aria-label="进行中的异动">
        <h3 className="ws-detail-subtitle">进行中的异动</h3>
        {incidents.length === 0 ? (
          <p className="hint">当前没有该代码的进行中异动。</p>
        ) : (
          <ul className="ws-detail-list">
            {incidents.map((incident) => (
              <li key={incident.id} className="ws-detail-row ws-detail-row-static">
                <span className={`ws-detail-chg ${percentSign(incident.latest_change_pct)}`}>
                  {fmtPct(incident.latest_change_pct)}
                </span>
                <span className="ws-detail-row-title">
                  {incident.trigger_types.map((t) => moveTypeLabel(t) ?? "价格异动").join(" · ")} ·{" "}
                  {incident.trigger_count} 次触发
                </span>
                <span className={`badge badge-${incidentStatusTone(incident.investigation_status)}`}>
                  {incidentStatusLabel(incident.investigation_status)}
                </span>
                <Link className="text-btn" href="/moves">
                  异动页 →
                </Link>
              </li>
            ))}
          </ul>
        )}
      </section>

      <p className="ws-pane-foot">相关新闻已在中栏按 {props.symbol} 过滤；点击任一标题查看详情。</p>
    </aside>
  );
}

function NewsDetail(props: {
  newsId: string;
  onSelectCatalyst: (catalystEventId: string) => void;
  onClear: () => void;
}) {
  const feed = useMarketFeed();
  const links = buildNewsLinks(feed.catalystEvents, feed.marketEvents);
  const item = feed.newsItems.find((news) => news.id === props.newsId) ?? null;
  const { translations } = useNewsTranslations(item ? [item.title] : []);

  if (!item) {
    return (
      <aside className="ws-pane ws-pane-detail" aria-label="新闻详情">
        <header className="ws-pane-head">
          <h2 className="ws-pane-title">新闻详情</h2>
          <button type="button" className="text-btn" onClick={props.onClear}>
            清除选择
          </button>
        </header>
        <p className="ws-pane-empty">该新闻不在当前已加载内容中（可能已被新数据替换）。</p>
      </aside>
    );
  }

  const url = safeExternalUrl(item.url);
  const symbols = symbolsForNews(item, links);
  const catalyst = links.catalystByNewsId.get(item.id) ?? null;
  const rawText = (item.raw_text ?? "").trim();
  const translatedTitle = translations[item.title] ?? null;

  return (
    <aside className="ws-pane ws-pane-detail" aria-label="新闻详情">
      <header className="ws-pane-head">
        <h2 className="ws-pane-title">新闻详情</h2>
        <button type="button" className="text-btn" onClick={props.onClear}>
          清除选择
        </button>
      </header>

      <h3 className="ws-detail-headline">{translatedTitle ?? item.title}</h3>
      {translatedTitle ? <p className="ws-detail-original-title">原题：{item.title}</p> : null}

      <dl className="ws-detail-kv">
        <div>
          <dt>代码</dt>
          <dd>{symbols.length > 0 ? symbols.join(" · ") : "—"}</dd>
        </div>
        <div>
          <dt>来源</dt>
          <dd>{sourceLabel(item.source)}</dd>
        </div>
        <div>
          <dt>发布时间</dt>
          <dd>{fmtTradeTime(item.published_at_utc)}</dd>
        </div>
      </dl>

      {url ? (
        <a className="text-btn" href={url} target="_blank" rel="noopener noreferrer">
          打开原文 ↗
        </a>
      ) : (
        <p className="hint">该条新闻没有提供原文链接。</p>
      )}

      {rawText ? (
        <section className="ws-detail-block" aria-label="来源文本">
          <h3 className="ws-detail-subtitle">原文摘要（来自数据源，未改写）</h3>
          <p className="ws-detail-raw">{rawText}</p>
        </section>
      ) : null}

      <section className="ws-detail-block" aria-label="关联催化事件">
        <h3 className="ws-detail-subtitle">关联催化事件</h3>
        {catalyst ? (
          <>
            <button
              type="button"
              className="ws-detail-row"
              onClick={() => props.onSelectCatalyst(catalyst.eventId)}
            >
              <span className="ws-detail-row-title"><CatalystHeadline title={catalyst.headline} /></span>
              <time className="ws-detail-row-time" dateTime={catalyst.publishedAtUtc}>
                {fmtTradeTime(catalyst.publishedAtUtc)}
              </time>
            </button>
            <Link className="text-btn" href={`/events/${encodeURIComponent(catalyst.eventId)}`}>
              在催化页打开 →
            </Link>
          </>
        ) : (
          <p className="hint">
            当前没有可验证关联的催化事件（只表示没有已验证的关系，不代表利好、利空或无影响）。
          </p>
        )}
      </section>
    </aside>
  );
}

function CatalystDetail(props: { catalystEventId: string; onClear: () => void }) {
  const [state, setState] = useState<DetailState>("loading");
  const [detail, setDetail] = useState<CatalystEventDetailResponse | null>(null);
  const [retryTick, setRetryTick] = useState(0);

  const load = useCallback(async () => {
    setState("loading");
    try {
      const data = await fetchCatalystEvent(props.catalystEventId);
      setDetail(data);
      setState("ok");
    } catch (err) {
      const notFound = err instanceof Error && /HTTP 404/.test(err.message);
      setState(notFound ? "notfound" : "error");
    }
  }, [props.catalystEventId]);

  useEffect(() => {
    const timer = setTimeout(() => {
      void load();
    }, 0);
    return () => clearTimeout(timer);
  }, [load, retryTick]);

  return (
    <aside className="ws-pane ws-pane-detail" aria-label="催化事件详情">
      <header className="ws-pane-head">
        <h2 className="ws-pane-title">催化事件</h2>
        <button type="button" className="text-btn" onClick={props.onClear}>
          清除选择
        </button>
      </header>

      {state === "loading" && !detail ? (
        <EmptyState text="加载中…" />
      ) : state === "notfound" ? (
        <p className="ws-pane-empty">未找到该催化事件。</p>
      ) : state === "error" || !detail ? (
        <InlineError text="无法加载催化事件详情" onRetry={() => setRetryTick((t) => t + 1)} />
      ) : (
        <>
          <div className="ws-detail-meta">
            <span className={`badge badge-${catalystQualityTone(detail.catalyst_event.quality_type)}`}>
              {catalystQualityLabel(detail.catalyst_event.quality_type)}
            </span>
            <time className="ws-news-time" dateTime={detail.catalyst_event.published_at_utc}>
              {fmtTradeTime(detail.catalyst_event.published_at_utc)}
            </time>
          </div>
          <h3 className="ws-detail-headline"><CatalystHeadline title={detail.catalyst_event.headline} /></h3>
          <p className="ws-detail-summary">{detail.catalyst_event.summary}</p>

          <section className="ws-detail-block" aria-label="受影响股票">
            <h3 className="ws-detail-subtitle">受影响股票（事件影响为关联时冻结快照）</h3>
            {detail.symbol_impacts.length === 0 ? (
              <p className="hint">暂无关联股票。</p>
            ) : (
              <ul className="ws-detail-list">
                {detail.symbol_impacts.map((impact) => (
                  <li key={impact.symbol} className="ws-detail-row ws-detail-row-static">
                    <span className="ws-detail-symbol">{impact.symbol}</span>
                    <span className="badge badge-neutral">
                      {detail.catalyst_event.symbol_relations?.[impact.symbol] === "DIRECT"
                        ? "直接"
                        : detail.catalyst_event.symbol_relations?.[impact.symbol] === "SYMPATHY"
                          ? "联动"
                          : "背景"}
                    </span>
                    <span className={`ws-detail-chg ${percentSign(impact.impact_change_pct)}`}>
                      {impact.impact_change_pct === null ? "—" : fmtPct(impact.impact_change_pct)}
                    </span>
                    <span className="ws-detail-row-time">
                      影响时间{" "}
                      {impact.impact_observed_at_utc
                        ? fmtTradeTime(impact.impact_observed_at_utc)
                        : "—"}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className="ws-detail-block" aria-label="关联异动">
            <h3 className="ws-detail-subtitle">关联异动</h3>
            {detail.incidents.length === 0 ? (
              <p className="hint">暂无关联异动。</p>
            ) : (
              <ul className="ws-detail-list">
                {detail.incidents.map((incident) => (
                  <li key={incident.id} className="ws-detail-row ws-detail-row-static">
                    <span className="ws-detail-symbol">{incident.symbol}</span>
                    <span className="ws-detail-row-title">
                      {incident.direction === "UP" ? "上涨" : "下跌"} · {incident.trigger_count} 次触发
                    </span>
                    <span className={`badge badge-${incidentStatusTone(incident.investigation_status)}`}>
                      {incidentStatusLabel(incident.investigation_status)}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className="ws-detail-block" aria-label="来源新闻">
            <h3 className="ws-detail-subtitle">来源新闻（{detail.news_items.length}）</h3>
            <ul className="ws-detail-list">
              {detail.news_items.map((item) => {
                const url = safeExternalUrl(item.url);
                return (
                  <li key={item.id} className="ws-detail-row ws-detail-row-static">
                    <span className="ws-detail-row-title">{item.title}</span>
                    <span className="ws-detail-row-time">
                      {sourceLabel(item.source)} · {fmtTradeTime(item.published_at_utc)}
                    </span>
                    {url ? (
                      <a
                        className="text-btn"
                        href={url}
                        target="_blank"
                        rel="noopener noreferrer"
                      >
                        原文 ↗
                      </a>
                    ) : null}
                  </li>
                );
              })}
            </ul>
          </section>

          <Link className="text-btn" href={`/events/${encodeURIComponent(props.catalystEventId)}`}>
            在催化页打开 →
          </Link>
        </>
      )}
    </aside>
  );
}
