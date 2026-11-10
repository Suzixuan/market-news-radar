/**
 * 前端展示映射（Presentation Mapper）。
 *
 * 只把后端既有 enum 翻译成中文展示文案，绝不改变后端取值、也不新增业务状态：
 * - 异动类型：MoveEvent.move_type（RAPID / DAILY / GAP）
 * - 触发规则：MoveEvent.triggered_rules（如 daily_down / gap_down / rapid_5m_up）
 * - 催化状态：MarketEvent.catalyst_type（DIRECT / INDIRECT / MACRO / TRADING / UNKNOWN）
 *
 * 无法识别的取值统一降级为中性的“价格异动”，绝不把内部 enum 直接展示给用户。
 */

import type { CatalystType, MoveEventData } from "@/lib/api";

export type BadgeTone = "ok" | "info" | "warn" | "neutral";

/** 触发规则 → 中文异动说明；按前缀匹配，容忍 `rapid_5m_up` 这类带窗口的取值。 */
const RULE_LABELS: Array<{ match: RegExp; label: string }> = [
  { match: /^rapid.*_up$|^rapid_up$/, label: "快速拉升" },
  { match: /^rapid.*_down$|^rapid_down$/, label: "快速下跌" },
  { match: /^daily_up$/, label: "日内上涨" },
  { match: /^daily_down$/, label: "日内下跌" },
  { match: /^gap_up$/, label: "跳空高开" },
  { match: /^gap_down$/, label: "跳空低开" },
  { match: /^volume/, label: "成交量异动" },
];

/** 单条规则的展示文案；无法识别返回 null（调用方决定是否兜底）。 */
export function ruleLabel(rule: string): string | null {
  const value = (rule || "").trim().toLowerCase();
  if (!value) return null;
  for (const entry of RULE_LABELS) {
    if (entry.match.test(value)) return entry.label;
  }
  return null;
}

/** 一组规则的展示文案：去重、按原顺序、最多 2 条；全部无法识别时返回“价格异动”。 */
export function moveRulesLabel(triggeredRules: string[] | null | undefined): string {
  const labels: string[] = [];
  for (const rule of triggeredRules ?? []) {
    const label = ruleLabel(rule);
    if (label && !labels.includes(label)) labels.push(label);
    if (labels.length >= 2) break;
  }
  if (labels.length === 0) return "价格异动";
  return labels.join(" · ");
}

const MOVE_TYPE_LABELS: Record<string, string> = {
  RAPID: "快速异动",
  DAILY: "日内异动",
  GAP: "跳空异动",
};

/** 异动类型（用户可读）。无法识别时返回 null，由调用方使用规则文案兜底。 */
export function moveTypeLabel(moveType: string | null | undefined): string | null {
  if (!moveType) return null;
  return MOVE_TYPE_LABELS[moveType.toUpperCase()] ?? null;
}

/** 事件行的“是什么异动”：优先规则说明（更具体），否则回落到类型说明。 */
export function moveSummary(move: MoveEventData | null | undefined): string {
  if (!move) return "价格异动";
  const rules = (move.triggered_rules ?? []).filter((rule) => ruleLabel(rule) !== null);
  if (rules.length > 0) return moveRulesLabel(rules);
  return moveTypeLabel(move.move_type) ?? "价格异动";
}

/** 催化状态 → 轻量 badge 文案（只映射既有状态，不新增业务逻辑）。 */
export function catalystBadge(catalystType: CatalystType): string {
  switch (catalystType) {
    case "DIRECT":
      return "已确认";
    case "INDIRECT":
    case "MACRO":
    case "TRADING":
      return "可能相关";
    default:
      return "暂无明确原因";
  }
}

export function catalystTone(catalystType: CatalystType): BadgeTone {
  switch (catalystType) {
    case "DIRECT":
      return "ok";
    case "INDIRECT":
    case "MACRO":
    case "TRADING":
      return "info";
    default:
      return "neutral";
  }
}

/** 有明确催化时，解释文案才提高视觉权重；UNKNOWN 使用中性弱化样式。 */
export function isInformativeCatalyst(catalystType: CatalystType): boolean {
  return catalystType !== "UNKNOWN";
}

const RELATION_LABELS: Record<string, string> = {
  SELF: "目标公司直接相关",
  PEER: "同行公司相关",
  SECTOR: "板块相关",
  MACRO: "宏观相关",
  TRADING: "交易特征相关",
};

export function relationLabel(relationKind: string): string {
  return RELATION_LABELS[relationKind] ?? "相关来源";
}

const PROVIDER_STATE_LABELS: Record<string, string> = {
  connected: "正常",
  ok: "正常",
  degraded: "降级",
  reconnecting: "重连中",
  starting: "启动中",
  pending: "同步中",
  unavailable: "不可用",
  closed: "已断开",
  unknown: "未知",
};

export function providerStateLabel(state: string | null | undefined): string {
  if (!state) return "未知";
  return PROVIDER_STATE_LABELS[state] ?? "未知";
}

export function providerStateTone(state: string | null | undefined): BadgeTone {
  switch (state) {
    case "connected":
    case "ok":
      return "ok";
    case "degraded":
    case "reconnecting":
    case "starting":
    case "pending":
      return "warn";
    case "unavailable":
    case "closed":
      return "neutral";
    default:
      return "neutral";
  }
}

/** 行情不可用时的统一中性文案（不展示内部 enum 如 UNKNOWN）。 */
export const QUOTE_UNAVAILABLE_LABEL = "行情不可用";

/**
 * provider 内部 id → 用户可读名称（仅系统状态页使用；主交易页面不重复展示 provider）。
 * 未识别的 provider 返回 null，调用方不渲染，避免把内部 id 直接暴露给用户。
 */
const PROVIDER_LABELS: Record<string, string> = {
  mock: "模拟",
  mock_flash: "模拟快讯",
  moomoo: "Moomoo",
  wallstreetcn: "华尔街见闻",
  ws: "WebSocket",
  disabled: "已停用",
};

export function providerLabel(provider: string | null | undefined): string | null {
  if (!provider) return null;
  return PROVIDER_LABELS[provider] ?? null;
}

// ---------- M7：Incident / CatalystEvent 展示映射 ----------

const INCIDENT_STATUS_LABELS: Record<string, string> = {
  INVESTIGATING: "调查中",
  NO_CATALYST: "暂无明确原因",
  CATALYST_FOUND: "已找到催化",
};

export function incidentStatusLabel(status: string | null | undefined): string {
  if (!status) return "未知";
  return INCIDENT_STATUS_LABELS[status] ?? "未知";
}

export function incidentStatusTone(status: string | null | undefined): BadgeTone {
  switch (status) {
    case "CATALYST_FOUND":
      return "ok";
    case "INVESTIGATING":
      return "info";
    default:
      return "neutral";
  }
}

const LIFECYCLE_LABELS: Record<string, string> = {
  ACTIVE: "进行中",
  CLOSED: "已结束",
};

export function incidentLifecycleLabel(status: string | null | undefined): string {
  if (!status) return "未知";
  return LIFECYCLE_LABELS[status] ?? "未知";
}

const CATALYST_EVENT_TYPE_LABELS: Record<string, string> = {
  DIRECT: "直接催化",
  INDIRECT: "行业/板块相关",
  MACRO: "宏观事件",
  TRADING: "交易驱动",
};

export function catalystEventTypeLabel(eventType: string | null | undefined): string {
  if (!eventType) return "事件";
  return CATALYST_EVENT_TYPE_LABELS[eventType] ?? "事件";
}

export function catalystEventTypeTone(eventType: string | null | undefined): BadgeTone {
  switch (eventType) {
    case "DIRECT":
      return "ok";
    case "INDIRECT":
    case "MACRO":
      return "info";
    default:
      return "neutral";
  }
}

const CATALYST_QUALITY_LABELS: Record<string, string> = {
  DIRECT_EVENT: "直接催化",
  SYMPATHY: "行业/板块相关",
  MARKET_CONTEXT: "市场背景",
  TRADING_ACTIVITY: "交易活动",
  EXPLANATION_ARTICLE: "异动解释",
};

export function catalystQualityLabel(qualityType: string | null | undefined): string {
  if (!qualityType) return "事件";
  return CATALYST_QUALITY_LABELS[qualityType] ?? "事件";
}

export function catalystQualityTone(qualityType: string | null | undefined): BadgeTone {
  if (qualityType === "DIRECT_EVENT") return "ok";
  if (qualityType === "SYMPATHY" || qualityType === "MARKET_CONTEXT") return "info";
  return "neutral";
}

// ---------- M8.1：运行模式 / provider 状态展示映射 ----------

const PROVIDER_MODE_LABELS: Record<string, string> = {
  mock: "开发 Mock 模式（非实时数据）",
  cloud: "云端 Provider（Alpaca + Finnhub + 华尔街见闻，无需 OpenD）",
  moomoo: "Moomoo / OpenD 显式模式",
};

export function providerModeLabel(mode: string | null | undefined): string {
  if (!mode) return "未知（后端未提供运行模式）";
  return PROVIDER_MODE_LABELS[mode] ?? "未知模式";
}

const PROVIDER_ROLE_LABELS: Record<string, string> = {
  quote: "行情",
  news_primary: "新闻主源",
  news_supplement: "新闻补充源",
  flash: "快讯/宏观",
};

export function providerRoleLabel(role: string | null | undefined): string {
  if (!role) return "数据源";
  return PROVIDER_ROLE_LABELS[role] ?? "数据源";
}

const RUNTIME_STATUS_LABELS: Record<string, string> = {
  starting: "启动中",
  connected: "已连接",
  ok: "正常",
  degraded: "降级",
  unavailable: "不可用",
  reconnecting: "重连中",
  closed: "已断开",
  not_selected: "未选择",
  credentials_missing: "未配置数据源凭证",
};

export function runtimeStatusLabel(status: string | null | undefined): string {
  if (!status) return "未知";
  return RUNTIME_STATUS_LABELS[status] ?? "未知";
}

export function runtimeStatusTone(status: string | null | undefined): BadgeTone {
  switch (status) {
    case "ok":
    case "connected":
      return "ok";
    case "degraded":
    case "reconnecting":
    case "starting":
    case "credentials_missing":
    case "unavailable":
    case "closed":
      return "warn";
    default:
      return "neutral";
  }
}

const REASON_CODE_LABELS: Record<string, string> = {
  credentials_missing: "缺少凭证",
  credentials_invalid: "凭证无效",
  rate_limited: "被限流",
  timeout: "超时",
  provider_error: "上游错误",
  insufficient_publish_time_precision: "发布时间精度不足",
};

export function reasonCodeLabel(code: string | null | undefined): string | null {
  if (!code) return null;
  return REASON_CODE_LABELS[code] ?? null;
}
