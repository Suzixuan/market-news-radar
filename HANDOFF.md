# Market News Radar — HANDOFF

## 2026-11-13 21:45 事实核验与纠错闭环（当前）

- 用户抽查 ORCL「160 亿美元/GW」通知不合格，指出三个上游缺陷：旧事实当新事实、示例经济模型当新合同、成本加成推导错误。按此建闭环：
  - **事实规则**（`0.28.32`）：payload prompt 加「媒体复述旧披露不算新事实 / 单位经济模型不是合同 / 成本加成维持毛利率是转嫁有效 / 声称缺指标前先查已有披露」；`previous_facts` 带首次观察日期。
  - **独立审查**（`0.28.33`）：`independent_review.py` 第二道模型重读原文，逐项挑错并给原文证据；只改发不发（downgrade→SILENT，needs_evidence→REVIEW_PENDING）。
  - **纠错记忆**（`0.28.34`）：`judgement_log` + `fact_verification` 两表，保存原判断、审查结论、事实结构化记录。
- 六条真实案例验收：ORCL、CRWV 股价播报、TSLA 合并传闻、META 绿钢协议被纠正；QCOM 数据中心战略、LRCX 设备销售保持正确。证据：`operations/recall-fix-20261112/ACCEPTANCE_2026-11-13.md`。
- 成本：审查仅对 BREAKING 触发，约 700 token/次，每天增量 1–2 元。
- 边界：`fact_verification` 的金额/单位字段暂空；人工标注未做统计面板；生产发送与历史消息保持冻结。

## 2026-11-13 17:40 AI Engine 五步 + 外部校准（当前）

- 用户给出 2026-10-19 的 AI Engine 原始设计，指出当前实现只是「AI 写文案」。按该设计分五步落地：
  1. **事件聚合**（`0.28.26`）：同事件跨标的去重，标题相似度 ≥0.40 + 12h 窗口，规则/AI 都管，MATERIAL_UPDATE 豁免；实测拦下 15 条重复。
  2. **AI 宽入口**（`0.28.28`）：每轮 AI 处理量 1 → 20，规则未命中的候选真正进入模型。
  3. **最新状态**：worker 把 5 条同事件历史（时间+标题）拼入模型上下文，避免分析过时阶段。
  4. **AI 决策权**：规则命中的事实也送模型，规则降级为快速通道。
  5. **判断记忆**：`judgement_review.py` 复盘原判断 vs 后续证据；`label_notice.py` 五类人工标注存 `operations/calibration/LABELS.json`。
- 外部校准（用户提议）：`daily_calibration.py` 用 moomoo 热榜（`get_hot_list`）作金标准，对比 24h 推送，输出漏报清单；`theme_digest.py` 做主题聚合（TTE-lite，六主题+方向倾向）。两脚本已注册每日 08:00/08:10 计划任务。
- 首次校准结果：热门 10 只、命中 8、2 个「漏报」均为榜单/评论类（MU、SOXL），判断正确。
- 本轮踩坑与修复：`PolicyOutcome` 局部 import 遮蔽、`deepseek_adapter` 的 `async def` 与下一行拼接、worker 缺 `import logging`——三次都导致 worker 崩溃。新增 `preflight_smoke.py`（13 模块导入 + adapter 解析），发布前必须跑。
- 已知边界：`REVIEW_PENDING` 积压随新源流量增长（800+），清理脚本需分批跑；TTE 仍是统计版，未做跨事件推理。

## 2026-11-13 02:05 交易员四段文案 + AI 放行链路打通（当前）

- 用户要求按交易员视角写通知（发生了什么/为什么重要/几种可能/注意），说人话、禁术语、必须有"不等于"边界、推演带证伪条件，并给出九条判断契约（逐层举证、重要≠可交易、不许凑情景、分层预算、失败样本验收）。
- 实测（直连 API，6 条真实新闻）：延迟 5.5–8.5 秒，843–1,192 token（均约 950），system prompt 缓存命中 256 token。按 2000 条/日推算约 190 万 token。
- 实现：`deepseek_adapter.SINGLE_EVENT_PROMPT` 改为四段写作规则 + 禁用词表 + 强制"不等于"句 + 标题级事件判 BREAKING；`_render_ai_notice` 输出四段模板；`review_breaking` 对 `analysis_mode='ai'` 且带 uncertainty/new_fact 的决策放行（无 canonical fact 也可发）；修复 fact=None 时访问 `fact.quote` 的崩溃。预算 2000 次 / 250 万 token/日。
- 上线链：`.28.14`（四段）→ `.28.15`（AI 放行）→ `.28.16`（标题级行动判 BREAKING）→ `.28.17`（None 保护），当前生产 `0.28.17-ai-none-guard.1`。真实样例：Nvidia CEO 辞职那条渲染出完整四段，含"不等于"边界与证伪条件。
- 数据侧：Alpaca/Finnhub 凭据已补，三个源恢复（10 分钟入库 67 条，约为之前的 5 倍）。worker 重启后 AI 正常判定；积压约 398 条待核需跑 `operations/recall-fix-20261112/cleanup_pending.py` 才会重判（默认只处理新文章）。
- 未完成：分层（L0 规则预筛 / L1 轻量判断 / L2 深度分析）尚未实现，当前每条候选都走同一 prompt；失败样本验收（9 类）未建立；规则路径（rule_fallback）仍是固定模板，未接 AI 文案。

## 2026-11-12 23:55 开启 AI 判断（当前）

- 用户要求开 AI。发现三处阻塞：`resolve_ai_adapter` **从未注册任何 provider 工厂**（开了只会回 `ai_provider_adapter_not_installed`）；`launch.py` 里硬断言 `not settings.ai_enabled`（一开 AI worker 就崩）；`connect()` 无 `busy_timeout`，backend 写入时 worker 启动报 `database is locked`。分别在 `64a33ad`（注册 deepseek 工厂）、`7ff18b2`（连接等待 30 秒）、以及 launch.py 断言修正中处理。
- 配置：`MNR_AI_ENABLED/MNR_AI_EVALUATION_ENABLED=true`，provider `deepseek`，model `deepseek-flash`（适配器只认这一个），每日上限 **300 次 / 80 万 token**，超时 20 秒、并发 1。key 由用户在 `private/runtime.env` 自行填写，未进入仓库或对话。
- 上线 `0.28.13-db-lock-fix.1`/`7ff18b2`。实测 AI 已真实调用：worker 侧对宏观表态/期货播报判 SILENT、对评论判 REVIEW_PENDING，判断理由合理。用 AI 重评 109 条积压（脚本 `operations/recall-fix-20261112/`，消耗约 175 次调用/6 万 token）。
- 注意：备份/重评脚本必须显式带 AI 环境变量，否则跑在 AI 关闭状态（本轮踩过）。
- 仍待：AI prompt 偏保守（要求"事实充分"才 BREAKING），对只有标题的文章倾向 REVIEW_PENDING；后续可调成"标题即完整事件时判 BREAKING 并标注不确定性"，需观察误报。

## 2026-11-12 22:05 线索三段式 + 降噪分流（当前）

- 用户给出 TSM 事实通知样例，要求线索消息同格式。新增 `backend/app/alerts/lead_prose.py`：按 rule_id 提供 `大白话／潜在影响（推断）／后续推演` 三段，另含噪音分类。`_render_lead_notice` 改为「据{source}报道：原文标题 → 三段 → 初步提示 → 来源日期/首次入库/来源」，不再输出空简析。
- 降噪分流：`policy.evaluate` 在 REVIEW_PENDING 且无可用事实时，对 `analyst_rating / options_activity / insider_filing / price_move / listing_notice` 直接判 `SILENT noise:*`，不再堆进待核。
- 上线 `0.28.11-prose-noise-fix.1`/`32e6a65`；重评 122 条待核：49 条转 SILENT、73 条保留（55 无正文、17 动作阶段未识别、1 filing）。本轮 0 新增发送（4 条已在上一轮发出）。测试 10 失败/88 通过，失败集与基线一致。
- 仍待：中文涨跌/评级（"Buy Call"）/产品发布/宏观期货等中文噪音尚未全覆盖；55 条无正文的源限制未解；线索事实句仍是原文标题，未做中文摘要（AI 关闭）。

## 2026-11-12 22:00 接手哨兵推送：三处真bug修复并实发4条（当前）

- 用户要求接手继续优化哨兵推送（及时、大白话、初步不怕错、暂不上AI）。诊断109条待核：大部分是评级/期权/内部人交易噪音，但发现三处真缺口：
  1. `rules.py` 缺写法：`Nebius Lowers FY Outlook`（outlook 前直接跟 lowers 不在表内）、`Board to Oust CEO`（oust/exit 不在表内）、`Bond Issuance/Roadshow`（financing 不认），导入 `5a9281f`；
  2. `worker.persist_outcome` 对 `_recovery_time_state=='unknown'` 一律打回 REVIEW_PENDING，而 moomoo 只有日期精度、区间跨恢复起点 → **全部 moomoo 新闻永久待核**；改为「入库时间晚于恢复起点则放行，只标日期不确定」，`99e44c7`；
  3. `fallback_decision` 的 `why_it_matters_zh` 被清成空串，线索消息没有简析；恢复为 rule.reason_zh，`5ee9e45`。
- 已上线 `0.28.10-lead-analysis-fix.1`（releases 目录 + deployment.json，backend/worker 重启并核验），运行时 API 版本一致。用 `operations/recall-fix-20261112/reeval_pending.py --execute` 重评待核，实发 4 条：GOOG 发债（msg173）、NVDA 考虑罢免CEO（msg174）、NBIS Q3 EPS 超预期（msg175）、NBIS 下调全年指引（msg176），全部 accepted、attempts=1。
- 已发这4条是修复前的模板（无简析）；新代码渲染已验证带「简析」。未自动重发历史、未改历史消息、未开AI/新来源。测试：tg4+breaking 10失败/71通过，与 HEAD 基线完全一致。
- 剩余：评级/期权/Form4/涨跌播报仍进待核（未做降噪分流）；同事件多源仍可能重复；真实手机实收待用户确认。

## 2026-11-12 18:11 TSM实发后交接（当前）

- 用户批准83e1c5a及一条TSM补报后，已上线v0.28.7-employee-disclosure-fix.1，191文件校验一致，原任务及新worker租约有效；888未变BASELINE及NVDA UNKNOWN保留。未开AI/新来源或批量复评。
- TSM原outbox 6cb3a734...状态accepted，attempts1、message_id170、accepted10:11:44Z；审批正文逐字一致。使用原TelegramSender默认客户端，未重复NVDA脚本显式transport绕过代理的错误。手机实收未单独正式确认，不重发该条。
- SPCX星链盲例仍未修复，不宣布全产品通过；新入库NVDA材料多为同一治理事件的市场反应，无新罢免完成事实，不能为增加条数放行。实际证据D:/MarketNewsRadar/operations/no-push-20261112-1753/RESULT.md及deployment-83e1c5a/VERIFIED.json；rollback-tsm.ps1仅恢复529运行包、保留真实库/账本。

## 2026-11-12 17:53 无推送根因返修（本地，未上线）

- 生产仍529efe4/live；无新outbox，而非发送限额或停机。34待核为26缺正文、8动作/阶段未识别，日期边界不是这批的直接原因。NVDA用户确认未收到，UNKNOWN仍禁止重试。
- TSM /3198908有完整公司确认/供应商范围/自身未被侵证据的正文却fact=null，已补最小本地解析与分析、未核实声称不触发增量、否认/更正不误认为确认；按原链真实冻结输入模拟0→1，重复0，33其他待核动作不变。149相关验证，非产品验收；既有SPCX星链别名及时序盲例仍失败，不在本次候选中假称修复。
- 本地证据与完整程序通知D:/MarketNewsRadar/operations/no-push-20261112-1753/RESULT.md及after-final/TELEGRAM_PREVIEW.md。生产未改、未新请求/AI/实发。若批准上线，默认仅未来新到/更新新闻；TSM已有待核需另明确允许最多1次重评/延迟补报，不能以此批量重置历史或重试NVDA。

## 2026-11-12 529efe4上线交接（当前）

- 当前生产v0.28.6-recall-boundary-fix.1/529efe4，后端与原worker任务已运行，API版本、运行包190文件哈希、单worker租约和新增真实WSCN处理已实核。仅部署获准融资/日期修复，未改其他开关。
- 886条未变版本BASELINE全部保留；恢复起点和delivery-control字节不变；UNKNOWN行及attempts=1未改。用户明确NVDA手机未收到，不得把这次上线批准理解为重发授权。未新发测试/历史消息，0付费AI及手动来源请求。
- 部署初次worker被旧owner遗留租约拦截；核实旧PID已不存在后精确释放该owner租约，新worker取得新有效租约。没有关掉单实例保护或缩短TTL。保留首次失败日志。
- 运行证据D:/MarketNewsRadar/operations/systemic-recall-audit-20261112/deployment-529efe4/VERIFIED.json；备份目录同处，含原任务、配置及SQLite快照。回滚脚本上级rollback-529efe4.ps1，只切回b53不还原旧数据库。重大新事件真实API/手机送达仍未验证，禁止写成全部通知能力验收通过。

## 2026-11-12 重大漏报系统复核（当前）

- 实际运行b53f5b1/v0.28.5-governance-fix.1，D盘runtime与原任务静默启动；固定恢复起点的时刻未改变。已核验新worker处理新增真实WSCN材料，不宣称重大通知时效通过。
- NVDA一次补报原outbox abfd85d7...结果delivery_unknown、attempts=1、无回执；不得重新执行one-case脚本或自动重试。手机确认仍待用户。脚本首次显式HTTP transport绕过环境代理，已修脚本，不把UNKNOWN当确定失败。
- 融资计划/日期边界为新增本地候选，未部署：精确公司/动作/金额上下限/计划阶段；金额等值去重；日期区间与具体时间缺口退出；旧BASELINE不重置、历史不批量补发。162相关定向验证，保留1项既有依赖警告，不代替产品验收。
- 完整证据D:/MarketNewsRadar/operations/systemic-recall-audit-20261112/RESULT.md、SYSTEMIC_FINDINGS.json、RUNTIME_AFTER_B53.json；b53回滚脚本在邻近nvda-governance-audit-20261112/rollback-b53.ps1，保留数据及UNKNOWN。新增候选需统一上线批准，不增加AI/新闻请求/测试消息。

## 2026-11-12 推送运行恢复（用户后续明确批准）

- 已实际上线D盘v0.28.4-event-value-recovery.2/d49f099；后端与原worker、OpenD守护及故障守护任务入口迁D盘静默运行。Token与数字私聊目标已本机核验，不保存到仓库。
- 用户确认固定恢复起点03:25:13.794713Z（北京时间11:25:13），此前历史只BASELINE入库留审、不自动补发；此后重大新变化正常处理，以后正常离线补采仍保留。不限日额，AI/日报关闭，UNKNOWN不重试。
- Moomoo和华尔街见闻有新版实例成功取得；新增WSCN /3198789确已由新worker判断SILENT/no_watchlist_event_subject。没有通过重放旧闻或测试制造发送回执，当前重大新事件实发/手机送达仍待真实事件验证。
- Alpaca/Finnhub密钥未恢复；源接口仍有瞬态超时，未证明在线P95。专项既有主体分类/原件自主取得等边界保留，不宣称全部问题解决。
- 当前交接/回滚/真实快照：D:/MarketNewsRadar/operations/restart-20261112/RESTORE_HANDOFF.md、RESTORE_RECEIPT.json及rollback.ps1。144相关验证通过；任务定义前后保全，私密文件与数据库不进入Git。

## 2026-11-12 专项交付收口

原任务书12类对抗、6项验收、10项交付已由当前源码和实际证据逐项复核，本轮源码与隔离专项交付完成。最终入口：D:/MNR-Recovery-20261110/special-audit-continued/human-review-fix/FINAL_DELIVERY.md；机器结果FINAL_ACCEPTANCE.json，独立审计FINAL_INDEPENDENT_COMPLETION_AUDIT.md。真人固定7例：无条件正例2/2可通知，条件LRCX不入召回分母；负例4个均无通知，其中2个内部主体分类仍失败。正文模块已按反馈窄改，兼容证明为14/15历史正文逐字一致、LRCX仅来源lead，不能沿用整文件未改说法。sender/guard仍未改变。0新增请求/AI/真实发送/部署；不宣称全类型召回、生产恢复或真实API时效通过，停止扩大工程。

## 2026-11-12 人工标签与已知事实遗漏整改（当前，未部署）

- 已收到用户真人审定：1 QCOM、2 CRWV为正样本；3 LRCX为条件正样本，不计为成功发现漏报；4—7不通知。6、7内部主体误关联仍未修复，不能因未发送判通过。
- 修复已保存原件利用不足：QCOM补入净额39.8亿、计划偿还20亿3.25%旧债、预计交割和11/9落款；CRWV补入调整后营业利润12.75—13.75亿/中值+26%、Q4利息10.5—11.5亿、预计未来三个月90亿客户预付款及押金。事实均绑定输入原句与期间/阶段；NewsItem仍2000字上限，有界原件投影报告缺项/超长，不静默裁剪。
- 保留原中文结构，仅修事实、SEC归属、CRWV延迟措辞、LRCX聚合标签错配；新增事实参与原去重，等值3.250/3.25不重复。15历史场景判断不变，14正文逐字不变，LRCX仅来源lead变化。180相关验证通过，1既有依赖警告；失败中间记录保留，最终TESTS_ACCEPTED.xml。
- 三份对照证明旧代码即使用完整新输入仍漏事实；新候选2条模拟回执、重扫0。不是新盲测或真实发送，隔离首次入库时间不能当生产延迟。指定7组遗漏覆盖已修正，不能外推全文研究完成。
- 交付D:/MNR-Recovery-20261110/special-audit-continued/human-review-fix/BEFORE_AFTER.md、SCOPED_COVERAGE.json、HUMAN_LABELS_20261111.json。LRCX完整原件未在本机取得，“旧授权之外新增”仅真人核实，不伪称程序核实。
- 0新增HTTP/付费AI/真实发送/部署/上传；生产自主原件获取、最新数据库/账本/凭据仍缺。旧“缺真人标签”记录已被本节取代；全产品不宣称通过。回滚本轮本地差异以af65437为基线，生产未改，无生产回滚动作。


## 2026-11-11 完成审计（当前）

- 代码2a8fd80已封存，工作树无其他源码改动；本轮只做完成核对和标签来源纠正，无新增功能/请求/测试/发送。
- 12类对抗、6项验收、10项交付范围见existing-sec-audit/FINAL_REQUIREMENT_AUDIT.md，统一指标在SCOPED_ACCEPTANCE_METRICS.json。生产/自主补查未完成是披露边界，不擅自扩大本轮为上线任务。
- 尚缺任务第九节的真人标注。旧“人工/MANUAL”实际是Agent审阅，不能冒充真人金标准；已保留旧文件/hash并加LABEL_PROVENANCE_CLARIFICATION.json。USER_LABEL_REVIEW.md为7个具体待用户确认标签，未确认不标完成。
- LRCX只证明真实摘录及既有解释路径不退化，原手机历史全文缺失；11个噪声待核非critical，不可称11个重大被卡。未知/失败及未覆盖EUR另列。

## 2026-11-11 正式SEC入口与身份误拒绝修复（当前，未部署）

- 已证实原生产runtime的Provider误要求accession提交者CIK=公司CIK，拒绝合法QCOM代理申报；MRVL425还被表格白名单过滤。现改为顶层公司CIK/ticker核对，保留metadata-only候选，不据文件类型通知。
- main接已有SEC开关；headless传已有持久cursor；SEC复用latest peek/后台有界补采，旧窗挂起不阻塞新条目。默认开关未改变，未迁移任务/恢复发送。
- 保存的真实响应经原Provider/Repository与worker回放：当日5索引0通知；已取QCOM、CRWV原件各1条模拟通知，QCOM精确SEC索引结束待核；重扫0。独立宽窗7条是索引，不是7条重大通知。172相关验证通过。
- 已有catchup/pilot_sources.SourceClient、research_completion.question_passages，属离线旧授权入口，未接live，勿重建同类工具；30秒/3MB旧边界不符合本轮8秒/2MB。
- Provider仍无正文/exhibit获取方法；不能称自主补查或生产已恢复。原Moomoo缺accession标题、同名噪声分类、最新账本/凭据恢复仍未完成。0新增HTTP/收费AI/实发/部署，最后一批官方请求仍6/8。证据existing-sec-audit与主产品对照。

## 2026-11-11 SEC实样新增修复（当前，未部署）

- 本批最多8次官方读取实际6次，取得CRWV 11/10的8-K及EX99.1；2次未用，不凑无关申报。NVDA/TSLA相关媒体候选仍未核实。
- 同一真实原文摘录旧候选待核/outbox0，现可经原链输出营收130—133亿美元、capex下限提高20亿美元的准确通知；1模拟回执，重扫0。明确第一人称发行人/年度/范围及预期阶段；修复后续修订方向与旧数字冲突。
- 人工标签与独立反例已冻结；144相关验证通过；15个旧场景文案逐字一致。160条标题留出仍1条初始通知，不宣称全面召回或实时P95通过。
- 原件摘录准备由有限授权探针执行，生产自主原件取得、当前私密配置/数据库/发送账本仍未恢复；0收费AI/实发/部署。证据在pending-followup/sec-final-20261111；正文与失败见EVENT_VALUE_PRODUCT_REVIEW_2026-11-11.md。

## 2026-11-11 待核闭环候选与真实正文失败（当前）

- 另获批8次Moomoo公开页HTTP已用完：8次200均为JavaScript门页，正文0、原件身份0；没有执行JS、重试或跟随链接，不能宣称补查成功。
- 修复原worker/store的精确原件索引复核：accession+表格类型+SEC路径+主体+已处理版本均匹配才审计resolved，事务复核双方版本；不创建历史outbox、不改UNKNOWN。无身份不合并，8-K不自动完成全文件。
- 真实QCOM原标题无accession，依旧待核；前轮官方定价更新不等于该标题已完成核实。新旧160条均1通知/重扫0，首条正文一致；140项相关验证通过，不能据此判整体通过。
- 本轮没有真实发送/生产修改/收费AI。证据在special-audit-continued/pending-followup；正文与待核详情见EVENT_VALUE_PRODUCT_REVIEW_2026-11-11.md。下一步依赖可访问原件及明确权限；没有新开工程阶段或绕过来源限制。

## 2026-11-11 有限来源验收交付（候选未部署，整体未通过）

- 源码D:\MarketNewsRadar\source；原件与回放D:\MNR-Recovery-20261110\special-audit-continued\authorized-live-probe-20261111。REQUEST_LEDGER.json记录8次真实Moomoo、4次SEC，均已耗尽，不得追加请求。没有收费AI/真实Telegram/生产写入/证券账户操作。
- 最终同批影子shadow-before-final-v2与shadow-after-final-v2：160评估、各1初始通知、重扫0。输入都是标题，独立11优先候选都仍待核，不能视为11个确认漏报；14对照无出站，但11仍待核。没有证明整体重大召回已恢复。
- QCOM原件总40亿美元、5部分、票息5.000%—5.800%、2028—2036到期，公众售价逐行和封面总额校验。HTTP取得04:57:08Z，后续隔离入库和模拟接受另计；11/9落款、11/10SEC受理均不等于整个事件首次披露。预计11/12交付不能写完成。
- 实样修复跨规则家族Story拆分：SEC定价沿原launch Story，MATERIAL_UPDATE revision2，回复原模拟通知。旧版仍REVIEW_PENDING；此前错误拆Story的中间结果保留。MRVL425是采访沟通，未证明新阶段。
- 对照135项验证XML为special-audit-continued/FINAL_TESTS_OFFICIAL_V2.xml；独立原件复核OFFICIAL_INDEPENDENT_REVIEW.md。完整正文与审计范围在EVENT_VALUE_PRODUCT_REVIEW_2026-11-11.md，旧历史对照保留。
- render_notice/evidence_analysis模块、sender、guard不变，候选默认关闭。定价沿原简析分支；通用“原报道”实际显示本份SEC受理时刻，首次披露未知，作为展示限制记录。原LRCX完整旧快照未恢复。
- 下一步需要私密配置、最新库/发送账本恢复或明确新防重发基线；官方材料本次由有限核验取得，未证明生产可自主补齐全部原件。不得切生产、改任务、发送历史或重试UNKNOWN；上线须一次明确人工审批和D盘回滚入口。

以下为先前阶段记录；本节状态及时间口径优先。

## 2026-11-11 专项候选已交付，真实新样本验收待授权

- 代码仍在D:\MarketNewsRadar\source；只改既有事实提取、Novelty/worker/store及相应测试，不改render_notice/evidence_analysis/TelegramSender或独立Health Guard。新功能默认关闭，未部署。
- 修复实际隔离复现：终止谈判未取代旧稿、媒体金额/票息冲突被当更新、不同到期结构误合并、证据遍历顺序改变结果、已知退款/较少细节转载重复、旧待核自动历史排队、转载耗尽复核预算、复核异常中止新处理。显式换股比例变更可保留；联合终止只记录party_a/b，不臆定买卖方。
- 自动复核每轮最多3条、轮转100候选，本版本最多3次，指纹按结构事实/分支/已确认程度，原QUOTE/Story/outbox约束保留。撤掉会让慢候选永久饥饿的0.25秒截断，不承诺固定墙钟上限；新NewsItem优先完成，历史复核只写审计。
- 数据恢复限度：4份完整历史观察（3ID），6段真实正文摘录含显式模拟transport；15历史场景及8留出另列。不是原30冻结数据完整恢复，不是最新生产库，也不是实时新闻。8留出可能用于更早开发，不能称真正陌生盲测。
- 7组133定向验证，证据D:\MNR-Recovery-20261110\special-audit-continued\FINAL_TESTS.xml；真实程序前后全文与失败见EVENT_VALUE_PRODUCT_REVIEW_2026-11-11.md；JSON、来源指针、模拟API回执及本地计算时间在同恢复目录。
- 尚缺实时影子、原件核查、真实API延迟及完整LRCX旧快照；EUR投标仍漏召回，AAOI2条有标签争议。来源额外请求/付费AI/实发均0，原C盘任务未改。恢复配置/最新数据基线未批准，不可开启发送；下一步一次统一申请有限Moomoo新闻与官方原件读取，失败计次，不改变生产。

## 2026-11-10 删除后的源码恢复交接（当前）

- 恢复源为D:\MNR-Recovery-20261110\workspace-residue中guard.3的冻结runtime（172文件原manifest全匹配）和F盘TG4交接ZIP（校验一致）。最新源码在D:\MarketNewsRadar\source；USB原件未改。
- 只补骨架137文件，106个同名旧文件未覆盖新基线。最新专项10补丁先完整精确预检，再写8个文件；两处短上下文补足了已核实的唯一上下文，前后hash与导出hash均记录在reconstruction-tools/CURRENT_CANDIDATE_RESTORED.json。
- 只恢复最终有效差异，未把632条历史补丁套回生产。源码不是完整Git恢复；前端/部分工程文档来自9月底，不冒充最新版本。
- 现有render_notice/evidence_analysis所在模块与.23字节一致；原outbox/sender及guard主体保留。新事件状态功能仍是候选，默认关闭，实际验证结果另外记录。
- 最新market/state/collector三库和.env缺失；10月17日旧状态库仅供审计，不可直接开推送。原C盘重建0字节market.db无恢复价值。未更改生产任务、发送开关，不重试UNKNOWN，不实发，不付费AI，不push。
- 依赖运行环境D:\MarketNewsRadar\.venv；本机wheel缓存＋获批PyPI测试依赖。不是原依赖精确版本，须独立复核；不要引用删除前pytest结果当本次成绩。
- 本次真实定向验收7组116项通过，pip check通过，应用可导入、61股、AI/off发送/候选功能关闭，真实新闻请求/Telegram发送0。证据在恢复资料RECOVERY_TEST_RECEIPT.json/XML及APP_IMPORT_SMOKE.json。下一步恢复私密配置、明确账本缺失下的防重发基线，最后提交一次明确的运行路径/上线审批。

下方为9月底备份历史，所有旧完成口径与C盘路径需重新核验。

更新时间：2026-09-26

## 用户最新指示：暂停开发，保留运行，跨电脑交接

- 2026-09-26 用户要求“先不用做了，保留这个运行，写交接并打包所有相关代码”。当前不继续开发、不停止现有48h shadow或8035；原定只读收口提醒保留。
- 新电脑入口为 `NEW_COMPUTER_HANDOFF.md`。本地代码包包含当前未提交/未跟踪代码，排除凭证、真实数据库、动态日志和依赖缓存；不是生产状态备份，未上传GitHub。
- 新机先离线恢复，不能自动再启同一真实Provider或Telegram消费者；旧机状态/最终观察证据待明确接管时单独迁移。以下运行与验证记录保留。

## 当前：TG4 反例修复通过，48h shadow 运行中

- 用户授权长任务后，PM 修正合同真正主体、显式 euro/USD 换算及等价单位去重、CFO 离任/调查结束/合同重申事实、解释性旧闻；产品仅改 alerts rules/novelty/cli 与两个运行脚本，未重做 TG0–TG3。
- 467 backend tests passed（原448无回退），pip check/diff check 通过；10 条冻结真实记录顺序 evaluate+persist 回放通过，样本、消息与边界见 `.run/tg4-repair-20260926/ACCEPTANCE.md` 及 `real-sample-results-r3.json`。这不是持续流量最终验收。
- 增加即时落盘、worker lifecycle、可选 max-runtime、launcher 退出码与临时保持唤醒。正常/租约占用失败 smoke 均释放请求；未改系统睡眠设置。旧 worker 退出原因仍未知，不能声称已修复未知根因。
- 8035 原 cloud 同步已恢复，新闻 Alpaca/Finnhub ok；2026-09-26 15:47:08 PT 启动48h shadow，预计09-28 15:47 PT结束。launcher46540，venv44476，worker35016，身份与hash唯一记录 `.run/tg4-repair-20260926/continuous/launch-evidence.json`。同一 state、--consume-existing-db、send false、AI off；不修改运行中代码。
- 早期4轮：消费12（首轮10、后续真实新增2），candidate4、critical/would-send/suppressed/deduped0，Provider calls0、发送尝试0；不预写完整跨时段通过。一次性只读提醒 `tg4-48-shadow` 于09-28 16:00 PT检查，不能自行切 live。
- 下方上一运行的未通过结果保留历史；当前下一步为等待本地 bounded worker 完成，按原始轮次和新事实样本收口。重大误报/漏报或数据断档仍阻断 canary。当前不接 AI、不发任何市场消息。

## 最新收口：TG4 长时 shadow 未通过（优先于下方历史状态）

- 2026-09-26 已收口 `.run/tg4-long-20260925/`：247 个完整轮次，只覆盖 09-25 10:33–10:55 regular 与 13:12–14:08 afterhours；中间 Application API 睡眠造成 8211 秒缺口。state 心跳到 14:10，尾部 12 条处理无完整 JSONL 轮次，未拼造统计。后续异常重启不能解释更早的 worker 停止，最终退出根因未知。overnight/连续跨午夜/周末实时观察未完成。
- 完整轮次：news_received 253（首轮积压 123，后续增量 130）、candidate 161、critical 8、old/commentary 0、would-send 4、deduped 4；扫描平均 4031.82ms、p95 5106ms。保留轮次均 shadow、AI off、delivery disabled、Provider network_calls=0；outbox 零发送尝试。
- 核心反例：PLTR `142425547` 借名文章误判本公司合同；ETN `142425596` 相同 €810m 的美元换算差被当作新金额；CRWD `142425574` 的调查结束被泛化为调查。ORCL `142424820` reaffirmation 被折叠是否漏失新确认也需复核。尚不适合 live canary。
- 同一 state 真实双轮重启 exit=0：第一轮只补新增 178 条，候选 91、critical 2、commentary 2、would-send 0；旧记录无重评。第二轮消费 0，证明持久化恢复。BE `142426742` 评论合理压制，CRCL `142428369` 公司 CFO 离任/监管文件却被评论 gate 压制，新增漏报阻断。
- 当前所记录 PID 均已退出，无其他进程被停止；8035 当前无监听，未擅自恢复服务。Settings shadow/send false/AI false，检查结束 worker=0。ac_sleep_changed_for_task=false，AC timeout=0 原样保留；一次性自动化 tg4-24h-shadow 已删除。
- 完整证据与下一步：`.run/tg4-long-20260925/CLOSEOUT.md`、`closeout-metrics.json`、`restart-1.json`、`restart-2.json`、`restart-suppressed.json` 与两个只读来源备份。可复算脚本 `audit_closeout.py`、`check_restart.py`。本轮未改产品代码，448 项是此前通过基线，不冒充本轮重跑。
- 下一步先修主体/金额等价/评论中真实披露与监管结果，补早停诊断及完整运行证据，再补连续 shadow；不接 AI、不切 live。下方“运行中”“8035 健康”等均是 09-25 历史记录，不代表当前状态。

## 当前目标与有效任务

- 当前新增有效任务：`MNR-TELEGRAM-FIRST@R1`，TG4 生产候选与 novelty/freshness 代码、单条 Telegram 测试及 2026-09-25 的 04:01–08:16 PT 持续增量 shadow 均已完成；真实 AI 与 Telegram 市场新闻实发仍未启用。通道测试只发送一条明确的非市场测试消息并编辑同一 `message_id`，用户已确认手机收到，但持续 shadow 暴露了评论/回顾误报，因此仍不等于 live canary。代码位于真正开发工作树，当前为 `shadow` / send false，未安装服务、未重启 8035。旧 Editorial `MNR-JEV-EDITORIAL-V3@R4` 的既有结果保留，不被本任务覆盖。

- 当前唯一有效任务：`MNR-JEV-EDITORIAL-V3@R4`（上一版本 `MNR-JEV-EDITORIAL-V3@R3`；新增约束为移动端暂缓；本次仅执行用户授权的 CARD INFORMATION HIERARCHY CLEANUP，PM + Luna 分工）；只执行 `MARKET_NEWS_RADAR_JEV_EDITORIAL_REFACTOR_V3.md` 的单轮返修。原 `MNR-PHASE-C@R2` 是旧四栏修复，不能作为编辑 R2 完成证明。
- PM 后端切片已冻结：当前库动态投影、30 秒内失效、翻译覆盖缓存、主题对齐摘要、首批 6 条、Jev off/shadow 隔离与显式评估器已完成。D 的 UI 切片任务包为 `D_TASK_MNR_JEV_EDITORIAL_V3_R1.md`，状态为“待用户亲自转交”；D 尚未开始；本轮 PM + Luna 已接管并完成其中的自动刷新切片，不能再按旧包重复实现；卡片信息层级已由本轮 PM + Luna 接管完成；原 D 包不得重复派发，整体视觉仍待用户确认。
- 当前分支 `codex/phase-c-workspace-r1`，HEAD `84562899f83627f12943eaf1b85b0f1e8b8e7704`，本轮增量尚未提交。前期已通过的 Phase B.5/Phase C 历史基线保留在下文，不代表本轮编辑验收。
- V3 后端定向 58 项与完整 backend 351 项通过（均仅 2 条既有依赖弃用 warning）。真实 Jev 只调用 3 次/9 问，正式 Jev 仍为 off；详细角色、usage 审计限制、缓存复跑与当前动态入口统一见 `EDITORIAL_REFACTOR.md`。
- 自动刷新候选 `v0.14.0-candidate.1`，父版 `v0.13.0-candidate.6`，只修改开发预览；代码、校验和与验收证据见 `.run/editorial-r1/v0.14.0-candidate.1/`。Luna 实现，PM 独立代码、行为测试及实际页面验收；具体已测/未测以该目录 `ACCEPTANCE.md` 为准。
- 前一候选 `v0.13.0-candidate.6`（父版 candidate.5；分组下拉使用 `config/watchlist.yaml` 的既有中文名称，筛选值仍为原分组 ID；39项定向回归与浏览器切换验证通过）。candidate.5 保留标题/摘要自动中文、原标题小字与原始证据；669/669 段翻译成功，43项定向回归通过。`.run/editorial-r1/` 下保存冻结快照、每条证据与截图。旧候选均保留，未声称用户视觉接受。
- 8035 cloud 后端已以现有 Provider 和当前 `data/market.db` 启动，Jev off；动态开发入口 `http://127.0.0.1:8035/dev/editorial`，同源 API `/api/editorial`。实测同步启用且当前 24 小时库有真实内容。8034仍是旧冻结预览，不得作为 V3 动态验收。
- 自动刷新与本轮卡片整理均已完成，本轮停止。旧 D 包相关要求已被覆盖，不原样派发；未明确验收的其他内容不得据此宣称完成。未经明确授权不进入编辑 R2，不 push、不部署。

## Telegram-first R1（TG0–TG4，生产候选代码完成；live 未启用）

- 仓库纠正：最初增量误落在 `C:\Users\suzix\Documents\Codex\2026-09-18\market-news-radar-public` 快照；用户指出现有系统都在运行后，PM 读取任务 `01a0b562-acb8-7980-8deb-fc5e0624bf90` 并确认权威工作树为当前 OneDrive 仓库。最终交付已字段级合入当前工作树；public snapshot 保留现场，不作为正式交付。
- 当前运行证据：仅 `127.0.0.1:8035` 监听，命令为当前项目 venv 的 `uvicorn app.main:app --port 8035`，无 `--reload`；`/dev/editorial` 返回 200。API 当时为 505 条 24h raw、299 Story、精选 6 条，翻译 ok、Jev off；现有 `.env` 中 Alpaca/Finnhub 三项凭证均存在（只检查变量名/非空，未读取值）。
- 复用来源：旧 `us-stock-telegram-bot` 本地/远端 `main` 均为 `5f418efd77a51ef8908585a216a9da0d2eece6d6`；只复用 `send_daily_report.py` 的固定目标、`sendMessage` 与文本分段意图。日报、Hindsight、调度、旧环境文件和入站消费者均未恢复。
- 新链路：`backend/app/alerts/` 提供固定目标 Telegram sender、一次调用决策接口、证据/主体校验、冷启动基线、事件修订、持久 outbox、429/未知结果有限重试、错误目标熔断、预算和单实例租约。`--consume-existing-db` 专供现有网页/Provider 已运行场景，不建立第二个 Provider。PM 复核发现主体校验曾只识别裸 ticker，会把标题中的 `Nvidia/Oracle` 等真实公司名误留为待复核；现已接入 `config/watchlist.yaml` 的公司名与可信别名，同时禁止模型把 Provider 候选范围外 ticker 提升为主体。
- 新闻采集纠偏：headless Alpaca 主源原本只取列表前 `alpaca_symbols_per_request=20` 只，现按 20 只分批遍历当前全部 61 只；Provider 轮询不再误用 15 秒本地 alert 扫描间隔，而是至少采用同步器的 120 秒常规新闻周期。`run-alerts.ps1` 新增显式 `-ProviderMode cloud`，避免默认 mock 被误称为真实验证。
- 冷启动纠偏：真实隔离 shadow 首次暴露“先设基线、后做 24h Provider 回补”会把历史回填当新文章。现改为独立采集首轮先完成有界回补，再对回补后的整库建基线；历史不评估、不入 outbox。不同站点标题不同但模型给出同一证据事实摘要时，事件身份改按主体 + 事件类型 + 规范化事实摘要收敛；仍不承诺严格 exactly-once。
- 数据契约：schema v6 仅新增可空的来源修订/Provider 接收/持久化/内容版本字段；同 article ID 的事实变化可重评，仅时间戳变化不造事件。运行中的 v5 数据库未迁移或改写；所有验证使用 `.run/telegram-first/` 隔离副本。
- TG0–TG3 基线自动化：当时完整 backend `394 passed`，仅 2 条既有依赖弃用 warning；`pip check`、`compileall`、`git diff --check` 通过。回归覆盖 45 只 ticker 的 20/20/5 主源分批、公司名/别名主体、候选外主体拒绝、三种不同标题同事实只生成一个事件、Provider 周期不被 15 秒扫描缩短，以及首轮回补后建基线；TG4 当前完整结果见下方 `448 passed` 验收条目。
- 真实 Provider 隔离 shadow：以当前真实库的 SQLite 一致性副本 `.run/telegram-first/news-shadow2-20260925/` 运行一次显式 cloud；Alpaca 成功抓取 81、写入/关系更新 21、去重 55，Finnhub 本轮所选 ticker 返回 0，两个来源状态均 `ok`。回补后共 2,932 条全部记为 `BASELINE`，`evaluated=0`、`queued=0`、outbox 空、AI/Telegram 均未调用，证明冷启动不会刷历史。该样本只证明真实权限、全量主源批次和冷启动，不证明基线后的新文章模型判断或 30 秒端到端目标。
- 真实边界：现有 Provider 正在独立运行且凭证已配置，但前一轮 alert worker 没有重复调用 Provider。经用户明确授权，旧项目 Bot token/chat ID 已本地迁移至 ignored `backend/.env`，原文件先备份至 `.run/telegram-first/env-backups/`；未输出凭证。此前仅发送一条“连通性测试，非市场新闻”，Telegram API 返回成功，真实 `message_id=103`、接受时间 `2026-09-25T06:17:30.131908Z`；用户随后明确确认手机端已收到。该次测试后配置当时为 off；本轮新测试后的当前配置见下方，均未开启市场新闻实发。没有获批的通知云端模型/日预算，真实 AI 未调用；systemd 仅样板，未部署。
- 回滚/安全态：当前保持 `MNR_ALERT_MODE=shadow`、`MNR_TELEGRAM_SEND_ENABLED=false` 且不启动 worker；已运行 8035、网页、原新闻库和旧 Bot 入站均无需恢复。若需完全停用，只把 mode 改回 off；新 alert state 留作审计，不删除已发记录、不重放历史。
- TG4 架构：`backend/app/alerts/rules.py` 提供 17 类重大事件的确定性预筛；`policy.py` 将规则与可选 AI 组合；`adapters.py` 只定义显式注册入口，不内置或暗选付费 Provider。AI 未配置、预算拒绝、timeout、429、5xx、非法结构均不阻断规则候选，规则通知明确为 `analysis_mode=rule_fallback`，消息含“⚙️ 自动规则识别，AI 判断暂不可用”。
- 主体与误报边界：Provider ticker 仅作提示，同时扫描 61 只自选股的公司名/可信别名证据；规则词必须与事件主体处于同一标题/摘要句并接近事件表达。已定向排除信用评级 outlook、分析师泛化 outlook、`Ray-Ban`、否定式 `no guidance cut`、平台技术提及和受其他公司事件影响的纯股价反应；不产生买卖建议或价格预测。
- 去重/补充：规则事件默认仍按主体、事件家族和 PT 日期建立稳定身份，但 worker 会在滚动 48 小时内按主体、事件家族、Project/金额锚点与标题事实相似度解析既有 Story，使同一 Story 跨 PT/ET 午夜仍复用原事件；Project Jupiter 的 force-majeure 与 data-center-delay 规则合并为同一事件。AI 后续只有返回 `MATERIAL_UPDATE/BREAKING`、显式 `material_change_from_previous` 且事实文本确有变化时，才排入 `editMessageText` 更新原 `message_id`；无增量不更新，AI 暂时失败仍保留待补充状态。
- 时间审计：分别持久化 `source_published_at`、`provider_received_at`、`our_ingested_at`、`evaluation_started_at/finished_at`、`telegram_queued_at/sent_at`，并计算 provider/ingestion/AI/queue/total latency。当前 Provider 没有提供内部 receive 时间，因此该字段与对应 latency 保持 null；AI 未调用时 `ai_latency` 也保持 null，未用文章发布时间冒充系统接收时间。
- 前一版冻结 shadow（novelty gate 前的历史基线）：`.run/tg4-shadow-20260924/market-snapshot-final.sqlite`（SQLite `quick_check=ok`，2,929 条总新闻）与 `state-final2.sqlite`。当时近 24h 的 509 条得到 4 个 would-send，包含后来确认属于评论/回顾的 BE、LRCX；该数量已被下方 novelty 回归取代，不能作为当前 live 候选口径。
- 前一版验收为 backend `431 passed`；当前完整结果已提升为下方 `448 passed`。17 类规则、AI failure isolation、outbox 去重、AI 恢复编辑原消息和延迟 null 口径仍保留，真实 AI 与真实市场新闻发送均未发生。
- 当前本机配置（只检查存在性）：`alert_mode=shadow`、Telegram send false；Bot token/chat ID 已存在但未输出。AI enabled false，Provider/model/key 均未配置，日调用与 Token 预算均为 0，adapter 状态 `ai_disabled`。worker 未启动。开启 AI 需用户明确选定 Provider/模型、在本机设置凭证和非零预算并注册对应 factory；开启 Telegram 需用户明确切换 live/send，并在此前先观察持续 shadow。
- TG4 novelty/freshness（2026-09-25）：新增 `backend/app/alerts/novelty.py`，不以 24h 发布时间单独判新；综合来源时间、Provider/入库首次发现、同 PT 日同事件历史、公司确认/否认、金额、日期、监管/合同/guidance/延期转取消等事实签名。纯 recap/analysis/what-it-means/why-shares/investor-takeaway/outlook commentary/retrospective 在无新披露时记为 `SILENT`；标题模板只作信号，正文若同时含当前披露线索与重大新事实仍可通过。被压制文章也持久化 story/fact 观察，后续重启与转载比较不会只看已推送事实。
- 原样本结果：`finnhub:142383631`（BE）与 `finnhub:142392920`（LRCX）均为 `commentary_or_retrospective_without_fresh_material_disclosure`，`decision_action=SILENT`；ORCL SeekingAlpha 首报仍为 `new_fact/BREAKING/rule_fallback`。后续 Project Jupiter 转载无新事实则 `duplicate`；`$165 billion` 是相对首报新增金额，记为同事件 `MATERIAL_UPDATE`，不是第二个主 Story。
- 增量与恢复验收：测试从已有库建 baseline 后动态 `upsert` 新闻（不是固定 replay），验证新行自动消费、同记录二次扫描为 0、重建 worker 后 state/cursor 仍为 0、转载 `deduped=1`、仅 `source_updated_at` 变化不重评、正文新增“延期→取消”使 event revision 1→2、AI disabled 仍可 rule fallback、shadow queued 恒为 0。每轮输出 `news_received/candidates/rule_critical/suppressed_as_old_or_commentary/would_send/deduped/processing_latency_ms`。
- 快照回归（明确不是持续观察）：`.run/tg4-novelty-20260925/dry-run4.json` 对执行时近 24h 的 505 条真实库记录得到 candidate 307、rule critical 17、old/commentary 6、deduped 8、would-send 3。实际为 VRT 收购主通知、ORCL/Project Jupiter 主通知、同一 ORCL Story 的 `$165B` 金额更新；Provider/Telegram network calls 均 0。旧文档曾把 04:00–08:00 PT 写成脚本启动门槛，这是错误口径，现已移除；`scripts/run-telegram-shadow-window.ps1` 可在任意时段运行，同时仍强制 shadow、AI off、Telegram send false 且只 `--consume-existing-db`，不会重复请求 Provider。
- 持续窗口实测（2026-09-25）：`.run/telegram-incremental-shadow/launch-evidence.json` 记录 04:01:30 PT 启动，`.run/telegram-incremental-shadow/shadow-20260925-040130.jsonl` 覆盖至 08:16 PT，共 917 轮；仅消费 Existing Provider Sync 写入的 `data/market.db`。累计 `news_received=158`、`candidates=81`、`rule_critical=4`、`suppressed_as_old_or_commentary=0`、`would_send=4`、`deduped=0`，processing latency 平均 1660.5ms、p50 1544ms、p95 2198ms、最大 3172ms。每轮均为 shadow、AI disabled、delivery disabled，Provider network_calls=0；launcher stderr 为空。观察结束仅停止证据中本轮启动的 launcher/worker，8035 的 PID 12024 未触碰且 `/api/health`、`/dev/editorial` 均返回 200。
- 24/7 契约纠偏（2026-09-25）：生产重大新闻检测必须持续覆盖 overnight、premarket、regular、after-hours、周末和休市日，交易时段不能进入 notification policy。新增 display-only `session` metadata 与 fail-open `unknown`，新闻时间要求 timezone-aware 并归一化 UTC；alert state schema v3 持久化来源/接收/事件 session。定向测试已证明同一 worker 连续跨五类标签不停止、圣诞节重大事件仍会评估、PT 午夜同 Story 不重复、同一 state 重启不重放；无效时区标签记为 `unknown`，消息时间回退 PT，重大候选仍继续处理。完整 backend `448 passed`。这属于代码验证；现有 04:01–08:16 PT 实测只覆盖 premarket 与 regular 初段，overnight、after-hours、跨日以及周末/休市的真实持续运行仍待观察，不得写成已实测。
- 持续窗口 would-send 实例：`finnhub:142421226` Eaton/ETN 签约收购 COL Group（合理首报）；`finnhub:142422138` “Oracle's Stock Falls 3.5% on Data Center Delay Concerns”（股价反应/回顾却被当作 force-majeure 首报）；`finnhub:142422010` “Oracle’s Collapse–$200 Billion In Data Center Shut Downs”（夸张评论被当作同 Story 金额实质更新）；`finnhub:142421886` “Vistra Struck a 20-Year Power Deal ... Here's What Else Happened This Month”（月度回顾被当作融资突发）。本窗口 `suppressed_as_old_or_commentary=0`，因此没有可列的 suppressed 实例；这不是通过证据，而是 freshness gate 对实际流量漏抑制的阻断证据。
- TG4.1 误报修复（2026-09-25）：根因是 novelty 层没有识别同公司股价反应、煽情 thesis 金额标题和“what else happened this month/busy stretch”回顾表达，而不是规则层主体缺失。新增语义信号后，上述 ORCL 两条与 VST 一条真实记录均为 `commentary_or_retrospective_without_fresh_material_disclosure/SILENT`；带 `new filing today + disclosed + cancelled` 的分析标题正例及 ORCL force-majeure 首报仍通过。Telegram `editMessageText` 对 HTTP 200 但 `ok=false/error_code=400` 改为 `FAILED_PERMANENT`，仅 chat-not-found 等目标错误熔断目的地。
- 修复后隔离 dry-run：`.run/tg4-long-20260925/dry-run.json` 对当前 24h 的 601 条真实库记录得到 candidate 343、rule critical 15、old/commentary 8、deduped 4、would-send 3。实例为 ORCL force-majeure 主通知、ETN 收购主通知，以及同一 ETN Story 后续新增 8.10 亿欧元/约 9.2132 亿美元交易规模的 material update；Provider/Telegram network calls 均 0。定向 86 passed，完整 backend `448 passed`，`pip check`、`compileall`、`git diff --check` 通过。
- 新持续 shadow（运行中）：`.run/tg4-long-20260925/launch-evidence.json` 记录 2026-09-25 10:33:21 PT 启动 PID 与安全开关；证据为 `.run/telegram-incremental-shadow/shadow-20260925-103321.jsonl`。首轮从前一持久 state 增量消费 123 条，candidate 82、rule critical 2、would-send 1、deduped 1、queued 0；后续轮次继续运行。全程强制 shadow、AI off、Telegram delivery disabled、`--consume-existing-db`，计划约 24 小时后由自动化 `tg4-24h-shadow` 核对 PID 后收口。当前只可称“已启动且早期健康”，不能预写完整跨时段结果。
- 重启恢复实测：使用同一 `.run/telegram-incremental-shadow/state.sqlite` 与 `--consume-existing-db`，租约自然过期后首轮只处理停止窗口后新入库的 4 条，`would_send=0`；紧接第二轮 `news_received=0`、`evaluated=0`、`would_send=0`，证明已处理记录未因 worker 重启而重复。两轮均 network_calls=0、AI disabled、delivery disabled，退出码均 0。
- 独立语义审计：`.run/luna-tg4-audit/final-report.md` / `final-evidence.json` 另发现 ORCL Project Jupiter 的原始 force-majeure 报道被错误折叠为 duplicate、LRCX 新 outlook 数字的 freshness 仍不确定、跨 PT 日期事件 ID 可能重复，以及 Telegram edit 对 HTTP 200 但业务 `ok=false/error_code=400` 的分类风险。未修改数据源；这些问题与本窗口误报一起构成 live canary 阻断项。
- Telegram 单条测试：专用 `telegram-test --confirm-single-test-message` 只发“🧪 Market News Radar 测试通知 / Telegram 通道正常 / 本消息不是市场新闻”和一个原始 HTTPS 测试链接；Telegram API 接受 `message_id=104`，随后 `editMessageText` 成功编辑同一消息，用户已于 2026-09-25 确认手机收到。证据保存于 `.run/tg4-novelty-20260925/telegram-test-state.sqlite` 的 `telegram_channel_test_json`，outbox 为 0；长文本 4096 限制的分段/字符守恒仅离线验证，未额外发送。
- 当前验收：完整 backend `448 passed`（2 条既有依赖 warning），本轮修复相关定向 86 passed；未接 AI、未产生模型费用、未发送任何真实市场新闻、未改 Provider/网页/行情/交易/Oracle。三条已知误报已在真实记录与隔离 24h dry-run 中消失，但新的跨时段 shadow 尚未收口，因此当前仍不能开启 Telegram live canary。

## 本轮卡片验收（已完成）

- Luna 交付 staging 模板与卡片测试；PM 独立修正页头密度/关系展示并集成开发预览。候选 v0.14.1-candidate.1，父版 v0.14.0-candidate.1；验收详见 `.run/editorial-r1/v0.14.1-candidate.1/ACCEPTANCE.md`。ORCL 373.45→167.5px；1366×768真实入口三张完整卡；随机五卡完整字段逐项相等；卡片/刷新行为测试、58项Editorial、lint/typecheck/build通过。移动端暂缓，未改正式导航、未提交/部署。
- 默认卡：ticker、单一内容类型、发布时间、一次中文标题、一句已有摘要、来源及去重报道数、阅读原文与展开详情；why_read 为空/泛泛/重复则隐藏，不生成文案。
- 第一层详情保留原题、原摘要、相关报道和关系说明；内部 ID、provider、关系枚举、逐字证据、归组和候选 union 只在第二层“证据与诊断”。
- 同一真实快照提供 ORCL 前后截图，种子随机抽取另外 5 张核对字段无丢失；1366×768 三张完整卡片与约140–220px卡高，正文不缩小到不可读。
- 不修改筛选/排序/归组/刷新/翻译服务/Provider/Jev/数据库/行情/Incident/正式导航。要求 lint、typecheck、build、现有 Editorial tests；冻结范围哈希比对。

## 硬约束

- Phase 0–2 已冻结；M2 只覆盖 Phase 3–5，不得提前实现 Phase 6–7。
- Windows 优先；不使用 Docker；依赖保持项目本地。
- M1 可实现 Moomoo 官方 OpenAPI 适配器，并仅在本机 OpenD 已运行且权限可用时做最小脱敏 smoke；本轮未接 WallstreetCN、新闻、AI 或 Push。
- 无证据不宣布完成；D 回传后由 PM 复跑测试、build 和 UI smoke test。
- 不 merge、不 tag、不 release、不 deploy。
- M2 真实数据边界：Moomoo Search News 使用官方 API 和全局 10/30s limiter；华尔街见闻只访问公开 `https://wallstreetcn.com/live`，不使用登录态、隐藏接口或文章正文；无证据必须 UNKNOWN。

## 当前状态

- 2026-09-14 Phase B.5 由 PM 直接完成，未交给 D：新增确定性 `DIRECT/RELATED/BROAD/IRRELEVANT` 新闻分类、逐 ticker API 与“重点/关联/全部”标签；冻结的 Phase B `/api/news/coverage` 契约保持不变，另增 relevance coverage。
- 真实 cloud NVDA 24h：Raw 67、重点 5、关联 13、宽泛 18、无关 31；Netflix、Tesla、GE Vernova 等 Provider 噪音不再进入重点，Raw 仍可从“全部”查看，中文翻译继续逐批上屏并保留英文原题。
- Catalyst 修复 headline/summary 跨事件拼接，新增质量分类和逐 ticker `DIRECT/SYMPATHY/MARKET_CONTEXT/UNRELATED`；真实库全部 11 条、默认核心 6 条，鲸鱼/期权活动与缺少 ticker-specific 证据的文章默认排除。
- 审计证据：`NEWS_RELEVANCE_AUDIT.md`、`CATALYST_QUALITY_AUDIT.md`、`CATALYST_RELATION_PROPOSAL.md`。数据库 schema、Quote、MoveDetector、Incident 数据模型与 Phase C 框架未扩改。
- 独立门禁：backend `293 passed`（2 条既有依赖弃用 warning）；frontend lint、TypeScript、production build 通过；1440×900 重点/关联/Catalyst 与 390×844 重点页均 `overflowX=false`、`elementOverflowX=false`。
- 冻结视觉候选 `design-evidence/v0.11.0-candidate.2/`；candidate.1 浏览器复核发现 SYMPATHY 标签沿用旧 event_type，candidate.2 已统一质量标签且未覆盖父版；真实 cloud 服务保持在 `http://127.0.0.1:3012/news` 与 backend `8012`，未 merge、tag、release 或 deploy。

- 2026-09-14 新增 `v0.10.0-candidate.2`：不再使用 PM 自拟主题，61只标的严格按用户截图顺序整理为7组；工作台默认“AI 核心股（16）”，并修复下拉框显示“全部”但实际只列首组的状态矛盾。浏览器实测7组选项完整，切换“软件与网络安全”准确显示8只；真实 cloud 截图时行情 `61/61`、新闻200条，中文主标题与英文原题可见，三个目标视口均无横向溢出。父版 `v0.10.0-candidate.1` 未覆盖，当前运行于 `3012/8012`，仍待用户视觉确认。
- 2026-09-14 新增 `v0.10.0-candidate.1`：翻译前端改为 50 条一批逐批上屏、只请求新增标题、刷新保留进度、临时失败15秒重试；61只自选股按8个互斥主题由后端配置统一分组。独立验证为 backend `286 passed`、`pip check`、frontend ci/lint/TypeScript/production build 通过；真实 cloud 为行情 `61/61`、新闻 200 条、中文主标题+英文原题 `200/200`，三个目标视口无横向溢出。候选当前运行于 `3012/8012`，父版未覆盖，待用户视觉确认。
- 2026-09-14 按用户自选股截图扩充 `config/watchlist.yaml`：保留原 12 只并新增 49 只可由当前 Finnhub US quote 语义精确匹配的美股、ETF 与 ADR，运行态实测 `61/61` 均有真实行情。未加入 `000660`、`.SOX`、`ETHUSD`、`XAUUSD`、Brent/WTI/黄金连续合约，以及会被 Finnhub 同名美股 ETF 错配的现货 `BTC`/`ETH`；这些代码需要多资产 provider 契约后再接入，不以错误标的冒充。
- Phase B 交付边界已澄清：D 提交 `85af402` 只包含任务包允许的 8 个测试/前端文件；PM 后续失败隔离、精确窗口和跨窗口 identity 合并修正独立提交为 `d5a618c`，不再混淆改动归属。
- 独立门禁：backend `285 passed`（2 条既有依赖弃用 warning）、`pip check` 无冲突；frontend `npm ci --ignore-scripts` 为 344 packages/0 vulnerabilities，lint、TypeScript、production build 与注入 8010 的项目 build 均通过；`git diff --check` 通过。
- 真实 cloud 验收：Finnhub 五股探针实际发出 5 个独立 HTTP 请求并返回 42 个 unique items，NVDA/INTC/AVGO/AMD/MU 分别为 20/5/10/6/8；运行数据库 `/api/news/coverage` 24h 计数分别为 115/5/10/7/11，INTC 不再为 0。12/12 行情可用，Alpaca/Finnhub/WallstreetCN 均为真实 cloud provider，无 mock/OpenD 回退。
- 浏览器 `/news` 实测：左栏显示上述 24h coverage；中文主标题与英文原题可见；选中新闻后右栏只显示详情，不重复中栏新闻；1440x900 为 `overflowX=false`、`elementOverflowX=false`。冻结候选 `design-evidence/v0.9.1-candidate.1/`，状态 candidate、非 approved，父版未覆盖。
- 验收发生在周末，行情来源时间停在上一交易日，页面诚实显示“数据部分受限”；本轮未验证盘中实时刷新。服务当前保持运行于 `http://127.0.0.1:3001/news`，未 merge、tag、release 或 deploy。

- Phase A 正式审计：`NEWS_COVERAGE_AUDIT.md`。2026-09-13 真实 24h 对照中，Finnhub 单查 NVDA=106、INTC=3；按当前正常同步首组 `NVDA,INTC/max_items=80` 实测只发出 1 个 HTTP 请求并返回 NVDA=80、INTC=0，确认 `GLOBAL_QUERY_STARVATION`。
- 同一 Finnhub provider ID 在单查 INTC 时关联 INTC，但全 Watchlist 中先由 NVDA 返回后，后续同 ID 被 `seen` 跳过，relation 不做 union；数据库现有 INTC 仍为 0。
- 前端固定读取数据库全局最新 200 条再计数，当前显示口径不是 24h 也不是 lifetime。审计数据库 339 条；top-200 中 NVDA=108、INTC=0、AVGO=26，而 lifetime AVGO=71，证明 count 会受全局截断影响。
- Phase A 只新增审计/治理文档，未修改 Provider、同步、DB/API、Workspace UI 或 Catalyst/Incident；相关定向测试 `77 passed`。本机完整真实结果保存在 ignored `.run/phase-a-audit/`，两份 SHA256 记录于审计文档，凭证未进入证据或 Git。

- v0.9.0 候选已完成真实产品验证：右栏不再重复中栏新闻；DeepL API 返回 `ok`，真实新闻页显示中文主标题与英文原题，未配置/失败时保留英文且不阻塞新闻。
- 新增后端翻译 API、进程内缓存与严格输入上限；Key 仅位于 ignored `backend/.env`，没有进入前端、日志、截图或 Git。DeepL 只接收当前加载的公开新闻标题。
- 独立门禁：backend `262 passed`（2 条既有弃用 warning），frontend lint、`tsc --noEmit`、production build 通过；1440x900 实测 `overflowX=false`、`elementOverflowX=false`。
- 视觉证据冻结于 `design-evidence/v0.9.0-candidate.1/`，状态仍为 candidate，未 merge/tag/release/deploy；旧候选未覆盖。

- D 在 `review/m8-1-no-opend-provider-migration` 从 PM 派发基线 `040a284` 交付 6 个提交，HEAD=`eb689ca`；四份必需 Audit/Contract/Plan/Limitations 文档位于首个 D 提交 `77dc78d`，早于生产代码，变更均在任务包允许范围，未触碰 PM 治理文件或冻结业务模块。
- PM 轻度验收通过：M8.1 定向 66 tests、完整 backend 258 tests、`pip check`、frontend lint/TypeScript、按 `build-web.ps1` 注入 8010 的 production build、`git diff --check` 均通过；`design-evidence/v0.8.0-candidate.1/manifest.sha256` 全部复算一致。
- PM 使用隔离临时库、本地 stub 和未监听的 OpenD 检查端口完成 39/39 no-OpenD smoke：cloud 启动、Alpaca/Finnhub 新闻入库、Finnhub 12/12 行情、页面新闻/状态、单 Provider 降级与恢复、端口与临时目录清理均通过；当前用户 OpenD `127.0.0.1:11111` 未被停止或用于本次验证。
- 2026-09-12 PM 使用用户本机 ignored `backend/.env` 与隔离数据库 `.run/pm-real-m8-1-smoke.db` 完成真实 cloud smoke；凭证值未进入 Git、日志或对话。`doctor-web.ps1 -Mode cloud` 报告三项凭证均已配置、problems=0。
- 真实结果：Finnhub 12/12 自选股行情可用；NVDA 入库 82 条新闻，其中 Alpaca 2、Finnhub 80；Provider 状态为 quote connected、Alpaca/Finnhub news ok，未出现 mock、429、rate-limit 或 cooldown。首次 12 只行情与双源新闻在约 4 秒内完成，后端只读 API 为 1–7 ms。
- 浏览器真实产品验收：首页显示 12/12 行情与 92 条真实新闻，NVDA 82 条；系统页明确为 cloud。因验收日在周末，行情来源时间停在周五收盘并正确显示 stale/数据部分受限；这证明来源时间与降级语义诚实，不冒充盘中实时性。M8/M8.1 产品验收通过，但仍不 merge/tag/release/deploy。
- 非阻断差距：`backend/requirements.txt` 未单列已有生产依赖 `httpx`（当前 README 的 `requirements-dev.txt`/lock 安装路径可用）；跨 Provider 去重只保证现有 id/canonical URL/批次标题契约，不保证不同 URL 的同源转载绝对合并；fixture 候选截图在 README 中明确声明非实时，但截图画面仍显示健康 stub 的“实时/真实新闻”产品文案，只可作为附带声明的开发证据。
- 2026-09-11 用户以 Moomoo 手机端截图证明 NVDA 存在 Reuters 等最新新闻，而本地工作台选择 NVDA 后为空。PM 现场复现：当前运行由 PM 验收时用 `start-web.ps1 -Mode mock` 启动，quote/search/flash 分别为 `mock/mock/mock_flash`，`GET /api/news?symbol=NVDA` 返回 0；右上角仍显示“实时”，容易把 mock 运行误认成真实 Moomoo。
- 更深层数据链限制已由代码确认：`QuotePipeline` 只有命中 MoveDetector 形成 MoveEvent 后才 `news_service.enqueue(move_event)`，`InvestigationService` 再按 ticker 搜索并入库；当前没有独立于异动的 Watchlist 新闻轮询/摄取。因此即使 UI 正确读取 `/api/news`，没有 MoveEvent 的 NVDA 新新闻也不会自动进入 NewsItem。
- 2026-09-11 的 M8 复现当时 `127.0.0.1:11111` 没有 OpenD listener，无法现场复测真实 Search News；既有真实证据显示 NVDA 查询曾返回 5 条原始记录，但 OpenAPI `publish_time` 只有 `M/D`，后端按“不猜年份/时刻”规则全部丢弃并标记 `degraded/insufficient_publish_time_precision`。当前 11111 已由用户 OpenD 监听，但本次 M8.1 cloud 验收未使用或停止该进程。
- 因上述缺口正中 M8 的关键真实使用目标，PM 撤回 `69adcb6` 中“产品已完成”的结论：D 的 UI 候选、构建和 Fixture 证据仍可保留，但只能证明 UI 能消费已有 NewsItem，不能证明产品能取得自选股最新真实新闻。M8 状态改为真实新闻主链受阻，candidate 不合并、不发布。
- D 在 `review/m8-desktop-news-workspace` 从 PM 派发基线 `26575b1` 交付 Audit `1c2f94e`、主体 `b964869` 与近全宽/证据补充 `405c57c`；工作树审核开始时干净，78 个增量文件全部位于允许的前端、审计/缺口文档、Changelog 和新候选目录，未修改 Backend、Provider、数据库、算法、Push/PWA 或 M7 候选。
- PM 轻度验收通过：相关 backend `37 passed`（2 条既有依赖弃用 warning）、`pip check` 无冲突；frontend lint、TypeScript、production build 通过；`git diff --check` 干净。`/`、`/news`、`/events`、`/moves`、`/watchlist`、`/system` 均为 200。
- PM 浏览器实测当前 mock 开发模式：数据库只有 1 条真实存储的 NewsItem、0 个 CatalystEvent，首页仍展示该 NewsItem；LITE ticker 会过滤中栏并切换真实行情/新闻详情；News detail 只显示 API 提供的 title/source/time/URL/raw_text，并明确无可证明 Catalyst 关系。该运行数据为本地 mock/开发数据，不是真实实时市场数据。
- 视觉候选 `design-evidence/v0.7.0-candidate.1/` 的 55 个 SHA256 全部复算一致；20 张截图、69 项交互检查、0 项失败、0 横向溢出。PM 抽查默认桌面、新闻详情、断连与 390px mobile，三栏层级/Fixture 声明/空态均符合方向；候选仍待用户视觉确认，不标记 approved。
- 非阻断项：`frontend/package.json` 已为 `0.7.0`，但 `frontend/package-lock.json` 根版本仍为 `0.6.0`；默认“全部”流为避免隐藏 `related_symbols=[]` 的真实条目，会显示所有已加载 NewsItem，并单列“可证明关联自选股”计数；文本搜索只匹配 title，ticker 过滤通过左栏完成。按轻度验收口径先放行，后续合并/发布前统一修正 lockfile 版本，其余两项仅在用户认为体验不合适时再做窄调整。
- PM 已按最新重构方案与真实数据硬约束冻结 `D_TASK_M8_DESKTOP_NEWS_WORKSPACE.md`。本轮仅做 UI/UX 与信息架构：默认工作台组合真实 Watchlist、NewsItem、Incident、CatalystEvent，不新增 Backend API、Provider、数据库字段或业务算法。
- M8 必须先完成 `CURRENT_UI_AUDIT.md`、`UI_DATA_CONTRACT.md`、`NEW_WORKSPACE_PLAN.md` 才能改 UI；数据不足时隐藏、空态或写入 `NOT_AVAILABLE_YET.md` / `FOLLOW_UP_ISSUES.md`，绝不使用假新闻、假时间、假分析填充生产页面。
- 目标版本 `0.7.0`，视觉父版为 `design-evidence/v0.6.0-candidate.1/`，首个新候选为 `design-evidence/v0.7.0-candidate.1/`；旧候选不可覆盖。用户已确认派发，当前写入者为 D；未 merge、tag、release 或 deploy。
- D 在 `review/m7-information-architecture` 从 `7b7a2b5` 交付主体提交 `b07fd0f`，并按 PM 数据口径补充交付快照补丁 `0a08f52`；工作树在审核开始时干净，增量未修改脚本、Provider、MoveDetector、PM 治理文件、PWA 或 Push。
- PM 轻度验收通过：backend `192 passed`（2 条既有弃用 warning）、`pip check` 无冲突；frontend lint、TypeScript、production build 通过；`git diff --check` 干净，版本为 `0.6.0`。
- SQLite 脱敏验收库为 schema v5、`integrity_check=ok`；新旧 REST 接口、Incident/CatalystEvent 详情和生产前端均返回 200，`/` 307 到 `/events`，`/settings` 307 到 `/system`。
- PM 浏览器实测：空催化首页诚实显示无可靠证据；脱敏有数据路径显示 3 个 CatalystEvent、7 个 ACTIVE Incident；跨股票事件合并 5 个来源、4 个 affected symbols；事件影响历史快照与当前实时行情分列；无催化 Incident 在 `/moves` 行内展开且不生成原因；自选股保持 12/12 current state；系统状态正常。
- 视觉候选 `design-evidence/v0.6.0-candidate.1/` 清单哈希全部匹配，desktop/mobile 共 10 组 `overflowX=false`。审核结论：M7 通过，无需返修；未 merge、tag、release 或 deploy。
- 非阻断缺口：`start-web.ps1 -DatabasePath` 经 `.cmd` 启动时，包含中文目录的绝对路径会被错误解码并回落为另一份空库；默认日用数据库启动不受影响。本次 PM 使用 PowerShell 直接注入脱敏验收库完成 UI 验证。错误尝试生成的旁路临时目录未纳入项目或 Git，自动清理被环境策略阻止，需用户确认后再删除。

- D 在 `review/m5-real-provider-closure` 从 `0f8ac7f` 交付提交 `75f1ab6f630c7e7e5d0841ab037f53ce70ec889b`；相对基线修改 19 个任务包允许文件，工作树在审核开始时干净，未修改数据库 schema、检测/催化口径、移动端或 Phase 7。
- PM 独立回归通过：backend `159 passed`（2 条既有弃用 warning）、`pip check` 无冲突；frontend `npm ci --ignore-scripts`（344 packages、0 vulnerabilities）、lint、production build；`git diff --check` 干净，版本统一为 `0.4.1`。
- PM 真实 OpenD smoke 通过：`start-web.ps1 -Mode moomoo` 明确注入 quote/search/flash=`moomoo/moomoo/wallstreetcn`；quote 为 `moomoo/connected`，12/12 行情均来自 moomoo，12 条带毫秒来源时间全部得到 UTC，session 均为 `UNKNOWN`。
- 真实 Search News 返回的 20/20 行仍只有 `M/D` 精度；运行态如实为 `moomoo/degraded`，错误码 `insufficient_publish_time_precision`，这些行不进入 NewsItem、数据库、时间线或证据。flash 为 `wallstreetcn/ok`，真实模式未发现 mock provider 混入。
- production 设置页实测显示 Backend/行情/WebSocket Connected、Moomoo News Degraded（含原因）、WallstreetCN Connected；停止 backend 后显示 Disconnected/未知并自动重连，按 `-Mode moomoo -BackendOnly` 恢复后状态正确复原。
- PM 另行启动 `-Mode mock` 验证 quote/search/flash=`mock/mock/mock_flash`，12 条行情 provider 均为 mock；随后已停止并恢复真实 moomoo 模式。目前页面运行在 `http://127.0.0.1:3001/`。
- 审核结论：M5 通过，无需返修。接受 `degraded` 作为“provider 调用成功但本轮结果全部因时间精度不足不可用”的诚实状态；20 秒 connect 上界保留为启动保护。非阻断风险：线程化 SDK 初始化超时后底层线程无法强制取消，若 OpenD 长期卡死可能延迟资源回收，后续仅在真实复现泄漏时再处理。
- 2026-09-10 PM 在用户已登录并保持运行的本地 OpenD `127.0.0.1:11111` 做真实 smoke；未读取账号、凭证或交易数据。`start-web.ps1 -Mode moomoo` 成功，quote provider 为 `moomoo/connected`，12 只自选股均返回 `provider=moomoo` 的实时行情。
- 真实行情发现兼容缺口：SDK `update_time` 为带毫秒的完整值（如 `2026-09-10 11:17:47.670`），现有 `parse_ny_naive()` 只接受秒精度，导致 `source_time_utc=null`；检测器会回退到 observed time，但冻结的来源时间语义未通过。
- 真实 Moomoo Search News 权限可调用，NVDA 查询返回 5 条原始记录；官方 v10.10 接口与本机数据均只给 `publish_time` 月/日（如 `9/10`），现有模型拒绝猜年份/时刻并将记录全部丢弃，最终 0 条。该诚实降级正确，但真实新闻产品链未通过。
- M4 `-Mode moomoo` 按原范围只注入 `MNR_QUOTE_PROVIDER=moomoo`；运行态 `/api/news-provider-status` 仍为 search=`mock`、flash=`mock_flash`。因此当前桌面网页是“真实行情 + mock 新闻”，不得宣称全链真实。
- 结论：M4 production 入口继续通过并保持运行；真实 Provider 收口需要一个新任务，至少包含行情毫秒时间解析、显式新闻模式切换，以及日期精度不足时不伪造时间的状态表达。移动端/PWA 仍暂停。
- D 在 `review/m4-desktop-web-runtime` 交付提交 `1423a10cd823959cd9907af29468b4fd86a3dead`；相对 PM 派发基线 `21909367f53b1367f10b3d10b6fa0aff5a24dce2` 仅修改任务包允许的 `scripts/**`、README、CHANGELOG 与 `.gitignore`，工作树在审核前干净。
- PM 独立回归通过：backend `125 passed`（2 条既有依赖弃用 warning）及 `pip check`；frontend `npm ci --ignore-scripts`（344 packages、0 vulnerabilities）、lint、production build；版本保持 `0.4.0`。
- 默认 `8010/3001` 一键 build/start/doctor 通过，CORS/API base 成对一致；production 浏览器实测首页 → 真实事件详情 → 自选股 → 设置，四类状态 Connected、控制台无错误。后端单独停止后显示 Disconnected/自动重连，重启后恢复 Connected。
- 安全验收通过：backend/frontend 端口碰撞均安全失败且占用进程存活；陈旧 PID 身份不符时拒绝结束无关进程并只清理记录；故意制造 frontend 启动失败后 backend 与运行记录均清理；`stop` 连续两次退出 0；其他项目的 `3000` 进程始终未受影响。
- 成对覆盖 `8021/3011` 的 build/start/HTTP/CORS/stop 全链通过。OpenD `127.0.0.1:11111` 不可达时 moomoo 模式明确 `UNAVAILABLE` 且不回退 mock，真实账号/权限/数据 smoke 仍为 SKIPPED。
- 审核结论：M4 网页端通过，无需返修。非阻断项：`doctor-web.ps1` 标称只读，但公共路径助手会在首次运行时创建空 `.run` 目录；不改业务数据、不结束进程，留待以后顺手修正。
- D 在原分支 `review/phase-0-skeleton` 交付首次提交 `1c71e260679f9555bdb291a9da1981e56d4b0da9`，并以提交 `d5e5ff8` 完成 `D_REPAIR_PHASE0_1.md` 的窄返修；增量只修改 `frontend/next.config.ts` 与 `CHANGELOG.md`。
- PM 独立验证通过：backend `10 passed`（2 条依赖弃用 warning，不阻断）、`pip check` 无冲突、frontend lint 与 production build、SQLite/YAML 测试均通过。
- PM 在端口 backend `8011` / frontend `3002` 运行真实开发态：从 `http://127.0.0.1:3002` 打开后显示 `Backend Connected`；停止后端并点击“重新检测”，5 秒内显示 `Backend Disconnected`，页面保持可用。
- Next.js dev 日志未再出现 `Blocked cross-origin request to Next.js dev resource`；首次启动/停止后未生成 `frontend/AGENTS.md` 或 `frontend/CLAUDE.md`，Git 工作树保持干净。
- 审核结论：Phase 0 通过，状态 `🟢 已完成`。当前仓库无远端、无 `main`；本轮未 merge、push、tag、release 或 deploy。
- D 从派发基线 `f7939a45da30c7d90402573ca8faf2dc8f2814a7` 创建 `review/m1-quotes-moves`，交付 backend 提交 `5f16910` 与 frontend/docs 提交 `cadda4f`；范围符合 M1，工作树在 PM 审核前干净。
- PM 独立复跑通过：backend `32 passed`、`pip check`、frontend lint/build；mock UI 显示 12 ticker 行情与单次 `LITE UP RAPID +3%`，后端停止时进入 Disconnected/重连，重启后自动恢复。
- PM 阻断复现：安装的 `moomoo-api 10.10.7008` callback 实际签名为 `(self, rsp_pb)`，交付 handler 要求额外 `rsp_array`，单参数调用直接 TypeError；真实 push 无法工作。
- 同一路径另有定向证据：`data_date`/`data_time` 未合并导致来源 UTC 丢失；`N/A` optional 数值抛 ValueError；满队列产生 event-loop 未捕获 QueueFull；连续 connect 替换旧 context 时未 close。
- D 在 PM 治理提交 `5adfa62` 之上交付窄返修提交 `89dbc2b72211b5be0118d11b3e41bb6dc1708f71`；增量严格限定为 7 个允许文件，工作树干净。
- PM 独立复跑通过：backend `46 passed`（2 条依赖弃用 warning，非阻断）、`pip check` 无冲突；frontend `npm ci --ignore-scripts`、lint、production build 全部通过，版本为 `0.2.0/0.2.0/0.2.0`。
- PM 使用已安装的真实 `moomoo-api 10.10.7008` 验证父类与子类 callback 均为 `(self, rsp_pb)`；`data_date + data_time` 得到 `2026-09-09T14:00:00+00:00`，`N/A`/`Infinity`/`NaN` 可选值为 null，无效 last_price 被丢弃。
- PM 最小 mock smoke：`GET /api/health` 为 `ok/0.2.0`，`GET /api/quotes` 返回 12 行，`WS /ws/quotes` 首条为 `provider_status/mock/connected`；服务正常关闭。
- 审核结论：M1 通过，Phase 1 与 Phase 2 状态均为 `🟢 已完成`；无需第 2 次返修。真实 OpenD/行情权限仍未验证，按原任务包明确 SKIPPED，不写成已通过。

## 证据与路径

- 总进度：`PROJECT_PROGRESS.md`
- M8 任务包：`D_TASK_M8_DESKTOP_NEWS_WORKSPACE.md`
- M8.1 任务包：`D_TASK_M8_1_NO_OPEND_PROVIDER_MIGRATION.md`
- M7 任务包：PM 提交 `fc3d523` 中的 `D_TASK_M7_INFORMATION_ARCHITECTURE.md`（D 分支未带入该治理提交）
- M7 架构审计：`INFORMATION_ARCHITECTURE_AUDIT.md`
- M7 视觉证据：`design-evidence/v0.6.0-candidate.1/`
- M5 任务包：`D_TASK_M5_REAL_PROVIDER_CLOSURE.md`
- D 任务包：`D_TASK_PHASE0.md`
- 第 1 次返修包：`D_REPAIR_PHASE0_1.md`
- 权威计划：`C:\Users\suzix\OneDrive\Desktop\投资\market-news-radar-project-plan-v1.md`

## 下一步

下一步由用户视觉确认 `v0.10.0-candidate.2`；确认后再决定是否合并。移动端最终验收与 Phase 7 继续暂停。

## M8.1 v0.8.0 派发基线

- 目标分支：`review/m8-1-no-opend-provider-migration`；任务包：`D_TASK_M8_1_NO_OPEND_PROVIDER_MIGRATION.md`；精确起点以任务包所在 PM 提交为准。
- 架构：`cloud` = Finnhub Quote + Alpaca News 主源 + Finnhub Company News 补充 + WallstreetCN；`moomoo` 与 `mock` 保持显式模式，禁止 cloud 静默回退 mock。
- 数据语义：复用现有 NewsItem 字段、NewsDeduper 与 repository；周期 Watchlist 新闻摄取独立于 MoveEvent，Incident 只能触发遵守相同 limiter/cooldown 的有界优先刷新；不改 MoveDetector、Incident、Catalyst 或 ranking 语义。
- 凭证边界：D 只做官方契约适配与脱敏离线测试，真实密钥、真实 Provider 请求、套餐/限流/实时性验证由 PM 保留。D 最终报告必须明确 `REAL PROVIDER SMOKE: SKIPPED — PM-only credentials`。
- 视觉边界：只允许最小 provider/status UI 适配；有可见变化才创建 `design-evidence/v0.8.0-candidate.1/`，不得覆盖 `v0.7.0-candidate.1` 或写 approved。
- 回滚：D 的实现保持为独立 review 分支提交；revert D 提交即可回到本派发基线，不依赖删除用户数据库或凭证。

## M8.1 v0.8.0 PM 轻度验收基线

- 审核范围：`040a284..eb689ca`，目标分支 `review/m8-1-no-opend-provider-migration`，工作树在审核前后均干净；提交顺序满足“四份审计文档先于实现”。
- 独立验证：backend M8.1 定向 `66 passed`、全量 `258 passed`（2 条既有依赖弃用 warning）、`pip check` 无冲突；frontend lint、`tsc --noEmit`、`build-web.ps1 -BackendPort 8010` production build；`git diff --check` 与视觉 manifest 均通过。
- no-OpenD smoke：隔离临时数据库和本地 stub，OpenD 检查端口 11112 未监听；39/39 检查通过，覆盖 cloud 启动、provider 选择、无 MoveEvent 新闻同步、真实字段映射口径、12/12 Finnhub stub 行情、页面展示、单源故障隔离和恢复、清理。
- 结论：D 的代码候选通过，无需返修；2026-09-12 真实 Provider 与产品最终验收亦通过，M8.1 勾选完成。候选截图仍只是开发 fixture，最终结论以本次真实 cloud API 与浏览器证据为准。
- 非阻断差距：运行时依赖声明、不同 URL 跨 Provider 绝对去重、fixture 截图画面内标识，均记录在当前状态；若后续真实 smoke 暴露运行问题，再在原任务范围内开窄返修。
- 回滚：revert `77dc78d..eb689ca` 可回到 PM 派发基线 `040a284`；不删除用户数据库、凭证或既有视觉父版。

## M8 v0.7.0 UI 候选 / 产品验收重新打开

- PM 派发起点 `26575b1`；D 交付 `1c2f94e`、`b964869`、`405c57c`；目标分支：`review/m8-desktop-news-workspace`；前端版本：`0.7.0`。
- 产品方向：默认 `/` 为桌面三栏 News Workspace，左 Watchlist、中真实 NewsItem feed、右 ticker/news/catalyst detail；不再把 CatalystEvent 当新闻流的准入条件。
- 冻结数据边界：只使用现有 `/api/news`、`/api/quotes`、`/api/incidents`、`/api/catalyst-events`、provider/runtime status 与既有 WebSocket。不得新增 Backend/API/DB/Provider/算法；Moomoo 新闻时间精度不足继续诚实 degraded/丢弃，不猜时间或补新闻。
- 开发门禁：先完成 Current UI Audit、UI Data Contract、New Workspace Plan；production path 禁止 fixture，截图使用 fixture 时必须逐项声明非实时数据。
- 视觉版本：父版 `design-evidence/v0.6.0-candidate.1/` 保持不可变；新建 `design-evidence/v0.7.0-candidate.1/`，冻结截图、尺寸/overflow 指标、清单与 SHA256，候选不得写成 approved。
- 验收结论：UI 技术门禁和候选证据通过；真实自选股新闻摄取主链失败，产品不通过。候选仍是 candidate，未获得用户视觉确认，未 merge、tag、release 或 deploy。
- 回滚：D 的实现保持为独立 review 分支提交；回到 PM 派发提交 `26575b1` 即可恢复 M7 `0.6.0` 基线，不依赖删除用户数据库。

## M7 v0.6.0 已验收基线

- D 交付提交：`b07fd0f`；数据口径补丁：`0a08f52`；分支：`review/m7-information-architecture`；起点：`7b7a2b5`；PM 任务包位于治理提交 `fc3d523`。
- 审核覆盖：Incident/CatalystEvent 模型与 additive schema v4/v5、聚合/关联服务、新旧 API 兼容、事件影响快照冻结、前端 `/events`/`/moves`/详情/自选股/系统状态、完整 backend/frontend 门禁、脱敏 production smoke、候选证据哈希与横向溢出数据。
- 独立验证：`192 passed`、`pip check`、lint、`tsc --noEmit`、production build；schema v5、SQLite integrity ok；新旧 API/详情均 200；根路由和旧设置路由 307 兼容；浏览器关键交互通过。
- 结论：通过，无需返修。真实 Provider、真实新闻、移动端最终验收、PWA/Push 未纳入本轮，不写成已验证。
- 回滚：回到 `7b7a2b5` 恢复旧信息架构/UI；旧 `move_events`、`news_items`、`market_events` 与旧 API 仍保留；不依赖删除用户数据库。

## M6 v0.5.0 已验收基线

- D 交付提交：`f11f7b5e17aedda32cfa673e73a08b1bcd021395`；相对返修治理提交 `7843164` 修改 24 个原任务允许文件，工作树在审核开始时干净。
- D 正式证据 `.run/soak/m6-repair-30min-final/summary.json`：PASS，真实经过 1800.4s（30.01 分钟），180/180 样本，0 跳槽，2/2 backend-only 重启，采样间隔 9.98–10.00s，`quick_check=ok`，端口释放。
- PM 按用户“轻度验收”口径复用仍有效证据并核关键风险：`git diff --check 7843164..f11f7b5` 干净；backend `178 passed`、`pip check` 无冲突；frontend `npm ci --ignore-scripts`、lint、production build 通过；Windows PowerShell `-SelfTest` 含节拍检查 12/12、60s、无末段忙循环。
- `/api/runtime-status`、日志轮转、设置页指标与 Mock soak 已验收；真实 OpenD 长时间稳定性不是本次 30 分钟全离线证据所证明的内容，留作日常交易时段观察，不把未测写成已验证。
- PM 盘后轻量观察 `.run/real-observe-20260910/summary.json`：2026-09-10 16:20:17–17:04:17（纽约约 19:20–20:04），45/45 样本成功、0 请求失败、quote=`moomoo/connected`、12/12 行情可读、search=`degraded`、flash=`ok`、queue/overflow 为 0；最后行情时间仅 1 个唯一值，符合盘后无更新现场，但不能代替常规交易时段的实时流验收。
- 回滚：revert D 提交 `f11f7b5`；PM 返修治理提交 `7843164` 可独立保留或回滚，不依赖删除 `.run` 证据或用户数据。

## M6 第 1 次返修审核基线

- D 首次回传时分支仍停在 PM 派发提交 `2a89c6c`，M6 为 20 个已修改文件加 4 个未跟踪文件，未形成 D 提交。
- `.run/soak/m6-30min-final/` 只有 150 条样本，约运行 26 分钟，无 `summary.json` 和退出码；soak 进程已退出但 `8010/3001` 一度残留，PM 已安全停止本项目服务。
- PM 独立门禁：backend `178 passed`、`pip check` 无冲突；清理 SWC 文件锁后 frontend `npm ci`、lint、production build 通过。
- PM 用 Windows PowerShell 跑 `pm-review-winps-1m`：两次 backend-only 重启、`quick_check=ok`、端口/PID 清理均通过，但计划 12 次实际 17 次；定位为剩余时间不大于采样间隔时不再 sleep 的末段忙循环。
- 返修包：`D_REPAIR_M6_1.md`。返修只修采样节拍、真实经过时长与可复现短测，并重新完成不中断的 30 分钟全离线 Mock soak；不扩大产品、数据或 provider 范围。

## M6 桌面长期运行与可观测性派发基线

- 精确起点：以本任务包所在 PM 派发提交为准；任务包：`D_TASK_M6_DESKTOP_OBSERVABILITY_SOAK.md`；目标分支：`review/m6-desktop-observability-soak`；版本：`0.5.0`。
- 冻结新增 API：`GET /api/runtime-status` 只返回隐私安全的 uptime、最后行情/调查时间、provider 状态、调查队列与 WebSocket 客户/丢弃计数；缺失值为 null，不用当前时间兜底。
- 日志：标准库 UTF-8 轮转 `app.log/provider.log/error.log`，默认 2 MiB × 3 备份，不记录凭证、正文、行情快照或环境变量全集。
- 稳定性：新增 30 分钟全离线 Mock soak，使用 `.run/soak` 临时数据库，包含两次 backend-only 断开/恢复、runtime-status 采样、SQLite quick_check 与严格进程/端口清理。
- 禁止：真实 OpenD/公网、数据库 schema、检测/催化/证据/限流口径、移动端/PWA/Push、第三方依赖、外部 Git 与发布操作。

## M5 桌面真实 Provider 收口审核基线

- 代码基线：`0f8ac7f3ab9264b554e8c6197f3aed730184a282`；D 交付：`75f1ab6f630c7e7e5d0841ab037f53ce70ec889b`；任务包：`D_TASK_M5_REAL_PROVIDER_CLOSURE.md`。
- 审核覆盖：19 文件完整增量、时间解析、新闻降级/状态传播、两种启动模式、完整 backend/frontend 门禁、真实 OpenD 三 provider、12 条行情、来源 UTC、页面状态与断连恢复。
- 验收结论：通过；`degraded` 状态获 PM 接受。后续只在依赖、真实字段或运行环境变化使本证据失效时定向复验。
- 回滚：revert D 提交 `75f1ab6`；PM 治理提交单独回滚，不依赖删除数据库或用户数据。

## M5 桌面真实 Provider 收口派发基线

- PM 基线：`0f8ac7f3ab9264b554e8c6197f3aed730184a282`；任务包：`D_TASK_M5_REAL_PROVIDER_CLOSURE.md`；目标分支：`review/m5-real-provider-closure`；版本：`0.4.1`。
- 冻结模式：mock 必须三源全 mock；moomoo 必须 quote/search 使用 Moomoo、flash 使用 WallstreetCN，失败如实 unavailable，绝不静默混入 mock。
- 冻结时间：行情接受完整时间的小数秒并按纽约时区转 UTC；新闻仅有 `M/D` 时不得猜年份/时刻或进入证据链，原始非空但全因精度不足丢弃时必须显式降级。
- D 只使用脱敏 fixture；不得登录 OpenD、读取真实数据、改 DB/API 时间 schema、移动端/PWA/Push 或 PM 治理文件。真实环境验收由 PM 保留。

## M4 桌面 Web 日用化派发基线

- 分支：`review/m4-desktop-web-runtime`；任务包：`D_TASK_M4_DESKTOP_WEB_RUNTIME.md`；代码起点 `cb4c01e8824f604e1d24fdfd324d1fe9364b0892`。
- 目标：Windows production 模式的一键构建、启动、停止与诊断；固定项目专用默认端口 backend `8010` / frontend `3001`，同时支持成对覆盖并保证 CORS/API base 一致。
- 安全边界：绝不误杀其他应用；只停止启动器创建且身份可核验的进程；失败清理半启动状态；运行产物进入 ignored 目录。
- 模式边界：默认 mock，显式 moomoo 只检查本地 OpenD 端口和设置环境，不读取账号/权限/凭证，不做真实数据验收，不静默回退。
- 禁止：provider/数据库/API 语义、移动端、PWA/Push、全局安装、外部 Git、发布部署。
- 验收：backend 全量测试与 pip check、frontend ci/lint/build、production 浏览器关键路径、断连恢复、端口碰撞、陈旧 PID、半启动清理、幂等 stop。

## M3 / Phase 6 第 2 次返修与桌面 Web 转向

- D 在 PM 派发基线 `23bfab69830f0a4f2fcf78f348e3084ae8314fbb` 上交付 `6da80c6`，工作树干净；增量只含后端测试、candidate.3 冻结证据和 CHANGELOG，未修改已通过的运行代码，也未覆盖 candidate.2。
- PM 独立验证：完整 backend `125 passed`（2 条既有弃用 warning）、`pip check` 无冲突；candidate.3 清单内 31 个文件 SHA256 全部一致，10 组截图指标均记录 390/1440 真实视口、零横向溢出与正确 PNG 尺寸。
- 新增 API 回归有效覆盖两种独立分支：MarketEvent 时间有效、关联 MoveEvent 的 `detected_at_utc` 或 `created_at_utc` 损坏时详情返回 404。
- candidate.3 尚未形成移动端最终验收：`settings-provider-fail-390` 只捕获到 `Starting`，未证明 `Unavailable`；截图脚本 `smoke-evidence/m3r2-shot.mjs` 仍被 `.gitignore` 忽略且没有进入提交。按用户新决定不再为这些移动端证据项返修，candidate.3 状态保持 `candidate`。
- PM 改用桌面入口做真实运行验收：`http://localhost:3000/` 显示 Backend Connected 与真实 mock MarketEvent；点击“查看原因”进入匹配事件详情，自选股页显示 12 个 ticker 与 LITE 行情，设置页四类状态均 Connected；停止后端后页面显示 Disconnected/未知与自动重连，重启后自动恢复 Connected。
- 端口事实：后端默认 CORS 只允许 3000；`127.0.0.1:3000` 已有另一应用监听 IPv4，本项目 Next 监听 `localhost`/IPv6。使用 `localhost:3000` 可正常访问且不干扰现有应用。
- 结论：桌面 Web 主链通过并保持运行；Phase 6 总阶段仍未勾选，移动端与 Phase 7 暂缓，无返修包发送。

## M3 / Phase 6 第 1 次返修审核

- D 在 PM 治理基线 `1f808b627950cdbed63558e5058e00e43dc2edb5` 上交付 `afda7d4c72e392bee6c61aaa07eff49a2dac2fd8`；29 个变更文件均在第 1 次返修允许范围，审核开始时工作树干净。
- PM 独立复跑：backend `123 passed`（2 条既有弃用 warning）、`pip check` 无冲突；清理 D 遗留的 Next/SWC 文件锁后，frontend `npm ci --ignore-scripts`、lint、production build 全部通过；candidate.2 的 22 个 SHA256 全部复算一致。
- 运行修复通过：真实 dev/Strict Mode 单标签遍历 `/ → /event/{id} → /settings → /watchlist → /`，页面与数据连接正常；稳定 10 秒 `Established 1→1`、`TimeWait 22→22`。后端断开后重连次数按 `3→3→4→5` 拉开，重启后自动恢复 Connected，未再出现连接风暴。
- 时间与状态修复通过：详情读取不再用当前时间兜底；settings 未同步/断连时显示 `—/未知`，真实 provider 返回后显示 mock Connected。现有测试只遗漏“MarketEvent 有效、MoveEvent 时间损坏”的 API 级独立分支，代码实现本身未发现新问题。
- 冻结视觉仍阻断：candidate.2 的 390 PNG 中首页时间/按钮、settings 徽章/说明、watchlist 右栏、event 长文本/底栏均被右缘裁切。`m3r1-overflow.mjs` 只把结果标签写成 `viewport:390`，没有实际设置浏览器布局视口；截图不能证明 390×844 可用。
- 审核结论：连接生命周期、损坏时间实现、provider 诚实性与 build 放行；Phase 6 仍暂不通过，只退回 `D_REPAIR_M3_2.md` 的截图流程与一条测试，不修改 candidate.2，不重做已通过代码。

## M3 / Phase 6 首轮审核

- D 在治理基线 `cdcf4ef2cf4ae8a1aed09761acb1f844001f2917` 上交付 `0969511c78cec22280a626ed0322da094d39d0be`；61 个文件均在允许范围，工作树干净，未进入 Phase 7。
- PM 独立复跑：backend 122 passed（2 条既有弃用 warning）、`pip check` 无冲突；frontend `npm ci --ignore-scripts`、lint、production build 通过；父版与 candidate.1 的 SHA256 清单复算一致。
- PM 实际 390×844 浏览器检查确认主页、详情、watchlist、settings 可达，详情 id/MoveEvent/证据连接正确，外链带 `noopener noreferrer`，当前运行时未出现文档级横向 overflow。
- 运行级阻断：`use-market-feed.ts` 的共享 `mountedRef` 允许旧 effect 的 WebSocket `onclose` 在新 effect 中复活。单个验收标签已出现 7 个 Established、104 个 TimeWait，2 秒后继续增长，并持续重复整组 REST 请求。
- 数据证据阻断：新增 `get_market_event_by_id/get_move_event_by_id` 在必需时间损坏时使用当前时间兜底，会把损坏记录伪装成刚发生；settings 在 provider 未同步时臆测为 `mock`。
- 视觉审查：页面信息架构、深色主题和三类催化区分方向可保留；candidate.1 的若干冻结截图右缘裁切，不能作为通过证据。candidate.1 保留并记为 rejected，不覆盖；返修新建 candidate.2。
- 审核结论：Phase 6 暂不通过；只退回 `D_REPAIR_M3_1.md`，不重做已通过的 API 主契约、页面结构或视觉方向。

## M3 / Phase 6 派发基线

- 已验收父版本：`0.3.0`，代码提交 `7b92675f8d7a8387fc64b4a7994d4e9a0bb77813`；PM 验收治理提交 `d05845bc1981993fef7ebf296a6b1f89c48271b0`。
- 分支：`review/m3-moving-now-ui`；任务包：`D_TASK_M3_PHASE6_UI.md`；目标代码版本 `0.4.0`，首个冻结视觉候选 `v0.4.0-candidate.1`。
- 冻结只读契约：`GET /api/market-events/{event_id}` 返回真实 MarketEvent + MoveEvent；`GET /api/news-provider-status` 返回真实 search/flash 状态。不得改 M2 判断或数据库 schema。
- 页面范围：Moving Now、event detail、watchlist、只读 settings/source status；移动端优先，真实 API/WS 数据，未知与断连显式降级。
- 关键禁止：不伪造时间线/证据/状态，不硬编码生产 mock，不进入 manifest/service worker/Web Push，不 merge/push/tag/release/deploy。

## M2 首轮审核

- D 自派发基线 `72ff4e9c0d6f3152f2a946a10365b55aa0a23a5b` 交付 `44893b5bdaa1c14cc41b631c131fb62b0795d4f8`；33 个文件均在 M2 允许范围，工作树干净。
- PM 独立复跑：backend `91 passed`（2 条依赖弃用 warning）、`pip check` 无冲突；frontend `npm ci --ignore-scripts`、lint、production build 全部通过。
- PM 对抗复现：search provider 的 `connect()` 抛错会直接终止 FastAPI lifespan，`/api/health` 不可达；违反 provider 失败隔离。
- PM 对抗复现：标题 `Satellite operator wins major contract` 对目标 `LITE` 被普通子串匹配为 `SELF`，可能错误生成 DIRECT；违反无证据不编因果。
- PM 对抗复现：limiter 在 fake clock 恰好 `t=30.0` 放行第 11 次；共享 single-flight 的一个等待者取消会取消真实 task，使另一个等待者也收到 `CancelledError`。
- 安全边界复核：WallstreetCN 当前仅校验同域 HTTPS，未将配置和最终响应锁死到固定 `/live`，且未明确拒绝 3xx；随本次窄返修收口。
- 审核结论：M2 暂不通过，Phase 3–5 均保持未完成；返修包 `D_REPAIR_M2_1.md`。既有 91 项测试通过不等于上述缺口已验证。

## M2 第 1 次返修审核

- D 在 PM 治理基线 `592a2782c60b7665644f955ad11d9f38a4164cb0` 上交付 `36cc88144adabcaaaac19a1c40fa8d4f80cafa11`；10 个变更文件均在返修允许范围，工作树在审核开始时干净。
- PM 独立复跑：定向/完整 backend `117 passed`（2 条依赖弃用 warning）、`pip check` 无冲突；frontend `npm ci --ignore-scripts`、lint、production build 全部通过。
- PM 对抗复现确认已修：provider connect 双失败仍可访问 health；`satellite` 不再命中 LITE；limiter 在 `t=30.0` 不放行；取消一个 single-flight 等待者不再取消其他等待者；WallstreetCN 固定 URL 与 3xx 防御已收紧。
- 残余阻断：`COMPANY_EVENT_WORDS_ZH` 的 ASCII `fda` 与 `MACRO_MARKERS_ZH` 的 ASCII `cpi` 仍走 CJK 裸子串。实测 `LITE unveils AFData platform` 被错误构建为 DIRECT，`cpilot/acpi` 被误判宏观。
- 审核结论：第 1 次返修仍不放行；只退回 `D_REPAIR_M2_2.md` 的极窄修正。其余已验证修复不重做。

## M2 第 2 次返修审核

- D 在 PM 治理基线 `d233a70be02abbdbe4bcc33003b75c99ca358186` 上交付 `7b92675f8d7a8387fc64b4a7994d4e9a0bb77813`；增量仅修改 `market_keywords.py`、定向测试与 `CHANGELOG.md`，符合 `D_REPAIR_M2_2.md` 允许范围，审核开始时工作树干净。
- PM 独立验证：`git diff --check` 干净；`tests/test_repair_m2_1.py` 为 29 passed；完整 backend 为 120 passed（仅沿用的 2 条依赖弃用 warning）；`pip check` 无冲突。
- PM 独立复现：`afdata` 不再命中公司事件，`cpilot/acpi` 不再命中宏观；独立词 `FDA/CPI` 正例仍命中，构建器级回归均为 UNKNOWN。
- 本增量未修改前端、provider、limiter、数据库或 API；复用第 1 次返修已经通过的 frontend lint/build、启动降级、single-flight、WallstreetCN 固定页与其余完整回归证据。
- 审核结论：M2 通过，Phase 3–5 状态均为 `🟢 已完成`；无需继续返修。真实 Moomoo Search News 仍因 OpenD/news entitlement 不可用而精确记为 SKIPPED，不冒充已验证。

## M2 派发基线

- 任务包：`D_TASK_M2_PHASE3_5.md`。
- 精确起点：以本包所在 PM 治理提交 SHA 和派发消息为准。
- 已冻结契约：NewsItem、EvidenceRef、MarketEvent、全局 10/30s limiter、优先队列/缓存/去重、五类催化规则、SQLite v3、REST/WS 与降级语义。
- 验收边界：mock/fake/fixture 为确定性通过依据；真实 Moomoo News 和 WallstreetCN public live 只在无需凭证且环境可用时 smoke，否则精确 SKIPPED。
- 禁止：Phase 6–7、凭证/登录态、隐藏接口/正文抓取、外部基础设施、merge/push/tag/release/deploy。

## 审核基线

### V1 UI/UX 重构轻度验收（2026-09-11）

- 审核提交：`60cc8b9c2481a8f2d459eb5743945cbd4b582540`；分支：`review/v1-ui-ux-refactor`；基线：`df3c21a`。
- 范围：19 个变更文件全部位于 `frontend/`；未修改 Backend、API、数据库、Provider、MoveDetector、Catalyst，未新增依赖、数据能力、AI 或 Push。
- 独立验证：`npm run lint`、`npx tsc --noEmit`、注入 `NEXT_PUBLIC_API_BASE_URL=http://127.0.0.1:8010` 的 `npm run build` 均通过；mock production health/quote/frontend 为 `ok/connected/200`。
- 文档对照：Desktop 顶部导航且无底栏、Mobile 顶栏精简且独占底栏；主界面移除开发阶段文案、内部 enum、UNKNOWN、重复 provider 与 ISO UTC；Moving Now 改为高密度列表，自选股改为紧凑表，设置更名系统状态并压缩诊断信息。
- 视觉量化：1440×1080 无横向溢出且首屏完整显示 10 个事件；390×844 无横向溢出、首屏约 3 个完整事件；桌面自选股现有 12 只全部首屏可见。
- 结论：未发现重大运行或需求偏离，轻度验收通过；当前仍为 review 分支，未合并、未发布，等待用户视觉确认。

- 已审核提交：`d5e5ff8`（包含首次提交 `1c71e260679f9555bdb291a9da1981e56d4b0da9` 及第 1 次窄返修）。
- 审核覆盖：完整首次提交；返修增量；backend 测试/依赖、frontend lint/build、配置/SQLite、API、`127.0.0.1` 开发态浏览器 Connected/Disconnected、Next 日志与工作树清洁度。
- 验收结论：Phase 0 通过；以后仅在依赖、环境或验收标准变化使本证据失效时定向回归。
- 非阻断项：FastAPI/Starlette 测试栈有 2 条弃用 warning；无须为 Phase 0 扩大依赖升级。

## M1 审核基线

- 已审核提交：`89dbc2b72211b5be0118d11b3e41bb6dc1708f71`（包含原 M1 提交 `5f16910`、`cadda4f` 与第 1 次窄返修）。
- 审核覆盖：`5adfa62..89dbc2b` 7 文件增量；真实 SDK callback 契约、时间/数值规范化、线程队列、context/provider 生命周期；完整 backend/前端回归及最小 mock API/WS smoke。
- 验收结论：M1 通过；MoveDetector、SQLite/API/WS、mock provider、前端行情/事件/断连恢复的既有证据继续有效。
- 未验证边界：真实 OpenD 未运行且无行情权限，因此真实订阅 smoke 为 SKIPPED；后续具备环境时定向补测，不因此重开已经通过的离线实现验收。
- 非阻断项：FastAPI/Starlette 测试栈仍有 2 条弃用 warning；本阶段不扩大依赖升级。

## Phase C R1 PM独立审核（2026-09-18）

- 已审范围：f838808..edf8082，3个已说明提交，31文件全部允许，工作树干净。D身份/交付通过3080当前“自选股即时新闻V2”会话核对。
- 验证通过：状态测试4/4、lint、TypeScript、PM隔离production build（.run/pm-phase-c-review/frontend，10页面）；候选20个SHA256一致；1920px fixture NVDA→新闻→催化→关闭→INTC链与390px新闻详情独立验证。
- 阻断：1920×1080首屏10条中只完整可见8条、pageHeight1138；1200×900点击新闻后详情top1019.79且scrollY0。复现与修正边界见D_REPAIR_PHASE_C_R2.md。
- R1视觉候选保留为未通过验收，不覆盖。R2目标0.12.1，新候选v0.12.1-candidate.1。Phase C不打勾、Phase D仍暂停。
- 接受TickerDetail与第三栏统一过滤；跨ticker用例换成NVDA/LITE符合本意。D真实库回放不等同实时Provider验收。
- D自报一次意外真实Provider只读调用已记录，未独立证明其全部历史影响；后续禁止以清空环境变量代替离线隔离，翻译也必须隔离。无证据要求凭证轮换。
- 前端门禁通过不能替代核心布局通过；本次漏检为探针只报告数量/横向溢出，没有断言新闻首屏阈值、页面高度和1200px详情可见性。R2要求补有判别力的断言。
## Phase C R2 PM独立验收通过（2026-09-18）

- 审核基线5fecbe0；D完整交付951f4fe、466a07c、cc94a46。36个文件均在R2允许范围，审核前工作树干净；D当前会话已说明全部提交，未发现Backend/API/Provider或旧候选修改。
- PM独立浏览器：3041/8023隔离fixture，1920×1080完整可见16股票/10新闻/5事件，pageHeight1081（容许1px）；1440×900 pageHeight901，无横向溢出。1200×900新闻详情top557.46、bottom859.85，催化详情同页可见；390×844新闻详情top415.43，无横向溢出。
- 门禁：状态测试4/4、lint、tsc --noEmit、PM隔离production build（.run/pm-phase-c-r2-review/frontend，10页面）全部exit0；28个候选哈希无不一致，5个关键预览源码与工作树哈希相同，diff --check通过。
- R1股票→新闻→催化→关闭→换股及0/1/7关系证据复用；R2定向补验密度、高度、1200px/390px详情与1440px新闻页。未重新运行Provider测试，不把fixture或历史库回放称为实时数据验收。
- 结论：MNR-PHASE-C@R2代码与隔离UI候选通过，无需继续返修。v0.12.1-candidate.1保持candidate，仍待用户视觉确认；未替换3001/3012、未merge/push/tag/release/deploy。Phase D与手机最终验收、PWA未启动。
- PM为复验重新启动3041/8023隔离预览，使用现成fixture库与显式mock/本地丢弃代理配置；未启动真实源，未读取.env。后台启动PID为25988（PowerShell启动器）、44296（Next），退出前需要核对PID身份，不将其当永久配置。
- 回滚：撤销R2三个开发提交可回到R1；R1和B.5候选不覆盖。下一步为用户查看视觉候选；不自动给D新派单。
## 真实入口恢复与时间语义修正（2026-09-18，PM）

- 用户指出示例新闻、闭市随机跳价和翻译不可用。根因已验证：PM将3041/8023离线fixture预览作为最终查看链接，而3012/8012真实服务没有运行。此前R2验收只证明布局/隔离链路，不能据此宣称真实产品闭环完成；此为PM交付入口错误。
- 已恢复8012 cloud后端（原data/market.db与本地既有凭证；未读取/输出密钥），新四模块0.12.2前端运行3012，构建目录.run/cloud-0.12.2/frontend，前端PID16116。旧日用frontend/.next和旧候选保留，没有公开部署。
- 独立实时API证据：61/61行情均为Finnhub；当前200条新闻来自Alpaca/Finnhub，无fixture标题；本次抓取时间已更新，主/补充新闻源ok。浏览器200条中文主标题+200条英文原题，NVDA重点5/5翻译，无翻译警告。
- NVDA多次读取222.27、来源2026-09-18T20:00:00Z不变。UI此前误将observed_at_utc当行情时间；0.12.2改为source_time_utc，未知不回填抓取时间。浏览器显示13:00（本地时区），即美东16:00。接口market_session仍UNKNOWN，不宣称盘后逐笔实时。
- 初始30/61、随后60/61、最终61/61是串行轮询逐步补齐；没有伪造缺失报价。fixture测试进程3041/8023已按端口/PID核对后停止。
- lint、TypeScript、隔离production build通过；新候选design-evidence/v0.12.2-candidate.1保存改动源码与哈希，旧候选不覆盖。真实数据证据仅ignored smoke-evidence/pm-cloud-recovery-20260918/verification.json。当前实际用户入口http://127.0.0.1:3012/news。
- 正式视觉批准、Phase D、手机最终验收和PWA不因本次恢复自动通过。后续交付必须先确认真实入口运行、页面来源与翻译，再给用户打开；fixture仅作明确的离线测试证据。
## 催化标题中文展示（2026-09-18）

用户要求中文主标题、小字保留原题。PM直接完成0.12.3：复用既有DeepL标题通道与缓存，催化列表/工作台栏/关联事件/详情统一展示，失败保留原题；后端新闻与催化事实未改。真实列表6/6中文+原题，字号16.8/12.6px；lint、TypeScript、隔离production build通过。候选design-evidence/v0.12.3-candidate.1保存源码/哈希，父版不覆盖。当前3012前端来自.run/cloud-0.12.3/frontend，PID53152，仍连接真实cloud8012；无新Provider、无公开部署。
