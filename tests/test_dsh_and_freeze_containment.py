"""Regression tests for canonical path containment in DSH host tools and freeze_results.py."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FREEZE_SCRIPT = ROOT / "scripts" / "freeze_results.py"
NATIVE_HOST = ROOT / "integration" / "dsh" / "native" / "checkpoint.host.js"
STATIC_PLUGIN = ROOT / "integration" / "dsh" / "plugin" / "lib" / "index.js"


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _build_minimal_freeze_workspace(workspace: Path) -> dict[str, Path]:
    """Create a valid legacy-freeze fixture inside ``workspace``."""

    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from tests.test_p0_harness import P0HarnessTest

    helper = P0HarnessTest("test_freeze_rejects_placeholder_validation")
    paths = helper.build_fixture(workspace)
    paths["frozen"].unlink(missing_ok=True)
    return paths


def _run_freeze(workspace: Path, extra_args: list[str]) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(
        [sys.executable, str(FREEZE_SCRIPT), "--project-root", str(workspace), *extra_args],
        cwd=str(workspace),
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )


class FreezeResultsContainmentTest(unittest.TestCase):
    def test_freeze_rejects_traversal_arguments_and_does_not_write_outside(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mmh-freeze-contain-") as temp:
            base = Path(temp)
            workspace = base / "workspace"
            outside = base / "outside"
            workspace.mkdir()
            outside.mkdir()
            paths = _build_minimal_freeze_workspace(workspace)

            outside_raw = outside / "raw.json"
            outside_raw.write_text(paths["raw"].read_text(encoding="utf-8"), encoding="utf-8")
            outside_contract = outside / "contract.json"
            outside_contract.write_text(paths["model"].read_text(encoding="utf-8"), encoding="utf-8")
            outside_code = outside / "evil.py"
            outside_code.write_text("print('evil')\n", encoding="utf-8")
            outside_val = outside / "validation.json"
            outside_val.write_text(paths["validation"].read_text(encoding="utf-8"), encoding="utf-8")
            outside_input = outside / "secret.csv"
            outside_input.write_text("a,b\n1,2\n", encoding="utf-8")
            outside_receipt = outside / "receipt.json"
            _write_json(outside_receipt, {"command_id": "c1", "exit_code": 0, "argv": ["python", "model.py"]})

            base_args = [
                "--source", paths["raw"].name,
                "--output", "frozen.json",
                "--run-id", "demo-run",
                "--model-contract", paths["model"].name,
                "--code", paths["code"].name,
                "--validation", paths["validation"].name,
                "--command", "python model.py",
            ]

            cases = [
                ("output", ["--output", "../outside/frozen.json"]),
                ("source", ["--source", "../outside/raw.json"]),
                ("model_contract", ["--model-contract", "../outside/contract.json"]),
                ("code", ["--code", "../outside/evil.py"]),
                ("validation", ["--validation", "../outside/validation.json"]),
                ("input", ["--input", "../outside/secret.csv"]),
                ("command_receipt", ["--command-receipt", "../outside/receipt.json"]),
                ("receipt", ["--receipt", "../outside/receipt.json"]),
            ]

            for label, override in cases:
                with self.subTest(vector=label):
                    args = list(base_args)
                    flag = override[0]
                    if flag in args:
                        idx = args.index(flag)
                        args[idx + 1] = override[1]
                    else:
                        args.extend(override)
                    proc = _run_freeze(workspace, args)
                    self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
                    self.assertIn("must stay inside the project root", proc.stderr)
                    self.assertFalse((outside / "frozen.json").exists())

    @unittest.skipIf(os.name == "nt", "symlink creation may require elevated privileges on Windows")
    def test_freeze_rejects_symlink_escape_for_output_and_inputs(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mmh-freeze-symlink-") as temp:
            base = Path(temp)
            workspace = base / "workspace"
            outside = base / "outside"
            workspace.mkdir()
            outside.mkdir()
            paths = _build_minimal_freeze_workspace(workspace)

            (workspace / "out_link").symlink_to(outside)
            outside_code = outside / "evil.py"
            outside_code.write_text("print('evil')\n", encoding="utf-8")
            (workspace / "code_link.py").symlink_to(outside_code)

            proc_out = _run_freeze(
                workspace,
                [
                    "--source", paths["raw"].name,
                    "--output", "out_link/frozen.json",
                    "--run-id", "demo-run",
                    "--model-contract", paths["model"].name,
                    "--code", paths["code"].name,
                    "--validation", paths["validation"].name,
                    "--command", "python model.py",
                ],
            )
            self.assertNotEqual(proc_out.returncode, 0, proc_out.stdout + proc_out.stderr)
            self.assertIn("must stay inside the project root", proc_out.stderr)
            self.assertFalse((outside / "frozen.json").exists())

            proc_code = _run_freeze(
                workspace,
                [
                    "--source", paths["raw"].name,
                    "--output", "frozen.json",
                    "--run-id", "demo-run",
                    "--model-contract", paths["model"].name,
                    "--code", "code_link.py",
                    "--validation", paths["validation"].name,
                    "--command", "python model.py",
                ],
            )
            self.assertNotEqual(proc_code.returncode, 0, proc_code.stdout + proc_code.stderr)
            self.assertIn("must stay inside the project root", proc_code.stderr)

    def test_freeze_allows_valid_relative_and_nested_paths(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mmh-freeze-valid-") as temp:
            workspace = Path(temp) / "workspace"
            workspace.mkdir()
            paths = _build_minimal_freeze_workspace(workspace)

            proc = _run_freeze(
                workspace,
                [
                    "--source", paths["raw"].name,
                    "--output", "nested/dir/frozen.json",
                    "--run-id", "demo-run",
                    "--model-contract", paths["model"].name,
                    "--code", paths["code"].name,
                    "--validation", paths["validation"].name,
                    "--input", paths["input"].name,
                    "--command", "python model.py",
                ],
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertTrue((workspace / "nested" / "dir" / "frozen.json").is_file())


class DshHostContainmentTest(unittest.TestCase):
    @unittest.skipIf(shutil.which("node") is None, "node executable not available")
    def test_both_dsh_hosts_block_traversal_symlinks_and_last_roots_poisoning(self) -> None:
        script = textwrap.dedent(
            """\
            const assert = require('node:assert/strict')
            const fs = require('node:fs')
            const os = require('node:os')
            const path = require('node:path')
            const { pathToFileURL } = require('node:url')

            const nativeHostPath = process.argv[1]
            const staticPluginPath = process.argv[2]

            function makeWorkspace() {
              const base = fs.mkdtempSync(path.join(os.tmpdir(), 'mmh-dsh-contain-'))
              const workspace = path.join(base, 'workspace')
              const outside = path.join(base, 'outside')
              fs.mkdirSync(path.join(workspace, 'paper'), { recursive: true })
              fs.mkdirSync(outside, { recursive: true })
              fs.writeFileSync(path.join(workspace, '02_MODEL_DECISION.md'), '# model\\n', 'utf8')
              fs.writeFileSync(path.join(workspace, 'paper', '00_PAPER_PLAN.md'), '# paper\\n', 'utf8')
              fs.writeFileSync(path.join(workspace, 'raw_results.json'), '{}', 'utf8')
              fs.writeFileSync(path.join(workspace, 'model_contract.json'), '{}', 'utf8')
              fs.writeFileSync(path.join(workspace, 'model.py'), 'print(1)\\n', 'utf8')
              fs.writeFileSync(path.join(workspace, 'validation.json'), '{}', 'utf8')
              fs.writeFileSync(path.join(workspace, 'input.csv'), 'a,b\\n', 'utf8')
              fs.writeFileSync(path.join(outside, 'canary.txt'), 'TOP_SECRET_CANARY\\n', 'utf8')
              fs.writeFileSync(path.join(outside, 'evidence_registry.json'), '{"evidence":[]}', 'utf8')
              if (process.platform !== 'win32') {
                fs.symlinkSync(path.join(outside, 'canary.txt'), path.join(workspace, 'symlink_canary.txt'))
                fs.symlinkSync(outside, path.join(workspace, 'symlink_outside_dir'))
              }
              return { base, workspace, outside }
            }

            function makeMockSubprocess() {
              const calls = []
              return {
                calls,
                subprocess: {
                  async resolveExecutable(name) {
                    return name === 'python' || name === 'harness' ? name : null
                  },
                  spawn(opts) {
                    calls.push(opts)
                    const out = 'a'.repeat(64) + '\\n'
                    return {
                      done: Promise.resolve({ exitCode: 0 }),
                      collected: {
                        stdout: { readFrom: () => ({ text: out }) },
                        stderr: { readFrom: () => ({ text: '' }) },
                      },
                    }
                  },
                },
              }
            }

            async function expectRejected(fn, label) {
              let err = null
              try {
                await fn()
              } catch (e) {
                err = e
              }
              assert.ok(err, `${label}: expected rejection error`)
              assert.match(String(err.message), /rejected/, `${label}: error should mention rejected: ${err.message}`)
            }

            async function verifyToolPair({ name, checkpoint, freeze, handlers, mock, workspace, outside }) {
              const fakeExec = {
                agent: { session: { header: { cwd: workspace } } },
                callId: `${name}-call-1`,
                signal: new AbortController().signal,
              }
              const realWorkspace = fs.realpathSync(workspace)

              // 1a) human_doc '..' traversal in contest_checkpoint
              await expectRejected(
                () => checkpoint.execute({
                  project_root: workspace,
                  stage: 'model',
                  human_doc: '../outside/canary.txt',
                  summary: 'traversal check',
                }, fakeExec),
                `${name}: human_doc traversal`,
              )
              assert.equal(mock.calls.length, 0, `${name}: sha256 must not be called on traversal`)

              // 1b) human_doc symlink escape
              if (process.platform !== 'win32') {
                await expectRejected(
                  () => checkpoint.execute({
                    project_root: workspace,
                    stage: 'model',
                    human_doc: 'symlink_canary.txt',
                    summary: 'symlink check',
                  }, fakeExec),
                  `${name}: human_doc symlink`,
                )
                assert.equal(mock.calls.length, 0, `${name}: sha256 must not be called on symlink`)
              }

              // 1c) absolute human_doc rejected
              await expectRejected(
                () => checkpoint.execute({
                  project_root: workspace,
                  stage: 'model',
                  human_doc: path.join(workspace, '02_MODEL_DECISION.md'),
                  summary: 'absolute human_doc check',
                }, fakeExec),
                `${name}: absolute human_doc`,
              )
              assert.equal(mock.calls.length, 0, `${name}: sha256 must not be called on absolute human_doc`)

              // 2) project_root '..' traversal poisoning lastRoots -> mm-evidence RPC
              const traversalRoot = `${workspace}/../outside`
              await expectRejected(
                () => checkpoint.execute({
                  project_root: traversalRoot,
                  stage: 'model',
                  human_doc: 'canary.txt',
                  summary: 'root traversal',
                }, fakeExec),
                `${name}: project_root traversal`,
              )
              assert.equal(mock.calls.length, 0, `${name}: sha256 must not be called on root traversal`)
              if (handlers) {
                const ev = await handlers.get('mm-evidence')({ project_root: traversalRoot })
                assert.equal(ev.ok, false, `${name}: mm-evidence must reject unvalidated traversalRoot`)
                assert.match(String(ev.reason), /rejected/)
                assert.equal(mock.calls.length, 0, `${name}: mm-evidence must not spawn on rejected root`)
              }

              // 3) harness_freeze_results '--output' traversal and other outside file arguments
              const baseFreeze = {
                project_root: workspace,
                source: 'raw_results.json',
                output: 'frozen.json',
                run_id: 'run-canary-1',
                model_contract: 'model_contract.json',
                code: ['model.py'],
                validation: ['validation.json'],
                input: ['input.csv'],
                command: 'python model.py',
              }
              const freezeVectors = [
                ['output traversal', { output: '../outside/frozen_from_native.json' }],
                ['source traversal', { source: '../outside/canary.txt' }],
                ['model_contract traversal', { model_contract: '../outside/canary.txt' }],
                ['code traversal', { code: ['../outside/canary.txt'] }],
                ['validation traversal', { validation: ['../outside/canary.txt'] }],
                ['input traversal', { input: ['../outside/canary.txt'] }],
              ]
              if (process.platform !== 'win32') {
                freezeVectors.push(['output symlink dir', { output: 'symlink_outside_dir/frozen.json' }])
                freezeVectors.push(['source symlink', { source: 'symlink_canary.txt' }])
              }
              for (const [label, patch] of freezeVectors) {
                await expectRejected(
                  () => freeze.execute({ ...baseFreeze, ...patch }, fakeExec),
                  `${name}: freeze ${label}`,
                )
                assert.equal(mock.calls.length, 0, `${name}: freeze ${label} must not spawn CLI`)
              }

              // 4) Valid relative and nested paths succeed and pass canonicalized paths
              const decision = await checkpoint.execute({
                project_root: workspace,
                stage: 'paper',
                human_doc: 'paper/00_PAPER_PLAN.md',
                summary: 'valid nested doc',
              }, fakeExec)
              assert.equal(decision.checkpoint_stage, 'paper')
              assert.equal(mock.calls.length, 1)
              assert.equal(mock.calls[0].cwd, realWorkspace)
              assert.equal(mock.calls[0].argv[3], path.join(realWorkspace, 'paper', '00_PAPER_PLAN.md'))

              await freeze.execute({ ...baseFreeze, output: 'sub/dir/frozen.json' }, fakeExec)
              assert.equal(mock.calls.length, 2)
              const freezeArgv = mock.calls[1].argv
              assert.equal(freezeArgv[freezeArgv.indexOf('--output') + 1], path.join(realWorkspace, 'sub', 'dir', 'frozen.json'))
              assert.equal(freezeArgv[freezeArgv.indexOf('--project') + 1], realWorkspace)
              assert.equal(fs.existsSync(path.join(outside, 'frozen_from_native.json')), false)
            }

            async function main() {
              const { base, workspace, outside } = makeWorkspace()
              try {
                // Native dynamic host (checkpoint.host.js)
                const nativeMock = makeMockSubprocess()
                const handlers = new Map()
                const nativeTools = new Map()
                global.harness = {
                  handle: (name, fn) => handlers.set(name, fn),
                  defineTool: (def) => def,
                  registerTool: (_ctx, def) => nativeTools.set(def.name, def),
                }
                const nativeSrc = fs.readFileSync(nativeHostPath, 'utf8')
                const nativePlugin = new Function(nativeSrc)()
                nativePlugin.apply({
                  subprocess: nativeMock.subprocess,
                  get: (k) => (k === 'userQuestions' ? { ask: async () => ({ answers: [{ selected: ['ok'] }] }) } : undefined),
                })
                await verifyToolPair({
                  name: 'native',
                  checkpoint: nativeTools.get('contest_checkpoint'),
                  freeze: nativeTools.get('harness_freeze_results'),
                  handlers,
                  mock: nativeMock,
                  workspace,
                  outside,
                })

                // Static host plugin (plugin/lib/index.js)
                const staticMock = makeMockSubprocess()
                const staticTools = new Map()
                const staticMod = await import(pathToFileURL(staticPluginPath).href)
                staticMod.apply({
                  subprocess: staticMock.subprocess,
                  get: (k) => (k === 'userQuestions' ? { ask: async () => ({ answers: [{ selected: ['ok'] }] }) } : undefined),
                  tools: { register: (def) => { staticTools.set(def.name, def); return () => staticTools.delete(def.name) } },
                })
                await verifyToolPair({
                  name: 'static',
                  checkpoint: staticTools.get('contest_checkpoint'),
                  freeze: staticTools.get('harness_freeze_results'),
                  handlers: null,
                  mock: staticMock,
                  workspace,
                  outside,
                })
                console.log('DSH_CONTAINMENT_OK')
              } finally {
                fs.rmSync(base, { recursive: true, force: true })
              }
            }

            main().catch((err) => {
              console.error(err)
              process.exit(1)
            })
            """
        )
        proc = subprocess.run(
            ["node", "-e", script, str(NATIVE_HOST), str(STATIC_PLUGIN)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("DSH_CONTAINMENT_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
