# Catalyst Quality Audit — Phase B.5

日期：2026-09-14  
对象：真实运行库 11 个 CatalystEvent  
结论：默认催化流由 11 条收紧为 6 条；标题、摘要和 primary NewsItem 已同源，鲸鱼/期权活动及缺乏 ticker-specific 证据的文章不再进入默认流。

## 规则

- `DIRECT_EVENT`：新闻直接描述目标公司的可验证事件，默认保留。
- `SYMPATHY`：同行或产业链事件可解释目标标的联动，默认保留并明确标为“行业/板块相关”。
- `MARKET_CONTEXT`：宏观或行业背景，不冒充公司催化。
- `TRADING_ACTIVITY`：鲸鱼、期权、榜单、比较文或缺少事件证据的交易活动，默认排除。
- `EXPLANATION_ARTICLE`：异动后超过 2 分钟发布的解释文章，只作为事后说明，不标为原始催化。

## 真实事件复核

| 事件 | 质量分类 | ticker 关系 | 默认流 |
|---|---|---|:---:|
| Corning Stock Slides Monday | SYMPATHY | LITE=SYMPATHY | 保留 |
| Nasdaq 100 Slips... | TRADING_ACTIVITY | LITE=MARKET_CONTEXT | 排除 |
| Corning $2B At-the-Market Offering | DIRECT_EVENT | GLW=DIRECT；COHR/LITE=SYMPATHY | 保留 |
| Micron Drops Nearly 6% | DIRECT_EVENT | MU=DIRECT | 保留 |
| Palo Alto Surges Nearly 11% | DIRECT_EVENT | PANW=DIRECT | 保留 |
| Industrials Whale Alerts | TRADING_ACTIVITY | BE/VRT=MARKET_CONTEXT | 排除 |
| IT Stocks Whale Activity | TRADING_ACTIVITY | 多 ticker=MARKET_CONTEXT | 排除 |
| Dell Drops Over 7% | DIRECT_EVENT | DELL=DIRECT | 保留 |
| Off-Quarter Software Companies | TRADING_ACTIVITY | CRWD/PANW=UNRELATED | 排除 |
| Vertiv vs. Broadcom | TRADING_ACTIVITY | AVGO/VRT=MARKET_CONTEXT | 排除 |
| Nvidia, Broadcom Tumble in AI Rotation | SYMPATHY | INTC=SYMPATHY | 保留 |

## 已修复的数据一致性问题

旧实现可从新闻簇代表生成 headline，却从全局 MarketEvent explanation 生成 summary，出现“标题 A + 解释 B”。现在 headline、展示 summary、source 与 `primary_news_item_id` 均来自同一主 NewsItem；同簇其他来源只作为证据列表，不再拼接无关解释。

默认 `GET /api/catalyst-events` 等价于 `view=core`；审计或诊断可用 `view=all` 查看被降级的全部 11 条。Raw News 与既有 CatalystEvent 数据没有被删除。
