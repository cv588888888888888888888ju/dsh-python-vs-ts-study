import { spawn, type ChildProcessWithoutNullStreams } from 'node:child_process'
import { existsSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { Context } from '@deepseek-ai/cordis'
import {
  DUNDER_MEMBER,
  PORTABLE_RESERVED_WORDS,
  PtcRuntime,
  RESERVED_BINDING_GLOBALS,
  RESERVED_ERROR_MEMBERS,
  type PtcBindingNamespace,
  type PtcJsonValue,
  type PtcProgramFormat,
  type PtcRunFailure,
  type PtcRunRequest,
  type PtcRunResult,
  type PtcRunSpec,
} from '@deepseek-ai/dsh-ptc-runtime'

const IDENTIFIER_RE = /^[A-Za-z_][A-Za-z0-9_]*$/
const DEFAULT_TIMEOUT_MS = 30_000
const MAX_TIMEOUT_MS = 300_000
const DEFAULT_MAX_OUTPUT_BYTES = 1024 * 1024 // 1 MiB

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const WORKER_PATH = path.resolve(__dirname, '../worker/py_worker.py')

function resolvePythonBin(): string {
  if (process.env.VERICC_PTC_PYTHON) {
    return process.env.VERICC_PTC_PYTHON
  }
  const venvPy = path.resolve(__dirname, '../../.venv/bin/python')
  if (existsSync(venvPy)) {
    return venvPy
  }
  return 'python3'
}

function validateIdentifier(name: string, label: string): void {
  if (typeof name !== 'string' || !IDENTIFIER_RE.test(name)) {
    throw new TypeError(`${label} ${JSON.stringify(name)} must match ${IDENTIFIER_RE}`)
  }
  if (RESERVED_BINDING_GLOBALS.has(name)) {
    throw new TypeError(`${label} ${JSON.stringify(name)} is a reserved binding global`)
  }
  if (PORTABLE_RESERVED_WORDS.has(name)) {
    throw new TypeError(`${label} ${JSON.stringify(name)} is a portable reserved word`)
  }
}

function validateBindings(bindings: PtcBindingNamespace[]): void {
  const seenGlobals = new Set<string>()
  for (const ns of bindings) {
    validateIdentifier(ns.global, 'Binding global')
    if (seenGlobals.has(ns.global)) {
      throw new TypeError(`Duplicate binding global ${JSON.stringify(ns.global)}`)
    }
    seenGlobals.add(ns.global)

    if (ns.errorClass) {
      validateIdentifier(ns.errorClass.name, 'Error class name')
      const prop = ns.errorClass.memberNameProperty
      if (typeof prop !== 'string' || prop.length === 0) {
        throw new TypeError('errorClass.memberNameProperty must be a non-empty string')
      }
      if (RESERVED_ERROR_MEMBERS.has(prop) || DUNDER_MEMBER.test(prop)) {
        throw new TypeError(`errorClass.memberNameProperty ${JSON.stringify(prop)} is reserved`)
      }
    }
  }
}

function killProcessGroup(pid: number | undefined): void {
  if (!pid) return
  try {
    process.kill(-pid, 'SIGKILL')
  } catch {
    try {
      process.kill(pid, 'SIGKILL')
    } catch {
      // already dead
    }
  }
}

export interface VeriCCPtcRuntimeConfig {
  pythonBin?: string
  maxOutputBytes?: number
  vericcCacheDir?: string
  fastLayer?: boolean | { enabled?: boolean; storePath?: string }
  fastLayerStorePath?: string
}

export class VeriCCPtcRuntime extends PtcRuntime {
  readonly language = 'python'
  readonly isolation = 'process'
  private readonly pythonBin: string
  private readonly maxOutputBytes: number
  private readonly vericcCacheDir?: string
  private readonly fastLayerEnabled: boolean
  private readonly fastLayerStorePath?: string
  private readonly activeChildren = new Set<ChildProcessWithoutNullStreams>()

  constructor(ctx: Context, config: VeriCCPtcRuntimeConfig = {}) {
    super(ctx)
    this.pythonBin = config.pythonBin ?? resolvePythonBin()
    this.maxOutputBytes = config.maxOutputBytes ?? DEFAULT_MAX_OUTPUT_BYTES
    this.vericcCacheDir = config.vericcCacheDir
    if (typeof config.fastLayer === 'boolean') {
      this.fastLayerEnabled = config.fastLayer
      this.fastLayerStorePath = config.fastLayerStorePath
    } else if (config.fastLayer && typeof config.fastLayer === 'object') {
      this.fastLayerEnabled = config.fastLayer.enabled ?? true
      this.fastLayerStorePath = config.fastLayer.storePath ?? config.fastLayerStorePath
    } else {
      this.fastLayerEnabled = false
      this.fastLayerStorePath = config.fastLayerStorePath
    }
  }

  get programFormat(): PtcProgramFormat {
    return 'function-body'
  }

  get retainsState(): boolean {
    return false
  }

  get timeout(): { defaultMs: number; maxMs: number } {
    return { defaultMs: DEFAULT_TIMEOUT_MS, maxMs: MAX_TIMEOUT_MS }
  }

  get executionInstructions(): string {
    return [
      'Write a Python async function body (top-level `await` and `return` are supported).',
      'Host tools are exposed as async methods on their namespace (e.g. `await tools.foo({...})` or `await tools["foo"]({...})`).',
      'Type annotations (e.g. `TypedDict`) in the SDK are for static reference only and are NOT defined at runtime — always pass plain Python dicts (`{...}`) to tool methods, never instantiate `TypedDict` classes.',
      'Use `asyncio.gather(...)` for concurrent tool calls.',
      'Use `print(...)` for logs; return a JSON-serializable value as the final result.',
      'Hot pure byte kernels (`def f(data: bytes) -> bytes:`) can be decorated with `@vericc_hole(oracle=ref_fn)` for automatic background VeriCC compilation and cross-process `.so` acceleration.',
    ].join('\n')
  }

  resolve(request: PtcRunRequest): PtcRunSpec {
    const cwd = request.cwd ?? process.cwd()
    if (typeof cwd !== 'string' || !path.isAbsolute(cwd)) {
      throw new TypeError(`cwd must be an absolute path, got ${JSON.stringify(cwd)}`)
    }

    let timeoutMs: number | null
    if (request.timeoutMs === undefined) {
      timeoutMs = DEFAULT_TIMEOUT_MS
    } else if (request.timeoutMs === null) {
      timeoutMs = null
    } else if (typeof request.timeoutMs === 'number' && Number.isFinite(request.timeoutMs) && request.timeoutMs > 0) {
      timeoutMs = Math.min(request.timeoutMs, MAX_TIMEOUT_MS)
    } else {
      throw new TypeError(`timeoutMs must be a positive finite number or null, got ${JSON.stringify(request.timeoutMs)}`)
    }

    validateBindings(request.bindings)

    return {
      ...request,
      cwd,
      timeoutMs,
    }
  }

  async run(spec: PtcRunSpec): Promise<PtcRunResult> {
    if (spec.signal?.aborted) {
      return { logs: [], error: { kind: 'abort', message: 'Aborted before execution' } }
    }

    let spawnCmd = this.pythonBin
    let spawnArgs = ['-u', WORKER_PATH]
    let sandboxInfo: Record<string, unknown> | undefined

    if (spec.sandboxPolicy) {
      const ctxAny = this.ctx as unknown as {
        sandbox?: {
          confine?: (opts: {
            command: string
            args: string[]
            cwd: string
            policy: unknown
          }) => Promise<{ command: string; args: string[]; sandbox?: Record<string, unknown> }> | { command: string; args: string[]; sandbox?: Record<string, unknown> }
        }
      }
      if (!ctxAny.sandbox || typeof ctxAny.sandbox.confine !== 'function') {
        return {
          logs: [],
          error: { kind: 'sandbox-unavailable', message: 'Sandbox confinement requested but ctx.sandbox is unavailable' },
        }
      }
      const confined = await ctxAny.sandbox.confine({
        command: spawnCmd,
        args: spawnArgs,
        cwd: spec.cwd,
        policy: spec.sandboxPolicy,
      })
      spawnCmd = confined.command
      spawnArgs = confined.args
      sandboxInfo = confined.sandbox
    }

    const bindingMap = new Map<string, PtcBindingNamespace>()
    for (const b of spec.bindings) {
      bindingMap.set(b.global, b)
    }

    const logs: string[] = []
    let outputBytes = 0

    return new Promise<PtcRunResult>((resolve) => {
      let settled = false
      let timer: NodeJS.Timeout | undefined

      const child = spawn(spawnCmd, spawnArgs, {
        cwd: spec.cwd,
        detached: true,
        windowsHide: true,
        stdio: ['pipe', 'pipe', 'pipe'],
      })
      this.activeChildren.add(child)

      const cleanup = () => {
        if (timer) {
          clearTimeout(timer)
          timer = undefined
        }
        spec.signal?.removeEventListener('abort', onAbort)
        this.activeChildren.delete(child)
      }

      const finish = (result: PtcRunResult) => {
        if (settled) return
        settled = true
        cleanup()
        resolve(sandboxInfo ? ({ ...result, sandbox: sandboxInfo } as PtcRunResult) : result)
      }

      const failAndKill = (kind: PtcRunFailure['kind'], message: string) => {
        if (settled) return
        killProcessGroup(child.pid)
        finish({ logs, error: { kind, message } })
      }

      const onAbort = () => {
        failAndKill('abort', 'Execution aborted by signal')
      }
      spec.signal?.addEventListener('abort', onAbort, { once: true })

      if (spec.timeoutMs !== null) {
        timer = setTimeout(() => {
          failAndKill('timeout', `Execution exceeded timeoutMs (${spec.timeoutMs} ms)`)
        }, spec.timeoutMs)
      }

      const accountBytes = (str: string): boolean => {
        outputBytes += Buffer.byteLength(str, 'utf8')
        if (outputBytes > this.maxOutputBytes) {
          failAndKill('output-limit', `Output exceeded limit of ${this.maxOutputBytes} bytes`)
          return false
        }
        return true
      }

      let stdoutBuf = ''
      child.stdout.setEncoding('utf8')
      child.stdout.on('data', (chunk: string) => {
        if (settled) return
        stdoutBuf += chunk
        let idx: number
        while ((idx = stdoutBuf.indexOf('\n')) !== -1) {
          const line = stdoutBuf.slice(0, idx)
          stdoutBuf = stdoutBuf.slice(idx + 1)
          if (!line) continue
          if (!accountBytes(line)) return

          let msg: Record<string, unknown>
          try {
            msg = JSON.parse(line) as Record<string, unknown>
          } catch (err) {
            failAndKill('protocol', `Malformed NDJSON from worker: ${String(err)}`)
            return
          }

          if (msg.type === 'log') {
            logs.push(String(msg.text ?? ''))
          } else if (msg.type === 'call') {
            const id = msg.id
            const nsName = String(msg.namespace ?? '')
            const member = String(msg.member ?? '')
            const ns = bindingMap.get(nsName)
            const fn = ns?.functions?.[member]
            if (!fn) {
              child.stdin.write(
                JSON.stringify({ type: 'call_result', id, ok: false, error: { message: `Unknown binding ${nsName}.${member}` } }) + '\n',
              )
              continue
            }
            Promise.resolve()
              .then(() => fn(msg.args))
              .then((val: PtcJsonValue) => {
                if (settled) return
                try {
                  const frame = JSON.stringify({ type: 'call_result', id, ok: true, value: val })
                  child.stdin.write(frame + '\n')
                } catch (err) {
                  child.stdin.write(
                    JSON.stringify({ type: 'call_result', id, ok: false, error: { message: `Non-JSON binding result: ${String(err)}` } }) + '\n',
                  )
                }
              })
              .catch((err: unknown) => {
                if (settled) return
                const errMsg = err instanceof Error ? err.message : String(err)
                child.stdin.write(
                  JSON.stringify({ type: 'call_result', id, ok: false, error: { message: errMsg } }) + '\n',
                )
              })
          } else if (msg.type === 'result') {
            if (msg.ok) {
              finish({ logs, value: msg.value as PtcJsonValue })
            } else {
              const kind = (msg.kind as PtcRunFailure['kind']) || 'exception'
              finish({ logs, error: { kind, message: String(msg.message ?? 'Unknown error') } })
            }
            return
          } else {
            failAndKill('protocol', `Unknown frame type from worker: ${String(msg.type)}`)
            return
          }
        }
      })

      let stderrBuf = ''
      child.stderr.setEncoding('utf8')
      child.stderr.on('data', (chunk: string) => {
        stderrBuf += chunk
        accountBytes(chunk)
      })

      child.on('error', (err) => {
        failAndKill('worker-exit', `Worker spawn error: ${err.message}`)
      })

      child.on('exit', (code, signal) => {
        if (!settled) {
          const detail = stderrBuf.trim() ? `: ${stderrBuf.trim()}` : ''
          finish({
            logs,
            error: {
              kind: 'worker-exit',
              message: `Worker exited unexpectedly (code=${code}, signal=${signal})${detail}`,
            },
          })
        }
      })

      const initFrame = {
        type: 'run',
        program: spec.program,
        cwd: spec.cwd,
        virtualFs: Boolean(spec.sandboxPolicy || (spec as unknown as { virtualFs?: boolean }).virtualFs),
        sandboxPolicy: spec.sandboxPolicy,
        fastLayer: Boolean((spec as unknown as { fastLayer?: boolean }).fastLayer ?? this.fastLayerEnabled),
        fastLayerStorePath: (spec as unknown as { fastLayerStorePath?: string }).fastLayerStorePath ?? this.fastLayerStorePath,
        vericcCacheDir: this.vericcCacheDir,
        bindings: spec.bindings.map((b) => ({
          global: b.global,
          members: Object.keys(b.functions),
          errorClass: b.errorClass,
        })),
      }
      child.stdin.on('error', () => {
        // Ignore EPIPE if worker exits before initFrame write completes
      })
      child.stdin.write(JSON.stringify(initFrame) + '\n')
    })
  }
}

export default VeriCCPtcRuntime
