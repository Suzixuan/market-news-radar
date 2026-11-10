# D 返修包：M3 / Phase 6 第 2 次极窄返修

## 0. 基线与结论

- 仓库：`C:\Users\suzix\OneDrive\Desktop\投资\market-news-radar`
- 分支：`review/m3-moving-now-ui`
- D 第 1 次返修提交：`afda7d4c72e392bee6c61aaa07eff49a2dac2fd8`
- PM 治理提交：以派发消息中的完整 SHA 为准。
- 版本保持 `0.4.0`；`v0.4.0-candidate.2` 已冻结并被 PM 判定为 rejected，禁止覆盖、修改或删除。
- 本轮只修视觉冻结证据和一条遗漏的 API 回归；不得重做已经通过的连接生命周期、时间读取实现、provider 状态或页面设计。

PM 已独立确认第 1 次返修的代码主线通过：backend `123 passed`、`pip check`、frontend `npm ci/lint/build`、candidate.2 的 22 个哈希、路由遍历、单标签连接稳定、递增重连与恢复均通过。返修范围必须保持极窄。

## 1. 阻断：candidate.2 的“390×844”截图仍被右缘裁切

### PM 目视证据

- `home-390.png`：连接时间与“查看原因”按钮被右缘切掉。
- `settings-390.png` / provider 降级图：状态徽章和说明文字被右缘切掉。
- `watchlist-390.png`：右侧价格/状态被切掉。
- `event-390.png`：长标题、时间线内容与底部导航被切掉。

这正是 `D_REPAIR_M3_1.md` 要求必须消失的冻结验收问题，因此 candidate.2 不能通过。

### 已定位的证据缺口

`smoke-evidence/m3r1-overflow.mjs` 只写了 `const out = { viewport: 390 }`，没有调用 CDP `Emulation.setDeviceMetricsOverride` 或其他真实 viewport API。Windows Edge 使用 `--window-size=390,844` 时内容区可能受窗口最小宽度限制；此前 DOM 已出现 `clientWidth=492`。把 JSON 标签写成 390 不等于页面布局视口真是 390，截图仍可能把 492 CSS px 的布局裁成 390 像素。

### 必须修正

1. 保留 candidate.2 原样，新建 `design-evidence/v0.4.0-candidate.3/`，状态 `candidate`，parent 写 `v0.4.0-candidate.2 (rejected by PM)`。
2. 截图前用真实浏览器能力设置布局视口，例如 CDP `Emulation.setDeviceMetricsOverride`（`width=390,height=844,deviceScaleFactor=1,mobile=false`）或 Playwright `page.setViewportSize({width:390,height:844})`；不得只用 `--window-size` 或在结果 JSON 中手写 viewport。
3. 每个 390 证据都必须记录并断言：
   - `window.innerWidth === 390`；
   - `document.documentElement.clientWidth === 390`；
   - `document.documentElement.scrollWidth <= 390`；
   - `window.scrollX === 0`；
   - PNG 像素尺寸恰为 `390×844`；
   - 品牌、长 headline、时间、按钮、状态徽章、说明文字与三项底部导航的可见边界均在 `0..390` 内。
4. 重新冻结至少：390×844 的 home、event、watchlist、settings、provider 未同步/失败、disconnected、recovered；1440×900 的 home/event。逐张目视检查，不能只保存 DOM。
5. 若真实 390 布局本身无溢出，只修截图工具/流程，不改运行 CSS；只有真实边界断言失败时才允许做最小 CSS 修正。

## 2. 补齐 MoveEvent 损坏时间的 API 级回归

当前测试把 MarketEvent 与 MoveEvent 的时间同时破坏，详情 API 会先因 MarketEvent 无效而 404，没有走到“MarketEvent 有效、关联 MoveEvent 时间损坏”的 API 分支。

- 新增独立用例：MarketEvent 的必需时间有效，关联 MoveEvent 的 `detected_at_utc` 或 `created_at_utc` 损坏，`GET /api/market-events/{id}` 返回 404。
- 不修改已通过的数据库实现；不得用当前时间、epoch 或默认值兜底。

## 3. 允许路径

- `backend/tests/test_news_service_api.py`
- 截图/度量辅助脚本：`smoke-evidence/m3r2-*`
- `design-evidence/v0.4.0-candidate.3/**`
- 只有真实 390 边界失败时：`frontend/app/globals.css` 或直接受影响的现有 Phase 6 组件
- `CHANGELOG.md`

禁止修改：`frontend/lib/use-market-feed.ts`、`backend/app/db/database.py`、`frontend/components/settings.tsx`、`PROJECT_PROGRESS.md`、`HANDOFF.md`、任务/返修包、parent/candidate.1/candidate.2、版本号、M2 代码、schema、Phase 7、凭证或真实用户数据。

## 4. 验收与回传

```powershell
cd C:\Users\suzix\OneDrive\Desktop\投资\market-news-radar\backend
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pip check

cd ..\frontend
# 仅当前端运行代码发生变化时重跑；否则引用 PM 已验证的 afda7d4 build 证据
npm.cmd ci --ignore-scripts
npm.cmd run lint
npm.cmd run build

cd ..
git diff --check <PM治理提交>..HEAD
git status --short
```

必须另附真实 viewport/PNG 尺寸/元素边界 JSON、candidate.3 `VERSION.md` 与 `SHA256SUMS.txt`。完成后提交到当前 review 分支，不 merge/push/tag/release/deploy/force-push。

最终只按三个标题一次性回传：`变更文件`、`验证结果`、`待审问题`，含最终 commit SHA。
