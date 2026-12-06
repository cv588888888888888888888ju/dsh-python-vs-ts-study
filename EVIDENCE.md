# Evidence & Methodology

All metrics in [`data/summary.json`](data/summary.json) were produced by [`scripts/analyze_dsh_py_vs_ts.py`](scripts/analyze_dsh_py_vs_ts.py) over **730** `session.v4.jsonl.zstd` files and the Shadow memedit telemetry log.

## 1. Accounting & Error Classification Invariants

- **Error Detection**: `run_code` failures are determined strictly from `data.error`, `msg.isError`, or `msg.is_error`. Normal `stdout` (`isError=False`) containing substrings such as `SyntaxError:` is never misclassified as an error.
- **Inline Bash Detection**: Covers `tools.bash(`, `bash -c`, `sh -c`, `subprocess.(run|Popen|check_output)`, `execSync`, and `spawnSync`, plus `tool/ptc-dispatch` (`name == "bash"`) with bilingual (EN/ZH) Bash syntax error matching and `bash -n` / `sh -n` disk-check filtering.
- **Conservation**:
  - Python Combined (`2,981` calls, `7` sessions): `total_errors = 141` (`intrinsic = 32` + `external = 109`); `pre_guard (1,328 calls, 63 errors)` + `post_guard (1,653 calls, 78 errors)` = `2,981` calls, `141` errors.
  - TypeScript (`38,674` calls, `273` sessions): `total_errors = 1,644` (`intrinsic = 858` + `external = 786`; `redeclare_const_let = 372`).

## 2. Statistical Methods

- **Confidence Intervals**: Two-sided 95% Wilson score intervals (`wilson_ci`).
- **Hypothesis Tests**: Two-sample proportion Z-test (`two_sample_z_test`) and exact 2x2 Fisher test (`fisher_exact_2x2` via log-gamma hypergeometric PMF).
- **Errors Avoided**: `expected_at_baseline - observed` with Wald 95% CI (`errors_avoided_vs_baseline`).

## 3. Autofix, Shadow & Offline Benchmarks

- **Live Fast Layer**: `autofix_total = 10` (`auto_import = 7`, `heredoc_dedent = 3`, `diag_complete = 8`); `post_guard` window: `autofix_total = 6` (`auto_import = 5`, `heredoc_dedent = 1`, `diag_complete = 5`).
- **Shadow Memedit**: `7` events recorded (`verified_online = 0`, `infer_ms_p50 = 5.07`, `verify_ms_p50 = 0.12`).
- **Offline Replay & Benchmarks**:
  - `bash_guard_replay`: `10/10` fixed, `0/10` false positives.
  - `memedit_v2_vs_v1_50q`: Arm3 Zero-Shot `10/50 (20%)` vs `3/50 (6%)`; Arm4 Continual Causal `18/50 (36%)` vs `15/50 (30%)`; adversarial false positives `0/10`; 30K long-context `108` episodes.

## 4. Integrity & Privacy

- `top_signatures` is omitted from `data/summary.json` to prevent raw stdout leaks.
- All tracked files are verified against `SHA256SUMS.txt`.
