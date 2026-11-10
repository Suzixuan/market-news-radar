# Phase C 框架与验收契约

日期：2026-09-18。需求来源：V1 返修计划书（原附件 `f8b86ef4-9451-45a4-b636-f086f681671d/pasted-text.txt`）第 8–22 节；后续 B.5 分类与右栏去重复要求优先于旧版 M8 文档。当前任务版本只在 HANDOFF.md 维护。

## 已定框架

- 保留 Next.js / React / CSS、现有 MarketFeedProvider、REST 与 WebSocket；不加状态库、组件库、Provider 或 schema。
- 桌面固定四模块：Watchlist / Watchlist News / Why It Moves / Details。1920px 建议约 18/45/17/20，允许为可读性调整；新闻为最大区域，各栏内部滚动。
- 复用 WorkspaceShell、WatchlistPane、Newsfeed、DetailPanel；仅新增 CatalystPane。`/` 默认工作台，`/news` 共用框架；旧完整页面保留。小屏只显示一个模块或复用现有独立页面，不挤四栏。
- 状态唯一来源是 `frontend/lib/workspace-state.ts`。shell 负责 dispatch，子组件不得维护第二份选中股票/详情状态。
- 首条验收链：NVDA → 重点新闻 → 新闻详情 → Catalyst → 关闭详情 → NVDA；再切 INTC，旧详情必须清除。
- 旧计划的“右栏最近五条新闻”被后续去重复要求取代；ticker 详情不再列新闻。B.5 重点/关联/全部、七组61只自选股和现有翻译保留。
- 旧计划“全部 Catalyst”按 B.5 质量门后的 API 集合理解，不恢复已排除的交易活动和无关事件。

## 字段与缺失处理

| 模块/字段 | 来源 | 可空/失败时 | 规则 |
|---|---|---|---|
| Watchlist 股票/分组 | feed.watchlistGroups、quoteRows | 加载/错误状态 | 保留配置顺序与7组，分组不改 selectedSymbol |
| 价格/当前涨跌 | /api/quotes | — / 行情不可用 | 不拿冻结影响替代现价 |
| 新闻数 | /api/news/coverage | 未获取不等于0 | 保留24h与截断说明，不用前端200条切片计数 |
| 全局新闻 | feed.newsItems | 加载/错误/空态分别表达 | 保持既有 Watchlist 关系与降序，不以 Catalyst 为显示前提 |
| ticker 新闻 | /api/news/ticker/{symbol} | 错误不得退回宽泛新闻 | 沿用 B.5 重点/关联/全部分类 |
| 中文标题 | 既有 useNewsTranslations | 保留英文原题 | 不加翻译源，不重置已有缓存 |
| Why It Moves | feed.catalystEvents | aggregatesOk=false 为错误，不能显示“无催化” | 复用聚合请求，不逐 ticker 发请求 |
| 当前股票事件 | event.symbol_relations | 缺失不推断 | 仅 DIRECT / SYMPATHY；调用 workspaceCatalysts |
| 事件数 | 筛选后的已加载集合 | 0可以诚实展示 | 默认最多20，标注“显示N条”，不得冒充数据库总数 |
| 事件标题/时间 | headline / published_at_utc | 时间无效显示 — | 保持 API 顺序，不用当前时间兜底 |
| 关系标签 | quality_type / symbol_relations | 不猜 | 使用现有 presentation；不把相关性写成因果 |
| 事件影响 | symbol_impacts | null 显示 — | 标明事件时快照；多股票不取任意一只代表全部 |
| 新闻详情/链接 | 现有 NewsDetail | 缺字段隐藏 | 保留安全URL校验、翻译和原题 |
| Catalyst详情 | /api/catalyst-events/{id} | loading/error/notfound | 保留现有证据、受影响股票和冻结快照 |

## 状态契约

选股票：切换 selectedSymbol，清除新闻/催化详情，默认重点；再点同股票清除筛选。点新闻/催化只替换 selection，保留股票上下文。关闭详情回到股票详情；清除股票同时清详情并回到全部。搜索和标签切换不隐式换股票。异步响应不得把上一次点击的详情覆盖到新选择。

## 核心验收（PM 独立执行）

1. 股票→新闻→催化→关闭→换股票：同页联动且无旧详情残留；失败条件是跨股票串内容或意外导航。
2. 0/1/7 条合法事件：分别显示0/1/7，0事件时新闻仍可读；失败条件是补造、只取第一条、错误态冒充空态。fixture仅用于隔离测试。
3. 同一事件对NVDA为DIRECT、INTC为UNRELATED：仅进入NVDA筛选；关系缺失也不进入。
4. B.5重点/关联/全部、七组、翻译仍可用；未知价格不变0、新闻计数口径不变。
5. 1920×1080：数据足够时首屏10+股票、10+新闻、4+事件与详情，各栏滚动而非页面无限拉长。1440×900可读；390×844无横向溢出，可完成新闻与详情链。
6. 加载、空、聚合失败、后端断连与恢复各有真实状态；保留旧完整页面。

PM 当前已验证状态转换和质量过滤纯函数、lint、TypeScript、隔离production build。四模块真实浏览器链仍未实现/未验收，不代表 Phase C 完成。
