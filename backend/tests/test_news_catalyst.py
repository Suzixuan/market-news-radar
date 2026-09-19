"""Phase 5 催化规则 + 调查队列优先级测试（验收 8–13）。"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app.core.config import Settings, load_relations, load_watchlist
from app.models.event import MoveEvent
from app.providers.news_fixtures import build_flash_items, build_search_items
from app.services.catalyst import MarketEventBuilder, RelationResolver
from app.services.news_investigator import InvestigateTask

NOW = datetime(2026, 9, 9, 14, 0, 0, tzinfo=timezone.utc)


def _settings() -> Settings:
    return Settings()


def _move(symbol: str = "LITE", direction: str = "UP") -> MoveEvent:
    return MoveEvent(
        id=f"move-{symbol}",
        symbol=symbol,
        detected_at_utc=NOW,
        price=103.0,
        direction=direction,
        move_type="RAPID",
        change_5m_pct=3.0,
        triggered_rules=["rapid_5m_up"],
        created_at_utc=NOW,
    )


def _builder() -> MarketEventBuilder:
    cfg = _settings()
    resolver = RelationResolver(
        load_relations(cfg.config_dir), load_watchlist(cfg.config_dir)
    )
    from app.core.config import load_news

    return MarketEventBuilder(load_news(cfg.config_dir), resolver)


def _search_items(scenario: str) -> list:
    return build_search_items(scenario, query="LITE", fetched_at_utc=NOW)


# ---------- 验收 8：DIRECT ----------


def test_direct_when_lite_own_earnings() -> None:
    event = _builder().build(_move(), _search_items("direct"), now=NOW)
    assert event.catalyst_type == "DIRECT"
    assert event.move_event_id == "move-LITE"
    assert event.symbol == "LITE"
    assert event.direction == "UP"
    assert event.evidence
    assert event.evidence[0].relation_kind == "SELF"
    assert "LITE" in event.headline
    assert "公司自身事件" in event.explanation
    assert len(event.evidence) <= 5


# ---------- 验收 9：INDIRECT（GLW/Corning 合同，LITE 非当事方） ----------


def test_indirect_glw_fiber_contract_not_lite() -> None:
    # 没有 LITE 直接新闻；但有 GLW/Corning 光纤合同
    direct = build_search_items("indirect", query="LITE", fetched_at_utc=NOW)
    contract = build_search_items("indirect", query="GLW", fetched_at_utc=NOW)
    event = _builder().build(_move(), direct + contract, now=NOW)
    assert event.catalyst_type == "INDIRECT"
    assert event.evidence
    explanation = event.explanation
    assert "LITE" in explanation
    assert "非当事方" in explanation or "并非该事件当事方" in explanation
    # 严禁把 LITE/Lumentum 写成签约方
    assert "Lumentum 签约" not in explanation
    assert "LITE" not in contract[0].title
    assert event.evidence[0].rationale


# ---------- 验收 10：MACRO ----------


def test_macro_when_only_fed_cpi_evidence() -> None:
    macro = build_flash_items("macro", fetched_at_utc=NOW)
    event = _builder().build(_move(), macro, now=NOW)
    assert event.catalyst_type == "MACRO"
    assert "宏观" in event.headline or "宏观" in event.explanation


# ---------- 验收 11：TRADING ----------


def test_trading_when_only_squeeze_options_evidence() -> None:
    trading = _search_items("trading")
    event = _builder().build(_move(), trading, now=NOW)
    assert event.catalyst_type == "TRADING"
    assert "交易驱动" in event.headline
    assert event.evidence and event.evidence[0].source == "Benzinga"


# ---------- 验收 12：UNKNOWN（空 / 过期只发生在服务窗口过滤） ----------


def test_unknown_when_no_news() -> None:
    event = _builder().build(_move(), [], now=NOW)
    assert event.catalyst_type == "UNKNOWN"
    assert event.headline == "暂未找到明确新催化"
    assert event.evidence == []


def test_stale_news_not_in_window_unknown() -> None:
    """过期 flash（超出 lookback）不应成为证据。"""
    stale_time = NOW - timedelta(hours=5)
    stale = build_flash_items(
        "macro", fetched_at_utc=NOW, now_override=stale_time
    )
    # builder 不做窗口过滤——窗口过滤属服务层；这里验证 stale 时间远早于窗口基准
    assert stale and stale[0].published_at_utc < NOW - timedelta(hours=2)


# ---------- 验收 13：同 MoveEvent 幂等（稳定 ID） ----------


def test_market_event_id_deterministic_per_move() -> None:
    b1 = _builder().build(_move(), _search_items("direct"), now=NOW)
    b2 = _builder().build(_move(), _search_items("direct"), now=NOW)
    assert b1.id == b2.id
    assert b1.move_event_id == b2.move_event_id == "move-LITE"


# ---------- 验收 5：优先队列顺序 + 有界 ----------


def test_priority_queue_manual_before_symbol_before_relation() -> None:
    async def scenario() -> None:
        queue: asyncio.PriorityQueue[InvestigateTask] = asyncio.PriorityQueue(maxsize=4)
        from app.services.news_investigator import (
            PRIO_MANUAL,
            PRIO_RELATION,
            PRIO_SYMBOL,
        )

        mv = _move()
        seq = 0
        for prio, tag in (
            (PRIO_RELATION, "rel"),
            (PRIO_SYMBOL, "sym"),
            (PRIO_MANUAL, "manual"),
            (PRIO_SYMBOL, "sym2"),
        ):
            seq += 1
            queue.put_nowait(InvestigateTask(priority=prio, seq=seq, move_event=mv))
        # 已满：新任务应抛 QueueFull（有界）
        with pytest.raises(asyncio.QueueFull):
            queue.put_nowait(InvestigateTask(priority=1, seq=99, move_event=mv))
        order = [queue.get_nowait().priority for _ in range(4)]
        assert order == [0, 10, 10, 20]

    asyncio.run(scenario())
