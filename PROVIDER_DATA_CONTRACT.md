# PROVIDER_DATA_CONTRACT — M8.1 Provider 字段契约（v0.8.0）

格式：`PROVIDER FIELD | INTERNAL FIELD | TYPE | NULLABILITY | TIME PRECISION | FALLBACK | STORAGE/DISPLAY`

规则与 `UI_DATA_CONTRACT.md` 一致：`YES` 可直接使用、`PARTIAL` 存在但受限、`NO` 不存在**必须隐藏/留空**。
**禁止**用本机时间、0、默认字符串或 fixture 填补任何缺失值。字段来源：
`alpaca-py` 官方模型 [alpaca/data/models/news.py](https://github.com/alpacahq/alpaca-py/blob/master/alpaca/data/models/news.py)、
Alpaca 官方 News API 参考（`symbols/start/end/sort/limit/page_token/include_content/exclude_contentless`）、
Finnhub 官方 REST 路径（`/company-news`、`/quote`，[finnhub-python client.py](https://github.com/Finnhub-Stock-API/finnhub-python/blob/master/finnhub/client.py)）。
**真实响应未经本环境验证**（无凭证），凡涉及具体取值/精度/限额的条目一律标 `UNVERIFIED`。

## 1. Alpaca News（主新闻源，`provider=alpaca`）

请求：`GET https://data.alpaca.markets/v1beta1/news`，鉴权头 `APCA-API-KEY-ID` / `APCA-API-SECRET-KEY`
（`UNVERIFIED`：本环境无凭证，未真实调用）。查询参数：`symbols`（多 symbol 逗号分隔）、`start`、`end`、
`sort=desc`、`limit`（≤50）、`page_token`、`include_content=false`、`exclude_contentless=true`。

响应：`{"news": [ {article} ], "next_page_token": str|null}`（`UNVERIFIED` 仅指实际取值，字段名来自官方 SDK 模型）。

| PROVIDER FIELD | INTERNAL FIELD | TYPE | NULLABILITY | TIME PRECISION | FALLBACK | STORAGE/DISPLAY |
|---|---|---|---|---|---|---|
| `news[].id` | `NewsItem.provider_id` + 稳定 id `alpaca:<id>` | int → str | 非空（缺失则整行丢弃） | — | 无；无 id 时用 `providers.news.stable_news_id`（canonical url → 标题哈希） | 存库；**不上屏** |
| `news[].headline` | `NewsItem.title` | str | 非空（空标题丢弃） | — | 无 | 存库；Newsfeed 主标题 |
| `news[].source` | `NewsItem.source` | str | 官方声明必填，仍按空值防御 | — | 空 → 交模型写 `unknown`，UI 显示“未知来源”；**不得**用 `provider` 顶替 | 存库；行内来源 |
| `news[].url` | `NewsItem.url` | str | 可空 | — | 空 → 隐藏原文链接 | 存库；存在才渲染链接 |
| `news[].summary` | `NewsItem.raw_text` | str | 可空（`include_content=false` 时仍返回） | — | 空 → 不渲染“来源文本”模块 | 存库（≤2000 字符截断）；仅详情页标注“Provider 原文” |
| `news[].content` | **不映射** | str | — | — | 不请求/不入库 | 不存储、不展示（防止把正文伪装成 AI 摘要） |
| `news[].created_at` | `NewsItem.published_at_utc` | RFC3339 str | 非空（解析失败丢弃） | 由官方给出（`UNVERIFIED`：是否有实时权限、是否 15 分钟延迟取决于套餐） | 无；**绝不**用 `updated_at`/本机时间顶替 | 存库；Newsfeed 时间列 |
| `news[].updated_at` | 不映射（仅用于日志/排序诊断） | RFC3339 str | 可空 | 同上 | 不展示 | 不存储 |
| `news[].symbols[]` | `NewsItem.related_symbols` | list[str] | 可为空数组（官方 global news 无 symbol） | — | 空数组保持空（UI 不渲染 chips，**不推断 ticker**） | 存库（JSON） |
| `news[].author` | **不映射** | str | — | — | — | 不上屏 |
| `news[].images[]` | **不映射** | list | — | — | — | 不上屏 |
| `next_page_token` | 分页控制（不存储） | str | 可空 | — | 空即结束；轮次内最多 `alpaca_max_pages` 页 | 不存储 |

**错误映射**：401/403 → `credentials_invalid`；429 → `rate_limited`（带 `Retry-After` 时用于冷却）；
5xx → `provider_error`；超时 → `timeout`；缺 key → `credentials_missing`（**不发起请求**）；空 `news` → 成功且 0 条。

## 2. Finnhub Company News（补充新闻源，`provider=finnhub`）

请求：`GET https://api.finnhub.io/api/v1/company-news?symbol=<SYM>&from=YYYY-MM-DD&to=YYYY-MM-DD`，
鉴权用**请求头 `X-Finnhub-Token`**（官方支持），避免 token 出现在 URL/日志/`Referer` 中。

| PROVIDER FIELD | INTERNAL FIELD | TYPE | NULLABILITY | TIME PRECISION | FALLBACK | STORAGE/DISPLAY |
|---|---|---|---|---|---|---|
| `[].id` | `NewsItem.provider_id` + 稳定 id `finnhub:<id>` | int → str | 可空 | — | 无 id → 走既有 `stable_news_id`（url → 标题+时间哈希），不另造第二套去重 | 存库；不上屏 |
| `[].headline` | `NewsItem.title` | str | 非空（空丢弃） | — | 无 | 存库；Newsfeed 标题 |
| `[].datetime` | `NewsItem.published_at_utc` | unix 秒 int | 非空（缺失/非法丢弃） | 秒级 UTC（`UNVERIFIED`：真实覆盖） | 无 | 存库；时间列 |
| `[].source` | `NewsItem.source` | str | 可空 | — | 空 → `unknown` → UI “未知来源” | 存库 |
| `[].url` | `NewsItem.url` | str | 可空 | — | 空 → 隐藏链接 | 存库 |
| `[].summary` | `NewsItem.raw_text` | str | 可空 | — | 空 → 隐藏模块 | 存库（≤2000） |
| `[].category` | `NewsItem.category` | str | 可空 | — | `news_sub_type` 类语义未稳定 → **不上屏** | 存库（供后续契约决策） |
| `[].related` | `NewsItem.related_symbols` | 逗号分隔 str | 可空 | — | 空 → 使用**本次查询的 symbol**（真实查询上下文，非猜测） | 存库 |
| `[].image` | **不映射** | str | — | — | — | 不上屏 |

**错误映射**：401/403 → `credentials_invalid`；429 → `rate_limited`；5xx → `provider_error`；超时 → `timeout`；
缺 key → `credentials_missing`（不发起请求）。

## 3. Finnhub Quote（无 OpenD 行情，`provider=finnhub`）

请求：`GET https://api.finnhub.io/api/v1/quote?symbol=<SYM>`，同样用 `X-Finnhub-Token` 头。

| PROVIDER FIELD | INTERNAL FIELD | TYPE | NULLABILITY | TIME PRECISION | FALLBACK | STORAGE/DISPLAY |
|---|---|---|---|---|---|---|
| `c` | `NormalizedQuote.last_price` | float | 必须 `> 0` | — | `<= 0` / 缺失 → **丢弃该 symbol 本轮值**，保留上一次有效快照，不造 0 | 内存快照 + WS；UI 最新价 |
| `pc` | `NormalizedQuote.prev_close` | float | 可空 | — | `<= 0` → `null`（涨跌幅因此为 `null`） | 内存；UI 涨跌幅 |
| `o` | `NormalizedQuote.open_price` | float | 可空 | — | `<= 0` → `null` | 内存 |
| `h` / `l` | `high_price` / `low_price` | float | 可空 | — | `<= 0` → `null` | 内存 |
| `t` | `source_time_utc` / `source_time_raw` | unix 秒 int | 可空 | 秒级 UTC（`UNVERIFIED`） | 缺失 → `source_time_utc=null`，由 `effective_time_utc` 回退到 `observed_at_utc`（既有语义） | 内存；`observed_at_utc` 仅用于窗口/排序 |
| `d` / `dp` | **不映射** | float | — | — | 不展示（涨跌幅由 `c/pc` 计算，避免双份事实） | 不存储 |
| （无字段） | `volume` / `turnover` | — | 恒 `null` | — | Finnhub `/quote` 不提供 → 保持 `null`，**不写 0** | UI 显示 `—` |
| （无字段） | `market_session` | — | 恒 `"UNKNOWN"` | — | 无可靠 session 证据 → 不猜盘前/盘后 | UI 不展示该枚举 |

**错误映射**：单 symbol 失败/无效（全 0 字段） → 记录并跳过，**不清空其他 symbol 的最后有效状态**；
整轮全部失败 → 该轮抛错 → `QuotePipeline` 转 `unavailable/reconnecting` 并按 1/2/4/8…30s 退避（既有行为）。

## 4. WallstreetCN（flash/宏观补充源，保留现状）

| PROVIDER FIELD | INTERNAL FIELD | TYPE | NULLABILITY | TIME PRECISION | FALLBACK | STORAGE/DISPLAY |
|---|---|---|---|---|---|---|
| live 页 `<a>` 内时间文本 | `published_at_utc` | str→UTC | 必须可解析带时区 | 分钟级；无时区 → `None` | `None` → 丢弃该行（不猜北京时间） | 存库；时间列 |
| 锚文本 | `title` | str | 非空 | — | 空丢弃 | 存库 |
| `href` | `url` | str | 可空 | — | 非 http(s) 则 `null` | 存库 |
| （无字段） | `related_symbols` | — | 恒 `[]` | — | 保持空数组（M8 已按数据契约处理：不据此判断无关） | 存库 |
| （无字段） | `category` | — | 恒 `"快讯"`（现状字符串） | — | 不上屏 | 存库 |
| — | `source` | — | 恒 `"华尔街见闻"` | — | — | 存库 |

安全边界不变：仅固定 `https://wallstreetcn.com/live`、拒绝 3xx、有响应体上限、不抓正文、不带凭证。

## 5. Moomoo（显式可选模式，保留）

| 概念 | INTERNAL FIELD | 说明 |
|---|---|---|
| Search News `publish_time` | `published_at_utc` | 现实只有 `M/D` 精度 → **丢弃 + degraded**（`insufficient_publish_time_precision`），不猜 |
| Search News `related_securities` | `related_symbols` | 现状映射不变 |
| Quote `update_time`（可含毫秒） | `source_time_utc` | 现状按 NY 时区解析；`market_session` 无可靠字段时为 `UNKNOWN` |

`cloud` 模式下 Moomoo **未被选中**：状态为 `selected=false / not_selected`，不构成全局故障、不显示红色降级。

## 6. 内部状态契约（additive，供 API 与 UI）

Provider 运行状态逐项（`/api/news-provider-status` 与 `/api/runtime-status` 同时暴露，旧键保持不变）：

| 字段 | 类型 | 可空 | 语义 |
|---|---|---|---|
| `mode` | str | 否 | 解析后的运行模式：`mock` \| `cloud` \| `moomoo` |
| `providers[].role` | str | 否 | `quote` \| `news_primary` \| `news_supplement` \| `flash` |
| `providers[].provider` | str | 否 | `mock` \| `moomoo` \| `alpaca` \| `finnhub` \| `wallstreetcn` \| `disabled` |
| `providers[].selected` | bool | 否 | 当前模式是否选用该 provider |
| `providers[].configured` | bool | 否 | 凭证/配置是否齐备（不需要凭证的 provider 恒 `true`） |
| `providers[].status` | str | 否 | `starting`\|`connected`\|`ok`\|`degraded`\|`unavailable`\|`credentials_missing`\|`reconnecting`\|`closed`\|`not_selected` |
| `providers[].reason_code` | str | 是 | 稳定原因码：`credentials_missing`\|`credentials_invalid`\|`rate_limited`\|`timeout`\|`provider_error`\|`insufficient_publish_time_precision` |
| `providers[].last_attempt_at_utc` | str | 是 | 最近一次真实尝试的 UTC 时间（失败也更新） |
| `providers[].last_success_at_utc` | str | 是 | **仅真实成功时更新**；失败、跳过、降级都不更新 |
| `providers[].last_error` | str | 是 | 可诊断文本；**不含密钥、Authorization 头、正文、带 token 的 query** |
| `providers[].stale` | bool | 否 | `last_success_at_utc` 超过 `stale_after_seconds`（或从未成功但已选中） |
| `providers[].limited` | bool | 否 | 本轮被限流/降级/部分符号失败等受限状态 |

UI 语义（`frontend`）：只有 `mode != mock` 且所有 `selected` provider 的 `status ∈ {connected, ok}` 且 `stale=false`
才显示“● 实时”；`credentials_missing` → “未配置数据源凭证”；`mock` → “开发 Mock 数据”；部分失败 → “数据部分受限”。
