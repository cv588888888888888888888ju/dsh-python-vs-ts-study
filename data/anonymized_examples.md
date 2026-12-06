# Anonymized Structural Error Examples

All examples below are structurally reconstructed using generic placeholder identifiers (`svc`, `item`, `/tmp/demo/app.log`) and contain zero real business logic, paths, or credentials.

## 1. TypeScript: Cross-Cell `const`/`let` Redeclaration

In persistent notebook/sandbox runtimes, `const` or `let` bindings from an earlier `run_code` cell remain in the top-level lexical scope.

```ts
// Cell 1
const svc = { endpoint: "/tmp/demo/app.log" };

// Cell 2 (redeclares `svc` in the same lexical scope)
const svc = { endpoint: "/tmp/demo/other.log" };
// -> SyntaxError: Identifier 'svc' has already been declared
```

## 2. TypeScript: Unescaped Backtick Inside Template Literal

Embedding shell commands or markdown snippets inside a TypeScript template literal without escaping inner backticks breaks parsing.

```ts
const cmd = `echo `date` > /tmp/demo/app.log`;
// -> SyntaxError: Unexpected identifier 'date'
```

## 3. Python: Language-Switch `const` Carryover

When switching from TypeScript to Python `run_code`, residual `const` declarations appear in Python code.

```python
const item = {"id": 1, "path": "/tmp/demo/app.log"}
# -> SyntaxError: invalid syntax
```

## 4. Python: Pure Syntax Error & Missing `import asyncio`

```python
async def fetch_status(svc):
    return await svc.ping()

# Missing `import asyncio` or invalid indentation in block
res = asyncio.run(fetch_status(svc))
# -> NameError: name 'asyncio' is not defined
```

## 5. Python: Triple-Quoted Inline Bash Heredoc Inside Indented Block

Embedding a multi-line Bash heredoc inside an indented Python function via triple-quoted strings often introduces unintended leading indentation or unescaped quotes, triggering shell syntax errors.

```python
def run_check():
    script = """
    cat <<'EOF' > /tmp/demo/app.log
    status=ok
    EOF
    """
    # Leading spaces before `EOF` prevent heredoc termination:
    # -> bash: warning: here-document delimited by end-of-file (wanted `EOF')
```
