"""TTE 测试共享构造器（synthetic fixture；不存真实完整新闻/DB）。

- `memory_storage_theme()`：加载真实唯一 Theme 配置（配置合同本身是被测对象）。
- `synthetic_theme()` / `second_theme()`：仅供内存测试使用的 Theme，用来验证
  “同一 Story 可给多个 theme”的通用能力；**不新增第二个可运行配置**。
- `make_item()`：构造既有 NewsItem（复用原模型，不改原标准化）。
"""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from typing import Any

from app.models.news import NewsItem, canonical_url, normalized_title
from app.themes.config import ThemeDefinition, load_theme_definition

BASE_TIME = datetime(2026, 10, 1, 12, 0, 0, tzinfo=timezone.utc)

#: MEMORY_STORAGE_MULTI_FACTOR_CASE：多公司、跨 family、多个可靠独立 source events、
#: 小而真实的中等强度事实（全部脱敏、短句，不是真新闻全文）。
MULTI_FACTOR_CASE: tuple[dict[str, Any], ...] = (
    {
        "article_id": "synthetic:reuters-nand",
        "url": "https://www.reuters.com/technology/synthetic-memory-pricing-report/",
        "provider": "finnhub",
        "source": "Reuters",
        "title": "NAND contract pricing improves as suppliers keep wafer output disciplined",
        "raw_text": (
            "Reuters reported that NAND contract pricing improves in the fourth quarter "
            "as suppliers keep wafer output disciplined."
        ),
        "symbols": ["SNDK"],
        "offset_hours": 0,
    },
    {
        "article_id": "synthetic:seekingalpha-server",
        "url": "https://seekingalpha.com/article/synthetic-server-research",
        "provider": "finnhub",
        "source": "SeekingAlpha",
        "title": "Enterprise SSD demand grows as AI data center builds accelerate",
        "raw_text": (
            "Enterprise SSD demand grows as AI data center builds accelerate, "
            "with server memory orders covering the next two quarters."
        ),
        "symbols": ["MU", "WDC"],
        "offset_hours": 2,
    },
    {
        "article_id": "synthetic:benzinga-hdd",
        "url": "https://investors.seagate.com/news/synthetic-cloud-contract",
        "provider": "alpaca",
        "source": "benzinga",
        "title": "Seagate signs multi-year high-capacity HDD supply agreement with a cloud provider",
        "raw_text": (
            "Seagate signed a multi-year high-capacity HDD supply agreement with a cloud "
            "provider for nearline storage."
        ),
        "symbols": ["STX"],
        "offset_hours": 4,
    },
    {
        "article_id": "synthetic:micron-official",
        "provider": "finnhub",
        "source": "Micron Technology (company statement)",
        "title": "Micron says memory demand remains strong and supply stays tight",
        "raw_text": (
            "Micron says memory demand remains strong and supply stays tight through 2027."
        ),
        "symbols": ["MU"],
        "offset_hours": 6,
        "url": "https://investors.micron.com/news-releases/memory-outlook-2026-10-01",
    },
    {
        "article_id": "synthetic:micron-official-yahoo-copy",
        "provider": "finnhub",
        "source": "Yahoo",
        "title": "Micron says memory demand remains strong and supply stays tight",
        "raw_text": (
            "Micron says memory demand remains strong and supply stays tight through 2027."
        ),
        "symbols": ["MU"],
        "offset_hours": 6.5,
    },
    {
        "article_id": "synthetic:skhynix-contract",
        "url": "https://www.bloomberg.com/news/articles/synthetic-memory-contract",
        "provider": "finnhub",
        "source": "Bloomberg",
        "title": "SK Hynix signs five-year memory supply contract with a hyperscaler",
        "raw_text": (
            "SK Hynix signed a five-year memory supply contract with a hyperscaler, "
            "according to Bloomberg."
        ),
        "symbols": ["MU", "SNDK"],
        "offset_hours": 8,
    },
    {
        "article_id": "synthetic:toshiba-counter",
        "url": "https://www.nikkei.com/article/synthetic-toshiba-capacity",
        "provider": "finnhub",
        "source": "Yahoo",
        "title": "Toshiba to double hard disk output capacity amid AI data centre demand - Nikkei",
        "raw_text": (
            "Toshiba plans to double hard disk output capacity amid AI data centre demand, "
            "Nikkei reported."
        ),
        "symbols": ["WDC", "STX"],
        "offset_hours": 30,
    },
    {
        "article_id": "synthetic:counter-official",
        "url": "https://www.reuters.com/technology/synthetic-memory-supply-update/",
        "provider": "finnhub",
        "source": "Reuters",
        "title": "Micron says supply is catching up and pricing pressure is building for NAND",
        "raw_text": (
            "Micron says supply is catching up and pricing pressure is building for NAND "
            "contract pricing in the second half."
        ),
        "symbols": ["MU"],
        "offset_hours": 48,
    },
)

#: 5 篇同一分析师原稿的转载：只应算 1 个原始事件，不形成。
#: 全部指向同一 Reuters 单篇原始报道（明确归因，不是靠 provider 不同判独立）。
SYNDICATION_CASE: tuple[dict[str, Any], ...] = tuple(
    {
        "article_id": f"synthetic:syndication-{index}",
        "provider": "finnhub" if index % 2 else "alpaca",
        "source": source,
        "title": title,
        "raw_text": body,
        "symbols": ["MU"],
        "offset_hours": index * 0.25,
        "url": "https://www.reuters.com/technology/mizuho-micron-target-2100-2026-10-01/",
    }
    for index, (source, title, body) in enumerate(
        (
            (
                "Yahoo",
                "Mizuho raises Micron price target to $2,100 on memory upside",
                "Mizuho raises its Micron price target to $2,100 on memory upside.",
            ),
            (
                "Benzinga",
                "Mizuho lifts Micron price target to $2,100 citing memory upside",
                "Mizuho lifts its Micron price target to $2,100 citing memory upside.",
            ),
            (
                "Yahoo",
                "Micron price target raised to $2,100 at Mizuho on memory upside",
                "Micron price target raised to $2,100 at Mizuho on memory upside.",
            ),
            (
                "ChartMill",
                "Analyst raises Micron target to $2,100 on memory upside",
                "An analyst raises the Micron target to $2,100 on memory upside.",
            ),
            (
                "SeekingAlpha",
                "Mizuho: Micron target moves to $2,100 on memory upside",
                "Mizuho moves its Micron target to $2,100 on memory upside.",
            ),        )
    )
)

#: 只有价格走强 / why-rally 评论稿，无新基本面 → 不形成。
POST_HOC_CASE: tuple[dict[str, Any], ...] = (
    {
        "article_id": "synthetic:why-mu-surged",
        "provider": "finnhub",
        "source": "Yahoo",
        "title": "Why Did Micron Stock Surge Today?",
        "raw_text": "Micron stock surged today as traders chased the memory trade.",
        "symbols": ["MU"],
        "offset_hours": 0,
    },
    {
        "article_id": "synthetic:mu-record-high",
        "provider": "alpaca",
        "source": "benzinga",
        "title": "Micron shares jump to a record high in premarket trading",
        "raw_text": "Micron shares jump to a record high in premarket trading.",
        "symbols": ["MU"],
        "offset_hours": 1,
    },
    {
        "article_id": "synthetic:rally-explainer",
        "provider": "finnhub",
        "source": "Yahoo",
        "title": "What the memory rally means for investors",
        "raw_text": "What the memory rally means for investors this week.",
        "symbols": ["MU", "WDC"],
        "offset_hours": 2,
    },
)


def memory_storage_theme() -> ThemeDefinition:
    return load_theme_definition()


def make_item(
    *,
    article_id: str,
    title: str,
    raw_text: str | None = None,
    provider: str = "finnhub",
    source: str = "Yahoo",
    published_at: datetime | None = None,
    symbols: list[str] | None = None,
    url: str | None = None,
    offset_hours: float = 0.0,
) -> NewsItem:
    published = published_at or (BASE_TIME + timedelta(hours=float(offset_hours)))
    return NewsItem(
        id=article_id,
        provider=provider,
        provider_id=article_id.split(":")[-1],
        source=source,
        title=title,
        normalized_title=normalized_title(title),
        url=url or f"https://example.invalid/{canonical_url('https://example.invalid/' + article_id) or article_id}",
        published_at_utc=published,
        related_symbols=list(symbols or []),
        raw_text=raw_text,
        fetched_at_utc=BASE_TIME,
        persisted_at_utc=published,
    )


def items_from_case(case: tuple[dict[str, Any], ...]) -> list[NewsItem]:
    return [
        make_item(
            article_id=entry["article_id"],
            title=entry["title"],
            raw_text=entry.get("raw_text"),
            provider=entry.get("provider", "finnhub"),
            source=entry.get("source", "Yahoo"),
            symbols=entry.get("symbols", []),
            offset_hours=entry.get("offset_hours", 0.0),
            url=entry.get("url"),
        )
        for entry in case
    ]


def second_theme(base: ThemeDefinition | None = None) -> ThemeDefinition:
    """内存中的第二个 Theme（测试专用；不作为可运行配置写入 config/）。"""
    payload = deepcopy((base or memory_storage_theme()).model_dump(by_alias=True))
    payload["theme_id"] = "TEST_SECOND_THEME"
    payload["display_name"] = "TEST / SECOND"
    payload["members"] = ["MU", "WDC"]
    payload["benchmarks"] = []
    payload["trusted_entities"] = ["MU", "WDC"]
    payload["trusted_relationships"] = []
    return ThemeDefinition.model_validate(payload)


def synthetic_theme(**overrides: Any) -> ThemeDefinition:
    """在真实配置基础上做小幅覆盖（测试专用）。"""
    payload = deepcopy(memory_storage_theme().model_dump(by_alias=True))
    payload.update(overrides)
    return ThemeDefinition.model_validate(payload)


# ---------- 内存 fixture：把既有 NewsItem 投影成 TTE Evidence ----------


class SyntheticInputs:
    """不落库的 ReplayInputs 替身（只暴露 TTE 需要的字段）。

    默认给每个 article 提供**版本绑定**的 `article_state` 观察（content_version 与当前
    内容一致、evaluated_at 为 ingest 时点），使合成样本具备可用的 known_at 准入。
    需要验证版本冲突/隔离的测试可以直接覆盖 `story_links`。
    """

    def __init__(
        self,
        theme: ThemeDefinition,
        items: list[NewsItem],
        *,
        version_bound: bool = True,
    ) -> None:
        from app.alerts.store import ArticleStateSnapshot
        from app.themes.input_bridge import _build_stories

        self.theme = theme
        self.articles = items
        self.stories, self.cluster_of_article = _build_stories(items, {})
        self.provenance: dict[str, Any] = {}
        self.story_links: dict[str, Any] = {}
        if version_bound:
            for item in items:
                moment = item.persisted_at_utc or item.published_at_utc
                self.story_links[item.id] = _synthetic_article_state(item, moment)
        self.event_states = None
        self.as_of = max((item.published_at_utc for item in items), default=BASE_TIME)
        self.counters = {"news_items_read": len(items)}
        self.market_db = None
        self.state_db = None


def _synthetic_article_state(item: NewsItem, moment) -> Any:
    """构造与当前内容版本一致的合成 article_state（仅测试用）。"""
    from app.alerts.store import ArticleStateSnapshot

    return ArticleStateSnapshot(
        article_id=item.id,
        content_version=item.content_version(),
        event_id=None,
        decision_action="REVIEW_PENDING",
        first_observed_at_utc=moment.isoformat(timespec="seconds"),
        last_observed_at_utc=moment.isoformat(timespec="seconds"),
        evaluated_at_utc=moment.isoformat(timespec="seconds"),
        evaluation_started_at_utc=moment.isoformat(timespec="seconds"),
        evaluation_finished_at_utc=moment.isoformat(timespec="seconds"),
        source_published_at_utc=item.published_at_utc.isoformat(timespec="seconds"),
        persisted_at_utc=moment.isoformat(timespec="seconds"),
        analysis_mode="none",
        rule_id=None,
        novelty_status="not_applicable",
        material_fact_keys=(),
    )


def build_articles(
    theme: ThemeDefinition, items: list[NewsItem], inputs: Any | None = None
) -> list[Any]:
    from app.themes.engine import materialize_articles

    active_inputs = inputs if inputs is not None else SyntheticInputs(theme, items)
    records, _ = materialize_articles(theme=theme, inputs=active_inputs)
    return records


def build_independence(
    items: list[NewsItem], theme: ThemeDefinition | None = None, as_of: datetime | None = None
):
    """返回 (contributions, inputs)，全部使用生产路径（materialize + build_contributions）。"""
    from app.themes.engine import materialize_articles
    from app.themes.independence import build_contributions

    active_theme = theme or memory_storage_theme()
    inputs = SyntheticInputs(active_theme, items)
    records, stories = materialize_articles(theme=active_theme, inputs=inputs)
    isolated = frozenset(
        record.article_id
        for record in records
        if record.version_conflict or not record.known_at.usable
    )
    return (
        build_contributions(
            theme=active_theme,
            items=items,
            articles=records,
            stories=stories,
            story_of_article=inputs.cluster_of_article,
            ttl_hours_for=active_theme.ttl_for,
            isolated_article_ids=isolated,
        ),
        inputs,
    )


def run_state_machine(
    contributions: list[Any],
    *,
    theme: ThemeDefinition | None = None,
    as_of: datetime | None = None,
):
    from app.themes.engine import evaluate_timeline

    active_theme = theme or memory_storage_theme()
    end = as_of or max(
        (c.known_at for c in contributions if c.known_at is not None), default=BASE_TIME
    )
    return evaluate_timeline(theme=active_theme, contributions=contributions, as_of_end=end)


def add_item(
    items: list[NewsItem],
    *,
    article_id: str,
    title: str,
    raw_text: str,
    source: str,
    provider: str = "finnhub",
    symbols: list[str] | None = None,
    offset_hours: float = 0.0,
    url: str | None = None,
) -> NewsItem:
    item = make_item(
        article_id=article_id,
        title=title,
        raw_text=raw_text,
        provider=provider,
        source=source,
        symbols=symbols or ["MU"],
        offset_hours=offset_hours,
        url=url,
    )
    items.append(item)
    return item
