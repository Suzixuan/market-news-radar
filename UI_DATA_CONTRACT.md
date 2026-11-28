# UI_DATA_CONTRACT — M8 前端可展示字段契约（v0.7.0）

本文件是工作台的**唯一字段准入清单**。规则：

- `YES`：当前 API 可真实提供，可上屏。
- `PARTIAL`：存在但覆盖/精度有限，只能按注明的受限方式展示。
- `NO`：不存在或语义未稳定，**生产 UI 必须隐藏**，不得用 fallback 创造事实。
- `FALLBACK` 只允许：隐藏、`—`、`未知`、真实日期精度、空态、受限提示；**禁止**任何默认值（如 `?? "Reuters"`、`?? "AI 分析"`）。
- 依据来源：`backend/app/models/news.py`、`backend/app/api/*.py`、`frontend/lib/api.ts` 与真实响应样本 `smoke-evidence/m8-api-audit.json`。

## 1. Watchlist / QuoteState（`GET /api/quotes`）

| FIELD | AVAILABLE? | SOURCE/API | NULLABILITY | PRECISION | PRODUCTION DISPLAY | FALLBACK |
|---|---|---|---|---|---|---|
| `symbol` | YES | `/api/quotes[].symbol` | 非空 | — | 左栏行首、chips、右栏标题 | — |
| `available` | YES | `/api/quotes[].available` | 非空 bool | — | `false` → 该行“行情不可用”灰态 | 灰态 |
| `quote.last_price` | YES | `/api/quotes[].quote.last_price` | 仅 `available=true` 时存在 | 源精度，前端 2 位小数 | 左栏“最新价” | `—` |
| `change_day_pct` | YES | `/api/quotes[].change_day_pct` | 可空（无 `prev_close`） | 由 `last/prev_close` 计算 | 左栏涨跌幅（`pos`/`neg`） | `—` |
| `quote.observed_at_utc` | YES | `/api/quotes[].quote.observed_at_utc` | 可空 | 秒/毫秒 UTC | 左栏 title 提示、右栏 ticker 详情 | `—` |
| `updated_at_utc` | YES | `/api/quotes[].updated_at_utc` | 可空 | UTC | 右栏 ticker 详情“行情时间” | `—` |
| `quote.market_session` | PARTIAL | `/api/quotes[].quote.market_session` | `UNKNOWN` 常见 | 枚举 | **不上屏**（内部枚举，M8 不新增映射） | 隐藏 |
| `quote.open/high/low/volume/turnover` | YES | 同上 | 可空 | 源精度 | 仅 `/watchlist` 完整页可用；工作台左栏不展示 | 隐藏 |
| `quote.provider` | PARTIAL | `/api/quotes[].quote.provider` | 非空 | `mock|moomoo` | 只在 `/system` 显示（经 `providerLabel`），工作台不显示 | 隐藏 |

## 2. NewsItem（`GET /api/news?symbol=&limit=`）

| FIELD | AVAILABLE? | SOURCE/API | NULLABILITY | PRECISION | PRODUCTION DISPLAY | FALLBACK |
|---|---|---|---|---|---|---|
| `id` | YES | `/api/news[].id` | 非空 | 稳定 ID | 仅作 React key / 选中标识，不上屏 | — |
| `title` | YES | `/api/news[].title` | 非空（空标题在模型层丢弃） | 原始标题 | 新闻行主文本（最多 2 行截断） | 无（必有） |
| `source` | YES | `/api/news[].source` | 模型层永不 null（缺失时后端写 `unknown`） | provider 提供的来源名 | 新闻行来源列；值等于内部占位 `unknown` 时显示 `未知来源`；**绝不**用 `provider` 或 `Reuters` 顶替 | `未知来源` |
| `provider` | PARTIAL | `/api/news[].provider` | 非空 | `moomoo|wallstreetcn|mock` | 不上屏为“来源”；仅用于 `/system` 内部统计（本轮不展示） | 隐藏 |
| `provider_id` | NO | `/api/news[].provider_id` | 可空 | 内部 ID | **禁止上屏** | 隐藏 |
| `normalized_title` | NO | `/api/news[].normalized_title` | 非空 | 去重文本 | **禁止上屏**（内部字段，非用户事实） | 隐藏 |
| `url` | PARTIAL | `/api/news[].url` | 可空 | http(s) | 存在且通过 `safeExternalUrl` 才渲染“打开原文 ↗”（`target=_blank rel="noopener noreferrer"`） | 隐藏链接 |
| `published_at_utc` | YES | `/api/news[].published_at_utc` | 非空 | **见 §7：真实精度可能是日级** | 行时间：当天 `HH:MM`，非当天 `MM/DD HH:MM`；无法证明分钟精度时用日级/“时间精度不足” | `—`（不用当前时间） |
| `source_time_raw` | NO | `/api/news[].source_time_raw` | 可空 | 源原始字符串 | **不上屏**（内部原文，避免与规范化时间混淆） | 隐藏 |
| `related_symbols` | PARTIAL | `/api/news[].related_symbols` | **可为空数组** | provider 返回的关联代码 | 有值才渲染 ticker chips；**空数组 → 不渲染 chips，也不推断代码** | 隐藏 chips |
| `category` | NO | `/api/news[].category` | 可空 | 语义未稳定（`news_sub_type` / fixture 自定义） | **不上屏**（见 §7） | 隐藏 |
| `raw_text` | PARTIAL | `/api/news[].raw_text` | 可空 | provider 原文（未改写） | 仅在新闻详情右栏渲染，标题为“来源文本（Provider 原文，未改写）”；空则不渲染该模块 | 隐藏模块 |
| `fetched_at_utc` | NO | `/api/news[].fetched_at_utc` | 非空 | 抓取时间 | **禁止冒充发布时间** | 隐藏 |

## 3. NewsItem ↔ CatalystEvent 关系（可证明映射）

| FIELD | AVAILABLE? | SOURCE/API | NULLABILITY | PRECISION | PRODUCTION DISPLAY | FALLBACK |
|---|---|---|---|---|---|---|
| 新闻是否“有催化” | YES（可证明） | `/api/catalyst-events[].news_item_ids` 包含该 `news.id` | 列表可为空 | 精确集合关系 | `有催化` Tab、行内“催化”标记 + 事件标题（来自同一 CatalystEvent） | 无映射 → 视为无催化，**不影响可见性** |
| 新闻所属事件 | YES | 同上 + `events[].id/headline/published_at_utc` | — | — | 右栏新闻详情“关联催化事件”链接 | 隐藏模块 |
| 新闻 ↔ MarketEvent evidence | YES | `/api/market-events[].evidence[].news_id` | 列表可为空 | 精确集合关系 | 仅用于把新闻证明关联到该 MarketEvent 的 `symbol`（联动过滤/计数），**不展示旧 MarketEvent 语义** | 隐藏 |
| 新闻 sentiment / importance / impact / AI 分析 | NO | — | — | — | **隐藏**（数据不存在） | 隐藏 |

## 4. Incident（`GET /api/incidents`, `/api/incidents/{id}`）

| FIELD | AVAILABLE? | SOURCE/API | NULLABILITY | PRECISION | PRODUCTION DISPLAY | FALLBACK |
|---|---|---|---|---|---|---|
| `id` / `symbol` | YES | `/api/incidents[].*` | 非空 | — | 右栏 ticker 详情“异动”行 | — |
| `direction` | YES | 同上 | 非空 | `UP|DOWN` | “上涨/下跌” | 隐藏 |
| `first/last_detected_at_utc` | YES | 同上 | 非空 | UTC | 触发窗口（右栏/`/moves`） | `—` |
| `latest_price` / `latest_change_pct` | YES | 同上 | `latest_change_pct` 可空 | 源精度 | 右栏异动行幅度 | `—` |
| `trigger_count` / `trigger_types` | YES | 同上 | 非空 / 可空数组 | 计数 / 枚举 | “N 次触发” + `moveTypeLabel` 映射 | `价格异动` |
| `lifecycle_status` | YES | 同上 | 非空 | `ACTIVE|CLOSED` | `进行中/已结束` | 隐藏 |
| `investigation_status` | YES | 同上 | 非空 | `INVESTIGATING|NO_CATALYST|CATALYST_FOUND` | 独立 badge（视觉上与新闻/催化区分），**不得**包装成新闻 | `未知` |
| `catalyst_event_id` / `catalyst_headline` | YES | 同上 | 可空 | — | 存在才显示“查看催化 →” | 显示展开/无原因提示 |
| “无价格反应”等判断 | NO | — | — | — | **隐藏**（当前字段无法可靠证明） | 隐藏 |

## 5. CatalystEvent（`GET /api/catalyst-events`, `/api/catalyst-events/{id}`）

| FIELD | AVAILABLE? | SOURCE/API | NULLABILITY | PRECISION | PRODUCTION DISPLAY | FALLBACK |
|---|---|---|---|---|---|---|
| `id` / `headline` / `summary` | YES | `/api/catalyst-events[].*` | 非空 | 后端生成（基于真实 evidence） | 催化卡/右栏催化详情 | — |
| `event_type` | YES | 同上 | 非空 | `DIRECT|INDIRECT|MACRO|TRADING` | badge（`catalystEventTypeLabel`） | `事件` |
| `published_at_utc` | YES | 同上 | 非空 | 真实证据时间 | 事件时间 | `—` |
| `symbols` | YES | 同上 | 可为空数组 | 真实关系 | chips | 隐藏 |
| `symbol_impacts[].impact_change_pct` | YES | 同上 | **可空**（源值为空保持 null） | **关联时冻结** | 事件卡/详情“事件影响”，`null → —` | `—` |
| `symbol_impacts[].impact_observed_at_utc` | YES | 同上 | 可空 | 冻结时刻（Incident `last_detected_at_utc`） | “影响时间” | `—` |
| 现价 / 当前涨跌 | YES（分离） | `/api/quotes` | 可空 | 实时 | **仅在事件详情的独立列展示**，标注“现价/当前涨跌”，绝不与冻结快照混用 | `—` |
| `news_count` / `incident_count` | YES | 同上 | 非空 | 计数 | “N 个来源 · 影响 M 只” | — |

## 6. Provider / runtime status（`/api/news-provider-status`, `/api/runtime-status`, `/api/provider-status`, `/api/health`）

| FIELD | AVAILABLE? | SOURCE/API | NULLABILITY | PRECISION | PRODUCTION DISPLAY | FALLBACK |
|---|---|---|---|---|---|---|
| `provider_statuses.search/flash.state` | YES | `/api/news-provider-status` | 非空 | `starting|connected|ok|degraded|reconnecting|unavailable|closed` | 顶部胶囊（安静态/受限态）、工作台降级条、`/system` | `未知` |
| `provider_statuses.*.last_error` | YES | 同上 | 可空 | provider 原文（截断 500） | 仅 `/system` + 工作台降级条摘要 | 隐藏 |
| `provider`（quote） | YES | `/api/provider-status` | 非空 | `mock|moomoo` | `/system`（`providerLabel`） | 隐藏 |
| `runtime.uptime_seconds` / `websocket.*` / `news.queue_*` | YES | `/api/runtime-status` | 可空 | 真实计数 | `/system` | `—` |
| `runtime.news.last_investigation_*` | YES | 同上 | 可空 | UTC | `/system` | `—`、`尚未…` |
| `health.version` | YES | `/api/health` | 非空 | 后端版本字符串 | 仅 `/system`；**工作台 Header 不显示版本号** | 隐藏 |

## 7. 关键口径说明（必须遵守）

1. **`source` 与 `provider` 不得互换**：`source` 是 provider 提供的来源媒体名（如 `PR Newswire`、`华尔街见闻`）；`provider` 是接入实现（`moomoo`/`wallstreetcn`/`mock`）。缺失 `source` 时显示 `未知来源`，**禁止**回退到 `provider` 或 `Reuters`。
2. **时间精度**：`published_at_utc` 只在后端能解析出真实时间时存在。Moomoo Search News 目前常只有 `M/D` 精度，这类行会被后端**丢弃并标记 degraded**，因此不会出现在 Newsfeed；若未来出现日级精度条目，UI 只允许显示真实日期或“时间精度不足”，**禁止**生成分钟级或“N 分钟前”。
3. **`related_symbols` 为空不等于无关**：华尔街见闻快讯的 `related_symbols` 由 provider 构造为空数组，快讯仍可能通过 CatalystEvent 的 `news_item_ids` 与自选股产生可证明关联。**因此新闻可见性不得依赖该字段**；它只决定是否渲染 ticker chips。
4. **`category` 隐藏**：Moomoo 路径来自 `news_sub_type`，mock/fixture 路径为自由字符串（如 `EARNINGS`、`宏观`），语义未稳定 → 不上屏。
5. **`raw_text` 只在详情右栏**：作为 provider 原文展示并明确标注“未改写”，不作为标题或摘要替代品；为空则不渲染。
6. **`UNKNOWN` / `NO_CATALYST` 只表示“当前没有已验证的催化关系”**，不代表利好/利空/无影响；UI 文案必须表述为“未找到可靠催化”而不是“没有影响”。
7. **冻结快照 vs 实时行情**：`symbol_impacts` 是关联时快照（M7 已冻结）；实时行情只能来自 `/api/quotes` 且必须单独标注。
