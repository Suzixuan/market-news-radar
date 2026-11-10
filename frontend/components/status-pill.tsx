"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { fmtClock } from "@/components/format";
import type { ProviderRuntimeData } from "@/lib/api";
import { useMarketFeed } from "@/lib/use-market-feed";

type PillTone = "ok" | "warn" | "bad" | "mock";

/**
 * 顶部轻量状态胶囊。
 *
 * M8.1 诚实口径（不得把 mock/缺凭证显示为“实时”）：
 * - `mode=mock`            → 「开发 Mock 数据」（中性，绝不显示实时）
 * - 选中 provider 缺凭证    → 「未配置数据源凭证」
 * - 后端断连               → 「数据异常」
 * - 任一选中 provider 不健康/stale → 「数据部分受限」
 * - 只有全部选中 provider 健康且数据新鲜 → 「● 实时 + 本地时间」
 * 点击进入系统状态页查看细节。
 */
function resolveState(states: Array<string | null | undefined>): {
  tone: PillTone;
  label: string;
} {
  const known = states.filter((s): s is string => Boolean(s));
  if (known.some((s) => s === "unavailable" || s === "closed")) {
    return { tone: "warn", label: "数据部分受限" };
  }
  if (known.some((s) => s === "degraded" || s === "reconnecting" || s === "starting")) {
    return { tone: "warn", label: "数据部分受限" };
  }
  if (known.some((s) => s === "pending")) {
    return { tone: "warn", label: "同步中" };
  }
  return { tone: "ok", label: "实时" };
}

/** 只统计“当前被选中”的 provider：未选中的 Moomoo 不算 cloud 模式故障。 */
function selectedProviders(
  providers: ProviderRuntimeData[] | undefined,
): ProviderRuntimeData[] {
  if (!Array.isArray(providers)) return [];
  return providers.filter((entry) => entry.selected);
}

export default function StatusPill() {
  const feed = useMarketFeed();
  const [clock, setClock] = useState<string>(() => fmtClock(new Date().toISOString()));

  useEffect(() => {
    const timer = setInterval(() => {
      setClock(fmtClock(new Date().toISOString()));
    }, 30_000);
    return () => clearInterval(timer);
  }, []);

  const mode = feed.providerOverview?.mode ?? null;
  const selected = selectedProviders(feed.providerOverview?.providers);

  const providerState = resolveState([
    feed.provider?.state,
    feed.newsProvider?.search?.state,
    feed.newsProvider?.flash?.state,
  ]);

  let tone: PillTone;
  let label: string;
  if (feed.connection === "connecting") {
    tone = "warn";
    label = "连接中";
  } else if (feed.connection === "disconnected") {
    tone = "bad";
    label = "数据异常";
  } else if (mode === "mock") {
    tone = "mock";
    label = "开发 Mock 数据";
  } else if (selected.some((entry) => entry.status === "credentials_missing")) {
    tone = "warn";
    label = "未配置数据源凭证";
  } else if (
    selected.length > 0 &&
    selected.some((entry) => entry.status !== "ok" && entry.status !== "connected")
  ) {
    tone = "warn";
    label = "数据部分受限";
  } else if (selected.some((entry) => entry.stale || entry.limited)) {
    tone = "warn";
    label = "数据部分受限";
  } else if (feed.providerOverview === null) {
    // 拿不到 provider 概览时无法证明“实时”：保守显示受限
    tone = "warn";
    label = "数据部分受限";
  } else {
    tone = providerState.tone;
    label = providerState.label;
  }

  return (
    <Link
      className={`status-pill status-pill-${tone}`}
      href="/system"
      title={mode ? `运行模式：${mode} · 状态：${label}（点击查看系统状态）` : "查看系统状态"}
    >
      <span className="status-dot" aria-hidden="true" />
      <span className="status-label">{label}</span>
      {feed.connection === "connected" && label === "实时" ? (
        <span className="status-clock">{clock}</span>
      ) : null}
    </Link>
  );
}
