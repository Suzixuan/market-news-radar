# 同事 D 任务包：Phase 0 Windows 项目骨架

状态：⚪ 待用户转交  
项目根目录：`C:\Users\suzix\OneDrive\Desktop\投资\market-news-radar`  
权威计划：`C:\Users\suzix\OneDrive\Desktop\投资\market-news-radar-project-plan-v1.md`  
当前切片：仅 Phase 0  
建议分支：`review/phase-0-skeleton`

## 目标

在 Windows 本地建立一个可重复启动、可测试的最小骨架：FastAPI 后端、Next.js + TypeScript 前端、SQLite 初始化、三份 YAML 配置、统一 Settings、结构化日志和健康检查。首页只显示后端 Connected/Disconnected。

## 已确认环境

- Windows / PowerShell
- Node.js `v24.16.0`
- npm `11.13.0`
- Python `3.13`
- Git `2.54.0.windows.1`
- 不使用 Docker、WSL 或全局配置改写

依赖必须安装在项目内：Python 使用 `backend/.venv`；Node 依赖使用 `frontend/node_modules`。不要要求或修改全局 Codex、Node、Python 配置。

## 允许修改

- `backend/**`
- `frontend/**`
- `config/watchlist.yaml`
- `config/relations.yaml`
- `config/detection.yaml`
- `.gitignore`
- `README.md`
- `CHANGELOG.md`
- 如项目尚未初始化 Git，可在本项目根目录初始化并创建 `review/phase-0-skeleton` 分支

治理文件 `PROJECT_PROGRESS.md`、`D_TASK_PHASE0.md`、`HANDOFF.md` 由 PM 维护，不要修改。

## 必须实现

1. FastAPI 后端，提供 `GET /api/health`。
2. 健康响应至少稳定包含：`status: "ok"`、应用名和版本；不能泄露环境变量或路径。
3. Next.js + TypeScript 前端；首页请求后端健康接口并明确显示 `Backend Connected` 或 `Backend Disconnected`，失败时页面仍可正常渲染。
4. SQLite 初始化代码：数据库目录不存在时可创建；用最小 smoke test 证明数据库可连接、建表或执行读写。
5. 统一 Settings，读取 `.env` 与 YAML；提交 `.env.example`，不提交真实 `.env`。
6. 创建可解析的 `config/watchlist.yaml`、`config/relations.yaml`、`config/detection.yaml`。内容保持最小但字段结构能承接计划书；阈值不得写进业务代码。
7. 结构化日志至少包含 timestamp、level、component、message；不得记录 API key、cookie、token、password。
8. README 写清 PowerShell 下的环境创建、依赖安装、backend/frontend 启动、测试和 build 命令。
9. CHANGELOG 记录 Phase 0。
10. 添加最基本自动测试，覆盖健康接口、配置读取、SQLite 初始化/读写；前端至少通过 lint 与 production build。

## 明确禁止

- 不连接、安装或调用真实 Moomoo/OpenD。
- 不实现行情订阅、WebSocket 行情流、MoveDetector、新闻 provider、去重/排序、催化判断、AI、PWA、Push。
- 不抓取 Moomoo App UI，不接 WallstreetCN。
- 不加入自动交易、券商下单、Docker、任务队列、复杂迁移框架或计划外功能。
- 不提交密钥、Cookie、Token、密码、数据库文件、日志、虚拟环境或 `node_modules`。
- 不修改计划书和 PM 治理文件；不 merge、不 tag、不 release、不 deploy、不 force-push。

## 接口与兼容边界

- 后端默认：`http://127.0.0.1:8000`。
- 前端默认：`http://127.0.0.1:3000`。
- 允许通过环境变量覆盖后端 API base URL；默认值仅用于本地开发。
- 若前后端分端口访问，CORS 只允许显式配置的本地 origin，不使用生产式 `*`。
- 数据库时间语义从第一天按 UTC 设计；Phase 0 不需要真实市场时间逻辑。
- 依赖版本应锁定或留下可重复安装的清单；优先兼容当前 Python 3.13、Node 24 和 Windows PowerShell。

## 验收命令与证据

D 完成后必须自己运行，并保留完整输出；PM 会独立复跑。

```powershell
# Backend（具体激活/安装命令以 README 为准）
cd backend
python -m pytest

# Frontend
cd ..\frontend
npm run lint
npm run build
```

还需做一次真实 smoke test：

1. 启动 backend，访问 `http://127.0.0.1:8000/api/health`，保存响应。
2. 启动 frontend，打开 `http://127.0.0.1:3000`，确认显示 `Backend Connected`。
3. 停止 backend，刷新或重试，确认显示 `Backend Disconnected` 且页面不崩溃。
4. 记录 SQLite 初始化/读写证据，以及三个 YAML 均可解析的测试结果。
5. 若有 Git：提交到 `review/phase-0-skeleton`，报告 commit SHA；无远端时不要创建远端或 push。

## 完成定义

以下全部满足才可回传：后端测试通过、前端 lint/build 通过、健康接口真实响应成功、前端连接/断开两种状态真实显示、SQLite 与 YAML 检查通过、README 命令可在当前 Windows 环境复现、无 Phase 1+ 代码和敏感文件。

完成后停止，不进入 Phase 1。

## 固定回传格式

### 变更文件

- 分支：
- commit SHA（无 Git 时列文件路径与 SHA256）：
- 文件清单：

### 验证结果

- 运行命令：
- 退出码/结果摘要：
- `/api/health` 响应：
- UI Connected/Disconnected 证据路径：
- SQLite/YAML 证据：

### 待审问题

- 未解决项与风险；没有则写“无”。

