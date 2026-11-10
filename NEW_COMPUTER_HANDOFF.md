# Market News Radar 跨电脑交接

交接日期：2026-09-26。用户要求暂停开发，保留旧电脑当前运行，并打包当前代码供另一台电脑继续。不要自动继续开发、启动生产、接 AI 或真实发送。

## 先读这些

1. 本文 → `AGENTS.md` → `PROJECT_PROGRESS.md` → `HANDOFF.md` 顶部最新状态。
2. 当前产品方向是 **Telegram-first、重大新事实 24/7 检测**；旧 AGENTS/README 的网页产品介绍属于历史，不作为恢复网页开发的授权。
3. 包内 `handoff-evidence/TG4_REPAIR_ACCEPTANCE.md` 说明本轮验证；`TG4_PREVIOUS_CLOSEOUT.md` 保留上一轮失败。

这是当前工作树完整代码快照，包含未提交与未跟踪的 Telegram/Editorial 代码；不是 GitHub HEAD 的导出。基准提交 `84562899f83627f12943eaf1b85b0f1e8b8e7704`，原分支 `codex/phase-c-workspace-r1`。包不含 `.git`，不能把解压结果当成干净已提交分支，也不要用远端旧版覆盖此快照。没有推送、部署或修改远端。

## 当前完成与边界

- TG0–TG3 不重做。61只自选股同步、主体证据、转载去重、故障隔离、冷启动、可选 AI adapter、Telegram worker 与 outbox 已存在。
- TG4：AI off 时规则 fallback 可工作；novelty gate 区分旧闻/评论/新事实，session 只为 metadata。
- 本轮修复 PLTR 借名订单误判、ETN €810m 的美元换算重复更新、CRCL CFO 离任被评论压制、CRWD 调查结束表达；保留 ORCL force-majeure 首报与合同重申更新。金额修正只覆盖显式换算与等价单位，不是通用财务语义引擎。
- 本轮完整后端 **467 passed**、pip check 通过；10条冻结真实样本顺序回放通过。回放不等于完整持续运行验证。
- Telegram 单条非市场测试此前已被手机收到且编辑成功；没有发送市场新闻。本包不含 Bot token/chat ID 或任何模型/新闻凭证。
- 尚不适合 live canary：完整跨日/跨 session 持续证据仍待旧电脑收口，未知早停根因未证实。不得把“新日志机制”说成已修复未知退出原因。

## 旧电脑仍在运行

旧路径 `C:\Users\suzix\OneDrive\Desktop\投资\market-news-radar`。

- 8035 原 cloud 服务（Alpaca主新闻、Finnhub补充）已恢复；监听 PID52752（启动器49780）。不要从新电脑再起相同凭证的第二套同步链。
- 48h shadow 从 **2026-09-26 15:47 PT** 开始，预计 **09-28 15:47 PT** 左右结束。launcher46540、venv44476、实际worker35016。PID仅为旧电脑的当时记录，不能在另一台电脑按这些PID操作。
- 同一 `.run/telegram-incremental-shadow/state.sqlite`，只 `--consume-existing-db`；AI false、Telegram send false。原状态未清空，修规则不会自动重发旧新闻。
- 临时系统保持唤醒请求由本轮launcher持有，到期正常/异常退出会释放，不改 AC/DC 配置；显式睡眠/关机/重启仍可中断。
- 自动化 `tg4-48-shadow` 于周一 **09-28 16:00 PT** 在原任务只读检查结果。任务迁到另一台电脑并不迁移该进程或提醒执行环境。
- 原机唯一运行证据：`.run/tg4-repair-20260926/continuous/launch-evidence.json`，对应 JSONL、launcher lifecycle 与 stderr。包内只保存打包时的摘要，不含仍变化的日志；完整48h结果不在本包内。

## 新电脑先做离线开发

Windows + Python 3.13；前端需要时再安装 Node.js24/npm11。解压到新目录，避免覆盖已有项目。以下命令在解压后的 `market-news-radar` 根目录运行：

```powershell
python -m venv backend\.venv
backend\.venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt
Copy-Item backend\.env.example backend\.env
Push-Location backend
try { .\.venv\Scripts\python.exe -m pytest -q } finally { Pop-Location }
```

`.env.example` 默认 off/send false/AI false，密钥字段为空。只复制一次模板，不覆盖已配置的 `.env`。锁定依赖清单也包含在包内；本包不包含 venv、node_modules 或编译产物。

前端源代码完整保留用于回滚，但不要恢复网页为主产品；如确需离线验证：`npm.cmd ci --prefix frontend --ignore-scripts`。不要执行 start-web/start-alerts 来同步真实源，直到明确完成旧机→新机接管。

纯离线 Telegram fixture 回放（必须用绝对 DB 路径，Settings 的相对路径基准是项目根）：

```powershell
$root = (Get-Location).Path
$env:MNR_ALERT_MODE = 'shadow'
$env:MNR_TELEGRAM_SEND_ENABLED = 'false'
$env:MNR_AI_EVALUATION_ENABLED = 'false'
$env:MNR_AI_ENABLED = 'false'
Push-Location backend
try {
  .\.venv\Scripts\python.exe -m app.alerts.cli replay --fixture "$root\backend\tests\fixtures\telegram_replay.json" --market-db "$root\.run\offline-move\market.sqlite" --state-db "$root\.run\offline-move\state.sqlite"
} finally { Pop-Location }
```

## 真正切机时还缺什么

本包是代码交接，不是生产状态备份，**不包含新闻库、alert state或已发送message_id历史**。当用户明确要让新机接替原机运行时：

1. 先读取原机最终shadow证据，核对真实覆盖/误报/漏报，保留失败日志。若原机仍运行，先确认接管时点，不并行开第二个真实消费者。
2. 在原机按PID+创建时间+命令行确认并停止对应任务，使用 SQLite backup 导出一致的 `data/market.db` 和对应 `state.sqlite`；不要在运行中直接复制裸db而遗漏WAL。
3. 通过用户选择的私密方式转移凭证和数据库，不能贴聊天/进Git/放公共压缩包。新机改用实际绝对路径。
4. 先 shadow / send false / AI false 运行单轮与重启去重检查，再决定是否接替长期运行；真实市场通知须另行明确授权。

不因缺状态库而宣称“已保留历史去重”。新建空状态会执行基线逻辑，但不继承旧Story/message_id；不能当成无损生产迁移。

## 下一位 Codex 的入口

可直接发送：

> 阅读 NEW_COMPUTER_HANDOFF.md、AGENTS.md、PROJECT_PROGRESS.md、HANDOFF.md。当前先恢复项目上下文并核对代码包；保留TG0–TG4已完成能力，不重做网页、不接AI、不发Telegram、不启动第二套真实Provider。旧电脑48h shadow尚需收口，先明确已验证/待验证。未经我要求不要开始下一轮开发或切机。

包根目录 `PACKAGE_MANIFEST.json` 记录每个文件SHA256，`PACKAGE_VERIFICATION.json` 记录压缩包完整性/排除项检查。包外 `.sha256` 可校验ZIP传输。包内旧 `.run`/外部路径链接并不都可用，转看 `handoff-evidence` 摘要；真实日志与数据库仍在旧机。
