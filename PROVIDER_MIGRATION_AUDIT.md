# PROVIDER_MIGRATION_AUDIT — M8.1 无 OpenD 数据源迁移（只读审计）

- 目标分支：`review/m8-1-no-opend-provider-migration`；派发基线 `040a284`；目标版本 `0.8.0`。
- 审计方式：只读检查 `backend/app/**`、`config/*.yaml`、`backend/.env.example`、`scripts/*.ps1`、`backend/tests/**`、`frontend/lib|components`，并运行现有测试与最小实测命令取证。
- 本文件只记录现状与证据；实现前必须先完成本文件与 `PROVIDER_DATA_CONTRACT.md`、`NO_OPEND_MIGRATION_PLAN.md`、`API_LIMITATIONS.md`。

## 0. 一句话结论

**OpenD 不是启动硬依赖（`mock` 模式可完全离线运行），但它是当前唯一能提供真实行情/新闻的数据路径**；
而且新闻只在 MoveEvent 命中后才被摄取，所以“不启动 OpenD”时产品既没有真实行情，也没有任何新闻摄取通道。
M8.1 需要的不是“删掉 Moomoo”，而是**新增一条不依赖 OpenD 的真实数据路径 + 独立于 MoveEvent 的自选股新闻同步**。

## 1. 当前 OpenD 硬依赖位置（文件/行号级证据）

| 位置 | 事实 | 性质 |
|---|---|---|
| `backend/app/core/config.py:50` | `quote_provider: str = "mock"`（默认离线） | 默认安全，但真实路径只能选 `moomoo` |
| `backend/app/core/config.py:64-66` | `news_provider: str = "mock"`、`flash_news_provider: str = "mock"` | 同上 |
| `backend/app/core/config.py:56-57` | `moomoo_host/moomoo_port = 127.0.0.1:11111` | Moomoo 连接参数 |
| `backend/app/providers/factory.py:18-19` | `quote_provider="moomoo"` → `MoomooQuoteProvider(host, port)` | 唯一真实 quote 实现 |
| `backend/app/providers/news_factory.py:18-19` | `news_provider="moomoo"` → `MoomooNewsProvider(host, port)` | 唯一真实 search-news 实现 |
| `backend/app/providers/moomoo.py` / `moomoo_news.py` | 懒加载 `moomoo` SDK，`OpenQuoteContext(host, port)` | SDK 缺失时抛错→降级，不崩溃 |
| `backend/app/services/news_investigator.py:136-164` | search/flash `connect()` 有 20s 上界，超时/失败只降级 | 不阻塞启动 |
| `backend/app/services/pipeline.py:110-152` | quote 连接失败 → `unavailable/reconnecting` + 1/2/4/8…30s 退避 | 不阻塞启动、不换 mock |
| `scripts/web-common.ps1:66-91` | `Get-ModeProviderEnvironment` 只支持 `mock|moomoo` | cloud 模式不存在 |
| `scripts/start-web.ps1:100-108` | `-Mode moomoo` 先 `Test-OpenDReachable`，不可达则**拒绝启动** | 明确安全失败，无静默回退 |
| `scripts/doctor-web.ps1:161-166` | 始终对 `127.0.0.1:11111` 做 TCP 探测；不可达记 `WARN` | 与模式无关的告警 |
| `backend/requirements-moomoo.txt` | `moomoo-api` 为可选依赖 | 未安装时 Mock 模式不受影响 |

**Moomoo Search News 的真实限制（既有证据，`HANDOFF.md`）**：官方返回 `publish_time` 只有 `M/D` 精度；
`backend/app/models/news.py:210-213` 拒绝猜年份/时刻并丢弃该行；`moomoo_news.py:105-112` 在“原始非空但全部被丢弃”时
显式 `degraded/insufficient_publish_time_precision`。因此**即使 OpenD 可用，真实新闻主链目前仍为 0 条**。

## 2. 当前新闻为什么只在 MoveEvent 之后被摄取（根因）

调用链（逐环可核对）：

1. `services/pipeline.py:187-215` `_ingest(quote)` → `MoveDetector.on_quote` 命中才 `insert_move_event`；
2. `services/pipeline.py:210-215` `move_event_sink(event)`；
3. `app/main.py:131-137` `_on_move_event` → `incident_service.ingest_move_event` + `news_service.enqueue(move_event)`；
4. `services/news_investigator.py:191-209` `enqueue` → 有界优先队列；
5. `services/news_investigator.py:229-242` worker → `_investigate`（`295-412`）；
6. `services/news_investigator.py:390-391` 唯一的生产 `upsert_news_items(self.db_path, kept)`。

证据：`grep -rn "upsert_news_items" backend/app` 只有 `db/database.py`（定义）、`news_investigator.py:391`（唯一调用）；
`enqueue` 的生产调用点只有 `app/main.py:137`。**没有任何定时器/周期任务**调用搜索或写入 NewsItem。

后果（PM 已现场复现，`HANDOFF.md`）：
- 静市/盘后或 mock 默认场景不产生 MoveEvent → 新闻链完全不动 → `/api/news?symbol=NVDA` 返回 0；
- 即使有 NewsItem，`/api/news` 的读取路径此前也没有被前端使用（M8 已修，`/api/news` 现为 Newsfeed 主源）。

## 3. 可复用资产（不重复建模）

| 资产 | 位置 | 复用方式 |
|---|---|---|
| `NewsItem`（id/provider/provider_id/source/title/normalized_title/url/published_at_utc/source_time_raw/related_symbols/category/raw_text/fetched_at_utc） | `models/news.py:42-101` | 直接复用，不新增重复字段；标题/时间必需，`published_at_utc` 无可靠值即丢弃 |
| `stable_news_id(provider, provider_id→canonical url→sha256(title,published))` | `models/news.py:141-159` | Alpaca 用官方 `id`、Finnhub 用官方 `id`；无 id 时走既有 URL/标题键 |
| `canonical_url()` | `models/news.py:114-131` | 跨 Provider 去重键（去 fragment 与 utm 等跟踪参数） |
| `NewsDeduper.cluster()/dedupe()` | `services/news_deduper.py:60-125` | 同批次精确（pid→url→title）+ 模糊（sim>0.82）去重，合并 related_symbols 与 source |
| `upsert_news_items()`（`ON CONFLICT(id)` 幂等） / `list_news_items()` | `db/database.py:384-480` | 写入与读取；`list_news_items` 支持 `symbol` LIKE 过滤 |
| `SlidingWindowRateLimiter`（严格边界、并发安全、取消不吞额度） | `services/news_limiter.py:22-64` | Finnhub 逐 symbol 请求限流 |
| `SearchGateway`（TTL 缓存 + single-flight） | `services/news_limiter.py:70-126` | Moomoo/mock 关键词搜索继续走它 |
| `ProviderStatusOut` + `base_provider_statuses()` | `services/news_investigator.py:60-71,482-499` | 状态结构复用并 additive 扩展 |
| `/api/news-provider-status`、`/api/runtime-status`、`/api/provider-status`、`/ws/quotes` | `api/*.py` | 只做 additive 字段 |
| `QuoteProvider` 协议 + `QuotePipeline`（退避、状态广播、快照、WS） | `providers/base.py:16-35`、`services/pipeline.py` | FinnhubQuoteProvider 实现同协议即可接入 |
| `WallstreetCNProvider`（固定 URL、拒绝 3xx、可注入 fetcher、httpx.AsyncClient、大小上限） | `providers/wallstreetcn.py:127-254` | 原样保留，作为 flash 源 |
| mock provider（离线测试） | `providers/mock.py`、`mock_news.py`、`news_fixtures.py` | 保留为 `mock` 模式 |
| Windows 运行脚本（模式映射/端口/记录/身份校验/幂等 stop） | `scripts/web-common.ps1`、`start-web.ps1`、`stop-web.ps1`、`doctor-web.ps1` | 扩展 `-Mode cloud`，不重写安全机制 |
| 测试设施（注入 clock/sleeper/fetcher/transport 的离线测试模式） | `backend/tests/**`（192 项通过） | 新增离线契约测试沿用同一风格 |

依赖事实：`httpx==0.28.1` 已在 `backend/requirements.lock.txt`（生产可复现清单）中；`requirements.txt` 未列 httpx，
而 `wallstreetcn.py:156` 已在生产路径 `import httpx`。本任务沿用 httpx（不新增第三方依赖），并把
`requirements.txt` 缺 httpx 记为 `FOLLOW_UP_ISSUES.md` 条目（该文件不在本任务允许范围）。

## 4. 需要修改 / 明确不修改

**需要修改（全部在任务包 §10 允许范围）**

- `providers/`：新增 `alpaca_news.py`、`finnhub_news.py`、`finnhub_quote.py`；扩展 `factory.py`/`news_factory.py`；
  `base.py` 增加带 `reason_code` 的 quote 侧异常类型。
- `services/`：新增 `watchlist_sync.py`（独立同步服务）与 `provider_status.py`（状态登记与组装）；
  `news_investigator.py` 仅在调查开始时**补充读取已存储新闻**并按 cooldown 请求一次有界优先刷新；
  `pipeline.py` 仅把失败原因码透传到状态。
- `core/config.py`：新增模式解析与 cloud 相关配置（含凭证字段）；`config/news.yaml`：新增同步/限流/窗口参数。
- `api/`：`/api/news` additive 过滤参数；`/api/news-provider-status`、`/api/runtime-status` additive 状态字段。
- `models/`：`NormalizedQuote.provider` 增加 `finnhub`；`ProviderStatus` 增加可选 `reason_code`（additive）。
- `db/database.py`：`list_news_items` additive 过滤参数 + 一个**只读**的“按 canonical URL 判断是否已存在”辅助函数。
- `scripts/`：cloud 模式映射、缺凭证诊断、不再强制 OpenD。`frontend/`：状态文案与状态契约的最小适配。
- `backend/tests/**`、四份文档、`CHANGELOG.md`、`README.md`、`FOLLOW_UP_ISSUES.md`、`.env.example`、版本号。

**明确不修改（冻结）**

- `MoveDetector`（`services/move_detector.py`）、Incident 聚合（`incident_service.py`）、
  Catalyst 规则（`services/catalyst.py`）、News Ranking（`services/news_ranker.py`）、
  `Keyword`/`market_keywords.py`、`explanation.py`；
- `db/database.py` 的 schema/`MIGRATIONS`/`SCHEMA_VERSION`（见 §5）；
- WallstreetCN 的安全边界、Moomoo provider 行为、mock provider 行为；
- M7/M8 的前端布局、导航、Detail Panel；`design-evidence/v0.7.0-candidate.1/`；
- PM 治理文件、Push/PWA/移动端/交易。

## 5. DB 是否需要 migration：不需要（带证据与否决条件）

现有 `news_items` 表（`db/database.py:60-77`）已包含本任务需要的全部字段，且 `id` 为确定性稳定键，
`upsert_news_items` 使用 `ON CONFLICT(id) DO UPDATE`（幂等）。因此：

- **跨重启正确性**可以用“有界 overlap lookback + 幂等 upsert”实现，不需要持久化游标：
  每轮按 `now - lookback - overlap` 起查，重复文章因 id 相同而幂等覆盖，不会产生重复行；
- Alpaca/Finnhub 都支持 `start/from` 时间窗口，窗口有界即可避免漏页与全量回放；
- `last_successful_sync` 只作为**进程内运行状态**暴露（重启后为 `null` = “本进程尚无成功同步”），
  不写入数据库、不与“最后尝试时间”混用；这是诚实语义，而不是缺口。

**唯一需要的补充**（无 schema 变更、纯只读）：跨 Provider 同一文章在不同轮次可能因“本轮只有另一个源返回”
而落成两行（`news_items.id` 含 provider 前缀）。为满足“同一文章跨轮次/跨 Provider 不重复入库”，
新增只读辅助 `list_news_identity_window(db_path, since_iso)`（返回 id/canonical url/normalized_title），
由同步服务在写入前做 canonical URL 去重。它不新增表/字段、不改迁移版本，旧库直接可用。

**否决条件（若未来出现才需要 additive migration）**：需要“跨重启精确游标”“每 Provider 独立 checkpoint”
或“按 Provider 记录配额消耗”时，才需要新增 `provider_sync_state` 表；本任务**不**添加。

## 6. 与任务包冲突/需要 PM 知悉的点（不擅自改方向）

1. **模式与 session 周期**：任务包 §7 给出“市场时段/盘前盘后/休市”三档周期，但项目**没有可靠的交易日历**：
   `NormalizedQuote.market_session` 由 provider 提供且现实多为 `UNKNOWN`（`HANDOFF.md` M5 证据）。
   计划：三档周期全部作为配置存在，由一个可注入的 `session` 判定函数选择；现实环境判定为 `UNKNOWN` 时
   使用**单一保守周期**（常规时段值），并在 `API_LIMITATIONS.md` 明确写出“无法按休市降频”。
2. **`NewsProvider.search(query)` 是关键词语义，Alpaca 是 symbol 语义**：不修改协议；
   Alpaca 的 `search()` 对“看起来是 ticker”的查询按 `symbols=` 查询，对自由文本返回空（不报错、不猜），
   调查链改为“优先消费已存储 NewsItem + 可选有界优先刷新”，保持 Moomoo/mock 的搜索路径不变。
3. **免费额度/实时性未知**：Alpaca 文档明确“无实时权限时 `end` 默认至少滞后 15 分钟”，
   所有套餐/限额/延迟一律标记 `UNVERIFIED UNTIL PM REAL SMOKE`，代码只做保守默认与可配置。

## 7. 审计命令与证据

| 命令/检查 | 结果 |
|---|---|
| `grep -rn "upsert_news_items" backend/app` | 仅 `db/database.py` 定义 + `news_investigator.py:391` 调用（无第二个写入路径） |
| `grep -n "move_event_sink\|enqueue" backend/app` | 唯一生产入队点在 `app/main.py:137` |
| `grep -n "OpenQuoteContext" backend/app` | 仅 `providers/moomoo.py`、`providers/moomoo_news.py` |
| `Select-String requirements.lock.txt httpx` | `httpx==0.28.1`（锁定可用） |
| `python -m pytest -q`（基线，改动前） | 192 passed（2 条既有 DeprecationWarning） |
| `Get-ModeProviderEnvironment` 现有分支 | `mock` / `moomoo` 两档，`cloud` 缺失 |
| `Test-OpenDReachable` 现有调用 | `start-web.ps1:102`（仅 moomoo 模式）、`doctor-web.ps1:162`（无条件） |
