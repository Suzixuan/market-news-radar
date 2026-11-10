# NO_OPEND_MIGRATION_PLAN — M8.1 实施计划（v0.8.0）

本计划在 `PROVIDER_MIGRATION_AUDIT.md`、`PROVIDER_DATA_CONTRACT.md` 之后编写，是唯一实现依据。
范围：Provider 适配、独立自选股新闻同步、additive API/status、脚本、必要最小前端状态适配。
**不修改** MoveDetector / Incident 聚合 / Catalyst 规则 / News Ranking / M8 布局。

## 1. 运行模式与配置（唯一解析结果）

三个模式由脚本显式注入，并在 backend 解析为**一个** `mode` 值（可注入测试）：

| 模式 | quote | news 主源 | news 补充 | flash | 需要 OpenD |
|---|---|---|---|---|---|
| `mock` | mock | mock | disabled | mock_flash | 否 |
| `cloud` | finnhub | alpaca | finnhub | wallstreetcn | **否** |
| `moomoo` | moomoo | moomoo | disabled | wallstreetcn | 是（显式选择） |

- `Settings.provider_mode: Literal["mock","cloud","moomoo"] | None`；`None` 时由 `resolve_provider_mode()` 纯函数推导：
  任一 provider 为 `moomoo` → `moomoo`；任一为 `alpaca`/`finnhub` → `cloud`；否则 `mock`。
- 细化变量：`MNR_QUOTE_PROVIDER`、`MNR_NEWS_PROVIDER`（主源）、**新增** `MNR_NEWS_SUPPLEMENT_PROVIDER`、
  `MNR_FLASH_NEWS_PROVIDER`；凭证 `MNR_ALPACA_API_KEY_ID`、`MNR_ALPACA_API_SECRET_KEY`、`MNR_FINNHUB_API_KEY`。
- base URL 可覆盖（仅配置，不自动探测）：`MNR_ALPACA_BASE_URL`、`MNR_FINNHUB_BASE_URL`，
  默认官方地址；用于离线 stub smoke。任何情况下都**不**根据网络/OpenD 状态自动切换模式。
- 启动解析结果（mode + 每个 provider 的 selected/configured/status）暴露到 `/api/news-provider-status` 与
  `/api/runtime-status`。缺凭证时 backend **照常启动**，状态为 `credentials_missing`，不生成任何 mock 数据。

## 2. Provider 生命周期

```
build_quote_provider(mode)      -> mock | moomoo | finnhub      (QuoteProvider)
build_news_primary(mode)        -> mock | moomoo | alpaca       (NewsProvider)
build_news_supplement(mode)     -> disabled | finnhub           (NewsSupplementProvider)
build_flash_provider(mode)      -> mock_flash | wallstreetcn    (FlashNewsProvider|None)
```

- 新增 `QuoteProviderError(message, reason_code=...)`（`providers/base.py`），Finnhub quote 用它上报
  `credentials_missing/credentials_invalid/rate_limited/timeout/provider_error`。
- `QuotePipeline` 只新增一件事：把 provider 抛出的 `reason_code` 写入 `ProviderStatus.reason_code`（additive 字段）。
  连接/流失败语义、退避序列、`latest_snapshot()`、WS 广播全部不变。
- 新闻 provider 连接沿用 `InvestigationService.start()` 的 20s 有界降级逻辑；同步服务自己再兜一层
  `connect()`（幂等）。
- shutdown：`WatchlistNewsSyncService.stop()` 取消任务 → 关闭自身持有的 HTTP client/provider（幂等、可重复）。

## 3. WatchlistNewsSyncService（新增，独立于 MoveEvent）

```
WatchlistNewsSyncService(
    *, mode, config: NewsConfig, primary: NewsProvider, supplement: NewsProvider|None,
    watchlist_symbols: list[str], db_path, registry: ProviderStatusRegistry,
    deduper: NewsDeduper, priority_cooldown_seconds, clock=utc_now,
    session_resolver: Callable[[], str] | None = None,
)
```

职责与流程（每轮）：

1. 读取当前 watchlist（启动时快照 + `set_symbols()` 供未来热更新）。
2. `session = session_resolver()`（默认 `"UNKNOWN"`；项目无可靠日历，见 `API_LIMITATIONS.md`）。
3. **主源（Alpaca）**：多 symbol 单请求（`symbols=` 分批，默认每批 20 个），
   `start = now - lookback - overlap`、`end = now`、`sort=desc`、`limit=page_limit`，
   按 `next_page_token` 分页但最多 `max_pages` 页（防漏页 + 有界）。
4. **补充源（Finnhub）**：按 symbol **轮转**（每轮 `symbols_per_round` 个），`from/to` 为日期级窗口
   （`lookback_days`），每请求前经 provider-specific `SlidingWindowRateLimiter`。
5. 合并 → `NewsDeduper.cluster()`（既有契约：同批次跨 Provider 精确+模糊去重）→ canonical URL 跨轮次防重
   （只读辅助 `list_news_identity_window`）→ `upsert_news_items()`（幂等）。
6. 每个 Provider 独立 try/except：失败只更新**自己**的 registry 条目（`last_attempt_at_utc`/`last_error`/`reason_code`），
   **不更新** `last_success_at_utc`；另一个新闻源、quote pipeline、flash、REST 全部继续工作。
7. 成功且有新行时广播 WS `{"type":"news_updated","data":{"new_items":N}}`（additive 提示，不带业务内容）。
8. 失败轮次的退避：provider 级指数退避（1/2/4/8…上限 `retry_max_seconds`）+ jitter；429 时按
   `Retry-After`（若有）冷却，否则用 `rate_limit_cooldown_seconds`。
9. 无符号/无 watchlist 时休眠一个周期，不做忙轮询。

**周期（可配置；无日历时全部回退到常规档并在文档声明）**：

| Provider | 常规 | 盘前/盘后 | 休市 | 默认实际使用 |
|---|---:|---:|---:|---|
| Alpaca News | 120s | 300s | 900s | `UNKNOWN` → 120s |
| Finnhub News | 300s | 600s | 1800s | `UNKNOWN` → 300s |
| Finnhub Quote | 30s | 30s | 60s | provider 内部固定 30s（`quote_poll_seconds`） |

**优先级刷新**：`request_priority(symbols, reason)`（非阻塞）→ 若该 symbol 距上次优先刷新小于
`priority_cooldown_seconds`（默认 60s）则跳过；否则设置 `asyncio.Event` 唤醒主循环，在**同一** limiter/cooldown/
去重约束下做一次有界刷新。Incident/MoveEvent 只会走到这里，不会新建第二条不受控路径。

## 4. InvestigationService 的最小改动

- 调查开始时先把**已存储**的该 symbol 新闻并入候选集（`list_news_items(db_path, symbol=..., limit=search_limit*4)`），
  来源标记为既有 `NewsItem`（不伪造新鲜度）。
- 若注入了 `priority_refresh` 回调且该 symbol 未在 cooldown 内，则**先**请求一次有界优先刷新（await 一个有界等待），
  再读取已存储新闻；失败/超时不影响后续流程。
- 现有 `gateway.search(...)`（Moomoo/mock 关键词搜索）路径**保持不变**；Alpaca 的 `search()` 对非 ticker 查询返回 `[]`。
- `_window_filter`（lookback 窗口）、`sort_items`、`MarketEventBuilder`、`on_result` 回调全部不变 —
  即 Catalyst 判断与 News Ranking 语义零改动。

## 5. API（只做 additive）

`GET /api/news` 兼容 `symbol=&limit=`（上限 200、默认 30、`published_at_utc DESC` 不变），新增：

| 参数 | 语义 | 非法值 |
|---|---|---|
| `symbols=NVDA,LITE` | 多 symbol（与 `symbol` 取并集；匹配 `related_symbols`） | 空串 → 忽略；超过 32 个 → 400 |
| `provider=alpaca` | 精确匹配 `provider` | 未知 provider → 400 |
| `source=PR Newswire` | 大小写不敏感精确匹配 `source` | — |
| `since=<RFC3339>` | `published_at_utc >= since`（UTC） | 无法解析 → **400** |
| `watchlist=true` | 限制为当前 watchlist 的 symbol | `true/false` 以外 → 400 |
| `limit=` | 保持现有 1–200 与排序语义 | 越界 → 422（fastapi 既有行为） |

多条件为 AND（`symbol`/`symbols` 内部为 OR），排序与 limit 在 SQL 层完成（先过滤后 limit）。
返回体仍为 `{count, limit, news:[NewsItem...]}`，不新增 UI 臆想字段。

`/api/news-provider-status`：保留 `provider_statuses.{search,flash}`（旧键语义不变），新增
`mode` 与 `providers[]`（见 `PROVIDER_DATA_CONTRACT.md` §6）。
`/api/runtime-status`：新增 `mode` 与 `providers[]`；既有键与空值语义不变。

## 6. 无 OpenD 启动路径

- `scripts/web-common.ps1`：`Get-ModeProviderEnvironment -Mode` 扩到 `mock|cloud|moomoo`；
  cloud 不写任何 Moomoo/OpenD 变量，写入 `MNR_PROVIDER_MODE=cloud` + 三组 provider 变量。
- `scripts/start-web.ps1`：只有 `-Mode moomoo` 做 OpenD 预检；`-Mode cloud` 增加**只读凭证诊断**
  （进程环境 → `backend/.env`，只打印“已配置/未配置”，绝不打印值），缺凭证时 `WARN` 后**继续启动**。
- `scripts/doctor-web.ps1`：新增 `-Mode`（默认 `auto`）。`cloud`/`mock` 时把 OpenD 报告为
  “不需要（当前模式）”，不再计为警告；三种模式的映射表全部打印。
- 缺凭证时 `/api/health`、`/api/runtime-status`、`/api/news-provider-status`、`/api/quotes`、`/api/news` 全部可用，
  状态诚实为 `credentials_missing`，页面显示“未配置数据源凭证”，不显示“实时”。

## 7. 前端最小适配（仅状态/文案/数据契约）

- `lib/api.ts`：`NewsProviderStatusesData` 增加 `mode` 与 `providers[]` 类型；`WsEnvelope` 增加 `news_updated`。
- `status-pill.tsx`：按 `mode` 与 selected provider 状态判定文案 —— `mock` → “开发 Mock 数据”；
  `credentials_missing` → “未配置数据源凭证”；全部健康且非 stale → “● 实时 + 本地时间”；否则“数据部分受限”。
- `system-status.tsx`：新增“运行模式”与逐 provider（角色/名称/已配置/状态/最近成功/是否 stale）小节。
- `newsfeed.tsx`：`mode=mock` 时在数据来源说明处加一行“开发 Mock 数据（非实时）”。
- `use-market-feed.tsx`：`news_updated` 与 `incident_updated` 一样只触发一次 REST 刷新。
- 不改布局、导航、Detail Panel、视觉 token。

## 8. 测试计划（全部离线，无网络、无凭证）

1. `tests/test_m8_1_cloud_providers.py`：Alpaca（多 symbol、分页、精确时间、空结果、重复页、429、401/403、5xx、
   超时、取消、无 key）、Finnhub News（逐 symbol、unix 时间、缺 id/字段、重复、429、5xx、超时、限流）、
   Finnhub Quote（正常、null/无效值、stale 时间、单 symbol 错误、整轮错误、恢复）；断言日志/状态不含密钥或 Authorization。
   传输层用注入的 `httpx.MockTransport`/stub fetcher，零真实请求。
2. `tests/test_m8_1_watchlist_sync.py`：无 MoveEvent 也写入 NewsItem；跨轮次/跨 Provider 去重不重复入库；
   优先刷新受 cooldown 与 limiter 约束；单 Provider 失败不影响其他源/REST/WS/quote；
   `last_success_at_utc` 不在失败时刷新；`/api/news` additive 参数与旧参数兼容；`since` 非法 → 400。
3. `tests/test_m8_1_mode_config.py`：模式解析（显式/推导）、cloud 不需要 OpenD、缺凭证状态的
   `credentials_missing` 表达、脚本映射纯函数（通过 PowerShell 断言在 smoke 中覆盖）。

## 9. 回滚

- 逐步提交：`docs:` → `feat: cloud providers` → `feat: watchlist sync` → `feat: truthful status` →
  `test:` → `docs: candidate`。回滚 = `git revert` 这些提交即可回到 `040a284` 行为：
  `cloud` 模式消失、脚本回到 `mock|moomoo`、同步服务不再注册；**不依赖**删除数据库、密钥或视觉候选。
- 数据库无 schema 变化 → 旧库无需任何迁移；`data/market.db` 不被本任务触碰（smoke 只用 `.run` 临时库）。

## 10. 真实凭证验收边界（PM-only）

- D **不**读取、**不**请求真实 Alpaca/Finnhub；所有 smoke 用本地 stub server。
- PM 需要验证：真实 key 下的 401/403 语义、套餐限额、`created_at` 实时性（Alpaca 是否 15 分钟延迟）、
  Finnhub company-news 的 symbol 覆盖与 `related` 字段、免费额度下的限流表现。
- 最终报告必须写：`REAL PROVIDER SMOKE: SKIPPED — PM-only credentials`。
