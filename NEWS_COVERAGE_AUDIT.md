# NEWS COVERAGE AUDIT — Phase A

日期：2026-09-13  
状态：**完成；只读审计，未执行 Phase B/C/D**  
分支：`codex/v1-rework-phase-a-audit`

## 结论

`NVDA 多 / INTC 0` 不是 Provider 的真实分布。2026-09-13 使用本机已保存凭证、统一最近 24 小时窗口直接查询时：

- Finnhub 单独查询 NVDA：106 条；单独查询 INTC：3 条。
- 按当前同步器首轮真实参数查询 `NVDA,INTC`（全批 `max_items=80`）：只发出 1 个请求、返回 80 条 NVDA，INTC 为 0。
- 当前验收数据库中 INTC lifetime/24h/UI-loaded 三个口径均为 0，证明这 3 条真实 INTC 新闻没有进入产品链。

主根因确定为 **`GLOBAL_QUERY_STARVATION`**；另有 query-order-dependent symbol relation 丢失和 UI count 口径错误。分页和模糊去重不是本次 INTC=0 的主根因。

## 审计范围与方法

- 自选股：NVDA、INTC、AVGO、AMD、MU、LITE、COHR、AAOI、GLW、CRWV、NBIS、VRT。
- 统一窗口：最近 24 小时；Finnhub 接口只接收日期边界，审计脚本在映射后再按精确 24 小时过滤。
- 对照组：全 Watchlist、NVDA、INTC、`NVDA/INTC/AVGO/AMD/MU`、`LITE/COHR/AAOI/GLW`。
- 保存字段：provider、query symbols、请求时间、请求/分页数、返回数、symbols、headline、published_at；不保存 Secret、Token 或请求头。
- 本机脱敏证据（ignored，不入 Git）：
  - `.run/phase-a-audit/provider-results.json`，SHA256 `835523374DE6DD4A67DAACD8C8F174D6D071292BCDA285E260E7CB2271ACDBFD`
  - `.run/phase-a-audit/service-db-results.json`，SHA256 `27FF9E1371D877E63122869531CC4700808773FF9DEA2ED07F37BEB3FFE0D204`

## 真实 Provider 对照

### Alpaca News

| Query | HTTP 页数 | 24h 返回 | Dedup 前→后 | 关键 ticker 计数 |
|---|---:|---:|---:|---|
| 全 Watchlist | 1 | 5 | 5→5 | NVDA 3、AMD 1、MU 2；一条新闻可关联多个 symbol |
| NVDA | 1 | 3 | 3→3 | NVDA 3 |
| INTC | 1 | 0 | 0→0 | INTC 0 |
| 半导体小批 | 1 | 5 | 5→5 | NVDA 3、AMD 1、MU 2 |
| 光模块小批 | 1 | 0 | 0→0 | 0 |

本次 24h 真实响应只有一页，没有触发 cursor。实现支持 `next_page_token` 且受 `alpaca_max_pages=2` 上界约束；现有分页测试通过。当前现场没有 Alpaca 漏页证据。

风险：正常同步只回看 `alpaca_lookback_minutes=360`（加 10 分钟 overlap），不是返修目标要求的 24h coverage；并且 12 只股票共享全局 100 条上限。当前低量样本未触发，但高新闻量时仍可能出现热门 ticker 占满全局窗口。

### Finnhub Company News

| Query | HTTP 请求数 | 24h 返回 | Dedup 前→后 | 关键 ticker 计数 |
|---|---:|---:|---:|---|
| 全 Watchlist | 12 | 117 | 117→117 | NVDA 106、INTC 1、AVGO 5、AMD 1、MU 2、NBIS 2 |
| NVDA | 1 | 106 | 106→106 | NVDA 106 |
| INTC | 1 | 3 | 3→3 | INTC 3 |
| 半导体小批 | 5 | 115 | 115→115 | NVDA 106、INTC 1、AVGO 5、AMD 1、MU 2 |
| 光模块小批 | 4 | 0 | 0→0 | 0 |

Finnhub Company News 在当前适配器中是逐 symbol 请求，没有 cursor 分页；问题发生在本地循环的全批次 `max_items`，不是“只拿第一页”。

## Root Cause 1 — GLOBAL_QUERY_STARVATION

当前 `WatchlistNewsSyncService` 每轮将 Finnhub symbol 旋转成 2 只一组（`finnhub_symbols_per_round=2`）。首组固定为 `NVDA, INTC`。补充源把整组上限设为 `max(20, search_limit*4)=80`，随后 `FinnhubNewsProvider.fetch_symbols()` 按顺序查询 symbol，并在**全组累计**达到 80 条时立即返回。

真实复现：

| 输入 | max_items | 实际 HTTP 请求 | 返回 | 关联 NVDA | 关联 INTC |
|---|---:|---:|---:|---:|---:|
| `NVDA,INTC` | 80 | 1 | 80 | 80 | 0 |

NVDA 第一请求已超过 80 条，代码在进入 INTC 循环前返回。rotation 每次加 2，绕回时仍是 `NVDA,INTC` 且 NVDA 永远在前，因此 INTC 在正常轮询中可长期饥饿。这与数据库 INTC=0 完全一致。

对应代码边界：

- `backend/app/services/watchlist_sync.py`：`_rotated_symbols()` 固定顺序分组；`_fetch()` 给 supplement 传全批次 80 上限。
- `backend/app/providers/finnhub_news.py`：逐 symbol 循环内部以 `len(items) >= max_items` 提前返回。

## Root Cause 2 — Symbol relation 受查询顺序影响

INTC 单查的 3 条均保留 `related_symbols=["INTC"]`。全 Watchlist 查询时，其中两条相同 provider ID 的 Intel 标题先在 NVDA 请求中出现并被标记为 `NVDA`；之后 INTC 请求返回相同 ID 时，provider 级全局 `seen` 直接跳过，没有合并 `related_symbols`。

数据库层又会对已存在 ID/canonical URL 直接 skip；`upsert_news_items()` 虽能更新字段，但该路径没有收到合并后的对象。因此最终 relation 取决于“哪个 symbol 先查到”，会把真实 INTC 新闻只记到 NVDA。

这不是 ticker 大小写或 `NASDAQ:INTC`/`US.INTC` 规范化失败：`_as_str_list()` 与 `_normalize_symbols()` 都会 trim、uppercase，并支持逗号拆分。缺口在**相同新闻身份的 symbol 集合没有做 union**。

## Dedup 检查

- NVDA 106→106、INTC 3→3、全 Watchlist 117→117；本次真实样本没有被 `NewsDeduper` 的模糊相似度误杀。
- 3 条 INTC 新闻 ID、标题、发布时间均不同，单查全部保留。
- `provider seen` 和 `_persist` 的“相同 ID 直接跳过”造成 relation 丢失，应归入 identity merge 缺口，不是模糊 dedup 误判。
- 当前跨 Provider 不同 URL 的同文仍无法绝对去重，这是既有非阻断限制，与 INTC=0 无因果证据。

## 数据库与 UI Count 检查

审计数据库 `.run/pm-real-m8-1-smoke.db`：339 条 lifetime，最近 24h 25 条。按 `related_symbols` 统计：

| 口径 | NVDA | INTC | AVGO | AMD | MU | LITE | COHR | GLW | CRWV | NBIS | VRT |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| DB lifetime | 108 | 0 | 71 | 22 | 68 | 4 | 9 | 15 | 24 | 10 | 9 |
| DB 最近 24h | 23 | 0 | 0 | 2 | 1 | 0 | 0 | 0 | 0 | 0 | 0 |
| 前端全局 top 200 已加载切片 | 108 | 0 | 26 | 20 | 21 | 2 | 5 | 7 | 9 | 2 | 2 |

前端 `use-market-feed.tsx` 固定调用 `fetchNews(200, {})`，没有 `since` 或 `watchlist=true`。`watchlist-pane.tsx` 再对这 200 条已加载对象计数。因此“新闻 N”实际含义是：

> 全数据库按发布时间倒序的前 200 条中，当前前端能证明关联该 ticker 的数量。

它既不是 lifetime，也不是最近 24h；随着其他 ticker 新闻量变化，同一 ticker 的数字会无新闻变更而被挤出。该口径不能用于 coverage 判断。

## 分项结论

1. **NVDA 为什么多**：Finnhub 24h 真实供给确实高（106 条），且它位于轮转首位，先吃满 80 条全批上限；数据库与 UI 又使用全局倒序切片，进一步放大其占比。
2. **INTC 为什么为 0**：Finnhub 实际有 3 条；正常 `NVDA,INTC` 轮转在 NVDA 达到 80 后提前返回，INTC 请求未发出。少数跨 ticker 同文即使后续查询，也可能因相同 ID 先见于 NVDA 而丢失 INTC relation。
3. **Provider 原始结果**：见上表及 ignored 完整证据文件。
4. **Pagination**：Alpaca 当前样本一页，cursor 实现与测试正常；Finnhub 本路径无 cursor，问题是本地全批上限提前返回。
5. **Dedup**：真实 INTC 3→3，未发现模糊误杀；发现相同 ID relation 不合并。
6. **Symbol mapping**：基础 normalization 正常；相同新闻跨查询 symbol union 缺失。
7. **Frontend count**：错误地统计 global top-200 loaded slice，未定义为 24h unique count。
8. **Starvation**：已由真实请求和代码路径双重确认，标记 `GLOBAL_QUERY_STARVATION`。

## Phase B 推荐最小方案（仅提案，未实施）

1. 保留现有 Provider、数据库 schema 和轮转框架；将 Finnhub 预算从“全批共享 80”改为“每个已选 ticker 都会发出请求、每 ticker 有配置化上限”，再合并结果。
2. 调度优先级改为 oldest-checked/zero-coverage 优先，Active Incident 只做现有 cooldown/limiter 内的 boost；不能永久固定 NVDA 在 INTC 前。
3. 同一 provider ID/canonical URL 再出现时 union `related_symbols`，不能因先见顺序丢关系；历史数据不删除，修复后做增量 backfill。
4. coverage window 统一为配置化 24h；Alpaca global sync 保留作快速通道，但增加 per-ticker/small-batch coverage guarantee，不能只提高全局 limit。
5. Watchlist count 由后端按 24h unique NewsItem 分组计算，或提供一个轻量聚合结果；前端不得用 global top-200 slice 推算 coverage。Phase B 开始前由 PM 冻结精确 API/服务契约。
6. 新增回归：`NVDA=100/INTC=3` 时 INTC 请求必达、3 条入库；相同 ID 从 NVDA/INTC 返回时 symbols union；UI count 与 24h grouped count 一致；无 OpenD cloud 路径保持可用。

不建议新增表。`last_checked_at` 可先保持 service 内状态；`items_in_window/latest_news_at` 从现有 `news_items` 计算。若实现证明确需持久化，再单独提交 `DB_MIGRATION_PROPOSAL.md`，不得直接 migration。

## 本阶段未修改

- 未修改 Provider、同步服务、NewsDeduper、数据库、API、Workspace UI、Catalyst/Incident 语义。
- 未新增 Provider、AI、Push、图表、交易、后台中间件或数据库 migration。
- 未删除历史 NewsItem，未运行 backfill。

## Tests

```powershell
cd backend
.venv\Scripts\python.exe -m pytest -q `
  tests\test_m8_1_cloud_providers.py `
  tests\test_m8_1_watchlist_sync.py `
  tests\test_news_models.py `
  tests\test_m8_1_mode_config.py
```

结果：`77 passed, 2 warnings`。两条为既有 Starlette/httpx 与 anyio 弃用 warning。

## 下一阶段门禁

按返修计划，Phase A 到此停止。只有用户确认后才进入 Phase B；Phase C/D 仍锁定。Phase B 中 PM 先冻结 coverage、fairness、identity merge 与 UI count 契约，再决定把表驱动回归、重复 adapter/组件工作切给 D。

## Phase B Implementation Result（2026-09-13）

### ROOT CAUSE FIXED

- Finnhub 从全批共享上限改为每个已选 ticker 独立请求和独立 `max_items`，不再由 NVDA 提前耗尽 INTC 预算。
- 公平调度记录每股最近成功检查时间；失败尝试另行记录用于轮转，不把失败伪装成 `CHECKED_ZERO`，单股失败保留其他成功结果。
- 相同 provider ID 或 canonical URL 再出现时 union `related_symbols`，不再受查询顺序或时间窗口截断影响。
- Watchlist `新闻 N` 只读取后端 24h coverage；接口不可用、symbol 缺失或 count=0 时隐藏，不回退到 global top-200 loaded slice。

### CONTRACT

- 冻结契约：`NEWS_COVERAGE_CONTRACT.md`；窗口固定为配置化 24 小时，状态为 `HAS_NEWS / CHECKED_ZERO / UNQUERIED`。
- 实现提交：PM 核心框架 `973e4fa`，D 测试/UI 接线 `85af402`，PM 边界修正 `d5a618c`。
- 未新增 Provider、数据库表或 migration；未修改 MoveDetector、Incident、Catalyst、Ranking 或 Workspace 信息架构。

### REAL DATA RESULT

- 本机 ignored 凭证下，Finnhub 对 `NVDA/INTC/AVGO/AMD/MU` 实际发出 5 个独立 HTTP 请求，返回 42 个 unique items；每股结果为 `20/5/10/6/8`。
- 真实运行数据库 `/api/news/coverage` 的 24h count 为 `NVDA=115, INTC=5, AVGO=10, AMD=7, MU=11`；12/12 Finnhub 行情可用。
- 真实 cloud provider 为 Alpaca News、Finnhub News/Quote、WallstreetCN；不使用 OpenD，也不回退 Mock。

### TESTS

- backend：`285 passed, 2 warnings`；`pip check` 无冲突。
- frontend：`npm ci --ignore-scripts`（344 packages、0 vulnerabilities）、lint、TypeScript、production build、项目 `build-web.ps1 -BackendPort 8010` 均通过。
- 浏览器：`/news` 显示 24h badge、中文标题/英文原题和单一详情栏；1440x900 无横向溢出。

### NOT CHANGED

- 未删除历史新闻；未修改冻结的 Catalyst/Incident/MoveDetector/Ranking 语义。
- 未 merge、tag、release 或 deploy；凭证仍只在 ignored `backend/.env`。

### KNOWN LIMITATIONS

- `last_checked_at_utc` 是进程内公平调度证据，重启后不会持久化；数据库已有新闻仍可形成 `HAS_NEWS`，未重新成功查询前 last_checked 保持 null。
- 周末验收只能证明上一交易日来源时间与 stale/受限状态诚实，尚未验证盘中实时刷新。

### NEXT PHASE

Phase B 代码与真实产品链通过 PM 验收。视觉候选 `design-evidence/v0.9.1-candidate.1/` 保持 candidate，等待用户视觉确认；确认后才进入 Phase C，Phase D 继续锁定。
