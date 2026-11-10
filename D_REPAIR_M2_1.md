# 同事 D 返修包：M2 第 1 次窄返修

交付基线：`44893b5bdaa1c14cc41b631c131fb62b0795d4f8`
目标分支：`review/m2-news-catalyst`
目标版本：保持 `0.3.0`

## 结论

M2 暂不通过。PM 独立复跑的 91 项后端测试、`pip check`、前端 `npm ci/lint/build` 均通过，但补充的对抗验收复现了会影响真实运行或证据可信度的问题。只修下列 M2 原范围缺口；不要重做已通过的 mock、SQLite v3、API/WS 或前端。

## 必修 1：provider 启动失败必须降级，不能拖垮应用

当前 `InvestigationService.start()` 直接等待 search/flash provider 的 `connect()`。任一 provider 在启动阶段抛 `NewsProviderError`，FastAPI lifespan 直接失败，`/api/health` 无法访问。这与“provider 失败隔离、全部失败仍返回 UNKNOWN、health 不崩”冲突。

PM 复现：注入 `connect()` 恒抛 `NewsProviderError("connect boom")` 的 search provider，进入 `TestClient(create_app(...))` 直接得到 `NewsProviderError connect boom`，没有 HTTP health 响应。

修复要求：

- search 与 flash 的启动分别隔离；一个失败不能阻止另一个启动，也不能阻止 worker、行情 pipeline 和 `/api/health` 启动。
- 保存真实启动错误并体现在后续 `provider_statuses`；禁止把未连接 provider 写成 `ok`。
- 复用既有 MarketEvent 时，`base_provider_statuses()` 也不能伪报启动失败的 provider 为 `ok`。
- 部分启动成功后另一 provider 失败，shutdown 仍必须幂等关闭所有已创建资源；不得遗留 HTTP client、Moomoo context 或 task。
- 不新增自动无限重连或新产品行为；只完成本阶段降级语义。

## 必修 2：修复子串误判，守住“无证据不编因果”

当前 `RelationResolver.kind()` 对 ticker/company alias 使用普通子串匹配。目标 `LITE` 会命中英文单词 `satellite`，再遇到 `contract` 等公司事件词就可能生成错误的 `DIRECT`。英语事件/宏观/交易关键词也使用裸子串，例如 `fed` 可命中 `FedEx`、`option` 可命中 `adoption`、`oil` 可命中其他长词。

PM 复现：标题 `Satellite operator wins major contract`、无 `related_symbols`，对目标 `LITE` 的 `resolver.kind(...)` 返回 `SELF`。

修复要求：

- ASCII ticker 与英文关键词使用 token/词边界或等价的确定性完整匹配；不得用裸子串。
- 公司全名和多词 alias 可做大小写不敏感的完整短语匹配，但仍需词边界；中文关键词可保留合理的子串匹配。
- 关系优先级保持冻结语义：`SELF` 后先识别明确 peer/sector，再识别 MACRO/TRADING；含宏观词的明确 peer 新闻不能被提前吞成 MACRO。
- 增加负例：`LITE` 不匹配 `satellite`；`fed` 不匹配 `FedEx`；`option` 不匹配 `adoption`；`oil` 不匹配长词；这些负例不得生成 DIRECT/MACRO/TRADING。
- 保留正例：独立 ticker、公司名、`Federal Reserve`、`options`、`oil` 仍按冻结规则命中。

## 必修 3：修复全局 limiter 严格边界

当前 `_prune()` 在 `now - first >= 30` 时删除时间戳，因此外部调用恰在 `30.000s` 可立即取得第 11 个额度。官方/任务包要求第 1 次与第 11 次间隔严格 `> 30s`。

PM 复现：fake clock 下先在 `t=0` 获取 10 次，再把时钟设为 `t=30.0`；第 11 次不等待，打印 `STRICT_BOUNDARY_ALLOWED_AT 30.0`。

修复要求：

- 恰好窗口边界仍不得 prune/放行；第 11 次必须通过 sleeper 前进到 `>30s` 才成功。
- 并发 acquire 不得超发；取消一个等待 acquire 的任务不得占额度或死锁。
- 增加 `t=30.0` 对抗测试，不能只测试从 `t=0` 直接调用第 11 次的既有路径。

## 必修 4：single-flight 的等待者取消不能击穿共享请求

当前 `SearchGateway.search()` 虽使用 `asyncio.shield()`，但捕获等待者取消后又执行 `task.cancel()`。同 query 的一个等待者取消会取消真实共享请求，其他等待者也收到 `CancelledError`，已取得的 limiter 额度却没有结果/缓存。

PM 复现：两个任务同时 `gateway.search("LITE")`；取消第一个等待者后，第二个等待者也打印 `SECOND_WAITER_CANCELLED`，真实调用次数为 1。

修复要求：

- 取消某个等待者只取消该等待，不得取消共享请求；其余等待者正常得到同一结果，成功结果写入缓存。
- `_inflight` 清理必须只删除对应的同一个 task，不能误删后来同 key 的新 task。
- 增加两个等待者、取消其中一个、释放 provider 后另一个成功且缓存命中的确定性测试。

## 必修 5：收紧 WallstreetCN 固定公开页边界

任务包只允许 `https://wallstreetcn.com/live`。当前校验只限制 HTTPS + 两个 host，仍允许同域其他路径；注入 fetcher 的最终 URL 只检查 host，不检查 HTTPS；3xx 也未明确拒绝。

修复要求：

- 配置入口只接受冻结的公开 live URL（可做等价规范化，但不得扩展到同域其他路径、端口、凭证、query/fragment）。
- 最终响应 URL 同样校验 HTTPS 与固定 live 页；所有 3xx 明确作为 unavailable，不跟随、不解析响应体。
- 增加同域其他路径、HTTP 最终 URL、3xx、跨域 URL 的拒绝测试；保留现有大小/timeout/429/5xx 测试。

## 一并修正：空 normalized_title 不得全量坍缩

`NewsDeduper._exact_key()` 对空 `normalized_title` 返回同一个 `title:` key，多个无 URL/provider_id 且归一化为空的不同标题会被精确合并。返回无精确 key 并让这些项目保持独立；增加两个不同短标题不合并的测试。此项与本轮证据去重正确性直接相关，不扩大范围。

## 允许修改

- `backend/app/services/news_investigator.py`
- `backend/app/services/news_limiter.py`
- `backend/app/services/catalyst.py`
- `backend/app/services/market_keywords.py`
- `backend/app/services/news_deduper.py`
- `backend/app/providers/wallstreetcn.py`
- 与上述修复直接相关的 `backend/tests/test_news_*.py` 或一个新的 M2 返修测试文件
- `CHANGELOG.md`（仅在现有 `0.3.0` 下追加本轮修复记录）

如确需修改 `backend/app/main.py` 才能完成启动降级，可修改最小接线；不要改 API 契约、数据库 schema、前端或版本号。

## 禁止事项

- 不修改 `PROJECT_PROGRESS.md`、`HANDOFF.md`、任务包、计划书或全局指令。
- 不进入 Phase 6–7，不改 UI，不新增 AI/凭证/登录态/隐藏接口/文章正文抓取。
- 不重构已经通过的行情、MoveDetector、SQLite v3、REST/WS 数据契约。
- 不访问真实 OpenD 或付费/登录资源；本轮全部用 fake/mock/fixture。
- 不 merge、push、tag、release、deploy 或 force-push。

## 验收证据

1. 启动降级：search connect 失败、flash connect 失败、两者都失败三种场景下应用均能启动，`GET /api/health` 为 200；调查返回 200 + `UNKNOWN` + 精确 unavailable statuses；shutdown 无悬挂 task/资源。
2. 分类负例与正例全部通过；`Satellite operator wins major contract` 对 LITE 不是 SELF/DIRECT。
3. limiter 在 `t=30.0` 不放行，推进到严格大于 30 秒后放行；并发/取消不超发、不吞额度。
4. single-flight 两等待者取消一个后，另一个正常得到结果；真实 provider 只调用一次，随后缓存命中不耗新额度。
5. WallstreetCN 固定 URL、最终 scheme/path、3xx/跨域/大小/timeout 防御全覆盖。
6. 空 normalized title 的不同项目不误合并。
7. 完整后端 `python -m pytest -q`、`pip check`；前端 `npm.cmd ci --ignore-scripts`、lint、build；最小 mock health/investigate/market_event smoke；`git diff --check`；`git status --short` 为空。

## 固定回传格式

只在全部完成后一次性回传：

### 变更文件

- 分支、PM 治理基线、最终 commit SHA
- 精确文件清单与每个文件的修复点

### 验证结果

- 按上述 1–7 逐项给命令与结果
- 真实 Moomoo/WallstreetCN 网络 smoke 本轮不要求重跑，不得用 mock 冒充

### 待审问题

- 只列真实未解决项；不要自行宣布通过 PM 验收
