# D TASK — Phase B Coverage Tests + Watchlist Count Wiring

状态：`⚪ 待用户转交`  
PM 基线：`973e4fa`  
分支：继续 `codex/v1-rework-phase-a-audit`  
契约：`NEWS_COVERAGE_CONTRACT.md`（不得改写）

## 目标

PM 已完成 Phase B 的数据口径、API 与公平同步核心框架。你只完成两类机械工作：

1. 把 Phase B TEST A–J 固化为离线表驱动回归，并更新两项仍按旧 batch-call 语义断言的 M8.1 测试。
2. 将 Watchlist 的“新闻 N”从前端 global top-200 本地计数切到 `GET /api/news/coverage`；endpoint 不可用时隐藏 badge。

不要重新设计框架，不要自行修正 PM 生产后端；若测试发现框架缺陷，只在“待审问题”报告复现，留给 PM 修。

## 允许修改

- `backend/tests/test_m8_1_cloud_providers.py`
- `backend/tests/test_m8_1_watchlist_sync.py`
- 新增 `backend/tests/test_phase_b_news_coverage.py`（确有必要时）
- `frontend/lib/api.ts`
- `frontend/lib/use-market-feed.tsx`
- `frontend/components/watchlist-pane.tsx`
- `frontend/package.json`
- `frontend/package-lock.json`

除此之外不得修改。尤其不得修改：

- `backend/app/**`
- `config/**`
- `NEWS_COVERAGE_CONTRACT.md`
- `NEWS_COVERAGE_AUDIT.md`
- `PROJECT_PROGRESS.md`、`HANDOFF.md`
- Workspace/Newsfeed/Details/Catalyst/Incident 组件、CSS、导航、Provider、数据库或脚本

## 冻结接口

`GET /api/news/coverage` 返回：

- `window_hours`
- `as_of_utc`
- `window_start_utc`
- `symbols[symbol].count`
- `symbols[symbol].latest_news_at_utc`
- `symbols[symbol].last_checked_at_utc`
- `symbols[symbol].status = UNQUERIED | CHECKED_ZERO | HAS_NEWS`

前端只用 `count` 展示 badge；response/该 symbol 缺失时隐藏 badge，禁止回退到 `feed.newsItems` 本地计数。

## 必需测试

对应 Phase B 文档 A–J，至少证明：

- NVDA 100、INTC 3、per-symbol limit 20 时两次请求都发生，结果 NVDA<=20、INTC=3。
- `[NVDA,INTC]` 与 `[INTC,NVDA]` 的最终 relation coverage 一致。
- 相同 provider ID 在 provider accumulator 与 persistence 两层都 union 为 `INTC,NVDA`。
- 5 ticker、round size=2，有限轮次内每只都被调度。
- 只有真实成功空查询才是 CHECKED_ZERO；未查询或失败是 UNQUERIED。
- coverage API 按 24h unique ID 计数；25h old 不计入，lifetime/global top-200 不影响。
- mock/cloud 无 OpenD 回归；Alpaca/Finnhub/WallstreetCN 既有测试继续通过。
- 更新旧测试时只改已经被新契约明确替代的调用粒度断言，不能放宽其他断言。

## 前端接线

- 在 `api.ts` 增加严格类型和 `fetchNewsCoverage()`。
- 在 `use-market-feed.tsx` 与现有 REST 并行获取；单独兜底为 `null`，不能拖垮其他数据。
- context 暴露 `newsCoverage`；断连/总 catch 时置 `null`。
- `watchlist-pane.tsx` 删除基于 `feed.newsItems` 的 newsCount 构造；只读 `feed.newsCoverage?.symbols[symbol]?.count`。
- 只有 coverage entry 存在且 `count > 0` 时显示 `新闻 N`；0 或 unavailable 都不显示。
- 前后端版本统一 `0.9.1`。不改任何视觉样式或文案布局。

## 验收命令

```powershell
cd backend
.venv\Scripts\python.exe -m pytest -q `
  tests\test_m8_1_cloud_providers.py `
  tests\test_m8_1_watchlist_sync.py `
  tests\test_phase_b_news_coverage.py `
  tests\test_news_models.py `
  tests\test_m8_1_mode_config.py
.venv\Scripts\python.exe -m pytest -q
.venv\Scripts\python.exe -m pip check

cd ..\frontend
npm.cmd run lint
npx.cmd tsc --noEmit
npm.cmd run build

cd ..
git diff --check
git status --short
```

全部测试必须离线；不得读取、打印或使用真实 `.env` 凭证。production build 的 API base 沿用项目默认即可，真实 smoke 由 PM 保留。

## Git 与回传

- 只提交一个独立 commit，不 merge、不 tag、不 release、不 deploy、不 force-push。
- 不修改 PM 基线提交。
- 回传固定三个标题：

### 变更文件

列出分支、最终 commit SHA、逐文件用途。

### 验证结果

列出上述命令与真实结果；证据不足写未验证。

### 待审问题

列出框架缺陷、失败或风险；无则写“无”。

## 回滚

revert 你的单一提交即可回到 PM 基线 `973e4fa`；不得删除用户数据库、`.env` 或 `.run`。
