# 中文操作手册与排障参考

[返回 README](../../README.md) · [中文使用说明](harness_walkthrough.md) · [分阶段 Agent Prompt](staged_agent_prompts.md) · [CLI / MCP / Dashboard 统一工作流](../../docs/UNIFIED_WORKFLOW.md)

本手册涵盖完整中文操作面：公共主流程、人工确认动作、进阶与兼容命令、Machine Views、
目录与三层 ownership 模型、preset、比赛规则 profile、v1 迁移、哈希策略、排障与开发检查。
完整 CLI 命令清单可运行 `harness --help-all` 查看。

这是一个证据、验证与竞赛合规 Harness。正常使用只需要一个 paper project
root、一个比赛 seed/competition 和一个 preset；底层脚本仍保留为 debug
appendix。Harness 不替用户猜题、伪造结果、上传比赛门户或把测试当成奖项
能力证明。

## 5–10 分钟上手：公共主流程

公共操作面收敛为 `init`、`status`、`prepare`、`execute`、`check`、`submit`
六类动作。Gate 仍按比赛阶段推进，而不是把六条命令机械地只跑一遍；每一步都在
同一个独立 `PROJECT_ROOT` 中工作。机器消费者请加 `--json`，命令返回码仍表示事实状态。

在仓库根目录运行：

```powershell
python scripts/harness.py init `
  --project C:\work\math-q1 `
  --competition cumcm `
  --preset research

python scripts/harness.py status --project C:\work\math-q1 --json
python scripts/harness.py prepare M1 --project C:\work\math-q1 --json
python scripts/harness.py check M1 --project C:\work\math-q1 --json
python scripts/harness.py prepare P1 --project C:\work\math-q1 --json
python scripts/harness.py execute --project C:\work\math-q1 --stage smoke `
  --covers-model M-Q1 --covers-question q1 --covers-contract-item EQ-Q1-OBJ `
  -- python model.py
python scripts/harness.py check P1 --project C:\work\math-q1 --json
python scripts/harness.py submit check --project C:\work\math-q1 --json
```

`execute` 会捕获真实进程的 receipt；`check` 重新计算 Gate，`submit check`
只做提交前事实核验，不会上传。W1/W2/S1 与 F1 仍按 Gate 顺序推进；具体
阶段在 `prepare` 和 `check` 中选择。`status --json` 与 `context --json` 会返回
`ruleset_id` 及命中文件范围；id 相同只表示可复用已有规则理解，Gate 和合同
freshness 仍照常检查。

### 需要人点头的两条动作

上面的循环全是可重算的事实，机器自己就能跑。只有两处必须人参与，它们不在这六类
动作里：

```powershell
# 记一次人工确认。需要人工 checkpoint 的 Gate 只认 --actor human 的行
python scripts/harness.py checkpoint approve w1 --project C:\work\math-q1 `
  --role "队长" --decision approve

# 声明这一程 agent 可以替你走多远
python scripts/harness.py mode auto --project C:\work\math-q1 --set-by "你的名字"
```

`checkpoint approve` 追加一份哈希链化的决策 artifact，并在 `run_manifest` 里追加一行
控制真相；`--actor agent` 表示这一条是 agent 代答的，它**不会**清掉任何需要人工确认的
Gate。`mode` 有 `auto`（非 Gate 动作不必逐条问）和 `accept-edits`（改动逐条批）两种，
只写入 `control.operator_mode` 及其只追加的变更史，**不放宽任何 Gate**——它的作用是让
"全程无人监督跑完"这件事在事后无法被说成有人看过。

给人看的完整顺序、每个 preset 的边界和排障路径，见
[使用说明](harness_walkthrough.md)；跑起来之后用只读控制台
`dashboard/` 看，它没有写入路径。

## Advanced / Compat

以下入口用于分阶段 authoring、调试、审查、冻结和迁移；公共主流程仍只保留上面的
六类动作。旧入口不会被删除，`run` 是 `execute` 的兼容别名。

如果希望使用短命令，在本地 checkout 做 editable 安装：

```powershell
python -m pip install -r requirements-dev.txt
python -m pip install --no-deps -e .
harness --help
harness --help-all
```

当前 `harness` console entry 支持本地 editable checkout；尚未承诺把 schemas、
references、assets 和模板打入可独立分发的 wheel。发布型 wheel 属未来平台化
范围，不能用一次 `pip install .` 的成功替代资源完整性验证。

`init` 只写四个最小 **machine-state** 文件：`competition_profile.json`、
`run_manifest.json`、`artifact_dag.json`、`run_index.json`。它不创建几十个空
JSON，也不生成不存在的 model、result、paper 或 receipt。同时它只在缺失时
建立作者工作面：`00_PROJECT_BRIEF.md`、`01_RESEARCH_NOTES.md`、
`02_MODEL_DECISION.md`、`03_SOLUTION_REPORT.md`、`paper/00_PAPER_PLAN.md`
和空的 `.harness/` 分层目录；这些是待填写的工作文档，不是已经完成的研究。
新项目会停在 M1，直到用户提供真实题面、数据边界、模型合同、验证计划和人工确认。

### 可选：迁移 v2 control state 到隐藏目录

为保留旧脚本兼容性，`init` 目前仍从根目录建立这四个控制文件。已有 v2 项目可先
生成只读迁移计划，再显式执行移动：

```powershell
python scripts/harness.py migrate --project C:\work\math-q1 --layout hidden --json
python scripts/harness.py migrate --project C:\work\math-q1 --layout hidden --apply --json
```

它只移动并重写这四份 mutable control document 的内部路径；不会改写 receipts、冻结
结果、evidence 或作者文档。迁移完成后根目录不能残留同名控制文件，避免双真源；
`status`、`prepare`、`run`、`review` 与 `model --compile` 会自动解析 `.harness/state/`。

`init` 还把 AI 使用状态设为 `unknown`。它不会根据空数组猜测“未使用”。由人
明确确认未使用时运行：

```powershell
python scripts/harness.py ai confirm-none --project C:\work\math-q1 `
  --confirmed-by team-lead --reason "已核对团队工具记录"
```

使用过外部 AI 时，每次用 `harness ai record` 登记工具、模型、阶段、用途、交互
记录、采纳方式、人工修改和核验方式。Harness 自己通过 `--backend-cmd` 触发的
review 会自动登记为 `pending`，人审后运行 `harness ai verify --usage-id ...`。
`record` / `verify` / `confirm-none` 会同步刷新
`.harness/views/AI_USAGE_LEDGER.md`。
`prepare S1` 前状态必须从 `unknown` 解析为 `none` 或 `used`；未知状态或未完成人工
核验的自动记录会阻断正式 Gate。

### Human Working Surface：先写研究，再投影机器状态

`validate`、`review`、`freeze`、`doctor`、`setup`、`profile`、`migrate` 以及
`research/model/solve/paper` 等入口也继续保留。

作者和 Agent 日常只需要阅读根目录的 `00_PROJECT_BRIEF.md`、
`01_RESEARCH_NOTES.md`、`02_MODEL_DECISION.md`、`03_SOLUTION_REPORT.md`，
以及 `paper/` 与 `figures/`。它们不会被 `prepare` 覆盖。需要 JSON 消费者时，
将明确的 YAML source block 编译为 IR，例如：

```powershell
python scripts/harness.py research --project C:\work\math-q1 --json
python scripts/harness.py model --project C:\work\math-q1 --json
python scripts/harness.py model --project C:\work\math-q1 --compile --json
python scripts/harness.py solve --project C:\work\math-q1 --stage smoke `
  --covers-model M-Q1 --covers-question q1 --covers-contract-item EQ-Q1-OBJ `
  -- python model.py
python scripts/harness.py paper plan --project C:\work\math-q1 --json
python scripts/harness.py paper plan --project C:\work\math-q1 --compile --json
python scripts/harness.py paper section create results.q1 --role results --project C:\work\math-q1 --json
python scripts/harness.py paper write results.q1 --project C:\work\math-q1 --json
python scripts/harness.py figure FIG-01 --semantic-type workflow --prepare-pptx --project C:\work\math-q1 --json
python scripts/harness.py context --stage paper:results.q1 --project C:\work\math-q1 --json
```

`model --compile` creates validated JSON IR only; it does not pass M1. `solve`
without a command reports that no computation ran. Section commands scaffold
only the named section. The figure router selects a locally inspected PPTX
source slide for conceptual diagrams and can stage a non-overwriting editable
copy; use `--diagram-backend drawio` only for an explicit native-XML fallback.
Data figures remain deterministic Python, and illustrations use image generation.
每次成功路由还会返回与 `semantic_type` 对齐的 `figure_reference_cards`；卡片只指导
布局/编码机制，不能替代 Figure Contract 的当前题数据与证据。

`setup` 只生成 `.harness/views/SETUP_CARD.md`，用于核对 DSH 的 project、profile
和阶段能力；它不会执行命令、写 Gate 或新增人工审批点。`doctor --stage` 只把当前
阶段真正需要的缺失能力列为阻断，其他缺失工具保留为可见诊断。`status --json`
中的 `failures_summary` 是由 Gate、receipt、DAG 和 review 状态即时派生的修复清单，
不是新的事实源。

## Machine Views：给人核对的确定性投影

```powershell
python scripts/harness.py prepare M1 --project C:\work\math-q1 --json
python scripts/harness.py prepare W1 --project C:\work\math-q1 --json
python scripts/harness.py prepare W2 --project C:\work\math-q1 --json
python scripts/harness.py prepare S1 --project C:\work\math-q1 --json
```

这些命令在 `.harness/views/` 中生成或刷新 `M1_STATE.md`、`W1_STATE.md`、
`W2_STATE.md`、`PROJECT_BRIEF.md`、`APPENDIX_PLAN.md`、`AI_USAGE_LEDGER.md`
和 `SUBMISSION_STATE.md`。每份文档都列出源文件 SHA-256，并明确自己只是
projection；手改 Markdown 不会让 Gate 通过。`prepare S1` 只创建 mutable
`submission/staging/` 与 disclosure draft，不复制到 `submission/final/`、
不上传，也不声称 submission ready。

继续执行时，使用同一个 project root：

```powershell
# 真正运行并捕获 receipt；命令的 stdout/stderr/exit code 保留
python scripts/harness.py run --project C:\work\math-q1 --stage smoke `
  --covers-model M-Q1 --covers-question q1 --covers-contract-item EQ-Q1-OBJ `
  -- python model.py

# 无 backend 时只生成 bundle 与人工路由说明；报告写好后用 --recheck 导入
python scripts/harness.py review --project C:\work\math-q1 --json
python scripts/harness.py review --project C:\work\math-q1 --recheck --json

# 可选的局部编辑审阅：只产生现有 finding，不计入 W2 独立性或必需 perspective
python scripts/harness.py review --project C:\work\math-q1 `
  --human-prose --section results.q1 --json

# 实际 fresh reviewer：子进程从 bundle 目录启动，执行事实写入 receipt
python scripts/harness.py review --project C:\work\math-q1 --fresh `
  --backend-cmd "python C:\tools\reviewer.py" `
  --backend-kind ai --ai-tool-name Codex --ai-model gpt-5 --ai-provider OpenAI --json

# review evidence current 后，再跑完整 W2 Gate（复用既有 deterministic QA）
python scripts/harness.py validate --project C:\work\math-q1 --strict

# 在对应人审点刷新可读投影；prepare 不等于 Gate PASS
python scripts/harness.py prepare W1 --project C:\work\math-q1 --json
python scripts/harness.py prepare W2 --project C:\work\math-q1 --json
python scripts/harness.py prepare S1 --project C:\work\math-q1 --json

# 结果与提交冻结仍由既有 producer 负责
python scripts/harness.py freeze --project C:\work\math-q1 --kind results `
  --source results.json --output frozen_results.json --run-id <run-id> `
  --model-contract model_contract.json --code model.py --validation validation.json

python scripts/harness.py profile --project C:\work\math-q1 --json
python scripts/harness.py doctor --project C:\work\math-q1 --json

# 人工完成门户提交后，只读核验门户回执与 F1 文件/官方端点绑定；不会上传
python scripts/harness.py submit receipt --project C:\work\math-q1 `
  --receipt submission_receipt.json --json
```

对 Agent/CI 使用 `--json`；无 `--json` 时 review 会在 stderr 流式显示阶段
进度，其他命令给出人类摘要。命令返回码是事实状态：无 backend 的 review
会在等待人工报告时返回非零，这是 pending，不是已完成。`--fresh` 证明的是
bundle、工作目录、receipt 与报告的绑定；它不是 OS 级沙箱。submission 使用
者仍须把 backend 放在真正的新上下文/独立模型中运行。

`check/validate --profile` 是兼容性断言：它只能与 manifest 已绑定的 preset
一致，不能在检查时临时覆盖 Gate policy。正常情况下可省略该参数。

Reviewer 的证据范围与独立性是两条不同轴。报告可以主动缩小
`available_evidence_scope`，但不能超过实际绑定 artifact 所支持的范围；超出范围的
blocker/high/medium finding 必须标为 `requires_external_check`。当前 review bundle
最高只能确定到 `result_artifacts`；自由文本里的 `receipt`/`command` 和 reviewer
自身的执行收据都不能证明模型可复跑。

## 目录与三层模型

```text
project-root/
├── 00_PROJECT_BRIEF.md         # 人类/Agent 的项目工作源
├── 01_RESEARCH_NOTES.md        # 调研、候选与排除理由
├── 02_MODEL_DECISION.md        # 模型决策；可显式编译为 JSON IR
├── 03_SOLUTION_REPORT.md       # 真实运行后的求解和失败记录
├── competition_profile.json   # 独立比赛规则合同（seed/unresolved/verified）
├── run_manifest.json           # v2 control plane：preset、roots、policy、人审/安全
├── artifact_dag.json           # artifact_id、依赖、生命周期、现场 freshness
├── run_index.json              # 可重建 projection：receipt IDs 与 selection
├── .harness/
│   ├── contracts/               # 新编译合同的默认位置
│   ├── receipts/ evidence/ results/ reports/ indexes/ cache/
│   └── views/                   # prepare 产生的机器投影，不是作者文档
├── receipts/                   # 真实进程生成；不要手写
├── figures/                    # 每图先有 brief.md，再选择工具
└── paper/                      # 包含 00_PAPER_PLAN.md 与 section-local drafts
```

三层 ownership 固定如下：

| 层 | 真源 | 不能做什么 |
|---|---|---|
| execution fact | `command_receipt` | 不能用 manifest command/复制 exit code 代替 |
| projection | `run_index` | 不能复制 argv、变成执行真源或第二 digest registry |
| control decision | `run_manifest.control` | 不能写平铺 Gate PASS 或内嵌比赛 profile |

### 主链与 Gate

```text
S0 -> M1 -> P1 -> P2 -> W1 -> W2 -> S1 -> F1
```

每个 Gate 只推进一个决策。M1 是可编码且可证伪的模型/验证计划；P1 是
最小真实 smoke；P2 是 full + 独立重算 + freeze；W1 是 claim/evidence
计划；W2 是确定性、数学、写作、PDF/视觉检查加上真实执行的 review plane
（`harness review` 产出 `reports/review/` 下的 generated evidence；open
blocker/high/medium 阻断 W2，除非 medium 被有理由地接受；论文改动使旧
review stale）；S1 是当届规则和提交包；
F1 是不可覆盖交付绑定。详细最低 I/O 见
[Gate policy](../workflow/gate_policy.md) 与
[Review Execution Design](../../docs/REVIEW_EXECUTION_DESIGN.md)。

### 概念图与 Draw.io 检查

概念流程图/框架图默认使用仓库内已检查的 PPTX 参考页：
[`assets/pptx_workflow`](../../assets/pptx_workflow/README.md)。
`harness figure ... --prepare-pptx` 会选择参考页并只复制一次源 deck 到
项目的 `figures/<FIG-ID>/`，后续在 PPTX 内编辑并导出/人审；它不替代
Figure Contract、source evidence 或最终纸面尺寸检查。

五种 Draw.io archetype（`research_framework`、`computational_pipeline`、
`parallel_integration`、`method_architecture`、`iterative_optimization`）及其
[原生 XML 样例](../../assets/drawio/archetypes/README.md) 保留为明确选择的 fallback，
适用于需要 native topology/XML QA 的场景。数据图仍走确定性绘图，图数仍由
evidence coverage 决定。

选择 Draw.io 后可运行真实交付链黑盒检查：

```powershell
python scripts/qa/check_drawio_delivery.py --project-root C:\work\math-q1 `
  --source figures\FIG-01\FIG-01.drawio
```

它只验证 `.drawio -> PDF -> pdfinfo -> PNG render`。缺少 Draw.io 或 Poppler
时返回 `status: not_available`，不会冒充 PASS；即使通过，也不代表图的语义、
数据、版式或论文内最终尺寸正确。

## 三个 preset

| preset | 用途 | 哈希/检查姿态 |
|---|---|---|
| `sprint` | 快速探索与最小 smoke | 保留身份、安全、人审、独立验证和显式结果 freeze；避免全量哈希 |
| `research` | 默认正式研究链 | selected run、独立验证、完整 evidence chain、关键 I/O 选择性哈希 |
| `submission` | 当前比赛交付 | strict math/editorial、current template/bibliography、最终 source/PDF/package 不可变 |

override 只能是 allow-list capability adjustment，不能关闭 Contest Safety、
human checkpoint、independent validation、result freeze 或 submission
immutability，也不会形成第四种 preset。

## Profile 与比赛规则

`competition_profiles/*.yaml` 是维护者 seed，不是官方规则证据。`harness
init` 产生 standalone profile，明确为 `status: seed`；它没有 verified
official snapshot 时，S1/submission 必须阻塞。请附上真实官方快照、URL、
retrieval time、endpoint 和 page/AI/support/manual-check 语义，再走验证。

不要把上一届 profile、博客、聊天内容或本地保守策略冒充当届官方规则。
local policy 可以更严格，但必须和 official rule 分开记录。

## v1 migration

迁移是显式且非破坏性的：

```powershell
python scripts/harness.py migrate --project C:\work\legacy --json
```

默认输出 `C:\work\legacy\migration_v2\`，不覆盖源 manifest、旧
`frozen_results`、`submission_manifest` 或历史 receipts。读取报告中的
`migrated`、`inferred`、`unresolved`、`deprecated`、
`manual_review_required`；出现 unresolved/manual review 时不能宣传研究或
提交 ready。旧 command declaration 没有真实 receipt 时仍是 unresolved。

原始入口仍可用于 debug：

```powershell
python scripts/migrate_v1_to_v2.py --project C:\work\legacy --no-write --json
```

## Hash policy 与 generated evidence

只使用 SHA-256，并让每个 artifact 只有一个 digest owner：DAG/metadata、
command receipt、`frozen_results.results_sha256` 或最终 submission manifest。
Status/index 可以展示 projection，但不能成为第二真源。

哈希只证明字节身份，不证明 leakage、objective semantics、数学正确性、
统计单位、因果关系或图的结论。正确顺序是：

```text
semantic validation -> accept -> freeze -> hash binding
```

操作者不要编辑或伪造既有 generated evidence：receipt、index、DAG freshness、frozen
results、QA report、claim inventory、submission manifest 都必须重跑 producer。
改动 immutable artifact 时保留旧版本，生成新版本并让 downstream Gate
pending/fail。

## Migration / Benchmark 边界

回归测试只说明代码路径、契约和负向防护仍工作；它不是 capability benchmark，
也不是数学模型已在真实赛题上泛化。当前 capability benchmark 计划保留在
[CAPABILITY_BENCHMARK_PLAN](../../docs/CAPABILITY_BENCHMARK_PLAN.md)，没有四类真实赛题
在 A0/A1/A2 同预算独立运行与 artifact 证据时，必须写“未完成”，不能写
“已验证”。

往届论文已经预留隔离区：国赛放入 `references/precedents/cumcm/`，
美赛放入 `references/precedents/mcm-icm/`，并在各自 `index.json` 登记来源、
哈希、权利说明和处理状态。赛前只把可迁移的方法选择、验证结构、写作组织和
Figure Contract 抽成 `references/precedents/pattern-cards/`；比赛时 Writer
默认只加载机制卡，不长期挂载论文原文。往届论文不自动进入当前
evidence registry、claim inventory 或 capability benchmark。完整规则见
[`precedent_policy.md`](../research/precedent_policy.md)。

## Troubleshooting

| 现象 | 处理 |
|---|---|
| `status` 显示 M1 blocked | 先补真实 profile snapshot、model/evidence contract，再确认 M1 checkpoint；不要改 manifest.gates |
| profile 是 `seed`/`unresolved` | 它不是官方规则；绑定可核验快照后重新验证 |
| selected receipt 缺失或多个 | 按 control selection policy 重建 index；不要复制 `exit_code` |
| DAG stale/immutable drift | 检查实际文件与 producer receipt，生成新 version 并重跑下游 Gate |
| migrate 有 manual review | 阅读报告并由人解决 page limit、receipt、profile、artifact collision；不要手改报告为 pass |
| CLI 报缺依赖 | `python scripts/harness.py doctor --json`；安装 `requirements-dev.txt`，然后重跑原命令 |
| `validate` 失败 | 保存 checker 原始 stdout/stderr 和 exit code；先修 Gate 指向的 artifact，不要在论文中掩盖 |
| `AI usage` 是 `unknown` | 真实使用过则逐次 `harness ai record`；确认完全未使用则由人 `harness ai confirm-none` |
| reviewer AI 记录是 `pending` | 人工核对报告、证据和采纳修改后运行 `harness ai verify --usage-id ... --human-changes "..."`；即使未采纳也要明确记录，不要直接改 JSON |
| `prepare S1` 后 final 为空 | 正常；staging 可变，只有 F1 producer 才能写 immutable final |

## Debug appendix

正常入口不需要记住底层 14 个路径参数。只在定位问题时直接运行既有脚本：

```powershell
python scripts/doctor.py --offline --project-root C:\work\math-q1
python scripts/qa/check_gates.py --manifest run_manifest.json --project-root C:\work\math-q1 --gate M1 --strict
python scripts/qa/run_deterministic_qa.py --manifest run_manifest.json --project-root C:\work\math-q1 --output reports/deterministic_qa.json --force
python scripts/qa/check_artifact_dag.py --dag artifact_dag.json --project-root C:\work\math-q1 --strict
```

底层脚本是现有 checker/producer 的调试接口；CLI 不复制 Gate policy，也不
通过“看起来成功”覆盖它们的失败。更多合同、验证、写作、图、文献和提交
细节从 [reference router](../router.md) 按需读取。

## Development checks

```powershell
python -m unittest discover -s tests -q
python scripts/harness.py agents check
python evaluation/redteam.py
python -c "import json; from pathlib import Path; [json.loads(p.read_text(encoding='utf-8')) for p in Path('schemas').glob('*.schema.json')]"
ruff check <每个改动的 .py 文件>
```

仓库全量 Ruff 并非干净：有 19 条既有告警在收口提交范围之外，按约定不混进改动。
这些命令的结果必须如实报告；没有跑过的完整回归、真实 benchmark、PDF
视觉审查或比赛提交，不得写成已完成。
