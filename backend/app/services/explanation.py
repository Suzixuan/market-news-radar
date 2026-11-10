"""ExplanationProvider Protocol + 模板实现（Phase 5）。

不做伪精确；无模型（未启用 LLM 边界）时模板必须完整可用。
当事方（party）由 MarketEventBuilder 从证据原文解析后传入，模板不自行猜测。
"""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.models.market_event import CatalystType


class ExplanationProvider(ABC):
    @abstractmethod
    def explain(
        self,
        *,
        catalyst: CatalystType,
        symbol: str,
        evidence,
        party: str | None = None,
    ) -> str:
        """生成自然语言解释；evidence 为已选定证据（EvidenceRef）。"""

    @abstractmethod
    def headline(
        self,
        *,
        catalyst: CatalystType,
        symbol: str,
        evidence,
        party: str | None = None,
    ) -> str:
        """生成短标题。"""


class TemplateExplanationProvider(ExplanationProvider):
    """基于已选证据的确定性模板；不声称因果、不发明事实。"""

    def headline(
        self,
        *,
        catalyst: CatalystType,
        symbol: str,
        evidence,
        party: str | None = None,
    ) -> str:
        if catalyst == "UNKNOWN":
            return "暂未找到明确新催化"
        if catalyst == "DIRECT":
            return f"{symbol} 出现直接公司事件"
        if catalyst == "INDIRECT":
            name = party or "同业"
            return f"{symbol} 受 {name} 相关事件带动（{symbol} 非当事方）"
        if catalyst == "MACRO":
            return f"{symbol} 受宏观事件影响"
        return f"{symbol} 交易驱动"

    def explain(
        self,
        *,
        catalyst: CatalystType,
        symbol: str,
        evidence,
        party: str | None = None,
    ) -> str:
        if catalyst == "UNKNOWN":
            return (
                "在回看窗口内未找到该股票的直接公司公告或可靠相关证据，当前无法确认明确催化。"
                "宁可显示未知，不编造原因。"
            )
        if not evidence:
            return "有事件但缺少可用证据，维持保守表述。"
        item = evidence[0]
        if catalyst == "DIRECT":
            return (
                f"{item.title} 直接涉及 {symbol}（{item.source}），"
                "属于公司自身事件；解释仅反映该条证据，不做额外推断。"
            )
        if catalyst == "INDIRECT":
            if party:
                return (
                    f"{item.title} 报道的是 {party} 的合同/事件，"
                    f"{symbol} 并非该事件当事方；该波动更可能属于同业/板块映射，而非 {symbol} 自身消息。"
                )
            return (
                f"{item.title} 与 {symbol} 所在行业相关，但证据未表明 {symbol} 是该事件当事方；"
                "仅记录为同业/板块间接催化。"
            )
        if catalyst == "MACRO":
            return (
                f"{item.title} 属宏观/利率/汇率/能源类事件，不直接指向 {symbol} 的公司基本面。"
            )
        return (
            f"{item.title} 明确提及 squeeze/期权等交易特征，未发现 {symbol} 的公司基本面证据；"
            "归类为交易驱动，不声称基本面原因。"
        )
