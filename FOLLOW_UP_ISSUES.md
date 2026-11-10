# FOLLOW_UP_ISSUES — M8 发现的超范围问题（本轮只记录，不修）

以下问题都**超出 M8 允许的修改范围**（Backend / DB / Provider / 算法 / 数据口径），或需要 PM 决策，
因此本轮不修，只记录现象、证据与影响，供 PM 后续排队。

| # | 问题 | 证据 | 影响 | 建议（不属本轮） |
|---|---|---|---|---|
| 1 | `GET /api/news` 没有 `since`/分页，只有 `symbol` 与 `limit`（≤200） | `backend/app/api/news.py`；`NEW_WORKSPACE_PLAN.md` §3 | 大量自选股同时出新闻时，前端无法保证取到“全部”历史；工作台只能标注“已加载 N 条” | 增加时间窗口/分页参数（Backend API 变更） |
| 2 | 快讯行的 `related_symbols` 恒为空数组 | `backend/app/providers/wallstreetcn.py`：`related_symbols=[]`；实测 `/api/news` 存在 `related_symbols=[]` 的华尔街见闻行 | “可证明关联自选股”的计数对快讯偏低；按 ticker 过滤时快讯不会出现在该 ticker 下（除非它被某次调查作为 evidence 引用） | 在 Provider 或调查落库时补上关联 symbol（业务口径变更） |
| 3 | fixture/mock 路径的快讯 ID 由 `provider|normalized_title|published_at` 生成 | `smoke-evidence/m8-api-audit.py` 输出：同一标题产生两条 `sha256:` 不同 ID 的记录 | 仅影响 mock/fixture 数据观感（出现近似重复行）；生产 flash 走 canonical URL 去重，不受影响 | 若希望 fixture 也稳定，可在 fixture 内固定 `published_at` |
| 4 | `category` 语义不稳定 | Moomoo 路径取 `news_sub_type`（`backend/app/models/news.py`），mock fixture 用 `EARNINGS/宏观` 等自由字符串 | 不能作为筛选/标签契约 → M8 隐藏该字段 | 定义分类枚举与映射表 |
| 5 | `provider` 不能作为“快讯/搜索”类别契约 | mock 模式实测：快讯行 `provider=wallstreetcn`，而 `flash.provider=mock_flash`（`smoke-evidence/m8-api-audit.json`） | 无法实现可信的 `快讯` Tab → M8 不做该 Tab | 契约级 `news_channel` 字段 |
| 6 | NewsItem 与 Incident 无直接关系 | `incidents` 表只有 symbol/direction/时间窗口，没有 news 关联（`backend/app/db/database.py`） | 无法实现 `调查中` 新闻筛选；Incident 只能作为独立对象展示 | 新增 Incident↔NewsItem 关系表（DB 变更） |
| 7 | `market_session` 常为 `UNKNOWN` | `smoke-evidence/m8-api-audit.json` 行情样本 | 无法可靠标注盘前/盘中/盘后 → M8 不展示该枚举 | Provider 会话契约 |
| 8 | NewsItem 源缺失时后端写入内部占位 `unknown` | 实测：`source="unknown"`（`smoke-evidence/m8-api-smoke.json`） | 前端必须把它显示为“未知来源”，否则会暴露内部占位字符串 | 后端可考虑用空值 + 显式 `source_missing` 语义 |
| 9 | 移动端选中详情依赖 `scrollIntoView`，没有独立返回按钮 | `frontend/components/workspace-shell.tsx` | 小屏用户需要滚动才能看到详情；可读但不够顺手 | 后续可加“返回新闻流”浮动按钮（纯前端改进） |
| 10 | 前端没有测试运行器 | 仓库现状（新增依赖被禁止） | 交互验收只能靠真实浏览器 + DOM/metrics 证据，不能进 CI | 若未来允许测试依赖，可引入轻量组件测试 |

## 未发现但已确认的行为（供 PM 参考）

- `UNKNOWN` / `NO_CATALYST` 的语义未被 UI 改写成“利好/利空/无影响”，只显示“当前没有可证明关联的催化事件”。
- 工作台没有对新闻做任何排序干预：保持 `/api/news` 返回的 `published_at_utc DESC`。
- Incident、CatalystEvent、QuoteState、NewsItem 四类对象在工作台中互不冒充。

---

# M8.1 追加（2026-09-12，无 OpenD Provider 迁移）

以下为 M8.1 实施过程中发现、但**超出本任务允许范围**或需要 PM 决策的问题；本轮只记录，不改实现。

| # | 问题 | 证据 | 影响 | 建议（不属本轮） |
|---|---|---|---|---|
| 11 | `backend/requirements.txt` 未列 `httpx`，而生产路径（WallstreetCN、Alpaca、Finnhub）都依赖它 | `requirements.txt` 只有 5 个包；`requirements.lock.txt` 含 `httpx==0.28.1` | 若按 `requirements.txt` 安装（而非 lock），cloud/wallstreetcn Provider 会在 connect 时报缺少模块并降级为 unavailable | 把 `httpx>=0.27,<1.0` 加入 `requirements.txt`（该文件不在本轮允许范围） |
| 12 | 跨 Provider 去重不是绝对保证 | `services/watchlist_sync.py` 用 canonical URL 只读校验；但若某轮只有另一 Provider 返回同一报道，仍可能落一行不同 `provider` 前缀的记录 | 极端情况下同一报道出现两行（不同来源），不影响事实正确性，但会让“去重”看起来不彻底 | 需要 provider 级文章映射表或 URL 唯一索引（DB 变更）时再处理 |
| 13 | 项目没有可靠的交易日历 | `NormalizedQuote.market_session` 现实多为 `UNKNOWN`（M5 证据）；`services/watchlist_sync.py:pick_interval` 在 UNKNOWN 时使用**常规档单一周期** | 休市期间仍按 120s/300s 轮询，浪费少量配额；不会伪造市场状态 | 引入官方日历（如 Alpaca `/v2/clock`）或本地日历表后即可接入 session 判定 |
| 14 | `last_successful_sync` 不跨重启保留 | 状态是进程内内存（`ProviderStatusRegistry`），重启后为 `null`（显示“本进程尚无成功记录”） | 无法用它做跨备份的增量游标；幂等 upsert 已保证不重复入库 | 若需要精确游标/配额记录，新增 `provider_sync_state` 表（additive migration） |
| 15 | Alpaca 免费/基础档可能有数据延迟 | 官方文档：无实时权限时 `end` 默认至少滞后 15 分钟（`API_LIMITATIONS.md`） | 页面显示“实时”时就数据新鲜度而言是**进程/Provider 健康**，不代表行情/新闻零延迟；本轮未在 UI 标注延迟分钟数 | 真实联调确认套餐延迟后，可在状态页标注“延迟 ≤N 分钟” |
| 16 | 采集证据时曾误把 stub 数据写入默认库（已清理并留备份） | `smoke-evidence/m8-1-db-cleanup.json`：`stub_before=18 → deleted=18 → stub_after=0`，`integrity_check=ok`；备份 `smoke-evidence/m8-1-defaultdb-backup-before-cleanup.db`（gitignored） | 首轮 evidence 采集未显式指定 `-DatabasePath`，导致 18 条 `stub.invalid` fixture 行进入 `data/market.db`；已按 URL 白名单精确删除，其他表（move/market events、incident、catalyst）未受影响（当日 0 行） | 采集脚本已改为**始终**使用 `.run/**` 临时库；后续任何 smoke 都应显式传 `-DatabasePath` |
| 17 | 默认库中仍有历史遗留数据 | `smoke-evidence/m8-1-db-check-before.json`：`news_items=1`（moomoo，2026-09-09）、`move_events=55`、`market_events=55`、`incidents=0`、`catalyst_events=0` | 均为 M1–M7 期间的历史运行数据，本任务未删除、未修改 | 由 PM/用户决定是否清理 |
| 18 | Moomoo Provider 在测试中会真实加载 SDK 线程 | 首轮 `test_m8_1_mode_config.py` 曾用 `create_app(-Mode moomoo)`，导致 SDK 连接 OpenD 并让测试进程无法退出 | 测试若真实连接 OpenD 会挂起；已改为只在工厂层断言接线，不发起连接 | 未来若要有 Moomoo 集成测试，应注入 stub SDK/context |

## M8.1 未发现但已确认的行为（供 PM 参考）

- `cloud` 模式在缺凭证时**不会**回退 mock：`/api/quotes` 12 行全部 `available=false`、`/api/news` 为空，
  状态为 `credentials_missing`（`test_m8_1_mode_config.py`）。
- 单 Provider 失败不影响其他 Provider、REST、WS 与 quote pipeline（`test_m8_1_watchlist_sync.py`）。
- `last_success_at_utc` 只在真实成功时推进；失败只更新 `last_attempt_at_utc` 与 `reason_code`。
- 任何日志/状态都不包含密钥、Authorization 头、带 token 的 URL query（`test_m8_1_cloud_providers.py`）。
