# D 返修包：M6 第 1 次窄返修

## 结论

M6 当前不通过验收。保留现有未提交实现，不要重做 runtime-status、日志或设置页；本次只修复 soak 采样节拍并补齐交付闭环。

## 精确现场

- 分支：`review/m6-desktop-observability-soak`
- PM 派发基线：`2a89c6c`
- 当前没有 D 提交；现有 M6 代码仍是工作树修改，必须完整保留。
- 未完成证据：`.run/soak/m6-30min-final/` 只有 `150` 条样本，起止约 `13:16:56 -> 13:42:59`，不足 30 分钟；无 `summary.json`、无退出码，运行结束时曾残留 `8010/3001` 服务。
- PM 已清理残留服务并独立通过：backend `178 passed`、`pip check`，frontend `npm ci`、lint、production build。
- PM 使用任务书指定的 Windows PowerShell 跑 1 分钟短测：两次 backend-only 重启、SQLite quick_check、端口/PID 清理均成功，但计划 `12` 次实际 `17` 次。`scripts/soak-web.ps1` 在剩余时间不大于 `SampleSeconds` 时不再 sleep，形成密集轮询，违反固定采样间隔语义。

## 允许修改

- 保留并提交原任务包 `D_TASK_M6_DESKTOP_OBSERVABILITY_SOAK.md` 已允许的现有 M6 文件。
- 本次新增代码修改只允许：
  - `scripts/soak-web.ps1`
  - 与采样节拍修复直接相关的测试或 README/CHANGELOG 说明（如确有必要）
- 不修改 `AGENTS.md`、`PROJECT_PROGRESS.md`、`HANDOFF.md`、原任务包或本返修包。

## 必须修复

1. 修复末段忙循环：采样必须按单调的计划时间调度，直到请求的墙钟时长完成；不能在最后一个间隔内无等待地重复请求。
2. 摘要必须同时记录请求时长和真实经过时长，并能核对完整 30 分钟；不得只把参数值写成实际时长。
3. 对正常完整运行，样本数应与计划值一致，或只允许由两次重启造成、可解释且有明确上界的差异；不得以 `80%` 样本阈值掩盖中断、挂起或错误节拍。
4. 新增一个短时可复现检查，能在 Windows PowerShell 下抓住“计划 12 次却产生 17 次”这种过采样；不得依赖公网、OpenD、真实数据或长达 30 分钟才发现节拍错误。
5. 失败和正常结束都继续严格清理本工具创建的进程、PID 记录和端口；不得删除用户数据或误杀无关进程。

## 必跑验收

先完成短测，再执行正式长测；不要在长测尚未结束时回传完成。

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\soak-web.ps1 -SelfTest
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\soak-web.ps1 -Mode mock -DurationMinutes 1 -SampleSeconds 5 -RunId m6-repair-short
```

短测必须退出 `0`，摘要 PASS，真实经过至少 1 分钟，采样无末段忙循环，两次重启成功，`quick_check=ok`，端口释放且 PID 记录清空。

然后使用一个全新 RunId 跑真正不中断的 30 分钟命令：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\soak-web.ps1 -Mode mock -DurationMinutes 30 -SampleSeconds 10 -RunId m6-repair-30min-final
```

正式长测必须满足：

- 退出码 `0`、`summary.json` 为 PASS；
- 可核对的真实起止时间和真实经过时长不少于 30 分钟；
- 两次 backend-only 断开/恢复真实发生；
- 每周期 health、production 页面、runtime-status、quote/provider 检查通过；
- `PRAGMA quick_check=ok`；
- 结束后 `8010/3001` 释放，backend/frontend PID 记录均清空；
- 保留新的 ignored 证据目录，不覆盖或伪装之前的中断证据。

最后复跑：

```powershell
cd backend
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m pip check
cd ..\frontend
npm.cmd ci --ignore-scripts
npm.cmd run lint
npm.cmd run build
cd ..
git diff --check 2a89c6c..HEAD
git status --short
```

## 提交与回传

- 将原 M6 允许范围内的现有实现与本次修复形成一个或少量聚焦提交；最终工作树必须干净。
- 不 merge、push、tag、release、deploy，不运行真实 OpenD 或公网请求。
- 最终只用三个标题：`变更文件`、`验证结果`、`待审问题`。
- 回传最终 commit SHA、实际命令/退出码、backend 测试数量、frontend lint/build、短测与 30 分钟长测的起止时间/真实经过时长/计划与实际采样数/重启数、证据路径、quick_check、端口/PID 清理结果；未验证项如实写明。
