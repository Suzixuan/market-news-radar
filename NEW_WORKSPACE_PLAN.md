# NEW_WORKSPACE_PLAN — M8 桌面 News Workspace 实施计划（v0.7.0）

本计划在 `CURRENT_UI_AUDIT.md` 与 `UI_DATA_CONTRACT.md` 之后编写，是本轮唯一实现依据。范围仅 `frontend/**` 与允许的根级文档；**不新增** Backend API、数据库字段/迁移、Provider、算法、依赖、Push/PWA。

## 1. 路由与导航

| 路由 | 角色 | 说明 |
|---|---|---|
| `/` | **总览工作台（默认）** | 三栏：左 Watchlist、中 Newsfeed、右 Detail。不再是重定向。 |
| `/news` | **完整 Newsfeed** | 与 `/` 共用同一 `WorkspaceShell`，中栏占主导，导航高亮“新闻流”，用于“只看新闻”的日常用法。 |
| `/events`、`/events/{id}` | 催化页与详情 | 保持 M7 语义（一事件一次、冻结影响快照）。 |
| `/moves` | 异动页 | 保持 Incident 聚合语义，不塞 raw move。 |
| `/watchlist` | 自选股完整页 | 与工作台左栏共用同一份 `/api/quotes` 数据。 |
| `/system`、`/settings`(307→`/system`) | 系统状态 | 保持诊断信息。 |
| `/event/{id}` | 旧 MarketEvent 详情 | 兼容保留，不改。 |

Header（`components/app-header.tsx`）保持：品牌 `Market News Radar` + 顶部导航 + 状态胶囊。

- 导航项（`components/nav-items.ts`）改为 6 项：`总览 /`、`新闻流 /news`、`催化 /events`、`异动 /moves`、`自选股 /watchlist`、`系统状态 /system`；短标签 `总览/新闻/催化/异动/自选/状态`。
- 状态胶囊：正常只显示 `● 实时 HH:MM`（本地真实时间），异常显示 `● 数据部分受限`，点击进入 `/system`（修正现有指向 `/settings` 的间接跳转）。Header 不显示版本号、Phase、UTC ISO、Provider 调试信息。

## 2. 桌面布局（≥1280px）

`components/workspace-shell.tsx`（client）使用 CSS Grid：`grid-template-columns: 268px minmax(600px, 1fr) 380px`。

```
┌───────────── Header（品牌 / 导航 / 状态胶囊）─────────────┐
│ 左栏 Watchlist │  中栏 Newsfeed（flex:1）  │ 右栏 Detail │
│ 260–300px      │  ≥600px                  │ 340–420px   │
└──────────────────────────────────────────────────────────┘
```

- 中栏为 `flex:1`，左/右栏固定宽度区间；三栏各自独立滚动（`max-height: calc(100vh - header - padding)`，`overflow:auto`），页级不产生横向溢出。
- 中栏允许 260–300px 与 340–420px 之间的收缩（1280px 时 `268 + 600 + 380 = 1248`，加间距在 1280 内成立）。

## 3. 中栏 Newsfeed 规则（核心）

**数据源**：新增 `fetchNews(limit)` → `GET /api/news?limit=200`（单次），字段按 `UI_DATA_CONTRACT.md` 准入。

1. 默认 Tab `全部` = API 返回的**全部**真实 NewsItem，保持 API 的 `published_at_utc DESC` 顺序，**前端不重排**。
2. Catalyst 关系只影响**标记与筛选**：
   - 行内“催化”标记仅在 `catalystEvents[].news_item_ids` 精确包含该 `news.id` 时显示，并显示该事件标题；
   - `有催化` Tab 只显示上述可证明集合；
   - 无催化的新闻**照常出现在 `全部` 中**（本轮首要验收点）。
3. 行结构（高密度，不用大卡）：`标题（最多 2 行）` → `ticker chips` → `来源` → `时间` → `可证明状态标记`。
4. ticker chips 只来自 `related_symbols`；为空则不渲染，不猜。
5. `来源` 直接显示真实 `source`（内部占位 `unknown` → `未知来源`）；**绝不**用 `provider` 或 Reuters 顶替。
6. 时间只用 `published_at_utc` 派生；无效显示 `—`。
7. URL 存在且 `safeExternalUrl` 通过才渲染“原文 ↗”（`target="_blank" rel="noopener noreferrer"`），并 `stopPropagation` 以免影响选中。
8. Feed 头部诚实标注：`已加载 N 条真实新闻 · 可证明关联自选股 M 条`，并提示这是“当前已加载内容”，不是全量/全网搜索。
9. Tab 集合固定为 `全部`、`有催化`（两者都可从现有 API 精确表达）；**不实现** `调查中`、`快讯`（理由见 `NOT_AVAILABLE_YET.md`）。

## 4. 左栏 Watchlist

- 数据：`/api/quotes`（现有 `feed.quoteRows`，12 只）。
- 行：`ticker | 最新价 | 涨跌幅`；`available=false` → “行情不可用”+ `—`，保留 ticker。
- 可证明标记（无则省略）：`新闻 N`（该 ticker 在已加载新闻中的可证明关联数）、`催化`（`catalystEvents[].symbols` 含该 ticker）、`异动`（`incidents` 中该 ticker 存在 `ACTIVE`）。
- 交互：点击 = 选中该 ticker（中栏过滤 + 右栏进入 ticker 模式）；**再次点击 = 取消选择**（最简单稳定方案，文档化）。
- 键盘：每行是 `<button>`，`aria-pressed` 表示选中，`Enter/Space` 可切换。

## 5. 右栏 Detail（三种真实模式）

| 模式 | 触发 | 内容 |
|---|---|---|
| 未选择 | 初始 | `选择左侧股票或新闻查看详情` |
| Ticker | 左栏/中栏 ticker | 真实价格/涨跌/行情时间（`/api/quotes`）；可证明的催化事件列表；可证明的 ACTIVE Incident（标注“异动（独立对象）”，链接 `/moves`）；该 ticker 的可证明新闻条目（点击切换到 news 模式） |
| NewsItem | 中栏行点击 | 标题、ticker chips、来源、发布时间、URL（存在才渲染）、`raw_text`（存在才渲染，标题“来源文本（Provider 原文，未改写）”）、可证明关联催化事件链接 |
| CatalystEvent | 新闻详情/催化页选择 | headline、summary、event_type、时间、affected symbols + **冻结影响快照**、关联新闻条数；实时行情不在右栏混入（保持 M7 边界） |

未选择时不显示任何占位事实；缺失字段直接省略模块。

## 6. 搜索

- Header 下方/中栏顶部的本地输入框：只过滤**已加载**的 ticker 与 NewsItem `title`（大小写不敏感 `toLowerCase().includes`）。
- 文案明确：`在本页已加载内容中过滤（非全网/Provider 搜索）`。
- 不调用任何 Web Search / 新 Provider。

## 7. 状态机：loading / empty / error / degraded / recovery

| 状态 | 表现 |
|---|---|
| loading | 各栏 `加载中…`（`EmptyState`），不伪造 0 数据结论 |
| connected 正常 | Header 安静 `● 实时 HH:MM`；无横幅 |
| 断连（`connection==="disconnected"`） | 顶部 `InlineError`（“后端不可用 / 数据受限”）+ 重试按钮；三栏各自显示受限空态；页面不崩 |
| 恢复 | 现有 WS 重连/`retry()` 机制；REST 刷新后自动回到真实数据（不缓存旧数据冒充实时） |
| 0 NewsItem | 中栏 `当前没有可用新闻`；若 search provider 为 `degraded`，附真实降级原因摘要 |
| Provider degraded | 中栏顶部降级条：`数据覆盖受限 · <provider 状态 label>` + 真实 `last_error` 摘要；点击去 `/system` |
| 0 CatalystEvent 但有新闻 | `全部` 正常显示全部新闻；`有催化` 显示“当前没有可证明关联催化事件的新闻” |
| 0 新闻但有历史催化/异动 | 各栏各归其位，不互相伪装 |
| Quote 不可用 | 左栏保留 ticker + “行情不可用” |

## 8. 响应式降级

| 断点 | 布局 |
|---|---|
| ≥1280px | 三栏（左 268 / 中 ≥600 / 右 380） |
| 1100–1279px | 两栏：左 240 + 中 flex；右栏 Detail 变为中栏下方全宽区块（`detail-below`），保持可读 |
| 768–1100px（Tablet） | 同上两栏，行内间距压缩 |
| <768px（Mobile） | 单列堆叠：Watchlist（可折叠为横向紧凑列表）→ Newsfeed → Detail；顶栏精简 + 既有底部导航；**无横向溢出**；不做桌面同量级重设计 |

## 9. 测试与证据计划

1. **文档门禁**：先提交三份 Audit 文档（本文件所在提交），再改 UI。
2. **静态门禁**：`npm run lint`、`npx tsc --noEmit`、注入 `NEXT_PUBLIC_API_BASE_URL=http://127.0.0.1:8010` 的 `npm run build`。
3. **Backend 相关回归**：`pytest -q`（只读、未改 backend）+ `pip check`。
4. **API smoke**：隔离临时库（`.run/m8-smoke/market.db`）+ mock provider → `/api/news`、`/api/quotes`、`/api/incidents`、`/api/catalyst-events`、`/api/news-provider-status`、`/api/runtime-status` 全部 200，并验证“有 NewsItem 但无 CatalystEvent”的可见性。
5. **production smoke**：`/`、`/news`、`/events`、`/moves`、`/watchlist`、`/system` 均 200 且为 production build（无 dev 覆盖层）。
6. **浏览器交互 smoke（CDP）**：ticker 联动、NewsItem 选中、Catalyst 选中、本地搜索过滤、空库、断连与恢复。
7. **fixture 审计**：全仓搜索 `mockReuters|fakeNews|demoNews|sampleCatalyst|placeholderMarketData`；确认 `frontend/` 下不存在 fixture 目录，production 入口未 import 任何 fixture（本轮**不创建** fixture 目录，因此无 import 风险）。
8. **视觉候选**：`design-evidence/v0.7.0-candidate.1/`，父版 `v0.6.0-candidate.1/` 保持不可变。1920×1080 / 1440×900 / 1280×800 桌面 + 390×844 mobile；状态覆盖：默认总览、ticker selected、news selected、catalyst selected、空/降级或断连。记录真实 viewport、PNG 尺寸、DOM `overflowX`、栏宽、首屏条目数；生成 `VERSION.txt`、清单、`SHA256SUMS.txt`。
9. **数据来源声明**：证据截图使用 `-Mode mock`（mock provider 数据）经真实后端 API/DB 路径渲染，**属开发 fixture 数据，不是真实实时市场数据**，必须在清单与报告中逐项标注。

## 10. 明确不做

- 不做 `frontend/fixtures/**`、不做 `/dev/workspace-preview`（本轮无需：脱敏 mock 库 + 真实 API 已能覆盖全部布局状态，避免任何 fixture 进入生产依赖树的可能）。
- 不实现 `调查中`/`快讯` Tab、不做 sentiment/importance/impact/AI 模块、不做图表/期权/PWA/Push。
- 不修改 Backend、Provider、算法、DB schema、PM 治理文件。
