# 接口规范

以下是职责边界及最小字段；存储类型、时区序列化和错误合同待独立用例及 ADR 确认。时间比较必须采用明确时区，禁止以入库时间替代历史可知性。

| 接口 | 输入 → 最小输出 | 不变量 |
|---|---|---|
| PIT 查询 | `as_of, universe, fields, snapshot_id` → `symbol, trade_date, period_end, announced_at, available_at, ingested_at, source_version` 及请求字段 | `available_at <= as_of`；公告修订和股票池按当时生效版本，保留原始来源 |
| 因子计算 | PIT 视图和因子版本 → `trade_date, symbol, factor_name, value, available_at, version` | 元数据记录依赖列、窗口、代码哈希、截面/行业处理 |
| 策略/组合 | 因子与允许的约束 → `as_of, symbol, target_weight, strategy_id, model_version` | 无真实订单权限；不修改规则、成本或 OOS 权限 |
| 回测 | 目标组合、行情快照、授权规则和费用版本 → 订单、拒绝、成交、成本项、现金、持仓、净值 | 成交时点晚于形成决策所需数据；账本能独立核对 |
| 实验/报告 | 快照、代码、配置及上游结果 → 指标、差异、失败状态和可追溯工件 | 记录代码提交、数据/规则版本和配置摘要；失败不丢弃 |
