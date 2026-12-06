# Evidence & Verification Methodology

## 1. Statistical Definitions

- **Wilson 95% Confidence Interval**: Score interval with $z = 1.959963984540054$ for proportion $\hat{p} = k / n$.
- **Two-Sample Proportion Z-Test**: Pooled proportion $\hat{p}_{\text{pool}} = (k_1 + k_2) / (n_1 + n_2)$, standard error $\text{SE} = \sqrt{\hat{p}_{\text{pool}}(1 - \hat{p}_{\text{pool}})(1/n_1 + 1/n_2)}$, two-sided exact $p$-value via `math.erfc(abs(z) / math.sqrt(2))`.
- **Intrinsic Error Filter**: Excludes external `ToolCallError`, timeouts, `worker-exit`, `EACCES`/`ENOENT`, and intentional `AssertionError`.

## 2. Privacy & Anonymization Audit

All error signatures in `data/summary.json` replace file paths with `<PATH>`, quoted strings with `<STR>`, line numbers with `<N>`, and hex IDs with `<ID>`. All examples in `data/anonymized_examples.md` use generic placeholders (`svc`, `item`, `/tmp/demo/app.log`).

## 3. Checksum Verification

```bash
sha256sum -c SHA256SUMS.txt
```
