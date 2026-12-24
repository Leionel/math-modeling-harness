// mm-phase3 — static host plugin (restart-persistent) for the math-modeling
// harness. Registers the two Phase 3 tools through the host-plane tools
// service (`ctx.tools.register`), which survives DSH restarts, unlike the
// dynamic sandbox (`harness.*` is only handed into dynamic packages).
//
// Hybrid split (2026-08-23): tools live here; the Phase 3 panels
// (progress / Evidence) live in ../native/checkpoint.client.js as a dynamic
// package because their client↔host RPC channel (host.call ↔ harness.handle)
// exists only inside the dynamic sandbox — the static api-remotes gateway
// fixes its capability set at build time, so a static panel RPC would require
// editing shipped DSH code (against the plan's "no shipped-file changes" rule).
//
// Zero runtime dependencies: definitions are hand-built canonical
// ToolDefinitions (JSON-Schema `required` arrays), so the profile install
// needs no registry fetch.
//
// Safety contract (unchanged from the dynamic version):
// - project_root / human_doc must sit inside exec.agent.session.header.cwd;
// - tools are executors only: PASS verdicts come from the harness CLI
//   evaluator, never from here;
// - failed calls throw (isError) and produce no Deliverables chip.
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

export const name = 'mm-phase3'
// Cordis guard: every service accessed as a ctx property must be declared
// here, or property access throws "cannot get property X without inject".
// `tools` is the host-plane tool-registry service used below; `subprocess`
// backs the freeze/hash spawns. userQuestions/sandboxPolicy stay on
// ctx.get() (guard-free accessor) — they are read-only lookups, and
// userQuestions is hard-checked manually right after.
export const inject = ['subprocess', 'tools']

// Deployment may provide an installed `harness` entry point or a path to
// harness.py through MATH_HARNESS_CLI.  Source checkouts use the plugin's
// location to find the sibling script without embedding a machine path.
const LOCAL_HARNESS_CLI = fileURLToPath(new URL('../../../../scripts/harness.py', import.meta.url))

const STAGE_OPTIONS = {
  research: ['完成调研，进入模型选型', '继续调研'],
  model: ['接受并进入求解', '需修改', '继续调研'],
  solve: ['接受求解结果，进入论文', '需修改', '重新计算'],
  paper: ['论文初稿完成，进入审查', '需修改'],
  review: ['修订完成，进入提交准备', '需修改'],
  submit: ['确认提交清单', '需修改'],
}
const STAGES = Object.keys(STAGE_OPTIONS)

async function resolveHarnessCommand(subprocess) {
  const configured = typeof process.env.MATH_HARNESS_CLI === 'string' ? process.env.MATH_HARNESS_CLI.trim() : ''
  if (configured) {
    if (/\.py$/i.test(configured)) {
      const python = await subprocess.resolveExecutable('python')
      if (!python) throw new Error('MATH_HARNESS_CLI points to Python source, but no python executable is available')
      return [python, configured]
    }
    const executable = await subprocess.resolveExecutable(configured)
    if (!executable) throw new Error(`MATH_HARNESS_CLI executable is unavailable: ${configured}`)
    return [executable]
  }
  if (fs.existsSync(LOCAL_HARNESS_CLI)) {
    const python = await subprocess.resolveExecutable('python')
    if (!python) throw new Error(`source Harness found at ${LOCAL_HARNESS_CLI}, but no python executable is available`)
    return [python, LOCAL_HARNESS_CLI]
  }
  const executable = await subprocess.resolveExecutable('harness')
  if (!executable) throw new Error('Harness entry point unavailable; set MATH_HARNESS_CLI to harness or harness.py')
  return [executable]
}

const IS_WIN = process.platform === 'win32'
const MAX_SYMLINK_DEPTH = 40

const comparePath = (p) => (IS_WIN ? p.toLowerCase() : p)
const isWindowsDrivePath = (p) => /^[a-zA-Z]:[\\/]/.test(p)

function canonicalRealpath(p) {
  return typeof fs.realpathSync.native === 'function'
    ? fs.realpathSync.native(p)
    : fs.realpathSync(p)
}

function resolveWithRealAncestors(targetPath, depth = 0) {
  if (depth > MAX_SYMLINK_DEPTH) {
    throw new Error(`rejected: too many symbolic links while resolving ${targetPath}`)
  }
  try {
    return canonicalRealpath(targetPath)
  } catch (error) {
    if (!error || (error.code !== 'ENOENT' && error.code !== 'ENOTDIR')) throw error
  }
  try {
    const stat = fs.lstatSync(targetPath)
    if (stat.isSymbolicLink()) {
      const linkTarget = fs.readlinkSync(targetPath)
      const resolvedTarget = path.resolve(path.dirname(targetPath), linkTarget)
      return resolveWithRealAncestors(resolvedTarget, depth + 1)
    }
  } catch {
    // targetPath does not exist; walk up to nearest existing ancestor below
  }
  const missingSegments = []
  let current = targetPath
  while (true) {
    const parent = path.dirname(current)
    if (parent === current) {
      return path.resolve(targetPath)
    }
    missingSegments.unshift(path.basename(current))
    current = parent
    try {
      const realAncestor = canonicalRealpath(current)
      return path.join(realAncestor, ...missingSegments)
    } catch (error) {
      if (!error || (error.code !== 'ENOENT' && error.code !== 'ENOTDIR')) throw error
      try {
        const stat = fs.lstatSync(current)
        if (stat.isSymbolicLink()) {
          const linkTarget = fs.readlinkSync(current)
          const resolvedTarget = path.resolve(path.dirname(current), linkTarget)
          return path.join(resolveWithRealAncestors(resolvedTarget, depth + 1), ...missingSegments)
        }
      } catch {
        // continue walking up
      }
    }
  }
}

function isInsideBase(realBase, resolvedCandidate) {
  const rel = path.relative(comparePath(realBase), comparePath(resolvedCandidate))
  if (rel === '') return true
  if (rel === '..' || rel.startsWith(`..${path.sep}`) || path.isAbsolute(rel)) return false
  return true
}

export function apply(ctx) {
  const subprocess = ctx.subprocess
  const userQuestions = ctx.get('userQuestions')
  if (userQuestions === undefined) throw new Error('userQuestions service unavailable')
  const policy = ctx.get('sandboxPolicy')

  function sessionRoot(exec) {
    const headerCwd = exec.agent === undefined || exec.agent === null ? undefined : exec.agent.session.header.cwd
    if (typeof headerCwd === 'string' && headerCwd.length > 0) return headerCwd
    return policy === undefined ? undefined : policy.workspaceRoot
  }

  function ensureInside(raw, base, label, options = {}) {
    const candidate = String(raw ?? '').trim()
    const baseText = base === undefined || base === null ? '' : String(base).trim()
    if (!candidate || !baseText) throw new Error(`${label} is required`)
    let realBase
    try {
      realBase = canonicalRealpath(path.resolve(baseText))
    } catch {
      throw new Error(`rejected: workspace ${baseText} does not exist`)
    }
    if (options.requireAbsolute && !path.isAbsolute(candidate)) {
      throw new Error(`rejected: ${label} ${candidate} is outside this session workspace ${realBase}`)
    }
    if (options.requireRelative && (path.isAbsolute(candidate) || isWindowsDrivePath(candidate) || /^[\\/]/.test(candidate))) {
      throw new Error(`rejected: ${label} ${candidate} must be relative to ${realBase}`)
    }
    const resolvedCandidate = resolveWithRealAncestors(path.resolve(realBase, candidate))
    if (!isInsideBase(realBase, resolvedCandidate)) {
      throw new Error(`rejected: ${label} ${candidate} is outside this session workspace ${realBase}`)
    }
    return resolvedCandidate
  }

  async function sha256(path, cwd, signal) {
    const exe = await subprocess.resolveExecutable('python')
    const handle = subprocess.spawn({
      argv: [exe, '-c', "import hashlib,sys;print(hashlib.sha256(open(sys.argv[1],'rb').read()).hexdigest())", path],
      cwd,
      stdio: { stdin: 'ignore', stdout: { maxBytes: 8192 }, stderr: { maxBytes: 8192 } },
      graceMs: 3000,
      signal,
      env: { PYTHONUTF8: '1' },
    })
    const outcome = await handle.done
    if (outcome.exitCode !== 0) throw new Error(`cannot hash ${path}: ${(handle.collected.stderr?.readFrom(0).text || '').trim()}`)
    return handle.collected.stdout.readFrom(0).text.trim()
  }

  ctx.tools.register({
    name: 'contest_checkpoint',
    description: [
      'Present one math-modeling human checkpoint confirmation card: the human reasoning projection document is primary, machine evidence stays secondary.',
      'Binds the decision to the current artifact (document path plus its SHA-256), asks through the standard question flow with a dedicated presentation intent, and returns a structured decision record.',
      'The answer encoding is identical to ask_user_question; approval semantics come from option labels, never their order.',
    ].join(' '),
    parameters: {
      type: 'object',
      required: ['project_root', 'stage', 'human_doc', 'summary'],
      properties: {
        project_root: { type: 'string', description: 'Absolute path of the contest project root; must be inside this session workspace.' },
        stage: { type: 'string', enum: STAGES, description: 'Workflow axis stage this checkpoint closes.' },
        human_doc: { type: 'string', description: 'Human projection document path (project-root-relative), e.g. 02_MODEL_DECISION.md.' },
        summary: { type: 'string', description: 'Short summary of the human reasoning in that document, shown as the card primary text.' },
        evidence: { type: 'string', description: 'Optional extra machine-evidence line (hash/PASS artifact id) to show under the summary.' },
        options: { type: 'array', items: { type: 'string' }, description: 'Optional custom choice labels; defaults to the stage-appropriate set.' },
        approve: { type: 'string', description: 'Which option label approves this checkpoint; defaults to the stage-appropriate accepting label. Approval semantics ride the label, never its position.' },
        question: { type: 'string', description: 'Override the default confirm question.' },
      },
    },
    output: {
      schema: {
        type: 'object',
        additionalProperties: false,
        required: ['decision', 'approved', 'checkpoint_stage', 'human_doc', 'doc_sha256'],
        properties: {
          decision: { type: 'string' },
          approved: { type: 'boolean' },
          note: { type: 'string' },
          checkpoint_stage: { type: 'string' },
          human_doc: { type: 'string' },
          doc_sha256: { type: 'string' },
        },
      },
      render: (_args, value) => [{
        type: 'text',
        text: [
          `checkpoint[${value.checkpoint_stage}] decision: ${value.decision} (${value.approved ? 'approved' : 'not approved'})${value.note ? ` · note: ${value.note}` : ''}`,
          `artifact: ${value.human_doc} sha256=${value.doc_sha256.slice(0, 12)}`,
        ].join('\n'),
      }],
    },
    presentCall: (args) => ({
      card: 'generic',
      title: `checkpoint · ${args.stage}`,
      kind: 'read',
      locations: [{ path: args.human_doc }],
    }),
    async execute(args, exec) {
      const root = ensureInside(String(args.project_root ?? ''), sessionRoot(exec), 'project_root', { requireAbsolute: true })
      if (!STAGES.includes(args.stage)) throw new Error(`stage must be one of ${STAGES.join('/')}`)
      const docPath = ensureInside(String(args.human_doc ?? ''), root, 'human_doc', { requireRelative: true })
      const digest = await sha256(docPath, root, exec.signal)
      const labels = Array.isArray(args.options) && args.options.length > 0 ? args.options.map(String) : [...STAGE_OPTIONS[args.stage]]
      const approve = String(args.approve ?? STAGE_OPTIONS[args.stage][0])
      if (!labels.includes(approve)) throw new Error(`approve label ${approve} is not among options [${labels.join(', ')}]`)
      const answer = await userQuestions.ask({
        questions: [{
          id: 'checkpoint',
          header: `Checkpoint · ${args.stage}`,
          question: String(args.question ?? '是否接受本阶段成果并继续？'),
          detail: args.summary,
          options: labels.map((label) => ({ label })),
          intent: {
            kind: 'contest-checkpoint',
            approve,
            stage: args.stage,
            doc: String(args.human_doc),
            digest: digest.slice(0, 12),
            ...(args.evidence !== undefined ? { evidence: String(args.evidence) } : {}),
          },
        }],
        agent: exec.agent,
        signal: exec.signal,
      })
      const row = answer.answers[0]
      const decision = row.selected[0] ?? '(empty)'
      return {
        decision,
        approved: decision === approve,
        ...(row.custom !== undefined && row.custom !== null && row.custom !== '' ? { note: String(row.custom) } : {}),
        checkpoint_stage: args.stage,
        human_doc: String(args.human_doc),
        doc_sha256: digest,
      }
    },
  })

  ctx.tools.register({
    name: 'harness_freeze_results',
    description: [
      'Freeze one verified result set of a math-modeling project via the repository harness CLI (`harness freeze --kind results`).',
      'The tool is an executor only: the PASS verdict comes from the deterministic validation evaluator inside the CLI, never from this tool.',
      'All relative paths are resolved against project_root by the CLI itself. Freeze refuses to overwrite an existing output file.',
      'On success the frozen document becomes a deliverable chip for this turn; on a non-zero exit the tool fails with the verifier output attached.',
    ].join(' '),
    parameters: {
      type: 'object',
      required: ['project_root', 'source', 'output', 'run_id', 'model_contract', 'code', 'validation'],
      properties: {
        project_root: { type: 'string', description: 'Absolute path of the contest project root; must be inside this session workspace.' },
        source: { type: 'string', description: 'Raw results JSON path (project-root-relative or absolute).' },
        output: { type: 'string', description: 'Frozen results JSON path to create; must not already exist.' },
        run_id: { type: 'string', description: 'Run id that must match the model contract run_id.' },
        model_contract: { type: 'string', description: 'Model contract JSON path.' },
        code: { type: 'array', items: { type: 'string' }, description: 'Code files hashed into the freeze snapshot (at least one).' },
        validation: { type: 'array', items: { type: 'string' }, description: 'Validation report JSON paths (at least one).' },
        input: { type: 'array', items: { type: 'string' }, description: 'Optional input data files hashed into the snapshot.' },
        command: { type: 'string', description: 'Legacy free-text command metadata; compatibility only, not execution evidence.' },
      },
    },
    output: {
      schema: {
        type: 'object',
        additionalProperties: false,
        required: ['ok', 'exit_code', 'stdout', 'stderr'],
        properties: {
          ok: { type: 'boolean' },
          exit_code: { oneOf: [{ type: 'integer' }, { type: 'null' }] },
          stdout: { type: 'string' },
          stderr: { type: 'string' },
        },
      },
      render: (_args, value) => [{ type: 'text', text: value.stdout.trim() || value.stderr.trim() || `freeze exited with ${value.exit_code}` }],
    },
    presentCall: (args) => ({
      card: 'generic',
      title: `freeze results → ${args.output}`,
      kind: 'edit',
      locations: [{ path: args.output }],
    }),
    async execute(args, exec) {
      const root = ensureInside(String(args.project_root ?? ''), sessionRoot(exec), 'project_root', { requireAbsolute: true })
      const source = ensureInside(args.source, root, 'source')
      const output = ensureInside(args.output, root, 'output')
      const modelContract = ensureInside(args.model_contract, root, 'model_contract')
      if (!Array.isArray(args.code) || args.code.length === 0) throw new Error('code is required')
      const code = args.code.map((item, idx) => ensureInside(item, root, `code[${idx}]`))
      if (!Array.isArray(args.validation) || args.validation.length === 0) throw new Error('validation is required')
      const validation = args.validation.map((item, idx) => ensureInside(item, root, `validation[${idx}]`))
      const input = (args.input ?? []).map((item, idx) => ensureInside(item, root, `input[${idx}]`))
      const harnessCommand = await resolveHarnessCommand(subprocess)
      const argv = [...harnessCommand, 'freeze', '--kind', 'results', '--project', root,
        '--source', source, '--output', output, '--run-id', args.run_id,
        '--model-contract', modelContract]
      for (const item of code) argv.push('--code', item)
      for (const item of validation) argv.push('--validation', item)
      for (const item of input) argv.push('--input', item)
      if (args.command !== undefined) argv.push('--command', args.command)
      const handle = subprocess.spawn({
        argv,
        cwd: root,
        stdio: { stdin: 'ignore', stdout: { maxBytes: 262144 }, stderr: { maxBytes: 131072 } },
        graceMs: 5000,
        signal: exec.signal,
        env: { PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8' },
      })
      const outcome = await handle.done
      const stdout = handle.collected.stdout === undefined ? '' : handle.collected.stdout.readFrom(0).text
      const stderr = handle.collected.stderr === undefined ? '' : handle.collected.stderr.readFrom(0).text
      const value = { ok: outcome.exitCode === 0, exit_code: outcome.exitCode, stdout, stderr }
      if (outcome.exitCode !== 0) {
        throw new Error(`harness_freeze_results failed (exit ${outcome.exitCode}):\n${(stderr || stdout).slice(-2000)}`)
      }
      return value
    },
  })
}
