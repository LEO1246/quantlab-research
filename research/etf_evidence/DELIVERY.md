# ETF 数据与评估底座 · 首包（合成工程原型与证据契约）

范围仅 `research/etf_evidence/`；`research/phase1`—`phase3` 未改。未联网、未读真实/历史/custody/全量库、未改权限、未发布、未外发。

## 交付物

| 文件 | 作用 |
| --- | --- |
| `evidence.py` | PIT 公司行为证据（公告/可用/生效、版本、更正取代）、双轨（原价 vs 复权信号）、逐会话 `signal_decision` 透传 |
| `ledger.py` | 独立持仓/资金账本：登记日冻结权益、除息日应收、派发日转可用、拆分改份额与取消旧目标、预算按新份额重估 |
| `contracts.py` | 每日开盘可买/可卖状态（停牌/晚复牌/一字涨跌停/UNKNOWN fail-closed）与 IS/OOS 单次解封状态机 |
| `run_synthetic.py` | 合成端到端演示（现金分红 + 1→2 拆分），输出 `out/ledger.json` |
| `tests/test_etf_evidence.py` | 22 项 |
| `TEST_LOG.txt` | 原 196 通过 / 1 已知跳过 + 新增 22 项 |

## 关键口径

- **双轨**：原价只用于成交、定量、估值；复权轨只进信号，逐点用同一决策时点可见的已生效行为重算。更正只在可用后生效，早期决策点重算结果不变。
- **信号决策**：适配层产出 `{time_of_day, utc_offset}`，交给 Phase 1 校验入口；不接受单一全局截止时间。
- **现金分红**：登记日收盘冻结 100 份；除息日确认应收 100（此时 100 份×9 元 + 应收 = 净值不变，且不在含息市值上重复计）；派发日只搬账。派发前应收不可花；除息后买入不享有，登记后卖出仍按权益入账。
- **拆分**：1→2 时 100×10 变 200×5，净值不变，开盘预算按新份额重估，旧数量目标显式取消；零碎份额无依据时直接拒绝（`rounding` 缺省即拒绝）。
- **交易状态**：全日停牌与晚复牌双向禁；一字涨停只拦买、一字跌停只拦卖，且必须来自开盘价位证据；仅用收盘推得的“一字”标为研究假设、不能冒充开盘证据；无证据一律 `UNKNOWN` 双向禁。
- **IS/OOS**：研究只读 IS；OOS 读取拒绝、路径穿越拒绝；单次解封后一次性评估，二次解封拒绝；`physical_isolation` 恒为 False，`claim_isolated()` 直接拒绝。**未建立 OS 级隔离，不改真实 ACL。**

## 测试

| 套件 | 结果 |
| --- | --- |
| Phase 1 合成 | 84 通过 |
| Phase 2 合成 | 25 通过 |
| Phase 1 独立探针 | 18 通过 |
| Phase 3 | 70 项：69 通过、1 系统跳过（OS 符号链接受本机沙箱限制） |
| etf_evidence（新增） | 22 通过 |

即原 196 通过 + 1 已知跳过复跑通过，另加 22 项新用例（含手算 100×10、1 元/份、除息 9 元、应收 100、净值不变；1→2 拆分净值不变且预算不双计；拆分零碎份额拒绝；未来公告不改变过去信号；状态 fail-closed 与解封拒绝）。

## 明确未覆盖（不得据此声称已证实）

- 无真实行情、无历史归档、无供应方整表；所有数字来自合成夹具。
- 无物理 OOS 隔离、无独立保管端、无 ACL 变更；仅程序契约与合成拒例。
- 标的扩展（20 只初选 / 15–30 目标）、IS/OOS 日期、真实源准入均未开始，需另行授权。
- 零碎股、不同交易制度（T+0/跨境等）未兼容，遇未证规则一律 fail closed。

## 复跑

```bash
cd D:/QuantLab/work/active/etf-evidence-upgrade-001/research/etf_evidence
python -B -m unittest discover -s tests
python -B run_synthetic.py --out out
```

回退：删除 `research/etf_evidence/` 即可；旧 Phase 1–3 与基线不受影响。

## v2 复核退修（四项）

1. **PIT 截断与前视**：`adjusted_series` 只返回决策当日及更早的会话（未来价格一律不出现）；**已公告未生效的动作不调整历史点**；后复权改为以生效日为锚的连续乘数（拆分按 `ratio_den/ratio_num` 连续换基），现金分红必须带证据支持的 `adjust_factor`，缺失即 fail closed；同一 as-of 重算结果与缓存时点一致，晚到更正不改变过去决策点的输出。`run_synthetic` 不再手写每步：改为数据驱动流程（登记→除息→派发→拆分→下一开盘撮合），`signal_decision` 通过 `phase1_signal_decision()` 交给真实 Phase 1 加载器，合法/晚到两条完整入口用例分别验证接受与拒绝。
2. **状态证据**：仅给开盘高低价一律 `UNKNOWN` 双向禁；`OPEN`/一字上下必须来自开盘快照（bid/ask、来源、时点、证据号）与正式限价规则（上/下限、规则号），用 `Decimal` 精确比较；收盘反推的一字标为研究假设且无法通过 `validate()`。
3. **账本与撮合**：`opening_budget` 返回份额与名义额两部分（现金/敞口口径分开）；拆分不再默认 floor，缺规则时对零碎份额直接拒绝，已挂起目标显式返回 `SPLIT_REBASED` 取消记录；新增 `Ledger.execute()` 按方向状态、先卖后买、冻结+保留占预算、现金含费分离的真执行步骤，ORACLE A/B/C 全部可复算（分红表 1000/1000/1050/1050；拆分后预算 1100 成交 B、1099 拒绝且现金不变；净值 1150）。
4. **分区授权**：`SealedStore` 状态落盘为只增授权（`_auth/state.json`），新对象无法重发票；清单绑定 IS/OOS 日期（严格不重叠）与两个面板摘要；按路径分量拒绝跨分区与 `..`；`physical_isolation` 恒 False，`claim_isolated()` 直接拒绝。

### 测试（实际，`TEST_LOG.txt`）

| 套件 | 结果 |
| --- | --- |
| Phase 1 | 84 通过 |
| Phase 2 | 25 通过 |
| Phase 1 独立探针 | 18 通过 |
| Phase 3 | 70 项：69 通过、1 系统跳过 |
| etf_evidence（新增/更新） | 23 通过 |
| 主控 3 项合成反例 | 3 通过（exit 0） |

仍未覆盖：真实行情/历史/物理 OOS/权限隔离；标的扩展与真实源准入另批。

## v3 复核收尾（四项硬边界）

1. **as-of 与前视**：决策截止日只由含时区的决策时刻推导；`as_of_session` 仅可收窄（取 min），未来日期不外泄。后复权改为**保留旧锚**：拆分生效日之后的价格乘 `ratio_num/ratio_den`（10→5 变为 10→10），现金分红用证据因子反向还原；生效前不改。
2. **状态证据**：盘口快照必须同一标的、同一交易日、时间不晚于当日开盘截止（09:30 本地）；限价规则需 `rule_version` 且在快照时刻已可知；仅价格条不给方向，未知一律 `UNKNOWN`。
3. **账本撮合**：`Ledger.execute` 把不可卖持仓（哪怕不在目标里）按开盘前价值冻结、保留项计入预算，预算只比成交额、佣金单独从现金扣除；停牌 A 持 100、预算 150 时 B 100 被拒且现金不变；无持仓时买 B 100 后现金 99.97（费 0.03）。
4. **分区授权**：`evaluate_once` 记录已执行状态（落盘），第二次调用拒绝；开票时绑定实际面板摘要（有面板则绑定，变更即拒），不称 OS 级隔离。

### 测试（实际，`TEST_LOG.txt`）

| 套件 | 结果 |
| --- | --- |
| Phase 1 | 84 通过 |
| Phase 2 | 25 通过 |
| Phase 1 独立探针 | 18 通过 |
| Phase 3 | 70 项：69 通过、1 系统跳过 |
| etf_evidence | 23 通过 |
| 主控 7 项合成反例 | 7 通过（exit 0） |

未覆盖不变：真实行情/历史、物理 OOS、权限修改、标的扩展与真实源准入。

## v4 真正端到端（REVIEW v3）

1. **数据驱动 CLI**（`run_cli.py`，替代只报 helper）：合成夹具 → `build_phase1_config` 用真实 `phase1.load_dataset` 校验（含逐会话 `signal_decision` 透传）→ 每日用 `adjusted_series` 在**同一决策时点**截断取信号 → 收盘发目标（`core.shares_for` 定量）→ **次日开盘**用 `Ledger.execute` 按方向状态撮合 → 公司行为与状态按日合流（记录日收盘冻结、除息应收、派发转现金、拆分改份额并取消旧目标）→ 同一本账输出逐日现金/应收/市值/净值。
2. **分区契约**（新 `partition.py`）：读取**外部预写可信清单**（票号、IS/OOS 日期与面板摘要）；未授权时 OOS 永不打开；授权绑定清单摘要、IS 摘要与策略指纹；`evaluate_once` 原子消耗票据，指纹不符或面板被改即失败且票据作废；`claim_isolated()` 拒绝，`physical_isolation` 恒 False。

### 实际结果（`TEST_LOG.txt`）

| 套件 | 结果 |
| --- | --- |
| Phase 1 | 84 通过 |
| Phase 2 | 25 通过 |
| Phase 1 独立探针 | 18 通过 |
| Phase 3 | 70 项：69 通过、1 系统跳过 |
| etf_evidence | 28 通过（含端到端时间线：买入 9099.73 → 除息应收 100 → 派发 9199.73 → 拆分 200 份，逐日现金+市值+应收=净值） |
| 主控 7 项合成反例 | 7 通过 |

合成示例（`fixtures/end_to_end.json`）演示 2025-01-08 买入 100 份、01-09 除息应收 100、01-10 派发与 1→2 拆分后 200 份，净值逐日守恒。仍不覆盖真实行情/历史/物理 OOS/权限修改。

## v5 两项硬失败修复（REVIEW v4）

1. **CLI 使用配置决策时点与两套预算**：统一由夹具 `decision`（如 15:10）生成信号可用时间与 PIT 截止；信号通过已审 `build_view` 排除当日全天停牌；定量用 `per_symbol_budget`，组合上限用 `portfolio_budget`，不再用组合预算给单标的下单。15:10 截点用例现得 A 200 份 + B 100 份、现金 160.00。
2. **分区授权**：取消通用 `read_oos`，OOS 字节只在 `evaluate_once` 内部打开；授权时锁定清单摘要、IS/OOS 起止日期与策略指纹并校验 IS 面板日期；执行前先原子写入 `SPENT`（失败也作废），随后内部读取并核对 OOS 摘要与日期区间。

### 实际结果（`TEST_LOG.txt`）

| 套件 | 结果 |
| --- | --- |
| Phase 1 | 84 通过 |
| Phase 2 | 25 通过 |
| Phase 1 独立探针 | 18 通过 |
| Phase 3 | 70 项：69 通过、1 系统跳过 |
| etf_evidence | 28 通过 |
| 主控 7 项 | 7 通过 |
| 主控 v4 两项 | 2 通过 |

仍未覆盖：真实行情/历史、物理 OOS、权限修改、标的扩展与真实源准入。

## v6 保管合成最后一块（REVIEW v5）

- **票据绑定存储的权威值**：`evaluate_once` 使用授权时写入的 `state["oos_expected"]` 与 `state["manifest_sha256"]`，不再读当下 manifest 摘要；授权后清单被改即拒。
- **独占且持久的消耗标记**：在校验/打开评估内容之前，用 `O_CREAT|O_EXCL` 在 `_auth/spent` 创建一次性标记；并发第二个评估直接拒绝，失败重试同样拒绝，标记不随失败回滚。
- **其它拒绝**：OOS 面板无会话（空日期）拒绝；指纹不符先占票再拒；IS 面板日期必须在锁定区间。
- **独立可复跑回执**：`verify_partition.py` 在临时合成店上逐场景输出 JSON 回执（正常授权评估、授权后清单变化、空日期、指纹不符、失败重试、两进程并发），`all_pass: true`。

### 实际结果（`TEST_LOG.txt`）

| 套件 | 结果 |
| --- | --- |
| Phase 1 | 84 通过 |
| Phase 2 | 25 通过 |
| Phase 1 独立探针 | 18 通过 |
| Phase 3 | 70 项：69 通过、1 系统跳过 |
| etf_evidence | 31 通过 |
| 主控 7 项 | 7 通过 |
| 主控 v4 两项 | 2 通过 |
| 分区回执脚本 | all_pass: true |

仍未覆盖：真实行情/历史、物理 OOS、权限修改；不阻塞主控长窗工程近似的数据准备。

## v7 公开公告覆盖矩阵（13 只非宽基）

仅新增 `public_coverage/`，未动引擎与既有测试。窗口 2023-01-01 至 2026-11-23（沪深本地日），全部日期精度 `date-only`。

| 覆盖情形 | 基金 |
| --- | --- |
| 有金额与四个日期的现金分红 | 510880（2023/2024/2025）、515180（2023） |
| 二级索引显示窗口内无现金分红 | 512890、512800、512690（512170、515790 为成立以来 0 次） |
| 官方年报「过去三年未分配」 | 512880、515030、516160（只覆盖对应年度现金分配） |
| 2023 报告期未分配（官方报告） | 512010 |
| 现金分红未知 | 512480、512660（年报有分配表，未取到数值，不推断） |
| 窗口内份额分拆 | 512800 于 2025-07-04 按 1:2（二级索引，官方待核） |
| 拆分/折算未知 | 其余大多数（已在矩阵中标出） |

产出：`public_coverage/coverage_matrix.json`、`build_matrix.py`（离线校验，输出基金/行为/声明数与未知清单）、`README.md`（口径、限制、复跑）。

### 实际结果（`TEST_LOG.txt`）

| 套件 | 结果 |
| --- | --- |
| Phase 1 | 84 通过 |
| Phase 2 | 25 通过 |
| Phase 1 独立探针 | 18 通过 |
| Phase 3 | 70 项：69 通过、1 系统跳过 |
| etf_evidence | 35 通过 |
| 主控 7 项 / v4 两项 | 7 / 2 通过 |

限制：二级索引非原始证据；年报「无现金分配」只证对应年度、不证无折算；本矩阵不构成历史数据可用性证明；7 只宽基由主控核对。

## v8 份额动作账本修复（REVIEW v6）

- **只转换目标证券**：`apply_split` 不再循环改写全部持仓；其它证券份数与现金完全不动（A 100→200 时 B 75 保持 75）。
- **使用公告规则**：支持 `exact / floor / ceil / round_half_up`；516160 的 30912005:100000000 向上取整得 31 份，现金 7 不变。
- **先校验后落账**：余数不合规则、缺失持仓、重复应用都在修改前拒绝，持仓/现金/已应用标记保持原样。
- **奇零仓与挂起目标**：转换后非整百份显式标记 `odd_lot`；挂起目标只取消目标证券，其它证券目标保留。
- 新增 5 项账本测试（多仓、向上取整、精确余数拒绝、目标取消范围、缺仓无副作用）；主控 `check_etf_split_inventory.py` 2 项通过。

### 实际结果（`TEST_LOG.txt`）

| 套件 | 结果 |
| --- | --- |
| Phase 1 | 84 通过 |
| Phase 2 | 25 通过 |
| Phase 1 独立探针 | 18 通过 |
| Phase 3 | 70 项：69 通过、1 系统跳过 |
| etf_evidence | 40 通过 |
| 主控 7 项 / v4 两项 / 拆分探针 2 项 | 7 / 2 / 2 通过 |

覆盖矩阵同步补录 512480（1→2，exact）与 516160（0.30912005，ceil），日期精度仍为 date-only。

## v9 拆分合并的完整入口语义（REVIEW v7）

- **未持仓也照常走**：拆分/合并不再无条件 `apply_split`。目标证券未持有时跳过份额换算（不报错、不改现金仓位），信号仍由 PIT 证据按生效日重定基。
- **只取消目标证券**：旧基准目标只从待执行目标中移除该证券；同期其它证券订单保留并照常撮合。
- **持仓续持口径**：已持仓的拆分证券，取消旧目标后按**拆分后份数**写回待执行目标（显式 `continuation: true`），避免“目标里缺 key”被误读成 sell-to-zero 而错卖拆分仓。
- **完整入口覆盖**：新增 `SplitInventoryCliTests` 两条——未持仓拆分（结果仅买 B、A 不进入持仓）与已持仓拆分（A 份数精确翻倍、仅取消 A、B 订单照常执行）。
- 账本层仍保持“只转换目标证券、ceil/floor/exact 规则、失败不改账、奇零标记”。

### 实际结果（`TEST_LOG.txt`）

| 套件 | 结果 |
| --- | --- |
| Phase 1 | 84 通过 |
| Phase 2 | 25 通过 |
| Phase 1 独立探针 | 18 通过 |
| Phase 3 | 70 项：69 通过、1 系统跳过 |
| etf_evidence | 42 通过 |
| 主控 7 项 / v4 两项 / 拆分探针 2 项 | 7 / 2 / 2 通过 |

示例：拆分日既无持仓也无误卖，`continuation` 为 false 时其它订单照常；有持仓时 100→200 份并按 200 份续持，现金与股息应收不变。

## v10 无指令日的拆分语义（REVIEW v8）

- **quiet day 不造单**：`pending is None`（没有任何交易指令）时，拆分只做份额换算与信号重定基，**不**写入任何续持目标，撮合不产生新订单，其它证券不被误卖。
- **分明三种情形**：无指令（保持 None）；已有目标且包含该券（取消旧目标，已持仓则按拆后份数续持，`continuation: true`）；已有目标但明确不含该券（视作显式清仓，不续持）。
- **覆盖**：新增“无指令日拆分”CLI 用例（零订单、无持仓变化、`continuation: false`）；主控 `check_etf_split_no_pending.py` 2 项通过，`check_etf_split_inventory.py` 2 项通过。

### 实际结果（`TEST_LOG.txt`）

| 套件 | 结果 |
| --- | --- |
| 无指令拆分探针 | 2 通过 |
| 拆分账本探针 | 2 通过 |
| Phase 1 | 84 通过 |
| Phase 2 | 25 通过 |
| Phase 1 独立探针 | 18 通过 |
| Phase 3 | 70 项：69 通过、1 系统跳过 |
| etf_evidence | 43 通过 |
| 主控 7 项 / v4 两项 | 7 / 2 通过 |

示例：拆分生效日无指令、无持仓时 `orders.trades` 为空；有指令时仅取消被拆分证券的旧目标，其余订单照常。

## v11 二次外审 BLOCK 六项修复（接管主控越权代码）

| 项 | 改法 |
| --- | --- |
| P0-1 IS 未来事件泄露 | `write_db` 写库前按 `allowed = set(sessions)` 过滤：actions 用 `ex_date in allowed`，factors 用 `date in allowed`；新增测试把 OOS 期 action/factor 塞进 payload，断言 IS 库两者都不含该行 |
| P0-2 受控开箱与预热锁 | 新增 `open_oos()` 上下文管理器：先追加 `SEAL_OPENED` 审计，再解密到临时目录，`try/finally` 无论正常或异常都删除明文；`decrypt` 改为私有 `_decrypt`。新增 `OosWindow`：`phase=='warmup'` 或 `date < eval_start` 一律 `metric_only`，`require_tradeable()` 直接抛 `PermissionError` |
| P0-3 句柄与首日回绕 | `load_events` 改 `try/finally: db.close()`；`build()` 中 `position == 0` 抛 `ValueError`，不再 `sessions[-1]` 回绕 |
| P1-4 除息日直接入账 | `Ledger.post_ex_date_cash()`：无 record/pay 日期时按除息日收盘持仓直接入现金（幂等）；已有显式登记路径保持不变 |
| P1-5 口令与 chmod | 删除 `os.chmod`；口令只从 `OOS_PASSWORD` 或显式 `password_from_env_or_file(path)` 读取，缺失即 `RuntimeError`，绝不写工作区明文 |
| P1-6 测试补齐 | 新增越界断言、开箱审计与临时明文清理（成功与失败）、warmup 禁止下单、口令缺失拒绝、除息直接入账三例、首日事件拒绝 |

### 测试

venv `D:/QuantLab/work/active/gbbq-venv/Scripts/python.exe`，`TMP/TEMP` 指向工作树内临时目录：

`python -B -m unittest discover -s tests` → **64 项通过**（原 56 + 新增 8）。

### 提交状态（BLOCKER）

本会话无法完成 git 提交：worktree 的 git 目录在 `D:/QuantLab/repo/.git/worktrees/...`，`git add` 因沙箱拒绝写 `index.lock` 失败（`Permission denied`）。按约束未改权限、未绕过。改动已落盘在工作树，待有写权限的身份执行提交；建议提交信息：`Take over structured feed and OOS seal: fix IS leakage, controlled open, warm-up lock, ex-date cash, password source`。

### 我不认同/需说明的点

1. 原 56 项只有在 `gbbq-venv`（含 cryptography）下可跑；系统 `python` 无该包。测试命令应固定使用该 venv。
2. `_decrypt` 改为私有只能降低误用，真正“不可绕过审计”仍需保管端权限隔离，本层无法保证。
3. `build_factors.run()` 默认仍写 `etf-factors-002`（工作树外），未改默认以免影响既有流水线；如需严格限定写入范围，应改默认输出路径。
4. 部分 py3.14 早期运行留下的无权限临时目录无法删除（ACL 拒绝），未强行改权限。

## v12 P1-5 闭环（口令来源）

- `__main__` 改为 `main(argv)` + `argparse`：只接受 `--password-file`（无默认值），删除硬编码的 `D:/QuantLab/work/active/oos-password-001.txt` 及其兜底读取。
- `password_from_env_or_file()`：仅 `OOS_PASSWORD` 或显式路径；路径解析后若落在研究/工作区根（`FORBIDDEN_PASSWORD_ROOTS`，由模块自身路径推导）内、文件缺失或为空，一律 `RuntimeError`；`main` 捕获后打印并 `exit 2`。
- 模块不再包含任何口令生成/写入逻辑：删除 `generate_password` 与 `os.chmod`，全文件无 `oos-password-001` 字符串、无写口令文件调用。
- 新增三条测试：无环境变量且无显式路径时 CLI 退出 2 且不产生口令文件；工作区内口令路径被拒；工作区外的显式文件可读取。

### 测试

`gbbq-venv` + 工作树 TMP/TEMP：`python -B -m unittest discover -s tests` → **67 项通过**（v11 的 64 + 新增 3）。

提交仍待有写权限身份执行（本会话 `index.lock` 被沙箱拒绝，未绕过）。

## v13 Phase 4 一键研究管道（B 方案）

**入口**

```bash
cd D:/QuantLab/work/active/etf-evidence-upgrade-001
TMP=... TEMP=... /d/QuantLab/work/active/gbbq-venv/Scripts/python.exe -B \
  -m research.etf_evidence.pipeline.run --config research/etf_evidence/pipeline/configs/demo.json \
  --out research/etf_evidence/out_pipeline
```

**配置**：`pipeline/configs/demo.json`（10 只、2023-01-03..2025-12-31、0 bps）、
`demo-slip20.json`（滑点 20）、`pool4-gbbq.json`（4 只、2024 年、冷启动跑 gbbq 入库与因子）、
`bad-window.json`（越界负例）。池、窗口、预算、佣金、`slippage_bps`、`run.gbbq_ingest` 全在配置里。

**实现**：`pipeline/run.py` 顺序执行 快照→gbbq 入库→因子→回测→summary；`run.gbbq_ingest=false` 时用配置的
actions/factors（便于合成测试）。滑点只做单边固定比例：买入 `open×(1+bps/1e4)`、卖出 `open×(1-bps/1e4)`，
佣金按调整后成交额；`slippage_bps=0` 即原行为。不实现冲击/容量/成交概率（summary 显式声明）。

**六条验收实测**

1. 冷启动单命令：demo 配置一次跑通，产出 `summary.json`、`details.json`、`inputs/`。
2. 同配置重跑：`digest` 与 `details_sha256` 完全一致（两次实测相同）。
3. 滑点：0 bps 净值 100,368.24；20 bps 净值 94,591.74，滑点成本 5,785.07，佣金按调整额计。
4. 换池换窗：pool4-gbbq 用 4 只、2024 年，冷启动含 gbbq 入库与因子重算，一次跑通。
5. 越界窗口：`last=2026-12-31` 超过 IS 末日 → 非零退出、`failure.json`、无 `summary.json`；配置错误同样处理。
6. 底座零差异：`git status` 对 research/phase1..phase3 为空；四套件 84/25/18/70（1 跳过）全绿。

**测试**：新增 `tests/test_pipeline.py` 8 项；全套 `python -B -m unittest discover -s tests` = **75 项通过**。

**未做/需说明**：不引入冲击与容量模型；不做参数寻优；未重跑周频 vs 固定持有结论；分红现金按除息日持仓入账
（近似，summary 覆盖标记单独列出有无动作证据）；`code_commit` 取当前 HEAD（本会话无法提交，`index.lock` 被沙箱拒绝）。

## v14 管道公司行为结算修复（P0）

- **分红**：除息日收盘按**实际持仓**调用 `ledger.post_ex_date_cash()`（复用已有口径），现金入账；无持仓也记录“查过、未付”。
- **份额变更**：除息日开盘按公告比例换算持仓，并只取消该券旧目标（若持有则按换算后份数续持），不再误卖。
- **本日公司行为与现金**：details 每日新增 `corporate_actions`（含 type/symbol/held/cash）、`actions_checked`（当日查过的事件数）、`dividend_cash`；summary 的 `dividends_cash` 与逐日之和对账。
- **无目标日持有语义修复**：pending=None 时不再按空目标清仓（此前会把持仓全部卖掉，导致后续除息日无持仓、分红恒 0）。
- **测试新增 4 项**：持仓穿越除息日得分红（按当日持仓×每份金额精确断言）、持仓穿越份额变更翻倍且当日不误卖、空仓除息不产生现金且仍显 actions_checked、独立恒等式（现金 = 初始 + 分红 − 买额 − 费 + 卖额 − 费；市值 = 份额×收盘；nav = 现金 + 市值），不再只断言 nav 自洽。

### 实测（重跑同一套验收）

| 项 | 结果 |
| --- | --- |
| 冷启动 | demo 一次跑通 |
| 确定性 | 两次 digest 一致 |
| 滑点 | 0bps 净值 101,543.46；20bps 97,169.55；滑点成本 4,374.03；佣金按调整额 |
| 换池换窗 | pool4 2024 跑通（净值 101,654.17，事件查过 3 天、当日未持有付款券故 0） |
| 越界 | exit 2、仅 failure.json |
| 2023-01-16 分红 | 510300 持 1200 份 × 0.064 = **76.80**，details 显式记录；510880 当日无持仓记 0 并留痕 |

**测试**：etf_evidence 79 项通过；Phase 1–3：84/25/18/70（1 系统跳过）全绿。

**说明**：零滑点时净值由 100,368.24 变为 101,543.46，原因是修复了“无目标日清仓”错误——旧结果不是有效基线。

## v15 Phase 5.0 合成因子 DSL（任务 PHASE_5_0_DSL_001）

**范围**：仅新增 `research/etf_evidence/factor_dsl/` 与最小 `pipeline/run.py` 适配、`tests/test_factor_dsl.py`。
`research/phase1..3` 零差异（`git status` 为空）。

**实现**
- `dsl.py`：白名单 tokenizer/递归下降解析器 → 自有 Node 树；运算符 `+ - * /`、`rank`、`ts_mean/std/delta/zscore`、`clip`；
  窗口/边界只允许字面量；文本 ≤256 字节、≤24 节点、深度 ≤4、传播回看 ≤60 日；无 `eval/exec`，拒绝属性/下标/导入/动态参数；
  除零、零方差、非有限输出 `None`，不补零。
- `candidates.py`：固定 64 条候选，固定顺序与种子（`phase5.0-candidates/v1`），无效/重复同样计入预算。
- `diagnostics.py`：逐日 RankIC（Spearman 均值）、ICIR（样本标准差，不年化）、五组等频收益与组单调性、最高组换手（半 L1）、
  对旧库的相关性（同日重叠样本 |Spearman| 的逐日中位，≥0.90 判重复）；无样本/常量/覆盖不足/重叠不足/空库均为显式状态或原因，
  不伪造通过；输出 `factor_diagnostics.json`（版本化）。
- `signal.py`：`factor_signal.json`，升序 sessions × 唯一 sh./sz. 标的、有限数或 null、`availability=after_close`、
  candidate/input/signal 指纹；校验错轴、重复、缺行、非有限值并拒绝。
- `pipeline/run.py`：新增**可选** `strategy.type="external_signal"`（`signal_path`），按既有决策日收盘读当日行、下一合法开盘执行，
  `null` 不参与排名；默认 `weekly_top2` 行为与撮合/账本/成本不变。

**合成产物**
- `factor_dsl/out/factor_diagnostics.json`：64 条候选（attempted=64）
- `factor_dsl/out/factor_signal.json`：候选 c00、after_close、6×6、`signal_fingerprint=e2d8bcd024ce…`

**复现（只用合成输入）**
```bash
cd D:/QuantLab/work/active/phase5-0-dsl-001/research/etf_evidence
D:/QuantLab/work/active/gbbq-venv/Scripts/python.exe -B -m factor_dsl.run_demo          # exit 0
D:/QuantLab/work/active/gbbq-venv/Scripts/python.exe -B -m unittest tests.test_factor_dsl tests.test_pipeline  # exit 0
```

**测试**：25 项通过（DSL/诊断/信号 13 + 管道 12），全部合成；未运行会读真实 gbbq/行情的套件。
oracle 覆盖：RankIC `1,1,1,1,-1` → 0.6 / ICIR `0.6/sqrt(0.8)`；反号库判重复；四日重叠 `insufficient_overlap`；
换手 `0,1` 均值 0.5；64 预算；未来扰动前缀不变；错轴/非有限/重复拒绝；管道外信号次日开盘成交且当日无该信号成交。

**限制/风险**
- 诊断器的去重/换手/单调性为固定评价器实现，未与第三方库交叉核；仅合成验证。
- 管道适配是新增可选分支，未改动原策略路径；撮合仍为管道独立执行层。
- 未做参数搜索、未启用真实数据、未生成生产阈值。
- 候选提交被拒：`git add` 因沙箱无法写 `index.lock`（Permission denied），报告保留改动，未绕过；base `b3089ee0642c0a1bc94d6dfd0d8ad5e06b8040f3`。

## v16 Phase 5.0 BLOCK 修订

- **P0 面板/防未来**：`dsl.validate_panel` 强制每标的一致、升序、唯一交易日轴；`Evaluator` 与 `diagnostics.labels` 共用该校验；错轴、缺行、乱序、未来插行在构造期即 `DSLError`。补：第五只末日行插到首位、缺一行、两行互换三例均拒绝。
- **P0 候选与标签分离**：`run_demo` 固定默认候选 `c00`（`--candidate-id` 可指定），只导出该候选的矩阵；诊断状态只写入体检报告，不再参与挑选或回退。补：只改下一日 open（候选 `close`）→ 诊断 IC 变化、导出候选与 values 不变。
- **P1 去重/样本**：改为**逐旧因子**统计（各自 ≥5 个独立有效日、真中位数），任一 ≥0.90 判重复并输出每因子明细；不足且未能排除 → `insufficient_overlap`，不判 OK；IC 聚合以实际可用 IC 天数为门槛（<5 全部 `null` 并给原因），去掉分组死代码；换手与标签解耦、按同一最高组定义（6 标的用例）。
- **P1 信号输入**：新增 `signal.load`，拒绝重复 JSON 键、缺 `version/candidate_id/input_fingerprint`、非 64 位小写 hex 指纹；管道适配改用它。
- **P1 数值**：修 `_literal` 正号取 0（`clip(close,+5,10)` 现为 5）；`ts_std/zscore` 等极端有限值触发 `OverflowError` 时输出缺失。

**测试**：32 项（DSL/诊断/信号 20 + 管道 12），全部合成。复跑：`-m factor_dsl.run_demo` exit 0；`-m unittest tests.test_factor_dsl tests.test_pipeline` exit 0。

**产物**：`factor_dsl/out/factor_diagnostics.json`（64 候选，sha256 dc9fc52e…）、`factor_signal.json`（c00，after_close，sha256 8eaabb13…）。

**路径清单**：`factor_dsl/{__init__,dsl,candidates,diagnostics,signal,run_demo}.py`、`factor_dsl/fixtures/synthetic_panel.json`、`factor_dsl/out/*.json`、`pipeline/run.py`、`tests/test_factor_dsl.py`、本 DELIVERY 节。

## v17 Phase 5.0 复验两项闭环

- **共享分组**：新增 `assign_groups()`（升序 `(值, 标的键)`，稳定键序），`quintiles` 与 `top_weights` 都只从它取组；
  最高组与五分组完全一致，全并列与跨组边界并列不再分叉。补 3 例（全并列、9 标的跨界并列、明细 group_symbols）。
- **统一指纹**：新增 `signal.canonical_matrix()`/`fingerprint()`，诊断与导出共用（int close 统一为 float），
  同候选 `diagnostics.signal_fingerprint == factor_signal.signal_fingerprint`。补 1 例。
- **管道预冻结判例强化**：显式断言首个决策日收盘读当日信号、真实订单只出现在下一交易日开盘、当日无该信号成交；
  交换决策日相对排序后成交集合改变；改末日（未来）信号行后，先前成交逐笔不变。补 1 例（3 次运行对比）。
- **空白/行尾**：改动文件均为既有 CRLF；无新增尾随空白；`git -c core.whitespace=cr-at-eol diff --check` 退出 0。

**测试**：36 项通过（DSL/诊断/信号 24 + 管道 12），全部合成。
`-m factor_dsl.run_demo` exit 0；`-m unittest tests.test_factor_dsl tests.test_pipeline` exit 0。

产物：`factor_dsl/out/factor_diagnostics.json`（sha256 dc9fc52e…）、`factor_signal.json`（sha256 8eaabb13…）。

## v18 Phase 5.0 PASS 后窄修（HEAD 26733b6）

- **硬上限单一入口**：`candidates.generate` 拒绝 >64、负数、bool、非整数（`ValueError`），不截断；`diagnostics.run` 直接调用它，同受约束。65 次尝试不再可执行。
- **标签有限性**：`diagnostics.labels` 对 open/close 及计算后收益做有限性过滤（NaN/Inf/极端溢出均丢弃），缺失不进入指标、不伪造。
- **信号错误归类**：`pipeline.run` 中 external_signal 的加载/校验错误包装为 `PipelineError('signal', ...)`；失败写 `failure.json` 且 `stage=signal`，无 `summary.json`，CLI 退出 2。
- **测试**：39 项（DSL/诊断/信号 27 + 管道 12）。新增：64/65/-1/True/1.5/'64' 预算、诊断 65 拒绝、非有限标签丢弃、坏信号 stage=signal 与 exit 2。
- **差异确认**：常规 64 候选、c00 信号与产物哈希不变（`dc9fc52e…` / `8eaabb13…`）；`git -c core.whitespace=cr-at-eol diff --check` 退出 0。
- **复跑**：`-m factor_dsl.run_demo` exit 0；`-m unittest tests.test_factor_dsl tests.test_pipeline` exit 0。

## v19 Phase 5.0 冻结前窄补（大整数与坏信号结构）

- **标签/DSL 大整数**：`float(value)` 全部移入异常保护；合法 JSON 整数 `10**400` 在 `diagnostics.labels`、`dsl._finite`
  中一律判缺失（不抛 `OverflowError`），IC 天数随之下降且状态为 `insufficient_coverage`。
- **信号结构先验**：`signal.load`/`validate` 在访问前检查根为对象、sessions/symbols 元素为字符串、values 为对象、
  每行必须为对象且键集合一致；分值经 `_finite_number`（bool/非数值/`OverflowError`/非有限均拒），统一抛 `ValueError`，
  再由 pipeline 现有包装转为 `PipelineError('signal', ...)`。
- **反例**：根 `null`、日行标量 `1`、轴元素为列表、分值 `10**400` → CLI 退出 2、`failure.json` `stage=signal`、无 `summary.json`；
  另测标签与 `diagnostics.run` 遇大整数不中断。
- **产物不变**：`factor_diagnostics.json` sha256 `dc9fc52e…`、`factor_signal.json` `8eaabb13…`。
- **复跑**：`-m factor_dsl.run_demo` exit 0；`-m unittest tests.test_factor_dsl tests.test_pipeline` exit 0（42 项：30 + 12）；
  `git -c core.whitespace=cr-at-eol diff --check` exit 0。

## v20 Phase 5.1 合成 IS 闭环（PHASE_5_1_ETF_IS_001）

**范围**：新增 `research/etf_evidence/etf_is_research/`（admission、closed_loop、fixtures、make_fixture、configs、out_synthetic）与 `tests/test_etf_is_research.py`。
复用 5.0 `factor_dsl`（64 候选/去重/RankIC/换手/after_close）与 4.1 `pipeline.run`；未改 Phase 1–4.1、撮合与账本；Phase 1–3 `git status` 为空。仅合成，未读真实库/OOS/母库/口令。

**入口**
```bash
cd D:/QuantLab/work/active/phase5-1-etf-is-001/research/etf_evidence
D:/QuantLab/work/active/gbbq-venv/Scripts/python.exe -B -m etf_is_research.make_fixture   # 合成库 + 闭环
D:/QuantLab/work/active/gbbq-venv/Scripts/python.exe -B -m etf_is_research.closed_loop   --database etf_is_research/out_synthetic/synthetic_is.sqlite3 --out etf_is_research/out_cli --allow-any-pool
```

**准入**：`mode=ro` 打开、源库哈希前后一致；检查 meta.partition=IS、last ≤ 2025-12-31、sessions 升序唯一且 phase 全 `is`、标的/日期均在池与日历内、20 只（合成可用 `--allow-any-pool`）、因子=按事件因果累计乘积；任一失败 `AdmissionError` 并写 `failure.json`，CLI 退出 3。
**闭环**：前 2/3（向下取整）诊断、后 1/3 验证；筛选标签只用前段；候选按固定 ID 顺序取首个 RankIC>0、单调性>0、ICIR/换手完整且状态 `ok` 者；无晋级写 `not_advanced.json`，不产 summary。验证段独立现金、次日开盘执行；报告为同一 IS 的留出段而非盲 OOS。
**volume**：旧库无 volume 列，`volume` 候选计为 `unrated:no_volume_column`，不插值不接第二源；receipt 记录策略。
**参考库**：固定两条参考表达式（非生产库），去重按 5.0 逐因子口径。

**证据（合成）**
- `out_synthetic/run/loop_receipt.json`：status ok、candidate c05、screen 2024-01-01..02-09（30 日）、validation 02-12..03-01（15 日）。
- `out_synthetic/run/pipeline/summary.json`：window=validation、end_nav 100160.58、6 笔、digest 130cdbbf…、slippage 0。
- `factor_signal.json`（after_close，sha256 8b9f7827…），`synthetic_is.sqlite3`（sha256 d6540e7a…）。
- 复跑：`make_fixture` exit 0；`closed_loop --allow-any-pool` exit 0；5.0 套件 exit 0；5.1 单测 8 项通过；Phase 1–3 零差异。

**未做/风险**：真实 IS 库未准入（按授权等待主控确认）；验证段仅 15 个交易日、成交样本小；参考库为两条表达式不代表生产因子库；组合预算/滑点取默认；不构成盲 OOS 结论。

## v21 Phase 5.1 BLOCK 修复（真实 Phase-4 元字段与账本动作）

- **真实契约**：`admission` 只接受 Phase-4 `write_db` 格式——meta 键严格为 `phase/first/last/sessions/symbols`，值均为 JSON 文本；
  校验 phase=IS、日期 ≤ 2025-12-31、sessions 升序唯一/ordinal 连续、meta 与表一致。
- **真实池**：默认 `mode='real'` 要求**确切 20 只已批准键集合**（与冻结 structured_feed 池常量一致），并核对 meta.symbols；
  矩阵必须全覆盖：价格唯一正整数四价、因子全覆盖正分数、动作标的/日期在池与日历内；缺格/坏格/池外/非正价复用拒；
  `mode='synthetic'` 仅用于合成夹具（≥5 只），不存在用开关放宽真实运行。
- **因子/动作**：单一前向遍历按事件因果累计核对，缺失因子直接拒绝，不再回退 `(1,1)`；不逐格重扫。
- **账本联动**：验证日动作（现金分红/份额变更）写入 pipeline actions；pipeline 复用原引擎在除息日收盘/开盘结算。
  合成测试断言分红日 `dividend_cash>0`、拆分日持仓精确翻倍且不误卖。
- **单一快照**：准入、筛选、适配共用同一个只读连接；不再准入后重新打开；输出目录若已有成功回执/摘要则拒绝
  （`output_not_fresh`，不删除用户文件），输入与输出别名拒绝，缺库写明确拒绝回执并退出 3。
- **分段**：前段 ≥20 交易日、后段 ≥5 日，否则拒绝；开场代理 `BAR_OPEN_PROXY` 在回执中显式披露。
- **测试**：13 项（准入 5、分段 1、闭环 3、新鲜度/结算 4）通过；5.0 两套 42 项通过；Phase 1–3 零差异。
- **复跑**：`make_fixture` exit 0（ok/c05，screen 30/validation 15）；`closed_loop --mode synthetic` exit 0；
  summary end_nav 100160.58、6 笔、digest `baa56f1a…`；synthetic_is.sqlite3 sha `0fcdbae7…`。
- **留痕**：`etf_is_research/out_synthetic/`、`out_cli/`、生成的 SQLite 与 pipeline 快照仅本地，不进候选/外审包。

## v22 Phase 5.1 快照一致性与输出安全

- **单一快照**：`admission.load_snapshot` 在显式 `BEGIN ... ROLLBACK` 内一次读出并核验全部对象（meta/sessions/prices/factors/actions），
  之后只使用不可变内存对象，不再保留连接；读取前后核对源 SHA，检测 `-wal/-shm` sidecar 并拒绝（`wal_sidecar_present`）。
  `closed_loop` 全程使用该快照，核验后的并发提交不会影响行情/因子/事件。
- **输出安全**：只接受新目录或**全空**专用目录；非空目录、symlink、`out` 为文件均拒绝（`output_not_fresh/output_unsafe`），
  拒绝时不向该目录写任何文件；输入输出别名拒绝；缺库且输出安全新目录时写 `failure.json` 并退出 3。
- **默认严格**：`closed_loop.run`/CLI 默认 `mode='real'`（必须确切 20 只已批准键集合）；合成测试与 `make_fixture` 显式 `mode='synthetic'`。
- **测试**：16 项通过（准入/快照并发/默认严格/WAL/安全输出/结算等）；5.0 两套 42 项通过；Phase 1–3 零差异。
- **复跑**：`make_fixture` exit 0（ok/c05，30/15）；`closed_loop --mode synthetic` exit 0；5.1 单测 exit 0；5.0 套件 exit 0。
- **产物**：synthetic_is.sqlite3 sha `0fcdbae7…`、summary sha `22852ad8…`；生成目录仍仅本地留痕，不进候选/外审包。

## v23 Phase 5.1 IS 副本恢复（授权源，仓外产出）

- **入口**：`research/etf_evidence/etf_is_research/recover_is.py`（合成测试 4 项）；
  单只读事务读出源库，核对前后哈希与 sidecar，仅剔除 `actions.ex_date > 2025-12-31`（只计数），
  其余 meta/sessions/prices/factors/actions 原样写入新库；写出后用 `admission` 真实模式重新准入，
  失败则删除副本并保留拒绝回执。
- **授权源**：`D:/QuantLab/work/active/oos-custody-001/is_dataset.sqlite3`（只读，哈希前后 `815e932c…` 不变）。
- **产出**：`D:/QuantLab/work/active/phase5-1-is-recovery-001/is_dataset.sqlite3`（sha `b2181a8d…`）、
  `recovery_receipt.json`；仓外，不进源码候选。
- **结果**：sessions 727（2023-01-03..2025-12-31）、pool 20、prices 14540、factors 14540、actions 保留 17、
  仅剔除 7 条超 IS 上限动作；真实模式复核通过；价格/因子/会话未裁剪填补。
- **命令**：`python -B -m etf_is_research.recover_is --source <源库> --out <新目录>` → exit 0。
- **边界**：未读 OOS/口令/母库；不显示事件与价格明细；不回测真实数据；源库未写未删。

## v24 Phase 5.1 恢复入口收紧（仅代码，真实副本未重跑）

- `recover_is.py` 改为：越界 actions 只用 `SELECT COUNT(*)` 计数，**不再取回其字段**；只 `SELECT ... WHERE ex_date <= IS_LAST` 读取 IS 内动作。
- `sessions` 读取三列并**原样写入**；原表 `phase != 'is'` 或 `ordinal` 不连续立即拒绝（`source_sessions_phase/ordinal`），
  不再重写 phase/ordinal 把坏源规范化为 IS。
- 临时副本建在独立系统临时目录，真实模式准入通过后才移动到输出；任何写入/准入/哈希失败均不留下发布路径，临时目录清理。
- 别名/非空输出/sidecar 拦截保持；拒绝回执写入安全空目录，失败路径不发布副本。
- **合成反例**：sessions.phase=oos、ordinal 断档、越界动作携带非法 kind/负值（仍只计数不选中）、因子异常导致准入失败后
  无发布文件且无残留临时目录、非空输出/别名/sidecar。5.1 单测 23 项通过；5.0 两套 42 项通过；Phase 1–3 零差异。
- **真实产出未改动**：主控已核的 `phase5-1-is-recovery-001/` 与唯一冻结实跑均未重跑、未改写。

## v25 Phase 5.1 发布步收紧（同卷暂存、原子无覆盖、回执先行）

- 暂存目录改为**输出父目录下的同卷专用目录**（`.{out}.staging-*`），库文件不再暂存在最终文件名位置，避免跨盘 `move`。
- 顺序改为：读取/校验 → 写暂存库 → 真实模式准入 → **源最终 SHA 与 sidecar 再核** → 写回执（暂存） → 回执落盘 →
  **最后一步以同卷 `os.link` 原子无覆盖发布库**；回执先于库发布，若库发布失败则撤回本次回执与库、清理暂存，
  不触碰既存用户文件；新建输出目录在失败且为空时一并移除。
- 故障注入：回执写入失败（`receipt_write_failed`）与发布失败（`publish_failed`）两例 → 最终路径无库、无回执、
  无残留 `.staging-*` 目录，异常以 `RecoveryError` 抛出；CLI 退出 3 并留拒绝回执（安全空目录）。
- 自测（合成）：5.1 单测 **25 项通过**；5.0 两套 42 项通过；Phase 1–3 零差异。**未重跑真实恢复/回测**，
  `phase5-1-is-recovery-001/` 既有产物未改写。

## v26 Phase 5.1 发布 no-clobber 修正

- 合同简化为**输出目录必须此前不存在**：已存在（空目录、文件、symlink、非空）一律 `output_not_fresh` 且不向内写任何文件。
- 发布顺序：暂存库就绪 → 真实准入 → 源最终 SHA/sidecar 再核 → 写回执暂存 → **新建输出目录**（原子 mkdir，已存在即失败）
  → 以 `open(...,'x')` 无覆盖写回执 → 最后 `os.link` 原子无覆盖发布库。
- 失败清理只针对**本次创建且身份一致**的文件：记录回执 `(st_dev, st_ino)`，仅当仍匹配才 unlink；绝不 unlink 未由本次创建的数据库；
  输出目录仅在本次新建且为空时移除。拒绝回执同样 no-clobber（`x` 模式）。
- 合成故障注入：回执写失败、发布失败、**最终路径被并发抢先创建**（既存 DB 字节不变、我们的回执被清理）、已存在空目录拒绝；
  真实产物未重跑。
- 自测：5.1 单测 **27 项通过**；5.0 两套 42 项通过；`make_fixture` 合成闭环 exit 0；Phase 1–3 零差异。

## v27 Phase 5.2 策略 Agent（合成）

**三项 P1**：`segments_too_short` 携带 `safe_output=True` → 安全新目录写 `failure.json`、exit 3；
因果核验改用 `Fraction(close_int, 1000)`；两次端到端合成在**同一逻辑路径**干净重跑比较
`diagnostics_sha256`/`signal_sha256`/`pipeline.digest`（跨目录时只比较前两者，digest 含配置路径，已在测试注释披露）。

**新增 `strategy_agent/`**
- `cards.py`：因子卡 JSON 契约（版本、card_id、parent、hypothesis、dsl、expected_failure_modes；变异另需 target_metric/change_reason）；
  严格字段集合、类型、≤8KB、重复键、路径/工具/代码字样、DSL 白名单校验；`canonical_dsl` 归一化去重。
- `boundary.py`：纯文本边界，`capabilities=()`；诊断投影只保留白名单指标（价格/持仓被剥离）；文本里的 `tool_calls` 等
  作为非法卡字段被拒；`Executor` 不对文本中的调用做任何派发。
- `budget.py`：只追加 `budget_ledger.jsonl`，固定 experiment_id/指纹绑定；批次 0/1/2，上限 24/20/20、总 64；
  越级/倒序/重启续配额/超限整体拒绝；`O_EXCL` 本地锁防并发；缺失/损坏/截断/头不一致一律失败关闭，不自动重建。
- `session.py`：批次提交→结构去重→确定性合成指标→筛选；`validate_once` 状态文件保证后段只跑一次；变异必须先指向已评父卡。

**测试**：合成 77 项通过（5.1 前置 29 + 策略 6 + 5.0 两套 42）；全部无真实数据、无工具、无外部服务；
`tools`/文件/网络能力为零（capabilities 为空，submit 不触 I/O）；预算 24/20/20、第 65 次拒绝、锁冲突/损坏/缺失/乱序均有反例。

**命令**：`python -B -m unittest tests.test_etf_is_research tests.test_strategy_agent tests.test_factor_dsl tests.test_pipeline` → exit 0。

**限制**：Agent 为合成文本桩，未接真实模型或管道；预算/并发只覆盖受控执行器边界，不宣称抵御本机手工篡改；
后段一次验证仅合成演示；未读真实 IS/OOS/财报，未改 Phase 1–4.1 与撮合。

## v28 Phase 5.2 A/B/C 修订（合成）

- **A 预算**：`budget.py` 重写为单一 `budget_ledger.jsonl` 状态机（header/batch_open/attempt/attempt_result/batch_end/finalized/validation_reserved/validation_succeeded|failed）；
  批次先声明条数并按 24/20/20 与总 64 整体校验，超限整批拒绝且不评估；每条目在锁内**先写 reserved（含原文 sha256）再解析/去重/评估**，无效/重复/中断都不退款；
  严格 JSONL（末行 newline、未知事件、序号/阶段/字段/caps/experiment_id 校验），截断即失败关闭；`O_EXCL` 锁；finalized/reserved 后禁止新批。
- **B 后段**：`session.freeze()` 固定顺序首张合格卡并 append finalized；`validate_once` 在锁内 append `validation_reserved` + fsync 后才调用后段，
  失败/崩溃/重复调用均永久消耗，二次调用拒绝；摘要哈希仅在成功后追加为回执；后段结果不进入 `screen()` 投影。
- **C 实接**：`engine.py` 生成 20 只已批准键的合成 SQLite，经 5.1 `admission.load_snapshot`（synthetic 模式）与分段，卡片用 `factor_dsl.diagnostics.evaluate`
  （前 2/3 + 固定参考库去重）实评，后段经 `pipeline.run` 实跑；测试断言成交笔数 >0、筛选报告无后段字段、前后段日期不相交。
- **测试**：本 worktree 合成 `unittest ...` 全绿（5.1 前置 29 + 策略 8 + 5.0 42）；三项 P1 保留（segments failure.json、Fraction(close,1000)、两次运行哈希一致）。
- **限制**：仍为合成数据，无真实模型调用；预算/并发只在受控执行器进程内成立；跨会话恢复依赖账本封闭校验。

## v29 Phase 5.2 账本 v3（replay 唯一权威）

- 账本事件带全局单调 `attempt_no`，结果按 attempt_no 一一关联；同 card_id 重复结果作为 duplicate 拒绝、不再污染实验；
  被接受卡持久保存 canonical card JSON + 安全指标（coverage/RankIC/ICIR/单调/换手/去重/资格/原因）。
- `Session` 每次启动从账本 `_replay()` 还原卡、指标、顺序与谱系；重建后可继续 screen/freeze/validate（测试）。
- 变体必须非空 parent 且指向**更早批次**已评卡；batch 0 带 parent 判 invalid；跨批同 card_id 判 duplicate，不覆盖。
- `freeze()` 只从 replay 资格选首张，无晋级 append `finalized/no_advance`；`validate()` 输出固定派生自实验目录，
  锁内 `validation_reserved`+fsync 后才执行，成功后同锁追加摘要；二次调用/未预约结果/重复键/截断/未知事件均失败关闭。
- 绑定：header 记录输入 SHA、池、分段指纹；Session 校验 binding 不一致即拒。
- 合成扰动：后段 OHLC 变体下前段 screen 反馈逐字节相同，后段仍有非空成交（测试）。
- 测试：本 worktree 全套合成 81 项通过（5.1 29 + 策略 10 + 5.0 42）。
- 限制：仍合成数据、无真实模型；budget 只保证受控执行器边界；后段扰动以新建引擎快照验证。

## v30 Phase 5.2 四个合同反例收口

- **freeze 只能由账本导出**：`Budget.finalize()` 不再接受卡 ID 或手工 no_advance；锁内按持久结果的首个 eligible 决定，
  无 eligible 才 no_advance；replay 校验 finalized 必须等于当时首个 eligible（否则 ledger 失败）。
- **Session 每次读账本**：`screen()` 刷新 state 并重建卡/谱系/去重键；`submit()` 在取得批次锁后从 `state(allow_open=True)`
  重建旧 ID/谱系/key，不信任对象缓存；旧 Session 能看到另一 Session 写入的批次并正确 finalize。
- **binding 由引擎推导**：header 绑定实际准入快照 SHA、会话数、固定合同指纹（池/分段/费用/预算/参考表达式）；
  Session 每次启动与消费核对，不同 Engine 复用同一账本直接拒绝；验证只从绑定快照执行。
- **纯文本边界**：固定算子说明 + 稳定 JSON（枚举 reason、dedup，数值有限性、配额严格类型）；不再用 `repr`；
  哨兵字段（prices/backtest_nav/tool/path）不进 prompt；工具字段提交判非法卡。整条桩交互测试证明 Agent 只收到前段投影。
- **新增**：并行 Session 锁冲突、真实子进程重建 screen、后段扰动前段反馈逐字节相同且后段 trades>0、
  同批重复 ID、跨批覆盖、无父卡、insufficient 不可冻结。
- **测试**：本 worktree 合成 **86 项通过**（5.1 29 + 策略 15 + 5.0 42）。仍合成、无真实模型/数据、未改封板、未合并推送。

## v31 Phase 5.2 最后两条合同反例

- **相关变体**：`engine.evaluate(card, prior_cards=…)` 在筛选段把 replay 中更早 eligible 卡（含同批已评）重算矩阵追加到参考库，
  再运行去重；close/open 与 close/open+1 相关性 1 → 第二张照常计预算但不晋级；结构去重保留，跨重启由账本 replay 决定。
- **旧 Session 验证**：`validate()` 先刷新账本、校验 binding、replay 出已冻结卡并确认可执行，再预约与执行；
  不再使用初始化缓存。旧实例执行一次且 trades>0，其他实例/进程在 reservation 后一律拒绝。
- **文本桩实测接线**：prompt → 桩回复 → `boundary.submit` → `Session.submit` 全链路，证明 Agent 只拿前段投影指标。
- 测试：本 worktree 合成 **89 项通过**（5.1 29 + 策略 18 + 5.0 42）。

## v32 Phase 5.2 REAL-IS 准备（合成）

- **P1 修复**：`cards.parse` 对 `expected_failure_modes` 每一项执行 `FORBIDDEN` 过滤；相关性判重在 Session 中以 `duplicate`
  状态写入账本并照常扣预算（不再落成 insufficient）；独立 `Fraction(close,1000)` 边界测试覆盖非整元价格 + 相邻错误有理数拒绝。
- **实际 IS 入口**：`strategy_agent/real_entry.py --database <IS.sqlite3> --out <新目录> --mode real|synthetic --commands <jsonl>`。
  复用同一 `admission.load_snapshot`、真实准入 SHA/池/分段/合同 binding、预算账本状态机与一次性 validation；
  commands 支持 prompt/submit/screen/freeze/validate/status，逐行 JSON 回执；输出固定派生自实验目录，源库只读。
- **合成 20 键 E2E**：显式传入外部合成 SQLite → admission(synthetic) → prompt → submit → screen → freeze → validate；
  实测 trades=6、源库哈希前后一致；无晋级时持久 no_advance 且不写回测摘要；二次 validate 回执失败、进程退出 2。
- **测试**：本 worktree 合成 **92 项通过**（5.1 30 + 策略 21 + 5.0 42）；Phase 1–4.1 零差异。
- **边界/限制**：不读真实 IS/OOS/财报、不调用模型/网络、无工具；真实模式仅由主控在主控侧使用；策略侧仍为纯文本卡片 JSON。

## v33 Phase 5.2 REAL-IS 前置窄修

- **额度真实**：Budget.quota() 在锁内从账本状态推导 next_batch、该批可用额、各批剩余与总剩余；已完成批为 0，finalized/reserved 后 closed=true。
- **策略 prompt**：包含可引用的早批 card_id、每卡安全诊断（RankIC/ICIR/单调/换手/覆盖/去重/原因枚举）、固定因子卡字段与父卡契约；
  不含验证、净值、管道或路径字段；实验结束后不再生成 prompt。
- **性能**：prior 卡矩阵每张只计算一次（不再按日重算）；语义不变。
- **真实 binding**：from_database 合同散列补齐初始资金/组合与单标预算/佣金/滑点/参考表达式，并沿用真实最短分段（前≥20、后≥5）。
- **入口**：real_entry 增 `--experiment-id`（主控选定 UUID 目录），输出固定派生；源库只读。
- **端到端**：两个独立入口进程、三批（初提+两次变异）——断言首批实际扣减（24→23、总 64→63）、next_batch/父卡正确、
  末批冻结后可 validate 且 trades>0、finalized 后 prompt 返回 closed 错误、prompt 无验证字段。
- 测试：本 worktree 合成 **93 项通过**（5.1 30 + 策略 21 + 5.0 42）。
