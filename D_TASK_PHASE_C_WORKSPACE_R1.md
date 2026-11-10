# MNR-PHASE-C@R1 — 四模块组件接入与布局

上一版本：无（新任务）。本次变化：在 PM 统一状态框架上加入 Why It Moves 栏，调整四模块布局。状态：待用户转交，不表示 D 已接单。

## 目标与基线

仓库：`C:\Users\suzix\OneDrive\Desktop\投资\market-news-radar`。
接单时读取 AGENTS.md、HANDOFF.md 当前有效任务版本、WORKSPACE_DATA_CONTRACT.md。基线为本任务包首次提交（`git log -1 --format=%H -- D_TASK_PHASE_C_WORKSPACE_R1.md`），记录其 SHA；如果实际 HEAD 不等于该提交，先报告差异，不能自行覆盖。创建 `codex/phase-c-workspace-r1` 分支后实现。同工作树仅 D 写入，PM 等交付后独立审核。

## 允许路径与分工

PM 已实现且本包只读：`frontend/lib/workspace-state.ts`、`scripts/workspace-state.test.mjs`、Backend、API、Provider、分类规则及治理文档。

D 仅允许修改：
- `frontend/components/workspace-shell.tsx`：增加 CatalystPane 并接现有 handleCatalyst、selectedSymbol、selection；不要重写 reducer。
- 新增 `frontend/components/catalyst-pane.tsx`：调用 useMarketFeed 与 workspaceCatalysts；button 行同页选详情，支持键盘与 aria-pressed。使用真实标题、时间、关系与影响快照，缺字段诚实隐藏。
- `frontend/components/watchlist-pane.tsx`、`newsfeed.tsx`、`detail-panel.tsx`：密度/滚动/文案适配；不改新闻查询、分类、翻译或选择契约。
- `frontend/components/app-header.tsx`、`nav-items.ts`、`frontend/app/globals.css`：工作台层级与响应式，不删旧路由。清理工作台 GET /api、NewsItem、可证明等开发文案。
- `frontend/package.json`、`frontend/package-lock.json`：只同步版本0.12.0，不升级依赖。
- `CHANGELOG.md`、新增 `scripts/phase-c-workspace-probe.mjs` 与 `design-evidence/v0.12.0-candidate.1/**`；失败后新候选递增，旧版不覆盖。

允许范围不包含新增 Backend/API、移动原生App、PWA/Push、布局编辑器、图表或第五栏。Phase D 不在本包。若发现核心契约不足，报告 PM，不自行扩大允许路径。

## 实施约束

以 WORKSPACE_DATA_CONTRACT.md 为验收依据。四栏复用当前组件，CatalystPane只增加一份展示，不另建请求循环。不得从相关标题猜事件关系，不修改B.5门槛。保留ticker详情无重复新闻的行为。

视觉父版 `v0.11.0-candidate.2`，新版本 `0.12.0`。进入隔离 staging 并在空闲端口预览；不得覆盖当前3001/3012服务构建、停止现有服务或复制/输出.env。可连接现有8012只读数据，不更改其配置。正式入口替换需用户视觉确认。

## 自测与交付

运行 `node --test scripts/workspace-state.test.mjs`、frontend `npm.cmd ci --ignore-scripts`、lint、TypeScript、隔离production build；执行契约六组场景，记录输入、预期、实际、证据。真实与fixture分开，不能为凑4个Catalyst在生产造数据。

测试过程先走一条真实股票→新闻→详情→催化链，再验证1920/1440/390布局及错误恢复。没有真实事件时以隔离fixture验证交互，真实链明确未验证。涉及服务故障测试另起隔离实例，不停止用户日用服务。

展示前冻结候选源码、截图、VERSION.md、SHA256SUMS.txt，标明父版、候选、视口与数据来源；真实新闻/行情截图遵守AGENTS不提交Git要求，保存在ignored `smoke-evidence/phase-c-r1/`，Git仅提交脱敏/fixture截图与证据索引。不要提交数据、密钥、缓存或构建。

最后核对允许路径、所有提交与干净工作树；只本地提交，不push/merge/tag/release/deploy。回滚为撤销本包提交，不删除旧候选、不触碰数据库与PM基线。

回传三个标题：变更文件（含 MNR-PHASE-C@R1、基线/全部提交SHA）、验证结果、待审问题。写“待PM独立验收”，不能宣布Phase C完成。
