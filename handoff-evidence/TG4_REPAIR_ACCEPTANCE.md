# TG4 修复与新持续观察 — 2026-09-26

本轮代码修复和启动闭环已通过；48h 跨时段观察仍在运行，不放行 live。

## 核心验收契约

- 提及公司但订单属于别人的文章不能变成本公司重大合同；真实主动/被动授予合同仍可通过。
- 同一 €810m 交易的括号美元换算、million/billion 等价表示不构成新事实；原币金额增加或独立新增付款仍可更新。此切片只处理显式 euro→USD 换算，不声称是通用汇率/金额语义引擎。
- 股价反应或分析标题中的新高管离任、调查结束、合同重申可以通过；明确 last week/earlier this week 且无当前披露仍压制。媒体重申不能伪称官方来源。
- 输出即时落盘；正常完成与异常类型可识别；可选观察时长不成为 session 运行限制；现有 lease/cursor 继续使用。

## 实施范围

产品文件：`backend/app/alerts/novelty.py`、`rules.py`、`cli.py`、`scripts/run-alerts.ps1`、`scripts/run-telegram-shadow-window.ps1`。

测试：新增 `backend/tests/test_alert_shadow_regressions.py`，增量 `test_alert_cli.py`。无 schema 变更，无 Provider/网页/行情/交易/Oracle 代码修改，无 AI 调用、无 Telegram 发送。原 state 的旧决策保留，修规则不重放历史。

`novelty.py` 保留原金额事实格式，比较时归一等价单位；显式括号美元等价金额不加入新事实，原币金额与独立新增美元付款保留。新增 executive departure / investigation closed / contract reaffirmed 状态事实；retrospective 明确旧闻不因高置信状态词自动放行。补充 what-it-signals 解释性讨论信号。

`rules.py` 重大合同要求公司与动作/合同对象的语法关联，支持主动、被动授予；调查结束/未采取法律行动与重申合同采用相应事实表达。没有生成投资方向或价格预测。

`cli.py` JSON flush；stderr 输出 worker_started/completed/failed，失败事件只含异常类型不含异常内容。增加可选 max-runtime-seconds，默认 0 无时段限制。启动器传 -u，保存状态、退出码、安全开关并可临时请求系统保持唤醒；finally 释放。run-alerts 失败抛出让外层记录，不再直接退出跳过外层状态。

## 实测

- 完整 backend：467 passed，2 条既有依赖弃用 warning（25.64s）。原 448 测试无回退；新增 19 项。pip check 通过；git diff --check 通过。
- 冻结真实新闻顺序回放：`real-sample-results-r3.json`，真实库 `../tg4-long-20260925/closeout-market.sqlite`；隔离 state `real-sample-state-r3.sqlite`，10 条按 fetched_at 顺序 evaluate + persist，不请求 Provider/AI/Telegram。
  - `142385685` ORCL force majeure 首报 BREAKING。
  - `142421226` ETN 收购首报 BREAKING，`142423955` 新增原币金额/销售年份 MATERIAL_UPDATE。
  - `142425596` ETN €810m/$923m 转载 SILENT/duplicate。
  - `142425547` PLTR 借名文章 REVIEW_PENDING、不入通知。
  - `142425574` CRWD 调查结束 BREAKING，消息明确结束且未采取法律行动。
  - `142428369` CRCL CFO 离任 BREAKING，不因股价反应误压制。
  - `142424820` Oracle 重申合同 MATERIAL_UPDATE，仍标媒体报道；没有声称已经核实官方原文。
  - `142423782` ORCL what-it-signals 讨论与 `142426742` BE earlier-this-week 评论 SILENT。
- 回放 R1 忘记 persist，结果无效且保留；R2 揭示 ORCL 解释性旧文首报误判，增加真实反例测试后由 R3 取代。不能把这些隔离结果冒充持续观察。
- 启动器真实 smoke：`launcher-smoke/launcher-20260926-145208.json` 正常 completed、exit=0、keep_awake_active=false；2秒上限在首轮扫描后结束。lease 占用失败：`launcher-failure/` exit code=3 被外层记录，PowerShell 返回1、status=failed，唤醒请求释放。该 smoke 使用隔离 alert state，未影响运行中的正式 shadow lease。
- 临时保持唤醒 API 返回成功；`powercfg /requests` 需要管理员，未提权，所以没有独立 OS 请求列表证据。此机制不保证阻止显式睡眠、关机或异常重启；没有修改 AC/DC timeout 或创建系统服务。

## 新持续运行

原有 8035 cloud 服务已恢复（app.main:app、原 market.db）：Alpaca 主新闻、Finnhub 补充、原 Finnhub 行情，flash disabled，Jev off。15:48 PT runtime-status 为 cloud、两个新闻 Provider ok，/api/health=ok。只是恢复既有运行配置，未修改 Provider 或行情实现。

worker 启动 2026-09-26 15:47:08 PT，期望 09-28 15:47 PT 左右结束。MaxRuntimeSeconds=172800、MaxRounds=10000、PollSeconds=30。这是本次验收期限，不是产品运行时段；生产目标仍 24/7。现有 state.sqlite 继续使用，worker 只 --consume-existing-db。

启动身份、CreationDate、命令行、源文件哈希与证据路径：`continuous/launch-evidence.json`。launcher PID 46540，venv 启动器 44476，实际 worker 35016；服务父 PID 49780、监听 PID 52752。不要按名字批量杀进程。

早期实测 `early-acceptance.json`：4 轮，news_received=12、candidates=4、critical/suppressed/would_send/deduped=0；首轮10含新增/更新，随后2条新记录在服务运行后入库并被消费。4/4 轮 shadow/AI disabled/delivery disabled/Provider network_calls=0，outbox 仍旧8条 suppressed、send attempts=0。本次没有重大新事实候选，不能据此判定真实误报已全面消失。

实时原始证据：`continuous/shadow-20260926-154708.jsonl`，生命周期：`continuous/launcher-20260926-154708.json` 与 `launcher-stderr.log`。stderr 正常包含结构化 lifecycle 事件，因此不再要求 stderr 文件必须为空。启动记录的 shadow_evidence 最初因首轮尚未完成为 null，已按已生成文件及 lifecycle 中相同路径补齐；未重启或改动原始轮次日志。

一次性只读提醒 `tg4-48-shadow`：09-28 周一 16:00 PT 检查实际覆盖和最终状态，不改文件/进程/配置，不切 live。本地 worker 到期自己完成并释放唤醒请求，提醒不负责停止它。

## 未覆盖与回滚

跨日、Monday overnight/premarket/regular/afterhours、持续真实重大事件仍待这次运行收口。周末标签优先于日内时段，周六/周日夜间不可冒充已经记录 Monday overnight。最终退出根因仍未知：新证据机制便于下次定位，不声称已修复昨天未知退出原因。

代码回滚只还原本轮五个产品文件的增量；不得 reset 整个 dirty 工作树或删除原 news/state。当前记录的原始 diff/先前历史仍属用户。若停止本轮观察，核对记录 PID+CreationDate+commandline；不停止 8035 或其他服务，不删除 state。Telegram/AI 始终关闭。
