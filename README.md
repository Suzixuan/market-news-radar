# Market News Radar

面向美股自选池的本地实时新闻工作台。它把行情异动、公司新闻、板块关联和催化事件放进同一个桌面界面，重点回答两个问题：**发生了什么**，以及**为什么这条消息可能影响这只股票**。

项目默认可在完全离线的 Mock 模式运行；配置自己的数据源凭证后，也可使用 Alpaca News、Finnhub Quote / Company News 和 WallstreetCN 公开快讯。真实源不可用时，系统会明确显示缺少凭证、降级或断连状态，不会静默伪造实时数据。

## 主要功能

- 四栏桌面工作区：导航、自选股、新闻流、详情与催化事件。
- 自选股分组、行情变化、异动事件和 WebSocket 实时更新。
- 公司直接催化、行业/板块关联、宏观和交易型事件分类。
- 新闻标题中文翻译：中文标题为主，小字保留英文原题；未配置翻译服务时自动保留原文。
- 新闻去重、相关性过滤、限流、缓存、重试和数据新鲜度状态。
- 可独立于网页运行的 Telegram-first 通知骨架：离线回放、shadow 决策、持久化 outbox 和固定目标发送适配器；默认关闭。
- Mock / Cloud / Moomoo 三种互斥运行模式，状态和故障原因可在界面及诊断脚本中查看。
- SQLite 本地存储，API 凭证只从本机环境变量或忽略提交的 `.env` 读取。

## 技术栈

| 层 | 技术 |
| --- | --- |
| 前端 | Next.js 16、React 19、TypeScript |
| 后端 | FastAPI、Pydantic、HTTPX、WebSocket |
| 存储 | SQLite |
| 本地运行 | Windows PowerShell 脚本 |
| 测试 | pytest、ESLint、TypeScript、Next.js production build |

## 目录结构

```text
market-news-radar/
├─ backend/        FastAPI 应用、数据源适配器和测试
├─ frontend/       Next.js 桌面界面
├─ config/         自选股、异动阈值、新闻与关联配置
├─ scripts/        构建、启动、停止、诊断和离线验证脚本
├─ AGENTS.md       项目协作与数据真实性约束
└─ HANDOFF.md      当前公开版本与验证记录
```

## 环境要求

- Windows 10/11 与 PowerShell 5.1+
- Python 3.13
- Node.js 24 与 npm 11
- Git

PowerShell 可能拦截 `npm.ps1` 或虚拟环境激活脚本，因此下文直接使用 `npm.cmd` 和虚拟环境中的 `python.exe`。

## 快速开始：完全离线

```powershell
git clone https://github.com/Suzixuan/market-news-radar.git
cd market-news-radar

python -m venv backend\.venv
backend\.venv\Scripts\python.exe -m pip install -r backend\requirements-dev.txt
npm.cmd ci --prefix frontend --ignore-scripts

Copy-Item backend\.env.example backend\.env

powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build-web.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start-web.ps1 -Mode mock -OpenBrowser
```

默认地址：

- 前端：`http://127.0.0.1:3001`
- 后端：`http://127.0.0.1:8010`
- 健康检查：`http://127.0.0.1:8010/api/health`

停止服务：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\stop-web.ps1
```

只读诊断：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\doctor-web.ps1 -Mode mock
```

如需更换端口，构建和启动时必须使用同一组参数：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build-web.ps1 -BackendPort 8012 -FrontendPort 3012
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start-web.ps1 -Mode mock -BackendPort 8012 -FrontendPort 3012
```

## 使用真实云数据

复制 `backend/.env.example` 为 `backend/.env`，在本机填写以下变量：

```dotenv
MNR_ALPACA_API_KEY_ID=
MNR_ALPACA_API_SECRET_KEY=
MNR_FINNHUB_API_KEY=

# 可选：新闻标题翻译
MNR_DEEPL_API_KEY=
```

随后使用 Cloud 模式：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\start-web.ps1 -Mode cloud -OpenBrowser
```

| 模式 | 行情 | 主新闻源 | 补充新闻源 | 快讯 |
| --- | --- | --- | --- | --- |
| `mock` | 本地确定性数据 | 本地新闻 | 关闭 | 本地快讯 |
| `cloud` | Finnhub | Alpaca | Finnhub | WallstreetCN |
| `moomoo` | Moomoo OpenD | Moomoo OpenD | 关闭 | WallstreetCN |

`cloud` 模式不依赖 OpenD。`moomoo` 模式需要本机已运行 OpenD，并具备相应行情与新闻权限。缺少凭证或外部服务失败时，后端仍会保持可诊断状态，并在界面明确显示原因。

## Telegram-first（默认不发送）

新通知路径复用现有新闻 Provider、`NewsItem` 和 SQLite，不启动 FastAPI、Next.js、浏览器、OpenD 或本地模型。它不会删除原页面或原新闻库，也不会接管正在运行的 8035 Editorial 服务。

先执行完全离线回放；两个输出数据库都位于被忽略的 `.run` 目录：

```powershell
Push-Location backend
.\.venv\Scripts\python.exe -m app.alerts.cli replay `
  --fixture tests\fixtures\telegram_replay.json `
  --market-db ..\.run\telegram-replay-market.db `
  --state-db ..\.run\telegram-replay-state.db
Pop-Location
```

当现有网页/Provider 已经运行时，优先消费它持续更新的数据库，不再启动第二套 Provider：

```powershell
Push-Location backend
$env:MNR_ALERT_MODE="shadow"
.\.venv\Scripts\python.exe -m app.alerts.cli run --consume-existing-db --once
Pop-Location
```

该模式只读新闻入口并写独立 alert state；不会启动第二个采集器、网页或入站 Bot 消费者。Alert worker 的产品运行目标是 24/7，持续覆盖 overnight、premarket、regular、after-hours、周末和休市日。`session` 只是一项按 PT 计算的审计 metadata，不能参与重大新闻的过滤、排队或发送决策；标签计算失败时记为 `unknown` 并继续处理。`scripts\run-telegram-shadow-window.ps1` 可在任意时段运行，04:00–08:00 PT 只是一个高价值验收样本，不是启动门槛或生产运行窗口。

独立部署且没有现有采集进程时，才显式选择数据模式，例如 `scripts\run-alerts.ps1 -Mode shadow -ProviderMode cloud -Once`。`cloud` 会使用现有 Alpaca 主源与 Finnhub 补充源；不传 `-ProviderMode` 时保持项目现有 provider 配置，不能把默认 mock 结果称为真实新闻验证。独立采集首轮先完成有界回补，再把整库设为冷启动基线，不评估或推送历史回填。

安全边界：`MNR_ALERT_MODE=off`、`MNR_TELEGRAM_SEND_ENABLED=false`、`MNR_AI_ENABLED=false` 是默认值。真实发送还要求 `live` 模式、脚本的 `-AllowLive`、进程环境中的发送开关、有效 Bot token 和经人工核对的数字 chat ID。当前只提供可替换 AI 决策接口；在模型、适配器和日预算获批前，新闻记为 `REVIEW_PENDING`，不会把普通标题批量原样发送。

Linux 服务文件仅为未安装样板：`deploy/market-news-radar-alert.service.example`。新 worker 不使用 `getUpdates` 或 webhook，只调用出站 `sendMessage`。

## 自定义自选池与规则

- `config/watchlist.yaml`：分组、自选股和公司别名。
- `config/relations.yaml`：行业、板块和同业关系。
- `config/detection.yaml`：日内变化、跳空和成交量等异动阈值。
- `config/news.yaml`：同步周期、覆盖窗口、限流、缓存与重试参数。

这些配置在启动时读取。时间统一存储为 UTC，界面按本地时区展示。

## 开发与验证

```powershell
# 后端
Push-Location backend
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pip check
Pop-Location

# 前端
npm.cmd run lint --prefix frontend
frontend\node_modules\.bin\tsc.cmd --noEmit -p frontend\tsconfig.json
npm.cmd run build --prefix frontend

# 前端状态逻辑
node scripts\workspace-state.test.mjs
```

外部数据源测试使用固定 Stub 或显式跳过真实凭证；测试代码不会要求提交真实 API Key。

## 数据真实性与安全边界

- 只把可追溯的新闻时间、来源和行情写入事件链；无法可靠解析的时间不会被猜测补全。
- `backend/.env`、SQLite 数据库、日志、构建产物和运行记录均被 Git 忽略。
- API Key 只放在请求头中，日志会对常见凭证字段进行脱敏。
- 本项目是信息整理工具，不构成投资建议。不同数据源的套餐、延迟和速率限制会影响覆盖范围。

## 许可证

当前仓库未附带开源许可证。公开可见不代表授予复制、修改、分发或商业使用许可。
