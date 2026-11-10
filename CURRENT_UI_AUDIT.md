# CURRENT_UI_AUDIT — M8 STEP 1 现状审计（只读）

- 目标版本：`0.7.0`（前端）。目标分支：`review/m8-desktop-news-workspace`。
- 审计基线：PM 派发提交 `26575b1`。
- 审计方式：只读检查 `frontend/**`、`backend/app/api/**`、`backend/app/models/**`、`backend/app/providers/**`（只读），并在隔离临时库 `.run/m8-audit/market.db`（mock provider）上抓取真实 API 响应样本 `smoke-evidence/m8-api-audit.json`。
- 本文件只记录现状与证据，不含实现；实现前必须先被本文件、`UI_DATA_CONTRACT.md`、`NEW_WORKSPACE_PLAN.md` 三份文档约束。所有结论均来自代码与真实响应，不引用设计稿臆测。

## 1. 结论摘要

1. 当前 `/` 是 `redirect("/events")`（`frontend/app/page.tsx`），进入的是 **CatalystEvent 列表页**。只有已经形成可靠 CatalytEvent 的现实事件才会出现；**没有任何 CatalystEvent 时页面只显示“暂无有可靠证据的催化事件”，而同一时刻数据库里可能已经存在真实 NewsItem**。这正是 M8 要解决的问题：CatalystEvent 目前是新闻可见性的准入条件。
2. 前端**从未调用 `GET /api/news`**。真实 NewsItem 目前只以两种间接形式出现：`/events/{id}` 的“证据来源”列表（来自 `/api/catalyst-events/{id}`），以及旧 `/event/{id}` 的 MarketEvent evidence。因此“自选股最近有什么新闻”在现有 UI 上**无法表达**。
3. 现有页面都是单列 `page-stack` 布局，没有左/中/右三栏，也没有 selection 状态；`frontend/components/` 下没有 watchlist 导航栏、newsfeed、detail panel 组件。
4. 顶层数据源 `MarketFeedProvider`（`frontend/lib/use-market-feed.tsx`）已具备单连接、单 WebSocket、断线重连、`incident_updated` 触发 REST 刷新的纪律，可复用；但需要在其中加入 `/api/news`，否则 Newsfeed 无数据来源。
5. 可复用资产充足：设计令牌与响应式断点（`frontend/app/globals.css`）、时间/数值格式化（`components/format.ts`）、枚举→中文映射（`components/presentation.ts`）、空态/错误组件（`components/status.tsx`）、状态胶囊（`components/status-pill.tsx`）、自选股表格与催化/异动行（`components/watchlist.tsx` / `events-page.tsx` / `moves-page.tsx`）。
6. 数据侧硬事实（来自真实响应样本）：`/api/news` 只支持 `symbol` 与 `limit`；NewsItem 的 `related_symbols` **可能为空数组**（华尔街见闻快讯由 provider 构造成空），因此**不能**用“related_symbols 是否命中自选股”作为新闻可见性条件，否则会隐藏真实新闻。

## 2. 现有路由与页面

| 路由 | 文件 | 现状 | 是否满足“先看自选股新闻” |
|---|---|---|---|
| `/` | `app/page.tsx` | `redirect("/events")`（307） | ✗ 直接进入催化页 |
| `/news` | — | 不存在 | ✗ 无完整 Newsfeed 入口 |
| `/events` | `app/events/page.tsx` → `components/events-page.tsx` | 一张 CatalystEvent 一张卡；受影响股票只显示冻结影响快照 | △ 只有催化，无 NewsItem |
| `/events/{id}` | `app/events/[id]/page.tsx` → `components/catalyst-event-detail.tsx` | 事件详情：受影响股票（冻结快照 / 现价 / 当前涨跌分列）、关联异动、证据来源 | △ 新闻只作为“证据”出现 |
| `/moves` | `app/moves/page.tsx` → `components/moves-page.tsx` | Incident 列表，`进行中/全部` 过滤；无催化可展开触发历史 | ✓ 与新闻无关，保持 |
| `/watchlist` | `app/watchlist/page.tsx` → `components/watchlist.tsx` | 12 只自选股紧凑表（代码/最新价/涨跌幅/更新时间） | △ 只有行情，没有新闻导航 |
| `/system` | `app/system/page.tsx` → `components/system-status.tsx` | provider/WS/queue/error/uptime/新闻降级诊断 | ✓ 诊断页，保持 |
| `/settings` | `app/settings/page.tsx` | `redirect("/system")`（兼容旧书签） | ✓ 保持 |
| `/event/{id}` | `app/event/[id]/page.tsx` → `components/event-detail.tsx` | M3 旧 MarketEvent 详情（兼容路径） | ✓ 保持，不破坏 |

导航（`components/nav-items.ts`）当前只有 4 项：`催化事件 | 异动 | 自选股 | 系统状态`，顶部与移动底栏共用；桌面使用 `.nav-label-full`，移动使用 `.nav-label-short`。

## 3. 三种对象当前展示位置

| 对象 | 现有展示位置 | 现实缺口 |
|---|---|---|
| **QuoteState**（`/api/quotes`，12 行） | `/watchlist` 表格；`/events/{id}` 的“现价/当前涨跌”列 | 没有“左栏常驻自选股”的导航式用法 |
| **NewsItem**（`/api/news`） | 仅 `/events/{id}` 的“证据来源”与旧 `/event/{id}` 的 evidence | **没有任何新闻流页面**；无标题/来源/时间/URL 的独立展示 |
| **Incident**（`/api/incidents`） | `/moves` 列表；`/events/{id}` 的“关联异动” | 未与新闻/自选股在同一工作台联动 |
| **CatalystEvent**（`/api/catalyst-events`） | `/events` 列表、`/events/{id}` 详情 | 被当成新闻流的入口（本轮要纠正） |

## 4. 当前数据源（`use-market-feed.tsx`）

一次 `refreshRest()` 并发调用：`/api/quotes`、`/api/provider-status`、`/api/move-events?limit=80`、`/api/health`、`/api/market-events?limit=80`、`/api/news-provider-status`、`/api/runtime-status`、`/api/incidents?limit=100`、`/api/catalyst-events?limit=100`。

- **缺 `/api/news`**（本轮必须补，且不得新增 Backend 能力）。
- 纪律良好、可复用：单一共享 `MarketFeedProvider`；每个 effect 有局部 `disposed` 边界；`attemptRef` 只在真实成功或用户手动重试时复位；`incident_updated` 只触发一次 REST 刷新、不重建 WebSocket。
- `useMarketFeed()` 在无 Provider 时自建连接（`enabled:false` 防双连接），行为安全。

## 5. 可复用与必须替换

**直接复用（不改语义）**：`format.ts`（`fmtPct/fmtPrice/fmtTradeTime/percentSign/safeExternalUrl`，无有效时间返回 `—`，绝不用当前时间兜底）、`presentation.ts`（provider/incident/catalyst 枚举→中文）、`status.tsx`（`EmptyState`/`InlineError`）、`status-pill.tsx`（正常只显示“● 实时 + 本地时间”，异常显示“● 数据部分受限”）、`globals.css` 设计令牌与三档断点（Mobile <768 / Tablet 768–1100 / Desktop >1100）、`/watchlist`、`/moves`、`/system`、`/events/{id}`、旧 `/event/{id}`。

**必须替换/新增**：
- `app/page.tsx`：`redirect("/events")` → 桌面三栏总览工作台。
- `components/nav-items.ts`：4 项 → `总览 / 新闻流 / 催化 / 异动 / 自选股 / 系统状态`（移动端短标签）。
- 新增 `app/news/page.tsx`（完整 Newsfeed，与 `/` 共用同一工作台 shell）。
- 新增 `lib/api.ts` 的 `fetchNews()` / `NewsItemData`。
- 新增 `use-market-feed.tsx` 的 `newsItems` 状态。
- 新增工作台组件（左栏 Watchlist、中栏 Newsfeed、右栏 Detail）。

## 6. 真实数据不足 / 断连 / 空库时现有表现

| 场景 | 现状 | 是否诚实 |
|---|---|---|
| 后端断连 | `applyHealth(null)` → `connection="disconnected"`；状态胶囊变“数据异常/受限”；各页 `EmptyState` 或 `hint`；`InlineError` 提供重试 | ✓ 页面不崩，不伪造数据 |
| 空库（0 NewsItem） | 目前无新闻 UI；`/events` 显示“暂无有可靠证据的催化事件” | △ 文案只覆盖催化，未覆盖“有新闻但无催化” |
| 0 CatalystEvent 但有 NewsItem | `/` 直接进 `/events` → 用户看到空催化页 | ✗ 本轮核心缺口 |
| Provider degraded | `presentation.ts` 把 `degraded` 映射为“降级”，`system-status.tsx` 展示真实 `last_error`；工作台无简洁降级条 | △ 只有诊断页可见 |
| Quote 不可用 | `/watchlist` 显示 `行情不可用` + `—`，不补价格 | ✓ 可复用 |
| NewsItem 缺 URL | 无展示 → 无 fallback 风险 | ✓（新 UI 必须保持：无 URL 不渲染链接） |
| 聚合接口失败 | `aggregatesOk=false` → `hint` 提示去系统状态页 | ✓ |

## 7. 真实响应样本关键事实（`smoke-evidence/m8-api-audit.json`，mock provider + 临时库）

- `/api/news?limit=50` → `{count, limit, news:[NewsItem...]}`；样本字段：`id, provider, provider_id, source, title, normalized_title, url, published_at_utc, source_time_raw, related_symbols, category, raw_text, fetched_at_utc`，与 `backend/app/models/news.py` 一致。
- 样本中 `provider_id` / `source_time_raw` 为 `null`；**`related_symbols` 实测出现空数组**（华尔街见闻快讯 `news_item_from_flash(related_symbols=[])`，见 `backend/app/providers/wallstreetcn.py`）。
- mock 模式下快讯行的 `provider="wallstreetcn"`，而 `/api/news-provider-status.flash.provider="mock_flash"`：**provider 字段不是可依赖的“快讯类别”契约**，因此本轮不做 `快讯` Tab（见 `NOT_AVAILABLE_YET.md`）。
- `/api/quotes` → 12 行 `{symbol, available, quote|null, change_day_pct, updated_at_utc}`；`quote.last_price/prev_close/...` 为数值或 `null`，`market_session ∈ PRE|REGULAR|AFTER|OVERNIGHT|UNKNOWN`。
- `/api/incidents`、`/api/catalyst-events` 返回 `generated_at_utc/count/limit/...`，对象结构与 `lib/api.ts` 现有类型一致。
- `/api/health` → `version="0.6.0"`（backend `app_version` 属 backend 范围，本轮**不得**修改；前端版本为 `0.7.0`，报告需写明差异）。

## 8. 阻断点与风险（写入 `FOLLOW_UP_ISSUES.md`，本轮不修）

1. `/api/news` 无 `since/watchlist` 参数，一次最多 200 条；Newsfeed 只能“取上限 + 前端过滤”，无法保证覆盖全部历史新闻 → 属 `DATA COVERAGE LIMITATION`，UI 必须如实标注“已加载”。
2. `related_symbols` 为空时无法从前端证明该新闻与某自选股相关；"全部" 新闻流**不得**用该字段做可见性过滤（否则吞掉真实快讯）。
3. mock 快讯 fixture 的 ID 由 `sha256(provider|normalized_title|published_at)` 生成且 `related_symbols=[]`，同一标题在不同时间抓取会产生多条近似重复行；这是 fixture 路径现象，不是本轮 UI 要“修”的业务问题。
4. 前端无测试运行器（新增依赖被禁止），因此交互验收以真实浏览器 + DOM/overflow 证据为准。

## 9. 由审计直接导出的设计约束（写入 `NEW_WORKSPACE_PLAN.md`）

- `全部` 必须显示 `/api/news` 返回的**全部** NewsItem（按 `published_at_utc` 倒序，不改排序），Catalyst 关系只能影响**标记与筛选**，不得影响可见性。
- `有催化` Tab 只允许使用可证明映射（CatalystEvent 的 `news_item_ids`）。
- `调查中`、`快讯` Tab 不实现，理由分别记录到 `NOT_AVAILABLE_YET.md`。
- 缺字段一律隐藏（`provider_id`、`normalized_title`、`fetched_at_utc` 不上屏）；无 URL 不渲染链接；时间只用真实字段派生。
