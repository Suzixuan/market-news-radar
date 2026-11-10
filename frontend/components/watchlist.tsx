"use client";

import { useMemo, useState } from "react";

import { EmptyState } from "@/components/status";
import { fmtPct, fmtPrice, fmtTradeTime, percentSign } from "@/components/format";
import { QUOTE_UNAVAILABLE_LABEL } from "@/components/presentation";
import { useMarketFeed } from "@/lib/use-market-feed";
import { groupQuoteRows } from "@/lib/watchlist-groups";

/**
 * 自选股：Desktop 紧凑表格（代码 / 最新价 / 涨跌幅 / 更新时间），
 * Mobile 双列紧凑行。只展示真实行情；行情不可用时明确标注，不显示内部 enum / provider。
 */
export default function WatchlistPage() {
  const feed = useMarketFeed();
  const rows = feed.quoteRows;
  const groups = useMemo(
    () => groupQuoteRows(rows, feed.watchlistGroups),
    [feed.watchlistGroups, rows],
  );
  const [selectedGroup, setSelectedGroup] = useState("all");
  const visibleGroups =
    selectedGroup === "all"
      ? groups
      : groups.filter((group) => group.id === selectedGroup);
  const availableCount = useMemo(
    () => rows.filter((row) => row.available).length,
    [rows],
  );

  return (
    <div className="page-stack">
      <header className="page-head page-head-row">
        <div>
          <h1>自选股行情</h1>
          <p className="sub">
            {rows.length > 0 ? `${availableCount}/${rows.length} 只有最新行情` : "等待行情"}
          </p>
        </div>
      </header>

      {rows.length === 0 ? (
        <EmptyState text={feed.loaded ? "暂无行情数据" : "加载中…"} />
      ) : (
        <>
          {groups.length > 1 ? (
            <label className="wl-group-control">
              <span>查看分组</span>
              <select
                value={selectedGroup}
                onChange={(event) => setSelectedGroup(event.target.value)}
              >
                <option value="all">全部分组（{rows.length}）</option>
                {groups.map((group) => (
                  <option key={group.id} value={group.id}>
                    {group.label}（{group.rows.length}）
                  </option>
                ))}
              </select>
            </label>
          ) : null}
          <div className="wl-groups">
            {visibleGroups.map((group) => (
              <section key={group.id} className="panel panel-flat wl-group" aria-label={group.label}>
                <header className="wl-group-head">
                  <h2>{group.label}</h2>
                  <span>{group.rows.length} 只</span>
                </header>
                <div className="wl-head" aria-hidden="true">
                  <span>代码</span>
                  <span>最新价</span>
                  <span>涨跌幅</span>
                  <span>更新时间</span>
                </div>
                <ul className="wl-list">
                  {group.rows.map((row) => {
                    const quote = row.quote;
                    return (
                      <li
                        key={row.symbol}
                        className={row.available ? "wl-row" : "wl-row wl-row-off"}
                      >
                        <span className="wl-symbol">{row.symbol}</span>
                        <span className="wl-price">
                          {quote ? fmtPrice(quote.last_price) : QUOTE_UNAVAILABLE_LABEL}
                        </span>
                        <span className={`wl-chg ${percentSign(row.change_day_pct)}`}>
                          {quote ? fmtPct(row.change_day_pct) : "—"}
                        </span>
                        <span className="wl-time">
                          {quote ? fmtTradeTime(quote.observed_at_utc) : "—"}
                        </span>
                      </li>
                    );
                  })}
                </ul>
              </section>
            ))}
          </div>
        </>
      )}
    </div>
  );
}
