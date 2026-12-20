# DSH Python vs TypeScript Tool-Use Empirical Study

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE)

An empirical, anonymized comparison of `run_code` tool-use error rates between **Python** and **TypeScript** across **730** real DSH sessions (`session.v4.jsonl.zstd`), including **11+ hours** of post-guard production telemetry after the `bash_string_guard` + upgraded `heredoc_guard` rollout (`2026-12-06T11:10:00+08:00`).

> All numbers below are generated directly from [`data/summary.json`](data/summary.json) by [`scripts/analyze_dsh_py_vs_ts.py`](scripts/analyze_dsh_py_vs_ts.py) with strict RFC 8259 JSON, zero raw stdout signatures, and zero PII.

---

## 1. 综合报错率（三层口径，含 Wilson 95% CI）

| 语言 / 窗口 | 会话数 | `run_code` 调用数 | 总报错数 (总报错率 / 95% CI) | 代码固有报错数 (固有报错率 / 95% CI) | 内联 Bash 调用数 (真实语法报错数 / 报错率) |
|---|---:|---:|---|---|---|
| **Python (Combined)** | 7 | 2,995 | **141** (`4.71%`, `[4.01%, 5.53%]`) | **32** (`1.07%`, `[0.76%, 1.50%]`) | 1,824 (`12`, `0.66%`) |
| ↳ Python Pre-Guard | 5 | 1,328 | 63 (`4.74%`, `[3.73%, 6.02%]`) | 15 (`1.13%`, `[0.69%, 1.86%]`) | 872 (`12`, `1.38%`) |
| ↳ Python Post-Guard | 5 | 1,667 | 78 (`4.68%`, `[3.76%, 5.80%]`) | 17 (`1.02%`, `[0.64%, 1.63%]`) | 952 (`0`, `0.00%`) |
| **TypeScript (Baseline)** | 273 | 38,674 | **1,644** (`4.25%`, `[4.05%, 4.46%]`) | **858** (`2.22%`, `[2.08%, 2.37%]`) | 28,441 (`42`, `0.15%`) |

- **口径说明**：严格以 `data.error` / `msg.isError` / `msg.is_error` 判定 `run_code` 失败（排除 `isError=False` 正常 stdout 中偶现的 `SyntaxError:` 字样），并结合 `tool/ptc-dispatch` (`name == "bash"`) 与中英双语 Bash 语法错检测统计内联 Bash 真实语法报错。

---

## 2. 其中无法修正的有多少（不可自动修复拆解与占比）

将总报错拆解为三类（账目严格守恒：`external_and_env + runtime_logic + residual_syntax_and_name == total_errors`）：

| 语言 | 总报错 | 外部/环境/超时/断言 (`external_and_env`) | 运行时逻辑/类型/属性 (`runtime_logic`) | 残余语法/未定义名 (`residual_syntax_and_name`) |
|---|---:|---|---|---|
| **Python (Combined)** | 141 | **109** (`77.30%`) | **11** (`7.80%`) | **21** (`14.89%`) |
| **TypeScript** | 1,644 | **786** (`47.81%`) | **371** (`22.57%`) | **487** (`29.62%`) |

- Python 的 **77.30%** 报错来自外部工具异常（`52`）、断言/环境（`30`）与超时/限制（`27`），属于静态/规则层无法在本地语法阶段消除的外部与环境因素；运行时逻辑错误仅 `11` 例（`7.80%`）。

---

## 3. 我们修正了多少（线上快速层 + 离线回放 + Shadow 实测）

1. **线上确定性快速层 (`live_fast_layer`)**：
   - 全量历史 Python：`autofix_total`: **10** 次（`auto_import`: **7**、`heredoc_dedent`: **3**、`syntax_repair`: **0**、`bash_string_guard`: **0**；`diag_complete`: **8**）
   - `post_guard` 窗口：`autofix_total`: **6** 次（`auto_import`: **5**、`heredoc_dedent`: **1**；`diag_complete`: **5**）
2. **离线回放基准 (`bash_guard_replay`)**：
   - **10/10** 修复，**0/10** 良性样本误修。
3. **Shadow 观测与 `memedit` 基准 (`shadow_memedit` & `memedit_v2_vs_v1_50q`)**：
   - 线上 Shadow 日志共记录 **7** 条事件（`verified_online: 0`, `infer_ms_p50: 5.07 ms`, `verify_ms_p50: 0.12 ms`）。
   - 官方 50 题基准测试：`v2` Zero-Shot **10/50 (20%)** vs `v1` **3/50 (6%)**；严格因果持续学习 **18/50 (36%)** vs `v1` **15/50 (30%)**；对抗样本误触 **0/10**；30K 长上下文 **108** episodes。

---

## 4. Python 相对 TypeScript 避免了多少（含 95% CI）

以 TypeScript 全量报错率为基线，折算到 Python 的 **2,995** 次调用上：

| 指标 | 基线期望报错数 | Python 实测报错数 | 避免的报错数 (`avoided`) | 95% 置信区间 (`avoided_ci_95`) |
|---|---:|---:|---:|---|
| **`redeclare_const_let`** | 28.67 | 0 | **+28.67** | `[25.77, 31.57]` |
| **`syntax_plus_redeclare`** | 34.22 | 18 | **+16.22** | `[7.35, 25.10]` |
| **`intrinsic_errors`（代码固有）** | 66.13 | 32 | **+34.13** | `[22.27, 46.00]` |
| **`total_errors`（含外部环境）** | 126.72 | 141 | **-14.28** | `[-37.77, +9.21]` |
| **内联 Bash 副作用（Pre / Post）** | 0.00 / 0.00 | 0 / 0 | **0.00 / 0.00** | `[0.00, 0.00]` |

- 在**代码固有报错**与 **`redeclare_const_let`** 上，Python 显著避免了 **34.13** 次（`95% CI [22.27, 46.00]`）与 **28.67** 次（`95% CI [25.77, 31.57]`）报错。
- 在**总报错**上（`-14.28`, `95% CI [-37.77, +9.21]`），差异不显著，主要受外部工具/环境报错占比高（`77.30%`）驱动。

---

## 5. 各项对比是否具有统计学显著性（双样本 Z 检验 + Fisher 精确检验）

| 对比项 | Z 检验 `z` / `p_value` | Fisher 精确检验 `p_two_sided` | 相对风险 `RR` | 显著性结论 |
|---|---:|---:|---:|---|
| **Python vs TS 总报错率** | `1.2444` / `0.2134` | `0.2221` | `1.1127` | **不显著** (`p > 0.05`) |
| **Python vs TS 代码固有报错率** | `-4.1660` / `3.10e-05` | `7.08e-06` | `0.4839` | **极显著** (`p < 0.001`) |
| **Python vs TS 语法 + 重声明** | `-2.7339` / `0.0063` | `0.0047` | `0.5260` | **显著** (`p < 0.01`) |
| **Python vs TS `redeclare_const_let`** | `-5.3789` / `7.50e-08` | `1.73e-12` | `0.0000` | **极显著** (`p < 0.001`) |
| **Python 内联 Bash Post vs Pre-Guard** | `-3.6315` / `0.000282` | `0.000137` | `0.0000` | **极显著** (`p < 0.001`，`12 -> 0`) |
| **Python 内联 Bash Post-Guard vs TS** | `-1.1865` / `0.2354` | `0.6472` | `0.0000` | **无显著差异**（`0.00%` vs `0.15%`） |

**混淆因素说明**：Python 样本来自 **7** 个会话（`2,995` 次调用），TypeScript 样本来自 **273** 个会话（`38,674` 次调用），会话数与任务分布存在不均衡，解释总报错率时需结合外部环境报错占比共同解读。

## License

This project is licensed under the [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE).
