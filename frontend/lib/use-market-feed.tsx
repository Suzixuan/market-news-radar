"use client";

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";

import {
  fetchHealth,
  fetchMarketEvents,
  fetchMoveEvents,
  fetchNews,
  fetchNewsCoverage,
  fetchNewsProviderStatus,
  fetchProviderOverview,
  fetchProviderStatus,
  fetchCatalystEvents,
  fetchIncidents,
  fetchQuotes,
  fetchRuntimeStatus,
  fetchWatchlistGroups,
  quoteWebSocketUrl,
  type CatalystEventData,
  type HealthResponse,
  type IncidentData,
  type MarketEventData,
  type MoveEventData,
  type NewsCoverageData,
  type NewsItemData,
  type NewsProviderStatusesData,
  type ProviderStatusData,
  type QuoteRow,
  type RuntimeStatusData,
  type WatchlistGroupData,
  type WsEnvelope,
} from "@/lib/api";

export type FeedConnection = "connecting" | "connected" | "disconnected";

const RETRY_CAP_MS = 8000;

/**
 * 真实本地 API/WS 数据源 hook。
 * 生命周期纪律：
 * - 每个 effect 用自己的局部 disposed 边界；清理先失效旧 generation 再关闭 WebSocket，
 *   旧连接的 open/message/close/error 回调不得再修改状态或安排重连。
 * - attemptRef 只在“真实连接成功”或“用户手动重试”时复位；失败重连按 1/2/4/8s 上限真实递增。
 * - 每次 effect 只做一轮初始 REST 同步；WS 打开后不再重复整组刷新，避免请求循环。
 *
 * 顶层 `MarketFeedProvider` 只创建一个真实连接（一个 WebSocket），页面与顶部状态胶囊
 * 通过 `useMarketFeed()` 共享同一份数据，避免重复连接与重复轮询。
 */
export function useMarketFeedSource(options: { enabled?: boolean } = {}) {
  const enabled = options.enabled ?? true;
  const [connection, setConnection] = useState<FeedConnection>("connecting");
  const [healthDetail, setHealthDetail] = useState<string>("正在连接后端…");
  const [wsState, setWsState] = useState<"connecting" | "open" | "closed">("connecting");
  const [reconnectAttempt, setReconnectAttempt] = useState(0);
  const [provider, setProvider] = useState<ProviderStatusData | null>(null);
  const [newsProvider, setNewsProvider] = useState<Record<string, ProviderStatusData> | null>(null);
  // M6：只读运行指标；null 表示尚未取到或接口不可用（页面显示“不可用/—”，不伪造时间）
  const [runtime, setRuntime] = useState<RuntimeStatusData | null>(null);
  const [runtimeUnavailable, setRuntimeUnavailable] = useState(false);
  const [quoteRows, setQuoteRows] = useState<QuoteRow[]>([]);
  const [watchlistGroups, setWatchlistGroups] = useState<WatchlistGroupData[]>([]);
  const [marketEvents, setMarketEvents] = useState<MarketEventData[]>([]);
  const [moveById, setMoveById] = useState<Record<string, MoveEventData>>({});
  const [loaded, setLoaded] = useState(false);
  const [retryTick, setRetryTick] = useState(0);
  const [dataTick, setDataTick] = useState(0);
  // M7：聚合对象（Incident / CatalystEvent）；与 raw MoveEvent/MarketEvent 分开保存
  const [incidents, setIncidents] = useState<IncidentData[]>([]);
  const [activeIncidentCount, setActiveIncidentCount] = useState(0);
  const [catalystEvents, setCatalystEvents] = useState<CatalystEventData[]>([]);
  const [catalystEventCount, setCatalystEventCount] = useState(0);
  const [aggregatesOk, setAggregatesOk] = useState(true);
  // M8：真实 NewsItem（Newsfeed 主数据源）；与 CatalystEvent 完全独立
  const [newsItems, setNewsItems] = useState<NewsItemData[]>([]);
  const [newsOk, setNewsOk] = useState(true);
  // Phase B：Watchlist 24h 覆盖计数（`/api/news/coverage`）；null = 不可用 → 隐藏 badge
  const [newsCoverage, setNewsCoverage] = useState<NewsCoverageData | null>(null);
  // M8.1：provider 运行模式与逐 provider 状态（用于“是否可显示实时”的真实判定）
  const [providerOverview, setProviderOverview] = useState<NewsProviderStatusesData | null>(null);

  const attemptRef = useRef(0);

  const applyHealth = useCallback((resp: HealthResponse | null) => {
    if (resp && resp.status === "ok") {
      setConnection("connected");
      setHealthDetail(`${resp.app} v${resp.version} · ${resp.time} (UTC)`);
    } else {
      setConnection("disconnected");
      setHealthDetail("无法连接后端 /api/health");
    }
  }, []);

  const refreshRest = useCallback(
    async (signal?: AbortSignal) => {
      try {
        const [
          quotes,
          prov,
          moves,
          health,
          markets,
          newsSt,
          runtimeSt,
          incidentsRes,
          catalystsRes,
          newsRes,
          overviewRes,
          coverageRes,
          watchlistGroupsRes,
        ] = await Promise.all([
          fetchQuotes(signal),
          fetchProviderStatus(signal),
          fetchMoveEvents(80, signal),
          fetchHealth(signal),
          fetchMarketEvents(80, signal),
          fetchNewsProviderStatus(signal).catch(() => null),
          // 运行指标单独兜底：接口不可用只标记不可用，不影响其余数据与页面
          fetchRuntimeStatus(signal).then(
            (data) => ({ ok: true as const, data }),
            () => ({ ok: false as const, data: null }),
          ),
          // M7 聚合接口：不可用时只标记，不拖垮其余页面数据
          fetchIncidents({ limit: 100 }, signal).then(
            (data) => ({ ok: true as const, data }),
            () => ({ ok: false as const, data: null }),
          ),
          fetchCatalystEvents(100, signal).then(
            (data) => ({ ok: true as const, data }),
            () => ({ ok: false as const, data: null }),
          ),
          // M8 NewsItem：独立兜底，接口不可用时 Newsfeed 显示受限，不影响行情/聚合
          fetchNews(200, {}, signal).then(
            (data) => ({ ok: true as const, data }),
            () => ({ ok: false as const, data: null }),
          ),
          // M8.1 provider 概览（mode + providers）：不可用时置空，页面按“不可证明实时”处理
          fetchProviderOverview(signal).then(
            (data) => ({ ok: true as const, data }),
            () => ({ ok: false as const, data: null }),
          ),
          // Phase B 24h 覆盖计数：独立兜底为 null；不可用时左栏隐藏 `新闻 N`，
          // 绝不回退到 `newsItems` 的本地计数
          fetchNewsCoverage(signal).then(
            (data) => ({ ok: true as const, data }),
            () => ({ ok: false as const, data: null }),
          ),
          // 自选股分组只来自后端配置；失败时页面退回未分组列表，不自行猜分类。
          fetchWatchlistGroups(signal).then(
            (data) => ({ ok: true as const, data }),
            () => ({ ok: false as const, data: null }),
          ),
        ]);
        setQuoteRows(quotes);
        setWatchlistGroups(watchlistGroupsRes.data ?? []);
        setProvider(prov);
        setNewsProvider(newsSt);
        setProviderOverview(overviewRes.data);
        setRuntime(runtimeSt.data);
        setRuntimeUnavailable(!runtimeSt.ok);
        setIncidents(incidentsRes.data?.incidents ?? []);
        setActiveIncidentCount(incidentsRes.data?.active_count ?? 0);
        setCatalystEvents(catalystsRes.data?.events ?? []);
        setCatalystEventCount(catalystsRes.data?.count ?? 0);
        setAggregatesOk(incidentsRes.ok && catalystsRes.ok);
        setNewsItems(newsRes.data ?? []);
        setNewsOk(newsRes.ok);
        // 覆盖接口失败时必须为 null：左栏据此隐藏 `新闻 N`，不做任何本地推算
        setNewsCoverage(coverageRes.ok ? coverageRes.data : null);
        const moveMap: Record<string, MoveEventData> = {};
        for (const m of moves) moveMap[m.id] = m;
        setMoveById(moveMap);
        setMarketEvents(
          markets.slice().sort((a, b) => (a.created_at_utc < b.created_at_utc ? 1 : -1)),
        );
        applyHealth(health);
      } catch {
        setQuoteRows([]);
        setWatchlistGroups([]);
        setProvider(null);
        setNewsProvider(null);
        setRuntime(null);
        setRuntimeUnavailable(true);
        setIncidents([]);
        setActiveIncidentCount(0);
        setCatalystEvents([]);
        setCatalystEventCount(0);
        setAggregatesOk(false);
        setNewsItems([]);
        setNewsOk(false);
        setNewsCoverage(null); // 断连/总 catch：覆盖计数一律置空，禁止显示过期数字
        setProviderOverview(null);
        setMarketEvents([]);
        applyHealth(null);
      } finally {
        setLoaded(true);
      }
    },
    [applyHealth],
  );

  // WS 收到聚合更新通知时只刷新 REST 数据，不重建 WebSocket
  useEffect(() => {
    if (!enabled || dataTick === 0) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      void refreshRest(controller.signal);
    }, 0);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [dataTick, enabled, refreshRest]);

  useEffect(() => {
    if (!enabled) return; // 共享 Provider 已提供数据时，本实例不再建立连接
    // 本 generation 边界：只对本轮 effect 生效
    let disposed = false;
    const controller = new AbortController();

    const restTimer = setTimeout(() => {
      if (!disposed) void refreshRest(controller.signal);
    }, 0);

    const ws = new WebSocket(quoteWebSocketUrl());
    let retryTimer: ReturnType<typeof setTimeout> | null = null;

    ws.onopen = () => {
      if (disposed) return;
      attemptRef.current = 0;
      setReconnectAttempt(0);
      setWsState("open");
    };

    ws.onmessage = (event) => {
      if (disposed) return;
      let envelope: WsEnvelope;
      try {
        envelope = JSON.parse(event.data as string) as WsEnvelope;
      } catch {
        return;
      }
      if (envelope.type === "quote") {
        const quote = envelope.data;
        setQuoteRows((prev) =>
          prev.map((row) =>
            row.symbol === quote.symbol
              ? {
                  symbol: quote.symbol,
                  available: true,
                  quote,
                  change_day_pct:
                    quote.prev_close && quote.prev_close > 0
                      ? (quote.last_price / quote.prev_close - 1) * 100
                      : null,
                  updated_at_utc: quote.observed_at_utc,
                }
              : row,
          ),
        );
      } else if (envelope.type === "move_event") {
        const move = envelope.data;
        setMoveById((prev) => ({ ...prev, [move.id]: move }));
      } else if (envelope.type === "provider_status") {
        setProvider(envelope.data);
      } else if (envelope.type === "market_event") {
        const event = envelope.data;
        setMarketEvents((prev) => {
          const map = new Map<string, MarketEventData>();
          for (const item of prev) map.set(item.id, item);
          map.set(event.id, event);
          return Array.from(map.values()).sort((a, b) =>
            a.created_at_utc < b.created_at_utc ? 1 : -1,
          );
        });
      } else if (envelope.type === "incident_updated") {
        // M7：聚合对象更新只触发一次 REST 刷新（不重建连接、不推测内容）
        setDataTick((t) => t + 1);
      } else if (envelope.type === "news_updated") {
        // M8.1：自选股新闻同步写入新条目后同样只触发一次 REST 刷新
        setDataTick((t) => t + 1);
      }
    };

    ws.onclose = () => {
      if (disposed) return; // 旧 generation 不得安排重连
      setWsState("closed");
      const attempt = attemptRef.current + 1;
      attemptRef.current = attempt; // 不在 effect 开头清零，失败时持续递增
      setReconnectAttempt(attempt);
      const delay = Math.min(RETRY_CAP_MS, 1000 * 2 ** (attempt - 1));
      retryTimer = setTimeout(() => {
        retryTimer = null;
        if (!disposed) setRetryTick((t) => t + 1);
      }, delay);
    };

    ws.onerror = () => {
      ws.close();
    };

    return () => {
      disposed = true; // 先失效本 generation
      controller.abort();
      clearTimeout(restTimer);
      if (retryTimer) clearTimeout(retryTimer);
      ws.close(); // 再关闭连接；其 onclose 因 disposed 不生效
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [retryTick, enabled]);

  const retry = useCallback(() => {
    attemptRef.current = 0; // 用户明确点击重试才复位
    setReconnectAttempt(0);
    setWsState("connecting");
    setConnection("connecting");
    setRetryTick((t) => t + 1);
  }, []);

  return {
    connection,
    healthDetail,
    wsState,
    reconnectAttempt,
    provider,
    newsProvider,
    runtime,
    runtimeUnavailable,
    quoteRows,
    watchlistGroups,
    marketEvents,
    moveById,
    incidents,
    activeIncidentCount,
    catalystEvents,
    catalystEventCount,
    aggregatesOk,
    newsItems,
    newsOk,
    newsCoverage,
    providerOverview,
    loaded,
    retry,
    refreshData: () => setDataTick((t) => t + 1),
  };
}

export type MarketFeed = ReturnType<typeof useMarketFeedSource>;

const MarketFeedContext = createContext<MarketFeed | null>(null);

/** 顶层唯一数据源：只创建一个真实 REST/WS 连接，供页面与状态胶囊共享。 */
export function MarketFeedProvider({ children }: { children: ReactNode }) {
  const feed = useMarketFeedSource();
  return <MarketFeedContext.Provider value={feed}>{children}</MarketFeedContext.Provider>;
}

/**
 * 读取共享的真实数据源；若组件不在 Provider 内（例如独立渲染/测试），
 * 回退为组件内自建连接（`enabled: false` 时不建立任何连接），保证行为不因缺 Provider 而空白。
 */
export function useMarketFeed(): MarketFeed {
  const shared = useContext(MarketFeedContext);
  const local = useMarketFeedSource({ enabled: shared === null });
  return shared ?? local;
}
