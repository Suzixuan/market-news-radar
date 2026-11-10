# News Relevance Audit — Phase B.5

日期：2026-09-14  
对象：真实 cloud 数据中的 NVDA 24 小时新闻  
结论：Raw News 保持原样；新增确定性展示分类，不把 Provider 的 `related` 字段直接当成“重点新闻”。

## 口径

| 分类 | 展示含义 | 主要判定 |
|---|---|---|
| `DIRECT` | 重点 | 标题明确以目标公司、ticker、产品或关键人物为主体 |
| `RELATED` | 关联 | 同行、产业链、主题轮动或关键人物消息，目标不是标题主体 |
| `BROAD` | 关联 | 大盘、宏观、行业综述、榜单或多公司比较 |
| `IRRELEVANT` | 仅“全部”可见 | Provider 带回目标 ticker，但标题和摘要没有可证明关系，或主体是无映射的其他公司 |

分类只读取标题、摘要前 320 字、来源字段、Provider relations、`watchlist.yaml` 别名与 `relations.yaml` 映射；不调用 AI，不修改数据库枚举，不删除 Raw News。误判风险采用保守策略：证据不足宁可降级到 `RELATED/BROAD/IRRELEVANT`，不冒充 `DIRECT`。

## 真实 NVDA 结果

- Raw：67
- `DIRECT`：5
- `RELATED`：13
- `BROAD`：18
- `IRRELEVANT`：31
- UI：`重点` 只显示 5 条；`关联` 显示 RELATED+BROAD 共 31 条；`全部` 保留 67 条。

## 最新 20 条抽样

| # | 标题摘要 | 分类 | 理由 |
|---:|---|---|---|
| 1 | SpaceX Stock Could Finish 2026 Above $200 | IRRELEVANT | 主体为 SpaceX |
| 2 | Invested $1,000 in Tesla | IRRELEVANT | 主体为 Tesla |
| 3 | S&P Global | IRRELEVANT | 无 NVDA 主体证据 |
| 4 | Oklo AI Potential | IRRELEVANT | 主体为 Oklo |
| 5 | Trump / Jensen Huang | RELATED | NVDA 关键人物相关，但非公司直接事件 |
| 6 | New Fed Chair | BROAD | 宏观政策 |
| 7 | GE Vernova | IRRELEVANT | 主体为 GE Vernova |
| 8 | Netflix | IRRELEVANT | 主体为 Netflix |
| 9 | SpaceX / Nvidia Stocks | RELATED | 明确提到 Nvidia，但主体为 SpaceX 消息 |
| 10 | Broadcom Drops | RELATED | 半导体同行映射 |
| 11 | Dow Jones Futures / Nvidia / Micron | BROAD | 多公司市场综述 |
| 12 | Coda Earnings | IRRELEVANT | 主体为 Coda |
| 13 | Hain Earnings | IRRELEVANT | 主体为 Hain |
| 14 | Oklo Share Sale | IRRELEVANT | 主体为 Oklo |
| 15 | Berkshire | IRRELEVANT | 主体为 Berkshire |
| 16 | 5 Top AI Stocks | BROAD | 榜单文章 |
| 17 | Stock Market Today | BROAD | 市场综述 |
| 18 | AI Stocks Slide | BROAD | 行业综述 |
| 19 | Trump AI Backlash | BROAD | 宏观/行业政策 |
| 20 | Coinbase Tokenized Stocks | BROAD | 多资产市场主题 |

## 边界

- 相同文章由不同 Provider 使用不同 URL 发布时，现有 identity 契约仍不能保证绝对去重。
- 别名与产业链映射是可审计配置；新增公司、产品名或人物后需要扩展配置并复验样本。
- 分类是展示层派生结果，不改变 `NewsItem` 原始存储、新闻同步公平性或 Provider 数据契约。
