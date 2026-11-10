# NOT_AVAILABLE_YET — M8 当前不存在的能力与诚实 fallback

格式：`缺少能力 | 当前为什么无法实现 | 当前 UI fallback | 将来需要的数据/契约（仅说明，不实现）`

本文件只记录**当前数据/契约下无法实现**的能力，避免把“没有”写成“已完成”。当前 UI 一律选择隐藏、空态或受限提示，**不使用任何占位事实**。

| 缺少能力 | 当前为什么无法实现 | 当前 UI fallback | 将来需要的数据/契约（仅说明，不实现） |
|---|---|---|---|
| Reuters Direct Feed | 未接入 Reuters Provider；`source=Reuters` 只是现有 Provider 返回的媒体名字段 | 若真实 NewsItem 的 `source` 为 `Reuters` 就照实显示来源；没有该行就不出现 | 新增 Reuters 适配器（属 Provider 扩张，本轮禁止） |
| Bloomberg / Benzinga / 其他第三方源 | 同上，未接入 | 同上一行，仅显示 Provider 实际返回的 `source` | 同上 |
| Moomoo 新闻分钟级发布时间 | 真实 Search News 目前只有 `M/D` 精度，后端按既有规则丢弃并标记 `degraded/insufficient_publish_time_precision` | 这些行**不入库、不上屏**；Newsfeed 只显示有可靠时间的条目；若一行只有日期精度则显示真实日期或“时间精度不足” | Moomoo 提供秒级 `publish_time`（或允许可信日期+推测时刻的契约，均需 PM 决策） |
| `summary`（AI/人工摘要） | 后端不存在该字段；`raw_text` 是 Provider 原文，不是摘要 | 新闻详情只展示“来源文本（Provider 原文，未改写）”，空则隐藏模块 | 摘要生成能力与来源标注（属 AI 扩张，本轮禁止） |
| sentiment / importance / impact / 评分 | 数据不存在 | 完全不显示 | 需要新的分析契约与可审计来源 |
| AI explanation（工作台内） | 属 AI 能力扩张 | 只显示现有 CatalystEvent 的 `summary`（后端基于真实 evidence 生成） | 需 PM 决策 |
| `调查中` Tab（新闻流按调查状态筛选） | NewsItem 与 Incident 之间**没有直接关系表**：Incident 只有 symbol/时间窗口，无法精确映射到具体新闻条目 | 不显示该 Tab；Incident 作为**独立对象**出现在 `/moves`、左栏“异动”标记与右栏 ticker 详情（并标注真实 `INVESTIGATING` 状态） | 需要契约级的 Incident↔NewsItem 关系字段 |
| `快讯` Tab（快讯/搜索分类） | `provider` 字段不是稳定的类别契约：mock 模式下快讯行 `provider=wallstreetcn`，而 `/api/news-provider-status.flash.provider=mock_flash`；`category` 语义未稳定 | 不显示该 Tab；快讯作为普通 NewsItem 出现在 `全部`，并显示真实 `source` | 契约级 `news_channel`/`category` 枚举 |
| `category` 标签展示 | `category` 语义不稳定（Moomoo 路径来自 `news_sub_type`，fixture/mock 路径为自由字符串） | 隐藏（`UI_DATA_CONTRACT.md` 标记 NO） | 稳定的分类枚举与映射 |
| `normalized_title` / `provider_id` / `fetched_at_utc` / `source_time_raw` 展示 | 属内部字段，非用户事实；`fetched_at_utc` 冒充发布时间会造假 | 全部隐藏 | 无需（本就应隐藏） |
| 历史全量新闻 | `GET /api/news` 只有 `symbol` 与 `limit`（≤200），没有 `since`/`offset` 分页；前端只能取上限并按 `related_symbols` 关系过滤 | 头部如实标注“已加载 N 条真实新闻”，并声明只过滤**当前已加载内容** | 需要分页/时间窗口参数（属 Backend API 扩张，本轮禁止） |
| 新闻实时推送 | WebSocket 只有 `quote`/`move_event`/`provider_status`/`market_event`/`incident_updated`；新闻只能通过调查完成后的 REST 刷新获得 | 调查完成后由 `incident_updated` 触发 REST 刷新；无推送时保持上次真实数据 | 需要新增 WS 新闻事件契约 |
| 新闻正文全文 | Provider 只提供标题/摘要级文本（华尔街见闻仅公开 live 页，不抓正文） | 详情页只有标题、来源、时间、可选原文链接与 Provider 原文文本 | Provider 正文能力（受条款与范围限制） |
| RVOL / VWAP / HOD / LOD / 图表 | 当前 QuoteState 不提供这些字段 | 不显示 | 需 Provider 契约与产品决策（本轮禁止扩张） |
| 移动端深度重设计 / PWA / Push | 本轮范围外 | 移动端只保证可打开、Newsfeed/Watchlist 可读、导航可用、无横向溢出 | Phase 7（PWA + Web Push），依赖用户与 PM 决策 |
| 真实 Provider 实盘数据证据 | 本轮 D 侧只能使用 mock/脱敏数据，不得登录 OpenD 或访问公网 | 候选截图明确标注为开发 Fixture，非实时市场数据 | PM 保留真实环境验收 |

## 与硬门禁的关系

以上“不做”不是实现缺口，而是本任务的**硬门禁要求**：不得新增 Provider/AI/指标，不得伪造事实。
凡现有 API 无法精确证明的状态，UI 一律隐藏或显示诚实空态，并在本文件记录。
