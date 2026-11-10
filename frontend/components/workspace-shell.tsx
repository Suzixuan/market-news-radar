"use client";

import { useEffect, useRef, useReducer } from "react";

import CatalystPane from "@/components/catalyst-pane";
import DetailPanel from "@/components/detail-panel";
import Newsfeed, { type NewsTab } from "@/components/newsfeed";
import WatchlistPane from "@/components/watchlist-pane";
import { initialWorkspaceState, workspaceReducer } from "@/lib/workspace-state";

/**
 * 桌面 Workspace：左 Watchlist / 中 Watchlist News / 右 Why It Moves / 末 Details。
 *
 * `/`（总览）与 `/news`（新闻流）共用本 shell，只有顶部说明与导航高亮不同。
 * 状态纪律（唯一来源 `lib/workspace-state.ts`，子组件不得各自维护选中状态）：
 * - 点击 ticker = 选中（中栏与催化栏同时过滤 + 右栏 ticker 详情）；再次点击 = 取消选择；
 * - 点击新闻/催化 = 只替换右栏详情，保留股票上下文（不跳页、不整页刷新）；
 * - 窄屏（<1100px）选中后把详情滚动到可见位置，移动端不依赖悬停。
 */
export default function WorkspaceShell(props: { mode: "overview" | "news" }) {
  const [state, dispatch] = useReducer(workspaceReducer, initialWorkspaceState);
  const { selectedSymbol, selection, tab, query } = state;
  const detailRef = useRef<HTMLDivElement | null>(null);
  const handleSymbol = (symbol: string) => dispatch({ type: "symbol", symbol });
  const handleNews = (id: string) => dispatch({ type: "news", id });
  const handleCatalyst = (id: string) => dispatch({ type: "catalyst", id });
  const clearSelection = () => dispatch({ type: "clear-detail" });
  const clearSymbol = () => dispatch({ type: "clear-symbol" });
  const setTab = (tab: NewsTab) => dispatch({ type: "tab", tab });
  const setQuery = (query: string) => dispatch({ type: "query", query });
  useEffect(() => {
    if (!selection) return;
    const node = detailRef.current;
    if (!node) return;
    // 布局驱动，而不是写死宽度阈值：CSS 在 <1280px 把详情栏放到下一行/最下方，
    // ≥1280px 详情与其它三栏同排。只有详情真的不在视口内时才滚动（1920px 因此不会整页滚动）。
    const frame = requestAnimationFrame(() => {
      const rect = node.getBoundingClientRect();
      const visible =
        rect.height > 0 && rect.top >= 0 && rect.top < window.innerHeight * 0.9;
      if (!visible) node.scrollIntoView({ behavior: "smooth", block: "start" });
    });
    return () => cancelAnimationFrame(frame);
  }, [selection]);

  return (
    <div className={`ws-shell ws-shell-${props.mode}`}>
      <header className="ws-topline page-head page-head-row">
        <div>
          <h1>{props.mode === "news" ? "新闻流" : "总览"}</h1>
          <p className="sub">
            {props.mode === "news"
              ? "全部已加载新闻 · 按自选股与重点 / 关联筛选"
              : "自选股行情 · 相关新闻 · 为什么异动 · 详情"}
          </p>
        </div>
        <span className="head-count">
          选择股票、新闻或异动原因，右侧显示对应详情
        </span>
      </header>

      <div className="ws-grid">
        <WatchlistPane selectedSymbol={selectedSymbol} onSelectSymbol={handleSymbol} />
        <Newsfeed
          selectedSymbol={selectedSymbol}
          selectedNewsId={selection?.kind === "news" ? selection.id : null}
          tab={tab}
          query={query}
          onSelectNews={handleNews}
          onClearSymbol={clearSymbol}
          onTabChange={setTab}
          onQueryChange={setQuery}
        />
        <CatalystPane
          selectedSymbol={selectedSymbol}
          selection={selection}
          onSelectCatalyst={handleCatalyst}
        />
        <div className="ws-detail-slot" ref={detailRef}>
          <DetailPanel
            selectedSymbol={selectedSymbol}
            selection={selection}
            onSelectCatalyst={handleCatalyst}
            onClear={clearSelection}
          />
        </div>
      </div>
    </div>
  );
}
