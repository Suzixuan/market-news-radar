"""RelationResolver + 催化判定 + MarketEventBuilder（Phase 5）。

规则优先级（第一条满足即返回）：
DIRECT -> INDIRECT -> MACRO -> TRADING -> UNKNOWN。
- 相关性 ≠ 因果；解释不得编造当事方/因果。
- direction 只来自 MoveEvent，新闻不能改写价格事实。
- evidence ≤ max_evidence_items；UNKNOWN 可为 []；relevance 不对外。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime

from app.core.config import NewsConfig, RelationsConfig, WatchlistConfig
from app.core.time import utc_now
from app.models.event import MoveEvent
from app.models.market_event import (
    CatalystType,
    EvidenceRef,
    MarketEvent,
    RelationKind,
)
from app.models.news import NewsItem
from app.services.explanation import TemplateExplanationProvider
from app.services.market_keywords import (
    has_company_event_word,
    has_macro_marker,
    has_trading_marker,
    keyword_in,
    tokens,
)
from app.services.news_ranker import sort_items
from app.services.ticker_news_relevance import TickerNewsRelevanceService


@dataclass
class _Context:
    symbol: str
    aliases: list[str]
    peer_symbols: set[str]
    sector_members: set[str]
    sector_keywords: list[str]
    names: dict[str, str]


class RelationResolver:
    """把 NewsItem 解析为相对目标的 RelationKind。"""

    def __init__(
        self,
        relations: RelationsConfig,
        watchlist: WatchlistConfig,
    ) -> None:
        self.relations = relations
        self.watchlist = watchlist
        self._all_symbols: set[str] = set()
        for symbols in watchlist.groups.values():
            self._all_symbols.update(s.upper() for s in symbols)
        self._relevance = TickerNewsRelevanceService(watchlist, relations)

    def context_for(self, symbol: str) -> _Context:
        symbol = symbol.upper()
        details = self.watchlist.symbol_details.get(symbol, {})
        aliases = [str(symbol)]
        if isinstance(details, dict):
            company = str(details.get("company") or "").strip()
            if company:
                aliases.append(company)
            raw_aliases = details.get("aliases") or []
            aliases.extend(str(a) for a in raw_aliases if a)
        peer_symbols = {s.upper() for s in self.relations.peers.get(symbol, [])}
        sector_members: set[str] = set()
        sector_keywords: list[str] = []
        names: dict[str, str] = {}
        for entry_symbol, entry in self.watchlist.symbol_details.items():
            if isinstance(entry, dict) and entry.get("company"):
                names[entry_symbol.upper()] = str(entry["company"])
        for sector, info in self.relations.sectors.items():
            if not isinstance(info, dict):
                continue
            symbols = [s.upper() for s in info.get("symbols", [])]
            if symbol in symbols:
                sector_members.update(symbols)
                sector_keywords.extend(str(k) for k in info.get("keywords", []))
        sector_members.discard(symbol)
        return _Context(
            symbol=symbol,
            aliases=[a for a in aliases if a],
            peer_symbols=peer_symbols,
            sector_members=sector_members,
            sector_keywords=sector_keywords,
            names=names,
        )

    def kind(self, item: NewsItem, symbol: str) -> RelationKind | None:
        ctx = self.context_for(symbol)
        text = f"{item.title} {item.raw_text or ''}"
        text_tokens = tokens(text)
        related = {s.upper() for s in item.related_symbols}
        presentation = self._relevance.classify(item, symbol)
        # Provider relation alone is not SELF.  Presentation DIRECT is the
        # only path to a ticker-specific direct catalyst.
        if presentation.classification == "DIRECT":
            return "SELF"
        matched_tickers = (related | (text_tokens & self._all_symbols)) - {symbol}
        if presentation.classification == "RELATED" and matched_tickers & ctx.peer_symbols:
            return "PEER"
        if presentation.classification == "RELATED" and matched_tickers & ctx.sector_members:
            return "SECTOR"
        if presentation.classification == "RELATED" and ctx.sector_keywords and any(
            kw and keyword_in(text, kw) for kw in ctx.sector_keywords
        ):
            return "SECTOR"
        if has_macro_marker(item.title, item.raw_text):
            return "MACRO"
        if has_trading_marker(item.title, item.raw_text):
            return "TRADING"
        return None


class MarketEventBuilder:
    """催化判定 + evidence 选取 + 文本生成 + MarketEvent 构造。"""

    def __init__(
        self,
        config: NewsConfig,
        resolver: RelationResolver,
        explanation: TemplateExplanationProvider | None = None,
    ) -> None:
        self.config = config
        self.resolver = resolver
        self.explanation = explanation or TemplateExplanationProvider()

    def build(
        self,
        move: MoveEvent,
        items: list[NewsItem],
        *,
        now: datetime | None = None,
    ) -> MarketEvent:
        symbol = move.symbol.upper()
        now = now or utc_now()
        ctx = self.resolver.context_for(symbol)

        kinds = {id(it): self.resolver.kind(it, symbol) for it in items}

        def has_kind(it: NewsItem, kind: RelationKind) -> bool:
            return kinds.get(id(it)) == kind

        direct = [
            it for it in items if has_kind(it, "SELF") and has_company_event_word(it.title, it.raw_text)
        ]
        indirect = [it for it in items if has_kind(it, "PEER") or has_kind(it, "SECTOR")]
        macro = [it for it in items if has_kind(it, "MACRO")]
        trading = [
            it
            for it in items
            if kinds.get(id(it)) == "TRADING"
            or (
                kinds.get(id(it)) in ("SELF", None)
                and has_trading_marker(it.title, it.raw_text)
                and not has_company_event_word(it.title, it.raw_text)
                and not has_macro_marker(it.title, it.raw_text)
            )
        ]

        max_evidence = int(self.config.max_evidence_items)
        catalyst: CatalystType
        if direct:
            catalyst = "DIRECT"
            pool = direct
        elif indirect:
            catalyst = "INDIRECT"
            pool = indirect
        elif macro:
            catalyst = "MACRO"
            pool = macro
        elif trading:
            catalyst = "TRADING"
            pool = trading
        else:
            catalyst = "UNKNOWN"
            pool = []

        chosen = sort_items(pool, symbol, ctx.aliases)[:max_evidence]
        party = self._party_display(chosen, symbol, ctx)
        evidence = [
            EvidenceRef(
                news_id=it.id,
                source=it.source,
                title=it.title,
                url=it.url,
                published_at_utc=it.published_at_utc,
                relation_kind=kinds.get(id(it)) or "SECTOR",
                rationale=self._rationale(it, catalyst, symbol, ctx),
            )
            for it in chosen
        ]

        return MarketEvent(
            id=self._stable_id(move.id),
            move_event_id=move.id,
            symbol=symbol,
            direction=move.direction,
            catalyst_type=catalyst,
            headline=self.explanation.headline(
                catalyst=catalyst, symbol=symbol, evidence=evidence, party=party
            ),
            explanation=self.explanation.explain(
                catalyst=catalyst, symbol=symbol, evidence=evidence, party=party
            ),
            evidence=evidence,
            created_at_utc=now,
            updated_at_utc=now,
        )

    # ---------- 内部 ----------

    def _party_display(
        self, chosen: list[NewsItem], symbol: str, ctx: _Context
    ) -> str | None:
        """从证据原文找目标之外的当事方显示名（INDIRECT 用，绝不猜目标为当事方）。"""
        for item in chosen:
            for related in item.related_symbols:
                if related and related.upper() != symbol:
                    name = ctx.names.get(related, related)
                    return f"{name}（{related}）"
        return None

    def _rationale(
        self,
        item: NewsItem,
        catalyst: CatalystType,
        symbol: str,
        ctx: _Context,
    ) -> str:
        if catalyst == "DIRECT":
            return "标题直接涉及目标公司（含公司事件词）"
        if catalyst == "INDIRECT":
            party_symbol = next(
                (r for r in item.related_symbols if r.upper() != symbol), None
            )
            if party_symbol:
                name = ctx.names.get(party_symbol, party_symbol)
                return f"报道 {name}（{party_symbol}）事件，{symbol} 非当事方"
            return "属于同行/板块证据，未表明目标为当事方"
        if catalyst == "MACRO":
            return "属宏观/利率/汇率/能源类事件"
        return "新闻明确为 squeeze/期权等交易驱动，无公司基本面证据"

    @staticmethod
    def _stable_id(move_event_id: str) -> str:
        digest = hashlib.sha256(f"market-event:{move_event_id}".encode("utf-8")).hexdigest()
        return f"me_{digest[:32]}"
