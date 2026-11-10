# INFORMATION_ARCHITECTURE_AUDIT.md — M7 V1 信息架构审计

- 审计对象：`review/m7-information-architecture`（父提交 `7b7a2b5`，含已验收 UI 提交 `60cc8b9`）
- 审计基准：实际代码、SQLite schema（v3 → v4）与运行中的 REST/WS 契约，不基于截图或口述
- 结论先行：**当前把三类对象混在一条链路上**。`MoveEvent`（信号）被直接当作用户首页数据源，
  `MarketEvent`（单 ticker 的催化判断）被当作“事件”，`NewsItem`（现实事件的一条报道）
  没有聚合层。M7 通过加法迁移引入 `Incident` 与 `CatalystEvent` 两层，旧表与旧 API 全部保留。

## 1. 当前对象关系（M6 结束时的真实链路）

```
QuoteProvider ──quote──▶ QuotePipeline._ingest
                              │  MoveDetector（阈值全部来自 config/detection.yaml）
                              ▼
                       move_events（raw，一行一次触发）
                              │  pipeline.move_event_sink
                              ▼
                    InvestigationService.enqueue（PriorityQueue）
                              │
        ┌─────────────────────┴─────────────────────┐
        │ Search News（mock/moomoo）+ flash 快讯      │
        ▼                                          ▼
   NewsDeduper.dedupe（精确 key + 模糊 sim>0.82）  news_items（news_items 表）
        │
        ▼
   MarketEventBuilder（DIRECT→INDIRECT→MACRO→TRADING→UNKNOWN）
        │
        ▼
   market_events（**每个 MoveEvent 一条**，evidence ≤5）
        │
        ▼
   /api/market-events、WS market_event envelope、前端 Moving Now / watchlist 首页
```

- `QuoteState`：`/api/quotes` + `quote` envelope，只有当前值（无历史），用于 Watchlist。
- `Incident`：**当前不存在**。用户看到的“异动行”就是 `market_events` 行。
- `CatalystEvent`：**当前不存在**。现实事件被切成每个 ticker/MoveEvent 一份 `market_events`。

## 2. 同 ticker 多次出现的实际代码路径

1. `MoveDetector.on_quote()` 同一 symbol/direction 在 `cooldown_minutes=15` 内只发一次；
   超过冷却窗口会再次触发 → `move_events` 新增一行。
2. `QuotePipeline._ingest()` 每条被接受的 MoveEvent 都会 `insert_move_event()` 并广播
   `move_event`，同时经 `move_event_sink` 入队调查。
3. `InvestigationService._investigate()` 对 **每个 MoveEvent** 独立执行一次搜索/去重/催化判定，
   产出 `MarketEvent(id=me_sha256(move_event_id))`（`market_events.move_event_id` UNIQUE）。
4. 前端 `/`（Moving Now）直接渲染 `GET /api/market-events` 的原始列表。

→ 结果：同一只股票在一个交易时段内可能产生多条 `market_events`，用户在首页看到多张
“同一只股票、同一方向、时间相近”的卡片，无法区分“一个新异常”与“同一异常的多次触发”。

## 3. UNKNOWN / 无催化 MarketEvent 为什么进入首页

- `MarketEventBuilder.build()` 在没有任何 DIRECT/INDIRECT/MACRO/TRADING 证据时返回
  `catalyst_type="UNKNOWN"`、`headline="暂未找到明确新催化"`、`evidence=[]`，并且
  `InvestigationService` **无条件** `upsert_market_event()`。
- `/api/market-events` 也不做任何过滤，前端首页把它与有催化的事件同等渲染。

→ 结果：首页被大量“无信息”卡片占据，违反 `EXCEPTION > NORMAL STATUS` 与
“无催化不应占据催化首页”的产品不变量。

## 4. 一条现实新闻为什么形成多个 ticker-specific MarketEvent

- `NewsDeduper` 只在**单次调查批次内**去重；跨 ticker（LITE/COHR/AAOI/GLW 各自的调查）
  没有任何共享结构。
- `market_events.evidence` 是 JSON 数组，只在单个 MarketEvent 内部保存 `news_id`；
  没有 `news_id → event` 的反向索引。
- 因此同一条 Verizon–Corning 新闻会被 4 个 ticker 各自写入自己的 `market_events`，
  数据库中没有“这是一条现实事件”的对象。

→ 结果：用户看到 4 条互不相关的卡片，实际是同一条新闻；也无法反问“这条新闻影响了哪些股票”。

## 5. 现有数据与 API 的可复用性

| 现有对象 | 可复用 | 不能直接满足 |
| --- | --- | --- |
| `move_events` | 全部保留为 raw 历史；Incident 的 `trigger_count/first/last/latest` 都由它推导 | 没有聚合层，也没有生命周期 |
| `news_items` | 全部保留；CatalystEvent 通过关系表引用，不删除历史 | 没有跨 ticker 的簇对象 |
| `market_events` | 作为兼容读路径保留；`catalyst_type` 语义直接复用为 CatalystEvent 的 `event_type`（仅有效类型） | 一条 = 一个 MoveEvent，粒度错误 |
| `NewsDeduper` | 精确 key（provider_id → canonical URL → normalized title）+ 模糊 `sim > threshold` 规则可精确复用为“簇”判定 | 只返回代表项，丢弃被合并来源 → 需要新增 `cluster()` 返回全部成员 |
| `/api/move-events`、`/api/market-events`、`/event/[id]` | 保留为兼容/回滚路径 | 不应再作为首页数据源 |
| WS `quote/move_event/provider_status/market_event` | 全部保留 | 没有任何“聚合对象更新”通知 |

## 6. 关系与不变量（M7 引入）

- `incidents`：一个 ticker 的当前异常；同 ticker 同时最多一个 `ACTIVE`。
- `incident_move_events(incident_id, move_event_id)`：`move_event_id` **UNIQUE**，保证
  同一个 raw MoveEvent 不会被计入两次（幂等、可重放）。
- `catalyst_events` + `catalyst_event_news` + `catalyst_event_symbols`：一条现实事件可以
  关联多个 `NewsItem`（保留每个来源）与多个 ticker。
- `incidents.catalyst_event_id`：多个 Incident 可以指向同一个 CatalystEvent。
- 核心不变量：`CURRENT STATE(QuoteState) != SIGNAL(Incident) != CATALYST(CatalystEvent)`。

## 6.1 数据口径澄清：事件影响快照（PM 2026-09-11 补充）

`catalyst_event_symbols` 除了 `(catalyst_event_id, symbol)` 之外，还保存**关联当时**的影响快照：

- `impact_change_pct`：从该 symbol 关联 Incident 当时的 `latest_change_pct` 复制；
  源值为空（1m/5m/15m/day/gap 全空）则保持 `NULL`，禁止猜测。
- `impact_observed_at_utc`：使用该 Incident 当时的 `last_detected_at_utc`；
  禁止用当前时间兜底。

冻结语义由 DB 层保证：关系写入使用 `INSERT OR IGNORE`，同一
`(catalyst_event_id, symbol)` 首次写入后不再更新，因此后续 `QuoteState`/`Incident`
更新不会让既有快照漂移。UI 默认在事件卡展示该快照（标注“事件影响 · 时间”）；
只有在事件详情页同时展示实时行情时，才单独标注“现价/当前涨跌”，两类数值严格分列。
本澄清不新增指标或数据源，仅复用既有 `latest_change_pct` / `last_detected_at_utc`。
## 7. 迁移风险、兼容策略与回滚

**迁移（schema v3 → v4，纯 additive）**

- 只新增 5 张表与索引，`SCHEMA_VERSION` 递增为 `4`；不 drop/rename 任何旧表、不改旧列。
- 每个迁移在 `BEGIN IMMEDIATE … COMMIT` 中执行，失败即回滚且**不写 `schema_migrations`**
  （测试 `test_case8b_failed_migration_leaves_no_partial_schema` 覆盖）。
- 不做猜测式全量回填：新对象**只从新 MoveEvent 开始生成**。历史 `move_events` /
  `market_events` / `news_items` 原样保留，`/api/incidents` 对旧库返回空列表（诚实，不补数据）。

**兼容策略**

- 旧接口 `/api/move-events`、`/api/market-events`、`/api/market-events/{id}` 行为不变，
  旧页面 `/event/[id]` 保留；前端只是不再把它们当默认首页数据源。
- 旧路由 `/settings` 通过 301/重定向保留到新 `/system`，避免旧书签失效。
- WS 只新增 `incident_updated`（仅提示刷新 REST，不承载业务数据）；既有 envelope 不变，
  前端对未知类型静默忽略。

**风险与缓解**

| 风险 | 缓解 |
| --- | --- |
| 聚合窗口把两次独立异动合并 | 窗口可配（`MNR_INCIDENT_TIMEOUT_MINUTES`，默认 30，必须 > 0）；方向反转必定新建 |
| 迟到/乱序 MoveEvent 破坏“最多一个 ACTIVE” | 迟到事件超出窗口下界时落库为 `CLOSED` 历史，不产生第二个 ACTIVE |
| 跨批次重复创建 CatalystEvent | 先按 `news_id` 交集复用既有事件；否则用簇成员 id 的 SHA-256 稳定键（非 Python `hash()`） |
| 不可靠证据被升级成更高置信度 | `UNKNOWN`/空证据严禁创建 CatalystEvent；关联到既有事件时**不升级** `event_type` |
| 旧库迁移失败 | 事务化迁移 + 失败不记录版本 + 重复 init 可重试（三个场景均有测试） |

**回滚**

- 回到 `7b7a2b5` 即恢复旧架构与旧 UI；新表可原样保留（旧代码不读它们），
  也可在确认无引用后手动删除——回滚不依赖删除任何用户数据。

## 8. 本次实现的落点（与任务包第七节验收案例对应）

| 步骤 | 落点 |
| --- | --- |
| 聚合 | `backend/app/services/incident_service.py` + `incidents`/`incident_move_events` |
| 现实事件 | `catalyst_events`/`catalyst_event_news`/`catalyst_event_symbols` + `NewsDeduper.cluster()` |
| 只读 API | `backend/app/api/incidents.py`、`backend/app/api/catalyst_events.py` |
| 页面 | `/events`、`/events/[id]`、`/moves`、`/watchlist`、`/system`（`/settings` 兼容重定向，`/` → `/events`） |
| 验收 | `backend/tests/test_m7_information_architecture.py`（案例 1–9）+ `design-evidence/v0.6.0-candidate.1/`（案例 10） |
