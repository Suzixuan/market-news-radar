"use client";
import CatalystHeadline from "@/components/catalyst-headline";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { EmptyState, InlineError } from "@/components/status";
import { fmtPct, fmtPrice, fmtTradeTime, percentSign, safeExternalUrl } from "@/components/format";
import {
  catalystQualityLabel,
  catalystQualityTone,
  incidentStatusLabel,
  incidentStatusTone,
} from "@/components/presentation";
import {
  fetchCatalystEvent,
  type CatalystEventDetailResponse,
  type QuoteRow,
} from "@/lib/api";
import { useMarketFeed } from "@/lib/use-market-feed";

type LoadState = "loading" | "ok" | "notfound" | "error";

/** `/events/{id}`：一条现实事件的完整证据视图（关联新闻 + 受影响股票 + 关联 Incident）。 */
export default function CatalystEventDetailPage(props: { id: string }) {
  const feed = useMarketFeed();
  const quoteBySymbol = new Map<string, QuoteRow>(
    feed.quoteRows.map((row: QuoteRow) => [row.symbol, row]),
  );
  const [state, setState] = useState<LoadState>("loading");
  const [detail, setDetail] = useState<CatalystEventDetailResponse | null>(null);
  const [retryTick, setRetryTick] = useState(0);

  const load = useCallback(async () => {
    setState("loading");
    try {
      const data = await fetchCatalystEvent(props.id);
      setDetail(data);
      setState("ok");
    } catch (err) {
      const notFound = err instanceof Error && /HTTP 404/.test(err.message);
      setState(notFound ? "notfound" : "error");
    }
  }, [props.id]);

  useEffect(() => {
    const timer = setTimeout(() => {
      void load();
    }, 0);
    return () => clearTimeout(timer);
  }, [load, retryTick]);

  if (state === "loading" && !detail) return <EmptyState text="加载中…" />;
  if (state === "notfound") {
    return (
      <div className="page-stack">
        <EmptyState text="未找到该催化事件" />
        <Link className="text-btn" href="/events">
          ← 返回催化事件
        </Link>
      </div>
    );
  }
  if (state === "error" || !detail) {
    return (
      <div className="page-stack">
        <InlineError text="无法加载催化事件详情" onRetry={() => setRetryTick((t) => t + 1)} />
        <Link className="text-btn" href="/events">
          ← 返回催化事件
        </Link>
      </div>
    );
  }

  const event = detail.catalyst_event;

  return (
    <div className="page-stack">
      <header className="page-head">
        <Link className="text-btn" href="/events">
          ← 催化事件
        </Link>
        <div className="detail-head">
          <span className={`badge badge-${catalystQualityTone(event.quality_type)}`}>
            {catalystQualityLabel(event.quality_type)}
          </span>
          <time className="cc-time" dateTime={event.published_at_utc}>
            {fmtTradeTime(event.published_at_utc)}
          </time>
        </div>
        <h1 className="detail-title"><CatalystHeadline title={event.headline} /></h1>
        <p className="body">{event.summary}</p>
      </header>

      <section className="panel panel-flat" aria-label="受影响股票">
        <h2 className="panel-title">受影响股票</h2>
        {detail.symbol_impacts.length === 0 ? (
          <p className="hint">暂无关联股票。</p>
        ) : (
          <>
            <div className="impact-head" aria-hidden="true">
              <span>代码</span>
              <span>事件影响（关联时冻结）</span>
              <span>影响时间</span>
              <span>现价</span>
              <span>当前涨跌</span>
            </div>
            <ul className="impact-list">
              {detail.symbol_impacts.map((impact) => {
                const row = quoteBySymbol.get(impact.symbol);
                const liveChange = row?.change_day_pct ?? null;
                return (
                  <li key={impact.symbol} className="impact-row">
                    <span className="impact-symbol">{impact.symbol}</span>
                    <span className={`impact-frozen ${percentSign(impact.impact_change_pct)}`}>
                      {impact.impact_change_pct === null ? "—" : fmtPct(impact.impact_change_pct)}
                    </span>
                    <span className="impact-time">
                      {impact.impact_observed_at_utc
                        ? fmtTradeTime(impact.impact_observed_at_utc)
                        : "—"}
                    </span>
                    <span className="impact-live-price">
                      {row?.quote ? fmtPrice(row.quote.last_price) : "—"}
                    </span>
                    <span className={`impact-live-chg ${percentSign(liveChange)}`}>
                      {row?.quote ? fmtPct(liveChange) : "—"}
                    </span>
                  </li>
                );
              })}
            </ul>
            <p className="hint">
              “事件影响”是关联该事件时冻结的历史快照，不会随后续行情更新变化；
              “现价/当前涨跌”为界面加载时的实时行情，两者分开显示。
            </p>
          </>
        )}
      </section>

      <section className="panel panel-flat" aria-label="关联异动">
        <h2 className="panel-title">关联异动</h2>
        {detail.incidents.length === 0 ? (
          <p className="hint">暂无关联异动。</p>
        ) : (
          <ul className="sys-list">
            {detail.incidents.map((incident) => (
              <li key={incident.id} className="sys-row">
                <span className="sys-name">{incident.symbol}</span>
                <span className="sys-prov">
                  {incident.direction === "UP" ? "上涨" : "下跌"} · {incident.trigger_count} 次触发
                </span>
                <span className={`badge badge-${incidentStatusTone(incident.investigation_status)}`}>
                  {incidentStatusLabel(incident.investigation_status)}
                </span>
                <Link className="text-btn" href={`/moves?symbol=${encodeURIComponent(incident.symbol)}`}>
                  查看异动 →
                </Link>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="panel panel-flat" aria-label="证据来源">
        <h2 className="panel-title">证据来源（{detail.news_items.length}）</h2>
        <ul className="evidence-list">
          {detail.news_items.map((item) => {
            const url = safeExternalUrl(item.url);
            return (
              <li key={item.id} className="evidence-item">
                <header>
                  <span className="ev-source">{item.source}</span>
                  <span className="ev-time">{fmtTradeTime(item.published_at_utc)}</span>
                </header>
                <p className="ev-title">{item.title}</p>
                {url ? (
                  <a className="text-btn" href={url} target="_blank" rel="noopener noreferrer">
                    打开来源 ↗
                  </a>
                ) : null}
              </li>
            );
          })}
        </ul>
      </section>
    </div>
  );
}
