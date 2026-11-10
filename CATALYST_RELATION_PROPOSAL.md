# Catalyst Relation Proposal — Phase B.5

日期：2026-09-14  
状态：本阶段已实现展示层派生；暂不迁移数据库。

## 当前契约

API 为每个 CatalystEvent 增加 `symbol_relations`：

- `DIRECT`：新闻事件直接属于该 ticker。
- `SYMPATHY`：同行、产业链或主题轮动关系。
- `MARKET_CONTEXT`：宏观、行业综述或交易背景。
- `UNRELATED`：已有事件影响记录，但新闻证据不能证明关系。

该字段由 primary NewsItem 的确定性相关性、Catalyst 类型以及 `relations.yaml` 共同计算。它解决“一条 Catalyst 对多个 ticker 全都显示为直接催化”的误导，同时不改 Quote、Incident、MoveDetector 或现有 SQLite schema。

## 为什么本阶段不落库

现有 CatalystEvent 只保存事件、影响标的和证据引用，没有稳定的逐 symbol 关系枚举列。强行落库需要 schema 迁移、历史回填和旧客户端兼容策略，超出 Phase B.5 的最小修复范围。当前派生结果完全由已存证据和版本化配置重算，可审计、可回滚。

## 可选后续方案

如真实使用证明需要冻结当时判断，可在独立阶段新增 `catalyst_symbol_relations` 表：`catalyst_event_id`、`symbol`、`relation`、`reason`、`resolver_version`、`created_at_utc`，并以 `(catalyst_event_id, symbol)` 为唯一键。迁移前必须先定义历史回填、配置版本和 API 向后兼容；本阶段不执行该方案。
