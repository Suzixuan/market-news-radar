# TG4 长时 shadow 收口 — 2026-09-26

结论：运行提前中断，真实跨日验收未完成；发现主体归属误报、等价金额重复更新及高管离任漏报风险，不能提出 live canary。本轮仅收口与恢复检查，未修改产品代码。

## 证据与统计口径

来源为 launch-evidence.json 指向的原始 JSONL、launcher stdout/stderr、SQLite backup 及本机 Windows System 事件；没有再次请求新闻 Provider。`audit_closeout.py` 可复算，`closeout-metrics.json` 保存统计与逐条事实，两个 `closeout-*.sqlite` 为恢复检查前只读来源的备份。state 是每文章最新状态，不能冒充不可变事件历史。

| 实际日志区间 PT | rounds | news_received | candidates | critical | old/commentary | would_send | deduped |
|---|---:|---:|---:|---:|---:|---:|---:|
| 09-25 10:33:29–10:55:17 regular | 74 | 126 | 83 | 2 | 0 | 1 | 1 |
| 09-25 13:12:08–14:08:04 afterhours | 173 | 127 | 78 | 6 | 0 | 3 | 3 |
| 合计 | 247 | 253 | 161 | 8 | 0 | 4 | 4 |

首轮包括从既有 state 补消费的 123 条；后续真实新增消费 130 条。不能把这 253 条全称为启动后新到新闻。`evaluated=253` 是规则处理数，不是 AI 调用数；AI 调用为 0。processing latency 是每轮扫描耗时：mean 4031.82ms、p50 4517ms、nearest-rank p95 5106ms、max 7529ms，不是新闻端到端延迟。

日志 247 轮无重复 round，全部 shadow / AI disabled / delivery disabled / providers.network_calls=0 / queued=0。4 条新 outbox 均 expired_or_suppressed、attempts=0、message_id/accepted_at=null；无重复 event_id+revision。不能把唯一 revision 当成语义去重通过（ETN 下述实例不通过）。无发送行为，本轮未重复手机测试。

尾部不完整：JSONL 最后一轮 14:08:04 PT；state 心跳到 14:10:07，另有 12 条已处理文章未出现在完整 JSONL 轮次中，未强行补入上述计数。stderr 为 0 字节，stdout 无正常完成标记；无法证明未记录尾部每轮的全部开关状态。完整运行“全程”安全只有保留轮次、强制启动参数及 outbox 零尝试可支撑，不宣称不存在日志盲区。

## 中断与当前运行状态

- 记录的 launcher PID 56780、worker 29784/57828 均已不存在；没有按相似名字杀其他进程，本轮无需停止进程。
- Windows Kernel-Power 42：09-25 10:55:14 PT，睡眠原因 Application API；Power-Troubleshooter 记录睡眠 17:55:10Z、唤醒 20:11:49Z。对应 worker 8211 秒（136分51秒）日志缺口。唤醒后相同日志 round 75 进入 afterhours，能证明暂停后继续，不能证明连续跨 session。
- 另一次 Application API 睡眠发生 15:05:07 PT。09-26 10:53:08 PT 的 Kernel-Power 41 和 6008 记录异常重启，OS LastBootUpTime=10:53:04。14:10 worker 心跳停止早于第二次睡眠及重启，因此最终退出根因仍未知，不能把所有中断都归因于重启或 idle timeout。
- 收口时 8035 无监听，现有 Provider Sync 未见运行；本轮未启动/停止它。新闻库最后 fetched_at 为 09-26 01:08:37 PT，说明 Provider 曾在 worker 停止后继续写入。
- 启动证据 ac_sleep_changed_for_task=false，ac_sleep_seconds_at_start=0；当前 AC timeout 仍为 0。本轮按约定不改电源设置；idle timeout 关闭无法阻止 Application API 主动睡眠或系统故障。
- 已删除一次性收口自动化 tg4-24h-shadow。没有新建轮询、服务或部署。

## would-send 与去重实例（真实入库文本，不是外部事实核验）

1. ETN `finnhub:142423955`，Eaton Adds European Power Capacity as Data Center Demand Keeps Rising：同一收购 Story revision 2，新增 810 million euros / $921.32 million、2027 销售预测。相对系统首报有信息增量，是否早已在原公告中披露仍需核查，不能仅凭系统第一次见到就保证是刚发生的新事实。
2. PLTR `finnhub:142425547`，Why Is a Stock Down 97% This Year Paying to Appear Next to Palantir?：被列 BREAKING / major_contract，但摘要说另一家公司订单“alongside Palantir's name”；现有证据不足以认定 Palantir 是合同主体。主体词与事件词靠近仍不足，是 live 阻断项。
3. ETN `finnhub:142425596`，Eaton to Buy COL Group in $923 Million Deal to Expand European Footprint：revision 3 仍是 810 million euros；美元 921.32m→923m 的换算/取整差约 0.18%，没有交易规模变化证据，不应形成 materially new fact。事件 ID 相同也不能掩盖重复通知。
4. CRWD `finnhub:142425574`，CRWD Stock Slips: US Department Of Justice Reportedly Closes Investigation Of CrowdStrike Deals：摘要为结束调查且不采取法律行动，是监管结果候选；当前中文模板只说“重大监管调查”，丢失“调查结束”方向，且 material fact keys 为空。尚未修复，需要保留明确结果。

4 条 deduped 均归同一 ORCL Project Jupiter Story：`142423782` AI financing fears、`142424820` Bloom Energy Jumps ... Oracle Reaffirms、`142425579` BE Top S&P Performer、`142425578` Bondholders' Worries。其中 `142424820` 标题有 reaffirmation，当前事实签名只保留 force_majeure_notice；是否新官方确认存在漏识别风险，不把四条去重全部标为正确。窗口 old/commentary=0，所以该窗口没有此类 suppressed 实例。

## 同一 state 的真实重启恢复

`check_restart.py` 以两个独立进程运行 `python -m app.alerts.cli run --once --consume-existing-db`，显式传绝对数据库路径和 shadow/send false/AI false；未启动 Provider。证据 restart-1.json、restart-2.json，两次 exit=0、stderr 为空。

- 第一次 weekend 单轮：178 条新增（没有改动任何旧 article 的 content_version/evaluated_at），candidate 91、critical 2、old/commentary 2、would_send 0、queued 0，扫描 23900ms。
- 第二次独立重启：news_received/evaluated/would_send=0，旧记录无变化，扫描 3146ms。cursor/state 跨机器重启、跨日继续有效，未重放处理过的文章。
- 两次均 AI disabled、delivery disabled、Provider network_calls=0；outbox 仍 8 条全部 suppressed，没有 accepted 或待发条目。最终 worker 进程数 0，本机 Settings 为 shadow/send false/AI false。
- suppressed 实例单独记录于 restart-suppressed.json，不能混入前一窗口：BE `142426742` “Has The Bull Case Changed?” 的 earlier-this-week 评论合理压制；CRCL `142428369` “Circle stock dips as CFO Fox-Geen steps down...” 的摘要包含公司宣布 CFO 离任与监管文件，却因股价反应标题被压制，属于新事实漏报风险，需明确 executive departure fact/disclosure。

## 验收边界与下一步

已验证：真实库分段增量消费、regular/afterhours 两段、睡眠后继续、同一 state 两次独立进程恢复不重评、数据库 quick_check=ok、安全开关。

未验证：完整连续 24h、overnight、连续 premarket、PT/ET 午夜连续处理、跨日同 Story 新转载去重、周末新到重大新闻。恢复是在 weekend 执行，但处理的是积压，不能冒充周末实时观察。09-25 是周五，次日周六本来也不会有 premarket/regular 标签；04–08 验收窗口从不限制产品 24/7 目标。

代码测试沿用此前 448 passed（本轮未改产品代码、未重跑全套），不能据此抵消上述真实反例。收口脚本、SQLite quick_check、重启双轮与 git diff --check 本轮通过。

下一切片先修复合同真正主体、同笔交易原币/换算金额等价、评论中高管变动/监管结束/官方确认的新事实优先级，并用上述真实样本及正例做定向回归；同时查明 worker 早停、补无缓冲轮次/退出证据，确保电脑保持唤醒后再恢复唯一现有同步链并重跑 shadow。当前不能提出或开启 live canary，不接 AI，不发送 Telegram 市场新闻。
