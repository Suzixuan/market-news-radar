# D 任务包：M4 桌面 Web 日用化收口

## 0. 目标与基线

- 仓库：`C:\Users\suzix\OneDrive\Desktop\投资\market-news-radar`
- 分支：`review/m4-desktop-web-runtime`
- 代码起点：`cb4c01e8824f604e1d24fdfd324d1fe9364b0892`
- PM 治理基线：以派发消息中包含本任务包的完整 commit SHA 为准。
- 当前版本保持 `0.4.0`；本轮是 Windows 桌面 Web 运行收口，不创建新视觉候选。

当前页面主链已经由 PM 在开发态跑通，但仍需要手动开两个终端、设置环境变量，并且本机 `8000` 被 Windows 排除、`127.0.0.1:3000` 被其他应用占用。目标是让用户能在 Windows 上稳定、一键、可诊断地以 production 模式使用网页，而不是继续依赖 Next.js dev server。

## 1. 必须完成

### A. 一键构建与启动

在项目内新增清晰的 Windows PowerShell 入口，建议放在 `scripts/`：

- `build-web.ps1`：检查项目本地 Python/Node 依赖，运行 frontend production build；必须在 build 前明确注入实际 API base URL。
- `start-web.ps1`：启动 FastAPI 与 `next start`，两端都显式绑定 `127.0.0.1`，默认使用项目专用端口 backend `8010`、frontend `3001`；等待 health 与页面就绪后再报告成功，可选打开浏览器。
- `stop-web.ps1`：只停止本启动器创建并能核验身份的进程；绝不按端口、进程名或模糊匹配误杀其他应用。
- `doctor-web.ps1`：只读检查 Python/Node/npm、`.venv`、`node_modules`、production build、端口、CORS/API base、OpenD 本地端口可达性和当前服务 health，给出可操作结果。

具体文件名可小幅调整，但必须保留等价的 build/start/stop/doctor 能力。脚本使用 Windows 原生 PowerShell，不引入 Docker、WSL、全局安装或新第三方依赖。

### B. 端口与进程安全

- 默认端口固定为 `127.0.0.1:8010` 与 `127.0.0.1:3001`，不得依赖 IPv4/IPv6 双栈碰巧分流。
- 启动前检查端口。若被占用，默认安全失败并输出地址、端口、PID 与可获得的进程信息；不得自动结束占用者、不得随机换端口后让 CORS/API base 失配。
- 允许用户通过参数同时覆盖端口；覆盖后必须同步生成精确的 `MNR_CORS_ORIGINS` 和 build-time `NEXT_PUBLIC_API_BASE_URL`。
- 保存本启动器创建的 PID、启动时间、命令/工作目录或等价可核验身份到被 `.gitignore` 覆盖的运行目录。停止时至少复核 PID 与进程身份；记录过期时只清理本项目运行记录，不结束不匹配进程。
- 后端或前端任一启动失败时，清理本次已创建的另一端进程并返回非零；不得留下半启动状态。

### C. production 与状态诚实

- 日用启动必须是 `next build` 产物 + `next start`，不得使用 `next dev`，页面不能出现 Next Dev Tools / dev overlay。
- 默认 `-Mode mock`，页面与启动输出明确写明当前为 mock；支持显式 `-Mode moomoo`，但只做本地 OpenD `host:port` 可达性预检和环境配置，不读取账号、权限、凭证或真实数据。
- `moomoo` 模式下 OpenD 不可达时必须安全失败或明确 unavailable，禁止静默回退为 mock。
- 不在仓库写入 `.env`、Token、账号信息、真实行情/新闻、数据库或运行日志；运行产物进入现有 ignored 目录。
- 启动成功的判据至少包括：backend `/api/health` 200、frontend 200、页面可读到 backend；仅“进程存在”不算成功。

### D. 日用文档

- 更新根 `README.md`，把过期的 M3 candidate.1 待审描述改为当前真实状态。
- 给出首次构建、日常启动、停止、诊断、端口覆盖、mock/moomoo 模式示例。
- 明确 `127.0.0.1:3000` 是其他应用，禁止用户或脚本误杀；本项目默认使用 `http://127.0.0.1:3001`。
- 文档不得把尚未做的真实 OpenD 行情/新闻 smoke 写成已通过。

## 2. 允许路径

- `scripts/**`（新增）
- `README.md`
- `frontend/README.md`
- `frontend/package.json`、`frontend/package-lock.json`（只有脚本入口确有需要时）
- `backend/tests/**`（仅与启动/配置边界相关的最小回归）
- `frontend/**` 中与运行状态展示直接相关的现有文件（只有 mock/moomoo 标识确实缺失时做最小修改）
- `.gitignore`（只为新增运行记录/日志目录，禁止放宽敏感文件忽略规则）
- `CHANGELOG.md`

如需超出允许路径，先停止并在 `待审问题` 中说明，不得自行扩大。

## 3. 禁止事项

- 不修改行情、新闻、催化判断、限流、数据库 schema、REST/WS 契约或证据语义。
- 不连接或操作真实用户账号，不索取/读取/提交凭证，不保存真实市场快照。
- 不继续移动端 candidate.3，不做 PWA、service worker、Push、浏览器通知或新 UI 设计。
- 不安装全局软件，不新增第三方运行依赖，不结束其他项目进程。
- 不修改 `PROJECT_PROGRESS.md`、`HANDOFF.md`、`AGENTS.md` 或任何 `D_TASK*` / `D_REPAIR*`。
- 不 merge、push、tag、release、deploy、force-push。

## 4. 验收证据

至少完成并回传以下真实命令及退出结果：

```powershell
cd C:\Users\suzix\OneDrive\Desktop\投资\market-news-radar

# 静态检查
git diff --check <PM治理提交>..HEAD

# 后端完整回归
cd backend
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pip check

# 前端完整回归与 production build
cd ..\frontend
npm.cmd ci --ignore-scripts
npm.cmd run lint
npm.cmd run build

# 回到项目根：按最终脚本真实执行
cd ..
# doctor 应能报告本机默认冲突，不杀任何占用进程
# 用项目专用默认端口完成 production 启动与 smoke
# 运行 stop 后确认只有本启动器的两个进程退出、端口释放
```

必须提供以下运行级证据：

1. clean start：production 启动成功，`/api/health`、frontend、`/api/quotes`、`/api/market-events` 返回预期；主页显示 `Backend Connected` 与明确 mock 状态。
2. 页面路径：桌面浏览器真实操作 `/ → /event/{id} → /watchlist → /settings → /`；无 dev overlay，详情 id 与 API 一致。
3. disconnect/recover：只停止本项目 backend，页面显示 Disconnected/未知且保持可用；重新启动 backend 后自动恢复 Connected。
4. collision safety：用可控占用程序占用测试端口，启动器非零退出、打印归属信息、不结束占用程序；测试结束只清理自己创建的可控进程。
5. stale PID safety：伪造或过期运行记录不得导致停止无关进程。
6. partial failure cleanup：模拟 frontend 或 backend 启动失败，另一端不得残留。
7. stop：正常停止后两个项目端口均释放；重复 stop 幂等。
8. moomoo readiness：仅记录 OpenD 本地端口检查结果；本机不可用时精确写 `SKIPPED/UNAVAILABLE`，不冒充真实行情/新闻通过。

运行日志和临时证据放在 ignored 目录；回传关键摘要与路径，不提交数据库、日志或真实数据。

## 5. 提交与回传

- 在 `review/m4-desktop-web-runtime` 上提交一个完整、可审的 commit。
- 最终只按三个标题一次性回传：
  - `变更文件`：分支、最终 commit SHA、文件清单。
  - `验证结果`：命令、退出结果、production/浏览器/碰撞/停止证据路径。
  - `待审问题`：未解决项与风险；无则写“无”。

完成不等于验收通过；PM 将独立复跑并决定是否放行。
