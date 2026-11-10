"use client";

import Link from "next/link";
import { useMemo, useState } from "react";

import { EmptyState } from "@/components/status";
import { fmtClockSeconds, fmtPct, fmtTradeTime, percentSign } from "@/components/format";
import {
  incidentLifecycleLabel,
  incidentStatusLabel,
  incidentStatusTone,
  moveRulesLabel,
  moveTypeLabel,
} from "@/components/presentation";
import { fetchIncident, type IncidentData } from "@/lib/api";
import { useMarketFeed } from "@/lib/use-market-feed";

/**
 * `/moves` 异动列表：一行一个当前 Incident（同 ticker 只出现一次）。
 * - 无催化：行内展开详情（触发历史来自 `/api/incidents/{id}`），不打开空白原因页；
 * - 已找到催化：直接进入对应 CatalystEvent 详情。
 */

function IncidentRow(props: { incident: IncidentData }) {
  const { incident } = props;
  const [open, setOpen] = useState(false);
  const [detail, setDetail] = useState<Awaited<ReturnType<typeof fetchIncident>> | null>(null);
  const [detailError, setDetailError] = useState(false);
  const [loading, setLoading] = useState(false);

  const toggle = async () => {
    const next = !open;
    setOpen(next);
    if (!next || detail !== null || loading) return;
    setLoading(true);
    setDetailError(false);
    try {
      setDetail(await fetchIncident(incident.id));
    } catch {
      setDetailError(true);
    } finally {
      setLoading(false);
    }
  };

  const changeSign = percentSign(incident.latest_change_pct);

  return (
    <li className={open ? "incident-row incident-row-open" : "incident-row"}>
      <div className="ir-main">
        <span className="ir-symbol">{incident.symbol}</span>
        <span className={`ir-change ${changeSign}`}>
          {fmtPct(incident.latest_change_pct)}
          <span className="ir-arrow" aria-hidden="true">
            {incident.direction === "UP" ? "↑" : "↓"}
          </span>
        </span>
        <span className="ir-count">{incident.trigger_count} 次触发</span>
        <span className="ir-types">
          {incident.trigger_types.map((t) => moveTypeLabel(t) ?? "价格异动").join(" · ")}
        </span>
        <span className="ir-window">
          {fmtTradeTime(incident.first_detected_at_utc)} → {fmtTradeTime(incident.last_detected_at_utc)}
        </span>
        <span className={`badge badge-${incidentStatusTone(incident.investigation_status)}`}>
          {incidentStatusLabel(incident.investigation_status)}
        </span>
        <span className="ir-actions">
          {incident.catalyst_event_id ? (
            <Link className="text-btn" href={`/events/${encodeURIComponent(incident.catalyst_event_id)}`}>
              查看催化 →
            </Link>
          ) : (
            <button type="button" className="text-btn" onClick={toggle} aria-expanded={open}>
              {open ? "收起" : "展开详情"}
            </button>
          )}
        </span>
      </div>

      {open && !incident.catalyst_event_id ? (
        <div className="ir-detail">
          {loading ? <p className="hint">加载触发历史…</p> : null}
          {detailError ? <p className="hint">触发历史暂不可用。</p> : null}
          {detail ? (
            <>
              <p className="hint">
                生命周期：{incidentLifecycleLabel(detail.incident.lifecycle_status)} · 最新价{" "}
                {detail.incident.latest_price.toFixed(2)} · 更新 {fmtClockSeconds(detail.incident.updated_at_utc)}
              </p>
              <ul className="ir-history">
                {detail.move_events.map((move) => (
                  <li key={move.id}>
                    <time dateTime={move.detected_at_utc}>{fmtTradeTime(move.detected_at_utc)}</time>
                    <span>{moveRulesLabel(move.triggered_rules)}</span>
                    <span className="ir-history-price">${move.price.toFixed(2)}</span>
                    <span className={`${move.direction === "UP" ? "pos" : "neg"}`}>
                      {fmtPct(move.change_5m_pct ?? move.change_day_pct)}
                    </span>
                  </li>
                ))}
              </ul>
              <p className="hint">该异动暂未找到可靠催化；证据不足时不会生成原因。</p>
            </>
          ) : null}
        </div>
      ) : null}
    </li>
  );
}

export default function MovesPage() {
  const feed = useMarketFeed();
  const [onlyActive, setOnlyActive] = useState(true);

  const rows = useMemo(() => {
    const list = feed.incidents;
    const filtered = onlyActive ? list.filter((i) => i.lifecycle_status === "ACTIVE") : list;
    return filtered
      .slice()
      .sort((a, b) => (a.last_detected_at_utc < b.last_detected_at_utc ? 1 : -1));
  }, [feed.incidents, onlyActive]);

  return (
    <div className="page-stack">
      <header className="page-head page-head-row">
        <div>
          <h1>异动</h1>
          <p className="sub">当前异动调查 · 同 ticker 只显示一条</p>
        </div>
        <div className="head-meta">
          <span className="head-count">
            {feed.activeIncidentCount} 个进行中
            {feed.incidents.length > feed.activeIncidentCount
              ? ` · 共 ${feed.incidents.length} 条`
              : ""}
          </span>
          <div className="filter-group" role="group" aria-label="异动筛选">
            <button
              type="button"
              className={onlyActive ? "filter-btn filter-btn-active" : "filter-btn"}
              aria-pressed={onlyActive}
              onClick={() => setOnlyActive(true)}
            >
              进行中
            </button>
            <button
              type="button"
              className={!onlyActive ? "filter-btn filter-btn-active" : "filter-btn"}
              aria-pressed={!onlyActive}
              onClick={() => setOnlyActive(false)}
            >
              全部
            </button>
          </div>
        </div>
      </header>

      {!feed.loaded && rows.length === 0 ? (
        <EmptyState text="加载中…" />
      ) : rows.length === 0 ? (
        <EmptyState text="当前没有进行中的异动" />
      ) : (
        <ul className="incident-list" aria-label="异动列表">
          {rows.map((incident) => (
            <IncidentRow key={incident.id} incident={incident} />
          ))}
        </ul>
      )}

      {!feed.aggregatesOk ? (
        <p className="hint">
          聚合数据暂不可用，<Link href="/system">查看系统状态</Link>。
        </p>
      ) : null}
    </div>
  );
}
