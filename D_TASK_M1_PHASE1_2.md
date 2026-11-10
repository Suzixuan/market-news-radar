# 同事 D 连续任务包 M1：Phase 1 行情管线 + Phase 2 异动检测

状态：⚪ 待用户转交
项目根目录：`C:\Users\suzix\OneDrive\Desktop\投资\market-news-radar`
派发基线：以 PM 派发消息给出的精确 SHA 为准；必须包含本任务包，不得直接从旧基线 `c236849` 开支
目标分支：`review/m1-quotes-moves`
目标版本：`0.2.0`（只改版本文件与 CHANGELOG，不 tag、不 release）

## 工作方式

这是一个连续里程碑，不是 15 分钟小切片。

- 从派发消息给出的精确基线创建目标分支后，连续完成本包全部开发、测试和自检。
- 可以自行做多个本地检查点提交；不要因完成 Phase 1 子步骤、首次测试通过或一个 commit 就停下来等 PM。
- 只有遇到凭证/权限、产品方向冲突、可能破坏用户数据或确实无法继续的硬阻塞才停；真实 OpenD 不可用不算阻塞，改用本包规定的 mock 路径继续。
- 最终只回传一次完整交付。PM 在整包完成后集中审核。

## 里程碑目标

一次完成：

```text
watchlist → QuoteProvider → normalized quote → WebSocket/UI
                                      ↓
                               MoveDetector
                                      ↓
                         SQLite MoveEvent + UI
```

本包覆盖 Phase 1 与 Phase 2 的开发实现。真实 Moomoo 行情权限属于 PM 最终验收门槛；D 负责可选真实适配器和完全可离线验收的 mock 管线，不接触账号、凭证或用户私有数据。

## PM 冻结的数据契约

### 1. NormalizedQuote

核心业务只消费统一模型，不直接读取 Moomoo DataFrame 字段。至少包含：

```text
symbol                  规范 ticker，例如 NVDA
provider_code           来源代码，例如 US.NVDA
provider                mock | moomoo
last_price              > 0
prev_close              可空；> 0 时才能算当日涨跌
open_price              可空
high_price              可空
low_price               可空
volume                  可空、非负
turnover                可空、非负
source_time_raw          原始 data_date + data_time，可空
source_time_utc          可可靠解析时写 UTC；否则为空
observed_at_utc          系统收到行情的 UTC 时间，必填
market_session           PRE | REGULAR | AFTER | OVERNIGHT | UNKNOWN
```

约束：

- 美股来源时间按 `America/New_York` 解释并用 `zoneinfo` 转 UTC；禁止手工加减小时。
- 排序/窗口计算优先使用可靠的 `source_time_utc`，缺失时使用 `observed_at_utc`。
- 无可靠 session 证据时必须写 `UNKNOWN`，不得仅凭本地墙钟猜节假日或提前收市。
- 缺失字段保留 `null`，不得用 0、当前价或虚构值填充。
- 相同 symbol + event time 的重复 quote 必须幂等；乱序 quote 不得破坏 rolling buffer，可忽略并记录 debug/warning。

### 2. QuoteProvider

提供异步、可替换接口，至少支持：

```python
async connect()
async subscribe(symbols)
async stream_quotes()
async close()
```

实现：

- `MockQuoteProvider`：默认开发/测试 provider，不依赖网络、OpenD 或市场时段；可从固定 fixture/脚本产生可重复 quote。
- `MoomooQuoteProvider`：可选真实适配器；OpenD 默认 `127.0.0.1:11111`，只订阅 watchlist 的 `SubType.QUOTE` push，不轮询每只股票。

使用当前官方 `moomoo-api` Python 包及其实际模块名；若本机安装结果与文档示例的 `moomoo` / `futu` 导入名不同，选择已验证可导入的一种并在 README 明确记录，不做静默双实现。

Moomoo 适配约束：

- SDK 回调线程与 asyncio 之间使用线程安全桥接；队列必须有上限，溢出时记录 warning，不能无限吃内存。
- shutdown 必须关闭所有 `OpenQuoteContext`，避免 SDK 线程阻止进程退出。
- 订阅失败、OpenD 不在线或权限不足时后端仍可启动，provider 状态显示不可用/重连中，不能让 `/api/health` 和页面崩溃。
- 断线后重新创建连接并重新订阅；退避为 1、2、4、8 秒，之后最多 30 秒，可有小幅 jitter。测试必须注入时钟/sleeper，不能真的等待几十秒。
- 不把任何账号、密码、Token 写入代码、配置、日志、fixtures 或 Git。

环境变量至少支持：

```text
MNR_QUOTE_PROVIDER=mock|moomoo       默认 mock
MNR_MOOMOO_HOST=127.0.0.1
MNR_MOOMOO_PORT=11111
```

### 3. WebSocket 与查询 API

- `GET /api/quotes`：返回 watchlist 最新 quote；没有数据的 symbol 明确标记 unavailable，不伪造价格。
- `GET /api/move-events`：按 `detected_at_utc` 倒序，支持合理的 `limit` 上限。
- `WS /ws/quotes`：至少发送以下 envelope：

```json
{"type":"quote","data":{}}
{"type":"move_event","data":{}}
{"type":"provider_status","data":{}}
```

- 慢客户端必须有有界缓冲或丢弃策略；一个客户端断开不能影响行情生产者或其他客户端。
- 现有 FastAPI CORS/health 行为保持兼容；如增加 GET/WS 以外方法，必须只放行实际需要的方法。

### 4. MoveDetector

每个 symbol 保存有界 rolling buffer，按配置计算：

- 1m / 5m / 15m 百分比变化；基准取目标窗口时间点或其之前最近一条。没有足够历史时该窗口为 `null`，不触发。
- 当日变化：`(last_price / prev_close - 1) * 100`；`prev_close` 缺失或非正数时为 `null`。
- Gap：只有可靠 `open_price` 与 `prev_close` 时计算。
- volume spike：只有存在明确、可测试的历史基准时才启用；本包没有可靠基准时返回 unavailable/不触发，禁止伪造均量。
- 正负方向都检测；阈值绝对值来自 `config/detection.yaml`，业务代码不硬编码。
- 同一 symbol + 同一方向在 cooldown 内只生成一个事件。增加配置 `cooldown_minutes: 15`；测试可注入时钟。
- 单个 quote 同时命中多条规则时只持久化一个 MoveEvent，`move_type` 取持续时间最短的 rapid 规则优先，其次 daily、gap；同时保留 `triggered_rules` 便于解释。

MoveEvent 至少包含：

```text
id
symbol
detected_at_utc
price
direction                UP | DOWN
move_type                RAPID | DAILY | GAP
change_1m_pct            可空
change_5m_pct            可空
change_15m_pct           可空
change_day_pct           可空
gap_pct                  可空
triggered_rules          JSON 数组
created_at_utc
```

SQLite 迁移必须幂等；所有持久化时间为 UTC ISO 8601。测试使用临时数据库，不能污染项目 `data/market.db`。

## UI 范围

只做 Phase 1/2 所需的实用桌面页面，不提前做 Phase 6 完整移动端设计：

- watchlist 行情表：symbol、价格、当日变化、session、更新时间、可用状态。
- provider/WebSocket 状态：Mock、Connected、Reconnecting、Unavailable 等必须真实反映后端状态。
- 最近 MoveEvent 列表：方向、触发窗口/规则、变化幅度、时间。
- WebSocket 断开后自动重连并有可见状态；不因空数据或后端暂时不可用而白屏。
- 保留现有 Phase 0 health 状态功能。

## 允许修改

- `backend/app/**`
- `backend/tests/**`
- `backend/requirements*.txt`
- `frontend/app/**`
- `frontend/components/**`
- `frontend/lib/**`
- `frontend/package*.json`
- `frontend/next.config.ts`
- `config/detection.yaml`
- `config/watchlist.yaml`（仅补充本包所需的规范字段，不重写用户自选股）
- `.env.example` 或 `backend/.env.example`（只能放非敏感默认值）
- `.gitignore`
- `README.md`
- `CHANGELOG.md`

不要修改：

- `PROJECT_PROGRESS.md`
- `HANDOFF.md`
- `D_TASK_PHASE0.md`
- `D_REPAIR_PHASE0_1.md`
- `D_TASK_M1_PHASE1_2.md`
- 项目计划书及其方向、Phase 3–7 文件或功能

## 明确禁止

- 不实现 Moomoo Search News、华尔街见闻、催化判断、LLM、完整 Moving Now UI、PWA 或 Push。
- 不抓取 Moomoo App/UI，不绕过行情权限，不提交真实行情数据快照或用户账号信息。
- 不引入 Redis、Celery、Docker、外部数据库或复杂任务队列。
- 不使用未说明的静默兜底；真实 provider 失败必须显式显示 unavailable/reconnecting。
- 不 merge、不 push 到未知远端、不 tag、不 release、不 deploy、不 force-push。

## 必须通过的离线验收

### 后端

```powershell
cd C:\Users\suzix\OneDrive\Desktop\投资\market-news-radar\backend
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pip check
```

至少覆盖：

1. `100 → 103` 恰好 5 分钟生成一次 UP/RAPID MoveEvent，5m 变化约 3%。
2. cooldown 内继续 `103.1` 不重复触发。
3. 正常小波动不触发；`103 → 100` 的 5 分钟反向场景可触发 DOWN。
4. 历史不足、`prev_close` 缺失、乱序/重复 quote、volume baseline 缺失均不产生伪造指标。
5. SQLite schema/migration 幂等，MoveEvent 可读回，时间全部 UTC，临时测试库不污染真实库。
6. provider connect/subscribe 失败后后端健康接口仍为 OK，状态为 unavailable/reconnecting；重连退避由 fake clock 验证。
7. 多 WebSocket 客户端、客户端断开、慢客户端策略有定向测试。

### 前端

```powershell
cd C:\Users\suzix\OneDrive\Desktop\投资\market-news-radar\frontend
npm.cmd run lint
npm.cmd run build
```

### mock 端到端

从干净进程启动 backend（`MNR_QUOTE_PROVIDER=mock`）和 frontend：

- 页面 10 秒内出现至少 3 个 watchlist ticker 的确定性价格变化。
- WebSocket 状态为 Connected/Mock。
- fixture 注入 `100 → 103 in 5m` 后 UI 只出现一次对应 MoveEvent。
- 停止后端，页面进入 Disconnected/Reconnecting 且不白屏；重启后端，页面恢复并继续更新。
- 启停后 `git status --short` 不出现自动生成的 Agent 指令文件或其他意外产物。

### 可选真实 OpenD smoke

只有本机已经存在运行中的 OpenD 且权限可用时才执行；否则写 `SKIPPED: OpenD/quote entitlement unavailable`，不算 D 的交付失败。若执行，只订阅 1–3 个 watchlist symbol，记录是否连接、订阅结果和脱敏后的首条 normalized quote 字段完整性；不得保存账户信息或批量行情。

## 完成定义

- 上述实现、离线测试、lint/build、mock 端到端全部完成。
- 版本统一更新为 `0.2.0`，CHANGELOG 记录 M1；不创建 tag/release。
- 最终工作树干净，所有有意修改已在 `review/m1-quotes-moves` 提交。
- D 不自行宣布 Phase 1/2 已通过 PM 验收；只报告“已提交待审”。

## 固定回传格式

### 变更文件

- 分支：
- 起点 SHA：
- 最终 commit SHA：
- commit 列表：
- 文件清单：

### 验证结果

- pytest / pip check：
- lint / build：
- mock 端到端：
- 真实 OpenD smoke：PASS 或明确 SKIPPED 原因
- `git status --short`：

### 待审问题

- 未解决项、已知限制和 PM 需要核验的真实环境门槛；没有则写“无”。

## 官方实现参考

- Moomoo Subscribe：<https://openapi.moomoo.com/moomoo-api-doc/en/quote/sub.html>
- Real-time Quote Callback：<https://openapi.moomoo.com/moomoo-api-doc/en/quote/update-stock-quote.html>
- Get Real-time Quote：<https://openapi.moomoo.com/moomoo-api-doc/en/quote/get-stock-quote.html>
- Quote Context / close：<https://openapi.moomoo.com/moomoo-api-doc/en/quote/base.html>
