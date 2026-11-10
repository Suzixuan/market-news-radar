"use client";
import CatalystHeadline from "@/components/catalyst-headline";

import Link from "next/link";

import { EmptyState } from "@/components/status";
import { fmtPct, fmtTradeTime, percentSign } from "@/components/format";
import { catalystQualityLabel, catalystQualityTone } from "@/components/presentation";
import { useMarketFeed } from "@/lib/use-market-feed";

/**
 * `/events` 催化事件首页：一张现实事件一张卡（CatalystEvent）。
 * 只展示有可靠 evidence 的事件；UNKNOWN / 无证据不会出现在这里。
 *
 * 受影响股票默认展示**关联该事件时冻结的历史影响快照**（catalyst_event_symbols），
 * 不随后续行情更新漂移；实时行情只在详情页单独标注“现价/当前涨跌”。
 */
export default function EventsPage() {
  const feed = useMarketFeed();
  const events = feed.catalystEvents;

  return (
    <div className="page-stack">
      <header className="page-head page-head-row">
        <div>
          <h1>催化事件</h1>
          <p className="sub">现实事件 · 为什么市场会动</p>
        </div>
        <span className="head-count">
          {feed.catalystEventCount} 个催化事件 · {feed.activeIncidentCount} 个异动调查中
        </span>
      </header>

      {!feed.loaded && events.length === 0 ? (
        <EmptyState text="加载中…" />
      ) : events.length === 0 ? (
        <EmptyState text="暂无有可靠证据的催化事件" />
      ) : (
        <ul className="catalyst-list" aria-label="催化事件列表">
          {events.map((event) => (
            <li key={event.id} className="catalyst-card">
              <Link className="catalyst-body" href={`/events/${encodeURIComponent(event.id)}`}>
                <div className="cc-head">
                  <time className="cc-time" dateTime={event.published_at_utc}>
                    {fmtTradeTime(event.published_at_utc)}
                  </time>
                  <span className={`badge badge-${catalystQualityTone(event.quality_type)}`}>
                    {catalystQualityLabel(event.quality_type)}
                  </span>
                  <span className="cc-count">
                    {event.news_count} 个来源 · 影响 {event.symbols.length} 只
                  </span>
                </div>

                <h2 className="cc-headline"><CatalystHeadline title={event.headline} /></h2>
                <p className="cc-summary">{event.summary.startsWith(event.headline) ? event.summary.slice(event.headline.length).trim() : event.summary}</p>

                <div className="cc-symbols">
                  {event.symbol_impacts.map((impact) => (
                    <span key={impact.symbol} className="cc-symbol">
                      <span className="cc-symbol-name">{impact.symbol}</span>
                      <span className={`cc-symbol-chg ${percentSign(impact.impact_change_pct)}`}>
                        {impact.impact_change_pct === null ? "—" : fmtPct(impact.impact_change_pct)}
                      </span>
                      <span
                        className="cc-symbol-note"
                        title="关联该事件时冻结的影响快照，期间行情变化不影响此值"
                      >
                        事件影响
                        {impact.impact_observed_at_utc
                          ? ` · ${fmtTradeTime(impact.impact_observed_at_utc)}`
                          : ""}
                      </span>
                    </span>
                  ))}
                </div>
              </Link>
            </li>
          ))}
        </ul>
      )}

      {!feed.aggregatesOk ? (
        <p className="hint">
          聚合数据暂不可用，<Link href="/system">查看系统状态</Link>。
        </p>
      ) : null}
    </div>
  );
}
