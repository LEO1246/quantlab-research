# Agent 工作约定

正式项目真相来源为 [产品](docs/PRODUCT.md)、[架构](docs/ARCHITECTURE.md)、[接口](docs/INTERFACES.md)、[金融规则](docs/FINANCIAL_RULES.md)、[测试](docs/TEST_POLICY.md)及[审查](docs/REVIEW_POLICY.md)；实施状态见 [Sprint 0](tasks/SPRINT_0.md)。聊天、交接和模型意见不能覆盖正式规范；矛盾和未决设计交项目负责人。

主控负责分工、权限、证据与集成；Codex 负责核心开发，DeepSeek 负责数据适配与普通开发，GLM 独立设计测试，智谱 GLM-5.3 官方 API 高风险只读审查（与测试者分开）。以上是角色安排，必须用已确认 Provider/Model ID，任务记录不得声称未发生的调用。

- 开工前在任务中记录依赖、输入、允许/禁止路径、负责人、独立测试者、审查者、验收物及回退。并行写入必须各用独立 Git Worktree；不同上下文或 cwd 不是沙箱。
- 禁止把密钥放入仓库、任务、日志、提示词；禁止未经审批更改 Profile、额度或外发数据。策略角色不能改变撮合/费用/OOS 权限；严禁自动访问真实交易账户。
- 未完成权限隔离、独立测试及审批前，不扩大因子自动化，不启动真实交易。路由或证据失败就记录失败并停止，不静默替换模型或删除测试。
