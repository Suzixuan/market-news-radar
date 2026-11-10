# NEWS COVERAGE CONTRACT — Phase B

状态：**FROZEN before implementation**  
日期：2026-09-13  
依据：`NEWS_COVERAGE_AUDIT.md` 已确认 `GLOBAL_QUERY_STARVATION`

## 1. 范围与版本

- 版本：`0.9.1`（`0.9.0` 的兼容性 bugfix）。
- 只修 Watchlist 新闻覆盖、公平调度、identity relation merge 与左栏 24h count。
- 不修改 Workspace 架构、Newsfeed 布局、CatalystEvent、Incident、Provider 集合、凭证方式或数据库 schema。

## 2. Coverage Window

- 唯一默认窗口：`news_coverage_window_hours=24`，配置化且必须为正整数。
- Watchlist count、HAS_NEWS/CHECKED_ZERO 判断、启动 backfill 和验收 audit 使用同一窗口。
- 正常增量轮询仍可使用较短 overlap；首次启动的 Alpaca fast path 对当前进程执行一次有界 24h backfill，之后恢复增量窗口。

## 3. Watchlist News Count

`新闻 N` = `[as_of - window_hours, as_of]` 内，与 ticker 的真实 `related_symbols` 关联的 unique NewsItem ID 数量。

- 不是 database lifetime count。
- 不是前端已加载 Newsfeed 数量。
- 不是 global latest-200 slice。
- 25 小时前的新闻不计入 24h count。

## 4. Finnhub Per-symbol Budget

- 新配置：`finnhub_max_items_per_symbol=20`。
- 本轮选中的每个 symbol 必须串行获得一次真实请求机会；每个 symbol 最多保留 20 条。
- 结果总量最大为 `selected_symbols * per_symbol_limit`，不再存在第一只 ticker 吃满整组 budget 后提前返回。
- 沿用现有 Finnhub limiter、timeout、cooldown 和串行请求；不并发扇出。

## 5. Fair Scheduler

- 保留 `finnhub_symbols_per_round` 作为每轮大小。
- service 内存保存 `symbol -> last_checked_at_utc`；不新增表，重启后重新开始公平轮询。
- 正常轮询按以下稳定顺序选取：未成功检查过 → last_checked 最旧 → 当前窗口零覆盖 → Active Incident boost → 原 Watchlist 稳定顺序。
- Incident priority 只能触发现有 cooldown/limiter 内的有界即时刷新；完成后恢复正常公平队列，不能永久饿死其他 ticker。
- `last_checked_at_utc` 只在该 symbol 的 coverage 请求成功返回（包括空数组）后更新；失败、退避或未请求不得标记已检查。
- PM 验收补充（2026-09-13，失败隔离实现前）：请求失败的 symbol 单独记录内存 attempt 时间用于轮转，不能永久占据未查询队首；此时间不进入 last_checked 或 CHECKED_ZERO。单股失败保留其他成功结果，后续请求仍遵守原 limiter；整源失败继续退避。

## 6. Coverage Status

- `HAS_NEWS`：窗口内 count > 0，不要求本轮已查询。
- `CHECKED_ZERO`：窗口内 count = 0，且该 symbol 已有成功 coverage query 时间。
- `UNQUERIED`：窗口内 count = 0，且当前进程没有成功 coverage query 证据。
- Provider 错误不等于 CHECKED_ZERO。

## 7. Identity Relation Merge

- 沿用现有 NewsItem identity：优先 provider + provider_article_id，其次现有 canonical URL/identity。
- 相同 identity 再出现时，只新增合并 `related_symbols`：trim、uppercase、unique、字母排序。
- headline、source、URL、published_at 等字段继续沿用现有代表项/更新规则，本阶段不另造跨 Provider clustering。
- provider adapter 的 seen 必须由 set/discard 改为 identity accumulator；persistence 对既有 ID/canonical URL 必须 union relation，并复用 `upsert_news_items()`。
- 历史 NewsItem 不删除；代码修复后执行一次有界增量 24h backfill。

## 8. API

只新增方案 B，不同时扩展其他 Watchlist/workspace API：

`GET /api/news/coverage`

```json
{
  "window_hours": 24,
  "as_of_utc": "2026-09-13T19:00:00+00:00",
  "window_start_utc": "2026-09-12T19:00:00+00:00",
  "symbols": {
    "NVDA": {
      "count": 25,
      "latest_news_at_utc": "2026-09-13T18:50:00+00:00",
      "last_checked_at_utc": "2026-09-13T18:55:00+00:00",
      "status": "HAS_NEWS"
    },
    "INTC": {
      "count": 0,
      "latest_news_at_utc": null,
      "last_checked_at_utc": null,
      "status": "UNQUERIED"
    }
  }
}
```

- symbol 集合固定来自当前 `config/watchlist.yaml`，不接受任意用户输入。
- count/latest 由现有 `news_items` 一次只读聚合获得，不按 ticker 发 API 请求。
- endpoint 只读，不触发同步或公网请求。

## 9. Frontend

- `use-market-feed` 与其他已有 REST 并行读取 coverage endpoint。
- `watchlist-pane` 只使用 coverage response 的 count。
- endpoint 不可用或 symbol 缺失时隐藏 badge；禁止回退到 global top-200 本地计数。
- 本阶段不改变 Watchlist/Newsfeed/Details 的布局、导航或 selection state。

## 10. Logging

每个实际 coverage 请求记录一条 `news_coverage_query`，字段仅为：

- provider
- symbol
- started_at_utc
- returned_items
- stored_items

不得记录 API key、Secret、Authorization header、完整环境变量或正文。

## 11. 验收与回滚

- 必须覆盖 Phase B 文档 TEST A–J；真实 smoke 至少 NVDA、INTC、AVGO、AMD、MU。
- 验收必须证明 INTC HTTP 请求实际发生、Provider 有新闻时 DB 与 coverage API 不再为 0。
- 无 OpenD cloud 路径保持正常；不删除历史数据。
- 回滚：revert 独立 Phase B 实现提交；无需删除数据库或 `.env`。
