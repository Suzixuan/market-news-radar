"""新闻去重（Phase 3 精确 + 模糊）。

精确：provider_id → canonical URL → normalized title。
模糊：sim > 阈值时合并（保留发布时间更早、字段更完整的一条，合并 related symbols）。
similarity 可注入（测试不依赖脆弱自然语言样本）。

M7：新增 `cluster()`，在完全相同规则下返回**簇成员**（包含被合并掉的来源），
供 CatalystEvent 建立“一条现实事件 → 多个 NewsItem 关系”使用；
`dedupe()` 改为基于同一簇逻辑取代表项，保证既有行为不变。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from app.models.news import NewsItem, canonical_url

SimilarityFn = Callable[[str, str], float]


@dataclass
class NewsCluster:
    """一个“同一现实事件”的新闻簇：代表项用于展示，成员保留全部历史来源。"""

    representative: NewsItem
    members: list[NewsItem] = field(default_factory=list)


def _exact_key(item: NewsItem) -> str | None:
    if item.provider_id:
        return f"pid:{item.provider}:{item.provider_id}"
    canon = canonical_url(item.url)
    if canon:
        return f"url:{canon}"
    if not item.normalized_title:
        # 空 normalized_title 无可靠精确 key：保持独立，不做全量坍缩
        return None
    return f"title:{item.normalized_title}"


def _merge(a: NewsItem, b: NewsItem) -> NewsItem:
    """合并两条重复候选：保留发布时间更早、标题更完整者；合并 related symbols。"""
    a_title_len = len(a.title)
    b_title_len = len(b.title)
    keep, drop = a, b
    if (b.published_at_utc, b_title_len) < (a.published_at_utc, a_title_len):
        keep, drop = b, a
    related = list(keep.related_symbols)
    for symbol in drop.related_symbols:
        if symbol not in related:
            related.append(symbol)
    source = keep.source
    if drop.source and drop.source.lower() not in source.lower():
        source = f"{source} · {drop.source}"
    return keep.model_copy(update={"related_symbols": related, "source": source})


class NewsDeduper:
    def __init__(
        self,
        similarity_threshold: float = 0.82,
        similarity: SimilarityFn | None = None,
    ) -> None:
        self.threshold = float(similarity_threshold)
        self._similarity = similarity or (
            lambda x, y: SequenceMatcher(None, x, y).ratio()
        )

    def cluster(self, items: list[NewsItem]) -> list["NewsCluster"]:
        """按与 dedupe 完全相同的规则返回簇（含全部成员，不丢历史）。

        - 精确键（provider_id → canonical URL → normalized title）先分组；
        - 再对代表项做模糊贪心合并（sim > 阈值）；
        - 输出按既有 dedupe 的稳定顺序排序（published → provider → id），
          簇内成员按 (published, provider, id) 排序，保证跨进程确定性。
        """
        exact_groups: dict[str, NewsCluster] = {}
        leftovers: list[NewsCluster] = []
        for item in items:
            key = _exact_key(item)
            if key is None:
                leftovers.append(NewsCluster(representative=item, members=[item]))
                continue
            existing = exact_groups.get(key)
            if existing is None:
                exact_groups[key] = NewsCluster(representative=item, members=[item])
            else:
                existing.representative = _merge(existing.representative, item)
                existing.members.append(item)
        merged: list[NewsCluster] = list(exact_groups.values()) + leftovers

        kept: list[NewsCluster] = []
        for cluster in merged:
            merged_into = False
            for idx, existing in enumerate(kept):
                rep_a = existing.representative
                rep_b = cluster.representative
                # Date-only Search News has no body. Its similar translated
                # rating/form titles cannot prove that two articles are one event.
                if any(n.provider == 'moomoo' and not n.raw_text
                       and n.provider_metadata.get('published_time_precision') == 'date' for n in (rep_a, rep_b)):
                    continue
                if rep_a.normalized_title and rep_b.normalized_title:
                    sim = self._similarity(rep_b.normalized_title, rep_a.normalized_title)
                    if sim > self.threshold:
                        kept[idx] = NewsCluster(
                            representative=_merge(rep_a, rep_b),
                            members=existing.members + cluster.members,
                        )
                        merged_into = True
                        break
            if not merged_into:
                kept.append(cluster)

        kept.sort(
            key=lambda c: (
                c.representative.published_at_utc,
                c.representative.provider,
                c.representative.id,
            )
        )
        for cluster in kept:
            cluster.members.sort(key=lambda x: (x.published_at_utc, x.provider, x.id))
        return kept

    def dedupe(self, items: list[NewsItem]) -> list[NewsItem]:
        """代表项列表（与 M2 起冻结的 dedupe 行为一致）。"""
        return [cluster.representative for cluster in self.cluster(items)]
