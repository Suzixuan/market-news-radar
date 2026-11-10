"use client";

import { useCallback, useMemo, useState } from "react";

import { fmtPct, fmtPrice, fmtTradeTime, percentSign } from "@/components/format";
import { QUOTE_UNAVAILABLE_LABEL } from "@/components/presentation";
import { useMarketFeed } from "@/lib/use-market-feed";
import { groupQuoteRows } from "@/lib/watchlist-groups";

/**
 * 工作台左栏：自选股真实行情（`GET /api/quotes`）+ 仅可证明的提示。
 *
 * - 只展示真实 `last_price` / `change_day_pct`；`available=false` 显示“行情不可用”，不补价格。
 * - 提示只在现有 API 能精确证明时出现：
 *   `重点 N` = `GET /api/news/coverage` 的 24h DIRECT count；raw provider relation 不作主数字；
 *   `催化` = CatalystEvent.symbols 精确包含该 ticker；
 *   `异动` = 存在该 ticker 的 ACTIVE Incident。
 * - coverage 接口不可用、或该 symbol 不在响应中、或 `count == 0` 时**隐藏** badge；
 *   绝不回退到 `feed.newsItems` 的「已加载切片」本地计数。
 * - 点击选中（中栏过滤 + 右栏 ticker 详情）；再次点击取消选择。
 */
export default function WatchlistPane(props: {
  selectedSymbol: string | null;
  onSelectSymbol: (symbol: string) => void;
}) {
  const feed = useMarketFeed();
  const rows = feed.quoteRows;
  const groups = useMemo(
    () => groupQuoteRows(rows, feed.watchlistGroups),
    [feed.watchlistGroups, rows],
  );
  const [selectedGroup, setSelectedGroup] = useState("ai_core");
  const activeGroup = groups.find((group) => group.id === selectedGroup) ?? groups[0] ?? null;
  const visibleRows = selectedGroup === "all" ? rows : (activeGroup?.rows ?? rows);
  const availableCount = useMemo(
    () => rows.filter((row) => row.available).length,
    [rows],
  );

  const marks = useMemo(() => {
    const catalyst = new Set<string>();
    for (const event of feed.catalystEvents) {
      for (const symbol of event.symbols ?? []) catalyst.add(symbol.trim().toUpperCase());
    }
    const incident = new Set<string>();
    for (const row of feed.incidents) {
      if (row.lifecycle_status === "ACTIVE") incident.add(row.symbol.trim().toUpperCase());
    }
    return { catalyst, incident };
  }, [feed.catalystEvents, feed.incidents]);

  /** 只读 coverage：接口不可用 / symbol 缺失 / count<=0 一律返回 null（= 不渲染 badge）。 */
  const newsCountFor = useCallback(
    (symbol: string): number | null => {
      const entry = feed.newsCoverage?.symbols?.[symbol];
      if (!entry) return null;
      return entry.count > 0 ? entry.count : null;
    },
    [feed.newsCoverage],
  );

  return (
    <section className="ws-pane ws-pane-watchlist" aria-label="自选股">
      <header className="ws-pane-head">
        <h2 className="ws-pane-title">自选股</h2>
        <span className="ws-pane-meta">
          {rows.length > 0
            ? `${availableCount}/${rows.length} 有行情 · 当前 ${visibleRows.length} 只`
            : "等待行情"}
        </span>
      </header>

      {groups.length > 1 ? (
        <label className="ws-wl-group-control">
          <span>分组</span>
          <select
            value={selectedGroup || activeGroup?.id || "all"}
            onChange={(event) => setSelectedGroup(event.target.value)}
            aria-label="选择自选股分组"
          >
            <option value="all">全部（{rows.length}）</option>
            {groups.map((group) => (
              <option key={group.id} value={group.id}>
                {group.label}（{group.rows.length}）
              </option>
            ))}
          </select>
        </label>
      ) : null}

      {rows.length === 0 ? (
        <p className="ws-pane-empty">
          {feed.loaded ? "暂无行情数据" : "加载中…"}
        </p>
      ) : (
        <ul className="ws-wl-list">
          {visibleRows.map((row) => {
            const symbol = row.symbol.trim().toUpperCase();
            const quote = row.quote;
            const selected = props.selectedSymbol === symbol;
            const newsCount = newsCountFor(symbol);
            return (
              <li key={row.symbol}>
                <button
                  type="button"
                  className={selected ? "ws-wl-row ws-wl-row-active" : "ws-wl-row"}
                  aria-pressed={selected}
                  onClick={() => props.onSelectSymbol(symbol)}
                  title={
                    quote
                      ? `数据源行情时间 ${quote.source_time_utc ? fmtTradeTime(quote.source_time_utc) : "未知"} · 最近抓取 ${fmtTradeTime(quote.observed_at_utc)}`
                      : QUOTE_UNAVAILABLE_LABEL
                  }
                >
                  <span className="ws-wl-symbol">{row.symbol}</span>
                  <span className="ws-wl-price">
                    {quote ? fmtPrice(quote.last_price) : QUOTE_UNAVAILABLE_LABEL}
                  </span>
                  <span className={`ws-wl-chg ${percentSign(row.change_day_pct)}`}>
                    {quote ? fmtPct(row.change_day_pct) : "—"}
                  </span>
                  <span className="ws-wl-marks">
                    {newsCount !== null ? (
                      <span className="ws-mark ws-mark-news">重点 {newsCount}</span>
                    ) : null}
                    {marks.catalyst.has(symbol) ? (
                      <span className="ws-mark ws-mark-catalyst">催化</span>
                    ) : null}
                    {marks.incident.has(symbol) ? (
                      <span className="ws-mark ws-mark-incident">异动</span>
                    ) : null}
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      )}

      <p className="ws-pane-foot">
        价格与涨跌为行情接口返回的数值；“重点/催化/异动”标记只在可确认时显示，不可用时留空。
      </p>
    </section>
  );
}
