# DeepSeek Python vs TypeScript Tool-Use Error Rates (DSH Empirical Study)

An empirical, reproducible study comparing DeepSeek's `run_code` tool-use error rates in **Python** vs **TypeScript** across **728** real DSH (`session.v4.jsonl.zstd`) sessions.

## Key Findings (from `data/summary.json`)

| Metric | Python | TypeScript |
|---|---:|---:|
| Sessions | 5 | 273 |
| `run_code` Calls | 1,323 | 38,676 |
| Avg Code Length (chars) | 1,256.8 | 1,037.3 |
| Total Errors | 73 (5.52%) | 2,403 (6.21%) |
| Intrinsic Errors (excl. external/assertion) | 72 (5.44%) | 2,344 (6.06%) |
| Wilson 95% CI (Intrinsic) | [4.34%, 6.80%] | [5.83%, 6.30%] |

- **Recent 80-session window**: Python `1,322` calls (`5` sessions) vs TypeScript `16,934` calls (`71` sessions).
- **Confounders & Limitations**: Python calls are concentrated in `py_sess=5` sessions vs `ts_sess=273` TypeScript sessions. A balanced comparison requires `E >= 30` independent Python sessions across diverse tasks.

## Reproduce

```bash
python3 scripts/analyze_dsh_py_vs_ts.py --sessions-dir ~/.dsh/sessions --out data/summary.json
sha256sum -c SHA256SUMS.txt
```

## Artifacts

- [scripts/analyze_dsh_py_vs_ts.py](scripts/analyze_dsh_py_vs_ts.py): Read-only analyzer (stdlib + `compression.zstd` / `zstd -dc` fallback).
- [data/summary.json](data/summary.json): Aggregated statistics, Wilson 95% CIs, two-sample Z-tests, and anonymized error signatures.
- [data/anonymized_examples.md](data/anonymized_examples.md): Reconstructed structural error examples.
- [EVIDENCE.md](EVIDENCE.md): Statistical definitions, privacy audit checklist, and checksum verification.
