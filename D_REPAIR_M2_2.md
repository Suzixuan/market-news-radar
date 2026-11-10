# 同事 D 返修包：M2 第 2 次极窄返修

返修基线：`36cc88144adabcaaaac19a1c40fa8d4f80cafa11`
目标分支：`review/m2-news-catalyst`
目标版本：保持 `0.3.0`

## 结论

第 1 次返修的定向功能与完整回归均已通过，但 ASCII 词边界修复仍有一个同类漏口，会继续产生错误的 DIRECT/MACRO 催化。只修这一处，不重做其他 M2 能力。

## 唯一阻断问题

`backend/app/services/market_keywords.py` 虽已让英文关键词走 token/短语匹配，但：

- `COMPANY_EVENT_WORDS_ZH` 仍包含 ASCII 字符串 `fda`；
- `MACRO_MARKERS_ZH` 仍包含 ASCII 字符串 `cpi`；
- `match_any_cjk()` 对该列表全部做裸子串匹配。

因此 ASCII 词边界仍可被绕过。

PM 独立复现：

```text
has_company_event_word("afdata platform launch") -> True
has_macro_marker("cpilot platform") -> True
has_macro_marker("acpi subsystem") -> True

标题：LITE unveils AFData platform
related_symbols：[]
MarketEvent.catalyst_type -> DIRECT
```

最后一项会把并非 FDA/财报/合同等公司事件的普通标题写成“LITE 出现直接公司事件”，违反“无证据不编因果”的阻断门槛。

## 修复要求

- 所有纯 ASCII 关键词必须只走现有 token/连续短语匹配，不能进入 CJK 子串路径。
- 可将重复的 `fda`、`cpi` 从中文列表移除（英文列表已有），或让 `match_any_cjk()` 强制忽略不含 CJK 字符的条目；选择最小且不重复的实现。
- 增加列表级防回归：中文关键词集合中的每个条目必须实际包含 CJK 字符，或测试证明 ASCII 条目不会走子串路径。
- 保留正例：独立词 `FDA` 和 `CPI` 仍分别命中公司事件、宏观事件。
- 增加构建器级负例：`LITE unveils AFData platform` 必须为 `UNKNOWN` 且 evidence 为空；`cpilot platform`、`acpi subsystem` 不得判为 MACRO。

## 允许修改

- `backend/app/services/market_keywords.py`
- `backend/tests/test_repair_m2_1.py`，或新增一个只覆盖本问题的 M2 测试文件
- `CHANGELOG.md`（仅在现有 `0.3.0` 下追加一句本次修正）

## 禁止事项

- 不修改其他实现、数据库、API、配置、前端、治理文件、任务包或计划书。
- 不进入 Phase 6–7，不改版本号。
- 不访问真实 OpenD、网页、账号或凭证。
- 不 merge、push、tag、release、deploy 或 force-push。

## 验收

1. 上述 3 个函数级负例全部返回 `False`。
2. `LITE unveils AFData platform` 构建为 `UNKNOWN`，evidence 为空。
3. 独立词 `FDA approval` 与 `CPI inflation` 正例仍命中。
4. 定向测试通过；完整 `python -m pytest -q` 与 `pip check` 通过；`git diff --check` 通过；提交后 `git status --short` 为空。
5. 前端与依赖未变化，复用 PM 已验证的 `npm ci/lint/build` 证据，不需要重跑。

## 固定回传格式

完成后一次性回传：

### 变更文件

- 分支、PM 治理基线、最终 commit SHA、精确文件清单

### 验证结果

- 按验收 1–5 给出命令和结果

### 待审问题

- 只列真实未解决项；不要自行宣布通过 PM 验收
