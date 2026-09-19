/** 展示格式化助手（只格式化真实字段，不编造数据）。 */

function parse(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? null : date;
}

function pad(value: number): string {
  return String(value).padStart(2, "0");
}

export function fmtClock(iso: string | null | undefined): string {
  const date = parse(iso);
  if (!date) return "—";
  return `${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

export function fmtDate(iso: string | null | undefined): string {
  const date = parse(iso);
  if (!date) return "—";
  return `${pad(date.getMonth() + 1)}/${pad(date.getDate())} ${pad(date.getHours())}:${pad(
    date.getMinutes(),
  )}`;
}

/**
 * 交易界面时间：当天只显示 `HH:MM`；非当天显示 `MM/DD HH:MM`（本地展示时区）。
 * 无有效时间返回占位符，绝不用当前时间顶替。
 */
export function fmtTradeTime(
  iso: string | null | undefined,
  now: Date = new Date(),
): string {
  const date = parse(iso);
  if (!date) return "—";
  const sameDay =
    date.getFullYear() === now.getFullYear() &&
    date.getMonth() === now.getMonth() &&
    date.getDate() === now.getDate();
  if (sameDay) return fmtClock(iso);
  return `${pad(date.getMonth() + 1)}/${pad(date.getDate())} ${fmtClock(iso)}`;
}

/** `HH:MM:SS`（本地），用于运行指标这类需要秒级的时间点。 */
export function fmtClockSeconds(iso: string | null | undefined): string {
  const date = parse(iso);
  if (!date) return "—";
  return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

/** 秒级 uptime → `6m 9s` / `1h 02m` / `45s`。 */
export function fmtUptime(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return "—";
  const total = Math.max(0, Math.floor(seconds));
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return `${h}h ${pad(m)}m`;
  if (m > 0) return `${m}m ${s}s`;
  return `${s}s`;
}

export function fmtPct(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return `${value >= 0 ? "+" : ""}${value.toFixed(digits)}%`;
}

export function fmtPrice(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  return `$${value.toFixed(2)}`;
}

/** 只返回正负号：0 / 无数据显示灰（空字符串）。 */
export function percentSign(value: number | null | undefined): "" | "pos" | "neg" {
  if (value === null || value === undefined || !Number.isFinite(value) || value === 0) {
    return "";
  }
  return value > 0 ? "pos" : "neg";
}

/** 价格方向：UP → pos，DOWN → neg。 */
export function directionSign(direction: "UP" | "DOWN" | null | undefined): "pos" | "neg" {
  return direction === "UP" ? "pos" : "neg";
}

export function safeExternalUrl(url: string | null | undefined): string | null {
  if (!url) return null;
  const trimmed = url.trim();
  if (!/^https?:\/\//i.test(trimmed)) return null;
  return trimmed;
}
