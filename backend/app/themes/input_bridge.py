"""只读输入桥接：把既有 NewsRepository / Story cluster / Alert provenance 投影成 TTE 输入。

只消费任务包 §3.2 允许的既有只读视图与既有 ``NewsDeduper.cluster``：

- ``database.list_all_news_items_for_alerts(read_only=True)``
- ``database.list_news_replay_provenance(read_only=True)``
- ``alerts.store.read_state_snapshot(read_only=True)``
- ``NewsDeduper.cluster``

不复制 NewsItem parser / standardizer / SQL repository architecture；
不建 ThemeProvider / ThemeNewsRepository / ThemeStory；不发起任何网络调用。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from app.alerts.store import AlertStateSnapshot, ArticleStateSnapshot, read_state_snapshot
from app.db import database
from app.models.news import NewsItem, canonical_url
from app.services.news_deduper import NewsCluster, NewsDeduper
from app.themes.models import KnownAt, StoryView, json_dumps, parse_iso, sha256_hex


@dataclass
class ArticleProvenance:
    """``news_items`` + ``news_observations`` 的只读 provenance。"""

    article_id: str
    provider: str
    transport_source: str
    canonical_url: str | None
    published_at: str | None
    persisted_at: str | None
    source_updated_at: str | None
    fetched_at: str | None
    provider_received_at: str | None
    content_version: str | None
    observation_providers: tuple[str, ...] = ()
    observation_first_seen_at: tuple[str, ...] = ()
    observation_original_urls: tuple[str, ...] = ()
    observation_present: bool = False


@dataclass
class ReplayInputs:
    as_of: datetime
    market_db: Path
    state_db: Path
    as_of_start: datetime | None = None
    articles: list[NewsItem] = field(default_factory=list)
    provenance: dict[str, ArticleProvenance] = field(default_factory=dict)
    story_links: dict[str, ArticleStateSnapshot] = field(default_factory=dict)
    event_states: AlertStateSnapshot | None = None
    stories: list[StoryView] = field(default_factory=list)
    cluster_of_article: dict[str, str] = field(default_factory=dict)
    counters: dict[str, int] = field(default_factory=dict)


def load_replay_inputs(
    market_db: Path | str,
    state_db: Path | str,
    *,
    as_of: datetime,
    as_of_start: datetime | None = None,
) -> ReplayInputs:
    """只读加载 replay 输入（两个 DB 均为 ``mode=ro`` + ``query_only``）。

    Story 投影只调用**既有** ``NewsDeduper.cluster``（不传任何新参数、不改阈值、
    不做时间分块或 token 预筛），与 a2b8c01 的已验收实现逐字节同源。
    """
    market_path = Path(market_db)
    state_path = Path(state_db)
    articles = database.list_all_news_items_for_alerts(market_path, read_only=True)
    raw_provenance = database.list_news_replay_provenance(market_path, read_only=True)
    snapshot = read_state_snapshot(state_path, read_only=True)

    provenance = _build_provenance(raw_provenance)
    story_links = {row.article_id: row for row in snapshot.article_states}
    stories, cluster_of_article = _build_stories(articles, story_links)

    counters = {
        "news_items_read": len(articles),
        "observations_read": len(raw_provenance.get("observations", [])),
        "article_state_rows": len(snapshot.article_states),
        "event_state_rows": len(snapshot.event_states),
        "story_clusters": len(stories),
    }
    return ReplayInputs(
        as_of=as_of,
        market_db=market_path,
        state_db=state_path,
        as_of_start=as_of_start,
        articles=articles,
        provenance=provenance,
        story_links=story_links,
        event_states=snapshot,
        stories=stories,
        cluster_of_article=cluster_of_article,
        counters=counters,
    )


def _build_provenance(raw: dict[str, list[dict[str, Any]]]) -> dict[str, ArticleProvenance]:
    observations: dict[str, list[dict[str, Any]]] = {}
    for row in raw.get("observations", []):
        observations.setdefault(str(row["article_id"]), []).append(row)
    output: dict[str, ArticleProvenance] = {}
    for row in raw.get("articles", []):
        article_id = str(row["id"])
        rows = observations.get(article_id, [])
        output[article_id] = ArticleProvenance(
            article_id=article_id,
            provider=str(row["provider"]),
            transport_source=str(row["source"] or ""),
            canonical_url=row.get("canonical_url"),
            published_at=row.get("published_at_utc"),
            persisted_at=row.get("persisted_at_utc"),
            source_updated_at=row.get("source_updated_at_utc"),
            fetched_at=row.get("fetched_at_utc"),
            provider_received_at=row.get("provider_received_at_utc"),
            content_version=row.get("content_version"),
            observation_providers=tuple(str(r["provider"]) for r in rows),
            observation_first_seen_at=tuple(
                str(r["first_seen_at_utc"]) for r in rows if r.get("first_seen_at_utc")
            ),
            observation_original_urls=tuple(
                str(r["original_url"]) for r in rows if r.get("original_url")
            ),
            observation_present=bool(rows),
        )
    return output


def _build_stories(
    articles: list[NewsItem],
    story_links: dict[str, ArticleStateSnapshot],
) -> tuple[list[StoryView], dict[str, str]]:
    """复用**既有** ``NewsDeduper.cluster``，投影代表项/成员，并附加已有 Alert Story 链接。

    每个 article 只被消费一次：`_build_stories` 对每个簇只产出一次成员表，
    `cluster_of_article` 每个 article 只有一个条目（由测试断言对账）。
    """
    deduper = NewsDeduper()
    clusters: list[NewsCluster] = deduper.cluster(articles)
    stories: list[StoryView] = []
    cluster_of_article: dict[str, str] = {}
    for cluster in clusters:
        member_ids = [member.id for member in cluster.members]
        representative = cluster.representative
        alert_event_ids = sorted(
            {
                story_links[article_id].event_id
                for article_id in member_ids
                if article_id in story_links and story_links[article_id].event_id
            }
        )
        cluster_key = _cluster_key(representative)
        if alert_event_ids:
            story_id = f"alert:{alert_event_ids[0]}"
            namespace = "alert_event_state"
            note = (
                "authoritative alert event_id 原值；仅一个 Story 的 provenance 附加，"
                "不参与 Evidence 计数"
            )
        else:
            story_id = "cluster:v1:" + sha256_hex(
                f"{cluster_key}|{representative.normalized_title}", 24
            )
            namespace = "cluster:v1"
            note = (
                "非 Alert cluster 无持久 story_id：确定性 canonical identity 引用，"
                "仅在本次输入快照内稳定，跨快照不保证"
            )
        stories.append(
            StoryView(
                story_id=story_id,
                story_namespace=namespace,
                representative_article_id=representative.id,
                member_article_ids=member_ids,
                alert_event_id=alert_event_ids[0] if alert_event_ids else None,
                member_count=len(member_ids),
                cluster_key=cluster_key,
                note=note,
            )
        )
        for article_id in member_ids:
            cluster_of_article[article_id] = story_id
    return stories, cluster_of_article


def _cluster_key(item: NewsItem) -> str:
    if item.provider_id:
        return f"pid:{item.provider}:{item.provider_id}"
    canon = canonical_url(item.url)
    if canon:
        return f"url:{canon}"
    if item.normalized_title:
        return f"title:{item.normalized_title}"
    return f"id:{item.id}"


def known_at_for_article(
    *,
    item: NewsItem,
    provenance: ArticleProvenance | None,
    story_link: ArticleStateSnapshot | None,
    persisted_fallback: datetime | None = None,
) -> tuple[KnownAt, str | None]:
    """按冻结规则计算 known_at / basis / reason，并返回版本冲突说明（若有）。

    见 THEME_THESIS_ENGINE.md §9。核心：``fetched_at`` 与 ``provider_received_at`` 从不使用；
    与当前 ``content_version`` 匹配的 ``evaluated_at`` 只能作为保守上界。
    """
    content_version = item.content_version()
    state_version = story_link.content_version if story_link is not None else None
    version_conflict: str | None = None

    if story_link is None:
        # 没有 article_state：连“何时评估过这一版内容”都没有证据 → 不可用（只留审计）。
        reason = (
            "无 article_state 版本绑定证据（persisted_at_utc 只证明至迟已入库，"
            "不绑定当前内容版本）"
            if persisted_fallback is not None
            else "无 article_state 观察且无 persisted 时间：版本证据不足"
        )
        return (
            KnownAt(
                at=None,
                basis="UNKNOWN",
                reason=reason,
                version_bound=False,
            ),
            "not_version_bound:no_article_state",
        )

    if state_version is not None and state_version != content_version:
        # 内容版本与观察/Alert 快照冲突：隔离该来源，不修生产数据。
        version_conflict = (
            f"article_state.content_version={state_version[:12]} != "
            f"news_items.content_version={content_version[:12]}"
        )

    evaluated = parse_iso(story_link.evaluated_at_utc)
    first_observed = parse_iso(story_link.first_observed_at_utc)
    source_updated = item.source_updated_at_utc
    persisted = item.persisted_at_utc

    # **不绑定当前内容版本**的观察时间不能当作当前事实的历史可知上界：
    # first_observed 是“第一次看到这篇文章”，不是“第一次看到这一版内容”；
    # 与当前 content_version 匹配的 evaluated_at 才是版本绑定的证据。
    if version_conflict is not None:
        return (
            KnownAt(
                at=None,
                basis="UNKNOWN",
                reason=(
                    "内容版本与观察/Alert 快照冲突（"
                    f"{version_conflict}）：当前版本无可知时间证据，"
                    "该来源隔离、只留审计，不回填历史"
                ),
                version_bound=False,
            ),
            version_conflict,
        )

    if evaluated is not None:
        return (
            KnownAt(
                at=evaluated,
                basis="CONSERVATIVE_UPPER_BOUND",
                reason=(
                    "evaluated_at_utc 与当前 content_version 匹配，为“至迟已知”保守上界；"
                    "不证明最早到达"
                ),
                version_bound=True,
            ),
            None,
        )

    if first_observed is not None:
        reason = (
            "first_observed_at_utc 只是首次文章观察，未绑定当前内容版本："
            "不能作为该事实的历史可知上界"
        )
        if source_updated is not None and persisted is not None and source_updated > persisted:
            reason += "；且 source_updated 晚于初次入库（正文可能已被覆盖）"
        return (
            KnownAt(
                at=None,
                basis="UNKNOWN",
                reason=reason,
                version_bound=False,
            ),
            "not_version_bound:first_observed_only",
        )

    return (
        KnownAt(
            at=None,
            basis="UNKNOWN",
            reason="无版本绑定的 evaluated_at：版本证据不足，留审计不回填",
            version_bound=False,
        ),
        "not_version_bound:no_evaluated_at",
    )


def provenance_summary(inputs: ReplayInputs) -> dict[str, Any]:
    """只读输入对账摘要（供 replay 报告逐项核对）。"""
    missing_raw_text = sum(1 for item in inputs.articles if not item.raw_text)
    missing_provider_received = sum(
        1 for item in inputs.articles if item.provider_received_at_utc is None
    )
    return {
        "as_of": inputs.as_of.isoformat(timespec="seconds"),
        "market_db": str(inputs.market_db),
        "state_db": str(inputs.state_db),
        "counters": inputs.counters,
        "missing_raw_text": missing_raw_text,
        "missing_provider_received": missing_provider_received,
        "providers": _count_by(item.provider for item in inputs.articles),
        "transport_sources": _count_by(
            (inputs.provenance[item.id].transport_source if item.id in inputs.provenance else "")
            for item in inputs.articles
        ),
        "story_namespaces": _count_by(story.story_namespace for story in inputs.stories),
    }


def _count_by(values) -> dict[str, int]:
    output: dict[str, int] = {}
    for value in values:
        key = str(value or "unknown")
        output[key] = output.get(key, 0) + 1
    return dict(sorted(output.items(), key=lambda pair: (-pair[1], pair[0])))


def provenance_fingerprint(inputs: ReplayInputs) -> str:
    """输入内容指纹（不含运行时间），用于幂等/输入不变证据。"""
    payload = [
        {
            "id": item.id,
            "content_version": item.content_version(),
            "published_at_utc": item.published_at_utc.isoformat(timespec="seconds"),
            "provider": item.provider,
            "title": item.title,
        }
        for item in sorted(inputs.articles, key=lambda value: value.id)
    ]
    return sha256_hex(json_dumps(payload), 64)
