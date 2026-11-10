# 同事 D 连续任务包：M2（Phase 3–5 新闻采集与催化判断）

状态：🔵 等待本包随派发消息生效  
项目根目录：`C:\Users\suzix\OneDrive\Desktop\投资\market-news-radar`  
目标分支：`review/m2-news-catalyst`  
精确基线：以 PM 派发消息给出的治理提交 SHA 为准  
目标版本：`0.3.0`

## 连续执行规则

这是一个完整的连续里程碑，不是 15 分钟小切片。

- 从派发消息给出的精确基线创建目标分支，依次完成 Phase 3、Phase 4、Phase 5、测试、自检和提交。
- 可以创建本地检查点提交，但不要因一个子模块或一轮测试完成就停下来等待 PM。
- 只有遇到凭证/权限、产品方向冲突、可能破坏用户数据或无法用离线 fixture 继续的硬阻塞才停止。
- 真实 OpenD、行情权限或公开网页暂不可用不算开发阻塞；按本包的 fake SDK、mock provider 和离线 fixtures 完成全部验收。
- 最终只回传一次完整交付。PM 只在整包结束后集中审核。

## 目标闭环

```text
MoveEvent
  → NewsInvestigator
  → Moomoo Search News + WallstreetCN 7x24
  → NewsItem 归一化 / UTC / 缓存 / 去重 / 排序
  → RelationResolver + MarketEventBuilder
  → DIRECT / INDIRECT / MACRO / TRADING / UNKNOWN
  → SQLite + REST + WebSocket market_event
```

M2 只覆盖 Phase 3–5。Phase 6 移动端 UI、Phase 7 PWA/Web Push 不在本包内。

## PM 已核实的外部契约

### Moomoo Search News

本机已安装 `moomoo-api 10.10.7008`，当前 Python 签名为：

```python
OpenQuoteContext.get_search_news(
    self,
    keyword,
    max_count=10,
    news_sub_type="ALL",
)
```

官方返回 `ret, data`；成功时 `data` 为 DataFrame，字段包括：

```text
title
news_sub_type
source
publish_time
view_count
related_securities
url
```

硬限制：**任意连续 30 秒最多 10 次 Search News 请求**。第 1 次与第 11 次必须相隔超过 30 秒。所有 ticker、公司名、别名、同行和主题查询必须共享同一个进程级 limiter，不能为不同对象各建一个 limiter。

官方文档：`https://openapi.moomoo.com/moomoo-api-doc/en/quote/get-search-news.html`

### 华尔街见闻

- 仅允许固定公开页面 `https://wallstreetcn.com/live`，不登录、不传 Cookie/Token、不绕过验证码或付费墙。
- 不猜测、逆向或硬编码未公开内部 API；不访问文章正文，不复制整篇内容。
- live provider 只提取公开快讯的标题、页面可见短文本、时间和固定来源 URL；单条 `raw_text` 最多 2,000 字符。
- HTTP 总超时、响应体上限、固定域名校验和失败隔离必须实现。页面结构变化或无法可靠解析时返回 provider unavailable，不能拖垮 Moomoo、行情管线或 `/api/health`。
- 离线 fixture 是本阶段确定性验收依据；公开页面 live smoke 仅在网络可用且无需任何登录时执行，否则明确 SKIPPED。

## PM 冻结的数据契约

### NewsItem

新增 `backend/app/models/news.py`，字段语义固定为：

```python
class NewsItem(BaseModel):
    id: str                         # 确定性稳定 ID
    provider: str                   # moomoo | wallstreetcn | mock
    provider_id: str | None
    source: str                     # Reuters / Benzinga / 华尔街见闻等原始来源
    title: str                      # 非空，去首尾空白
    normalized_title: str           # 仅用于去重，不展示
    url: str | None                 # 只保存/展示，不继续抓正文
    published_at_utc: datetime      # timezone-aware UTC
    source_time_raw: str | None
    related_symbols: list[str]      # 统一大写 ticker，稳定去重
    category: str | None
    raw_text: str | None            # 只允许公开快讯短文本，最长 2,000 字符
    fetched_at_utc: datetime        # timezone-aware UTC
```

约束：

- 无标题或无法得到可靠发布时间的行必须丢弃并 warning，不能用当前时间冒充来源时间。
- Moomoo `publish_time` 按 `America/New_York` 的 naive 时间解释后转 UTC；华尔街见闻带时区则按其真实时区解析。无法确定日期时不猜。
- 稳定 ID 优先 `provider + provider_id`；其次 canonical URL；再其次 `provider + normalized_title + published_at_utc` 的 SHA-256 摘要。禁止 Python `hash()`。
- 所有外部字段都要做长度、类型、空值和异常字符防御；坏行不击穿整个批次。

### EvidenceRef 与 MarketEvent

新增 `backend/app/models/market_event.py`：

```python
CatalystType = Literal["DIRECT", "INDIRECT", "MACRO", "TRADING", "UNKNOWN"]
RelationKind = Literal["SELF", "PEER", "SECTOR", "MACRO", "TRADING"]

class EvidenceRef(BaseModel):
    news_id: str
    source: str
    title: str
    url: str | None
    published_at_utc: datetime
    relation_kind: RelationKind
    rationale: str                  # 简短、可由证据验证，不得写成无证据因果

class MarketEvent(BaseModel):
    id: str                         # 对 move_event_id 确定且幂等
    move_event_id: str
    symbol: str
    direction: Literal["UP", "DOWN"]
    catalyst_type: CatalystType
    headline: str
    explanation: str
    evidence: list[EvidenceRef]     # 最多 5 条；UNKNOWN 可为 []
    created_at_utc: datetime
    updated_at_utc: datetime
```

不得在公开 API/UI 返回内部 relevance 数字或伪精确百分制。内部排序分可以存在，但只用于稳定排序。

## 配置契约

新增 `config/news.yaml` 并由 `core/config.py` 解析，所有阈值只来自配置：

```yaml
version: 1
lookback_minutes: 120
cache_ttl_seconds: 300
dedup_similarity: 0.82
provider_timeout_seconds: 8
response_max_bytes: 2000000
search_limit: 20
max_relation_queries: 3
max_evidence_items: 5
investigation_queue_size: 100
moomoo_requests_per_window: 10
moomoo_window_seconds: 30
wallstreetcn_public_url: https://wallstreetcn.com/live
```

Settings 增加但不得存凭证：

```text
MNR_NEWS_PROVIDER=mock|moomoo
MNR_FLASH_NEWS_PROVIDER=mock|wallstreetcn|disabled
```

默认必须是 `mock` + `mock`，项目全程可离线启动。不得新增或请求模型 API Key。

## Phase 3：Moomoo 新闻

### Provider 和离线实现

- 新增 `NewsProvider` 与 `FlashNewsProvider` Protocol；核心服务不直接出现 Moomoo/网页字段名。
- 新增确定性 `MockNewsProvider` / `MockFlashNewsProvider` 以及最小合成 fixtures，覆盖 direct、indirect、macro、trading、empty、跨来源重复六种场景。
- 新增 `MoomooNewsProvider`：复用一个生命周期明确的 `OpenQuoteContext`；同步 SDK 调用放到线程；connect/search/close 幂等；失败显式上报，不影响行情 provider。
- 禁止把行情 `MoomooQuoteProvider` 的私有 context 直接拿来调用新闻；两个 provider 生命周期独立，关闭顺序可测试。

### 全局 limiter、缓存和优先队列

- 实现单实例滑动窗口 limiter。第 11 次调用必须等待，fake clock/sleeper 可注入；取消任务不能吞配额或死锁。
- 同一 canonical query 在 TTL 内命中缓存时不占额度；并发相同 query 只能有一个真实请求（single-flight）。
- `NewsInvestigator` 使用有界 `asyncio.PriorityQueue` 和稳定 sequence：
  - 手动调查：优先级 `0`
  - 当前 symbol / 公司名 / alias：优先级 `10`
  - 同行 / sector 关系补充：优先级 `20`
- 自动任务按 `move_event_id` 幂等；队列满时记录 warning 和可查询状态，不能无限增长、不能阻塞行情摄取。

### 查询顺序

1. ticker，例如 `LITE`。
2. 公司名与 aliases，例如 `Lumentum`、`Lumentum Holdings`。
3. 合并并精确/模糊去重。
4. 获取 WallstreetCN 最近 `lookback_minutes` 快讯。
5. 若无直接证据，再从 `relations.yaml` 选择最多 `max_relation_queries` 个同行/sector 查询；不得把全 watchlist 全量扫一遍。

## Phase 4：华尔街见闻补充源

- 新增 `WallstreetCNProvider`，HTTP 客户端、时钟和 parser 可注入测试。
- 只向配置中的固定 `https://wallstreetcn.com/live` 发 GET；拒绝非 HTTPS、非 `wallstreetcn.com` 主机和跨域重定向。
- 总超时 `provider_timeout_seconds`，流式读取总量不得超过 `response_max_bytes`。
- parser 必须是纯函数并由最小 HTML fixture 覆盖；只返回最近窗口内项目。
- 解析失败、超时、429、5xx、DNS/网络错误均转换为 provider unavailable；聚合结果仍返回其他 provider 的数据及各 provider 状态。
- 不实现浏览器自动化、页面点击、登录、验证码处理、隐藏接口探测或文章正文抓取。

## 新闻归一化、持久化和去重

SQLite schema 升级为 v3，幂等新增：

```text
news_items
market_events
```

- `news_items.id` 主键；同 ID 重复写入幂等更新安全字段，不重复插行。
- `market_events.move_event_id` 唯一；同一 MoveEvent 重试只更新同一 MarketEvent。
- 时间均保存 UTC ISO-8601；JSON 字段读取失败只跳过坏行并 warning。
- 精确去重顺序：provider_id → canonical URL（去 fragment/跟踪参数）→ normalized title hash。
- 模糊去重：标题小写、去 ticker、标点、空白和常见模板词后，以配置阈值 `> 0.82` 判断候选；保留发布时间更早、字段更完整、来源更明确的一条，并合并来源/related symbols。
- 不新增 Redis、Celery、外部数据库或独立任务服务。

## Phase 5：关系、排序与催化判断

### 稳定规则优先级

按以下顺序判定，第一条满足才可返回对应类型：

1. `DIRECT`：证据明确包含目标 ticker、公司名/alias，或 `related_symbols` 明确含目标；且存在公司事件词（财报、指引、合同、并购、FDA、回购、融资、管理层等）。
2. `INDIRECT`：没有 DIRECT；证据明确指向 `relations.yaml` 中同行/sector 相关主体或关键词。解释必须点名真实当事方，并明确目标公司不是该合同/事件当事方。
3. `MACRO`：没有 DIRECT/INDIRECT；证据明确为利率、美元、CPI、Fed、油价、BTC、关税、出口限制等宏观事件，且在时间窗口内。
4. `TRADING`：没有更强基本面证据，但新闻本身明确提到 squeeze、高空头、期权驱动、突破或 rotation。不能仅因“没有新闻”判 TRADING。
5. `UNKNOWN`：其余全部情况；headline 固定为“暂未找到明确新催化”，evidence 可为空。

额外边界：

- 相关性不等于因果；标题和解释不得说“导致”“因为”或“签约”，除非证据明确支持对应主体与关系。
- direction 只来自 MoveEvent，新闻不能改写价格事实。
- 排序考虑时间距离、ticker/company/related-security 命中、来源质量、事件词、交叉来源和关系命中；同分按发布时间、provider、稳定 ID 排序，保证重复运行顺序一致。
- 最多选择 5 条 evidence；有合格证据时优先给 3–5 条，不够则按真实数量返回，不能填充伪证据。
- 实现 `ExplanationProvider` Protocol 和模板实现即可。可选 LLM 只保留未启用的适配边界，不接真实模型、不新增 Key；没有模型时必须完整可用。

## 服务编排和 API/WS

- `QuotePipeline` 在成功持久化新的 MoveEvent 后，只做非阻塞 enqueue；新闻超时或队列拥堵不能拖慢 quote ingestion。
- 应用 lifespan 同时启动/停止 InvestigationService；shutdown 后 worker、HTTP client、Moomoo context 均关闭，无悬挂 task/thread。
- REST：
  - `POST /api/symbols/{symbol}/investigate`：查找该 symbol 最近 MoveEvent；没有则 404；有则执行/复用调查并返回 `move_event`、`news_items`、`market_event`、`provider_statuses`。
  - `GET /api/news?symbol=&limit=`：倒序返回规范化新闻，上限 200。
  - `GET /api/market-events?limit=`：倒序返回 MarketEvent，上限 200。
- WebSocket `/ws/quotes` 新增 envelope `{"type":"market_event","data":{...}}`，现有 quote/move_event/provider_status 契约不得破坏。
- CORS 允许 POST，但仍只限现有明确本地 origins，不得改成 `*`。

## 必须通过的离线验收

### 纯逻辑

1. `NewsItem` 坏字段防御、UTC 转换、稳定 ID 跨进程一致。
2. exact URL/provider-id/title 去重；Reuters/Moomoo/Benzinga 三条高度重复新闻最终只保留一个事件候选。
3. fuzzy 阈值边界：`0.82` 不去重，`>0.82` 去重；fake similarity 可注入，不能依赖脆弱自然语言样本恰好越界。
4. limiter：前 10 次立即通过，第 11 次等待到严格超过 30 秒；所有 provider/query 共用；fake clock 不真等。
5. priority queue：手动 > direct > relation；相同优先级按入队顺序；队列有界。
6. TTL cache 和并发 single-flight：缓存命中不耗额度，同 query 并发只调用一次 fake provider。
7. provider 坏行不击穿批次；timeout/429/5xx/解析失败均成为可见 unavailable。

### 催化规则

8. LITE 自身财报/合同 → `DIRECT`，证据主体必须是 LITE/Lumentum。
9. LITE 无直接新闻、GLW/Corning 有光纤合同 → `INDIRECT`；解释必须明确 LITE 不是签约方，禁止写“Verizon 与 Lumentum 签约”。
10. 只有 Fed/CPI 等窗口内证据 → `MACRO`。
11. 只有明确 squeeze/期权驱动证据 → `TRADING`。
12. 空新闻、过期新闻或只有弱关键词 → `UNKNOWN`；不得调用模型硬编原因，headline 为“暂未找到明确新催化”。
13. 同 MoveEvent 重试、跨来源重复、服务重启均只形成一个 MarketEvent。

### 存储、集成和降级

14. schema v2 → v3 迁移幂等，旧 MoveEvent 不丢；NewsItem/MarketEvent UTC 回读一致。
15. Moomoo news fake SDK 验证当前 `get_search_news` 签名、返回字段、失败与 close 生命周期。
16. WallstreetCN fixture parser、域名/HTTPS/大小上限/timeout/跨域重定向防御全覆盖。
17. WallstreetCN 失败时 Moomoo/mock 结果仍可用；Moomoo 失败时 WallstreetCN/mock 仍可用；全部失败时 API 返回 200 + `UNKNOWN` + provider statuses，不让 `/api/health` 崩溃。
18. MoveEvent 自动触发非阻塞调查并通过 WS 发一个 `market_event`；慢调查不拖慢后续 quote。
19. shutdown 后 worker/context/client 关闭，无 pending-task warning。

### API smoke

使用临时数据库、mock quote、mock news/flash：

```text
up100to103 → 产生一个 LITE MoveEvent
POST /api/symbols/LITE/investigate → 200
GET /api/news?symbol=LITE → 有规范化/去重结果
GET /api/market-events → 恰有一个对应 MarketEvent
WS → 收到 market_event envelope
重复 POST → MarketEvent 数量仍为 1
```

再运行：

```powershell
cd C:\Users\suzix\OneDrive\Desktop\投资\market-news-radar\backend
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pip check

cd ..\frontend
npm.cmd ci --ignore-scripts
npm.cmd run lint
npm.cmd run build
```

真实 smoke：

- Moomoo Search News 只在 OpenD 已运行且权限可用时查询 1 个关键词；否则 `SKIPPED: OpenD/news entitlement unavailable`。
- WallstreetCN 只对公开 live 页做一次无登录 GET；网络或可解析结构不可用则 `SKIPPED`。
- 任何 SKIPPED 都不能用 mock 结果冒充真实结果。

## 允许修改

- `backend/app/models/`
- `backend/app/providers/`
- `backend/app/services/`
- `backend/app/api/`
- `backend/app/core/config.py`
- `backend/app/db/database.py`
- `backend/app/main.py`
- `backend/tests/` 与最小合成 fixtures
- `backend/requirements*.txt`
- `config/news.yaml`
- `config/relations.yaml`（仅补充实现 Phase 5 所需的冻结关系字段）
- `frontend/package.json`、`frontend/package-lock.json`（仅版本同步）
- `README.md`、`CHANGELOG.md`

## 禁止事项

- 不修改 `PROJECT_PROGRESS.md`、`HANDOFF.md`、任何 `D_TASK_*` / `D_REPAIR_*` 文件。
- 不重写 M1 的行情规范化、MoveDetector、现有数据库表、API/WS 契约或前端组件；只做 M2 所需的最小接线和 v3 幂等迁移。
- 不进入 Phase 6–7；不做移动端完整 UI、PWA、Push、通知权限或部署。
- 不使用真实账号、Cookie、Token、模型 Key 或用户私有数据；不创建/修改 `.env`。
- 不绕过登录、付费墙、验证码、TLS/浏览器安全警告；不探测隐藏接口、不抓文章正文。
- 不添加 Redis、Celery、Docker、外部数据库、浏览器自动化、云服务或遥测。
- 不 merge、push、tag、release、deploy 或 force-push。

## 提交和回滚

- 从派发消息中的精确基线创建 `review/m2-news-catalyst`；若分支已存在且不是同一基线，停止并回传冲突，不覆盖。
- 所有有意修改提交到该 review 分支；最终 `git status --short` 必须为空。
- 可用 `git switch review/m1-quotes-moves` 回到已验收 M1；不得用 `reset --hard` 或覆盖用户文件。
- 版本统一更新为 `0.3.0`，CHANGELOG 记录 M2；不创建 tag/release。

## 固定回传格式

### 变更文件

- 分支：
- 起点 SHA：
- 最终 commit SHA：
- 文件清单：

### 验证结果

- NewsItem/deduper/ranker/limiter/priority/cache：
- DIRECT/INDIRECT/MACRO/TRADING/UNKNOWN：
- SQLite v3/provider 生命周期/降级：
- API/WS mock smoke：
- 完整 pytest / pip check：
- npm ci / lint / build：
- 真实 Moomoo News smoke：PASS 或精确 SKIPPED 原因
- 真实 WallstreetCN public live smoke：PASS 或精确 SKIPPED 原因
- `git status --short`：

### 待审问题

- 未解决项、已知限制和 PM 需要核验的真实环境门槛；无则写“无”。
