"use client";
import CatalystHeadline from "@/components/catalyst-headline";

import { useMemo } from "react";

import { fmtPct, fmtTradeTime, percentSign } from "@/components/format";
import { catalystQualityLabel, catalystQualityTone } from "@/components/presentation";
import { InlineError } from "@/components/status";
import { useMarketFeed } from "@/lib/use-market-feed";
import { WORKSPACE_CATALYST_LIMIT, workspaceCatalysts } from "@/lib/workspace-state";
import type { WorkspaceSelection } from "@/lib/workspace-state";

/**
 * 工作台第三栏：Why It Moves —— 当前股票可证明的催化事件（`/api/catalyst-events`）。
 *
 * 数据口径（与 `WORKSPACE_DATA_CONTRACT.md` 一致）：
 * - 路由与筛选只走 `workspaceCatalysts`：已有股票时仅保留该 ticker 的 `DIRECT` / `SYMPATHY`，
 *   无股票时保持 API 顺序、默认最多 20 条；不额外发请求、不建立第二份选择状态。
 * - 复用聚合请求；`aggregatesOk === false` 是**错误态**，绝不当成“没有催化”。
 * - 标题 / 时间 / 关系 / 影响快照全部来自真实字段；缺失就隐藏或显示 `—`，不用当前时间或估值兜底。
 * - 影响为事件当时的冻结快照，逐股票列出，不拿任意一只代表全部。
 * - 点击事件行只在同一页切换到事件详情（由 shell 统一 dispatch）。
 */
export default function CatalystPane(props: {
  selectedSymbol: string | null;
  selection: WorkspaceSelection;
  onSelectCatalyst: (catalystEventId: string) => void;
}) {
  const feed = useMarketFeed();
  const events = useMemo(
    () => workspaceCatalysts(feed.catalystEvents, props.selectedSymbol),
    [feed.catalystEvents, props.selectedSymbol],
  );
  const selectedCatalystId = props.selection?.kind === "catalyst" ? props.selection.id : null;

  const relationLabel = (relations: Record<string, string> | undefined): string | null => {
    const symbol = props.selectedSymbol?.trim().toUpperCase();
    if (!symbol || !relations) return null;
    const relation = relations[symbol];
    if (relation === "DIRECT") return "直接事件";
    if (relation === "SYMPATHY") return "联动影响";
    return null;
  };

  return (
    <section className="ws-pane ws-pane-catalyst" aria-label="为什么异动">
      <header className="ws-pane-head">
        <div className="ws-pane-head-main">
          <h2 className="ws-pane-title">为什么异动</h2>
          <span className="ws-pane-meta">
            {!feed.loaded
              ? "加载中…"
              : !feed.aggregatesOk
                ? "聚合接口不可用"
                : props.selectedSymbol
                  ? `${props.selectedSymbol} · 显示 ${events.length} 条`
                  : `显示 ${events.length} 条`}
          </span>
        </div>
      </header>

      {!feed.loaded ? (
        <p className="ws-pane-empty">加载中…</p>
      ) : !feed.aggregatesOk ? (
        <InlineError
          text="催化事件聚合接口暂不可用：现在无法判断是否有催化事件。"
          onRetry={feed.retry}
        />
      ) : events.length === 0 ? (
        <p className="ws-pane-empty">
          {props.selectedSymbol
            ? `${props.selectedSymbol} 当前没有与该股票关联的催化事件。`
            : "当前没有关联的催化事件。"}
        </p>
      ) : (
        <ul className="ws-cat-list">
          {events.map((event) => {
            const selected = selectedCatalystId === event.id;
            const relation = relationLabel(event.symbol_relations);
            const headline = (event.headline ?? "").trim();
            const impacts = event.symbol_impacts ?? [];
            return (
              <li key={event.id}>
                <button
                  type="button"
                  className={selected ? "ws-cat-row ws-cat-row-active" : "ws-cat-row"}
                  aria-pressed={selected}
                  onClick={() => props.onSelectCatalyst(event.id)}
                >
                  <span className="ws-cat-top">
                    <span className={`badge badge-${catalystQualityTone(event.quality_type)}`}>
                      {relation ?? catalystQualityLabel(event.quality_type)}
                    </span>
                    <time className="ws-cat-time" dateTime={event.published_at_utc}>
                      {fmtTradeTime(event.published_at_utc)}
                    </time>
                  </span>

                  {headline ? <span className="ws-cat-headline"><CatalystHeadline title={headline} /></span> : null}

                  {impacts.length > 0 ? (
                    <span className="ws-cat-impacts">
                      <span className="ws-cat-impacts-label">事件时影响</span>
                      {impacts.map((impact) => (
                        <span key={impact.symbol} className="ws-cat-impact">
                          <span className="ws-cat-impact-symbol">{impact.symbol}</span>
                          <span className={`ws-cat-impact-chg ${percentSign(impact.impact_change_pct)}`}>
                            {impact.impact_change_pct === null ? "—" : fmtPct(impact.impact_change_pct)}
                          </span>
                          <span className="ws-cat-impact-time">
                            {impact.impact_observed_at_utc
                              ? fmtTradeTime(impact.impact_observed_at_utc)
                              : "—"}
                          </span>
                        </span>
                      ))}
                    </span>
                  ) : null}

                  {event.news_count > 0 ? (
                    <span className="ws-cat-foot">来源新闻 {event.news_count} 条</span>
                  ) : null}
                </button>
              </li>
            );
          })}
        </ul>
      )}

      <p className="ws-pane-foot">
        只展示通过后端质量门的事件，最多 {WORKSPACE_CATALYST_LIMIT} 条；影响为事件当时的冻结快照，
        不代表当前价格。
      </p>
    </section>
  );
}
