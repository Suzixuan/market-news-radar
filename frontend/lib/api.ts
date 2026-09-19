/**
 * 后端 API 基础地址与前端数据访问层（Phase 0 health + M1 行情/事件）。
 * 默认仅用于本地开发（http://127.0.0.1:8000）；
 * 可通过 NEXT_PUBLIC_API_BASE_URL 环境变量覆盖（build/dev 前设置）。
 */
export const API_BASE_URL =
  process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8000";

export const WS_BASE_URL = API_BASE_URL.replace(/^http/, "ws");

// ---------- 类型（与 backend 契约一致） ----------

export interface HealthResponse {
  status: string;
  app: string;
  version: string;
  time: string;
}

export interface ProviderStatusData {
  provider: string;
  // degraded：provider 调用成功但本轮结果全部不可用（例如发布时间精度不足）
  // ok：`/api/news-provider-status` 中“本轮调查成功”的真实状态（实际响应出现过该值）
  state:
    | "starting"
    | "connected"
    | "ok"
    | "degraded"
    | "reconnecting"
    | "unavailable"
    | "closed";
  last_error: string | null;
  reconnect_attempt: number;
  updated_at_utc: string;
}

export interface QuoteData {
  symbol: string;
  provider_code: string;
  provider: "mock" | "moomoo";
  last_price: number;
  prev_close: number | null;
  open_price: number | null;
  high_price: number | null;
  low_price: number | null;
  volume: number | null;
  turnover: number | null;
  source_time_raw: string | null;
  source_time_utc: string | null;
  observed_at_utc: string;
  market_session: "PRE" | "REGULAR" | "AFTER" | "OVERNIGHT" | "UNKNOWN";
}

export interface QuoteRow {
  symbol: string;
  available: boolean;
  quote: QuoteData | null;
  change_day_pct: number | null;
  updated_at_utc: string | null;
}

export interface WatchlistGroupData {
  id: string;
  label: string;
  symbols: string[];
}

export interface MoveEventData {
  id: string;
  symbol: string;
  detected_at_utc: string;
  price: number;
  direction: "UP" | "DOWN";
  move_type: "RAPID" | "DAILY" | "GAP";
  change_1m_pct: number | null;
  change_5m_pct: number | null;
  change_15m_pct: number | null;
  change_day_pct: number | null;
  gap_pct: number | null;
  triggered_rules: string[];
  created_at_utc: string;
}

export type WsEnvelope =
  | { type: "quote"; data: QuoteData }
  | { type: "move_event"; data: MoveEventData }
  | { type: "provider_status"; data: ProviderStatusData }
  | { type: "market_event"; data: MarketEventData }
  // M7：聚合对象更新通知（只提示刷新 REST，不承载业务数据）
  | { type: "incident_updated"; data: { symbol: string } }
  // M8.1：自选股新闻同步写入新条目后只提示刷新 REST（不承载新闻内容）
  | { type: "news_updated"; data: { written: number } };

// ---------- 请求函数（失败抛异常，调用方处理，页面不得崩溃） ----------

export async function fetchHealth(signal?: AbortSignal): Promise<HealthResponse> {
  return requestJson<HealthResponse>("/api/health", signal);
}

export async function fetchQuotes(signal?: AbortSignal): Promise<QuoteRow[]> {
  const body = await requestJson<{ quotes: QuoteRow[] }>("/api/quotes", signal);
  return body.quotes;
}

export async function fetchWatchlistGroups(
  signal?: AbortSignal,
): Promise<WatchlistGroupData[]> {
  const body = await requestJson<{ groups: WatchlistGroupData[] }>("/api/watchlist", signal);
  return body.groups;
}

export async function fetchProviderStatus(
  signal?: AbortSignal,
): Promise<ProviderStatusData> {
  const body = await requestJson<{ provider_status: ProviderStatusData }>(
    "/api/provider-status",
    signal,
  );
  return body.provider_status;
}

export async function fetchMoveEvents(
  limit = 30,
  signal?: AbortSignal,
): Promise<MoveEventData[]> {
  const body = await requestJson<{ events: MoveEventData[] }>(
    `/api/move-events?limit=${limit}`,
    signal,
  );
  return body.events;
}

async function requestJson<T>(
  path: string,
  signal?: AbortSignal,
  init: Omit<RequestInit, "signal"> = {},
): Promise<T> {
  const response = await fetch(`${API_BASE_URL}${path}`, {
    cache: "no-store",
    ...init,
    signal,
  });
  if (!response.ok) {
    throw new Error(`HTTP ${response.status} ${path}`);
  }
  return (await response.json()) as T;
}

export function quoteWebSocketUrl(): string {
  return `${WS_BASE_URL}/ws/quotes`;
}

// ============ M3（Phase 6 UI 只读契约） ============

export interface EvidenceRefData {
  news_id: string;
  source: string;
  title: string;
  url: string | null;
  published_at_utc: string;
  relation_kind: "SELF" | "PEER" | "SECTOR" | "MACRO" | "TRADING";
  rationale: string;
}

export type CatalystType = "DIRECT" | "INDIRECT" | "MACRO" | "TRADING" | "UNKNOWN";

export interface MarketEventData {
  id: string;
  move_event_id: string;
  symbol: string;
  direction: "UP" | "DOWN";
  catalyst_type: CatalystType;
  headline: string;
  explanation: string;
  evidence: EvidenceRefData[];
  created_at_utc: string;
  updated_at_utc: string;
}

export interface MarketEventDetailResponse {
  market_event: MarketEventData;
  move_event: MoveEventData;
}

/** M8.1：单个 provider 的对外运行状态（不含任何密钥或正文）。 */
export interface ProviderRuntimeData {
  role: "quote" | "news_primary" | "news_supplement" | "flash";
  provider: string;
  selected: boolean;
  configured: boolean;
  status:
    | "starting"
    | "connected"
    | "ok"
    | "degraded"
    | "unavailable"
    | "reconnecting"
    | "closed"
    | "not_selected"
    | "credentials_missing";
  reason_code: string | null;
  last_attempt_at_utc: string | null;
  last_success_at_utc: string | null;
  last_error: string | null;
  stale: boolean;
  limited: boolean;
  counters?: Record<string, number | string | null>;
}

/** M8.1：运行模式（唯一解析结果）。 */
export type ProviderMode = "mock" | "cloud" | "moomoo";

export interface NewsProviderStatusesData {
  provider_statuses: {
    search: ProviderStatusData;
    flash: ProviderStatusData;
  };
  /** M8.1 additive：旧消费方忽略即可 */
  mode?: ProviderMode | null;
  providers?: ProviderRuntimeData[];
}

// ============ M6（只读运行指标契约） ============

export interface RuntimeQuoteStatus {
  provider: string;
  state: string;
  reason_code?: string | null;
  last_received_at_utc: string | null;
  reconnect_attempt: number;
  last_error: string | null;
}

export interface RuntimeNewsSyncStatus {
  enabled: boolean;
  mode: string;
  symbols: number;
  rounds: number;
  written_total: number;
  last_round_at_utc: string | null;
  last_session: string;
  priority_refreshes: number;
  priority_skipped: number;
  last_error: string | null;
}

export interface RuntimeNewsStatus {
  sync?: RuntimeNewsSyncStatus | null;
  provider_statuses: {
    search: ProviderStatusData;
    flash: ProviderStatusData;
  };
  last_investigation_started_at_utc: string | null;
  last_investigation_finished_at_utc: string | null;
  last_usable_news_at_utc: string | null;
  last_result_count: number | null;
  queue_size: number;
  queue_capacity: number;
  overflow_count: number;
  last_error: string | null;
}

export interface RuntimeWebSocketStatus {
  connected_clients: number;
  queue_capacity: number;
  dropped_messages: number;
}

export interface RuntimeStatusData {
  generated_at_utc: string;
  uptime_seconds: number;
  /** M8.1 additive */
  mode?: ProviderMode | null;
  providers?: ProviderRuntimeData[];
  quote: RuntimeQuoteStatus;
  news: RuntimeNewsStatus;
  websocket: RuntimeWebSocketStatus;
}

// ============ M8（NewsItem 只读契约） ============

/**
 * `GET /api/news` 的真实 NewsItem。字段与 `backend/app/models/news.py` 一致。
 * 展示准入见 `UI_DATA_CONTRACT.md`：`normalized_title` / `provider_id` / `fetched_at_utc` /
 * `source_time_raw` / `category` 不得上屏；`related_symbols` 可为空数组（不得据此判断无关）。
 */
export interface NewsItemData {
  id: string;
  provider: string;
  provider_id: string | null;
  source: string;
  title: string;
  normalized_title: string;
  url: string | null;
  published_at_utc: string;
  source_time_raw: string | null;
  related_symbols: string[];
  category: string | null;
  raw_text: string | null;
  fetched_at_utc: string;
  ticker_relevance?: "DIRECT" | "RELATED" | "BROAD" | "IRRELEVANT";
  relevance_reason?: string;
}

export interface TickerNewsResponse {
  symbol: string;
  view: "focus" | "related" | "all";
  window_hours: number;
  as_of_utc: string;
  raw_count: number;
  direct_count: number;
  related_count: number;
  broad_count: number;
  irrelevant_count: number;
  count: number;
  limit: number;
  news: NewsItemData[];
}

// ============ M7（Incident / CatalystEvent 只读契约） ============

export type IncidentLifecycle = "ACTIVE" | "CLOSED";
export type IncidentInvestigation =
  | "INVESTIGATING"
  | "NO_CATALYST"
  | "CATALYST_FOUND";

export interface IncidentData {
  id: string;
  symbol: string;
  direction: "UP" | "DOWN";
  first_detected_at_utc: string;
  last_detected_at_utc: string;
  latest_price: number;
  latest_change_pct: number | null;
  trigger_count: number;
  trigger_types: string[];
  lifecycle_status: IncidentLifecycle;
  investigation_status: IncidentInvestigation;
  catalyst_event_id: string | null;
  created_at_utc: string;
  updated_at_utc: string;
  catalyst_headline?: string | null;
}

export interface IncidentsResponse {
  generated_at_utc: string;
  count: number;
  active_count: number;
  limit: number;
  incidents: IncidentData[];
}

export interface IncidentDetailResponse {
  generated_at_utc: string;
  incident: IncidentData;
  move_events: MoveEventData[];
  catalyst_event:
    | (CatalystEventData & { news_item_ids: string[]; symbols: string[]; symbol_impacts: SymbolImpactData[] })
    | null;
}

/** 关联 CatalystEvent 时冻结的历史影响快照（与实时行情严格分开）。 */
export interface SymbolImpactData {
  symbol: string;
  /** 源值为空则为 null，禁止猜测或用当前时间兜底 */
  impact_change_pct: number | null;
  /** 冻结时刻：该 symbol 关联 Incident 当时的 last_detected_at_utc */
  impact_observed_at_utc: string | null;
}

export interface CatalystEventData {
  id: string;
  headline: string;
  summary: string;
  event_type: "DIRECT" | "INDIRECT" | "MACRO" | "TRADING";
  published_at_utc: string;
  created_at_utc: string;
  updated_at_utc: string;
  symbols: string[];
  symbol_impacts: SymbolImpactData[];
  news_item_ids: string[];
  news_count: number;
  incident_ids: string[];
  incident_count: number;
  quality_type: "DIRECT_EVENT" | "SYMPATHY" | "MARKET_CONTEXT" | "TRADING_ACTIVITY" | "EXPLANATION_ARTICLE";
  quality_reason: string;
  primary_news_item_id: string | null;
  symbol_relations: Record<string, "DIRECT" | "SYMPATHY" | "MARKET_CONTEXT" | "UNRELATED">;
}

export interface CatalystEventsResponse {
  generated_at_utc: string;
  count: number;
  limit: number;
  events: CatalystEventData[];
}

export interface CatalystEventDetailResponse {
  generated_at_utc: string;
  catalyst_event: Omit<
    CatalystEventData,
    | "symbols"
    | "symbol_impacts"
    | "news_item_ids"
    | "news_count"
    | "incident_ids"
    | "incident_count"
  >;
  news_items: Array<{
    id: string;
    provider: string;
    source: string;
    title: string;
    url: string | null;
    published_at_utc: string;
    related_symbols: string[];
  }>;
  symbols: string[];
  symbol_impacts: SymbolImpactData[];
  incidents: IncidentData[];
}

export const CATALYST_LABEL: Record<CatalystType, string> = {
  DIRECT: "直接催化",
  INDIRECT: "行业间接催化",
  MACRO: "宏观催化",
  TRADING: "交易驱动",
  UNKNOWN: "暂未确认",
};

export async function fetchMarketEvents(
  limit = 50,
  signal?: AbortSignal,
): Promise<MarketEventData[]> {
  const body = await requestJson<{ events: MarketEventData[] }>(
    `/api/market-events?limit=${limit}`,
    signal,
  );
  return body.events;
}

export async function fetchMarketEvent(
  eventId: string,
  signal?: AbortSignal,
): Promise<MarketEventDetailResponse> {
  return requestJson<MarketEventDetailResponse>(
    `/api/market-events/${encodeURIComponent(eventId)}`,
    signal,
  );
}

export async function fetchNewsProviderStatus(
  signal?: AbortSignal,
): Promise<NewsProviderStatusesData["provider_statuses"]> {
  const body = await requestJson<NewsProviderStatusesData>(
    "/api/news-provider-status",
    signal,
  );
  return body.provider_statuses;
}

/**
 * M8.1：完整 provider 状态视图（`mode` + `providers[]`），用于“是否可显示实时”的判定。
 * 失败抛异常，由调用方置为不可用（页面不得据此伪造“实时”）。
 */
export async function fetchProviderOverview(
  signal?: AbortSignal,
): Promise<NewsProviderStatusesData> {
  return requestJson<NewsProviderStatusesData>("/api/news-provider-status", signal);
}

/** M6：只读运行指标；失败抛异常，由 hook 置为不可用（页面不崩溃、不伪造时间）。 */
export async function fetchRuntimeStatus(
  signal?: AbortSignal,
): Promise<RuntimeStatusData> {
  return requestJson<RuntimeStatusData>("/api/runtime-status", signal);
}

// ============ Phase B：Watchlist 24h 新闻覆盖（0.9.1 冻结契约） ============

/** 单个 ticker 在当前 coverage window 内的真实状态（`GET /api/news/coverage`）。 */
export interface NewsCoverageSymbolData {
  /** 窗口内与该 ticker 真实 `related_symbols` 关联的 unique NewsItem 数（24h，非 lifetime） */
  count: number;
  direct_count: number;
  related_count: number;
  broad_count: number;
  irrelevant_count: number;
  raw_count: number;
  /** 窗口内最新一条的发布时间；窗口内无新闻为 null */
  latest_news_at_utc?: string | null;
  /** 本进程最近一次**真实成功** coverage query 时间；无成功证据为 null */
  last_checked_at_utc?: string | null;
  status?: "UNQUERIED" | "CHECKED_ZERO" | "HAS_NEWS";
}

export interface NewsCoverageData {
  window_hours: number;
  as_of_utc: string;
  window_start_utc: string;
  /** symbol 集合固定来自当前 `config/watchlist.yaml` */
  symbols: Record<string, NewsCoverageSymbolData>;
}

/**
 * Phase B：Watchlist 左栏 `新闻 N` 的唯一数据源。
 * 它取代从此前的「global top-200 已加载切片本地计数」；失败时由调用方置为
 * `null` 并**隐藏 badge**，禁止回退到 `fetchNews` 的本地计数。
 */
export async function fetchNewsCoverage(signal?: AbortSignal): Promise<NewsCoverageData> {
  return requestJson<NewsCoverageData>("/api/news/relevance-coverage", signal);
}

// ============ M8 请求函数 ============

/**
 * Newsfeed 主数据源：`GET /api/news?limit=`（可选 `symbol` 由后端做 like 过滤）。
 * 只做读取，不改变后端排序；调用方不得据此推断“无关联代码 = 与自选股无关”。
 */
export async function fetchNews(
  limit = 200,
  options: { symbol?: string } = {},
  signal?: AbortSignal,
): Promise<NewsItemData[]> {
  const params = new URLSearchParams();
  params.set("limit", String(limit));
  if (options.symbol) params.set("symbol", options.symbol);
  const body = await requestJson<{ count: number; limit: number; news: NewsItemData[] }>(
    `/api/news?${params.toString()}`,
    signal,
  );
  return body.news;
}

export async function fetchTickerNews(
  symbol: string,
  view: "focus" | "related" | "all" = "focus",
  signal?: AbortSignal,
): Promise<TickerNewsResponse> {
  return requestJson<TickerNewsResponse>(
    `/api/news/ticker/${encodeURIComponent(symbol)}?view=${view}&limit=200`,
    signal,
  );
}

export type NewsTranslationResponse = {
  status: "ok" | "unconfigured" | "degraded";
  translations: Array<string | null>;
  cached: number;
  detail: string | null;
};

/** M9：标题只发给本机后端；DeepL 密钥绝不进入浏览器。 */
export async function translateNewsTitles(
  texts: string[],
  signal?: AbortSignal,
): Promise<NewsTranslationResponse> {
  return requestJson<NewsTranslationResponse>("/api/translate/news-titles", signal, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ texts }),
  });
}

// ============ M7 请求函数 ============

/** Incident 列表（默认全部；status=ACTIVE 只看当前）。 */
export async function fetchIncidents(
  options: { limit?: number; status?: IncidentLifecycle } = {},
  signal?: AbortSignal,
): Promise<IncidentsResponse> {
  const params = new URLSearchParams();
  params.set("limit", String(options.limit ?? 50));
  if (options.status) params.set("status", options.status);
  return requestJson<IncidentsResponse>(`/api/incidents?${params.toString()}`, signal);
}

export async function fetchIncident(
  incidentId: string,
  signal?: AbortSignal,
): Promise<IncidentDetailResponse> {
  return requestJson<IncidentDetailResponse>(
    `/api/incidents/${encodeURIComponent(incidentId)}`,
    signal,
  );
}

/** CatalystEvent 列表（只含有可靠 evidence 的现实事件）。 */
export async function fetchCatalystEvents(
  limit = 50,
  signal?: AbortSignal,
): Promise<CatalystEventsResponse> {
  return requestJson<CatalystEventsResponse>(`/api/catalyst-events?limit=${limit}`, signal);
}

export async function fetchCatalystEvent(
  catalystEventId: string,
  signal?: AbortSignal,
): Promise<CatalystEventDetailResponse> {
  return requestJson<CatalystEventDetailResponse>(
    `/api/catalyst-events/${encodeURIComponent(catalystEventId)}`,
    signal,
  );
}
