"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";

import { EmptyState, InlineError } from "@/components/status";
import {
  directionSign,
  fmtClockSeconds,
  fmtPct,
  fmtPrice,
  fmtTradeTime,
  safeExternalUrl,
} from "@/components/format";
import {
  catalystBadge,
  catalystTone,
  isInformativeCatalyst,
  moveRulesLabel,
  moveSummary,
  moveTypeLabel,
  QUOTE_UNAVAILABLE_LABEL,
  relationLabel,
} from "@/components/presentation";
import {
  fetchMarketEvent,
  fetchQuotes,
  type MarketEventData,
  type MarketEventDetailResponse,
  type MoveEventData,
  type QuoteRow,
} from "@/lib/api";

type LoadState = "loading" | "ok" | "notfound" | "error";

interface TimelineNode {
  at: string;
  label: string;
  detail?: string;
}

export default function EventDetailPage(props: { id: string }) {
  const [state, setState] = useState<LoadState>("loading");
  const [detail, setDetail] = useState<MarketEventDetailResponse | null>(null);
  const [quote, setQuote] = useState<QuoteRow | null>(null);
  const [retryTick, setRetryTick] = useState(0);

  const load = useCallback(async () => {
    setState("loading");
    try {
      const data = await fetchMarketEvent(props.id);
      setDetail(data);
      setState("ok");
      try {
        const rows = await fetchQuotes();
        setQuote(rows.find((r) => r.symbol === data.market_event.symbol) ?? null);
      } catch {
        /* quote 可选降级：详情仍可阅读 */
      }
    } catch (err) {
      const http = err instanceof Error && /HTTP 404/.test(err.message);
      setState(http ? "notfound" : "error");
    }
  }, [props.id]);

  useEffect(() => {
    const timer = setTimeout(() => {
      void load();
    }, 0);
    return () => clearTimeout(timer);
  }, [load, retryTick]);

  const retry = () => setRetryTick((t) => t + 1);

  if (state === "loading" && !detail) {
    return <EmptyState text="加载中…" />;
  }
  if (state === "notfound") {
    return (
      <div className="page-stack">
        <EmptyState text="未找到该事件（已删除或关联异动缺失）" />
        <Link className="text-btn" href="/">
          ← 返回 Moving Now
        </Link>
      </div>
    );
  }
  if (state === "error" || !detail) {
    return (
      <div className="page-stack">
        <InlineError text="无法加载事件详情" onRetry={retry} />
        <Link className="text-btn" href="/">
          ← 返回 Moving Now
        </Link>
      </div>
    );
  }

  return <EventDetailLoaded detail={detail} quote={quote} />;
}

function EventDetailLoaded(props: { detail: MarketEventDetailResponse; quote: QuoteRow | null }) {
  const { detail, quote } = props;
  const event: MarketEventData = detail.market_event;
  const move: MoveEventData = detail.move_event;
  const quoteData = quote?.quote ?? null;
  const change = quote?.change_day_pct ?? null;
  const informative = isInformativeCatalyst(event.catalyst_type);
  const nodes = buildTimeline(event, move);

  return (
    <div className="page-stack">
      <header className="page-head">
        <Link className="text-btn" href="/">
          ← Moving Now
        </Link>
        <div className="detail-head">
          <h1 className="detail-title">{event.symbol}</h1>
          <span className={`detail-chg ${directionSign(event.direction)}`}>
            {quoteData ? fmtPct(change) : QUOTE_UNAVAILABLE_LABEL}
          </span>
          <span className={`badge badge-${catalystTone(event.catalyst_type)}`}>
            {catalystBadge(event.catalyst_type)}
          </span>
        </div>
        <p className="sub">
          {quoteData ? fmtPrice(quoteData.last_price) : QUOTE_UNAVAILABLE_LABEL} ·{" "}
          {moveSummary(move)} · {fmtTradeTime(event.created_at_utc)}
        </p>
      </header>

      <section className="panel panel-flat" aria-label="发生了什么">
        <h2 className="panel-title">发生了什么</h2>
        <div className="kv-grid">
          <div className="kv">
            <span className="kv-key">当前价格</span>
            <span className="kv-value">
              {quoteData ? fmtPrice(quoteData.last_price) : QUOTE_UNAVAILABLE_LABEL}
            </span>
          </div>
          <div className="kv">
            <span className="kv-key">当日涨跌</span>
            <span className={`kv-value ${directionSign(event.direction)}`}>
              {quoteData ? fmtPct(change) : "—"}
            </span>
          </div>
          <div className="kv">
            <span className="kv-key">异动类型</span>
            <span className="kv-value">{moveTypeLabel(move.move_type) ?? "价格异动"}</span>
          </div>
          <div className="kv">
            <span className="kv-key">触发条件</span>
            <span className="kv-value">{moveRulesLabel(move.triggered_rules)}</span>
          </div>
          <div className="kv">
            <span className="kv-key">检测价</span>
            <span className="kv-value">{fmtPrice(move.price)}</span>
          </div>
          <div className="kv">
            <span className="kv-key">检测时间</span>
            <span className="kv-value">{fmtTradeTime(move.detected_at_utc)}</span>
          </div>
        </div>
      </section>

      <section className="panel panel-flat" aria-label="为什么可能相关">
        <h2 className="panel-title">为什么可能相关</h2>
        <p className={informative ? "bigline" : "bigline bigline-quiet"}>{event.headline}</p>
        <p className="body">{event.explanation}</p>
        {event.catalyst_type === "INDIRECT" ? (
          <p className="caution">该结论为行业/同行相关，目标公司并非新闻直接当事方。</p>
        ) : null}
      </section>

      <section className="panel panel-flat" aria-label="时间线">
        <h2 className="panel-title">时间线</h2>
        <ul className="timeline">
          {nodes.map((node, i) => (
            <li key={`${node.at}-${i}`} className="tl-item">
              <time dateTime={node.at}>{fmtTradeTime(node.at)}</time>
              <span className="tl-label">{node.label}</span>
              {node.detail ? <span className="tl-detail">{node.detail}</span> : null}
            </li>
          ))}
        </ul>
        <p className="hint">时间线只包含事件、解释与新闻的真实时间点；系统未保存逐笔价格历史。</p>
      </section>

      <section className="panel panel-flat" aria-label="证据">
        <h2 className="panel-title">证据（最多 5 条）</h2>
        {event.evidence.length === 0 ? (
          <p className="hint">该事件没有可用证据。</p>
        ) : (
          <ul className="evidence-list">
            {event.evidence.map((item) => {
              const url = safeExternalUrl(item.url);
              return (
                <li key={item.news_id} className="evidence-item">
                  <header>
                    <span className="ev-source">{item.source}</span>
                    <span className="ev-time">{fmtTradeTime(item.published_at_utc)}</span>
                  </header>
                  <p className="ev-title">{item.title}</p>
                  <p className="ev-rel">{relationLabel(item.relation_kind)}</p>
                  <p className="ev-why">{item.rationale}</p>
                  {url ? (
                    <a className="text-btn" href={url} target="_blank" rel="noopener noreferrer">
                      打开来源 ↗
                    </a>
                  ) : null}
                </li>
              );
            })}
          </ul>
        )}
      </section>

      <footer className="page-foot">
        <p className="hint">解释更新时间 {fmtClockSeconds(event.updated_at_utc)}</p>
      </footer>
    </div>
  );
}

function buildTimeline(event: MarketEventData, move: MoveEventData): TimelineNode[] {
  const nodes: TimelineNode[] = [
    { at: move.detected_at_utc, label: "异动检测", detail: moveSummary(move) },
    { at: event.created_at_utc, label: "解释生成" },
  ];
  if (event.updated_at_utc && event.updated_at_utc !== event.created_at_utc) {
    nodes.push({ at: event.updated_at_utc, label: "解释更新" });
  }
  for (const ev of event.evidence) {
    nodes.push({
      at: ev.published_at_utc,
      label: "新闻发布",
      detail: `${ev.source} · ${ev.title.slice(0, 60)}`,
    });
  }
  return nodes.sort((a, b) => (a.at > b.at ? 1 : -1));
}
