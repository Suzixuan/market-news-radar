# 同事 D 返修包：M1 第 1 次窄返修（真实 Moomoo 适配器）

状态：🔵 返修中
项目根目录：`C:\Users\suzix\OneDrive\Desktop\投资\market-news-radar`
原分支：`review/m1-quotes-moves`
审核基线：`cadda4f`
原任务：`D_TASK_M1_PHASE1_2.md`

## PM 集中审核结论

mock 主流程通过：backend `32 passed`、`pip check`、frontend lint/build、12 ticker 行情、单次 LITE MoveEvent、后端停启后的 WebSocket 自动恢复均通过。

M1 暂不验收，阻断集中在真实 `MoomooQuoteProvider`。不要重写 mock、MoveDetector、数据库、API 或 UI；只修复下面已复现的真实适配器边界和版本一致性。

## 复现 1：SDK callback 签名不匹配（Critical）

当前安装：`moomoo-api 10.10.7008`。

```text
inspect.signature(StockQuoteHandlerBase.on_recv_rsp)
=> (self, rsp_pb)

_QuotePushHandler.on_recv_rsp(None)
=> TypeError: missing 1 required positional argument: 'rsp_array'
```

现实现覆写为 `on_recv_rsp(self, rsp_pb, rsp_array)`，并用两个参数调用 `super()`。真实 SDK 只传一个 `rsp_pb`，所以行情 push 会在规范化之前失败。

修正：

- 覆写签名必须是 `on_recv_rsp(self, rsp_pb)`。
- 调用 `super().on_recv_rsp(rsp_pb)`。
- 成功将 rows 安全投递后，仍按 SDK 契约返回 `(ret_code, data)`；错误时返回父类结果，不吞掉返回契约。

## 复现 2：官方 data_date/data_time 没有合并（Important）

官方 callback DataFrame 字段是分开的 `data_date` 与 `data_time`。当前代码只取 `data_time`：

```text
row = code=US.NVDA, data_date=2026-09-09, data_time=10:00:00
observed => source_time_raw='10:00:00', source_time_utc=None
```

修正：

- 优先使用完整 `update_time`（如果存在且可解析）。
- 否则把非空 `data_date` + `data_time` 合成 `YYYY-MM-DD HH:MM:SS`。
- 按 `America/New_York` 用 `zoneinfo` 转 UTC；上例应得到 `2026-09-09T14:00:00+00:00`。
- 无可靠日期时保留 raw、UTC 为 null，不猜日期。

## 复现 3：可选数值的 N/A 会击穿行情流（Important）

```text
volume='N/A', turnover='N/A'
=> ValueError: could not convert string to float: 'N/A'
```

修正：

- volume/turnover 使用安全的非负可空解析器。
- `None`、空串、`N/A`、`--`、NaN、Infinity、不可转换值或负数均映射为 `None`，不得抛异常或伪造成 0。
- `last_price` 仍必须是有限正数；无效时整行跳过并 warning。
- price/prev_close/open/high/low 同样拒绝 NaN/Infinity。

## 复现 4：有界队列溢出在 event loop 中成为未捕获异常（Important）

当前从 SDK 线程调用：

```python
loop.call_soon_threadsafe(queue.put_nowait, row)
```

`QueueFull` 实际发生在 event loop 稍后执行 `put_nowait` 时，外层 `try/except QueueFull` 捕获不到。PM 用满队列复现：

```text
uncaught_loop_errors=1, exception=QueueFull
```

修正：

- `call_soon_threadsafe` 调度一个 loop 内 helper；helper 内执行 `put_nowait` 并捕获 `QueueFull`。
- 本 provider 溢出策略固定为 drop-new + warning；不能清空旧队列、不能无限增长。
- loop 已关闭时安全退出，不产生未捕获异常。

## 复现 5：重连替换 context 时旧连接未关闭（Important）

PM 用 fake `OpenQuoteContext` 连续调用两次 `connect()`：

```text
contexts=2, first_closed_before_replace=False
```

订阅失败或流断开后，pipeline 也直接 backoff，没有先 `provider.close()`；长期运行会累积 SDK context/线程和连接额度。

修正：

- `MoomooQuoteProvider.connect()` 开始时先幂等关闭任何现存 context，并重置本轮 `_closed=False`。
- 新 context 在 `set_handler` 或后续初始化失败时必须立即关闭。
- `QuotePipeline` 在 connect/subscribe/stream 失败或 stream 正常意外结束后，先安全 `await provider.close()`，再 backoff/reconnect。
- 单次 close 失败只记录 warning，不遮蔽原始连接错误；下一轮仍可继续。
- shutdown 后所有 context 均关闭；重复 close 不报错。

## 非阻断但同包收口：版本来源不一致

当前 `frontend/package.json` 为 `0.2.0`，但 `frontend/package-lock.json` 根包及 `packages[""]` 仍是 `0.1.0`；README 的 `/api/health` 示例也仍写 `0.1.0`。

修正：

- 只同步 lockfile 根版本为 `0.2.0`（可用 `npm.cmd install --package-lock-only --ignore-scripts`，不得升级依赖）。
- README health 示例改为 `0.2.0`。
- CHANGELOG 在 `0.2.0` 下追加本次真实适配器修正，不新增版本、不 tag。

## 允许修改

- `backend/app/providers/moomoo.py`
- `backend/app/services/pipeline.py`
- `backend/tests/test_moomoo_provider.py`（新增）
- `backend/tests/test_pipeline_reconnect.py`
- `frontend/package-lock.json`
- `README.md`
- `CHANGELOG.md`

禁止修改其他文件，尤其不要修改 `PROJECT_PROGRESS.md`、`HANDOFF.md`、所有任务包、mock、MoveDetector、数据库/API/UI；不进入 Phase 3–7。

## 必须新增并通过的定向回归

1. handler 只接收一个 `rsp_pb`，调用父类单参数接口并返回父类 `(ret_code, data)` 契约。
2. `data_date + data_time` 正确合并并按纽约时区转 UTC；缺日期不猜。
3. optional 数值的 N/A/NaN/Infinity/负数均为 null；无效 last_price 跳过且不抛出到 pipeline。
4. 满队列 push 后：drop-new、产生 warning、event loop exception handler 收到 0 个未捕获异常。
5. 连续 connect、订阅失败、stream 失败、正常意外结束和 shutdown 路径都关闭旧 context/provider；重复 close 安全。
6. 连续连接失败仍验证 1/2/4/8/30 秒退避；清理逻辑不得破坏现有状态机。

复跑：

```powershell
cd C:\Users\suzix\OneDrive\Desktop\投资\market-news-radar\backend
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pip check

cd ..\frontend
npm.cmd ci --ignore-scripts
npm.cmd run lint
npm.cmd run build
```

mock/UI 未改，完成定向后只需最小 smoke：backend mock 启动、`GET /api/health`、`GET /api/quotes`、WebSocket 可连接；不重复制作完整视觉证据。

## 提交与回传

- 保持原分支 `review/m1-quotes-moves`，从 `cadda4f` 继续提交一次窄返修。
- 不 merge、push、tag、release、deploy 或 force-push。
- 工作树最终干净。

### 变更文件

- 分支：
- commit SHA：
- 文件清单：

### 验证结果

- callback/timestamp/numeric/queue/context 定向测试：
- 完整 pytest / pip check：
- npm ci / lint / build：
- 最小 mock smoke：
- `git status --short`：

### 待审问题

- 未解决项与风险；无则写“无”。
