# D 返修包：M3 / Phase 6 第 1 次窄返修

## 0. 基线与目标

- 仓库：`C:\Users\suzix\OneDrive\Desktop\投资\market-news-radar`
- 分支：`review/m3-moving-now-ui`
- 返修基线：`0969511c78cec22280a626ed0322da094d39d0be`
- PM 治理提交：以派发消息中的完整 SHA 为准。
- 版本保持 `0.4.0`；`v0.4.0-candidate.1` 已冻结且 PM 判定不通过，禁止覆盖、修改或删除。返修视觉证据必须新建 `design-evidence/v0.4.0-candidate.2/`。
- 本轮只修下述 3 个同属 Phase 6 的运行/证据阻断，不重做页面、不扩大到 Phase 7。

## 1. 阻断 A：页面产生 WebSocket / REST 连接风暴

### PM 独立复现

PM 使用单个 390×844 浏览器标签，真实启动本地 backend/frontend，依次访问 `/`、事件详情、`/settings`。页面虽然可见，但后端持续出现：

- 不断新建 `WebSocket /ws/quotes`；
- 每轮重复请求 `/api/quotes`、`/api/provider-status`、`/api/move-events`、`/api/health`、`/api/market-events`、`/api/news-provider-status`；
- `Get-NetTCPConnection -LocalPort 8014` 在一个验收标签下实测 `Established=7`、`TimeWait=104`，2 秒后 TimeWait 继续增长。

这会持续消耗本地连接、CPU 与 provider/API 额度，属于实际运行阻断。

### 已定位的实现风险

`frontend/lib/use-market-feed.ts` 用跨 effect 共享的 `mountedRef` 保护回调。旧 effect 清理后，新 effect 很快把它重新设为 `true`，旧 WebSocket 的异步 `onclose` 因此可能“复活”并再次安排 `retryTick`。此外 effect 开头重置 `attemptRef.current = 0`，后端持续不可用时退避次数无法累积。

### 必须修正

1. 每次 effect 使用自己的局部 `disposed`/generation 边界；清理时先使旧 generation 失效，再关闭 WebSocket。旧连接的 `onopen/onmessage/onclose/onerror` 都不得修改新 generation 状态或安排重连。
2. 不在每次 retry effect 开头清零 attempt；只在首次初始化、真实连接成功或用户明确点击重试时按合理语义复位。失败重连保持 1/2/4/8 秒上限的真实递增。
3. 避免一次正常连接重复触发两套完整 REST 初始刷新；允许必要的首次同步，但不得形成持续请求循环。
4. 页面路由切换与 React Strict Mode 的 mount/cleanup 后，单标签稳定态只保留 1 个 `/ws/quotes` 活跃连接；离开使用该 hook 的页面或关闭标签后连接释放。

### 验收证据

- 真实 dev 模式（React Strict Mode）单标签验证 `/ → /event/{id} → /settings → /watchlist → /`。
- 每页稳定 10 秒后，不再持续出现新的 WebSocket accepted 或整组六个 REST 请求；单标签稳定态活跃 WS 为 1（短暂交接连接可出现，但必须收敛）。
- 后端不可用时重连间隔实际递增，不是永远每秒一次；恢复后自动回到 Connected。
- 将时间戳化的后端日志摘要或连接计数写入 candidate.2 `VERSION.md`，不得只写“已修”。

## 2. 阻断 B：新详情读取函数会伪造当前时间

### PM 代码证据

`backend/app/db/database.py` 新增的：

- `get_market_event_by_id()`：无效 `created_at_utc/updated_at_utc` 使用 `datetime.now(timezone.utc)`；
- `get_move_event_by_id()`：无效 `detected_at_utc/created_at_utc` 使用 `datetime.now(timezone.utc)`。

这违反任务包“不得补齐或猜测任何时间”的冻结口径，会把损坏数据伪装成刚发生的事件。

### 必须修正

- 新增详情读取路径中，任何必需时间无法解析时返回 `None`，让详情 API 按既有契约 404；不得用当前时间、epoch 或其他默认值代替。
- 增加数据库/API 回归：分别破坏 MarketEvent 和 MoveEvent 的必需时间字段，断言详情接口 404，响应和对象中不出现当前时间。
- 只收口本次新增的详情读取函数，不顺手重构 M2 旧路径。

## 3. 阻断 C：settings 会臆测行情 provider 为 mock

### PM 代码证据

`frontend/components/settings.tsx` 在 health/WS 已连接但 provider 状态尚未同步时，用字符串 `mock` 作为 fallback。真实运行可能是 Moomoo，短暂显示 mock 仍属于伪状态。

### 必须修正

- `feed.provider` 未返回时显示“同步中”或“未知”，不得猜测 `mock`、`moomoo` 或任何 provider。
- state 也不得因仅 health/WS connected 而冒充 quote provider connected；等待真实 provider status。
- candidate.2 的 settings 证据同时覆盖：真实 mock 状态已返回、provider 状态未返回/失败时的诚实降级。

## 4. 视觉候选与截图证据

- `design-evidence/v0.3.0-parent/` 与 `v0.4.0-candidate.1/` 完全只读。
- 新建 `design-evidence/v0.4.0-candidate.2/`，状态 `candidate`，parent 写 `v0.4.0-candidate.1 (rejected by PM)`，并说明本轮仅修连接生命周期、时间证据和状态诚实性。
- 重新冻结至少：390×844 的 home、event、watchlist、settings、disconnected/recovered，以及 1440×900 的 home/event；附 DOM 文本、`VERSION.md`、`SHA256SUMS.txt`。
- 截图前把页面水平滚动归零并核对实际截图：品牌、长 headline、按钮、状态徽章和底部导航不得被右缘裁切；若运行时无横向溢出但截图工具产生裁切，修正截图流程，不改旧候选。

## 5. 允许路径

- `frontend/lib/use-market-feed.ts`
- `frontend/components/settings.tsx`
- 若真实复现需要最小布局修正：`frontend/app/globals.css`、直接受影响的现有 Phase 6 组件
- `backend/app/db/database.py`
- 与上述阻断直接对应的 `backend/tests/**`
- `design-evidence/v0.4.0-candidate.2/**`
- `CHANGELOG.md`

禁止：修改 `PROJECT_PROGRESS.md`、`HANDOFF.md`、任何任务/返修包、candidate.1 或 parent 证据、版本号、M2 provider/limiter/catalyst/explanation、SQLite schema、Phase 7、凭证/真实用户数据。

## 6. 完整验收

```powershell
cd C:\Users\suzix\OneDrive\Desktop\投资\market-news-radar\backend
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pip check

cd ..\frontend
npm.cmd ci --ignore-scripts
npm.cmd run lint
npm.cmd run build

cd ..
git diff --check <PM治理提交>..HEAD
git status --short
```

必须再做第 1 节的真实单标签连接稳定性验证、390×844/1440×900 浏览器检查和 candidate.2 哈希复算。完成后提交到当前 review 分支，不 merge/push/tag/release/deploy/force-push。

## 7. 一次性回传

只使用三个标题：

### 变更文件

- 分支、最终 commit SHA、精确文件清单、candidate.2 路径。

### 验证结果

- 后端、pip、frontend lint/build、diff/status；时间损坏 404；单标签稳定态 WS/REST 计数；断连退避/恢复；视觉检查与哈希。

### 待审问题

- 未验证项和残余风险；无则写“无”。
