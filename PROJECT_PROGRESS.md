# Market News Radar V1 — 项目进度

## 2026-11-28 12:52 生产基线与待核任务同步

- 生产为 0.28.48-source-evidence.1，发布后检查 6/6。源码 backend/app 和 config 已与生产包逐文件核对。发布清单位于 operations/release-20261128-source-evidence/release-manifest.json。
- 每日自检已使用新版统一窗口报告。11/28 12:41 手动本地验证成功，下次定时为 11/29 08:05。
- 待核任务保留原调度参数，跟随部署指针载入正式包，并以本地规则复核。12:51 实跑退出 0，6 条均待新证据，入队 0。隔离测试已验证确定性噪音结案、连续批次推进、日上限和原出站记录保持一致。
- 自动跨站查找原发稿和有正文旧闻的跨天去重仍待接入。

## 2026-11-13 00:05 AI 判断已开启并完成首轮积压清理（当前）

- 当前生产`0.28.13-db-lock-fix.1`/`7ff18b2`，AI（deepseek-flash）已真实调用。修三处阻塞：未注册 provider 工厂、launch.py 硬断言"AI必须关闭"、连接无 busy_timeout 导致启动时 database is locked。
- 预算 300 次/80 万 token/日，超时 20 秒、并发 1。首轮 AI 重评 110 条积压：74 条判 SILENT、36 条保留待核，**0 条 BREAKING**——AI 偏保守，只有标题无正文的条目一律要求"事实充分"才放行。
- 仍待：放宽 prompt 让"标题即完整事件"可判 BREAKING 并标注不确定性；观察误报；Alpaca/Finnhub key 仍空。

## 2026-11-12 22:00 哨兵推送接手：三处真bug修复，实发4条（当前）

- 当前生产`0.28.10-lead-analysis-fix.1`/`5ee9e45`，backend/worker 均在新 runtime 上运行。修复三项：规则缺 `lowers FY outlook`/`oust CEO`/`bond issuance roadshow` 写法；moomoo 日期精度新闻因跨恢复起点被永久判 unknown → 改为入库晚于起点即放行并标注日期不确定；规则兜底简析被清空 → 恢复 `reason_zh`。
- 重评待核实发 4 条（GOOG 发债、NVDA 考虑罢免 CEO、NBIS EPS 超预期、NBIS 下调指引），msg173-176 全部 accepted。修复前模板无简析，新渲染已验证带简析。测试 10 失败/71 通过与基线一致，未新增回归。
- 仍待做：评级/期权/Form4/涨跌播报的降噪分流；同事件多源合并；手机实收确认。AI 仍关闭。

## 2026-11-12 18:11 TSM已批准上线及真实补报（当前）

- 当前生产v0.28.7-employee-disclosure-fix.1/83e1c5a，191运行文件hash一致；原后端/worker任务与有效新租约已核验，新版已处理新增真实新闻。888未变BASELINE及NVDA UNKNOWN原行保留。
- 获准TSM /3198908通过原链发送1次，10:11:44Z Telegram API确认message_id170；完整正文与审批预览一致，包含大白话、条件影响、源时间和延迟。手机实收未单独正式确认。0新增来源请求/AI/测试；未发CRWV、未重试NVDA。
- 本次发送链真实通过，自动召回仍未全面恢复：SPCX星链主体/时序盲例仍失败，其他待核不得一概视为不重要。证据D:/MarketNewsRadar/operations/no-push-20261112-1753/RESULT.md及deployment-83e1c5a/VERIFIED.json，回滚rollback-tsm.ps1保留账本回到529efe4。

## 2026-11-12 17:53 无推送再实查（当前本地返修）

- 生产仍529efe4，采集与worker运行/live；无新outbox，只有NVDA UNKNOWN1次，用户明确未收到且不重试。34待核为26缺正文/8动作阶段未识别，没有日期边界待核；上轮上线不足以恢复全部重大通知。
- 确认TSM/WSCN /3198908员工资料事件正文充分仍fact=null。已在原material_actions补主体/确认动作/员工资料对象/阶段与供应商范围，复用原cyber规则/outbox，隔离真实输入0→1模拟回执，重复0；公司确认与兜售者声称分离，否认/更正及独立新事故反例保留。未上线/未实发，未自动复评生产旧待核。
- 独立审计的SPCX星链 /3199029仍有别名与新异常/旧恢复时序漏判，作为盲例失败保留；没有把其他缺内容或评级新闻放行凑数。证据D:/MarketNewsRadar/operations/no-push-20261112-1753/RESULT.md，正文after-final/TELEGRAM_PREVIEW.md。0新来源请求、AI、Telegram、生产修改。

## 2026-11-12 已批准新增修复上线（当前）

- 用户批准529efe4后，已部署v0.28.6-recall-boundary-fix.1。仅新增大额融资计划识别及恢复起点日期歧义/补时重评；AI关闭、不新增来源请求、不补历史或测试消息。API版本及运行包190个文件哈希与封存候选一致，原采集与单worker静默任务均运行。
- 真实worker已处理切换后新入库WSCN /3198965、/3198962等；886条相同版本BASELINE保持不变，原NVDA UNKNOWN仍1次尝试、0回执。用户明确手机未收到，已记录，不授权重试或补发。
- 切换时旧worker进程已退出而租约尚未过期，新worker初次启动被安全拦截；验证旧owner进程不存在后只释放该旧租约，原单实例保护保留。新worker新owner及有效心跳已核对。
- 上线证据D:/MarketNewsRadar/operations/systemic-recall-audit-20261112/deployment-529efe4/VERIFIED.json；回滚rollback-529efe4.ps1回到b53，保留库/账本/起点。真实重大新事件Telegram确认仍未通过，不能把版本切换当成手机送达验收；其他既有覆盖和网络限制仍保留。

## 2026-11-12 重大漏报系统复核（当前）

- 用户批准的NVDA治理修复b53f5b1已上线v0.28.5-governance-fix.1；公司/高管查询与结构事实补齐，复用原限流、规则和outbox。API版本及新worker处理新增WSCN材料已实核。
- NVDA获准单条补报已尝试1次，结果delivery_unknown、无API回执；不自动重试，手机确认待用户回答。一次性脚本显式transport未沿用环境代理的问题已修，但不据此认定未送达。生产sender未改。
- 另确认CRWV大额融资计划漏识别、日期排序锚点误当恢复起点证据，完成本地候选及隔离回归，尚未部署。日期歧义不自动补发，精确时间补入后可退出具体待核，已有BASELINE不重置。
- 真实854条隔离判断仅新增1项CRWV计划融资，不能把其余待核统称重大漏报或报告全局召回通过。当前证据、预览、未解项及回滚见D:/MarketNewsRadar/operations/systemic-recall-audit-20261112/RESULT.md。AI关闭、无新增付费或来源请求；后续候选上线仍需一次明确批准。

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
- Provider仍无正文/exhibit获取方法；不能称自主补查或生产已恢复。原Moomoo缺accession标题、同名噪声分类、最新账本/凭据恢复仍未完成。0新增HTTP/收费AI/实发/部署，最后一批官方请求仍6/8。证据existing-sec-audit与主产品对照。

## 2026-11-11 SEC实样新增修复（当前，未部署）

- 本批最多8次官方读取实际6次，取得CRWV 11/10的8-K及EX99.1；2次未用，不凑无关申报。NVDA/TSLA相关媒体候选仍未核实。
- 同一真实原文摘录旧候选待核/outbox0，现可经原链输出营收130—133亿美元、capex下限提高20亿美元的准确通知；1模拟回执，重扫0。明确第一人称发行人/年度/范围及预期阶段；修复后续修订方向与旧数字冲突。
- 人工标签与独立反例已冻结；144相关验证通过；15个旧场景文案逐字一致。160条标题留出仍1条初始通知，不宣称全面召回或实时P95通过。
- 原件摘录准备由有限授权探针执行，生产自主原件取得、当前私密配置/数据库/发送账本仍未恢复；0收费AI/实发/部署。证据在pending-followup/sec-final-20261111；正文与失败见EVENT_VALUE_PRODUCT_REVIEW_2026-11-11.md。

## 2026-11-11 正文受阻与旧索引复核补正（当前）

- 另获批8次Moomoo公开页HTTP已用完：8次200均为JavaScript门页，正文0、原件身份0；没有执行JS、重试或跟随链接，不能宣称补查成功。
- 修复原worker/store的精确原件索引复核：accession+表格类型+SEC路径+主体+已处理版本均匹配才审计resolved，事务复核双方版本；不创建历史outbox、不改UNKNOWN。无身份不合并，8-K不自动完成全文件。
- 真实QCOM原标题无accession，依旧待核；前轮官方定价更新不等于该标题已完成核实。新旧160条均1通知/重扫0，首条正文一致；140项相关验证通过，不能据此判整体通过。
- 本轮没有真实发送/生产修改/收费AI。证据在special-audit-continued/pending-followup；正文与待核详情见EVENT_VALUE_PRODUCT_REVIEW_2026-11-11.md。下一步依赖可访问原件及明确权限；没有新开工程阶段或绕过来源限制。

## 2026-11-11 有限真实来源验收完成（整体未通过，未部署）

- 已完成获批的8次Moomoo查询及4次SEC读取，160条真实搜索结果全部没有正文；158个ID为此前材料之外。新旧同批均1条初始通知、第二轮0重复，不能宣称整体重大召回已恢复。
- QCOM最终424B5查清总本金40亿美元、五组票息/期限及预计11月12日交付。原件输入原链路后，旧版待核；候选同Story生成定价重大更新revision2，不认定已完成。MRVL新425只是采访后续备案，不能推断新交割。
- 修复真实暴露的跨规则家族Story拆分，并要求封面本金加总及实际价格行完整；135项相关验证通过。四份完整历史观察正文不变；原正文/sender/guard字节保留。
- 独立11条优先核查候选仅标题时仍全部待核；QCOM补原件解决一项，其余缺决定性内容。14个主体/噪声对照0通知，但11个仍待核，不能算噪声分类全部通过。欧元投标仍未覆盖。
- AI0、真实发送0、生产写入0、不push。最新库/发送账本/私密配置缺失，生产未恢复；不据模拟API或单批8.87秒处理宣布在线P95。完整文案/根因/失败/回滚见EVENT_VALUE_PRODUCT_REVIEW_2026-11-11.md。

以下为先前阶段记录；本节状态及时间口径优先。

## 2026-11-11 专项免费实现与隔离回放交付（未部署）

- 复用原Story/Novelty/worker/store：本地最新证据、反向阶段与条款比较；旧待核自动复核只记审计，不排历史outbox；同事实转载不耗新复核次数，异常与耗尽均留具体终态。
- 回放中5段真实历史文本由未结构化变为可提取，其中4段原本无法发出初始通知；已有通知背景下4段同事实静默。完整3个ID的4次历史观察正文逐字一致。原正文模块、sender和guard模块哈希不变；7组133定向验证通过，pip check通过。
- 留出8篇只是本轮之外历史材料，不是真正新新闻盲测；原人工重大标签5篇识别4篇，EUR投标漏识别仍保留。2篇AAOI存在人工标签与规则重大性分歧，不宣称误报全部通过。
- 真实新新闻影子、原件补查及线上延迟未验；最新库/凭据缺失，生产未恢复。额外来源请求0、付费AI0、实发0、不push。交付EVENT_VALUE_PRODUCT_REVIEW_2026-11-11.md；下一步只提交一次有界只读来源验收申请，不继续扩大架构。

## 2026-11-10 恢复进度（当前权威状态）

| 项目 | 状态 |
|---|---|
| 工程位置 | D:\MarketNewsRadar\source；OneDrive之外 |
| 最新基线 | 新闻.23＋guard.3，172个保留资源哈希全部匹配 |
| U盘骨架 | 校验通过，只补缺失文件，保留较新运行资源 |
| 最新专项 | 10补丁/8文件已恢复；候选未部署，默认关闭 |
| 运行与测试依赖 | 独立环境重建完成；7组116项通过，pip check通过；0实际新闻/Telegram调用 |
| 最新数据库/凭据/Git历史 | 尚未找回，不能用旧账本恢复真实发送 |
| 生产切换 | 未执行；不得据恢复源码宣称上线或手机通知通过 |

完整证据和下一步见HANDOFF.md及上级RECOVERY_STATUS.md。下方为9月底U盘备份历史，不代表当前运行状态。

更新时间：2026-09-26
用户最新指示：暂停继续开发，保留当前48h shadow运行；已整理 `NEW_COMPUTER_HANDOFF.md` 并准备完整当前代码快照供跨电脑继续。新机只离线恢复，不自动接管真实同步/发送；原机只读收口提醒保留。
权威计划：`C:\Users\suzix\OneDrive\Desktop\投资\market-news-radar-project-plan-v1.md`  
计划 SHA256：`440607BA69DE601046B5595B196F9914B8DF4E2BC171F7D6CCF15E7D0ABF1231`

当前任务：`MNR-TELEGRAM-FIRST@R1` 的 TG4 真实反例修复已通过，新的48h shadow正在运行。已修 PLTR 合同主体、ETN 显式换算/等价金额重复更新、CRCL CFO 离任漏报及 CRWD 调查结束/ORCL 合同重申事实表达，并补解释性旧闻与回归。完整 backend `467 passed`，原448无回退；10条冻结真实样本顺序回放通过。8035 原 cloud 同步恢复；09-26 15:47 PT 启动限定48h的单一 DB-only worker，预计09-28 15:47 PT结束。早期4轮消费12条（后续真实新增2），candidate4、would-send0，AI/send关闭，worker Provider calls0。24/7产品契约不变；本轮期限只用于观察，尚未通过完整持续验收，不放行live。当前证据与未覆盖项见 `HANDOFF.md` 和 `.run/tg4-repair-20260926/ACCEPTANCE.md`；上一中断运行保留于 `.run/tg4-long-20260925/CLOSEOUT.md`。

总体：15/18 个阶段已完成；Phase C R2代码与隔离UI候选通过PM独立验收，正式入口替换待用户视觉确认。原 Phase 6 移动端最终验收与 Phase 7 继续暂缓（阶段工作量不等，不伪造精确百分比）

| 分组 | # | 任务名称 | 验收 | 任务进度 | 负责人 | 依赖/说明 |
|---|---:|---|:---:|---|---|---|
| 基础 | 0 | Phase 0：Windows 项目骨架 | ☑ | 🟢 已完成 | 同事 D | PM 已验收返修提交 `d5e5ff8`：backend 10 tests、pip check、frontend lint/build、`127.0.0.1` dev Connected/Disconnected、无跨源 warning、无自动生成 Agent 文件均通过；审核基线见 `HANDOFF.md` |
| 数据与 API | 1 | Phase 1：Moomoo 实时行情 | ☑ | 🟢 已完成 | 同事 D | PM 已验收 `75f1ab6`：OpenD `moomoo/connected`、12/12 行情可用，带毫秒来源时间全部转换为 UTC；SDK 无可靠字段时 session 保持 `UNKNOWN` |
| 产品能力 | 2 | Phase 2：异动检测 | ☑ | 🟢 已完成 | 同事 D | PM 复用既有 MoveDetector/SQLite/API/WS/UI 证据，并复跑完整 backend 46 tests、pip check、frontend npm ci/lint/build 与 mock health/12 quotes/WS smoke 全部通过 |
| 数据与 API | 3 | Phase 3：Moomoo 新闻 | ☑ | 🟢 已完成；真实源受日期精度限制 | 同事 D | PM 已验收 `75f1ab6`：真实 Search News 仅返回 `M/D` 时零入库、零证据，并明确 `degraded/insufficient_publish_time_precision`；真实模式不混入 mock |
| 数据与 API | 4 | Phase 4：华尔街见闻补充源 | ☑ | 🟢 已完成 | 同事 D | PM 复用返修 `36cc881` 已验收的固定 HTTPS `/live`、拒绝 3xx 与公开页 smoke 证据；本次关键词增量未影响 provider |
| 产品能力 | 5 | Phase 5：催化判断与证据解释 | ☑ | 🟢 已完成 | 同事 D | PM 已验收 `7b92675`：`AFData/cpilot/acpi` 均不再误判，独立词 `FDA/CPI` 正例保留，构建器回归为 UNKNOWN |
| 体验与发布 | 6 | Phase 6：Moving Now UI / 桌面日用化 | ☐ | 🟢 M4 网页端已完成；移动端验收暂缓 | 同事 D | PM 已验收 `1423a10`：production 一键 build/start/stop/doctor、关键页面、断连恢复、成对端口覆盖、碰撞/PID/半启动安全均通过；`doctor` 首次运行会创建空 `.run` 目录，记为非阻断项 |
| 体验与发布 | 6.1 | M6：桌面长期运行与可观测性 | ☑ | 🟢 已完成 | 同事 D | PM 轻度验收 `f11f7b5`：30.01 分钟、180/180 样本、2/2 重启、节拍 9.98–10.00s、quick_check/清理通过；当前 backend 178 tests、pip check、frontend lint/build、节拍自测 12/12 均通过 |
| 体验与发布 | 6.2 | V1 UI/UX 重构：交易终端信息层级与响应式布局 | ☑ | 🟢 已完成 | 同事 D | PM 轻度验收 `60cc8b9`：增量仅 `frontend/`；lint、TypeScript、production build 通过；1440×1080 首屏 10 个事件，390×844 无横向滚动且移动端独占底栏，桌面自选股 12 只首屏可见 |
| 产品能力 | 6.3 | M7：V1 信息架构重构（QuoteState / Incident / CatalystEvent） | ☑ | 🟢 已完成 | 同事 D | PM 轻度验收 `b07fd0f` + `0a08f52`：192 tests、pip check、lint、TypeScript、production build、schema v5/integrity、旧 API 与新 API smoke、真实浏览器 `/events`/`/moves`/详情/自选股/系统状态均通过；事件影响快照与实时行情分离；基线见 `HANDOFF.md` |
| 体验与发布 | 6.4 | M8：桌面 News Workspace（真实数据优先） | ☑ | 🟢 已完成 | PM | 2026-09-12 PM 用本机凭证完成真实 cloud 浏览器验收：页面 12/12 Finnhub 行情、92 条真实新闻，NVDA 82 条；Alpaca/Finnhub 双源可见且无 mock 回退。周末行情按周五收盘来源时间诚实显示 stale/数据部分受限 |
| 数据与 API | 6.5 | M8.1：无 OpenD Provider 迁移（Alpaca/Finnhub） | ☑ | 🟢 已完成 | PM | `eb689ca` 代码门禁与 39/39 stub smoke 保持有效；2026-09-12 真实 cloud smoke 补齐权限、字段、延迟、限流与 NVDA 覆盖：12/12 行情、NVDA Alpaca 2 + Finnhub 80、无 429/cooldown，密钥仅在 ignored `backend/.env` |
| 数据与 API | 6.6 | 返修 Phase A：新闻覆盖审计 | ☑ | 🟢 已完成 | PM | `NEWS_COVERAGE_AUDIT.md`：Finnhub 单查 INTC 24h 有 3 条，但 `NVDA,INTC/max80` 实测只请求 NVDA 并返回 80/0；另确认 symbol union 缺失与 UI global-top-200 计数口径错误；77 tests 通过 |
| 数据与 API | 6.7 | 返修 Phase B：新闻同步公平性 | ☑ | 🟢 已完成 | PM | D 接线/回归 `85af402`、PM 边界修正 `d5a618c`；backend 285 tests、pip check、frontend ci/lint/TypeScript/build、真实五股 5/5 独立请求与页面 coverage 均通过；候选 `v0.9.1-candidate.1` 待用户视觉确认 |
| 产品能力 | 6.7.1 | Phase B.5：新闻相关性与催化质量 | ☑ | 🟢 已完成 | PM | Raw News 保留；NVDA 真实 24h 从 67 条分类为重点5/关联13/宽泛18/无关31；Catalyst 默认流 11→6，标题/摘要同源并增加逐 ticker 关系；backend 293 tests、frontend lint/TypeScript/build、桌面与390px浏览器证据通过；候选 `v0.11.0-candidate.2` |
| 体验与发布 | 6.8 | 返修 Phase C：四 Widget Desktop Workspace | ☑ | 🟢 代码/隔离候选已通过 | 同事 D | R2 cc94a46经PM独立复验：1920首屏16/10/5、1200详情可见、390无溢出；fixture与历史回放不冒充实时验收，正式替换待视觉确认；见HANDOFF |
| 产品能力 | 6.9 | 返修 Phase D：Catalyst 展示核查 | ☐ | ⚪ 待执行 | 待定 | 依赖 Phase C；先区分数据库真实数量与 API/UI 过滤，不伪造 Catalyst |
| 体验与发布 | 7 | Phase 7：PWA + Web Push | ☐ | ⚪ 待执行 | PM | 依赖 Phase 6；Samsung 手机收到测试 Push，点击直达事件页；同 ticker 冷却、同事件去重与证据升级均通过 |

当前外包：旧 `MNR-JEV-EDITORIAL-V3@R1` D 包已被 PM + Luna 后续交付覆盖，不再派发。Telegram-first 由 PM 负责架构、集成和验收，Luna 已完成发送适配器初版切片。
下一项：收口当前48h shadow的实际跨日/周一overnight、premarket、regular、afterhours覆盖，核查真实重大候选与日志缺口，不能把无流量写成通过。进程已支持即时日志、退出事件与自动到期，昨日未知早停根因未被证实。09-28 16:00 PT 一次性只读提醒 `tg4-48-shadow` 核对结果；不自动停止其他服务、不切live。真实AI、编辑R2、Phase D均未启动。
外部状态：Alpaca/Finnhub 凭证已由用户保存在本机 ignored `backend/.env`，未进入 Git、日志或对话；真实权限与当前免费套餐调用通过，未观察到 429/cooldown。周末闭市只能验证上一交易日来源时间与 stale 诚实状态，不能冒充盘中实时性。
当前写入者：PM；Luna 先前发送适配器已集成。修复后代码冻结哈希见本轮 launch-evidence；8035监听PID52752，shadow实际worker35016，launcher46540/venv44476，只能按记录身份核对。保持shadow/send false/AI false，不改运行中代码。临时保持系统唤醒请求生效并在结束释放，AC/DC配置未改；不能保证阻止显式睡眠/关机。正式首页、导航和部署均未改。

## PM 计划审查结论

- 采用路线：保留“本地轻量自研编排层”，先做 Phase 0；不把现成平台或 OpenBB 引入首阶段。
- 适配：Benzinga Pro 和 TradingView 已覆盖实时新闻/异动/自选股提醒的一部分，但没有直接提供本计划要求的本地 Moomoo 驱动、证据绑定的直接/间接催化解释和自有中文 PWA 闭环。
- 隐私与控制：本地方案可让自选股、证据链与可选模型配置留在用户机器；代价是 OpenD、第三方 provider 和 Web Push 的维护责任由项目承担。
- 许可证与维护：OpenBB 提供 MIT 许可的可扩展 provider/FastAPI 基础，但引入其平台依赖与升级面，且不能替代 Moomoo OpenD 专用接入；后续只有出现第二个正式行情/新闻 provider 时再评估采用。
- 迁移成本：Provider Protocol、统一模型和可选 AI 接口保留迁移口；Phase 0 不绑定 Moomoo SDK、WallstreetCN 或任何付费服务。

参考：

- [Moomoo Search News：30 秒最多 10 次](https://openapi.moomoo.com/moomoo-api-doc/en/quote/get-search-news.html)
- [Moomoo 实时行情订阅与推送](https://openapi.moomoo.com/moomoo-api-doc/en/quote/sub.html)
- [OpenBB Platform：Provider/Extension 与 FastAPI 基础](https://docs.openbb.co/platform/developer_guide)
- [OpenBB MIT License](https://github.com/OpenBB-finance/OpenBB/blob/develop/LICENSE)
- [Benzinga Pro Signals](https://www.benzinga.com/pro/feature/signals)
- [TradingView Watchlist Alerts](https://www.tradingview.com/support/solutions/43000739708-watchlist-alerts-your-trading-edge/)

## 状态更新规则

- `☑` 仅在 PM 检查实际文件、命令输出与必要 UI 后填写；D 自报完成不等于验收。
- 状态流转：`⚪ 待执行 → 🔵 进行中 → 🔵 PM 复审中 → 🟢 已完成`；复审失败为 `🔵 返修中`，等待权限或关键决策为 `🟠 受阻`。
- 每次派单、返修、验收、合并或依赖变化，只更新本文件这一张当前表。
