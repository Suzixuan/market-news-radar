# D 任务包：M3 / Phase 6 — Moving Now 移动端 UI

## 0. 身份、基线与连续执行

- 执行者：同事 D（外部 DeepSeek/OpenCode）。
- 仓库：`C:\Users\suzix\OneDrive\Desktop\投资\market-news-radar`
- 分支：`review/m3-moving-now-ui`
- 精确起点：本任务包所在 PM 治理提交（派发消息会给出完整 SHA）。
- 已验收父版本：`0.3.0`，代码基线 `7b92675f8d7a8387fc64b4a7994d4e9a0bb77813`；PM 验收治理提交 `d05845bc1981993fef7ebf296a6b1f89c48271b0`。
- 目标候选：`0.4.0-candidate.1`；代码版本号统一为 `0.4.0`。
- 连续完成本包全部实现、测试、构建、浏览器验收、截图与提交后再一次性回传；不要每完成一个页面就停下等审核。只有任务包内部出现无法自行消解的硬冲突、需要凭证/付费或会改变产品方向时才停。

## 1. 唯一目标

把现有工程化行情表升级为手机上每天能用的 **Moving Now**：主页优先呈现“哪只股票正在异动、目前找到什么催化、证据是什么”，并提供真实事件详情、时间线、新闻来源和数据源状态。

本包只做 Phase 6 UI 和支撑它的最小只读查询，不做 Phase 7 PWA/Web Push。

## 2. 已冻结的数据口径

1. 不生成、不补齐、不猜测任何价格、涨跌幅、新闻、来源、时间或因果。
2. 主页事件卡以真实 `MarketEvent` 为主；行情价格来自对应 symbol 的真实当前 `QuoteRow`，若不可用就明确显示“行情不可用”。异动幅度和触发规则来自与 `market_event.move_event_id` 对应的真实 `MoveEvent`。
3. `UNKNOWN` 必须保持“暂未找到明确新催化”，不得用视觉或文案暗示已确认因果。
4. 时间线只允许使用现有真实时间：MoveEvent 检测时间、MarketEvent 创建/更新时间、Evidence 发布时间。当前系统没有逐笔价格历史，禁止伪造示例中的 09:42/09:47/09:51 价格路径；数据不足时显示说明。
5. 证据只展示后端返回的 3–5 条最相关 `evidence`；少于 3 条时按实际数量展示，绝不填充占位新闻。外链为空时不渲染可点击链接。
6. Catalyst 映射固定：`DIRECT=直接催化`、`INDIRECT=行业间接催化`、`MACRO=宏观催化`、`TRADING=交易驱动`、`UNKNOWN=暂未确认`。颜色不能成为唯一语义。
7. Source 状态必须来自后端真实状态；不可用/断连要可见，不能用静态绿色圆点冒充。

## 3. 最小后端补线（PM 冻结契约）

只允许为 UI 增加以下只读能力，不改变 M2 判断、provider、limiter 或存储语义：

### 3.1 `GET /api/market-events/{event_id}`

- 成功：`200 {"market_event": <MarketEvent>, "move_event": <MoveEvent>}`。
- `event_id` 不存在：404。
- MarketEvent 存在但关联 MoveEvent 缺失：不要编造；返回 404 或 409，并写清测试与 UI 降级方式，优先 404。
- 数据库只增加按主键读取的纯查询函数；不得迁移 schema。

### 3.2 `GET /api/news-provider-status`

- 成功：`200 {"provider_statuses": {"search": <ProviderStatusOut>, "flash": <ProviderStatusOut>}}`。
- 直接复用 `news_service.base_provider_statuses()`；启动失败必须继续如实显示 unavailable，不新增伪状态。

为以上契约补成功、404/缺失关联、unavailable 状态回归测试。不要新增写接口。

## 4. 页面与交互

### 4.1 全局壳与导航

- 中文优先，保留产品名 `Market News Radar`；文案更新为 Phase 6，不再写 Phase 1/2。
- mobile-first：以 390×844 为首要视口，同时在 1440×900 不松散、不拉成超宽行。
- 手机端使用稳定、易触达的导航（底部或紧凑顶部均可），至少到 `/`、`/watchlist`、`/settings`；当前页状态清晰，触控目标不小于约 44px。
- 深色主题是正式样式，不做炫光/赛博装饰；层级依靠排版、间距、边框和少量状态色。避免整页表格、横向滚动和传统新闻瀑布流。
- 保留并改善 Connected/Disconnected、加载、空、错误和重试状态；后端不可用时页面仍可导航、不白屏。

### 4.2 `/` — Moving Now

- 首屏标题为 `Moving Now`，事件卡按最新时间倒序。
- 每张卡至少显示：ticker、方向、当前价格/日涨跌（真实行情可用时）、催化标题、中文催化类型、事件时间、去重后的来源名、`查看原因`。
- MarketEvent、MoveEvent、QuoteRow 需按真实 id/symbol 连接；连接不到的数据明确降级，不把其他事件或当前行情错配给它。
- WebSocket 增加 `market_event` envelope 类型；收到新事件时幂等置顶。仍保留 quote/move_event/provider_status 更新与自动重连。
- 没有 MarketEvent 时显示明确空状态和数据源状态入口；不要退回旧 MoveEvent 技术列表作为主页主体。

### 4.3 `/event/[id]` — 事件详情

- 使用 3.1 的详情接口，呈现 ticker、方向、真实价格/幅度、催化类型、headline、explanation。
- 单独区分“发生了什么”“为什么可能相关”“证据”；不得把 `INDIRECT` 的第三方合同写成目标公司的合同。
- 时间线按真实时间排序并标明节点类型（新闻发布、异动检测、解释生成/更新）；无更细粒度价格路径时给出克制说明。
- 新闻证据最多 5 条，展示 source、title、published time、relation kind、rationale；真实 URL 才可打开，外链使用安全属性。
- 无效 id、404、后端断开分别有清晰状态和返回入口。

### 4.4 `/watchlist`

- 复用真实行情和 WebSocket，做手机可读的卡片/紧凑列表；桌面可使用表格，但手机不得横向滚动。
- 展示 ticker、价格、当日变化、session、更新时间、provider；缺数据明确 unavailable。
- 不新增自选股编辑接口。

### 4.5 `/settings`

- 本阶段只做只读运行状态：行情 provider、WebSocket、news search、flash/华尔街见闻，以及最后错误（有则显示）。
- 可以说明“PWA / Push 将在 Phase 7 开启”，但不得放一个看似可用却不工作的 Push 开关。
- 不新增阈值编辑、凭证输入或生产配置写入。

## 5. 类型、组件与质量边界

- 在 `frontend/lib/api.ts` 补齐与后端一致的 `EvidenceRef`、`MarketEvent`、新闻 provider 状态、详情响应和请求函数；严格处理 null/缺字段/HTTP 错误。
- 拆分可维护组件；不要把全部页面继续堆进单个 `market-dashboard.tsx`。可以重构现有组件，但不得改动冻结的后端业务判断。
- 不引入新 UI 框架、图表库、状态库或图标包；使用现有 Next/React/CSS 即可。确有必要新增依赖时必须在最终待审问题解释原因和许可证。
- 保留键盘可访问性、可见 focus、语义化 heading/link/button；颜色不是唯一状态提示。
- 不把 mock 数据硬编码进生产组件；视觉验收用现有 backend mock provider 产生的真实本地 API/WS 数据。

## 6. 允许路径

- `frontend/app/**`
- `frontend/components/**`
- `frontend/lib/**`
- `frontend/package.json`
- `frontend/package-lock.json`
- `frontend/README.md`
- `backend/app/api/news.py`
- `backend/app/db/database.py`
- 与 3.1/3.2 直接对应的 `backend/tests/**`
- 仅为统一 `0.4.0`：`backend/app/core/config.py`、`backend/.env.example`
- `design-evidence/**`
- `README.md`
- `CHANGELOG.md`

禁止修改：`PROJECT_PROGRESS.md`、`HANDOFF.md`、任何 `D_TASK*`/`D_REPAIR*`、M2 provider/limiter/catalyst/explanation、SQLite schema、凭证或用户数据。

## 7. 视觉版本与证据

遵循不可覆盖版本：

1. 修改前把当前 `0.3.0` 首页在 390×844 和 1440×900 的基线截图冻结到 `design-evidence/v0.3.0-parent/`，附 `VERSION.md` 与 `SHA256SUMS.txt`，状态写 `accepted-parent`。
2. 实现期间可使用未提交的 staging；对 PM 展示前，将完整候选截图冻结到 `design-evidence/v0.4.0-candidate.1/`，至少包含：
   - 390×844：首页有事件；首页空/断连；事件详情；watchlist；settings。
   - 1440×900：首页与事件详情。
   - `VERSION.md` 写 parent、候选号、变更、运行命令、视口与状态 `candidate`。
   - `SHA256SUMS.txt` 覆盖该候选目录内除清单自身外的文件。
3. 不覆盖父版本或候选目录；若需要第二轮视觉尝试，新建 `v0.4.0-candidate.2`，不要改 candidate.1。
4. 截图前确认页面使用本地 backend 的真实 mock API/WS 流程，不得用 DevTools 临时改 DOM 冒充。

## 8. 验收命令与浏览器验证

全部完成后至少执行：

```powershell
cd C:\Users\suzix\OneDrive\Desktop\投资\market-news-radar\backend
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pip check

cd ..\frontend
npm.cmd ci --ignore-scripts
npm.cmd run lint
npm.cmd run build

cd ..
git diff --check <PM治理基线>..HEAD
git status --short
```

浏览器端必须真实操作并记录：

1. 390×844 无横向滚动；三条导航均可达，返回路径有效。
2. mock 行情产生 MoveEvent/MarketEvent 后，首页卡出现；点击进入正确 `/event/{id}`，ticker、move_event_id、证据不串线。
3. 新 `market_event` WS envelope 到达后幂等置顶，不重复卡片。
4. DIRECT、INDIRECT、UNKNOWN 至少各验证一个确定性 fixture；INDIRECT 不冒充直接签约，UNKNOWN 不出现假证据。
5. 证据真实 URL 可安全打开；无 URL 不显示假链接。
6. 后端停止后显示断连/错误且页面不白屏；重启并点击重试或等待重连后恢复。
7. 1440×900 首页和详情布局正常。

若现有 mock 场景无法稳定生成上述三类，可只在测试/fixture 范围补确定性数据，禁止硬编码到生产 UI。

## 9. 提交与回传

- 只提交到 `review/m3-moving-now-ui`；不 merge、不 push、不 tag、不 release、不 deploy、不 force-push。
- 提交前确认没有 `.env`、数据库、日志、缓存、`.next`、`node_modules`、密钥、真实行情/新闻快照进入 Git。
- 完成后只回传以下三个标题：

### 变更文件

- 分支、最终 commit SHA、文件清单、候选证据目录。

### 验证结果

- 每条命令及退出结果；浏览器 7 项逐条结果；截图与哈希清单路径。

### 待审问题

- 未验证项、残余风险或“无”；真实 OpenD/付费权限不可用必须写 SKIPPED，不得用 mock 冒充。
