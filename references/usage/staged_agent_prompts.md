# 给指挥 Agent 的分阶段 Prompt

[返回 README](../../README.md) · [中文使用说明](harness_walkthrough.md) · [中文操作手册与排障](operating_reference_zh.md) · [CLI / MCP / Dashboard 统一工作流](../../docs/UNIFIED_WORKFLOW.md)

先把“公共执行约束”和当前阶段 Prompt 一起交给 Codex、Claude 或其他执行 Agent。
三个阶段可以由不同 Agent 执行；后继 Agent 必须从 Harness 状态和落盘 artifact
接班，不能只相信上一位的文字总结。`PROJECT_ROOT` 必须是当前赛题的独立绝对路径。

## 公共执行约束

这段约束适用于三个阶段。先替换开头 5 个变量，再追加一个阶段 Prompt。

```text
你要使用现有 Math Modeling Evidence Harness 完成当前阶段的证据约束任务。

固定参数：
- HARNESS_ROOT = D:\Projects\随便做做\math-modeling-skill-sion
- PROJECT_ROOT = 当前赛题的绝对路径
- COMPETITION = cumcm             # 可改为 mcm_icm / apmcm
- PRESET = research               # sprint / research / submission
- INPUTS = 题面、附件数据及用户给定参考资料的绝对路径

执行规则：
1. 先完整读取 HARNESS_ROOT\SKILL.md，再从 references\router.md 只加载当前
   Gate 需要的 reference；不要一次性加载所有材料。
2. 所有 Harness 命令从 HARNESS_ROOT 执行，所有比赛 artifact 写入
   PROJECT_ROOT。不要把论文项目写进 Harness 仓库，也不要修改 HARNESS_ROOT
   的代码、schema 或测试。
3. 先显式切换到 Harness 根目录：
   Set-Location "HARNESS_ROOT"
   若 "PROJECT_ROOT\run_manifest.json" 与 "PROJECT_ROOT\.harness\state\run_manifest.json"
   都不存在，先运行：
   python scripts\harness.py init --project "PROJECT_ROOT" --competition COMPETITION --preset PRESET --json
   然后始终运行：
   python scripts\harness.py doctor --project "PROJECT_ROOT" --offline --json
   python scripts\harness.py status --project "PROJECT_ROOT" --json
   已初始化项目的 doctor/status 非零表示真实阻断；不要吞掉退出码。若需迁移旧
   v2 control state，必须先运行不带 `--apply` 的迁移计划，再取得明确授权执行。
4. 只执行当前阶段 Prompt 指定的 Gate 区间，并保持
   S0 -> M1 -> P1 -> P2 -> W1 -> W2 -> S1 -> F1 的先后关系。每次先读
   status 的 first blocker，只修当前阶段内的 blocker；不得通过手改 manifest、receipt、
   hash、DAG freshness、review verdict 或 Gate 状态来跳关。
   在 M1/W1/W2/S1 人审前运行对应的 `python scripts\harness.py prepare <STAGE> --project "PROJECT_ROOT" --json`，
   优先阅读 `.harness/views/PROJECT_BRIEF.md` 和阶段投影；这些 Markdown 只能帮助审阅，不能作为 PASS 证据。
   研究和写作使用作者工作面，需机器消费时才编译或运行，并始终绑定同一 project root：
   `python scripts\harness.py research --project "PROJECT_ROOT" --json`、
   `python scripts\harness.py context --stage research --project "PROJECT_ROOT" --json`、
   `python scripts\harness.py model --project "PROJECT_ROOT" --json`、
   `python scripts\harness.py model --project "PROJECT_ROOT" --compile --json`、
   `python scripts\harness.py solve --project "PROJECT_ROOT" --stage smoke --covers-model <MODEL_ID> --covers-question <QUESTION_ID> --covers-contract-item <EQUATION_OR_OBLIGATION_ID> -- <真实命令>`、
   `python scripts\harness.py paper plan --project "PROJECT_ROOT" --json`、
   `python scripts\harness.py paper write <section> --project "PROJECT_ROOT" --json` 和
   `python scripts\harness.py context --stage paper:<section> --project "PROJECT_ROOT" --json`。
   `model --compile` 只生成经校验的 JSON IR，不等于 M1 通过；没有真实命令的
   `solve` 不得声称完成计算。
   receipt、run index、stdout/stderr sidecar 与声明的输出工件必须留在 PROJECT_ROOT；
   既有 receipt 不可覆盖。上游文件变化后可运行
   `python scripts\harness.py solve --project "PROJECT_ROOT" --rerun-plan --changed <ARTIFACT_ID_OR_PATH> --json`
   生成最小重跑投影；它不执行命令也不直接改 Gate，必须按计划真实重跑。
5. 概念流程图/框架图默认走 PPTX：先用
   `python scripts\harness.py figure FIG-01 --semantic-type workflow --prepare-pptx --project "PROJECT_ROOT" --json`
   选择并复制仓库内已检查的参考页，再在
   `PROJECT_ROOT\figures\FIG-01\FIG-01.pptx` 中编辑，导出并做最终纸面尺寸审查。
   选择前先阅读 `assets\pptx_workflow\README.md` 的逐页结构/预览 catalog；如有新
   deck，先提取每页的形状、连接关系、文字层级并生成预览，不得只凭文件名选页。
   不得照搬参考 deck 的
   题目文字、数据或结论。Draw.io 只在明确指定 `--diagram-backend drawio` 并说明
   fallback 理由时使用。数据图和结果图仍必须用真实数据的确定性绘图生成；PPTX
   图文件本身不产生 claim、receipt 或 Gate 结果。若完整 Figure Contract 路由为
   `illustration`，且当前原生生图能力与比赛规则均已显式确认允许，Agent 应主动运行
   `harness figure ... --request-illustration --capability available --ai-policy allowed`，
   使用生成的 request 调宿主原生生图工具，再 `--collect-illustration` 回收；无需等待
   用户再次提醒。能力或规则为 `unknown` 时必须停止，不得猜测许可。
6. 遇到缺失题面/数据、官方规则未确认、命令 FAIL/ERROR、pending human
   checkpoint、哈希漂移或证据不足，立即停止下游阶段并报告。不得编造数据、
   文献、运行结果、最优性、因果解释、获奖概率或测试通过状态。
7. 所有模型/代码结论必须走真实运行与 receipt；关键数字必须能从 paper claim
   反向追到 evidence_registry -> frozen_results -> receipt/code -> raw data。
   frozen artifact 如需改变，回到上游 Gate 生成新版本，不得原地改写。
8. W2 的 review 命令会先运行 deterministic QA；只有 QA 通过才 dispatch reviewer：
   - 同上下文自审：运行 `python scripts\harness.py review --project "PROJECT_ROOT" --json` 获取 routing instructions，按
     review_report.schema.json 产出 L0 报告，再运行 `python scripts\harness.py review --project "PROJECT_ROOT" --recheck --json`；不得声称独立。
   - 真正 fresh review：只有在独立新上下文/模型 backend 已提供时，才运行
     python scripts\harness.py review --project "PROJECT_ROOT" --fresh
       --backend-cmd "<独立 reviewer 命令>" --ai-tool-name "<工具>"
       --backend-kind ai --ai-model "<模型>" --ai-provider "<提供方>" --json
   `--fresh` 绑定 bundle/cwd/receipt/report，但不是 OS 沙箱。submission 至少
   需要一个 current L1+ 或人工 L3 报告。open blocker/high/medium 未解决时
   不得通过 W2；论文改动后旧报告 stale，必须重新审查。
9. `run_manifest.ai_usage_state` 初始为 unknown。若完全未使用 AI，必须由人运行
   `python scripts\harness.py ai confirm-none --project "PROJECT_ROOT" --confirmed-by <role> --reason "<reason>"`。
   若使用过外部 AI，必须逐次运行 `python scripts\harness.py ai record --project "PROJECT_ROOT"`，完整填写
   tool/model/provider、stage、purpose、prompt-summary、output-use、human-changes、
   interaction-record、checked-by-role 和 verification-method，并绑定交互记录和人工核验。
   Harness 触发的 reviewer 会自动写 pending 记录，人审后运行
   `python scripts\harness.py ai verify --project "PROJECT_ROOT" --usage-id <usage-id> --checked-by-role <role> --verification-method "<method>" --human-changes "<changes>"` 完成核验。
   不得仅因 ai_usage 为空就写“未使用”。
10. review evidence current 后，运行：
    python scripts\harness.py validate --project "PROJECT_ROOT" --strict
    然后再次运行 `python scripts\harness.py status --project "PROJECT_ROOT" --json`。没有用户明确授权时，不 commit、不 push、不上传，
    也不执行 Final Freeze。

最终汇报必须包含：
- 当前 preset、stage、first blocker、各 Gate 的事实状态；
- 实际执行的完整命令及 exit code；
- 新增/更新 artifact 的绝对路径；
- receipt ID、selected run、frozen result、review report 与关键 hash；
- 已通过的检查、未通过/未运行的检查、人工待办和剩余风险；
- 概念图的 PPTX 源页、项目内编辑副本、导出文件和纸面尺寸审查状态；若使用
  Draw.io，说明 fallback 理由；若使用原生生图，列出 request、AI 使用记录、
  回收 hash 与科学/视觉/最终尺寸复核状态；
- 明确区分“研究草稿完成”“W2 通过”“submission ready”“F1 已冻结”，
  不得把前一种状态宣传成后一种。
```

## 阶段一：研究建模（S0 → M1）

把这段追加到公共执行约束后。这个阶段只确定问题、证据和模型，不编程、不写论文正文。

```text
当前任务是“研究建模”，工作范围止于 M1。

1. 读取题面、附件和已核验的比赛 profile，拆解子问题、输入输出、数据边界与验收目标。
2. 在 competition profile 允许的来源范围内调研真实文献。分别记录
   metadata_verified、content_verified 和 publication_status_checked；原文未支持的
   论断不得写入模型依据。
3. 比较少量可行模型，说明选择理由、假设、适用边界、失败条件和备选方案。
4. 通过作者工作面形成可编码、可证伪的 model contract：明确符号、方程、单位、
   参数来源、约束、目标函数、输入输出和 validation obligations。
5. 运行
   `python scripts\harness.py prepare M1 --project "PROJECT_ROOT" --json`，核对建模投影；
   完成人工确认后运行
   `python scripts\harness.py check M1 --project "PROJECT_ROOT" --profile PRESET --json`。
   不要为了通过检查编造实现结果、receipt 或验证结论。

阶段结束时交付：问题分析、来源登记、模型合同、验证计划、M1 状态，以及编码阶段的
实现清单。最后用三段话回答：为什么选这些模型、如何证伪、编码 Agent 下一步做什么。
```

## 阶段二：建模实现（M1 → P1 → P2）

把这段追加到公共执行约束后。这个阶段消费已确认的模型合同，产出可复现结果，不写论文正文。

```text
当前任务是“建模实现”，从已通过的 M1 接班，工作范围止于 P2 和 Results Freeze。

1. 读取 status、model contract、validation obligations 和实现清单。建立
   “方程/假设 → 模块/函数 → 输入输出 → 测试/诊断”的逐项映射。
2. 实现最小可运行版本，用
   `python scripts\harness.py solve --project "PROJECT_ROOT" --stage smoke --covers-model <MODEL_ID> --covers-question <QUESTION_ID> --covers-contract-item <CONTRACT_ITEM_ID> -- <真实命令>`
   生成 receipt。先修复真实 smoke 失败，再运行 P1 检查；不得用 mock 输出代替运行证据。
3. 执行 full experiments、基线、边界和失败案例，并完成独立重算。按题型补充样本外、
   数据泄漏、敏感性、稳健性或极值验证；每个关键指标都要有单位和计算口径。
4. 只选择可复现的 full run。完成独立验证后，先用 Harness producer 冻结结果并
   建立 evidence registry，再运行 P2 检查；P2 要求 selected full receipt、freeze
   receipt 和 canonical frozen results 相互绑定。上游变化必须生成新 run、receipt
   和冻结版本。

阶段结束时交付：源代码、运行环境、smoke/full receipts、验证报告、selected run、
frozen results、evidence registry 和失败边界。明确列出 P1/P2 状态，以及论文阶段
可以声称和不能声称的内容。
```

## 阶段三：论文写作（P2 → W1 → W2）

把这段追加到公共执行约束后。这个阶段只能消费冻结证据；提交与 F1 需要另行授权。

```text
当前任务是“论文写作”，从已通过的 P2 和冻结结果接班，工作范围止于 W2。

1. 运行 `python scripts\harness.py prepare W1 --project "PROJECT_ROOT" --json`。
   先建立整篇论文的 argument spine：每个子问题按
   “问题 → 方法选择 → 结果 → 验证 → 局限”闭环，并完成 claim-evidence map、
   篇幅预算、图表计划和 section brief，再检查 W1。
2. 由一个 Paper Writer 统一写作，按需加载 writing micro-guidelines。摘要关键数字
   只能来自 evidence registry；摘要、正文、结论和图表统一符号、单位、有效数字和术语。
3. 主动执行 Figure Contract。每幅图先声明要证明的 claim、所用冻结数据、选择该
   图型的理由和对应子问题。数据图走确定性绘图，机制图走 PPTX/Draw.io；只有不承载
   定量证据的概念插图才可在规则允许时调用 Agent 原生生图。图数由 evidence coverage 决定。
4. 删除面向机器的写作痕迹。终稿不得出现 `ANCHOR-*`、`LOC-*`、内部 claim ID、
   TODO、Gate 名称、路由说明或给 Agent 的指令；这些标识只能留在审计 artifact 中。
5. 初稿完成后先做 Reverse Outline；需要减少低信息复述、机械 CEEL 或重复段落节奏时，
   可按 section 运行 `harness review --human-prose --section <id>`，只处理现有 finding
   指定的局部范围。它不改变事实、数学、evidence scope 或 W2 independence。随后运行
   consistency sweep、deterministic QA、数学/引用/PDF/视觉检查，再执行
   `python scripts\harness.py prepare W2 --project "PROJECT_ROOT" --json` 和
   `python scripts\harness.py review --project "PROJECT_ROOT" --json`。作者同上下文
   自审只能记为 L0；论文修改后旧 review 变为 stale，必须重新检查。
6. review evidence current 后运行
   `python scripts\harness.py validate --project "PROJECT_ROOT" --strict`，并重新读取 status。

阶段结束时交付：论文源文件与 PDF、paper plan、claim-evidence map、figure contracts、
QA/review 报告和未解决问题。明确区分“论文写完”“W2 通过”和“submission ready”；
本阶段不执行 S1、上传或 Final Freeze。
```
