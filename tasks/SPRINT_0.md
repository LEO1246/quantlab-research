# Sprint 0 任务、依赖与验收

全项目当前阶段见[项目进度](../docs/PROJECT_STATUS.md)。本页保留 Sprint 0 基础门禁和当时的取证状态，不作为当前阶段的派工入口。

## Sprint 0 取证状态（2026-11-25）

**通达信是本地离线回测主数据，BaoStock 仅作辅助对照。** 不把 BaoStock 询证设为通达信离线验证的前置；不自动请求行情、换源或扩样。Tushare 与 RQAlpha 的[既往评估](DATA_001_PLAN.md)是技术证据，不是当前数据路线或正式回测引擎选型。

- [本地数据目录说明](<D:/QuantLab/data/lake/README.md>)：通达信原始包 `D:/QuantLab/data/raw/tdx/hsjday.zip`；全量原始查询库 `D:/QuantLab/data/lake/tdx-full-daily-20261123/daily.sqlite3`，入库回执记 12,264 个成员、29,923,550 条记录。原始归档不等于全量字段或回测可用性验收。
- [双 ETF 价格快照回执](<D:/QuantLab/data/lake/tdx-etf-q1-2025/verification.json>)：`530180`、`159320`，2025 年一季度各 57 个交易日，共 114 行；仅该范围的价格尺度与覆盖有独立复核。量额、复权及全量跨品类口径不可推定。仓外候选与抽点证据见 [DATA-001 执行记录](DATA_001_EXECUTION_BRIEF.md)。
- [双 ETF 离线信号验证](TDX_ETF_OFFLINE_SIGNAL.md#L15-L20)已内部通过：DeepSeek 整包交付，主控独立复跑 16 项合成测试、核对 56 个信号日与 112 个确切比值及名次，同一源库重复运行输出字节一致。正式 DATA-001 验收、DATA-002、QUANT-001、自动采样和交易均未放行；此结果不验证成交或策略收益。
- [工作流](../docs/DSH_DEVELOPMENT_WORKFLOW.md)：GPT 主控、`active` 中指定的 DeepSeek 开发会话，插件双向回传已验证；[合成试跑](WF_PILOT_001.md)内部通过，Gemini 外审未执行。[基础设施](SPRINT_0_DEV_FOUNDATION.md)有合成隔离、集成及回退证据；[运行门禁](SPRINT_0_RUNTIME_GATE.md)记录 AGENT-003 已按负责人批准的直派恢复口径内部通过，AGENT-002 官方请求级对账仍待可用明细。普通直派证据不等于 Teams 或实际采样通道的硬隔离。

- [双 ETF 限定研究首跑](ETF_RESEARCH_FIRST_RUN_001.md#主控验收)已内部验收，使用负责人批准的样本内假设；不算正式回测放行。后续同类研究按[金融规则](../docs/FINANCIAL_RULES.md#离线研究门禁p0-与-p1)区分 P0 硬拦截和 P1 假设放行，以预先冻结的充分条件和实质性阈值签收，不因资料缺失临时加码。

## 正式任务依赖（不变）

```text
GOV-001 → ENV-001 → AGENT-004
GOV-001 → AGENT-001 → AGENT-002 → AGENT-003
[AGENT-002 + AGENT-003 + AGENT-004] → DATA-001 → DATA-002 → QUANT-001 → REPORT-001
```

| ID / 依赖 | 预定主责 / 独立验证 | 最小验收证据 |
|---|---|---|
| GOV-001 / 无 | 主控 / 负责人 | 正式规范基线；独立测试、费用/撮合/OOS 边界和关键设计的批准记录 |
| ENV-001 / GOV-001 | DeepSeek / 独立验证 | Windows 干净环境重建日志、锁文件、pytest/Ruff 运行记录；先由主控只读检查 |
| AGENT-001 / GOV-001 | 主控 | 安装与 Profile 版本、插件来源/权限、隔离与恢复证据；不得提交凭据或配置备份 |
| AGENT-002 / AGENT-001 | 主控 / 独立核对 | 各实际模型 ID、请求时间和标识、官方用量与费用上限；订阅和按量 API 分开记，历史路由保留原证据 |
| AGENT-003 / AGENT-002 | 主控 / 独立测试 | 负责人已批准普通直派加主控恢复；保留失败阻断、固定验收及修复后放行证据，不宣称 Teams 自动恢复通过 |
| AGENT-004 / ENV-001 | 主控组织 DeepSeek / 独立验证 | 两个独立 Worktree、分支提交、互不覆盖证据、集成测试和回退 Commit；权限拒绝另测 |
| DATA-001 / AGENT-002、003、004 | DeepSeek / 独立审查 | 获准来源的少量日线、覆盖/缺失、许可、快照哈希与字段检查；不接入交易账户 |
| DATA-002 / DATA-001 | DeepSeek / 独立标准答案与外审 | PIT-01/02 的独立标准答案与 pytest、正式强制只读外审、负责人批准 |
| QUANT-001 / DATA-002 | DeepSeek / 独立标准答案与外审 | 候选工具兼容性及因子→权重→含成本账本→报告；和手算对账、正式强制只读外审、负责人批准 |
| REPORT-001 / QUANT-001 | 主控 / 按风险独立验证 | 用量与日志合并归档、版本、失败/缺陷和回退说明；人工签收 |

[历史 BaoStock 一次性探针](DATA_001_PROBE_READINESS.md#L58-L72)是已使用的窄范围例外，不授权重跑、扩样或自动取数。[BaoStock 许可核查](DATA_001_ADMISSION_RECONCILIATION.md)仅供该辅助来源重开时参考。[GOV-001](GOV_001.md)和[审查政策](../docs/REVIEW_POLICY.md)的正式门禁不变；撮合、费用等正式标准仍需负责人批准。开工先记录范围、许可、依赖、验收和回退；不因本页更新而放行实现、外审材料、合并或交易。
