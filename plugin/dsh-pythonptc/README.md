# dsh-pythonptc

Stateless per-call Python PTC runtime plugin for DSH, featuring deterministic, zero-LLM (`< 2 ms`) dual-layer autofix for inline Bash commands and Python syntax.

## Architecture

- `src/index.ts`: Cordis `PythonPtcRuntime` plugin (stateless per-call execution, >64 KiB NDJSON deadlock-free framing, optional `fastLayer` & `autofix`).
- `worker/py_worker.py`: Pure Python 3.10+ standard-library worker (zero external dependencies).
- `worker/autofix/`: Deterministic AST & Bash pre-flight guards:
  - `bash_string_guard.py`: Protects `'\''` and regex backslashes in `tools.bash` Python string literals (`r"""..."""` / `'\\''`).
  - `heredoc_guard.py`: Dedents indented heredocs, strips trailing delimiter whitespace, restores control chars, and promotes colliding `python3 -c '...'` / `node -e '...'` to single-quoted heredocs (`<<'__VERICC_PYEOF__'`).

## Empirical Verification

- **10/10 (100%)** real Python PTC inline Bash failures fixed (8 indented heredocs + 1 `'\''` eaten + 1 `python3 -c` quote/newline collision).
- **0/10 (0.00%)** false positives on healthy Bash commands.

## Cordis Integration (`cordis.patch.yml`)

Enable `dsh-pythonptc`:

```yaml
plugins:
  dsh-pythonptc:
    enabled: true
```

One-line rollback (disable `dsh-pythonptc` and restore default runtime):

```yaml
plugins:
  dsh-pythonptc:
    enabled: false
```
