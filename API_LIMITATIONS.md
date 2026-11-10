# API_LIMITATIONS — M8.1 未验证能力与数据边界

本文件记录**当前无法验证/无法保证**的能力，避免把未联调项写成已完成。
凡涉及真实响应、套餐、限额、实时性的条目一律为 `UNVERIFIED UNTIL PM REAL SMOKE`。

## 1. 未验证的权限、套餐、实时性与限额

| 项目 | 现状 | 影响 | 需要 PM 用真实凭证验证 |
|---|---|---|---|
| Alpaca News 权限与套餐 | 未真实调用（D 无凭证） | 无法确认可查询的历史窗口、是否含 15 分钟延迟（官方文档：无实时权限时 `end` 默认至少滞后 15 分钟） | 401/403、`created_at` 真实性、可用 `limit`、分页深度、实时权限 |
| Alpaca 速率上限 | 未验证 | 默认按 120s/轮 + 每轮最多 2 页（保守）；若实际限额更低需下调 | 每分钟请求上限、429 触发条件与 `Retry-After` |
| Finnhub Company News 免费覆盖 | 未验证 | 免费套餐的 symbol 范围、历史深度、每 symbol 返回条数未知 | 真实覆盖、`related` 字段、是否只有付费才有实时 |
| Finnhub 速率上限 | 未验证 | 默认 30 次/60s（保守）+ 每轮 2 个 symbol 轮转 | 真实限额（免费档常被引用为 60/min，但**未验证**） |
| Finnhub Quote 实时性 | 未验证 | `t` 是否为实时、休市是否为最后成交时间未知 | `c/pc/t` 语义与延迟 |
| WallstreetCN 公网可达性 | 未在本次验证（离线） | flash 源可能不可用 | 公开页结构与时间格式是否变化 |
| Moomoo 真实行为 | 未变（显式模式），本轮未联调 | 真实 Search News 仍受 `M/D` 精度限制 | 既有证据已记录，无需重复 |

**统一结论**：`REAL PROVIDER SMOKE: SKIPPED — PM-only credentials`。本任务只交付适配器、编排、离线契约测试与 stub smoke。

## 2. Alpaca / Finnhub / WallstreetCN 覆盖差异

| 维度 | Alpaca News | Finnhub Company News | WallstreetCN |
|---|---|---|---|
| 查询方式 | 多 symbol 一次请求（`symbols=`） | 逐 symbol（`symbol=`） | 固定公开 live 页（无查询） |
| 时间精度 | `created_at` RFC3339（秒/微秒，`UNVERIFIED`） | `datetime` unix 秒 | 页面文本，分钟级；无时区则丢弃 |
| symbol 关联 | 官方 `symbols[]`（可为空 = 全局新闻） | `related`（实时为逗号分隔）或本次查询 symbol | **无**（`related_symbols` 恒空） |
| 覆盖内容 | 多源聚合（Benzinga 等），美股为主 | 公司维度新闻，含公司公告类 | 中文宏观/快讯 |
| 去重键 | 官方 `id` | 官方 `id`；缺失时用既有 URL/标题键 | canonical URL |
| 分类 | 无独立分类字段 | 有 `category`（语义未稳定 → 不上屏） | `category="快讯"`（不上屏） |
| 正文 | `summary` 入库为 Provider 原文；`content` **不请求不入库** | `summary` 入库 | 不抓正文 |
| 角色 | 主源（自选股新闻） | 补充源（轮转 symbol） | flash/宏观补充 |
| 是否支持关键词搜索 | 否（symbol 语义） | 否（symbol 语义） | 否 |

由此产生的产品事实：**跨源同一篇报道只有在同一轮次同时出现时才会被既有 `NewsDeduper` 合并**；
若某轮只有补充源返回该报道，数据库可能多出一行不同 `provider` 前缀的记录。
本任务用 canonical URL 只读校验把该风险降到最小，但**不保证 100% 跨源去重**（见 `FOLLOW_UP_ISSUES.md`）。

## 3. 市场时段与轮询周期

- 项目**没有可靠的交易日历**：`NormalizedQuote.market_session` 来自 provider，现实多为 `UNKNOWN`（M5 证据）。
- 因此三档周期（常规/盘前盘后/休市）虽已配置化，实际按 `UNKNOWN → 常规档` 单一保守周期执行：
  Alpaca 120s、Finnhub News 300s、Finnhub Quote 30s。
- 影响：休市期间不会自动降频（夜间仍按 120s/300s 轮询），可能浪费少量配额。
- 未来若 PM 接受引入官方日历（Alpaca `/v2/clock` 或本地日历表），可在不改 Provider 的前提下接入 session 判定。

## 4. `BLOCKED BY CURRENT DATA`

1. **无凭证环境无法证明真实新闻摄取**：本任务只能证明“给定真实响应结构时能正确入库”，不能证明真实账户返回何种新闻量。
2. **Alpaca 免费/基础档可能延迟 15 分钟**：官方文档明示无实时权限时 `end` 默认滞后；产品文案不得承诺实时性。
3. **Finnhub 免费档覆盖未知**：可能出现“某些自选股没有任何新闻返回”的正常空结果，UI 必须显示空态而不是占位。
4. **Moomoo 新闻 `M/D` 精度**：维持既有降级/丢弃规则，不猜年份或时刻。
5. **跨源去重非绝对**：见 §2 末尾。
6. **`last_successful_sync` 不持久化**：进程重启后为 `null`（诚实表示“本进程尚无成功同步”），
   若要跨重启保留精确游标/成功时间，需要新增 `provider_sync_state` 表（本任务不做，见审计 §5）。
7. **`requirements.txt` 未列 httpx**：生产可复现清单 `requirements.lock.txt` 已含 `httpx==0.28.1`，
   而 `requirements.txt` 只列了 5 个包；`wallstreetcn.py` 已在生产路径使用 httpx。文件不在允许范围，记为
   `FOLLOW_UP_ISSUES.md`。

## 5. 未来 PM 验收项目（清单）

| # | 验收项 | 判据 |
|---|---|---|
| 1 | 真实 Alpaca 凭证可查询 watchlist 新闻 | `/api/news?provider=alpaca` 返回真实条目，`published_at_utc` 与官方一致 |
| 2 | 真实 Finnhub 凭证可查询公司新闻 | 补充源条目入库，且与 Alpaca 同报道被合并（同轮次） |
| 3 | 真实 Finnhub Quote 行情 | `/api/quotes` 12 行可用，`source_time_utc` 来自 `t`，`volume/turnover` 为 `null` 而非 0 |
| 4 | 免费额度下的限流表现 | 连续运行时无 429 雪崩；429 时不进入忙轮询、状态为 `rate_limited` |
| 5 | 缺凭证/错误凭证语义 | 缺 → `credentials_missing`；错 → `credentials_invalid`；两者都不生成假数据、不显示“实时” |
| 6 | 无 OpenD 长时间运行 | 关闭 OpenD 后 cloud 模式连续运行 N 小时，新闻持续增长、状态无红色全局降级 |
| 7 | Alpaca 实时性 | 确认 `created_at` 延迟是否符合套餐承诺，决定是否在 UI 标注“延迟 N 分钟” |
