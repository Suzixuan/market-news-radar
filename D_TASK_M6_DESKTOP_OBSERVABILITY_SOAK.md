# D 任务包：M6 桌面长期运行稳定性与可观测性收口（v0.5.0）

## 目标

在 M5 已验收的桌面真实/Mock 双模式基础上，补齐计划书 §28“服务健康监控”和 §29“日志”，让用户能够判断服务是否仍在正常工作，并用可重复的全离线持续运行测试验证长期运行边界。

本任务是一个连续交付包。请完整实现、验证并一次性回传；不要为中间小步骤停下等待审核。

## 分支、基线与版本

- 精确起点：以本任务包所在的 PM 派发提交 SHA 为准。
- 从派发提交创建并只写分支：`review/m6-desktop-observability-soak`。
- 版本统一递增为 `0.5.0`（新增向后兼容功能，按项目语义版本递增 minor）。
- 不 merge、不 push、不 tag、不 release、不 deploy、不 force-push。
- 当前由 D 独占工作树；不得修改 PM 治理文件或本任务包。

## 已验收基线（不要重做）

- M5 代码提交：`75f1ab6f630c7e7e5d0841ab037f53ce70ec889b`。
- PM 验收治理提交：`c7263c7`。
- `-Mode mock` 已验证 quote/search/flash 全 Mock；`-Mode moomoo` 已验证 quote/search/flash=`moomoo/moomoo/wallstreetcn`，不混入 Mock。
- 真实 OpenD 已验证 12/12 Moomoo 行情、毫秒来源时间转 UTC、session=`UNKNOWN`。
- 真实 Moomoo Search News 目前只有 `M/D` 时间，必须继续保持 `degraded/insufficient_publish_time_precision`、零入库、零证据，不得猜年份或时刻。
- M4 的启动/停止、端口碰撞、陈旧 PID、半启动清理、隐藏窗口与成对端口覆盖已经通过，不为本任务重写启动器架构。

## 冻结的运行状态 API

新增只读 `GET /api/runtime-status`。这是向后兼容的新增 API；不得改变既有 `/api/health`、`/api/provider-status`、`/api/news-provider-status`、REST、WebSocket 或数据库契约。

响应至少包含以下字段，名称与空值语义固定：

```json
{
  "generated_at_utc": "2026-09-10T16:00:00+00:00",
  "uptime_seconds": 120.5,
  "quote": {
    "provider": "mock",
    "state": "connected",
    "last_received_at_utc": "2026-09-10T15:59:59+00:00",
    "reconnect_attempt": 0,
    "last_error": null
  },
  "news": {
    "provider_statuses": {
      "search": {"provider": "mock", "state": "ok", "last_error": null},
      "flash": {"provider": "mock_flash", "state": "ok", "last_error": null}
    },
    "last_investigation_started_at_utc": null,
    "last_investigation_finished_at_utc": null,
    "last_usable_news_at_utc": null,
    "last_result_count": null,
    "queue_size": 0,
    "queue_capacity": 256,
    "overflow_count": 0,
    "last_error": null
  },
  "websocket": {
    "connected_clients": 0,
    "queue_capacity": 256,
    "dropped_messages": 0
  }
}
```

语义：

- `generated_at_utc` 是本次状态响应时间；可以使用当前 UTC。
- `uptime_seconds` 必须基于 monotonic clock，非负，不从墙钟差值猜测。
- `quote.last_received_at_utc` 只在服务实际接受规范化行情后更新；没有行情时为 `null`，不得用启动时间或当前时间兜底。
- `news.last_investigation_started_at_utc` 与 `finished_at_utc` 记录实际调查生命周期；未发生过则为 `null`。
- `news.last_usable_news_at_utc` 只在最终存在至少一条可用 NewsItem 时更新；全 date-only 的 degraded 结果不得更新。
- `news.last_result_count` 是最近一次已完成调查最终保留的可用 NewsItem 数；未完成过任何调查时为 `null`，合法空结果或 degraded 完成后为 `0`。
- queue 数值必须来自真实队列；始终满足 `0 <= queue_size <= queue_capacity`。
- WebSocket 客户数和丢弃数来自真实 hub；`dropped_messages` 单调非减，不把断开本身算作丢弃。
- provider 状态复用现有真实状态，保留 `degraded`；不得根据模式字符串臆测 connected/ok。
- 所有时间为可靠 UTC ISO-8601 或 `null`。不得把当前时间作为缺失数据兜底。
- API 不返回行情价格、新闻标题/正文、URL、账号、凭证、进程命令行或本机路径。

## 设置页

在现有 `/settings` 数据源状态下新增紧凑的“运行指标”区，读取 `/api/runtime-status` 并显示：

- 最后行情时间；
- 最近调查开始/完成时间；
- 最后可用新闻时间与最近结果数；
- 调查队列 `size/capacity` 与 overflow；
- WebSocket 客户数与丢弃消息数；
- 服务 uptime。

显示规则：

- 缺失值显示 `—` 或“尚无数据”，绝不显示当前时间代替。
- API 不可达时明确“不可用”，页面不崩溃；恢复后自动刷新。
- 保持当前桌面深色视觉、状态徽章与导航，不做重设计，不进入移动端适配。
- 不在页面展示日志正文、绝对路径、命令行或敏感信息。

## 日志边界

只使用 Python 标准库 logging，新增集中配置并生成：

- `logs/app.log`：应用 INFO 及以上；
- `logs/provider.log`：行情、新闻 provider、调查与重连相关 INFO 及以上；
- `logs/error.log`：应用 ERROR 及以上。

固定默认轮转：单文件 `2 MiB`，保留 `3` 个备份，UTF-8。允许通过新增的项目本地配置字段调整，但默认值必须明确、校验有界，且不增加第三方依赖。

每行至少包含 UTC timestamp、level、logger/component、message。禁止记录：

- Token、Cookie、密码、账号与凭证；
- 新闻正文或整条 provider 原始响应；
- 真实行情价格快照或完整 watchlist；
- 数据库内容、HTTP body、环境变量全集；
- 用户浏览记录或外部页面内容。

provider/API 失败可记录稳定错误类别与截断后的安全错误摘要。日志配置必须幂等，测试或 app factory 重建不能重复 handler、重复写同一条记录。

`doctor-web.ps1` 只报告三个日志文件是否存在、大小、最后修改时间及是否超过合理轮转边界；不得读取或打印日志正文。顺手修复既有非阻断项：首次运行 doctor 时如果 `.run` 不存在，不应仅为检查而创建目录。

## 全离线持续运行工具

新增 `scripts/soak-web.ps1`，只允许 `-Mode mock`，默认：

- `-DurationMinutes 30`
- `-SampleSeconds 10`

要求：

1. 全程使用 Mock provider，禁止连接 OpenD、WallstreetCN 或任何公网。
2. 使用 `.run/soak/<run-id>/market.db` 临时数据库，不修改默认 `data/market.db`。
3. 默认使用项目日用端口前必须确认其为空；不得结束不属于本项目的占用进程。允许显式成对覆盖端口。
4. 每个采样周期检查 backend health、frontend production 页面、`/api/runtime-status` 字段/时间/边界、quote 行数和 provider 映射。
5. 运行中至少执行两次由本工具创建并可核验身份的 backend-only 停止/重启，确认 frontend 保持、Disconnected 可观察、恢复后 uptime 重置且状态重新变为 Mock Connected。
6. 最终对临时 SQLite 执行 `PRAGMA quick_check`，结果必须为 `ok`。
7. 无论成功或失败都清理本工具创建的 backend/frontend 进程和 PID 记录，验证所用端口释放；保留文本证据与临时数据库在 ignored 目录，不删除用户数据。
8. 输出清晰的 PASS/FAIL 摘要、采样次数、重启次数、最大 queue/overflow/dropped 数、数据库 quick_check 和清理结果。

为隔离数据库，可给 `start-web.ps1` 增加向后兼容的可选 `-DatabasePath`，仅将显式路径注入 `MNR_DATABASE_PATH`；省略时必须保持现有默认数据库。路径必须限制在项目目录内，soak 工具只使用 `.run/soak`。

D 必须实际运行一次完整 `30` 分钟 Mock soak，不用短跑冒充；证据写入 ignored 路径。若外部执行环境强制限制单次命令时长，可用后台任务等待，但最终回传必须给出真实起止时间、采样次数与退出码。

## 故障与资源回归

新增确定性测试覆盖：

1. runtime-status 初始 null、收到行情后的时间、调查成功/空/degraded/失败后的字段语义。
2. monotonic uptime 非负并随注入 clock 递增。
3. queue size/capacity/overflow 真实、边界稳定。
4. WebSocket subscribe/unsubscribe、队列溢出与 dropped 计数。
5. app factory 多次构建不重复日志 handler；小阈值下轮转生效，UTF-8 可读。
6. 敏感样例字符串不得出现在三个日志文件中；不要仅用字符串替换测试冒充全路径验证。
7. runtime API 在 quote/news provider 失败时仍 200，状态诚实。
8. settings 在 loading、无数据、断连、恢复、degraded 下不崩溃并不伪造时间。
9. `soak-web.ps1` 参数拒绝 `moomoo`、负时长、过小采样间隔和项目外数据库路径。

资源泄漏只依据可核查边界：任务数、队列、客户端、进程/PID 记录和端口。不要用脆弱的单点内存阈值宣称“无内存泄漏”；可记录 working set 作为观察数据，但不能把环境噪声当成确定性失败。

## 允许修改

- `backend/app/core/**` 中与日志配置、版本直接相关的最小文件
- `backend/app/services/pipeline.py`
- `backend/app/services/news_investigator.py`
- `backend/app/services/hub.py`
- 新增或最小修改 runtime-status 所需的 `backend/app/api/**`、`backend/app/main.py`
- 与本任务直接相关的 `backend/tests/**`
- `scripts/start-web.ps1`、`scripts/web-common.ps1`、`scripts/doctor-web.ps1`、新增 `scripts/soak-web.ps1`
- `frontend/components/settings.tsx`、`frontend/lib/api.ts`、`frontend/lib/use-market-feed.ts`、`frontend/app/globals.css` 及必要的定向前端测试
- `backend/.env.example`、`frontend/package.json`、`frontend/package-lock.json`（仅版本/本任务配置）
- `README.md`、`CHANGELOG.md`

## 禁止事项

- 不连接、登录、控制或结束真实 OpenD；不读取真实行情、新闻、账号、权限或凭证。
- 不访问 WallstreetCN 或其他公网；D 的所有运行验收使用 Mock/fake/fixture。
- 不修改数据库 schema、MoveDetector 阈值、催化分类、证据选择、去重、限流或 provider 映射。
- 不改变 Moomoo date-only 新闻的 degraded 语义，不猜年份或时刻。
- 不进入移动端、PWA、Web Push、安装器、系统自启动、交易接口或下单。
- 不增加第三方依赖，不做全局安装，不结束非本项目进程。
- 不提交日志、`.run`、临时数据库、真实数据、`.next`、`node_modules` 或 smoke 输出。
- 不修改 `PROJECT_PROGRESS.md`、`HANDOFF.md`、`D_TASK_M6_DESKTOP_OBSERVABILITY_SOAK.md` 或其他 PM 治理文件。

## D 本地验收

```powershell
cd C:\Users\suzix\OneDrive\Desktop\投资\market-news-radar\backend
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pip check

cd ..\frontend
npm.cmd ci --ignore-scripts
npm.cmd run lint
$env:NEXT_PUBLIC_API_BASE_URL='http://127.0.0.1:8010'
npm.cmd run build

cd ..
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\soak-web.ps1 -Mode mock -DurationMinutes 30 -SampleSeconds 10
```

验收后运行 `git diff --check <派发提交>..HEAD` 与 `git status --short`。运行产物只在 ignored 目录；最终工作树必须干净。

## PM 验收门槛

- 审查实际 diff 与新增 API/日志/soak 语义，复跑完整 backend/frontend 门禁。
- PM 独立跑短时 Mock 故障注入，核对临时数据库、清理与日志轮转。
- PM 在真实 OpenD 模式只读运行，验证 runtime-status、设置页、断连恢复、Moomoo Degraded 与 WallstreetCN 状态；D 不执行这一步。
- 30 分钟 D soak 是稳定性证据，不等于 PM 已完成真实交易时段长时间验收。

## 回滚

- 本任务形成一个或少量聚焦提交；回滚为 revert D 的提交。
- 不依赖删除默认数据库、用户日志或真实数据；soak 只使用 ignored 临时目录。

## 回传格式（必须严格使用）

### 变更文件

- 分支、最终 commit SHA；逐项列出文件及用途。

### 验证结果

- 列出实际命令、测试数量、lint/build、30 分钟 soak 的起止时间/采样数/重启数/退出码、证据路径与清理结果。
- 真实 OpenD/真实新闻/公网 smoke 必须写：`SKIPPED: PM-only real environment`。

### 待审问题

- 列出仍未解决的状态、日志、资源或长期运行风险；没有则写“无”。
