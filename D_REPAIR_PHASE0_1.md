# 同事 D 返修包：Phase 0 第 1 次窄返修

状态：🔵 返修中  
项目根目录：`C:\Users\suzix\OneDrive\Desktop\投资\market-news-radar`  
原分支：`review/phase-0-skeleton`  
审核基线：`1c71e260679f9555bdb291a9da1981e56d4b0da9`

## 阻断复现

按 README 从 `http://127.0.0.1:<frontend-port>` 打开 `next dev`，页面一直停在“正在检查后端连接…”。Next.js 服务器记录：

```text
Blocked cross-origin request to Next.js dev resource
To allow this host in development, add it to "allowedDevOrigins" in next.config.js
```

对照组：改用 `localhost` 且让后端 CORS 允许该 origin 后，Connected/Disconnected 均正常，说明后端和状态组件逻辑可用，缺口是 Next.js 开发资源 origin 配置。

另外，首次 `npm run dev` 会自动生成未跟踪的 `frontend/AGENTS.md`、`frontend/CLAUDE.md`。PM 测试后已删除；这会污染工作树并引入多余指令文件。

## 目标

只修复上述两个问题，使 README 指定的 `127.0.0.1` 开发入口可用，并让启动 dev server 后 Git 工作树保持干净。

## 允许修改

- `frontend/next.config.ts`
- `README.md`（只有启动/验收说明确有必要时）
- `CHANGELOG.md`（记录本次修复）

不要修改 PM 治理文件：`PROJECT_PROGRESS.md`、`HANDOFF.md`、`D_TASK_PHASE0.md`、`D_REPAIR_PHASE0_1.md`。

## 建议最小修复

在 `frontend/next.config.ts` 使用当前已安装 Next.js 16.3.4 明确支持的配置：

- `allowedDevOrigins: ["127.0.0.1"]`，允许任务包约定的本地开发入口加载 HMR/font 等开发资源。
- `agentRules: false`，禁止 `next dev` 自动生成 `AGENTS.md`/`CLAUDE.md`。

不要扩大到代理层、生产部署、HTTPS、WebSocket 或其他 Phase。

## 验收

1. `npm.cmd run lint` 通过。
2. `npm.cmd run build` 通过。
3. 使用独立端口启动 backend 与 `next dev`，从 `http://127.0.0.1:<frontend-port>` 打开页面：
   - backend 在线时，5 秒内显示 `Backend Connected`；
   - backend 停止后点击“重新检测”，显示 `Backend Disconnected`，页面不崩溃；
   - Next.js 日志不再出现 `Blocked cross-origin request to Next.js dev resource`。
4. 第一次启动与停止 `next dev` 后，`git status --short` 不出现 `frontend/AGENTS.md` 或 `frontend/CLAUDE.md`，工作树只包含本次有意修改。
5. 在原分支提交一次窄修复，不 merge、不 tag、不 release、不 deploy、不 force-push。

## 固定回传格式

### 变更文件

- 分支：
- commit SHA：
- 文件清单：

### 验证结果

- lint/build：
- 127.0.0.1 Connected/Disconnected 证据路径：
- Next.js 日志：
- `git status --short`：

### 待审问题

- 未解决项与风险；没有则写“无”。
