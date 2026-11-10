# CHANGELOG

本项目按阶段记录变更；每个阶段单独提交。日期使用本地日期。

## [0.12.1] - 2026-09-18 — Phase C R2：首屏密度、页面高度与详情定位返修（候选）

- ≥1280px 工作区改为与视口等高（`100dvh - header`）：页面不再被列表撑出纵向滚动，四栏各自内部滚动；密度按“视口 ∩ 滚动容器”裁剪口径实测。
- 压缩新闻行与面板内重复说明：移除行内重复的催化事件标题（保留“有催化”标记与其 tooltip）、收紧行距与内边距、说明与 fixture 警示压到单行；不隐藏有效新闻、不删除 fixture 标识。
- 详情定位改为布局驱动：只有详情栏真的不在视口内时才滚动到可见，与 CSS 在 <1280px 下移详情的断点一致；1920px 不再整页滚动。
- `scripts/phase-c-workspace-probe.mjs` 新增 `assert` 流程：首屏完整可见条数、页面纵向高度、详情可见性与“无误滚动”断言，目标不达标时非零退出。
- 前端版本 0.12.1；父候选 `design-evidence/v0.12.0-candidate.1/` 保留不覆盖。

## [0.12.0] - 2026-09-18 — Phase C：四 Widget 桌面工作台（候选）

- 桌面工作台固定四模块：自选股 / 相关新闻 / 为什么异动 / 详情；1920px 参考比例约 18/45/17/20，各栏内部滚动，页面不随数据无限拉长。
- 新增 `frontend/components/catalyst-pane.tsx`：「为什么异动」复用现有聚合请求与 `workspaceCatalysts`，不新增请求循环；事件行是可聚焦 `button` 且带 `aria-pressed`，点击在同一页切换事件详情，不跳转。
- 事件数量只标注「显示 N 条」（默认最多 20），不冒充数据库总数；聚合接口失败时显示错误态，绝不显示为「没有催化」。
- 事件标题、时间、逐股票关系与事件时冻结影响快照全部来自真实字段；缺失显示 `—` 或隐藏，不用当前时间或估值兜底，也不拿任意一只股票代表全部。
- 股票 / 新闻 / 催化共用 `frontend/lib/workspace-state.ts` 单一状态：点催化只替换详情并保留股票上下文，切换股票清除旧详情，避免异步覆盖与跨股票串内容。
- 详情栏与「为什么异动」统一「当前股票事件」口径：只认该 ticker 的 `DIRECT` / `SYMPATHY`。
- 清理工作台内的接口路径与内部术语文案（`GET /api`、NewsItem、可证明等），旧完整页面 `/events`、`/moves`、`/watchlist`、`/system`、`/settings`、`/event/{id}` 全部保留。
- 前端版本同步 `0.12.0`；本轮为候选，未 merge、未替换正式入口，尚未取得用户视觉确认。

## [0.11.0] - 2026-09-14 — Phase B.5 新闻相关性与催化质量（候选）

- 新增确定性 `DIRECT / RELATED / BROAD / IRRELEVANT` 分类和 `GET /api/news/ticker/{symbol}`；ticker 新闻页改为“重点 / 关联 / 全部”，Raw News 保持完整。
- 新增独立 `GET /api/news/relevance-coverage`，自选股计数改为真正的“重点”数量，不改变冻结的 Phase B coverage 契约。
- 修复 Catalyst headline 与 summary 跨事件拼接；新增 `DIRECT_EVENT / SYMPATHY / MARKET_CONTEXT / TRADING_ACTIVITY / EXPLANATION_ARTICLE` 质量门和逐 ticker 关系。
- 默认催化流排除鲸鱼/期权活动、泛市场内容和无 ticker-specific 证据的比较文；`view=all` 仍保留审计入口。
- 真实 NVDA 24h 样本：Raw 67、重点 5、关联 13、宽泛 18、无关 31；真实 Catalyst 由全部 11 条收紧为默认 6 条。
- 新增三份审计/提案文档与 7 个定向回归场景；未改数据库 schema、Quote、MoveDetector 或 Phase C 工作台框架。

## [0.10.0] - 2026-09-14 — 61 只自选股分组与增量翻译（候选）

- 将 61 只自选股按用户参考截图整理为 7 个互斥分组，新增只读 `GET /api/watchlist`，前端只消费后端配置，不在浏览器猜行业。
- 新闻工作台左栏默认显示“AI 核心股”16只并可切换到全部；独立自选股页按分组分段，也可筛选单组。
- 修复工作台首次加载时下拉框显示“全部（61）”、列表实际显示首组16只的状态矛盾。
- 标题翻译改为 50 条一批、逐批立即上屏，只请求新增标题；新闻更新中断时保留已完成结果，临时失败 15 秒后重试。
- 保持英文原题、翻译失败兜底、DeepL Key 仅后端可见，以及行情/新闻真实来源边界不变。

## [0.9.0] - 2026-09-12 — 新闻阅读减负与中文标题（候选）

- 移除右侧股票详情中与中栏完全重复的相关新闻列表；右栏只保留股票行情、催化事件、进行中异动与中栏筛选提示。
- 新增 `POST /api/translate/news-titles`：后端可选调用 DeepL，把英文新闻标题批量翻译为简体中文；Key 未配置或 Provider 失败时返回诚实状态并保留英文原题。
- 前端以中文标题为主、英文原题为辅；标题去重、25 条一批，后端进程内缓存最多 2000 条，避免同一标题反复计费。
- `httpx` 补入 production requirements；DeepL Key 只从 ignored `.env` 读取，不进入客户端、日志、截图或 Git。
- 独立验证：backend `262 passed`，frontend lint、TypeScript 与 production build 通过；真实 DeepL 单条及页面批量翻译成功，1440x900 页面无横向溢出。

## [0.8.0] - 2026-09-12 — M8.1：无 OpenD 数据源迁移（Alpaca / Finnhub）

### 审计先行（四份文档，先于任何实现）

- `PROVIDER_MIGRATION_AUDIT.md`：逐位置列出 OpenD 依赖；用调用链证明新闻只在 MoveEvent 命中后
  经 `QuotePipeline.move_event_sink → InvestigationService.enqueue → _investigate → upsert_news_items`
  被摄取（全仓只有一处 upsert 调用点，`news_investigator.py:391`），给出“DB 不需要 migration”的结论与否决条件。
- `PROVIDER_DATA_CONTRACT.md`：Alpaca News / Finnhub Company News / Finnhub Quote / WallstreetCN / Moomoo
  的逐字段映射（可空性、时间精度、fallback、存储与展示），以及 additive 运行状态字段契约。
- `NO_OPEND_MIGRATION_PLAN.md`：三种模式的唯一解析、Provider 工厂与生命周期、WatchlistNewsSyncService、
  InvestigationService 最小改动、API additive 参数、无 OpenD 启动路径、测试与回滚、真实凭证验收边界。
- `API_LIMITATIONS.md`：未验证的权限/套餐/实时性/限额（`UNVERIFIED UNTIL PM REAL SMOKE`）、三源覆盖差异、
  无交易日历导致单一保守周期、`BLOCKED BY CURRENT DATA` 与 PM 验收清单。

### 新增 Provider（不改 MoveDetector / Incident / Catalyst / News Ranking）

- `providers/alpaca_news.py`：官方 News REST（`APCA-API-KEY-ID`/`APCA-API-SECRET-KEY` 请求头，不进 URL），
  多 symbol 单请求、`start/end`、`sort=desc`、`limit`、`page_token` 有界分页（`max_pages`）、
  `include_content=false`（正文不请求不入库）；只映射 `id/headline/source/url/summary/created_at/symbols`。
- `providers/finnhub_news.py`：官方 Company News（`X-Finnhub-Token` 请求头），逐 symbol + Unix 秒时间；
  缺 id 时使用既有 `stable_news_id`，`related` 为空时回退到本次查询 symbol。
- `providers/finnhub_quote.py`：实现既有 `QuoteProvider` 的 REST 轮询行情（默认 30s，可配置），
  `c/pc/o/h/l/t` 映射，`volume/turnover` 恒 `null`、`market_session` 恒 `UNKNOWN`；
  单 symbol 失败隔离、429 冷却、整轮失败抛错交由既有退避。
- `providers/http_common.py` / `providers/errors.py`：统一 HTTP 请求、大小上限、状态码 → 稳定 `reason_code`
  （`credentials_missing/credentials_invalid/rate_limited/timeout/provider_error`）、URL 脱敏。
- `providers/base.py` 新增 `QuoteProviderError`；`models/status.py` 新增可选 `reason_code`；
  `models/quote.py` 的 provider 联合类型增加 `finnhub`。

### 独立于 MoveEvent 的自选股新闻同步

- 新增 `services/watchlist_sync.py`（`WatchlistNewsSyncService`）：周期轮询（Alpaca 多 symbol 主源 +
  Finnhub 逐 symbol 轮转补充）、overlap lookback、provider 级指数退避 + jitter、
  单 Provider 失败隔离、成功时广播 additive `news_updated`；
  `request_priority()/refresh_symbols_now()` 提供受 cooldown 与 limiter 约束的有界优先刷新。
- `db/database.py`：`list_news_items` 增加 additive 过滤参数（`symbols/provider/source/since`），
  新增只读 `list_news_identity_window`（跨轮次/跨 Provider 的 canonical URL 防重）；**无 schema 变更**。
- `services/news_investigator.py`：调查开始时先按 cooldown 请求一次有界优先刷新，并把**已存储** NewsItem
  并入催化判断输入；搜索/flash 的状态语义与关系补充查询决策保持不变。
- `app/main.py`：解析唯一运行模式、构建 cloud provider、登记 provider 状态、启停同步服务。

### 配置、脚本与运行模式

- `Settings`：新增 `provider_mode`、`news_supplement_provider`、Alpaca/Finnhub 凭证与 base URL；
  `resolve_provider_mode()` 为纯函数推导（不探测网络/OpenD）；非法模式立即报错。
- `config/news.yaml`：新增全部同步/分页/限流/周期/退避/抖动参数（默认保守）；`backend/.env.example` 同步更新
  （只列变量名与安全默认值）。
- `scripts/web-common.ps1`：`Get-ModeProviderEnvironment` 扩到 `mock|cloud|moomoo`；
  新增只读凭证存在性检查（`Get-CloudCredentialReport`，绝不返回值）。
- `scripts/start-web.ps1`：`-Mode cloud` 不检查/不等待 OpenD，缺凭证只 WARN 并继续启动；
  新增 `-ExtraEnv` / `-ExtraEnvFile`（仅打印键名）用于离线 stub smoke 与本地覆盖；
  `doctor-web.ps1` 新增 `-Mode`，cloud/mock 不再把 OpenD 不可达记为告警。

### API 与状态（只做 additive）

- `GET /api/news` 保持 `symbol=&limit=` 兼容，新增 `symbols=`、`provider=`、`source=`、`since=`（非法 400）、
  `watchlist=true`；排序与 limit 语义不变。
- `GET /api/news-provider-status`：保留 `provider_statuses.{search,flash}`，新增 `mode` 与 `providers[]`
  （role/provider/selected/configured/status/reason_code/last_attempt/last_success/last_error/stale/limited/counters）。
- `GET /api/runtime-status`：新增 `mode`、`providers[]` 与 `news.sync`（轮次/写入/会话判定/最近成功）。
- `GET /api/provider-status`：新增 `reason_code`；`/ws/quotes` 新增 additive `news_updated` 通知。

### 前端（最小状态适配，不改布局）

- 顶部状态胶囊：`mock` → 「开发 Mock 数据」、缺凭证 → 「未配置数据源凭证」、断连 → 「数据异常」、
  部分受限/stale → 「数据部分受限」；只有全部“已选中且健康、数据新鲜”的 Provider 才显示「● 实时 + 本地时间」。
- 系统状态页新增「运行模式与数据源（M8.1）」：模式说明、逐 role 状态表、同步计数。
- 新闻流在 `mock` 或缺凭证时给出显式提示。前端版本 `0.8.0`（`package-lock.json` 根版本同步为 `0.8.0`）。

### 版本与证据

- 后端 `app_version` 与前端版本均为 `0.8.0`；`backend/tests/test_config.py`、`test_health.py`、
  `test_m5_real_provider_closure.py` 中的版本断言同步更新。
- 新增测试：`test_m8_1_cloud_providers.py`（32 项）、`test_m8_1_watchlist_sync.py`（13 项）、
  `test_m8_1_mode_config.py`（21 项）——全部离线（`httpx.MockTransport` / stub provider），零真实请求。
  完整 backend 套件 `258 passed`。
- no-OpenD stub smoke（`smoke-evidence/m8-1-noopend-smoke.ps1` + `m8-1-stub-server.py`）：39/39 通过，
  覆盖 cloud 启动、stub 新闻入库（无 MoveEvent）、Finnhub 行情、provider 掉线隔离与恢复、端口/临时目录清理。
- 视觉候选 `design-evidence/v0.8.0-candidate.1/`：8 张状态截图（cloud-stub 健康 / 缺凭证 / mock / 断连）+
  probe JSON + `probe-metrics.json` + `manifest.sha256`（18 个文件）。云状态截图中的新闻/行情来自**本地 stub**，
  已在 README 中声明为开发 Fixture，不是真实实时市场数据。
- 真实 Alpaca/Finnhub 请求：`SKIPPED — PM-only credentials`（D 全程未接触真实密钥）。

## [0.7.0] - 2026-09-11 — M8：桌面 News Workspace（真实数据优先，仅前端）

### 审计先行（STEP 1，先于任何 UI 修改）

- 新增 `CURRENT_UI_AUDIT.md`：`/` 原为 `redirect("/events")`，CatalystEvent 事实上成为新闻可见性的
  准入条件；前端从未调用 `GET /api/news`，真实 NewsItem 只在事件详情的“证据来源”中间接出现；
  记录现有路由/三种对象展示位置、可复用与必须替换的组件、空库/断连/降级时的既有表现。
- 新增 `UI_DATA_CONTRACT.md`：逐字段记录 Watchlist / NewsItem / Incident / CatalystEvent / Provider 状态的
  `AVAILABLE? | SOURCE | NULLABILITY | PRECISION | PRODUCTION DISPLAY | FALLBACK`；
  明确 `provider_id`、`normalized_title`、`fetched_at_utc`、`source_time_raw`、`category` 不上屏，
  `related_symbols` 可为空数组且**不得**作为新闻可见性条件。
- 新增 `NEW_WORKSPACE_PLAN.md`：路由与三栏布局、Newsfeed 规则、联动与右栏三种模式、状态机、
  响应式降级、测试与证据计划。
- 审计证据 `smoke-evidence/m8-api-audit.json`（隔离临时库 + mock provider 的真实 API 样本）。

### 前端实现（只改 `frontend/**`）

- 路由：`/` 改为默认三栏工作台（不再重定向），新增 `/news` 完整 Newsfeed（与 `/` 共用同一 shell）；
  `/events`、`/events/{id}`、`/moves`、`/watchlist`、`/system`、`/settings`(307→`/system`)、`/event/{id}` 全部保留。
- 导航：`总览 | 新闻流 | 催化 | 异动 | 自选股 | 系统状态`（移动端短标签 `总览/新闻/催化/异动/自选/状态`）；
  状态胶囊点击进入 `/system`（原先指向 `/settings`）。
- 新增 `frontend/lib/news-links.ts`：只用真实字段推导可证明关系——
  `related_symbols` ∪ CatalystEvent `news_item_ids`→`symbols` ∪ MarketEvent `evidence[].news_id`→`symbol`；
  不使用标题/关键词猜测。
- 新增 `frontend/lib/api.ts` 的 `NewsItemData` 与 `fetchNews()`；`use-market-feed.tsx` 增加 `/api/news?limit=200`
  读取（与其余接口隔离兜底），并把 `ProviderStatusData.state` 补上真实出现过的 `ok`。
- 新增 `components/workspace-shell.tsx` / `watchlist-pane.tsx` / `newsfeed.tsx` / `detail-panel.tsx` 与 `globals.css`
  工作台样式（桌面三栏 268 / ≥600 / 380，1100–1279 与 768–1099 降为两栏并让详情落到下方，<768 单列且新闻流优先）。
- **核心验收行为**：`全部` Tab 显示 `/api/news` 返回的全部真实 NewsItem（保持后端时间倒序）；
  CatalystEvent 只影响“有催化”标记、`有催化` 筛选与关联入口，**不影响新闻可见性**；
  无 `related_symbols` 的华尔街见闻行、无 URL 行、`source=unknown` 行都照常显示并按契约降级为
  `未知来源` / 不渲染链接，不生成任何 fallback 事实。
- 右栏三种真实模式：未选择提示、ticker（真实行情 + 可证明催化/异动/新闻）、NewsItem（标题/代码/来源/时间/
  可选原文链接/Provider 原文/可证明关联事件）、CatalystEvent（真实 headline/summary/冻结影响快照/来源新闻）；
  实时行情不与冻结快照混用。
- 空态/降级/恢复：断连显示“后端不可用 + 重试”，降级显示真实 provider 状态与 `last_error` 摘要并链接 `/system`，
  空库显示“当前没有可用新闻”，恢复后自动回到真实数据（`incident_updated`/WS 重连触发 REST 刷新）。
- 移动端：单列、新闻流优先、无横向溢出；未引入设计稿级别的移动端重做。

### 文档与数据缺口

- 新增 `NOT_AVAILABLE_YET.md`（Reuters/Bloomberg/Benzinga 未接入、Moomoo 时间精度降级、summary/sentiment/
  importance/impact/AI、`调查中`/`快讯` Tab、历史全量与实时推送、PWA/Push 等，逐条给出原因与诚实 fallback）。
- 新增 `FOLLOW_UP_ISSUES.md`（10 项超范围问题：`/api/news` 无分页、快讯 `related_symbols` 恒空、
  `category`/`provider` 语义不稳定、Incident↔NewsItem 无关系表、`market_session` 为 UNKNOWN 等）。
- 未新增前端依赖；未创建 `frontend/fixtures/**` 或 `/dev/workspace-preview`（production 路径不 import 任何 fixture）。

### 版本与证据

- 前端版本 `0.7.0`（`frontend/package.json`）；后端 `app_version` 仍为 `0.6.0`（本轮禁止修改 backend，报告中已说明差异）。
- 新增 `design-evidence/v0.7.0-candidate.1/`（candidate，未 approved）：20 张 PNG（1920×1080 / 1440×900 / 1280×800 /
  390×844；含默认总览、ticker、NewsItem、Catalyst、本地搜索、无新闻 ticker、空库、断连、恢复与 4 张 M7 回归页）、
  对应 DOM、`metrics.json`、`overflow-check.json`（20/20 `overflowX=false`，另有独立元素右边界测量
  `elementOverflowX=false`，避免 `html{overflow-x:hidden}` 掩盖真实溢出）、`interactions.json`（69 项断言全通过）、
  `recovery.json`、`verification-summary.json`、`VERSION.txt`、`EVIDENCE_README.md`、`SHA256SUMS.txt`。
  父版 `design-evidence/v0.6.0-candidate.1/` 未修改。
- 工作台容器：`/` 与 `/news` 使用 1720px 近全宽上限（Header 同步放宽），1280–1439 收紧为 260 / ≥600 / 340
  并减小内边距，实测 1280×800 为 260/632/340、1440×900 为 268/720/380、1920×1080 为 268/1000/380，
  全部无横向溢出；M7 页面容器保持原 1360px 上限不变。
- fixture 截图声明：data 运行使用 `-Mode mock`（mock provider 数据），属**开发 Fixture，不是真实实时市场数据**，
  已在截图画面内注入标注并在清单/报告中逐项声明。
- 真实 OpenD/真实新闻/公网 smoke：`SKIPPED: PM-only real environment`。

## [0.6.0] - 2026-09-11 — M7：V1 信息架构重构（Incident / CatalystEvent）

### 架构审计

- 新增 `INFORMATION_ARCHITECTURE_AUDIT.md`：基于实际代码/schema/API 说明 MoveEvent→MarketEvent
  链路为何把信号、状态、催化混在一起，同 ticker 多次触发的真实路径，UNKNOWN 进入首页的原因，
  一条新闻形成多个 ticker MarketEvent 的原因，可复用/不可复用的数据，以及迁移风险与回滚路径。

### 数据契约（additive，schema v3 → v4）

- 新增 `incidents`（symbol/direction/first/last/latest_price/latest_change_pct/trigger_count/
  trigger_types/lifecycle_status/investigation_status/catalyst_event_id）与
  `incident_move_events(incident_id, move_event_id UNIQUE)`：同一 MoveEvent 只能计入一次。
- 聚合规则：同 ticker 同方向且 `new.detected_at - active.last_detected_at <=
  MNR_INCIDENT_TIMEOUT_MINUTES`（默认 30，必须 > 0）并入原 Incident；方向反转或超窗关闭旧
  Incident 并新建；迟到且超出窗口下界的历史事件落库为 CLOSED，保证同 ticker 最多一个 ACTIVE。
- **事件影响快照（数据口径澄清）**：`catalyst_event_symbols` 增加
  `impact_change_pct`（关联当时 Incident 的 `latest_change_pct`，空则 null）与
  `impact_observed_at_utc`（关联当时 Incident 的 `last_detected_at_utc`，不用当前时间兜底）；
  关系写入 `INSERT OR IGNORE`，首次关联即冻结，后续行情/Incident 更新不漂移。
  事件卡默认展示该冻结快照并标注“事件影响 · 时间”；详情页把快照与实时行情分列
  （另标“现价/当前涨跌”）。schema v4 → v5（additive，两条 ALTER TABLE）。
- 新增 `catalyst_events`（headline/summary/event_type∈DIRECT|INDIRECT|MACRO|TRADING/
  published_at_utc）、`catalyst_event_news`、`catalyst_event_symbols`；Incident 通过
  `catalyst_event_id` 关联，多个 Incident 可共享一个 CatalystEvent。
- `NewsDeduper` 新增 `cluster()`：在同一条精确+模糊规则下返回簇成员（不丢来源），
  `dedupe()` 改为基于同一逻辑取代表项，既有行为不变。
- 迁移事务化（`BEGIN IMMEDIATE … COMMIT`）：失败即回滚且不写 `schema_migrations`；
  旧表与旧数据原样保留；不做猜测式回填，新对象只从新 MoveEvent 开始生成。

### 服务与 API

- 新增 `IncidentService`：MoveEvent→Incident 幂等聚合；调查结果回写
  `INVESTIGATING/NO_CATALYST/CATALYST_FOUND`；有效催化时按簇形成/复用 CatalystEvent
  （先按 `news_id` 交集复用，否则用簇成员 id 的 SHA-256 稳定键）；`UNKNOWN`/空证据绝不创建。
- 新增只读 `GET /api/incidents?limit=&status=`、`GET /api/incidents/{id}`、
  `GET /api/catalyst-events?limit=`、`GET /api/catalyst-events/{id}`；
  汇总计数使用 CatalystEvent 与 ACTIVE Incident，不统计 raw MoveEvent。
- 旧接口（`/api/move-events`、`/api/market-events`、`/api/market-events/{id}`）与旧详情页保持不变；
  WS 仅新增 `incident_updated`（提示刷新 REST，不承载业务数据），既有 envelope 不变。

### 前端信息架构

- 路由：`/events`（默认首页，催化事件卡）· `/moves`（Incident 高密度列表，无催化行内展开）·
  `/watchlist`（只有 QuoteState）· `/system`；`/` → `/events`、`/settings` → `/system` 兼容重定向；
  删除 `Moving Now` 名称。
- 导航：Desktop `催化事件 | 异动 | 自选股 | 系统状态`，Mobile `事件 | 异动 | 自选 | 状态`
  （同一组件按断点切换长短标签）；页面摘要显示 CatalystEvent 数与 ACTIVE Incident 数。
- 视觉沿用已验收的深色 token 与断点，仅新增催化卡、异动行与短标签所需布局。

### 版本与证据

- 版本统一 `0.6.0`。
- 新增 `backend/tests/test_m7_information_architecture.py`（14 项：验收案例 1–9、迁移回滚，以及\n  事件影响快照冻结 / 多 symbol 独立快照 / null 保持 null 三项数据口径回归）。
- 视觉候选 `design-evidence/v0.6.0-candidate.1/`：`/events`、`/moves`、`/watchlist`、`/system`
  的 1440×1080 与 390×844 PNG、DOM、`metrics.json`、`overflow-check.json`（8/8 无横向溢出）、
  `VERSION.md`、`SHA256SUMS.txt`；父版本 `7b7a2b5`，回滚即恢复旧架构。
- 真实 OpenD/真实新闻/公网 smoke：`SKIPPED: PM-only real environment`。
## [0.5.0] - 2026-09-10 — M6：桌面长期运行稳定性与可观测性收口

### 新增只读 `GET /api/runtime-status`（向后兼容）

- 冻结字段：`generated_at_utc`、`uptime_seconds`、`quote{provider,state,last_received_at_utc,
  reconnect_attempt,last_error}`、`news{provider_statuses,last_investigation_started_at_utc,
  last_investigation_finished_at_utc,last_usable_news_at_utc,last_result_count,queue_size,
  queue_capacity,overflow_count,last_error}`、`websocket{connected_clients,queue_capacity,
  dropped_messages}`。
- 语义：uptime 基于 monotonic clock（非负）；`last_received_at_utc` 只在真实接受规范化行情后
  更新；`last_usable_news_at_utc` 只在最终存在可用 NewsItem 时更新（degraded/空结果不更新）；
  `last_result_count` 未完成过调查为 `null`、完成（含空/degraded）为 `0`；
  `0 <= queue_size <= queue_capacity`；`dropped_messages` 单调非减且不含客户端断开。
- 不返回价格、标题、正文、URL、账号、凭证、命令行或本机路径；既有 health/provider-status/
  news-provider-status/REST/WS/DB 契约不变。
- 设置页新增“运行指标”区：最后行情时间、最近调查开始/完成、最后可用新闻与结果数、
  队列 `size/capacity` 与 overflow、WebSocket 客户数与丢弃数、uptime；
  缺失显示 `尚无数据`/`—`，接口不可达明确提示，绝不用当前时间顶替，恢复后随 REST/WS 自动刷新。

### 日志（计划书 §29）

- 标准库 `RotatingFileHandler` 集中配置三个 UTF-8 文件：`logs/app.log`（INFO+）、
  `logs/provider.log`（行情/新闻 provider、调查、重连、广播 INFO+）、`logs/error.log`（ERROR+）。
- 默认轮转 `2 MiB × 3` 个备份，可用 `MNR_LOG_MAX_BYTES`（64 KiB–64 MiB）与
  `MNR_LOG_BACKUP_COUNT`（1–20）调整；配置幂等，重复构建 app 不叠加 handler、不重复记录。
- 敏感值整段脱敏（`token/password/cookie/authorization/api_key/secret`），
  不写新闻正文、provider 原始响应、价格快照、完整 watchlist、HTTP body 或环境变量全集。
- `doctor-web.ps1` 只报告三个日志文件的存在/大小/最后修改/是否超出轮转边界与备份数，
  不读取正文；并修复“首次运行 doctor 会创建 `.run`”的非阻断项。

### 全离线持续运行工具（`scripts/soak-web.ps1`）

- 只允许 `-Mode mock`；默认 `-DurationMinutes 30 -SampleSeconds 10`，可成对覆盖端口。
- 使用 `.run/soak/<run-id>/market.db` 隔离数据库（`start-web.ps1` 新增向后兼容的
  `-DatabasePath`，仅显式指定时注入 `MNR_DATABASE_PATH` 且必须位于项目内）。
- 每个采样周期检查 health、production 页面、runtime-status 契约/时间/边界、行情行数与
  provider 映射；运行中执行至少两次 backend-only 停止/重启并验证 frontend 保持、
  断开可观察、恢复后 uptime 重置且回到 Mock Connected。
- 结束执行 `PRAGMA quick_check`（必须 `ok`），无论成败都清理本工具创建的进程/记录并验证端口释放；
  输出 PASS/FAIL、采样数、重启数、最大 queue/overflow/dropped 与清理结果；
  `-SelfTest` 确定性验证参数拒绝（moomoo/负时长/过小采样/项目外数据库/重启数不足）。
- 采样节拍（M6 返修 1）：按**计划绝对时刻**调度，第 i 次采样固定在 `startedAt + i × SampleSeconds`，
  用 `Start-Sleep -Milliseconds` 补足等待，绝不无等待补采样（消除末段忙循环）；重启占用的槽位
  显式计入 `skipped_slots`，允许上界由**实测重启耗时 + 15s 容差**换算，不写死比例。
  新增 `-ScheduleCheck` 短时可复现检查（1 分钟 / 5 秒必须恰好 12 次、禁止过采样），并纳入 `-SelfTest`。
  摘要同时记录请求时长与真实经过时长，校验真实经过 ≥ 请求时长、样本数 = 计划 − 跳过槽位、
  最短采样间隔 ≥ 间隔的一半（忙循环即 FAIL）。

### 版本与测试

- 版本统一 `0.5.0`（backend config / .env.example / frontend package.json+lock）。
- 后端新增 `tests/test_m6_runtime_observability.py`（19 项）：runtime-status 初始 null 与
  成功/空/degraded/失败语义、monotonic uptime、队列与 overflow、WebSocket 订阅/溢出/丢弃、
  日志 handler 幂等与轮转、UTF-8 与敏感信息不入日志、provider 失败时 API 仍 200。
- 全量后端 **178 passed**、`pip check` 干净；前端 `npm ci --ignore-scripts`/`lint`/`build` 通过；
  真实 30 分钟全离线 Mock soak 通过（见 README 与 `.run/soak/<run-id>/`，含 2 次 backend-only
  断开/恢复、`quick_check=ok`、端口与 PID 记录清理）。
- 真实 OpenD/真实新闻/公网 smoke：`SKIPPED: PM-only real environment`。


## [0.4.1] - 2026-09-10 — M5：桌面真实 Provider 收口

### 运行模式（`scripts/web-common.ps1` / `scripts/start-web.ps1` / `scripts/doctor-web.ps1`）

- 新增纯函数 `Get-ModeProviderEnvironment`，作为模式→环境变量的唯一映射来源：
  `-Mode mock` → `MNR_QUOTE_PROVIDER=mock` + `MNR_NEWS_PROVIDER=mock` +
  `MNR_FLASH_NEWS_PROVIDER=mock`；
  `-Mode moomoo` → `moomoo` + `moomoo` + `wallstreetcn` + `MNR_MOOMOO_HOST/PORT`。
- 启动输出与 `doctor-web.ps1` 都打印 quote/search/flash 三组真实映射，避免误判；
  仍保持 OpenD 本地 TCP 预检、隐藏窗口启动、端口冲突安全失败与半启动自清理。
- 修复 M4 遗留的混合状态：`-Mode moomoo` 之前只注入 quote provider，运行态仍是
  search=`mock`、flash=`mock_flash`；现在真实模式下 search/flash 都是真实源。

### 行情来源时间（`app/core/time.py`）

- `parse_ny_naive()` 接受 1–6 位小数秒（含 `T` 形式），仍按 `America/New_York` 经
  zoneinfo 转 UTC：`2026-09-10 11:17:47.670` → `2026-09-10T15:17:47.670000+00:00`。
- 缺日期/只有日期/只有 `M/D`/缺秒/坏格式继续返回 `None`，不猜时间、不猜市场时段。

### Search News 时间精度（`app/providers/moomoo_news.py`、`app/providers/news_base.py`）

- 新增 `NewsProviderDegraded` 与稳定原因码 `insufficient_publish_time_precision`：
  原始结果非空、但所有行都因 `publish_time` 只有 `M/D`（如 `9/10`）而不可靠时，
  显式降级而不是返回普通空结果；错误信息只含计数，不含标题或原始内容。
- 混合好/坏行仍保留可靠行、丢弃坏行，不因单行击穿批次；真·空列表仍是合法空结果。
- `M/D` 行绝不进入 NewsItem、数据库、时间线或证据（不补年份/零点/抓取时间）。

### 状态传播与展示

- `InvestigationService` 区分三类状态：`ok` / `degraded`（可用但结果不可用）/
  `unavailable`（连接或调用失败）；启动失败优先，不被后续成功掩盖。
- 最近一次调查的真实状态会被 `/api/news-provider-status` 复用，设置页新增 `Degraded`
  徽标与原因展示（`frontend/components/settings.tsx`、`app/globals.css`、`lib/api.ts`），
  不再把“已连接但结果不可用”显示成 Connected。

### 版本与测试

- 版本统一 `0.4.1`（backend config / .env.example / frontend package.json+lock）。
- 后端新增 `tests/test_m5_real_provider_closure.py`（33 项）：NY 时间精度与 DST、
  UTC 精确值、不猜时间、Search News 正例/空例/全 date-only 降级/混合行、
  三 provider 映射与无静默 fallback、真实源初始化失败时 health 与状态准确。
- 全量后端 **158 passed**、`pip check` 干净；前端 `npm ci --ignore-scripts` / `lint` /
  `build` 通过。真实 OpenD smoke：`SKIPPED: PM-only real environment`。


## [0.4.0] - 2026-09-10 — M4：Windows 桌面 Web 日用化收口

### 新增一键入口（`scripts/`，纯 Windows PowerShell，无新依赖）

- `build-web.ps1`：校验 `backend\.venv` 与 `frontend\node_modules`，构建前显式注入
  `NEXT_PUBLIC_API_BASE_URL`，执行 `npm.cmd run build`，校验 `.next\BUILD_ID`，
  并把 `apiBase/backendPort/frontendPort/buildId` 写入 `.run\frontend-build.json`。
- `start-web.ps1`：默认 production 启动 backend `127.0.0.1:8010` + `next start`
  `127.0.0.1:3001`；启动前校验端口与构建元数据一致性（防止 CORS/API base 失配）；
  就绪判据为 `/api/health` 200 + CORS 预检放行前端 origin + 前端 200 且非 dev 产物；
  后端/前端任一失败即清理本次已创建的另一端并非零退出。
- `stop-web.ps1`：只结束本启动器记录且身份核验（PID + 启动时间 + 命令行 + 模式）通过的进程，
  幂等；端口被非本项目进程占用时只告警、绝不结束。
- `doctor-web.ps1`：只读诊断 venv/pip check/node/npm/node_modules/BUILD_ID/构建元数据/端口归属/
  运行记录身份/health/前端 production/OpenD 可达性，并提示 `127.0.0.1:3000` 属其他应用。
- `web-common.ps1`：公共助手（路径/记录/身份核验/端口归属/WMI 启动/树杀/HTTP 等待）。

### 运行安全设计

- 隐藏窗口启动：WMI `Win32_Process.Create` + `Win32_ProcessStartup.ShowWindow=0`，
  日用启动不弹出 CMD 控制台；启动器进程不继承调用方标准句柄，脚本可立即返回。
- WMI 不继承父进程环境变量，因此启动改为生成 `.run\launch-*.cmd`（显式 `set` 环境变量 +
  重定向日志）；批处理内容经 `%~dp0` 相对化后为纯 ASCII，不受中文项目路径与 cmd 代码页影响。
- 停止用 `taskkill /T` 结束「启动器 cmd + 其服务子进程」整棵树，仍以身份核验为前提。
- `.gitignore` 增加 `.run/`；运行记录/日志/构建元数据不入库。

### 文档

- `README.md`：状态更新为 M4；新增 M4 日用入口章节（首次构建 / 日常启动停止诊断 /
  端口成对覆盖 / mock 与 moomoo / 3000 属其他应用）；开发态 `next dev` 流程标注为仅改代码时使用。
- 明确 moomoo 仅做本地 OpenD 可达性预检；本机不可用时记录 `SKIPPED/UNAVAILABLE`，
  不写真实行情/新闻 smoke 已通过。

### 未实现 / 边界

- 未改行情/新闻/催化/限流/DB schema/REST/WS 契约与证据语义，未新增第三方依赖，未做 PWA/Push。
- 真实 OpenD 账号、行情与新闻权限验收仍属 PM 侧，本轮无真实 moomoo 数据。

## [0.4.0] - 2026-09-09 — M3（candidate.1）：Phase 6 Moving Now 移动端 UI

### 前端（移动优先，深色，无新增第三方依赖）

- `/` Moving Now：MarketEvent 事件卡（ticker/方向/真实当前行情或“行情不可用”/催化标题/
  中文催化类型/时间/去重来源/查看原因）；按真实 id/symbol 关联 QuoteRow 与 MoveEvent，
  连接不到明确降级；无事件空状态与数据源入口。
- `/event/[id]`：发生了什么 / 为什么可能相关（headline+explanation）/ 时间线（仅 MoveEvent 检测、
  MarketEvent 创建/更新与 Evidence 发布真实时间点，明确说明无逐笔价格历史不伪造路径）/
  证据 ≤5（source/title/published/relation/rationale；外链安全属性，无 URL 不渲染链接）；
  404/断连有清晰状态与返回入口；INDIRECT/UNKNOWN 语义克制。
- `/watchlist`：真实行情卡片列表，手机无横向滚动；桌面自动网格。
- `/settings`：只读数据源状态（行情 provider/WebSocket/News Search/Flash），失败如实
  unavailable，含最近错误；Phase 7 PWA/Push 说明，无假开关。
- 底部导航 ≥52px、focus 可见、语义 heading/link/button；WS `market_event` envelope 幂等置顶，
  断连自动重连可见不白屏。

### 后端最小只读补线（不改 schema/判断）

- `GET /api/market-events/{event_id}`：200 返回 market_event+move_event；不存在或关联
  MoveEvent 缺失均 404（不编造）。
- `GET /api/news-provider-status`：直接复用 `base_provider_statuses()`，启动失败如实
  unavailable。
- `db/database.py` 仅新增按主键纯读（get_market_event_by_id / get_move_event_by_id）。

### 版本与证据

- 代码版本统一 `0.4.0`（backend config / .env.example / frontend package.json+lock）。
- 视觉冻结：`design-evidence/v0.3.0-parent/`（accepted-parent）与
  `design-evidence/v0.4.0-candidate.1/`（candidate，390×844 + 1440×900，VERSION.md +
  SHA256SUMS.txt）。
- 测试：后端新增详情/news-provider-status 契约回归，全量 **122 passed**；`pip check` 干净；
  前端 `npm ci/lint/build` 通过；浏览器真实操作（导航/无横滚/点击详情/ID 一致/幂等/断连恢复）记录。

### 未实现（按计划留待后续）

- Phase 7 PWA/Web Push（manifest/service worker）未实现；真实 OpenD/新闻权限 SKIPPED 语义沿用。

### M3 第 1 次窄返修（连接生命周期 / 时间证据 / 状态诚实，v0.4.0-candidate.2）

- `frontend/lib/use-market-feed.ts`：effect 级局部 disposed generation；cleanup 先失效再关 WS，
  旧回调不复活、不排重连；attemptRef 仅连接成功/手动重试复位，失败退避 1/2/4/8s 上限真实递增；
  每 effect 仅一轮 REST 初始同步，WS 打开不重复整组刷新。单标签稳定态 10s 窗口：
  `ws/quotes` 与整组 REST 日志增量 0、TimeWait 无增长、活跃连接收敛为当前页 1 条 WS。
- `backend/app/db/database.py`：详情读取在必需时间损坏时返回 None（不伪造当前时间），
  详情 API 按契约 404；`tests/test_news_service_api.py` 增损坏时间回归。
- `frontend/components/settings.tsx` + `globals.css`：provider 未同步显示「同步中/未知」，
  绝不臆测 mock/moomoo；失败如实 Unavailable。
- 视觉证据：`design-evidence/v0.4.0-candidate.2/`（candidate；parent=candidate.1 rejected）。

### M3 第 2 次极窄返修（真实视口截图流程 + MoveEvent 损坏时间独立回归，v0.4.0-candidate.3）

- 截图/度量改用 CDP `Emulation.setDeviceMetricsOverride`（390 移动 UA：inner=client=390；
  1440 桌面容忍原生滚动条 clientWidth 差值），逐图断言 innerWidth/clientWidth/scrollWidth/
  scrollX/PNG 尺寸/元素边界均在视口内（`*-metrics.json` 全 PASS），并保存完整 DOM 文本；
  未改运行 CSS（真实 390 布局无溢出）。candidate.1/candidate.2 只读保留。
- `tests/test_news_service_api.py`：新增独立用例——MarketEvent 时间有效、关联 MoveEvent 的
  `detected_at_utc` 或 `created_at_utc` 损坏时详情 GET 返回 404（不伪造时间）。
- 视觉证据：`design-evidence/v0.4.0-candidate.3/`（candidate；parent=candidate.2 rejected）。

## [0.3.0] - 2026-09-09 — M2：Phase 3–5 新闻采集与催化判断

### 新增（Phase 3：Moomoo 新闻）

- `models/news.py`：NewsItem（稳定 ID：provider_id → canonical URL → SHA-256；NY/时区转 UTC；
  标题/时间不可靠即丢弃；raw_text ≤2000；related 大写去重）。
- Provider 抽象（`providers/news_base.py`）+ 工厂：`MockNewsProvider` / `MockFlashNewsProvider`
  （direct/indirect/macro/trading/empty/dup 六场景 fixtures）、`MoomooNewsProvider`
  （独立 OpenQuoteContext、线程化 `get_search_news`、行级坏行隔离）。
- `services/news_limiter.py`：进程级滑动窗口限流（10 次/30 秒，第 11 次严格等过窗口；
  fake clock/sleeper 可注入）+ TTL 缓存 + 并发 single-flight（缓存命中不耗额度）。
- `NewsInvestigator`：有界优先队列（手动 0 > symbol/alias 10 > 关系 20，稳定 seq）；
  MoveEvent 自动非阻塞入队（队列满只 warning）；查询顺序 ticker→别名→flash→关系补充。

### 新增（Phase 4：华尔街见闻）

- `providers/wallstreetcn.py`：仅固定公开页 `https://wallstreetcn.com/live`；HTTPS/固定域名
  校验、跨域重定向拒绝、总超时、流式响应体上限；纯函数 parser（离线 fixture 验收）；
  失败（timeout/429/5xx/解析失败）→ provider unavailable，不拖垮其余 provider 与 `/api/health`。
- `providers/mock_news.py` 时钟可注入，测试把 fixture 锚定参考时间。

### 新增（Phase 5：催化判断）

- `services/market_keywords.py` + `news_deduper.py`（精确+模糊，阈值可注入）+ `news_ranker.py`
  （内部 relevance 只用于稳定排序，不外露）。
- `services/explanation.py`：ExplanationProvider Protocol + 模板实现（不写伪精确/因果）。
- `services/catalyst.py`：RelationResolver + MarketEventBuilder；
  DIRECT → INDIRECT → MACRO → TRADING → UNKNOWN；evidence ≤5、UNKNOWN 固定文案；
  同 move_event 幂等（唯一约束 + 确定性 id）。
- `services/news_investigator.py`：worker 生命周期、provider 状态聚合、降级（全失败 → UNKNOWN）。

### 存储 / API / WS

- SQLite v3：`news_items`（upsert 幂等）、`market_events`（move_event_id 唯一）；迁移幂等，
  v2→v3 升级不丢旧 MoveEvent；时间全 UTC。
- REST：`POST /api/symbols/{symbol}/investigate`（无 MoveEvent 404；重复调用复用同一
  MarketEvent）、`GET /api/news?symbol=&limit=`、`GET /api/market-events?limit=`。
- WS `/ws/quotes` 新增 `market_event` envelope（quote/move_event/provider_status 不变）。
- CORS 允许 POST（仍限本地 origin）；`QuotePipeline` 增加非阻塞 `move_event_sink`。

### 测试与真实 smoke

- 后端新增 44 项定向测试（验收 1–19 全覆盖），全量 **90 passed**；`pip check` 干净；
  `npm ci/lint/build` 通过。
- 真实 smoke：WallstreetCN 公开 live 页无登录 GET **PASS**（200，71KB，parser 抽出条目）；
  Moomoo Search News **SKIPPED: OpenD/news entitlement unavailable**（无 mock 冒充）。
- 版本统一 `0.3.0`（backend/app、config.py、frontend package.json/lock）。

### 未实现（按计划留待后续）

- Phase 6 Moving Now 移动端 UI、Phase 7 PWA/Web Push 未实现；可选 LLM 只保留未启用边界；
  无凭证/Key/登录态；未引入 Redis/Celery/Docker/浏览器自动化。

### M2 第 2 次极窄返修（中文关键词列表中的 ASCII 词漏口）

- `services/market_keywords.py`：从 `COMPANY_EVENT_WORDS_ZH`/`MACRO_MARKERS_ZH` 移除重复的
  ASCII `fda`/`cpi`，并让 `match_any_cjk()` 强制跳过不含 CJK 的条目（ASCII 只走词边界路径），
  杜绝 `AFData→DIRECT`、`cpilot/acpi→MACRO` 类子串误判；独立词 `FDA`/`CPI` 正例保留。
- 回归：`tests/test_repair_m2_1.py` 新增 3 项（函数级负例/列表级 CJK 守卫/构建器级
  `AFData`/`cpilot`/`acpi` → UNKNOWN），全量仍为 117+3 = 120 passed。

### M2 第 1 次窄返修（启动降级/词边界/限流严格边界/single-flight/WS 固定页/去重空标题）

- `services/news_investigator.py`：`start()` 对 search/flash 分别隔离连接；任一 connect 失败
  只降级并记录 `startup_errors`，不阻止 worker/行情/`/api/health`；`provider_statuses` 与
  复用路径的 `base_provider_statuses()` 均如实报 unavailable（不伪报 ok）；shutdown 幂等关闭
  已创建资源；ensure/worker 广播统一在 `_investigate` 内以对象发送（修复 dict.as_json）。
- `services/market_keywords.py` + `services/catalyst.py`：ASCII ticker/英文关键词改为 token/
  词边界或短语连续匹配；`satellite` 不再误中 `LITE`、`fed` 不再命中 `FedEx` 等；
  resolver 顺序冻结为 SELF → peer/sector → MACRO → TRADING（含宏观词的明确 peer 不再被吞）。
- `services/news_limiter.py`：滑动窗口严格 `> window` 才放行（t=30.0 恰边界不放行，须经
  sleeper 推进）；`asyncio.Lock` 串行化并发 acquire，取消等待者不吞额度不死锁；single-flight
  等待者取消不再 cancel 共享请求（仅取消自身等待），`_inflight` 清理按 task 身份防误删。
- `providers/wallstreetcn.py`：配置入口与最终响应 URL 均锁定固定
  `https://wallstreetcn.com/live`（等价规范化，拒绝同域其他路径/HTTP/端口/query/fragment/凭据）；
  3xx 一律 unavailable。
- `services/news_deduper.py`：空 `normalized_title` 不再返回伪精确 key，不同短标题保持独立。
- 回归：新增 `tests/test_repair_m2_1.py`（26 项：启动降级三态、分类负例/正例、limiter 边界/
  并发/取消、single-flight 取消、WS 固定页/3xx/同域路径、空标题去重）；全量 **117 passed**。

## [0.2.0] - 2026-09-09 — M1：Phase 1 行情管线 + Phase 2 异动检测

### 新增（Phase 1）

- 统一行情契约 `NormalizedQuote`（`backend/app/models/quote.py`）：provider 无关，
  prev_close/open/high/low/volume/turnover 可空不伪造；美股来源时间按
  `America/New_York`（zoneinfo）转 UTC；重复/乱序 quote 幂等忽略并记录。
- `QuoteProvider` 抽象（`providers/base.py`）+ 工厂（`providers/factory.py`）：
  - `MockQuoteProvider`：离线、确定性、多场景（default / up100to103 / quiet）；
  - `MoomooQuoteProvider`：可选真实适配器（官方 `moomoo-api` 10.10.7008，导入名 `moomoo`），
    OpenD 默认 127.0.0.1:11111，只订阅 `SubType.QUOTE` push；SDK 线程→asyncio 有界队列桥接；
    未安装/失败显式 unavailable/reconnecting。
- `QuotePipeline`（`services/pipeline.py`）：connect/subscribe/断线退避
  （1,2,4,8…30s，可注入 sleeper/jitter）；provider 失败不影响 `/api/health`；
  行情→快照→WS 广播→检测器→MoveEvent 持久化+广播。
- REST/WS：`GET /api/quotes`、`GET /api/provider-status`、`GET /api/move-events?limit=`
  （倒序，上限 200）、`WS /ws/quotes`（quote/move_event/provider_status envelope）。
- `WsHub`（`services/hub.py`）：每客户端有界队列 + drop_oldest/drop_new，慢客户端不拖垮生产者。

### 新增（Phase 2）

- `MoveDetector`（`services/move_detector.py`）：有界 rolling buffer；
  1m/5m/15m 窗口变化（基准=窗口起点或之前最近一条，窗口内无数据→None）；
  daily（prev_close>0）、gap（open+prev_close 可靠）；同 symbol+方向 cooldown 内只发一次；
  多规则单事件：最短 rapid > daily > gap；阈值全部读 `config/detection.yaml`。
- `config/detection.yaml`：新增 `cooldown_minutes: 15`。
- SQLite 幂等迁移（`db/database.py`）：`schema_migrations` + `move_events` 表，UTC 时间。

### 前端

- 仪表盘首页（`components/market-dashboard.tsx`）：保留 Backend Connected/Disconnected；
  Watchlist 行情表（无数据行显式 unavailable）、Provider/WebSocket 真实状态、最近 MoveEvent 列表；
  WS 断线自动重连（退避重试）并有可见状态；后端暂不可用不白屏。
- 版本统一 `0.2.0`（backend/app/core/config.py、backend/.env.example、frontend/package.json）。

### 测试与证据

- 后端 32 项测试覆盖任务包验收 1–7；`pip check` 干净；前端 lint/build 通过；
  mock 端到端：12 ticker 10s 内价格变化、单次 `LITE UP/RAPID +3%` MoveEvent、
  停后端→Disconnected/自动重连→重启恢复。
- 真实 OpenD smoke：SKIPPED（本机无运行中 OpenD/行情权限），不属交付失败。

### 未实现（按计划留待后续）

- Moomoo Search News、华尔街见闻、催化判断、LLM、PWA、Push、完整 Moving Now UI 未实现；
  未引入 Docker/Redis/Celery/外部数据库；未提交任何凭证或真实行情快照。

### 真实 Moomoo 适配器修正（M1 第 1 次窄返修）

- `providers/moomoo.py`：
  - callback 覆写签名修正为 SDK 契约 `on_recv_rsp(self, rsp_pb)`，单参数调用父类并按其
    `(ret_code, data)` 返回；不再因第二参数缺失导致 TypeError。
  - `data_date + data_time` 合并为 `YYYY-MM-DD HH:MM:SS`（优先完整 `update_time`），
    按 `America/New_York` 转 UTC；缺日期不猜。
  - 可选数值安全解析：`N/A`/`--`/`NaN`/`Infinity`/负数/不可转换均映射 `None`，
    `last_price` 无效整行跳过并 warning，不再击穿行情流。
  - 队列溢出改为 loop 内 `_enqueue` 捕获 `QueueFull`（drop-new + warning），
    event loop 未捕获异常为 0；loop 已关闭安全退出。
  - `connect()` 幂等先关闭旧 context；`set_handler`/后续初始化失败立即关闭新 context；
    `close()` 幂等且单次失败只记 warning。
- `services/pipeline.py`：connect/subscribe/stream 失败或流正常意外结束后，
  先 `provider.close()` 再退避重连，避免 SDK context/线程累积；close 失败不遮蔽原始错误。
- 测试：新增 `tests/test_moomoo_provider.py`（12 项定向回归：签名/契约、时间合并、
  数值防御、满队列溢出、context 生命周期）；扩展 `tests/test_pipeline_reconnect.py`
  （失败/断流/正常结束均先 close，退避序列不变）。
- 版本一致性：`frontend/package-lock.json` 根版本同步 `0.2.0`；README health 示例 `0.2.0`。

## [0.1.1] - 2026-09-08 — Phase 0 第 1 次窄返修

### 修复

- `frontend/next.config.ts`：
  - 新增 `allowedDevOrigins: ["127.0.0.1"]`：允许任务包约定的 `127.0.0.1` 本地开发入口加载 Next.js dev 资源，消除 `Blocked cross-origin request to Next.js dev resource`。
  - 新增 `agentRules: false`：禁止 `next dev` 自动生成 `AGENTS.md` / `CLAUDE.md`，启动后 Git 工作树保持干净。

### 未改动

- 未进入 Phase 1；未改动后端、配置 YAML 与 PM 治理文件。

## [0.1.0] - 2026-09-08 — Phase 0：Windows 项目骨架

### 新增

- `backend/`：FastAPI 应用骨架
  - `GET /api/health`：返回 `status/app/version/time`（UTC），不泄露环境变量或路径。
  - 统一 Settings（`backend/app/core/config.py`）：默认值 <- `.env` <- 环境变量（前缀 `MNR_`），路径默认锚定项目根目录。
  - 结构化日志（`backend/app/core/logging.py`）：JSON Lines（timestamp/level/component/message），敏感键值统一脱敏。
  - SQLite 初始化（`backend/app/db/database.py`）：目录不存在可创建；建立 `app_meta` 元信息表（UTC）。
  - 测试：`tests/test_health.py`、`tests/test_config.py`、`tests/test_database.py`（健康接口、配置读取、SQLite 初始化/读写）。
  - `requirements.txt` / `requirements-dev.txt` / `requirements.lock.txt`（冻结精确版本）。
  - `.env.example`（真实 `.env` 不入库）。
- `frontend/`：Next.js + TypeScript 骨架（App Router）
  - 首页请求后端健康接口，显示 `Backend Connected` / `Backend Disconnected`；后端不可用时页面正常渲染。
  - `npm run lint` 与 `npm run build` 通过。
- `config/`：`watchlist.yaml`、`relations.yaml`、`detection.yaml`（结构承接计划书 §7/§8/§15，可解析，测试覆盖）。
- `README.md`：PowerShell 环境创建、安装、启动、测试、build 命令。
- 仓库初始化：Git 分支 `review/phase-0-skeleton`；`.gitignore` 排除 `.venv`、`node_modules`、`data/`、`logs/`、`.env` 等。

### 未实现（按计划留待后续阶段）

- Moomoo / OpenD 行情、新闻、华尔街见闻、异动检测、催化判断、WebSocket、UI 卡片、PWA、Push 一律未实现。
- 未使用 Docker；未接真实外部服务；无密钥/凭据入库。
