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
