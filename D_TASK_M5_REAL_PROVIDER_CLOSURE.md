# D 任务包：M5 桌面真实 Provider 收口（v0.4.1）

## 目标

在不改变既有判断口径、数据库 schema 与证据真实性边界的前提下，把桌面 production 入口从“真实行情 + mock 新闻”的混合状态收口为两个诚实、互斥的一键模式：

- `-Mode mock`：quote/search/flash 全部使用 mock；
- `-Mode moomoo`：quote=`moomoo`、search=`moomoo`、flash=`wallstreetcn`；任一真实源失败时显示真实 unavailable，不得回退 mock。

同时修复真实行情带毫秒时间无法转 UTC 的兼容问题。版本统一递增为 `0.4.1`。

## 分支与基线

- 从提交 `0f8ac7f3ab9264b554e8c6197f3aed730184a282` 创建并只写分支：`review/m5-real-provider-closure`。
- 不 merge、不 push、不 tag、不 release、不 deploy。
- 当前由 D 独占工作树；不要修改 PM 治理文件或本任务包。

## PM 已确认的真实环境证据

这些是脱敏契约 fixture，不要求、也不允许 D 登录真实账号或读取真实数据：

1. OpenD `127.0.0.1:11111` 可达，quote provider 可进入 `moomoo/connected`，12 只自选股返回行情。
2. 行情 SDK 的完整来源时间可为 `2026-09-10 11:17:47.670`。当前 `source_time_raw` 保留，但 `source_time_utc=null`，原因是解析器只接受秒精度。
3. Moomoo Search News 调用成功且原始结果非空，但 `publish_time` 可能只有 `9/10`。官方 v10.10 示例也使用月/日精度。
4. 现有解析器正确拒绝猜年份/时刻，但“原始非空、全部因时间精度不足丢弃”不应伪装为普通空结果或 connected。
5. 当前 `start-web.ps1 -Mode moomoo` 只注入 quote provider，运行态仍为 search=`mock`、flash=`mock_flash`；这种混合状态不得继续作为真实模式。

## 冻结数据与状态语义

### 行情时间

- `parse_ny_naive()` 必须兼容：
  - `YYYY-MM-DD HH:MM:SS`
  - `YYYY-MM-DD HH:MM:SS.ffffff`（1–6 位小数均可）
  - 既有 ISO `T` 形式及其小数秒等价形式
- 仍按 `America/New_York` 用 zoneinfo 转 UTC，不手工加减小时。
- 例：`2026-09-10 11:17:47.670` 必须得到 `2026-09-10T15:17:47.670000+00:00`。
- SDK 没有可靠 session 字段时继续 `UNKNOWN`，不得根据时钟猜 PRE/REGULAR/AFTER。

### 新闻时间

- 只有 `M/D`（如 `9/10`）不是可靠事件时间：不得补当前年、当天零点、抓取时间或任意时刻，不得写入 NewsItem、数据库、时间线或 evidence。
- Search News 原始结果非空、但全部因时间精度不足被丢弃时，必须显式进入 unavailable/degraded 状态，并给出稳定、可测试、无敏感信息的错误原因（建议包含 `insufficient_publish_time_precision`）。
- API 真正返回空列表时仍是合法空结果，不得误报 provider 故障。
- 完整且可靠的时间格式仍按既有契约解析，不能破坏 mock/full-timestamp 正例。
- 不新增隐藏接口、网页正文抓取或“从 URL 猜时间”。如认为必须改变 NewsItem/API/DB 时间契约，停止实现并在“待审问题”提出，不得自行改 schema。

### 运行模式

- `-Mode mock` 必须显式向 backend 启动环境注入：
  - `MNR_QUOTE_PROVIDER=mock`
  - `MNR_NEWS_PROVIDER=mock`
  - `MNR_FLASH_NEWS_PROVIDER=mock`
- `-Mode moomoo` 必须显式注入：
  - `MNR_QUOTE_PROVIDER=moomoo`
  - `MNR_NEWS_PROVIDER=moomoo`
  - `MNR_FLASH_NEWS_PROVIDER=wallstreetcn`
  - `MNR_MOOMOO_HOST/PORT`
- 启动输出必须列出 quote/search/flash 三个 provider，避免用户误判。
- OpenD TCP 不可达仍在启动前安全失败；可达但某个 provider 初始化/请求失败时，backend 和网页保持可用，失败源如实 unavailable，不静默换 mock。
- WallstreetCN 仍只允许既有固定公开 `https://wallstreetcn.com/live` 规则，不扩大域名、路径或登录态。

## 允许修改

- `scripts/start-web.ps1`、必要时 `scripts/web-common.ps1`、`scripts/doctor-web.ps1`
- `backend/app/core/time.py`
- `backend/app/providers/moomoo_news.py`
- 为准确传播既有 provider status 所必需的最小 backend service/API 文件
- 与本任务直接相关的 backend tests
- frontend 仅在现有设置页无法显示真实 provider 错误时做最小修改及测试
- `backend/app/core/config.py`、`backend/.env.example`、`frontend/package.json`、`frontend/package-lock.json`（仅统一版本 `0.4.1`）
- `README.md`、`CHANGELOG.md`

## 禁止事项

- 不修改 detection 阈值、催化分类、去重、限流、证据排序或解释文案口径。
- 不修改数据库 schema，不伪造/补全日期或时间，不把 date-only 新闻变成精确 UTC。
- 不保存或提交真实行情、新闻正文、账号、Token、Cookie、日志快照或凭证。
- 不登录/操控 OpenD，不使用 PM 的真实环境做验收；只用脱敏 fixture 和 mock/fake。
- 不进入移动端、PWA、Web Push、安装器、自动启动、交易接口或下单能力。
- 不增加第三方依赖，不做全局安装，不结束非本项目进程。
- 不修改 `PROJECT_PROGRESS.md`、`HANDOFF.md`、`D_TASK_M5_REAL_PROVIDER_CLOSURE.md` 或其他 PM 治理文件。

## 必须新增的回归

1. NY 时间的秒精度、`T` 形式和 1–6 位小数秒均正确转 UTC；DST 由 zoneinfo 决定。
2. `2026-09-10 11:17:47.670` 精确得到 `2026-09-10T15:17:47.670000+00:00`。
3. 缺日期、坏格式继续返回 None，不猜测。
4. Search News 完整时间正例继续生成 NewsItem。
5. 原始空结果返回空列表，不报错。
6. 原始非空且所有行都是 `9/10` 类 date-only 时：零 NewsItem，同时 provider status 明确 unavailable/degraded 与稳定错误原因；不得显示 connected/普通空结果。
7. 混合好/坏行时保留可靠行、丢弃坏行，不因单行击穿批次。
8. `-Mode mock` 与 `-Mode moomoo` 的三组环境变量映射有可独立运行的测试或纯函数证据，且没有静默 fallback。
9. 真实 search/flash 初始化失败时 `/api/health` 和页面不崩溃，状态准确。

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
```

再用离线 fixture 验证两个启动模式生成的 provider 环境映射；不要连接 PM 的真实 OpenD。运行产物必须继续位于 ignored 目录，最终 `git status --short` 只允许本任务的已提交改动。

## PM 验收门槛

- PM 审查实际 diff，复跑完整 backend/frontend 回归。
- PM 独立用真实 OpenD 验证：三 provider 状态、12 只行情、来源 UTC、Search News 的准确降级/可用状态、页面显示、断连恢复与无 mock 混入。
- 若 Moomoo 仍只提供 date-only 新闻，允许 Search News 明确 unavailable，但绝不允许伪造时间或把真实模式显示成 mock/connected。
- 不通过则只返修本任务范围；通过后再决定是否做交易时段持续运行测试。

## 回滚

- 本任务必须形成一个或少量聚焦提交；回滚方式为 revert D 的提交，不依赖删除用户数据或重建数据库。

## 回传格式（必须严格使用）

### 变更文件

- 分支、commit SHA；逐项列出文件及用途。

### 验证结果

- 列出实际命令、通过数量、lint/build 结果和离线 fixture 证据；未运行的真实 OpenD smoke 明确写 `SKIPPED: PM-only real environment`。

### 待审问题

- 列出仍未解决的时间精度、provider 状态或契约风险；没有则写“无”。
