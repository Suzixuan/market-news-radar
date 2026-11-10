# D 长任务：M8.1 无 OpenD 数据源迁移

状态：`待用户转交`

执行者：同事 D（外部 DeepSeek / OpenCode）

PM：当前主 Agent，保留数据口径、凭证、真实数据联调、审核、验收与合并权

目标分支：`review/m8-1-no-opend-provider-migration`

精确起点：以包含本任务包的 PM 派发提交为准

目标版本：`0.8.0`

视觉父版：`design-evidence/v0.7.0-candidate.1/`
新候选：`design-evidence/v0.8.0-candidate.1/`

## 1. 任务目标

在保留现有 Moomoo / OpenD 能力的前提下，重构 Provider 与后台同步架构，使 Market News Radar 在**不启动 Moomoo / OpenD**时也能正常启动、持续获取自选股新闻并提供行情：

- 新闻主源：Alpaca News；
- 新闻补充源：Finnhub Company News；
- 宏观/快讯：现有 WallstreetCN；
- 行情：Finnhub Quote；
- Moomoo：保留为显式可选模式，不再是默认运行前提；
- 自选股新闻同步独立于 MoveEvent，Incident 只触发有界的优先刷新；
- 现有 NewsItem、Incident、CatalystEvent、MoveDetector、调查与催化逻辑保持原语义。

本任务解决的是“真实数据摄取主链依赖 OpenD，导致网页新闻为空”，不是再做一轮 UI 重构。M8 已有桌面 News Workspace 必须复用，只允许为 Provider/运行状态做必要的小幅适配。

这是一个连续长任务。按本文完成 Audit、契约、实现、离线验证、无 OpenD smoke、文档与一次最终交付；除非遇到凭证、数据破坏风险、现有冻结契约冲突或必须扩大范围，不要每完成一个步骤就停下等待。

## 2. PM 对原方案的修订

原方案方向成立，但以下边界已冻结，执行时不得自行改回：

1. **D 不接触真实 API 密钥。** D 只实现适配器、编排和脱敏离线 fixture/stub 测试；真实 Alpaca/Finnhub 联调由 PM 在用户本机凭证就绪后完成。
2. **不得把未做的真实联调写成通过。** D 的最终报告必须写 `REAL PROVIDER SMOKE: SKIPPED — PM-only credentials`。
3. **cloud 模式绝不静默回退 mock。** 缺密钥或调用失败时可以继续启动，但状态必须是 `credentials_missing` / `unavailable` / `degraded`，页面不能显示“实时”或假数据。
4. **不复制已有字段或系统。** 使用现有 NewsItem、NewsDeduper、repository 与状态 API；先审计再决定是否需要最小 additive migration。
5. **不假设免费额度。** 轮询周期、并发和限流必须可配置且默认保守；任何当前套餐额度只记录为 `UNVERIFIED UNTIL PM REAL SMOKE`。
6. **不自动探测并切换 Moomoo。** Provider 模式必须由配置显式决定，避免 OpenD 偶然启动时改变数据源语义。
7. **不顺手扩大产品范围。** 不新增 AI、交易、图表、期权、Push、PWA、Redis、Kafka、Celery、抓站或新的第三方 Provider。

## 3. 成功标准与诚实完成口径

D 可宣称“代码交付完成”的必要条件：

- OpenD 未运行、`127.0.0.1:11111` 不可达时，backend 能以 `cloud` 配置启动；
- 使用隔离 stub/fixture 的 Alpaca、Finnhub、WallstreetCN 契约测试通过；
- Watchlist 新闻同步不依赖 MoveEvent，能去重并写入既有 NewsItem；
- Finnhub Quote 能适配既有 QuoteProvider，缺失字段不造值；
- 缺密钥、单 Provider 失败、限流、超时、空结果和恢复状态均诚实且相互隔离；
- `/api/news` 保持旧参数兼容，并支持本任务冻结的 additive 过滤；
- M8 页面在 mock/缺凭证/不可用状态下不显示“实时”；
- Moomoo 显式模式仍可配置，既有 Provider 代码与核心业务测试无重大回归；
- 无真实凭证、真实新闻、真实行情或真实免费额度的完成声明。

产品最终验收仍需 PM 使用用户本地密钥做真实请求。若 PM 尚未完成，项目状态只能写“代码候选已交付，真实 Provider 待验收”。

## 4. 先 Inspect，文档完成后才改实现

完整检查以下现状：

- `backend/app/providers/**` 的 `QuoteProvider`、`NewsProvider`、`FlashNewsProvider` 与 Moomoo/WallstreetCN/mock 实现；
- `backend/app/services/**` 中 QuotePipeline、NewsService、InvestigationService、NewsDeduper 与 repository 调用；
- NewsItem、QuoteState、Incident、CatalystEvent 模型与 SQLite schema/migration；
- `/api/news`、provider status、runtime status、health、quotes 与 WebSocket 契约；
- `backend/app/core/config.py`、`config/news.yaml`、`.env.example`；
- `scripts/start-web.ps1`、`web-common.ps1`、doctor/stop；
- M8 前端如何显示新闻、行情、全局状态和 Provider 状态；
- 当前自动化测试、fixtures、生产 import 路径。

开始实现前先创建并完成：

### `PROVIDER_MIGRATION_AUDIT.md`

- 当前 OpenD 硬依赖位置；
- 当前新闻为何只在 MoveEvent 后摄取；
- 可复用接口、repository、deduper、status、脚本与测试；
- 需要修改与明确不修改的路径；
- DB 是否真的需要 migration，以及证据。

### `PROVIDER_DATA_CONTRACT.md`

逐字段列出 `PROVIDER FIELD | INTERNAL FIELD | TYPE | NULLABILITY | TIME PRECISION | FALLBACK | STORAGE/DISPLAY`。不得凭印象猜字段。

### `NO_OPEND_MIGRATION_PLAN.md`

- Provider 生命周期与配置；
- Watchlist 周期同步、Incident 优先刷新与失败隔离；
- 限流/退避/游标/重叠窗口；
- 无 OpenD 启动路径；
- 测试、回滚和真实凭证验收边界。

### `API_LIMITATIONS.md`

- 当前未验证的权限、套餐、实时性、调用限额；
- Alpaca/Finnhub/WallstreetCN 覆盖差异；
- `BLOCKED BY CURRENT DATA` 与未来 PM 验收项目。

四份文档完成后才能修改生产实现。若审计发现本文与当前代码冲突，停止冲突部分，在最终报告列出，不自行重写核心方向。

## 5. 冻结 Provider 契约

### 5.1 Alpaca News（主新闻源）

- 使用官方 REST News API：`GET https://data.alpaca.markets/v1beta1/news`；
- 使用 HTTP API，不为此引入大型 SDK；
- 凭证仅从环境变量读取：`MNR_ALPACA_API_KEY_ID`、`MNR_ALPACA_API_SECRET_KEY`；
- 请求支持 watchlist 多 symbol、`start/end`、`sort`、`limit`、`page_token`；分页必须有上界；
- 精确使用官方返回时间，不改写或制造时间；
- 内部映射：`provider=alpaca`，官方文章 id → 现有 `provider_id`，headline → `title`，symbols → `related_symbols`，created/updated time 按审计确定到 `published_at_utc`，source 保留真实媒体源；
- summary/content 不能自动变成 AI explanation，也不能为了 UI 完整强制展示；
- HTTP、鉴权、429、5xx、空结果分别形成可诊断状态，不写密钥或正文到日志。

### 5.2 Finnhub Company News（补充新闻源）

- 使用官方 Company News REST API；
- 凭证只从 `MNR_FINNHUB_API_KEY` 读取；
- 由于查询通常按 symbol 进行，必须使用 provider-specific limiter、有限并发、watchlist 轮转和时间窗口；
- 官方 id → `provider_id`，headline → `title`，related → `related_symbols`，datetime → UTC `published_at_utc`，source/url/category/summary 仅按真实字段映射；
- 不用 Finnhub real-time news WebSocket，不假设付费能力；
- 无 id 时才允许使用稳定、可解释的既有 dedup key，不另造第二套 dedup 系统。

### 5.3 Finnhub Quote（无 OpenD 行情）

- 实现现有 `QuoteProvider` 接口的 `FinnhubQuoteProvider`；
- REST 轮询形成 async quote stream，默认每 30 秒一轮，可配置；
- 使用 Provider 返回的来源时间；无法证明 session、volume 或其他字段时保留 null/UNKNOWN，不以本机时间或 0 伪造；
- 单 symbol 错误不得清空其他 symbol 的最后有效状态；
- stale、timeout、429、5xx、恢复必须进入状态与日志；
- 不实现 Alpaca quote，不实现 WebSocket quote，不改 QuoteState 语义。

### 5.4 WallstreetCN 与 Moomoo

- WallstreetCN 继续作为现有 flash/macro 补充源，保留当前固定 HTTPS、重定向拒绝和安全边界；
- Moomoo Quote/Search News 代码保留，只有显式 `moomoo` 模式才连接 OpenD；
- Moomoo Search News 的日期精度降级规则继续保留，不猜年份或时刻；
- cloud 模式下 Moomoo 离线不是全局故障，系统状态应标记为 optional/not selected，而不是红色 global degraded。

## 6. 复用现有数据模型

优先复用当前 NewsItem：

| 外部概念 | 现有字段 |
|---|---|
| provider article id | `provider_id` |
| headline | `title` |
| symbols | `related_symbols` |
| published time | `published_at_utc` |
| received/fetched time | `fetched_at_utc` |
| media source | `source` |

不要新增 `provider_article_id`、`headline`、`symbols`、`received_at` 等重复字段。使用现有 NewsDeduper 和 repository/upsert。只有 Audit 证明“跨重启正确同步游标无法用有界 lookback + 现有幂等 upsert 实现”时，才允许最小 additive `provider_sync_state` migration，并必须写明回滚、默认值、旧库升级和新旧 API 兼容。

`last_successful_sync` 只能在真实成功时更新；失败时间、最后尝试时间和最后成功时间不得混为一个字段。

## 7. 配置与运行模式

扩展现有 Settings 与 `config/news.yaml`，不要平行创建另一套 `providers.yaml`：

- `mock`：全离线开发/测试；
- `cloud`：quote=finnhub，news=alpaca+finnhub，flash=wallstreetcn；
- `moomoo`：保留现有 Moomoo quote/search + WallstreetCN；
- 若保留更细粒度环境变量，必须有一个明确的最终解析结果并暴露到 runtime status。

更新 `scripts/start-web.ps1` 与公共脚本，使 `-Mode cloud` 不检查或等待 OpenD。缺密钥时 backend 应能启动并提供诊断页面/API，但不得生成 mock data、不得把 Provider 标成 connected/real-time。

`.env.example` 只列变量名、安全默认值和注释，不写任何真实 key。`.env`、用户密钥和完整环境变量不得提交、打印、截图或复制给 PM/D 对话。

冻结的保守默认周期（全部可配置）：

| Provider | 市场时段 | 盘前/盘后 | 休市 |
|---|---:|---:|---:|
| Alpaca News | 120s | 300s | 900s |
| Finnhub News | 300s | 600s | 1800s |
| Finnhub Quote | 30s | 30s | 60s |

交易时段判定应复用项目现有能力；若没有可靠 session/calendar，使用单一保守周期并在限制文档说明，不能猜市场状态。增加 jitter、指数退避、429 冷却和可取消 shutdown；不得高频忙轮询。

## 8. WatchlistNewsSyncService

新增独立于 MoveEvent 的后台服务，职责限定为：

1. 读取当前 watchlist；
2. 按 Provider 策略构造有界查询；
3. Alpaca 优先多 symbol 拉取，Finnhub 按 symbol 轮转补充；
4. 使用小幅 overlap lookback、防漏页与有限分页；
5. 映射为现有 NewsItem，复用 NewsDeduper 与 repository 幂等写入；
6. 更新 provider-specific 状态与最后成功时间；
7. 单 Provider 失败不停止 quote、flash、API 或另一新闻源；
8. shutdown 时取消任务并关闭 HTTP client，不遗留线程/进程。

Incident/MoveEvent 触发时只向该服务请求“优先刷新相关 symbol”，并遵守同一 limiter、cooldown 和去重；不得绕过周期服务再建一条不受控路径。

InvestigationService 先查询已存储 NewsItem；如需要新鲜度且未在 cooldown，可请求一次有界优先刷新，再继续使用现有调查/Catalyst 逻辑。不得修改 Catalyst 判断、News Ranking、Incident 聚合或 MoveDetector。

## 9. API 与状态（只做 additive）

保留 `GET /api/news?symbol=&limit=` 完全兼容，并按当前架构最小增加：

- `symbols=NVDA,LITE`；
- `provider=alpaca|finnhub|moomoo|...`；
- `source=`；
- `since=`（RFC3339/UTC，非法值明确 4xx）；
- `watchlist=true|false`；
- `limit=` 保持现有上限和排序语义。

返回仍为现有 NewsItem JSON，不添加 UI 臆想字段。多条件语义、排序、去重和分页/limit 顺序必须有测试。

provider/runtime status 至少能表达：selected mode、provider role、configured、status、last attempt、last successful sync、last error code、stale/limited；不得返回密钥、完整请求头、正文或敏感 URL query。

主工作台：

- 只有真实选中 Provider 健康且数据新鲜时才显示“实时/已连接”；
- mock 明确显示“开发 Mock 数据”；
- credentials_missing 显示“未配置数据源凭证”；
- 部分 Provider 失败显示“数据部分受限”；
- Moomoo 未选择/未运行时不作为 cloud 模式故障。

只做上述状态/字段兼容，不重新设计 M8 布局、导航或 Detail Panel。

## 10. 允许修改范围

- `backend/app/providers/**`
- `backend/app/services/**` 中与 provider 编排、watchlist 新闻同步和最小优先刷新直接相关文件
- `backend/app/core/config.py`
- `backend/app/api/**` 中 news/status/runtime 的 additive 修改
- `backend/app/models/**`、`backend/app/db/**`（仅在 Audit 证明必要时的最小 additive 兼容修改）
- `backend/tests/**`
- `config/news.yaml`
- `.env.example`
- `scripts/start-web.ps1`、`scripts/web-common.ps1`、`scripts/doctor-web.ps1` 及直接相关脚本/测试
- `frontend/**` 中 provider/status 文案与数据契约的必要最小修改
- 本任务新增的四份 Audit/Contract/Plan/Limitations 文档
- `README.md`、`CHANGELOG.md`、`FOLLOW_UP_ISSUES.md`
- `design-evidence/v0.8.0-candidate.1/**`（只有出现可见 UI 变化时）

禁止修改：

- `PROJECT_PROGRESS.md`、`HANDOFF.md`、本任务包等 PM 治理文件；
- MoveDetector、Incident 聚合、Catalyst 规则、News Ranking、交易/Push/PWA/移动端；
- 既有候选目录或已确认视觉资产；
- 用户数据库中的真实业务数据；
- 全局 Codex/Node/Python 配置；
- merge、rebase、push、tag、release、deploy。

## 11. Fixture 与真实数据边界

- Fixture 只能在 `backend/tests/fixtures/`、`frontend/fixtures/`、`dev-preview/` 或等价测试隔离目录；
- 生产代码不得 import demo 新闻/行情；
- 测试数据必须脱敏，不包含用户密钥、账号或真实私有内容；
- 如生成 UI 截图，画面与 manifest 必须明确标记：`该截图中的新闻数据为开发 Fixture，不是真实实时市场数据。`；
- 全项目搜索 `mockReuters|fakeNews|demoNews|sampleCatalyst|placeholderMarketData` 和本轮新增 fixture 标识，确认 production path 未引用；
- 不可用的真实能力要隐藏、置空或显示受限状态，不能用 fixture 填生产页面。

## 12. 必须验证的场景

### Provider 契约测试

- Alpaca：多 symbol、分页、精确时间、空结果、重复页、429、401/403、5xx、超时、取消；
- Finnhub News：逐 symbol、Unix 时间、空 id/缺字段、重复、429、5xx、超时、限流；
- Finnhub Quote：正常值、null/无效数值、stale timestamp、单 symbol 错误、整轮错误、恢复；
- 日志与 status 不含密钥、Authorization/header 或带 token query。

### 编排与数据测试

- 无 MoveEvent 时，watchlist 周期同步仍写入 NewsItem；
- 同一文章跨轮次/跨 Provider 按既有契约去重，不重复入库；
- Incident priority refresh 有 cooldown，不绕过 limiter；
- 一个 Provider 失败时其他 Provider、REST、WS 与 quote pipeline 继续工作；
- `last_successful_sync` 不因失败刷新；
- 旧数据库、旧 API 参数、旧 Moomoo/mock 模式无重大回归。

### 无 OpenD smoke

- 先确认 OpenD 端口未监听；
- 用临时数据库和本地 stub server/fixture 启动 `-Mode cloud`；
- `/api/health`、`/api/runtime-status`、`/api/news-provider-status`、`/api/quotes`、`/api/news` 可用；
- stub 新闻进入 NewsItem，页面能显示；
- 停掉一个 stub Provider 后页面/API 不崩且状态诚实，恢复后状态可恢复；
- smoke 结束后停止本项目进程、释放端口并清理临时运行目录，不删除用户数据库。

真实 Alpaca/Finnhub 请求必须写：`SKIPPED: PM-only credentials`。

## 13. 技术门禁

按变更范围执行并保存关键输出：

- backend relevant tests + full suite；
- `python -m pip check`；
- frontend `npm ci --ignore-scripts`（依赖状态需要时）、lint、`npx tsc --noEmit`、production build；
- PowerShell 脚本语法/自测与 cloud/moomoo/mock 配置解析；
- `git diff --check`；
- secrets/fixture/production-import 审计；
- no-OpenD stub smoke；
- 若有 UI 可见变化，至少验证 `/`、`/news`、`/system` 的 1440px 桌面和 390px 移动端无横向溢出。

不得为通过测试放宽真实数据规则、删除既有测试、吞异常或让 cloud 回退 mock。

## 14. 视觉候选（仅有可见变化时）

不得覆盖 `design-evidence/v0.7.0-candidate.1/`。新建 `design-evidence/v0.8.0-candidate.1/`，保存：

- `README.md`：父版、变更、数据模式与 fixture 声明；
- 关键状态截图：healthy stub、credentials missing、partial degraded、backend disconnected/recovery；
- viewport/overflow/交互结果；
- `manifest.sha256`。

该候选只能标记 candidate，不得写 approved。若没有 UI 可见变化，不要为形式创建空候选目录，在最终报告说明。

## 15. 提交与回滚

建议按可审核边界提交：

1. `docs: audit no-OpenD provider migration`
2. `feat: add cloud news and quote providers`
3. `feat: sync watchlist news independently`
4. `feat: expose truthful provider runtime status`
5. `test: verify no-OpenD provider orchestration`
6. `docs: record M8.1 candidate evidence`

每个提交只包含本任务允许范围。不要 squash PM 派发提交。最终工作树必须干净。

回滚必须能通过 revert D 的提交恢复到派发起点，不依赖删除用户数据库、密钥或 M8 视觉候选。

## 16. 最终回传格式

D 完成后只回传一次，使用三个固定一级标题：

### 变更文件

- 提交 SHA（按顺序）；
- 修改/新增文件；
- 当前分支与工作树状态；
- `CURRENT PROVIDERS`：各 Provider 角色、配置模式与实际实现状态；
- `OPEN D DEPENDENCIES REMOVED`：哪些运行路径已不再要求 OpenD，哪些 Moomoo 路径仍保留。

### 验证结果

- Audit-before-code 证据；
- backend/frontend/script/fixture/secrets 门禁的命令、退出码与摘要；
- no-OpenD stub smoke 的端口、临时库、状态/API/页面结果与清理结果；
- `REAL DATA TEST: SKIPPED — PM-only credentials`；
- 如有视觉候选，列截图和 manifest/hash；如无，明确写未创建。

### 待审问题

- `KNOWN LIMITATIONS`；
- `BLOCKED BY CURRENT DATA`；
- 未验证的套餐、限流、实时性与真实字段；
- 需要 PM 使用本地凭证完成的真实 Alpaca/Finnhub smoke；
- 回滚方式。

完成后停止，不进入 M9、Phase 7、发布或新的 Provider 扩展。
