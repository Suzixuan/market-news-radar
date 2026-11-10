# 自选股即时新闻与异动解释系统 V1
## Codex 开发项目计划书

版本：V1.0  
目标环境：Windows / LA-HOME Desktop  
开发方式：Codex 协助开发  
首版定位：**不是“新闻聚合器”，而是“自选股异动 → 找新闻 → 解释为什么动 → 网页/手机推送”的实时市场事件工具。**

---

# 1. 项目目标

当前痛点不是缺新闻，而是新闻太多。

当 LITE、CRWV、NBIS、INTC 等自选股突然大涨/大跌时，真正需要快速回答的是：

> **“它为什么突然动了？”**

V1 要完成这条最短闭环：

**Moomoo 实时行情 → 检测自选股异动 → 拉取 Moomoo / 华尔街见闻相关新闻 → 去重与排序 → 判断直接/间接催化 → 网页实时显示 → 手机推送**

首版重点是速度、准确性和可解释性，不追求覆盖所有市场，也不做复杂量化交易系统。

---

# 2. V1 范围

## 2.1 首版支持

优先支持截图自选股中的：

- 美股个股
- 美股 ETF
- 纳斯达克/半导体相关可用指数或代理标的
- Moomoo OpenAPI 能正常订阅行情与搜索新闻的证券

例如：

NVDA、INTC、AVGO、DELL、GOOG、TSLA、AAPL、AMZN、MSFT、QCOM、GLW、ARM、AMD、TSM、MU、LRCX、KLAC、AMAT、WDC、SMH、SOXX、SOXL、SOXS、NBIS、MRVL、COHR、VRT、ETN、ALAB、LITE、CRWV、AAOI、PLTR、SNOW、PANW、NOW、CRM、CRWD、MSTR、CRCL、BE、VST 等。

## 2.2 首版暂不强求

以下内容留到 V1.1 / V2：

- BTC / ETH 原生实时行情整合
- 美债收益率、美元指数、黄金、原油的完整统一行情层
- 期权 Flow / Gamma / OI
- SEC / 公司 IR 自动抓取
- 复杂产业链图数据库
- 历史事件统计回测
- 原生 Android App
- iOS App
- 自动交易
- 任何券商下单功能

第一版先把“为什么动”做准。功能堆太多只会把项目变成一个漂亮的烂尾工程。

---

# 3. 核心产品逻辑

系统不是持续对每只股票疯狂搜索新闻。

正确流程：

```text
实时行情
   ↓
异动检测
   ↓
只有发生异常的股票进入新闻查询
   ↓
搜索 Moomoo 新闻
   ↓
读取华尔街见闻近期快讯
   ↓
归一化 / 去重 / 时间过滤
   ↓
寻找最相关催化
   ↓
判断：
直接催化 / 间接催化 / 宏观催化 / 纯交易异动 / 未知
   ↓
生成简短解释
   ↓
WebSocket 更新网页
   ↓
满足条件则手机 Push
```

这样可以避免 Moomoo 新闻接口调用上限，同时减少大量无意义新闻。

---

# 4. 技术架构

## 4.1 总体技术栈

### 后端

- Python 3.12+
- FastAPI
- asyncio
- SQLModel 或 SQLAlchemy
- SQLite
- Moomoo Python SDK
- WebSocket
- httpx
- Pydantic
- APScheduler 可选，尽量不在第一阶段引入复杂任务队列

### 前端

- Next.js
- TypeScript
- Tailwind CSS
- PWA
- WebSocket 客户端
- Web Push

### 本地运行

主服务运行在：

**LA-HOME Desktop**

建议结构：

```text
Moomoo OpenD
      ↓ localhost
Python FastAPI Backend
      ↓
SQLite
      ↓
WebSocket / REST
      ↓
Next.js PWA
      ↓
PC Browser / Samsung Phone
```

Moomoo OpenD 作为独立进程运行。

V1 不优先 Docker 化。Windows + OpenD + WSL/Docker 网络可能平白增加调试成本。先跑通，后面再容器化。

---

# 5. 数据源设计

## 5.1 Moomoo

Moomoo 是 V1 的主数据源。

使用两类能力：

### A. 实时行情

订阅 watchlist 的报价。

用途：

- 当前价格
- 当日涨跌幅
- 成交量
- 高低点
- 盘前 / 盘中 / 盘后
- 后续可扩展到分钟 K 线

原则：

**订阅行情，不要轮询每只股票。**

### B. Search News

只有股票发生异动时才调用。

查询方式：

```text
LITE
Lumentum
```

优先取最近 5～10 条。

保存：

- title
- source
- publish_time
- related_securities
- url
- news_type
- view_count（若存在）

Moomoo Search News 有调用频率限制，所以必须实现全局 RateLimiter。

---

## 5.2 华尔街见闻

作用：

**宏观 / 行业 / 突发事件补充源。**

V1 不把它当唯一来源。

实现成独立 Provider：

```python
class WallstreetCNProvider:
    async def get_latest_flash(self):
        ...
```

只获取近期 7x24 快讯，例如最近 30～120 分钟。

重点频道：

- 美股
- 科技
- 要闻
- 外汇
- 商品
- 债券

注意：

华尔街见闻当前可通过网页内部接口或社区实现获取 7x24 数据，但它不是本项目可控制的正式长期 API。

因此：

- 所有逻辑封装到 provider 内
- 接口失效不能拖垮整个系统
- 请求失败只记录 warning
- Moomoo 主流程继续运行

---

# 6. Provider 抽象

必须从第一天隔离数据源。

建议接口：

```python
class QuoteProvider(Protocol):
    async def connect(self): ...
    async def subscribe(self, symbols: list[str]): ...
    async def stream_quotes(self): ...

class NewsProvider(Protocol):
    async def search(self, query: str, limit: int = 10): ...

class FlashNewsProvider(Protocol):
    async def latest(self, since_minutes: int = 60): ...
```

实现：

```text
MoomooQuoteProvider
MoomooNewsProvider
WallstreetCNProvider
```

核心业务代码不直接写 Moomoo 字段名。

以后增加：

```text
SECProvider
CompanyIRProvider
ReutersProvider
BenzingaProvider
PolygonProvider
```

不需要重写核心系统。

---

# 7. Watchlist 设计

不要把自选股写死在 Python 文件里。

使用：

```text
config/watchlist.yaml
```

示例：

```yaml
groups:
  semiconductors:
    - NVDA
    - INTC
    - AVGO
    - AMD
    - TSM
    - MU
    - MRVL
    - LRCX
    - KLAC
    - AMAT

  optical:
    - LITE
    - COHR
    - AAOI
    - GLW

  ai_infrastructure:
    - CRWV
    - NBIS
    - VRT
    - ETN
    - VST

  software:
    - PLTR
    - SNOW
    - PANW
    - CRWD
    - NOW
```

每个 symbol 可增加：

```yaml
LITE:
  company: Lumentum
  aliases:
    - Lumentum Holdings
  groups:
    - optical
    - ai_infrastructure
```

系统启动时验证证券是否被 Moomoo 支持。

不支持的 ticker：

```text
unsupported
```

但不能导致启动失败。

---

# 8. 异动检测器

V1 不追求预测涨跌。

它只负责回答：

> “这只股票现在的行为是否异常到值得立刻找新闻？”

创建：

```text
MoveDetector
```

输入：

```text
symbol
timestamp
last_price
prev_close
volume
recent_prices
```

输出：

```python
MoveEvent(
    symbol="LITE",
    move_type="rapid_up",
    change_day=11.5,
    change_5m=5.2,
    detected_at=...
)
```

## 8.1 V1 触发条件

第一阶段使用简单、可调参数：

### 日内快速异动

例如：

```text
1 分钟：±1.5%
5 分钟：±2.5%
15 分钟：±4%
```

### 当日大幅变化

```text
日涨跌幅 ≥ 5%
```

### 成交量异常

若能够可靠获得基准：

```text
短时成交量 > 最近平均值 × 2
```

### Gap

开盘：

```text
Gap ≥ 3%
```

所有阈值必须放配置文件：

```text
config/detection.yaml
```

不能硬编码。

---

# 9. 动态阈值

V1 可以先使用固定阈值，但代码结构必须允许 V1.1 改为：

```text
当前波动 / 股票自身历史波动
```

例如：

```text
z-score
ATR
realized volatility
```

原因很简单：

TLT 2% 和 CRWV 2% 根本不是同一种事情。

固定阈值只能作为第一版启动方案。

---

# 10. 新闻获取流程

检测到：

```text
LITE +5.1% / 5min
```

系统进入：

```text
NewsInvestigator
```

执行：

### Step 1

搜索：

```text
LITE
```

### Step 2

搜索：

```text
Lumentum
```

如果两次结果高度重复，只保留一份。

### Step 3

获取华尔街见闻最近：

```text
60～120 分钟
```

### Step 4

合并成统一：

```python
NewsItem
```

---

# 11. NewsItem 标准模型

```python
class NewsItem:
    id: str
    source: str
    title: str
    url: str | None
    published_at: datetime
    related_symbols: list[str]
    provider: str
    category: str | None
    raw_text: str | None
```

所有 Provider 输出都转成这个模型。

---

# 12. 新闻去重

同一事件常见：

```text
Reuters
Benzinga
Moomoo
Barron's
华尔街见闻
```

标题不同但内容相同。

V1 实现两层：

### 精确去重

```text
normalized title hash
URL
provider article id
```

### 模糊去重

标题：

- 转小写
- 去 ticker
- 去符号
- 去常见模板词
- SequenceMatcher / RapidFuzz

例如 similarity：

```text
> 0.82
```

视为同一事件候选。

不要把模型调用浪费在明显重复标题上。

---

# 13. 新闻相关性排序

V1 不需要复杂 ML。

使用规则排序。

内部可以计算 relevance，但 UI 不显示数字分。

考虑：

```text
新闻发布时间距离异动时间
是否直接包含 ticker
是否直接包含公司名
related_securities 是否包含目标股票
来源质量
是否出现合同 / 财报 / 指引 / 收购等事件词
是否有多个来源交叉验证
是否属于目标股票同行 / 客户 / 供应商
```

例如：

```python
relevance =
    direct_symbol
    + company_name_match
    + time_proximity
    + related_security
    + source_quality
    + corroboration
```

数字只用于排序。

不要在 UI 显示“新闻相关性 87 分”这种看起来精确、其实只是我们自己拍脑袋的数字。

---

# 14. 催化类型

系统最终必须给每次异动一个类型。

```text
DIRECT
INDIRECT
MACRO
TRADING
UNKNOWN
```

含义：

### DIRECT

公司本身事件。

例如：

```text
财报
指引
合同
并购
FDA
回购
融资
管理层变化
```

### INDIRECT

相关公司 / 客户 / 供应商 / 行业事件。

例如：

```text
Verizon + Corning 光纤协议
↓
LITE / COHR 光通信板块上涨
```

必须明确：

**LITE 并不是合同签约方。**

### MACRO

例如：

```text
利率
美元
CPI
Fed
油价
BTC
关税
出口限制
```

### TRADING

找不到明确基本面新闻，但出现：

```text
板块 squeeze
高空头
期权驱动
突破
rotation
```

V1 可以标记，但不用过度解释。

### UNKNOWN

没有足够证据。

必须允许显示：

> 暂未找到明确新催化。

宁可不知道，也不能编。

---

# 15. 产业链关联 V1 Lite

完整知识图谱放到 V2。

但 V1 必须有一个简单：

```text
config/relations.yaml
```

示例：

```yaml
optical_networking:
  symbols:
    - LITE
    - COHR
    - AAOI
    - GLW
    - MRVL
  keywords:
    - optical
    - fiber
    - photonics
    - transceiver
    - data center interconnect

ai_infrastructure:
  symbols:
    - CRWV
    - NBIS
    - VRT
    - ETN
    - VST
  keywords:
    - ai infrastructure
    - data center
    - hyperscaler
    - power
```

同时建立简单关系：

```yaml
GLW:
  peers:
    - LITE
    - COHR
    - AAOI

LITE:
  peers:
    - COHR
    - AAOI
    - GLW
```

用途：

当 LITE 异动，却没有 LITE 自己的重大新闻时：

系统可以检查：

```text
同行
客户
供应商
所属主题
```

最近是否发生重大事件。

这就是 V1 从普通新闻搜索器升级为“事件解释器”的关键。

---

# 16. Event Builder

创建：

```text
MarketEventBuilder
```

输入：

```text
MoveEvent
NewsItems
Relations
```

输出：

```python
MarketEvent(
    symbol="LITE",
    direction="up",
    price_change=11.5,
    catalyst_type="INDIRECT",
    headline="Verizon–Corning 光纤协议带动光通信板块",
    explanation="...",
    evidence=[...],
    created_at=...
)
```

---

# 17. AI 解释层

V1 AI 必须是可选模块。

接口：

```python
class ExplanationProvider:
    async def explain(
        move_event,
        candidate_news,
        relations
    ) -> CatalystExplanation:
        ...
```

如果没有配置模型 API：

系统仍然使用模板输出。

例如：

```text
LITE 当前上涨 11.5%。

近期没有发现 Lumentum 自身重大公告。
同期 Verizon 与 Corning 宣布大型光纤合作，
LITE、COHR 等光通信公司同步上涨。

当前更符合行业映射 / sympathy move，
而不是 Lumentum 自身获得该合同。
```

AI 的任务只允许：

- 压缩信息
- 解释关系
- 判断证据强弱
- 生成自然语言

禁止：

- 自己发明新闻
- 补充没有来源的数字
- 把相关性说成因果

---

# 18. Web 首页

首页不要做成传统新闻瀑布流。

默认：

# Moving Now

卡片示例：

```text
LITE
$982.85   +11.53%

光通信板块受 Verizon–Corning 光纤协议带动

间接催化
12:06 PM

Reuters · Moomoo · 华尔街见闻

[查看原因]
```

另一种：

```text
CRWV
+12.49%

AI Infrastructure 板块走强
目前没有发现 CoreWeave 自身同等级新公告

可能为行业/交易驱动

[查看原因]
```

未知：

```text
XYZ
+8.1%

暂未找到明确新催化

正在关注：
Moomoo / 华尔街见闻

[查看新闻]
```

---

# 19. 股票详情页

点击 ticker：

```text
LITE +11.53%

为什么上涨？
--------------------------------
Verizon 与 Corning 宣布大型光纤协议，
市场将其解读为 AI / broadband 光纤需求继续增强。

LITE 并非合同签约方。
本次上涨更可能属于光通信板块映射。

时间线
--------------------------------
09:42  LITE 开始加速
09:47  +3.2%
09:51  +5.4%

相关新闻
--------------------------------
1. Verizon / Corning ...
2. Reuters ...
3. Moomoo ...
```

只展示最相关 3～5 条。

不是把 40 条标题砸到用户脸上。

---

# 20. 页面结构

V1 只做：

```text
/
  Moving Now

/watchlist
  自选股
  当前行情
  今日涨跌

/event/:id
  异动原因
  新闻证据
  时间线

/settings
  自选股
  异动阈值
  Push 开关
  数据源状态
```

移动端优先。

---

# 21. 实时通信

后端：

```text
/ws/events
```

新 MarketEvent 创建时：

```json
{
  "type": "market_event",
  "event": {}
}
```

前端收到后立即：

```text
新增卡片
更新 ticker
弹出 toast
必要时触发浏览器通知
```

无需前端每 5 秒轮询。

---

# 22. Push 通知

V1 使用 PWA Web Push。

通知触发条件：

```text
发生新 MoveEvent
+
找到 HIGH QUALITY 新催化
```

或者：

```text
涨跌幅达到更高阈值
```

例：

```text
LITE +7.2%
光通信板块突发异动

Verizon–Corning 宣布大型 AI / broadband 光纤协议。
LITE 属于行业映射，并非合同签约方。
```

Push 点击：

```text
/event/{event_id}
```

---

# 23. Push 降噪

必须实现：

### 同 ticker 冷却

例如：

```text
20 分钟
```

### 同事件去重

同一事件：

```text
Reuters
Benzinga
Moomoo
```

只通知一次。

### 新证据升级

如果第一次：

```text
疑似行业异动
```

之后出现官方确认：

允许再推一次：

```text
原因已确认
```

### 普通新闻不推

“分析师维持评级”“某媒体重复旧消息”等不主动 Push。

---

# 24. 数据库

V1 SQLite 足够。

建议表：

```text
symbols
quotes
move_events
news_items
event_news
market_events
notifications
provider_status
```

## symbols

```text
symbol
name
enabled
groups
aliases
```

## move_events

```text
id
symbol
detected_at
price
change_day
change_1m
change_5m
change_15m
move_type
```

## news_items

```text
id
provider
source
title
url
published_at
related_symbols
content_hash
```

## market_events

```text
id
symbol
move_event_id
catalyst_type
headline
explanation
created_at
updated_at
```

---

# 25. 时间处理

这是金融项目，时间不能乱。

数据库统一：

```text
UTC
```

行情原始时间保留来源时区。

UI 默认显示：

```text
America/Los_Angeles
```

事件详情可以额外显示：

```text
ET / PT
```

不要在代码里直接手工减 3 小时。

---

# 26. Rate Limiter

Moomoo Search News 必须实现集中限流。

例如：

```python
class MoomooNewsRateLimiter:
    max_requests = 10
    window_seconds = 30
```

所有新闻查询走同一个 limiter。

优先级：

```text
大幅异动
>
用户手动查询
>
普通异动
>
后台刷新
```

如果同时 NVDA / LITE / CRWV / NBIS 全部异动：

不能 80 个 ticker 一起抢接口。

使用：

```text
asyncio.PriorityQueue
```

---

# 27. 新闻调查队列

结构：

```text
MoveDetector
      ↓
InvestigationQueue
      ↓
NewsInvestigator Worker
      ↓
MarketEventBuilder
```

任务：

```python
InvestigationTask(
    symbol="LITE",
    priority=1,
    trigger=move_event
)
```

同时设置：

```text
max_concurrent = 2～3
```

避免接口被打爆。

---

# 28. 服务健康监控

/settings 中显示：

```text
Moomoo OpenD        Connected
Moomoo Quotes       Receiving
Moomoo News         OK
WallstreetCN        OK
WebSocket           OK
Push                Enabled
Last Quote          12:21:33
Last News Fetch     12:20:58
```

如果 OpenD 断开：

```text
自动 reconnect
```

并记录日志。

---

# 29. 日志

使用 Python logging / structlog。

至少保存：

```text
app.log
provider.log
error.log
```

日志必须包含：

```text
timestamp
component
symbol
event_id
provider
message
```

禁止把：

```text
API key
cookie
token
password
```

写日志。

---

# 30. 建议目录结构

```text
market-news-radar/
│
├─ backend/
│  ├─ app/
│  │  ├─ main.py
│  │  │
│  │  ├─ api/
│  │  │  ├─ events.py
│  │  │  ├─ watchlist.py
│  │  │  ├─ settings.py
│  │  │  └─ websocket.py
│  │  │
│  │  ├─ providers/
│  │  │  ├─ base.py
│  │  │  ├─ moomoo_quotes.py
│  │  │  ├─ moomoo_news.py
│  │  │  └─ wallstreetcn.py
│  │  │
│  │  ├─ services/
│  │  │  ├─ quote_service.py
│  │  │  ├─ move_detector.py
│  │  │  ├─ investigation_queue.py
│  │  │  ├─ news_ranker.py
│  │  │  ├─ news_deduper.py
│  │  │  ├─ relation_resolver.py
│  │  │  ├─ event_builder.py
│  │  │  ├─ explanation.py
│  │  │  └─ notification_service.py
│  │  │
│  │  ├─ models/
│  │  │  ├─ symbol.py
│  │  │  ├─ quote.py
│  │  │  ├─ news.py
│  │  │  └─ event.py
│  │  │
│  │  ├─ db/
│  │  │  ├─ database.py
│  │  │  └─ migrations/
│  │  │
│  │  └─ core/
│  │     ├─ config.py
│  │     ├─ logging.py
│  │     └─ time.py
│  │
│  ├─ tests/
│  ├─ requirements.txt
│  └─ .env.example
│
├─ frontend/
│  ├─ app/
│  ├─ components/
│  ├─ lib/
│  ├─ public/
│  └─ package.json
│
├─ config/
│  ├─ watchlist.yaml
│  ├─ relations.yaml
│  └─ detection.yaml
│
├─ data/
│  └─ market.db
│
├─ docs/
│  ├─ architecture.md
│  └─ providers.md
│
├─ scripts/
│  ├─ test_moomoo.py
│  └─ seed_watchlist.py
│
├─ .gitignore
├─ README.md
└─ PROJECT_PLAN.md
```

---

# 31. API 设计

## REST

```text
GET /api/health

GET /api/watchlist
POST /api/watchlist
PATCH /api/watchlist/{symbol}

GET /api/events
GET /api/events/{id}

GET /api/symbols/{symbol}
GET /api/symbols/{symbol}/news

POST /api/symbols/{symbol}/investigate
```

`investigate` 很重要。

用户看到：

```text
LITE +8%
```

即使尚未达到自动检测条件，也可以手动：

```text
“查原因”
```

立即进入最高优先级新闻调查队列。

---

# 32. 第一版开发阶段

## Phase 0：项目骨架

目标：

```text
Backend / Frontend 都能启动
SQLite 可写
配置可读取
```

完成：

- FastAPI
- Next.js
- watchlist.yaml
- settings
- basic logging
- `/api/health`

验收：

```text
localhost 页面打开
/api/health 返回 OK
```

---

## Phase 1：Moomoo 行情接入

目标：

```text
OpenD → Python → Watchlist 实时行情
```

完成：

- OpenD connection
- subscribe
- quote callback
- reconnect
- quote normalization
- WebSocket 推送

验收：

网页能够实时看到：

```text
NVDA
LITE
CRWV
...
```

价格变化。

---

## Phase 2：异动检测

目标：

```text
行情 → MoveEvent
```

完成：

- rolling price buffer
- 1m / 5m / 15m change
- daily change
- configurable thresholds
- cooldown
- MoveEvent persistence

验收：

通过 synthetic quote 测试：

```text
100 → 103 in 5m
```

能够生成一次 MoveEvent。

正常小波动不能反复触发。

---

## Phase 3：Moomoo 新闻

目标：

```text
MoveEvent → Moomoo News
```

完成：

- Search News provider
- company aliases
- 10/30s limiter
- priority queue
- normalization
- persistence
- dedup

验收：

手动：

```text
POST /api/symbols/LITE/investigate
```

能返回 LITE 最新相关新闻。

---

## Phase 4：华尔街见闻

目标：

```text
行业 / 宏观补充
```

完成：

- 7x24 provider
- recent flash cache
- keyword matching
- provider timeout
- provider failure isolation

验收：

WallstreetCN 挂掉：

```text
Moomoo 系统仍正常
```

---

## Phase 5：催化判断

目标：

```text
新闻 → 为什么动
```

完成：

- relevance ranker
- direct / indirect / macro / trading / unknown
- relations.yaml
- evidence selection
- explanation templates
- optional LLM adapter

验收：

构造：

```text
LITE 异动
+
Verizon–Corning 新闻
```

输出必须类似：

```text
行业间接催化。
LITE 并非合同签约方。
```

不能输出：

```text
Verizon 与 Lumentum 签署合同。
```

---

## Phase 6：Moving Now UI

目标：

做出真正能每天使用的页面。

完成：

- mobile-first
- moving cards
- event detail
- timeline
- top news
- source link
- source status
- dark mode

验收：

手机浏览器可顺畅使用。

---

## Phase 7：PWA + Push

完成：

- manifest
- service worker
- installable PWA
- browser push
- cooldown
- duplicate suppression
- event deep link

验收：

Samsung 手机上：

```text
股票发生测试异动
↓
收到 Push
↓
点击
↓
直接进入 Event 页面
```

---

# 33. 测试

必须写单元测试。

重点：

```text
MoveDetector
NewsDeduper
NewsRanker
RateLimiter
RelationResolver
EventBuilder
Cooldown
```

特别测试：

### Test 1

同一新闻来自：

```text
Reuters
Moomoo
Benzinga
```

只能形成一个事件。

### Test 2

LITE 没有直接新闻，但 GLW 有重大光纤合同。

允许：

```text
INDIRECT
```

### Test 3

没有新闻。

结果：

```text
UNKNOWN
```

不能调用模型硬编原因。

### Test 4

接口限流。

30 秒内不得突破 Moomoo 限制。

### Test 5

Provider 崩溃。

WallstreetCN 报错不能让报价流退出。

---

# 34. Codex 开发规则

Codex 必须遵守：

1. 每个 Phase 单独完成、测试、提交，再进入下一阶段。
2. 不一次性生成整个项目。
3. 修改前先检查现有代码，不覆盖已有实现。
4. Moomoo 优先使用官方 OpenAPI，不抓 Moomoo App UI。
5. WallstreetCN 必须封装成可替换 Provider。
6. 不绕过登录、付费墙、验证码或安全机制。
7. 不把 Cookie / Token / Key 提交 Git。
8. API Key 只通过 `.env`。
9. 新闻原因没有证据时返回 UNKNOWN。
10. AI 输出必须绑定 evidence，不允许无来源补充事实。
11. 数据库统一使用 UTC。
12. UI 不展示伪精确的“87 分”“A级信号”。
13. 新闻排名算法可以有内部 score，但不展示。
14. 所有阈值均配置化。
15. 所有外部 Provider 都必须 timeout + retry + exception isolation。
16. 实际调用 Moomoo 的测试和单元测试分离。
17. 单元测试默认使用 mock。
18. 不接入自动交易。
19. 不扩大 V1 范围。
20. 每完成 Phase，更新 README 和 CHANGELOG。

---

# 35. 第一阶段完成定义

V1 可以宣布完成的标准不是“代码很多”。

而是下面这条链真正跑通：

```text
LITE 实时上涨
↓
MoveDetector 发现异动
↓
自动搜索新闻
↓
发现相关行业事件
↓
去重
↓
判断 INDIRECT
↓
生成：
“Verizon–Corning 光纤协议带动光通信板块，
LITE 并非合同签约方”
↓
网页即时出现
↓
Samsung 手机收到 Push
```

并且：

```text
没有明确原因
```

时敢于显示：

```text
暂未找到明确新催化
```

这才是 V1 的正确边界。

---

# 36. V1 成功后再进入 V1.1

V1.1 再考虑：

```text
SEC 8-K / 10-Q / 10-K
公司 Investor Relations
盘前 / 盘后专用规则
ATR / 波动率动态阈值
更多市场数据源
行业同步异动检测
新闻事件 cluster
事件历史库
```

V2 再进入：

```text
完整产业链 Event Graph
板块资金轮动
历史相似事件
事件后的 1h / 1d / 5d 表现
“过去类似事件通常怎么走”
```

但在 V1 之前不要碰这些。

---

# 37. Codex 首个任务

把以下内容直接作为 Codex 第一个任务：

```text
阅读 PROJECT_PLAN.md。

现在只执行 Phase 0，不要提前实现 Phase 1 以后功能。

目标：
1. 创建 backend FastAPI 项目。
2. 创建 frontend Next.js + TypeScript 项目。
3. 创建 config/watchlist.yaml、relations.yaml、detection.yaml。
4. 创建 SQLite 初始化代码。
5. 创建统一 Settings / .env.example。
6. 创建结构化 logging。
7. 实现 GET /api/health。
8. 首页只需要显示 Backend Connected / Disconnected。
9. 添加 backend 与 frontend 的启动说明。
10. 添加最基本测试。

要求：
- Windows 优先。
- 不使用 Docker。
- 不连接真实 Moomoo。
- 不接入 AI。
- 不实现异动检测。
- 不实现新闻。
- 不实现 Push。
- 不扩大范围。

完成后：
1. 运行测试。
2. 启动 backend/frontend 做 smoke test。
3. 报告创建了哪些文件。
4. 报告运行命令。
5. 报告测试结果。
6. 更新 README.md。
7. 停止，不进入 Phase 1。
```

这个任务跑通之后，再让 Codex 开始 Phase 1。
