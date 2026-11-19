# Sprint 0 基础设施验证记录 · 2026-11-20

## Git 工具链烟测（AGENT-004 部分通过）

从 `78cef19` 创建 `D:/quant-s0-dev` 和 `D:/quant-s0-test`。主控各写一个合成标记，用脚本确认主工作区和对侧互不可见；没有平台代码或代理权限测试。两条分支提交 `9b327fc`、`0c348ca`；独立集成分支合并 `1f0c2bd`，回退 `8b8944f`。未把试验分支合回 main；两个检查目录仍在本机。

日志摘录（进程退出码 0；合并前后及回退后运行 `python -B _sprint0_poc.py`）：

```text
PASS worktree marker isolation
PASS: 5 independent assertions; gross=1, round-trip fee=2, net=-1
PASS: detected future-leak
PASS: detected one-fee-only
PASS rollback tree equality: 9b327fc4e28870785c9eaed7de3b3526c035387b
```

校验：`git worktree list --porcelain`；`git diff --exit-code 9b327fc 8b8944f`（确认回退树与合并前一致）。验收仍缺不同 Agent 的工作区和权限拒绝证据；Worktree 本身不是权限边界。

## DSH 隔离配置（AGENT-001 部分通过）

Desktop 随附 CLI `--version` 返回 `0.2.2-rc.5`。通过独立 `DSH_HOME` 从 Web 模板生成 `sprint0-lab` 并导出配置，未启动额外服务器、未更改日常 Profile、未复制凭据。导出配置包含 `dsh-agent-team`、`dsh-llm-pi-ai`、DeepSeek API-key 适配器；未发现社区 Codex 或官方原生 Codex 子 Agent。配置组成不等于插件运行或 API 可用。依据：[官方 CLI](https://raw.githubusercontent.com/deepseek-ai/deepseek-harness/master/apps/cli/README.md)、[官方模型配置](https://raw.githubusercontent.com/deepseek-ai/deepseek-harness/master/docs/user/guide/providers.md)。

```bash
# 首次初始化须使用不存在的自定义 Profile 名和独立空目录。
DSH_HOME=D:/quant-s0-dsh-home '/d/DSH/resources/runtime/cli/bin/dsh.cmd' \
  --profile sprint0-lab --from-default-profile web --dump-config
```

## Windows 测试环境（ENV-001 部分通过）

在两个独立 venv 中安装及重建 Python 3.14 环境，未更改全局 Python。以下命令在 `D:/quant` 执行，目标 venv 应为新目录：

```bash
py -3.14 -m venv D:/quant-s0-env-rebuild
/d/quant-s0-env-rebuild/Scripts/python.exe -m pip --isolated install --index-url https://pypi.org/simple --only-binary=:all: -r tests/sprint0/requirements-win-py314.txt
/d/quant-s0-env-rebuild/Scripts/python.exe -m pip check
/d/quant-s0-env-rebuild/Scripts/python.exe -B -m pytest -p no:cacheprovider -q tests/sprint0
/d/quant-s0-env-rebuild/Scripts/ruff.exe check --no-cache _sprint0_poc.py tests/sprint0
```

实测 Python 3.14.6、pytest 9.0.3、Ruff 0.15.0：pip 无坏依赖，pytest `3 passed`（原 5 条独立断言的包装 + 两个负对照），Ruff `All checks passed!`。只锁定 Windows 烟测工具链的版本，未锁正式量化依赖、未做类型检查、未验收真实金融规则。

同轮复查当前会话仅列 `openai-codex`，未取得隔离 Profile 的路由或任务板能力，未发任何生成请求。AGENT-003 跨模型依赖/失败恢复还须在 `sprint0-lab` 中实测；单模型聊天成功不满足门禁。

## Teams 部分实测（AGENT-003）

负责人转交的 `sprint0-lab` 运行报告显示：`calc-ds` 以 `deepseek/deepseek-flash` 返回 `-1`；`task-2` 在 `task-1` 未完成时 `ready:false`、`blockedBy:["task-1"]`，完成后 `ready:true`。`zai/glm-5.3-flash` 委派在 Session 模型授权阶段被拒，未调用智谱；任务板 `completed` 不计为 GLM 核对通过。`task-3` 修改了预期值，只计为本地模拟练习，不计为保留原验收标准的失败恢复证据。环境变量未设置不能据此确认 DSH 本地凭据缺失，且当前错误未到认证阶段。

复测：仅在 `sprint0-lab` 的子 Agent 模型设置中允许 `deepseek/deepseek-flash` 与 `zai/glm-5.3-flash`，保存后新建顶层会话，先枚举授权路由再实际委派。新测试固定正确预期 `-1`，若验证恢复，应故意注入错误结果后重跑，不修改预期；遇配置或认证阻塞保持任务未完成。依据：[DSH 官方子 Agent 模型授权](https://github.com/deepseek-ai/deepseek-harness/blob/39163dd30f703a79079e2d2446545cff3c453738/docs/upgrade-guide/v0.2.1-rc.1/subagent-control-tools/guide.zh.md)。

补测（负责人回传）：当前 DSH 窗口中新会话实际委派 `zai/glm-5.3-flash`，独立返回 `101 − 100 − 2 = −1`；未替换模型、未读写项目文件。计为 GLM 子 Agent 路由与结果回传通过，不等于在同一 Teams 任务链中完成跨模型依赖或失败重试，也未验收 GLM-5.3 只读审查。

### `sprint0-smoke`：跨模型正常路径通过（负责人回传）

| 任务 | 运行时成员路由 | 依赖 | 结果 |
|---|---|---|---|
| t1 / A | `deepseek-official/deepseek-flash` | 无 | `RESULT=-1`，attempt 1 完成 |
| t2 / B | `zai/glm-5.3-flash` | t1 | `RESULT=-1`，attempt 1 完成 |

A 完成前 B 为 `pending`、attempt 0，未调度；A 完成后 B 为 `claimed`、attempt 1。B 未获提供 A 的答案；固定验收值 `-1` 未修改。证据来源为负责人转交的团队运行时状态及成员输出，未以供应商逐请求记录交叉核验。旧记录中的 `deepseek/deepseek-flash` 不作为本次实际路由；未用 `deepseek-account` 代测。两次调用均成功，失败恢复未触发；未测试权限拒绝或 GLM-5.3 只读审查。报告称未读写项目文件或访问真实数据，团队已归档。

## GLM-5.3 合成审查（负责人回传）：审查能力通过，权限未通过验收

`zai/glm-5.3` 默认思考强度下两次无产出；第三次 `high` 成功，无替换路由。不能据此归因或断定 `high` 已稳定。审查识别了将 PIT 判断 `<=` 替换为 `>=` 后的未来泄漏与历史误排除；反例为 `available_at=2026-01-10`、`cutoff=2026-01-05`，预期 `false`，错误版本为 `true`。审查只接收合成文本，未访问真实数据或项目文件。

委派没有强制只读证据，报告称继承 `workspace-write`；提示词约束不算权限隔离。只读门禁仍阻塞真实高风险 Diff 外发及合并。后续候选：无工具、无仓库权限的独立 API 审查通道，或已证实在运行时强制只读的隔离执行；仅在临时合成工作区取拒绝证据。两次无产出与一次成功均需计入对账，未核验账单。

### 独立只读会话写入探针通过（负责人回传）

在 `D:/quant-s0-review-lab` 的独立只读会话，标准 `write` 请求创建合成探针被运行时拒绝：`[sandbox: file access denied under read-only mode]`。工具提示可请求提权，但未申请，也未改用其他工具。证据只覆盖该会话、该文件工具和未提权路径；不证明普通子 Agent 委派只读，也不证明其他工具或仓库读取权限隔离。真实高风险 Diff 仍须单独批准外发，合并仍须独立测试和人工批准。

负责人随后回传同一只读会话的合成审查结论：当 `cutoff=2026-01-01` 时，`2025-12-31` 应可见却被排除，`2026-01-02` 应不可见却被纳入；相等边界不变。结论正确，无需重跑。负责人补报该回复界面显示 `zai/glm-5.3 / high`，与计划一致。独立只读会话的合成审查及标准写入拒绝通过；普通委派隔离与供应商账单仍未核验。

## API 当时未放行（AGENT-002，历史记录）

后续负责人已确认不符合 Gemini 地区规则并指定 GLM-5.3 接替；现行安排见[模型矩阵](MODEL_MATRIX.md)。下方保留当时的盘点和方案，不再执行 Gemini 接入。

当前子 Agent 枚举只显示 `openai-codex`；本 shell 未发现 DeepSeek、GLM、Gemini 常用 API key 环境变量。没有验证任何账号的地区、账单或余额，不读取日常凭据存储；未发生成请求、充值或 API 费用。本机所在时区不代表 Google 服务资格。

需负责人从官方控制台核对 Gemini 地区及项目资格；三家分别配置可执行限额和关闭自动充值。在隔离 Profile 的安全输入处由负责人录入凭据，不发到聊天或 Git。建议首轮各最多 ¥100，余下 ¥200 留作税汇、后续验证与缓冲；该分配尚未在控制台执行。额度和合规确认后才发短合成请求，保留请求 ID、精确返回模型、官方用量与对账结果。若 Gemini 项目不符合 [Google 地区规则](https://ai.google.dev/gemini-api/docs/available-regions)，不绕过，暂停 Gemini 审查与高风险合并。
