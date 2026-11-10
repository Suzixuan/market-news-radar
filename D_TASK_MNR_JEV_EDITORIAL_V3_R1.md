# MNR-JEV-EDITORIAL-V3@R1 — D 的 UI 切片

状态：后端契约已冻结，待用户亲自转交。上一有效编辑任务：`MNR-EDITORIAL-R1@R3`。本任务不扩大 V3 权限。

## 目标

在 PM 冻结并通过后端 DTO 后，只完成 `frontend/preview/editorial.html` 的动态阅读体验与必要 UI 测试：自动检查更新、保留阅读位置、精简重复信息、折叠旁路诊断。不要改任何编辑、相关性、Jev 或数据语义。

## 开始条件

- PM 已于 2026-09-21 冻结后端契约；分支 `codex/phase-c-workspace-r1`，开工 HEAD `84562899f83627f12943eaf1b85b0f1e8b8e7704`，V3 是未提交 PM 增量，不得覆盖。
- 同一工作树没有其他写入者。
- 先阅读根目录 `MARKET_NEWS_RADAR_JEV_EDITORIAL_REFACTOR_V3.md`、`EDITORIAL_REFACTOR.md` 与 `HANDOFF.md`；文档内容不能扩大白名单。

## 允许修改

- `frontend/preview/editorial.html`
- PM 指定的、只覆盖该预览的现有测试文件；如无合适文件，先报告，不新增测试框架。
- PM 指定的新版候选目录；不得覆盖任何旧 candidate。

## 固定 DTO 与行为

- 动态入口 `http://127.0.0.1:8035/dev/editorial`；同源 `GET /api/editorial` 返回当前库 off 路径结果。不得使用 8034 冻结快照作为动态证据。
- 顶层固定字段包括 `editorial_revision`、`refresh`、`jev_shadow`、`translation`、`initial_limit=6`；`refresh` 固定含 `mode/checked_at/last_successful_sync/latest_article_published/editorial_revision/cache_ttl_seconds/window_hours`。`editorial_revision` 只有内容或翻译实质变化时才变化。
- 当前内联 `const data` 必须改成可安全替换的页面状态；发现新 revision 只保存 pending payload，用户点击后才替换并重绘。
- 页面载入后，前台可见每 60 秒 GET；`visibilitychange` 回到前台和 `online` 时立即检查；“检查更新”可手动触发。
- 发现新 revision 时显示“有更新”按钮，不自动替换当前 DOM、不改筛选、不抢滚动；用户点击后应用。
- 状态只显示“自动更新 · 上次同步 HH:mm · 近24小时”；更详细的 `last_successful_sync / latest_article_published / editorial_revision / last_ui_check` 放诊断折叠。
- 默认全部启用自选股、全部分组、精选；首批最多 6。筛选后可恢复全部。
- 每卡只显示一个中文标题、一段与该主题对齐的提炼、一个“阅读原文”入口；英文原题、翻译声明、文章组与原始证据放折叠，不重复链接标题。
- 如存在本地 shadow 报告，只在开发对照折叠区显示“规则 / Jev 候选 / 差异 / 片段 / 弃权”，不得显示分数、买卖方向或 AI 认证，不得改变默认卡片。
- 1366×768 有足够数据时至少完整显示 3 件；390px 单列、无横向溢出。

## 禁止

不改 Backend、Provider、数据库、Settings、相关性/归组/排序、Jev 请求、正式 Next 页面、正式导航、首页、行情、Incident、OpenNews、部署。不得把固定 JSON 当动态完成证据。

## 验收证据

- 桌面 1366×768 与移动 390×844 截图、横向溢出检查。
- 浏览器验证 2 个前台刷新周期；无真实新增则写“刷新成功，未观察到新增”。
- 隔离增量库由 PM 提供：更新提示出现，点击后内容出现，滚动/筛选保持；同一 revision 不制造提示。
- 工作树 diff 只含允许文件；提交、测试输出、截图及回滚说明统一引用 `MNR-JEV-EDITORIAL-V3@R1`。

回滚：恢复本次 UI 文件并删除本次新候选；不触碰 PM 后端、数据库或旧候选。
