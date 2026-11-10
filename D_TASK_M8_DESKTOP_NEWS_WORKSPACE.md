# D 长任务：M8 桌面 News Workspace（真实数据优先）

状态：`D UI 候选已交付；真实自选股新闻主链验收失败，产品验收重新打开`

执行者：同事 D（外部 DeepSeek / OpenCode）

PM：当前主 Agent，保留范围、数据口径、审核、验收与合并权

目标分支：`review/m8-desktop-news-workspace`

精确起点：以包含本任务包的 PM 派发提交为准

目标版本：`0.7.0`

视觉父版：`design-evidence/v0.6.0-candidate.1/`

新候选：`design-evidence/v0.7.0-candidate.1/`

## 1. 任务目标

在现有 V1 真实能力上，把默认桌面入口重做为面向自选股的实时新闻工作台：左侧 Watchlist，中间 Newsfeed，右侧 Detail。参考 Benzinga Pro / TradingView 的工作流、信息密度和区域联动，不复制品牌、素材或其数据能力。

打开网页后应先看到“我的自选股最近有什么新闻”，而不是必须等新闻形成 CatalystEvent 才出现。NewsItem、Incident、CatalystEvent、QuoteState 仍是不同对象；工作台只组合展示，不改业务语义。

这是一个连续长任务。按本文顺序持续完成 Audit、实现、验证、候选证据和一次最终交付；除非涉及数据丢失、凭证、既有冻结契约冲突或必须扩大范围，不要每完成一个小步骤就停下来等待 PM。

## 2. 最高优先级硬门禁

违反任意一条即视为本任务失败：

1. 生产页面只能展示当前 Backend API、数据库和已接入 Provider 实际返回的真实数据。
2. 当前 Provider 仅允许 Moomoo 与 WallstreetCN；不得新增、抓取、搜索或临时接入 Reuters、Bloomberg、Benzinga、RSS、网页搜索或任何第三方源。
3. `source=Reuters` 只能在现有 Provider 实际返回并已形成真实 NewsItem 时显示；它不等于接入 Reuters Provider。
4. 不得伪造新闻、行情、Catalyst、时间、summary、sentiment、importance、impact、AI explanation、RVOL、VWAP、HOD、LOD 或任何事实。
5. 不得猜测发布时间。只有日期精度就显示真实日期或“时间精度不足”；不得生成分钟、时刻或“42 分钟前”。
6. 字段不存在或值为空时隐藏对应 UI，不写创造事实的 fallback。禁止类似 `item.source ?? "Reuters"`、`item.summary ?? "AI 分析"`、`item.sentiment ?? "Bullish"`。
7. Fixture / Mock 只能位于 `tests/`、`fixtures/`、`storybook/` 或 `dev-preview/`，不得进入 production data path，生产入口不得 import。
8. Fixture 截图必须在画面和交付报告中明确标注：“该截图中的新闻数据为开发 Fixture，不是真实实时市场数据。”
9. 不修改 MoveDetector、Incident 聚合/调查逻辑、Catalyst 判断、News Ranking、Provider Routing、Rate Limit、AI、Push 或数据库核心结构。
10. 数据覆盖不足是 `DATA COVERAGE LIMITATION`，不是 UI bug；宁可真实但内容少，也不能假而完整。
11. 发现超范围问题只记录到 `FOLLOW_UP_ISSUES.md`，不顺手修。
12. 完成后停止，不进入 Provider、AI、Push、Chart、Options、PWA 或下一阶段。

## 3. 冻结的数据语义

- `GET /api/news?symbol=&limit=` 是 Newsfeed 的主数据源；它返回真实存储的 `NewsItem`，当前支持 `symbol` 和 `limit`。
- NewsItem 当前真实字段以代码和实际 sample response 为准，已知模型包含：`id`、`provider`、`provider_id`、`source`、`title`、`normalized_title`、`url`、`published_at_utc`、`source_time_raw`、`related_symbols`、`category`、`raw_text`、`fetched_at_utc`。
- 并非模型里的所有字段都适合直接展示。`normalized_title`、`fetched_at_utc` 等内部字段不得冒充用户事实；`raw_text/category` 只有在 Audit 证明其真实语义和来源稳定时才可展示，否则隐藏。
- Moomoo 真实 Search News 当前可能只有月/日精度，项目会拒绝猜年份/时刻并将不可靠行丢弃，同时 provider 标记 `degraded/insufficient_publish_time_precision`。不要绕开或“修复”这一真实降级。
- `GET /api/quotes` 提供 Watchlist 行情；不可用行显示不可用，不补价格。
- `GET /api/incidents` / `{id}` 提供真实 Incident 与 investigation state。
- `GET /api/catalyst-events` / `{id}` 提供已形成的真实 CatalystEvent、相关新闻与影响快照。
- `GET /api/news-provider-status`、`GET /api/runtime-status` 与现有 WebSocket 只用于真实连接/降级状态。
- `NEWS_ONLY` 只表示该 NewsItem 当前没有已验证的 Catalyst 关系，不代表利好、利空或无影响。
- `CATALYST` 只能依据现有 API 可证明的 NewsItem ↔ CatalystEvent 关系显示。
- `UNDER_REVIEW` 只能依据真实 Incident `INVESTIGATING` 状态显示，并且必须视觉上与 NewsItem/CatalystEvent 区分；不能把 Incident 冒充新闻。
- 不显示“无价格反应”等无法由当前冻结字段可靠证明的判断。

不得新增 Backend API、数据库 migration、表、字段或 Provider 适配。若前端无法从现有 API 精确证明某种状态，隐藏该状态并写入数据缺口文档。

## 4. 允许与禁止的修改范围

允许：

- `frontend/app/**`
- `frontend/components/**`
- `frontend/lib/**`
- `frontend/*.json` 中版本号或既有构建配置的必要最小改动
- `frontend/tests/**`、`frontend/fixtures/**`、`frontend/dev-preview/**`（若新建，必须严格隔离）
- `CURRENT_UI_AUDIT.md`
- `UI_DATA_CONTRACT.md`
- `NEW_WORKSPACE_PLAN.md`
- `NOT_AVAILABLE_YET.md`
- `FOLLOW_UP_ISSUES.md`
- `CHANGELOG.md`
- `design-evidence/v0.7.0-candidate.1/**`

禁止：

- `backend/**` 的实现修改
- 数据库 schema / migration / 业务数据写入
- Provider、算法、调查、排序、路由、限流、Push、PWA、交易或凭证
- 真实用户数据、账号、Token、密钥进入提交或截图
- 新增前端依赖，除非现有技术栈无法完成且先停止并报告（默认不允许）
- merge、rebase、push、tag、release、deploy
- 覆盖或修改 `design-evidence/v0.6.0-candidate.1/` 或任何既有候选/已确认版
- 修改 PM 治理文件 `PROJECT_PROGRESS.md`、`HANDOFF.md` 和本任务包

## 5. STEP 1：先 Inspect，只做 Audit

开始任何 UI 修改前，必须完整检查：

- `frontend/` 当前路由、组件、types、data hook、空态/断连状态
- Backend API schema 与序列化结果
- NewsItem、CatalystEvent、Incident、Quote 模型
- Moomoo / WallstreetCN Provider 实现和降级语义（只读）
- 一组实际 sample API response：`/api/news`、`/api/quotes`、`/api/incidents`、`/api/catalyst-events`、`/api/news-provider-status`、`/api/runtime-status`

Sample response 可来自本地运行库或脱敏测试库，但不得把用户真实内容或敏感数据提交进仓库。只记录字段、nullability、精度、来源和脱敏示例。

在改 UI 前先提交或至少完整写好以下三份文档：

### `CURRENT_UI_AUDIT.md`

- 当前 `/` 为什么不能满足“先看自选股新闻”
- 现有路由、页面和三种对象的展示位置
- 当前可复用组件与必须替换的部分
- 真实数据不足、断连、空库时现有表现

### `UI_DATA_CONTRACT.md`

至少用表格逐项记录：`FIELD | AVAILABLE? | SOURCE/API | NULLABILITY | PRECISION | PRODUCTION DISPLAY | FALLBACK`。

覆盖 Watchlist、NewsItem、Incident、CatalystEvent、Provider/runtime status。明确区分：

- `YES`：当前 API 可真实提供
- `PARTIAL`：存在但精度/覆盖有限
- `NO`：不存在，生产 UI 必须隐藏
- fallback 只能是隐藏、`—`、未知、日期级显示、空态或受限提示，不能创造事实

### `NEW_WORKSPACE_PLAN.md`

- 路由和桌面布局
- 数据流与 API 调用
- selection/filter 状态
- loading/empty/error/degraded/recovery
- 响应式降级
- 测试和证据计划

只有三份 Audit 文档完成后，才开始 UI 实现。

## 6. STEP 2：Desktop Shell 与路由

- `/` 改为默认“总览”工作台，不再重定向到催化页。
- 桌面 1280px 及以上采用近全宽三栏：左栏 260–300px，中栏至少约 600px 且 flex:1，右栏 340–420px。
- 顶部 Header：Market News Radar；`总览 / 新闻流 / 催化 / 异动 / 自选股 / 系统状态`。
- 正常状态只显示安静的“● 实时”和真实本地显示时间；异常时显示“● 数据部分受限”，点击进入系统状态。
- Header 不显示 Backend Connected 大卡、版本号、Phase、UTC ISO 或 Provider 调试信息。
- 保留并接回既有 `/events`、`/moves`、`/watchlist`、`/system`、`/settings` 兼容行为；不要破坏 M7 页面语义。
- 建议新增 `/news` 作为完整 Newsfeed；可与 `/` 共用同一工作台 shell，但导航状态必须清楚。

## 7. STEP 3：左栏 Watchlist

- 始终展示现有 Watchlist 的真实 `GET /api/quotes` 数据：ticker、最新价、涨跌幅。
- `available=false` 或字段为空时显示诚实空值/不可用状态。
- 只有现有 API 能精确证明时才显示“新新闻 / Catalyst / Active Incident”提示；否则省略。
- 点击 ticker 后：中栏过滤该 ticker 的 NewsItem；右栏显示该 ticker 的真实信息；不离开工作台。
- 再次点击可取消过滤或保持选择，选择最简单稳定方案，并在文档写清。

## 8. STEP 4：中栏 Newsfeed（核心）

- 默认展示 Watchlist 相关的全部近期 NewsItem，而不是 CatalystEvent 子集。
- 使用现有 `/api/news`。可以一次取合理上限后用 `related_symbols` 与当前 Watchlist 做前端过滤，也可按选中 symbol 调现有参数；不得新增 Backend 能力。
- 按 API 返回的真实 `published_at_utc` 倒序；不改 News Ranking，不制造更精确顺序。
- 高密度 row，不用巨大卡片。优先级：Title → Ticker → Source → Time → 可证明状态。
- ticker chips 来自 `related_symbols`；为空就不显示，不猜 ticker。
- source 直接显示真实 `source`；不得用 `provider` 或默认 Reuters 替代缺失 source。
- URL 存在才显示原文链接，并保持安全的新窗口属性。
- 时间只从真实时间字段派生；若 Audit 发现原始精度不足但条目仍存在，显示真实精度或“时间精度不足”，不得猜。
- 没有 Catalyst 的新闻仍必须出现。这是本轮首要验收点。

Tabs 按“能证明才显示”实现：

- `全部`：真实 NewsItem，默认。
- `有催化`：仅当前 API 可证明与 CatalystEvent 关联的 NewsItem；无法精确映射时不显示该 Tab，不用标题猜测。
- `调查中`：仅在可用 API 能精确表达并能与当前视图清楚区分时显示；Incident 是独立对象，不得伪装成新闻。
- `快讯`：只有当前 API 能真实区分快讯来源/类别时显示；否则不显示。

严禁仅为满足设计稿而让每个 Tab 都出现。

## 9. STEP 5：联动、搜索与 Detail Panel

### 联动

- 选择 ticker：过滤 Newsfeed + 右栏进入 ticker detail。
- 选择 NewsItem：右栏进入 news detail，不跳页、不整页刷新。
- 选择 CatalystEvent：右栏进入 catalyst detail。
- 选择状态需有清晰视觉反馈和键盘可达性。

### 搜索

- 只做前端本地过滤已加载的 Watchlist ticker 与 NewsItem title，大小写不敏感。
- UI 明确是当前已加载内容的过滤，不暗示全网或 Provider 搜索。
- 不调用 Web Search，不新增 Search Provider。

### 右栏三种真实模式

1. 未选择：提示“选择左侧股票或新闻查看详情”。
2. Ticker：真实 ticker、可用价格/涨跌、若干真实 NewsItem；只有现有 API 能证明时才显示 Catalyst/Active Incident。
3. NewsItem：title、ticker、source、publish time、存在时的原文链接；额外字段只有 Data Contract 标记可真实展示时才渲染。
4. CatalystEvent：真实 headline、summary、symbols、影响快照、source/news；不把当前 Quote 当历史影响，不造缺失值。

不要为了填满右栏放空模块、假分析、评分或占位事实。

## 10. STEP 6：催化、异动、自选股与系统状态

- 催化页继续只展示真实 CatalystEvent；一个现实事件只展示一次，affected symbols 使用当前真实关系/快照。
- 异动页继续展示 Incident / Move 聚合语义，不把 raw move 塞进 Newsfeed，不改调查逻辑。
- 自选股完整页继续使用同一份真实 Quote 数据；工作台左栏负责导航，完整页负责更多行情信息。
- 系统状态页保留 Provider、WebSocket、Queue、Error、Uptime、news degradation 等诊断。
- 主工作台只保留简洁总状态；正常安静，降级可导航到系统状态。
- 任何发现的业务逻辑问题写入 `FOLLOW_UP_ISSUES.md`，本任务不修。

## 11. STEP 7：空态、异常与响应式

必须覆盖并验证：

- 后端断连：工作台不崩，显示受限/重连状态；恢复后自动回到真实状态。
- 空数据库 / 0 NewsItem：明确“当前没有可用新闻”，不填 fixture。
- Provider degraded：诚实显示数据覆盖/时间精度受限，不冒充 Connected/full coverage。
- Quote 不可用：保留 ticker 并显示不可用，不补价格。
- NewsItem 无 URL/source symbol/可选字段：相应控件或模块隐藏/降级。
- Catalyst 为空但 NewsItem 有数据：Newsfeed 正常显示所有 NewsItem。
- NewsItem 为空但 Catalyst/Incident 历史存在：对象各归其位，不互相伪装。

Mobile 只保证可打开、Newsfeed/Watchlist 可读、导航可用、无横向溢出；不要投入桌面同量级重设计，不做 PWA/Push。

## 12. Dev Fixture 隔离（可选）

只有真实/脱敏 API 无法稳定覆盖布局状态时，才可增加独立 `/dev/workspace-preview` 与 `frontend/fixtures/newsfeed.ts`（或等价明确隔离目录）。

- 生产 `/`、`/news` 及其依赖树不得 import fixture。
- preview 必须在非 production 构建中可控，并在页面显著显示 `DEVELOPMENT PREVIEW · MOCK DATA`。
- Screenshot 文件名、README/manifest 与最终报告都必须声明 fixture 非实时数据。
- 添加自动检查或测试，证明 production path 没有 fixture import。
- 全项目搜索 `mockReuters|fakeNews|demoNews|sampleCatalyst|placeholderMarketData` 以及新增 fixture 标识，确认只位于允许目录。

## 13. 验收案例

用隔离的脱敏测试数据验证，不写入正常用户数据库：

1. Watchlist 有 NVDA/LITE/CRWV；NewsItem 有 NVDA A、NVDA B、LITE C、CRWV D；只有 LITE C 与 CatalystEvent 有真实关系。
2. `全部` 必须显示 A/B/C/D；`有催化` 若实现，只显示可证明关联的 C；NVDA A/B 不因无 Catalyst 消失。
3. 选择 NVDA 后中栏只显示其真实 NewsItem，右栏只显示可证明字段。
4. 选择 NewsItem 后标题、source、时间、可选 URL 正确；缺失项不生成 fallback 事实。
5. 本地关键词/ticker 过滤只过滤已加载内容。
6. Incident `INVESTIGATING` 只作为调查状态/独立对象出现，不冒充新闻。
7. CatalystEvent 只出现一次，多个 symbol 使用当前真实关系/影响快照。
8. 0 NewsItem、Provider degraded、backend disconnected、recovery 都有诚实状态。
9. M7 `/events`、`/moves`、`/watchlist`、`/system` 和详情路径无重大回归。
10. 390×844 无横向溢出；桌面 1280/1440/1920 三栏稳定。

## 14. Tests、Build 与 Smoke

至少执行并保存结果：

- Backend 未修改，但运行与 UI 契约直接相关的 relevant tests；不得把未跑的全量测试写成通过。
- `python -m pip check`
- `npm ci --ignore-scripts`（仅依赖状态需要时；不得新增依赖）
- `npm run lint`
- `npx tsc --noEmit`
- 注入正确 `NEXT_PUBLIC_API_BASE_URL` 的 `npm run build`
- production smoke：`/`、`/news`（如实现）、`/events`、`/moves`、`/watchlist`、`/system`
- 浏览器交互 smoke：ticker 联动、news detail、本地搜索、空态、断连与恢复
- `git diff --check`
- fixture 关键词与 production import 审计

不要使用真实账号、凭证或需要登录的数据做 D 验收；PM 保留真实环境的最终确认。

## 15. 视觉候选与证据

- 先在 staging 完成，审核前冻结到全新的 `design-evidence/v0.7.0-candidate.1/`。
- 不修改父版 `v0.6.0-candidate.1`。
- 至少提供 1920×1080、1440×900、1280×800 的桌面截图，以及 390×844 的基础 mobile 截图。
- 桌面截图状态至少包括：默认总览、ticker selected、NewsItem selected、Catalyst selected、空/降级或断连状态。
- 记录真实 viewport、PNG 尺寸、DOM overflowX、关键栏宽和首屏条目数。
- 建立 `VERSION.txt`、清单、SHA256；版本统一为 `0.7.0`。
- 若截图使用 fixture，必须在画面、文件清单和报告中逐一标记：“该截图中的新闻数据为开发 Fixture，不是真实实时市场数据。”
- 若能用脱敏真实 API 截图，也必须说明数据来源与是否为实时环境，不得泄露用户数据。

候选只是待 PM 视觉审核的候选，不得写成 approved，不得替换正式资源。

## 16. 数据缺口文档

创建 `NOT_AVAILABLE_YET.md`，至少区分并解释：

- Reuters Direct Feed：未接入；只有现有 Provider 返回 `source=Reuters` 的 NewsItem 才可能显示。
- Bloomberg / Benzinga：未接入。
- Moomoo 新闻分钟级 publish time：当前真实返回可能不足，项目按既有规则降级/丢弃，不猜。
- summary、sentiment、importance、impact、AI analysis 等：以 Data Contract 为准；不存在就隐藏。
- 其他因当前数据无法实现的 Tab、badge、detail 模块。

格式使用：

`缺少能力 | 当前为什么无法实现 | 当前 UI fallback | 将来需要的数据/契约（仅说明，不实现）`

## 17. 提交与最终回传

- 在目标分支提交清晰、可审计的提交；不要改写 PM 历史。
- 工作树必须干净。
- 不 merge / push / tag / release / deploy。
- 完成一次候选后停止，等待 PM 轻度验收。

最终只用以下固定标题回传，内容必须实事求是：

### IMPLEMENTED WITH REAL DATA

- 页面 → 实际 API → 实际显示字段
- 关键交互与真实空态/降级处理

### UI-ONLY PREPARED

- 只预留布局/slot、没有数据能力的部分

### NOT AVAILABLE YET

- 当前没有的能力、原因、fallback；不得把它们写成已完成

### FIXTURE-ONLY

- 所有 fixture/mock 路径、使用场景、截图列表，并明确非实时数据

最后附：

- 提交 SHA 和 `git status --short`
- 修改文件列表
- 测试/build/smoke 命令与真实结果
- 视觉候选路径、截图、hash/overflow 证据
- `BLOCKED BY CURRENT DATA` 与已知问题
- 明确声明未修改 Backend、Provider、算法、DB schema、Push/PWA，且未发布
