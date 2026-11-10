# R1 编辑层交付核对

唯一验收依据：`C:/Users/suzix/Downloads/项目MD 备份/MARKET_NEWS_RADAR_EDITORIAL_REFACTOR_PROMPT.md`（R1.0）。

## 已核实起点与范围
- 分支 `codex/phase-c-workspace-r1`，HEAD `84562899f83627f12943eaf1b85b0f1e8b8e7704`，起点工作树干净。
- 用户当前页面 `/news`（3012），是旧四栏新闻页；旧 `MNR-PHASE-C@R2` 不是本编辑重构的 R2。
- 本次开始时无编辑层和开发预览，编辑 R1 未完成。R2 未授权。
- 当前有效任务版本只在 HANDOFF.md 维护；本轮 PM 单写入。

## 实际字段映射与冻结契约
NewsItem 的 id/provider/provider_id/source/title/url/published_at_utc/raw_text/related_symbols/fetched_at_utc 是唯一内容输入。raw_text 是已取得摘要，不冒充全文。历史查询上下文与上游原标签未分别保存，标为未知；related_symbols 是候选 union，不能证明内容相关。没有作者、首发站、事件发生时间或内容更新时间，不补造。

输入为全部启用自选股逐 ticker 的现有 repository 24 小时查询，按 ID 合并候选；每 ticker 处理上限与截断状态显式返回，不改采集端。先同文折叠，再保守事件归组，再选主读物及逐字段证据。事件归组不依赖行情/Incident。

DTO：story_id/derived_key、kind、headline、what_happened、why_read、claims（news_id/field/quote）、article_ids、representative_article_id、article_groups、relations（symbol/type/evidence）、published_at/precision、updated_at=null、quote_context=null。原始记录随响应携带用于展开证据；详情与列表来自同一生成结果。as_of、window、counts、limits、per_symbol 明示；初批最多8件，筛选/展开只改变展示。

任何 claim 必须逐字属于本 Story 内指定 NewsItem 的指定已读取字段，否则拒绝。无可靠提炼退回真实标题/摘要摘录，不调用模型。来源数量不叫独立确认数。同文/事件键独立于推荐文章选择，新增转载不以抓取时间冒充更新。无持久化 Story 历史，仅对同一输入保证确定性。

## 修改白名单
- `backend/app/services/ticker_news_relevance.py`：现有分类器的摘要主语反例修复与证据提取。
- `backend/app/services/editorial.py`：只读编辑编排，复用现有分类器和 repository。
- `backend/app/db/database.py`：既有逐 ticker 查询增加可选 LIMIT，默认 None，旧调用行为不变；不改 schema。
- `backend/app/core/config.py`、`backend/app/api/editorial.py`、`backend/app/main.py`：默认关闭的开发开关及最多一个列表接口，独立只读预览 factory。
- `frontend/preview/editorial.html`：单列开发预览，复用 globals.css；不改正式 Next 页面/导航。
- `scripts/preview-editorial.py`、`backend/tests/test_editorial_r1.py`：快照样板/回归，不启动 Provider。
- 本文、HANDOFF.md、PROJECT_PROGRESS.md：结果和状态。

## 核心验收场景
A：NIO为主体、Tesla仅涨跌对照，原始记录/union保留，TSLA重点与精选均排除。
B：明确Tesla自身新变化，可以入选。
C：具体双公司竞争关系保留内容关系，不按NIO黑名单排除。
真实快照：默认全部自选股、重复折叠、同事件推荐阅读、独立事件分开、每条事实/股票关系可追溯。除此执行权威文档§10回归，虚构fixture显式标识。

## 实施结果、验证及回滚
R1 技术链路及反例修复完成，内容选择/视觉待用户确认；R2 未执行。

### 状态与真实入口
- 当前分支/HEAD 仍是开工基线；本轮为未提交工作树增量，无 push/部署。
- 用户当前四栏页实际路由 `http://127.0.0.1:3012/news`；历史催化卡截图对应 `/events`，都不是新编辑预览。
- R1 HTTP 验收入口 `http://127.0.0.1:8034/dev/editorial`，列表接口 `/api/editorial`。这是独立只读 FastAPI 开发入口，不是 Next 正式导航的新页面。
- 持久离线入口 `.run/editorial-r1/v0.13.0-candidate.4/preview.html`，自包含 HTML/CSS/JS，数据来自实际 `EditorialService.read → build → render_preview`，不是手写假数据。HTTP 与 HTML 使用同一冻结 DTO；筛选和详情不会另取其他版本。
- 临时 HTTP 进程验收后停止；已打开页面的离线筛选仍能操作，重新加载需启动下方命令或在普通浏览器打开 HTML。内置浏览器禁止 file URL，未绕过此限制。
- 重新提供冻结快照 HTTP 入口：`backend/.venv/Scripts/python.exe scripts/preview-editorial.py --serve-frozen .run/editorial-r1/v0.13.0-candidate.4 --port 8034`（前台运行，Ctrl+C 停止）。

### 真实样板与最小修复
- as_of `2026-09-19T01:41:52+00:00`；61 只启用自选股；458 原始记录 → 444 文章组（折叠14条）→ 227 合格 Story → 首批8条；213文章组未选，理由随 DTO 保存。每 ticker 最多读取1001条、处理1000条；这份快照未触顶。上游完整性仍未知。
- 同文样本：`alpaca:61878548` 与 `finnhub:142259275` 同标题折为一个文章组，保留两个真实链接；不是两家独立证实。
- 同事件样本：NASA 合同 `finnhub:142260471 / 142260465 / 142259809` 归一个 Story，推荐 `142260465`；单独的发射延期 `142260469` 不合并。另对同一可转债工具/发行人/金额进行保守归组；金额、对象、年份冲突逐对阻断。
- 反例 `finnhub:142259428` 原标题 NIO Just Dropped 20% in a Month. Is It Time to Sell?；原始摘要只将 Tesla 作为涨跌对照。provider=finnhub，source=Yahoo，related_symbols=[TSLA]；历史上游原标签与 query_symbol 未分别落库，无法还原其各自贡献。
- 根因：旧分类器 `summary[:320]` 出现公司别名即判 DIRECT，未验证公司具体动作；NIO 不在自选股实体表，other_subjects 无法识别它。现有 `/news/ticker/TSLA?view=focus` 仅保留 DIRECT，故误入重点。旧详情 `frontend/lib/news-links.ts::symbolsForNews` 来源是原始 related_symbols 加关联链接，不能证明文章主体。
- 修复只收紧既有分类器摘要分支：要求目标公司自己的具体动作证据，不能以表现对照或单纯提及入选；无 NIO 黑名单。编辑证据出口拒绝短 ticker 普通词及市场综述名单关联；原始 union 不动。
- API 实测：同快照 focus 排除该 ID、all 保留该 ID 和 TSLA union；快照哈希不变。随后仅重启已有8012后端加载分类补丁，3012正式前端未替换。运行中 API 于 `2026-09-19T02:49:13Z` 再次确认排除/保留，沿用 cloud provider 映射。

### 已执行验证
- `PYTHONPATH=backend; backend/.venv/Scripts/python.exe -m pytest backend/tests -q`：327 passed，2条已有依赖弃用警告；包括A/B/C、公平取数、截断、union、重复、不传递归组、冲突、证据错绑、无Incident、日期摘录、默认禁用与安全转义。
- `backend/.venv/Scripts/python.exe -m pip check`：通过。
- `.run/editorial-r1/frontend-check` 隔离复制既有前端后 `npm ci --ignore-scripts --no-audit --no-fund`、lint、预览内联JS `node --check`、`npm run build -- --webpack`：通过；未重建生产 `.next`。Next 构建是旧正式页面回归，R1 HTML 另经实际浏览器交互验收。
- 浏览器：全61只默认、TSLA筛选、清除回全部、展开8→16、样板归组/原始证据、反例前后均已检查。桌面截图已查看；390px DOM宽度未溢出，但工具无法截取移动截图，**不宣称移动端视觉通过**。
- 20条真实候选逐条检查及首8条证据：`.run/editorial-r1/v0.13.0-candidate.4/content-audit.md`；完整输入/输出 `editorial.json`；截图 `desktop-top.png`、`counterexample.png`；冻结 `VERSION.md / SHA256SUMS.txt`。
- 末次补了“被排除的mock行不能掩盖读取截断”边界；最终代码重算与冻结 DTO 完全相同。最终源代码哈希 `.run/editorial-r1/final-source-sha256.json`；原候选源快照哈希保留，不覆盖。测试日志 `.run/editorial-r1/final-pytest.txt`。
- `.run/editorial-r1/api-acceptance.json` 是固定快照实际ticker router；`live-api-acceptance.json` 是重启后运行实例。两者不混为同一时间窗口。

### 明确限制与未完成
- 原字段退回/摘要逐字摘录，不声称全文摘要、自动中文精炼或事实核验。部分上游摘要截断/乱码保持原样。
- 自动归组保守：精确原始标题/发布日期、明确合同、可转债；无法证明的不同标题报道仍可能分开。纯计算层只保证固定输入确定性，不声称跨运行事件历史已持久化。
- 首屏如 ARK/CoreWeave 文章，其摘要只讲基金减持加密资产；股票连接依据真实标题，未伪造CoreWeave业务变化。主读物实用性留给用户看样板确认，不以 tests passed 替代。
- 未新增数据源/模型；未校验全部外链/作者/首发站；未重新审计Coverage。行情、Incident、采集预算、Provider与数据库schema代码未改。
- R2（总览与新闻流合并、正式导航/首页收敛）未开始；OpenNews 未接入。无自动后续任务。

回滚：关闭 `MNR_EDITORIAL_PREVIEW_ENABLED` 即禁用入口；编辑层不写库。只撤销本白名单增量，不触碰原始数据、Provider配置和其他修改。R2需另行授权。

## V3.0 统一返修契约（MNR-JEV-EDITORIAL-V3@R1）

权威任务书：`MARKET_NEWS_RADAR_JEV_EDITORIAL_REFACTOR_V3.md`，SHA256 `6B9E24CD9F4175F46D33DD35BAC38B1CF20B49336F0486E02B30394BA7920A6E`。本轮复用上文已完成的逐 ticker 24 小时读取、关系 union、保守去重/归组、TSLA/NIO 反例、中文显示和开发预览；不重新实现或重复安装。

### 当前缺口与职责

- 当前 `/api/editorial` 已读取 NewsRepository，并以数据库 mtime 和分钟时间窗重算；冻结候选服务则固定 payload。预览 HTML 仍把启动时数据嵌入常量，没有前台 60 秒检查、恢复检查、更新提示和明确同步状态，因此 V3 动态链尚未完成。
- 现有代表稿只偏好更长摘要，可能选择与标题主体不一致的摘要；卡片重复标题/原题/入口；首批仍为 8。这些是普通代码返修，不等待 Jev。
- Jev 实际为独立 `jev-ultrafast 0.1.0` 与全局 `typesafe-ai` Skill；项目后端没有 SDK/客户端，也没有项目级 Jev key。复用现有 HTTPX，不安装 SDK。默认 `off`；`shadow` 只由显式评估命令触发，不接管正式结果。
- PM：编辑语义、动态投影/失效、DTO、Jev 适配器、预算/缓存/校验、真实内容核对和最终验收。D：在 PM 冻结 DTO 后，只修改预览 HTML/JS 与对应 UI 测试，不修改后端语义。

### 允许文件（真实路径 → 理由 → 验证）

- `backend/app/core/config.py`：增加默认 off 的 Jev 与编辑缓存保护配置；配置解析测试。
- `backend/app/services/editorial.py`：修正代表稿、摘要主题对齐、排序及 6 条首批；内容反例测试与真实快照核对。
- `backend/app/api/editorial.py`：当前库动态投影、30 秒内缓存、配置/数据库/时间窗失效、同步诊断及只读 shadow 报告；API 与增量库测试。
- `backend/app/services/editorial_jev.py`：两项有限判断、严格校验、缓存键、预算及故障隔离；纯离线契约测试。
- `backend/tests/test_editorial_r1.py`、`backend/tests/test_editorial_jev.py`：V3 回归、off/shadow/预算/非法响应与更新契约。
- `scripts/evaluate-editorial-jev.py`：仅显式运行的有限旁路评估；默认不调用，不接应用启动/CI。
- `frontend/preview/editorial.html`：D 的动态检查、更新提示、卡片去重复与折叠对照；浏览器验证。
- `scripts/preview-editorial.py`：同时支持当前库动态开发预览和既有冻结证据；CLI/API smoke。
- `EDITORIAL_REFACTOR.md`、`HANDOFF.md`、`PROJECT_PROGRESS.md`、本任务书及一个 D 任务包：唯一状态、证据、边界和交接。

### 固定运行与预算

- `off`：零 Jev 请求；NewsRepository、编辑规则和动态预览照常工作。
- `shadow`：只在显式命令、`external_eval_allowed=true`、凭证存在且预算完整时运行；输出本地 ignored 报告，正式 `/api/editorial` 的筛选、顺序、coverage 和原始记录保持 off 结果。
- 首次真实旁路采用更低保护上限：最多 6 个文章-目标公司对、6 次 HTTP 尝试、18 个问题、并发 1、超时 8 秒、零业务重试、估算费用上限 0.01 美元；任一先到即停止。模型固定 `jev-1.13.0`；实际响应模型与 usage 必须记录。
- 只外发标题、已取得摘要、稳定片段 ID、目标 ticker/公司名/可信别名；不外发凭证、持仓、账户、数据库、项目文件或翻译缓存。缓存写入 `.run/editorial-jev/`，不新增表。

### 核心验收

- 新增/同 ID 摘要修正/24 小时窗口变化能改变 `editorial_revision`；前台可见每 60 秒检查，恢复或联网立即检查，更新不抢滚动位置。
- ARK/CRWV 摘要只有 BTC 时不作为 CRWV 提炼；存在 CRWV 内容片段时才取回。TSLA/NIO 三个既有边界继续通过；代表稿变化不新建事件。
- 默认全部启用自选股、精选首批最多 6 条；每卡一个标题、一段提炼、一个主入口，详细原题/翻译/记录集中折叠。
- Jev off 零请求；shadow 输出只作为未验收对照，非法选项/缺字段/错误 segment/矛盾/超时/限额安全弃权且不阻断页面。
- 固定快照用于回归；当前真实数据库用于动态预览。模拟响应、真实 Jev、真实 Provider 入库和真实页面刷新分开报告。

### 2026-09-21 后端冻结与真实旁路结果

- 后端 DTO 已冻结供 D 的 `frontend/preview/editorial.html` 单文件切片使用；动态入口为 `http://127.0.0.1:8035/dev/editorial`，正式页面和导航未改。cloud 同步已实际启动：运行状态显示同步启用、当前库 24 小时窗口已读到真实内容；Jev 正常运行配置仍为 `off`。
- 规则层修复代表稿选择：同文/同事件内优先标题主体对齐摘要，只有逐字对齐的已取得摘要才进入 `what_happened`。ARK/CRWV 标题但 BTC 摘要只保留标题线索，不将 BTC 摘要冒充 CRWV 提炼。首批从 8 收敛为 6；内容 revision 排除仅抓取时间变化，同 ID 摘要修正会变化。
- 动态 API 用数据库 mtime/size、配置 mtime 和不高于 30 秒的时间桶失效；翻译覆盖层按内容 revision 缓存，避免页面 60 秒检查重复调用 DeepL。Provider 同步时间与文章发布时间分开返回。
- Jev 适配器只发送一篇文章/一个目标公司的原始标题、已取得摘要、稳定片段和可信别名；不发送 provider 标签、原始 related_symbols、旧分类、翻译、数据库或账户数据。Choice/Noul、候选 ID、分布、模型和 usage 均严格校验；矛盾结果弃权，失败不缓存，缓存命中不重复计费。
- 真实旁路在同一 candidate.6 快照上只执行 3 对、3 次 HTTP、9 个独立问题、并发 1、8 秒超时、零重试：ARK/CRWV 返回 `NO_CONTENT_SUPPORT + NONE`，CoreWeave 可转债正例返回 `PRIMARY_SUBJECT + summary:1`，NIO/TSLA 因存在性与片段选择矛盾而弃权。两条成功结果复跑均命中缓存，HTTP 仍为 3。
- 首版适配器在“已返回但结构矛盾”分支遗漏记录该次响应 usage；发现后已补回回归，未为补数字追加第 4 次外部调用。本轮完整尝试/问题/输入字符上限为 3/9/12903；已报告 usage 2959 input + 325 output tokens 是下限，按已报告输入计费约 `$0.00012428`，按全部输入字符作 token 上界约 `$0.00054193`。ignored 报告已明确该审计限制。
- 小样本不足以证明净改善，结论固定为 `insufficient_sample_do_not_enable`；正式筛选、顺序、coverage 和原始数据均未被 Jev 改动。

## 2026-09-19 原范围返修：自动中文翻译

- 用户指出基本中文能力遗漏，本次仅补R1显示层；R2仍未执行。标题、推荐阅读、摘要默认中文，标题下小字保留原文；证据区继续展示原始字段。中文显示作为本项目后续预览的必验项，不能只验收英文数据已出现。
- 复用 `backend/app/api/translate.py` 既有DeepL调用和进程缓存，提取共享函数；`services/editorial_translation.py` 只加翻译覆盖层。单段<=500字符、每批<=40段/20000字符，失败停止该轮、明确状态、保留原文；不将失败伪装为已翻译。CLI导出时自动翻译并缓存到ignored `.run/editorial-r1/translation-cache.json`；缓存命中不再调用上游。
- 追加白名单：`backend/app/api/translate.py`、`backend/app/services/editorial_translation.py`、`backend/tests/test_editorial_translation.py`；其余只修改既有R1预览/导出接线。不新增模型、数据源或正式导航。
- 现入口 `.run/editorial-r1/v0.13.0-candidate.5/preview.html`，父版candidate.4原封保留；DeepL真实返回669/669段成功。去掉translation附加字段后，整个DTO与candidate.4一致，事实/归组/TSLA排除不变。
- 运行 `pytest backend/tests/test_editorial_translation.py backend/tests/test_m9_translation.py backend/tests/test_editorial_r1.py -q`：43 passed。预览JS `node --check`通过。浏览器实际检查中文首屏、原标题小字、展开8→16后仍为中文；截图 `desktop-zh.png`。正式Next页面未改，复用之前隔离build验证。
- 临时8034验收服务已关闭；离线HTML包含全部译文，无需翻译服务器。冻结HTTP重开命令沿用上节，但目录改为candidate.5。

## 2026-09-19 R1 预览分组中文名称

- 用户指出分组下拉仍显示内部 ID。当前 `v0.13.0-candidate.6` 直接读取 `config/watchlist.yaml` 已有的七组中文名称；选项值仍是原 ID，筛选逻辑未变。父版 candidate.5 保留。
- 同一冻结快照 458 条原始记录、444 个文章组、227 个 Story 未变；除新增 `group_labels` 映射外，导出 DTO 与 candidate.5 一致。39 项编辑与翻译定向测试通过；浏览器确认七组选项均为中文，选择“加密资产”后筛出 7 件内容。
- 持久入口 `.run/editorial-r1/v0.13.0-candidate.6/preview.html`；截图 `group-zh.png`。正式首页及 R2 未动。
