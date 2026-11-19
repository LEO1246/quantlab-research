# Sprint 0 任务、依赖与验收

已批准：在 `D:\quant` 初始化 Git；在隔离 Profile 验证内置 Teams、官方原生 Codex 和官方 API 路由。DeepSeek 与智谱 GLM 官方 API 合计试用总上限仍为人民币 500 元；不启用 Gemini，不自动转拨原预留额度；付费前按[模型矩阵](../docs/operations/MODEL_MATRIX.md)落实限额与对账，不修改日常 Profile。当前 Git 初始化和合成同模型分工 PoC 不等于完整 Sprint 0 验收。

```text
GOV-001 → ENV-001 → AGENT-004
GOV-001 → AGENT-001 → AGENT-002 → AGENT-003
[AGENT-002 + AGENT-003 + AGENT-004] → DATA-001 → DATA-002 → QUANT-001 → REPORT-001
```

| ID / 依赖 | 预定主责 / 独立验证 | 最小验收证据 |
|---|---|---|
| GOV-001 / 无 | 主控 / 负责人 | 正式规范基线；独立测试、费用/撮合/OOS 边界和关键设计的批准记录 |
| ENV-001 / GOV-001 | DeepSeek / GLM | Windows 干净环境重建日志、锁文件、pytest/Ruff 运行记录；先由主控只读检查 |
| AGENT-001 / GOV-001 | 主控 | 安装与 Profile 版本、插件来源/权限、隔离与恢复证据；不得提交凭据或配置备份 |
| AGENT-002 / AGENT-001 | 主控 / GLM（路由可用后） | 各真实模型 ID、请求时间和标识、官方用量；单独区分官方原生 Codex 与社区订阅；费用上限 |
| AGENT-003 / AGENT-002 | 主控 / 独立测试 | Teams 正常任务、依赖阻塞、消息、失败和恢复的可核对日志 |
| AGENT-004 / ENV-001 | Codex + DeepSeek / GLM | 两个独立 Worktree、分支提交、互不覆盖证据、集成测试和回退 Commit；权限拒绝另测 |
| DATA-001 / AGENT-002、003、004 | DeepSeek / GLM | 获准来源的少量日线、覆盖/缺失、许可、快照哈希与字段检查；不接入交易账户 |
| DATA-002 / DATA-001 | Codex / GLM | 独立 PIT-01/02 标准答案和 pytest；GLM-5.3 只读审查、负责人批准 |
| QUANT-001 / DATA-002 | Codex / GLM | 候选工具兼容性及因子→权重→含成本账本→报告；和手算对账；GLM-5.3 只读审查 |
| REPORT-001 / QUANT-001 | 主控 / GLM Flash 测试、GLM-5.3 审查 | 用量与日志合并归档、版本、失败/缺陷和回退说明；人工签收 |

上表为待派工，不代表已分配或启动。各任务开工前补齐任务书：输入、写入范围、禁止范围、测试/审查者、验收、回退和风险级别。AGENT-002/003/004 或金融标准案例失败时不得放开后续自动化。仍待批准：真实数据源及许可，撮合与费用的官方标准案例；未获批可做合成样本准备，不启动平台实现。
