"use client";

import { useState } from "react";

import { fmtClock, fmtClockSeconds, fmtUptime } from "@/components/format";
import {
  providerLabel,
  providerModeLabel,
  providerRoleLabel,
  providerStateLabel,
  providerStateTone,
  reasonCodeLabel,
  runtimeStatusLabel,
  runtimeStatusTone,
} from "@/components/presentation";
import type { ProviderStatusData } from "@/lib/api";
import { useMarketFeed } from "@/lib/use-market-feed";

/**
 * 系统状态页：诊断用途，正常时保持安静，异常才提高视觉权重。
 * 数据全部来自既有只读 API（health / provider-status / news-provider-status / runtime-status），
 * 不新增接口、不伪造时间；缺失值显示 `—`。
 */

function toneClass(tone: string): string {
  switch (tone) {
    case "ok":
      return "dot-ok";
    case "warn":
      return "dot-warn";
    default:
      return "dot-off";
  }
}

function StateRow(props: {
  name: string;
  provider?: string | null;
  state?: string | null;
  error?: string | null;
}) {
  const [open, setOpen] = useState(false);
  const tone = providerStateTone(props.state);
  return (
    <li className="sys-row">
      <span className="sys-name">{props.name}</span>
      {props.provider ? <span className="sys-prov">{props.provider}</span> : null}
      <span className={`sys-state sys-state-${tone}`}>
        <span className={`dot ${toneClass(tone)}`} aria-hidden="true" />
        {providerStateLabel(props.state)}
      </span>
      {props.error ? (
        <button type="button" className="text-btn sys-detail-btn" onClick={() => setOpen((v) => !v)}>
          {open ? "收起" : "查看详情"}
        </button>
      ) : null}
      {props.error && open ? <p className="sys-error">{props.error}</p> : null}
    </li>
  );
}

function Metric(props: { name: string; value: string; detail?: string | null }) {
  return (
    <div className="metric-cell">
      <span className="metric-name">{props.name}</span>
      <span className="metric-value">{props.value}</span>
      {props.detail ? <span className="metric-detail">{props.detail}</span> : null}
    </div>
  );
}

const NO_DATA = "—";

export default function SystemStatusPage() {
  const feed = useMarketFeed();
  const runtime = feed.runtime;
  const search = feed.newsProvider?.search as ProviderStatusData | undefined;
  const flash = feed.newsProvider?.flash as ProviderStatusData | undefined;

  const allStates = [
    feed.provider?.state,
    search?.state,
    flash?.state,
    runtime?.quote.state,
  ].filter((s): s is string => Boolean(s));
  const troubled = allStates.some((s) =>
    ["unavailable", "closed", "degraded", "reconnecting", "starting"].includes(s),
  );
  const healthy = feed.connection === "connected" && !troubled;

  const quoteError = feed.provider?.last_error ?? runtime?.quote.last_error ?? null;
  const newsError = runtime?.news.last_error ?? search?.last_error ?? null;

  return (
    <div className="page-stack">
      <header className="page-head page-head-row">
        <div>
          <h1>系统状态</h1>
          <p className="sub">只读诊断 · 数据源与连接</p>
        </div>
        <span className={`sys-summary ${healthy ? "sys-summary-ok" : "sys-summary-warn"}`}>
          <span className={`dot ${healthy ? "dot-ok" : "dot-warn"}`} aria-hidden="true" />
          {healthy ? "系统运行正常" : "部分数据源需要关注"}
        </span>
      </header>

      <section className="panel panel-flat" aria-label="运行模式">
        <h2 className="panel-title">运行模式与数据源（M8.1）</h2>
        <p className="hint">
          当前模式：{providerModeLabel(feed.providerOverview?.mode)}。
          只有「已选中、健康且数据新鲜」的数据源才会让顶部显示「实时」；
          Mock、缺凭证、降级或 stale 一律显示对应受限文案。
        </p>
        {(feed.providerOverview?.providers ?? []).length === 0 ? (
          <p className="hint">
            未取到 provider 概览（/api/news-provider-status 不可用）；此时顶部按“数据部分受限”处理，
            不会显示「实时」。
          </p>
        ) : (
          <ul className="sys-list">
            {(feed.providerOverview?.providers ?? []).map((entry) => {
              const tone = runtimeStatusTone(entry.status);
              const reason = reasonCodeLabel(entry.reason_code);
              return (
                <li key={`${entry.role}-${entry.provider}`} className="sys-row prov-row">
                  <span className="sys-name">
                    {providerRoleLabel(entry.role)}
                    {entry.selected ? "" : "（未选择）"}
                  </span>
                  <span className="sys-prov">{providerLabel(entry.provider) ?? entry.provider}</span>
                  <span className={`badge badge-${tone}`}>
                    {runtimeStatusLabel(entry.status)}
                    {entry.stale && entry.status !== "not_selected" ? " · 数据偏旧" : ""}
                  </span>
                  <span className="sys-prov">
                    {entry.configured ? "凭证已配置" : "凭证未配置"}
                    {reason ? ` · ${reason}` : ""}
                  </span>
                  <span className="sys-prov">
                    {entry.last_success_at_utc
                      ? `最近成功 ${fmtClockSeconds(entry.last_success_at_utc)}`
                      : "本进程尚无成功记录"}
                  </span>
                </li>
              );
            })}
          </ul>
        )}
        {feed.runtime?.news.sync ? (
          <p className="hint">
            自选股新闻同步：
            {feed.runtime.news.sync.enabled ? "已启用" : "未启用（当前模式无云端新闻源）"} ·
            轮次 {feed.runtime.news.sync.rounds} · 写入 {feed.runtime.news.sync.written_total} 条 ·
            会话判定 {feed.runtime.news.sync.last_session}
            {feed.runtime.news.sync.last_round_at_utc
              ? ` · 最近一轮 ${fmtClockSeconds(feed.runtime.news.sync.last_round_at_utc)}`
              : ""}
          </p>
        ) : null}
      </section>

      <section className="panel panel-flat" aria-label="数据连接">
        <h2 className="panel-title">数据连接</h2>
        <ul className="sys-list">
          <StateRow
            name="行情"
            provider={providerLabel(feed.provider?.provider)}
            state={feed.provider?.state}
            error={quoteError}
          />
          <StateRow
            name="WebSocket"
            provider={providerLabel("ws")}
            state={
              feed.wsState === "open"
                ? "connected"
                : feed.wsState === "connecting"
                  ? "reconnecting"
                  : "unavailable"
            }
            error={feed.wsState === "closed" ? "连接已断开，正在自动重连" : null}
          />
          <StateRow
            name="新闻搜索"
            provider={providerLabel(search?.provider)}
            state={search?.state}
            error={search?.last_error ?? null}
          />
          <StateRow
            name="华尔街见闻"
            provider={providerLabel(flash?.provider)}
            state={flash?.state}
            error={flash?.last_error ?? null}
          />
        </ul>
      </section>

      <section className="panel panel-flat" aria-label="信息架构">
        <h2 className="panel-title">信息架构</h2>
        <div className="metric-grid">
          <Metric
            name="催化事件"
            value={String(feed.catalystEventCount)}
            detail="有可靠证据的现实事件"
          />
          <Metric
            name="进行中异动"
            value={String(feed.activeIncidentCount)}
            detail="ACTIVE Incident"
          />
          <Metric
            name="聚合接口"
            value={feed.aggregatesOk ? "正常" : "不可用"}
            detail="/api/incidents · /api/catalyst-events"
          />
        </div>
      </section>

      <section className="panel panel-flat" aria-label="运行指标">
        <h2 className="panel-title">运行指标</h2>
        {feed.runtimeUnavailable ? (
          <p className="hint">
            运行指标不可用（/api/runtime-status 无法访问）；数值不会用当前时间顶替，恢复后自动刷新。
          </p>
        ) : !runtime ? (
          <p className="hint">正在读取运行指标…</p>
        ) : (
          <div className="metric-grid">
            <Metric name="Uptime" value={fmtUptime(runtime.uptime_seconds)} />
            <Metric
              name="最后行情"
              value={runtime.quote.last_received_at_utc ? fmtClockSeconds(runtime.quote.last_received_at_utc) : NO_DATA}
              detail={runtime.quote.last_received_at_utc ? undefined : "尚未收到行情"}
            />
            <Metric
              name="最近调查"
              value={
                runtime.news.last_investigation_finished_at_utc
                  ? fmtClockSeconds(runtime.news.last_investigation_finished_at_utc)
                  : NO_DATA
              }
            />
            <Metric
              name="调查队列"
              value={`${runtime.news.queue_size} / ${runtime.news.queue_capacity}`}
              detail={`overflow ${runtime.news.overflow_count}`}
            />
            <Metric
              name="WebSocket"
              value={`${runtime.websocket.connected_clients} 客户端`}
              detail={`丢弃 ${runtime.websocket.dropped_messages}`}
            />
            <Metric
              name="最近结果数"
              value={
                runtime.news.last_result_count === null
                  ? NO_DATA
                  : String(runtime.news.last_result_count)
              }
              detail={
                runtime.news.last_usable_news_at_utc
                  ? `最后可用 ${fmtClock(runtime.news.last_usable_news_at_utc)}`
                  : undefined
              }
            />
            <Metric name="最近错误" value={newsError ? "有" : "0"} detail={newsError ?? undefined} />
            <Metric
              name="状态快照"
              value={fmtClockSeconds(runtime.generated_at_utc)}
              detail="本机时间"
            />
          </div>
        )}
      </section>

      <section className="panel panel-flat" aria-label="说明">
        <h2 className="panel-title">说明</h2>
        <ul className="sys-notes">
          <li>行情与新闻来自后端真实 provider 状态；降级/不可用时如实显示，不会静默回退。</li>
          <li>PWA / Web Push 尚未开启；本页只读，不提供阈值编辑或凭证输入。</li>
        </ul>
      </section>

      {feed.reconnectAttempt > 0 ? (
        <p className="hint">WebSocket 自动重连：第 {feed.reconnectAttempt} 次</p>
      ) : null}
    </div>
  );
}
