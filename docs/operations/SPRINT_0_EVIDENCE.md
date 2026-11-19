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

## API 当时未放行（AGENT-002，历史记录）

后续负责人已确认不符合 Gemini 地区规则并指定 GLM-5.3 接替；现行安排见[模型矩阵](MODEL_MATRIX.md)。下方保留当时的盘点和方案，不再执行 Gemini 接入。

当前子 Agent 枚举只显示 `openai-codex`；本 shell 未发现 DeepSeek、GLM、Gemini 常用 API key 环境变量。没有验证任何账号的地区、账单或余额，不读取日常凭据存储；未发生成请求、充值或 API 费用。本机所在时区不代表 Google 服务资格。

需负责人从官方控制台核对 Gemini 地区及项目资格；三家分别配置可执行限额和关闭自动充值。在隔离 Profile 的安全输入处由负责人录入凭据，不发到聊天或 Git。建议首轮各最多 ¥100，余下 ¥200 留作税汇、后续验证与缓冲；该分配尚未在控制台执行。额度和合规确认后才发短合成请求，保留请求 ID、精确返回模型、官方用量与对账结果。若 Gemini 项目不符合 [Google 地区规则](https://ai.google.dev/gemini-api/docs/available-regions)，不绕过，暂停 Gemini 审查与高风险合并。
