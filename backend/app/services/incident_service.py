"""IncidentService（M7 信息架构核心）。

职责：
1. **聚合**：把 raw MoveEvent 聚合成用户可见 Incident（同 ticker、同方向、窗口内连续触发）；
2. **关联**：把调查结果写回 Incident 的调查状态；有效催化时按现有 NewsDeduper 的簇规则
   形成/复用 CatalystEvent，并建立 catalyst_event_news / catalyst_event_symbols 关系。

硬约束：
- 不改 MoveDetector 阈值与规则，不删除/覆盖任何 MoveEvent、NewsItem 历史；
- 同一个 MoveEvent 只能计入一个 Incident 一次（关系表唯一约束 + 幂等检查）；
- UNKNOWN / 证据为空不创建 CatalystEvent；
- 时间损坏或缺失的来源时间明确跳过，绝不用当前时间替代。
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from app.core.config import NewsConfig
from app.core.time import utc_now
from app.db.database import (
    catalyst_event_ids_for_news,
    get_active_incident,
    get_catalyst_event_by_id,
    get_incident_by_id,
    incident_for_move_event,
    insert_catalyst_event,
    insert_incident,
    link_catalyst_event_news,
    link_catalyst_event_symbol,
    link_move_event_to_incident,
    list_catalyst_event_news_ids,
    list_catalyst_event_symbols,
    touch_catalyst_event,
    update_incident,
)
from app.models.catalyst_event import CatalystEvent, stable_catalyst_event_id
from app.models.event import MoveEvent
from app.models.incident import Incident, pick_latest_change
from app.models.market_event import MarketEvent
from app.models.news import NewsItem
from app.services.news_deduper import NewsDeduper

logger = logging.getLogger("mnr.incidents")

DEFAULT_INCIDENT_TIMEOUT_MINUTES = 30.0


def _stable_incident_id(move_event_id: str) -> str:
    digest = hashlib.sha256(f"incident:{move_event_id}".encode("utf-8")).hexdigest()
    return f"inc_{digest[:32]}"


class IncidentService:
    def __init__(
        self,
        *,
        db_path,
        news_config: NewsConfig,
        timeout_minutes: float | None = None,
        deduper: NewsDeduper | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.db_path = db_path
        self.config = news_config
        minutes = (
            float(timeout_minutes)
            if timeout_minutes is not None
            else float(getattr(news_config, "incident_timeout_minutes", DEFAULT_INCIDENT_TIMEOUT_MINUTES))
        )
        if minutes <= 0:
            raise ValueError("incident_timeout_minutes 必须大于 0")
        self.timeout = timedelta(minutes=minutes)
        self.deduper = deduper or NewsDeduper(float(news_config.dedup_similarity))
        self._clock = clock or utc_now

    # ---------- 1) MoveEvent -> Incident ----------

    def ingest_move_event(self, move: MoveEvent) -> Incident | None:
        """聚合入口（幂等）：返回该 MoveEvent 所属的 Incident。"""
        existing = incident_for_move_event(self.db_path, move.id)
        if existing is not None:
            return existing  # 重放/重复处理：不重复计数，不新建

        active = get_active_incident(self.db_path, move.symbol)
        if active is not None:
            same_direction = active.direction == move.direction
            delta = move.detected_at_utc - active.last_detected_at_utc
            if same_direction and (-self.timeout) <= delta <= self.timeout:
                return self._merge_into(active, move)
            if delta < -self.timeout:
                # 迟到的历史事件：不隶属当前 ACTIVE，也不允许出现第二个 ACTIVE
                return self._create(move, lifecycle_status="CLOSED")
            self._close(active)

        return self._create(move)

    def _merge_into(self, active: Incident, move: MoveEvent) -> Incident:
        linked = link_move_event_to_incident(
            self.db_path,
            incident_id=active.id,
            move_event_id=move.id,
            created_at_utc=self._clock().isoformat(timespec="seconds"),
        )
        if not linked:
            # 并发下已被其他处理器挂载：返回当前真实状态，绝不重复计数
            latest = get_incident_by_id(self.db_path, active.id)
            return latest or active

        trigger_types = list(active.trigger_types)
        if move.move_type not in trigger_types:
            trigger_types.append(move.move_type)
        updated = active.model_copy(
            update={
                "first_detected_at_utc": min(active.first_detected_at_utc, move.detected_at_utc),
                "last_detected_at_utc": max(active.last_detected_at_utc, move.detected_at_utc),
                "latest_price": move.price,
                "latest_change_pct": pick_latest_change(move),
                "trigger_count": int(active.trigger_count) + 1,
                "trigger_types": trigger_types,
                "updated_at_utc": self._clock(),
            }
        )
        update_incident(self.db_path, updated)
        return updated

    def _close(self, incident: Incident) -> Incident:
        closed = incident.model_copy(
            update={
                "lifecycle_status": "CLOSED",
                "updated_at_utc": self._clock(),
            }
        )
        update_incident(self.db_path, closed)
        return closed

    def _create(self, move: MoveEvent, *, lifecycle_status: str = "ACTIVE") -> Incident:
        incident = Incident(
            id=_stable_incident_id(move.id),
            symbol=move.symbol.upper(),
            direction=move.direction,
            first_detected_at_utc=move.detected_at_utc,
            last_detected_at_utc=move.detected_at_utc,
            latest_price=move.price,
            latest_change_pct=pick_latest_change(move),
            trigger_count=1,
            trigger_types=[move.move_type],
            lifecycle_status=lifecycle_status,  # type: ignore[arg-type]
            investigation_status="INVESTIGATING",
            catalyst_event_id=None,
            created_at_utc=self._clock(),
            updated_at_utc=self._clock(),
        )
        insert_incident(self.db_path, incident)
        link_move_event_to_incident(
            self.db_path,
            incident_id=incident.id,
            move_event_id=move.id,
            created_at_utc=self._clock().isoformat(timespec="seconds"),
        )
        return incident

    # ---------- 2) 调查结果 -> Incident 状态 + CatalystEvent ----------

    def apply_investigation_result(
        self,
        *,
        move: MoveEvent,
        market_event: MarketEvent,
        news_items: list[NewsItem],
    ) -> Incident | None:
        """把一次调查的真实结果写回 Incident，并在有可靠证据时形成/关联 CatalystEvent。"""
        incident = incident_for_move_event(self.db_path, move.id)
        if incident is None:
            incident = self.ingest_move_event(move)
        if incident is None:
            return None

        evidence_ids = {ref.news_id for ref in market_event.evidence}
        reliable = [item for item in news_items if item.id in evidence_ids]
        if market_event.catalyst_type == "UNKNOWN" or not reliable:
            updated = incident.model_copy(
                update={
                    "investigation_status": "NO_CATALYST",
                    "updated_at_utc": self._clock(),
                }
            )
            update_incident(self.db_path, updated)
            return updated

        catalyst_event = self.link_catalyst_event(
            market_event=market_event, reliable=reliable, incident=incident
        )
        if catalyst_event is None:
            updated = incident.model_copy(
                update={
                    "investigation_status": "NO_CATALYST",
                    "updated_at_utc": self._clock(),
                }
            )
            update_incident(self.db_path, updated)
            return updated

        updated = incident.model_copy(
            update={
                "investigation_status": "CATALYST_FOUND",
                "catalyst_event_id": catalyst_event.id,
                "updated_at_utc": self._clock(),
            }
        )
        update_incident(self.db_path, updated)
        return updated

    # ---------- CatalystEvent 形成 / 复用 ----------

    def link_catalyst_event(
        self,
        *,
        market_event: MarketEvent,
        reliable: list[NewsItem],
        incident: Incident | None = None,
    ) -> CatalystEvent | None:
        """按 NewsDeduper 的簇规则形成或复用 CatalystEvent（跨批次/跨 ticker 幂等）。

        关联 symbol 时把“该 Incident 当时”的影响快照（latest_change_pct /
        last_detected_at_utc）冻结进 catalyst_event_symbols；源值为空则保持 NULL。
        """
        impact_change = incident.latest_change_pct if incident is not None else None
        impact_at = (
            incident.last_detected_at_utc.isoformat(timespec="seconds")
            if incident is not None and incident.last_detected_at_utc is not None
            else None
        )
        if market_event.catalyst_type == "UNKNOWN" or not reliable:
            return None
        now = self._clock()
        clusters = self.deduper.cluster(reliable)
        chosen: CatalystEvent | None = None
        for cluster in clusters:
            member_ids = [item.id for item in cluster.members]
            existing_ids = catalyst_event_ids_for_news(self.db_path, member_ids)
            earliest = min(item.published_at_utc for item in cluster.members)
            if existing_ids:
                event = get_catalyst_event_by_id(self.db_path, existing_ids[0])
                if event is None:
                    continue
                for news_id in member_ids:
                    link_catalyst_event_news(
                        self.db_path,
                        catalyst_event_id=event.id,
                        news_item_id=news_id,
                        created_at_utc=now.isoformat(timespec="seconds"),
                    )
                link_catalyst_event_symbol(
                    self.db_path,
                    catalyst_event_id=event.id,
                    symbol=market_event.symbol,
                    created_at_utc=now.isoformat(timespec="seconds"),
                    impact_change_pct=impact_change,
                    impact_observed_at_utc=impact_at,
                )
                touch_catalyst_event(
                    self.db_path,
                    event.id,
                    published_at_utc=earliest.isoformat(timespec="seconds"),
                    updated_at_utc=now.isoformat(timespec="seconds"),
                )
                refreshed = get_catalyst_event_by_id(self.db_path, event.id) or event
                chosen = chosen or refreshed
                continue

            event_id = stable_catalyst_event_id(member_ids)
            candidate = CatalystEvent(
                id=event_id,
                headline=cluster.representative.title,
                summary=self._summary(market_event, cluster.members),
                event_type=market_event.catalyst_type,  # 只可能是有效类型
                published_at_utc=earliest,
                created_at_utc=now,
                updated_at_utc=now,
            )
            insert_catalyst_event(self.db_path, candidate)
            stored = get_catalyst_event_by_id(self.db_path, event_id) or candidate
            for news_id in member_ids:
                link_catalyst_event_news(
                    self.db_path,
                    catalyst_event_id=stored.id,
                    news_item_id=news_id,
                    created_at_utc=now.isoformat(timespec="seconds"),
                )
            link_catalyst_event_symbol(
                self.db_path,
                catalyst_event_id=stored.id,
                symbol=market_event.symbol,
                created_at_utc=now.isoformat(timespec="seconds"),
                impact_change_pct=impact_change,
                impact_observed_at_utc=impact_at,
            )
            chosen = chosen or stored
        return chosen

    @staticmethod
    def _summary(market_event: MarketEvent, members: list[NewsItem]) -> str:
        """Build a cluster-local summary so headline A cannot reuse explanation B."""
        representative = min(members, key=lambda item: (item.published_at_utc, item.id))
        sources: list[str] = []
        for item in members:
            name = (item.source or "").strip()
            if name and name not in sources:
                sources.append(name)
        source_text = " · ".join(sources[:5])
        return (
            f"{representative.title}（来源：{source_text}）"
            if source_text
            else representative.title
        )

    # ---------- 读取（API 组装用） ----------

    def catalyst_event_detail(self, catalyst_event_id: str) -> dict | None:
        event = get_catalyst_event_by_id(self.db_path, catalyst_event_id)
        if event is None:
            return None
        news_ids = list_catalyst_event_news_ids(self.db_path, event.id)
        return {
            "catalyst_event": event.as_json(),
            "news_item_ids": news_ids,
            "symbols": list_catalyst_event_symbols(self.db_path, event.id),
            "incident_ids": [
                incident.id
                for incident in self._incidents_for(event.id)
            ],
        }

    def _incidents_for(self, catalyst_event_id: str) -> list[Incident]:
        from app.db.database import incidents_for_catalyst_event

        return incidents_for_catalyst_event(self.db_path, catalyst_event_id)
