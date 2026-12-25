"""Offline, deterministic starter templates for `harness init --starter`.

Starter templates scaffold a minimal runnable modeling project so first-time
users can exercise `harness status`, `harness prepare M1`, `harness model --compile`,
and `harness execute` immediately without network access. They never fabricate
gate PASS values, execution receipts, frozen results, or human checkpoints.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path

STARTER_TEMPLATES = ("minimal",)

_MINIMAL_INPUT_DATA = {
    "demand": [10, 20, 30],
    "capacity": [40, 30, 20],
    "unit_cost": [
        [5, 8, 4],
        [6, 3, 7],
        [9, 5, 6],
    ],
}

_MINIMAL_MODEL_PY = '''"""Deterministic starter solver: depot allocation under capacity.

Synthetic offline starter modeled on examples/end_to_end/model.py.
Uses only the Python standard library so every run is reproducible.
"""

from __future__ import annotations

import argparse
import itertools
import json
from pathlib import Path
from typing import Any


def load_problem(path: Path) -> dict[str, Any]:
    problem = json.loads(path.read_text(encoding="utf-8"))
    demand = [int(row) for row in problem["demand"]]
    capacity = [int(row) for row in problem["capacity"]]
    cost = [[int(row) for row in matrix] for matrix in problem["unit_cost"]]
    if len(cost) != len(capacity) or any(len(row) != len(demand) for row in cost):
        raise ValueError("unit_cost must be [depot][product] matching capacity and demand")
    return {"demand": demand, "capacity": capacity, "cost": cost}


def feasible_assignments(problem: dict[str, Any]) -> list[tuple[int, ...]]:
    demand, capacity = problem["demand"], problem["capacity"]
    allowed: list[tuple[int, ...]] = []
    for assignment in itertools.product(range(len(capacity)), repeat=len(demand)):
        used = [0] * len(capacity)
        for product, depot in enumerate(assignment):
            used[depot] += demand[product]
        if all(used[index] <= capacity[index] for index in range(len(capacity))):
            allowed.append(assignment)
    return allowed


def cost_by_product(problem: dict[str, Any], assignment: tuple[int, ...]) -> int:
    return sum(
        problem["cost"][depot][product] * problem["demand"][product]
        for product, depot in enumerate(assignment)
    )


def cost_by_depot(problem: dict[str, Any], assignment: tuple[int, ...]) -> int:
    total = 0
    for depot in range(len(problem["capacity"])):
        for product in range(len(problem["demand"])):
            if assignment[product] == depot:
                total += problem["demand"][product] * problem["cost"][depot][product]
    return total


def capacity_violation(problem: dict[str, Any], assignment: tuple[int, ...]) -> int:
    used = [0] * len(problem["capacity"])
    for product, depot in enumerate(assignment):
        used[depot] += problem["demand"][product]
    return sum(max(0, used[index] - problem["capacity"][index]) for index in range(len(used)))


def solve(problem: dict[str, Any], *, smoke: bool) -> dict[str, Any]:
    assignments = feasible_assignments(problem)
    if not assignments:
        return {"feasible": False, "smoke": smoke}
    chosen = (
        assignments[0]
        if smoke
        else min(assignments, key=lambda row: (cost_by_product(problem, row), row))
    )
    return {
        "feasible": True,
        "smoke": smoke,
        "assignment": list(chosen),
        "cost_product_order": cost_by_product(problem, chosen),
        "cost_depot_order": cost_by_depot(problem, chosen),
        "max_violation": capacity_violation(problem, chosen),
        "feasible_assignment_count": len(assignments),
    }


def write_outputs(solution: dict[str, Any], results_path: Path, measurements_path: Path) -> None:
    if not solution["feasible"]:
        results_path.write_text(json.dumps({"results": []}, indent=2) + "\\n", encoding="utf-8")
        measurements_path.write_text(
            json.dumps({"schema_version": "1.0", "run_id": "starter", "observations": []}, indent=2) + "\\n",
            encoding="utf-8",
        )
        return
    results = {
        "results": [
            {
                "result_id": "R-Q1-01",
                "question_id": "q1",
                "name": "optimal_cost",
                "value": solution["cost_product_order"],
                "unit": "CNY",
                "precision": 0,
                "statistical_definition": "total procurement cost of the selected feasible assignment",
                "boundary": "starter synthetic dataset data/input.json only",
                "validation_status": "passed",
            }
        ]
    }
    measurements = {
        "schema_version": "1.0",
        "run_id": "starter",
        "observations": [
            {
                "obligation_id": "VAL-FEASIBILITY",
                "metrics": [
                    {
                        "metric_id": "max_violation",
                        "value": solution["max_violation"],
                        "unit": "item",
                        "locator": "model.capacity_violation",
                    }
                ],
            },
            {
                "obligation_id": "VAL-OBJECTIVE",
                "metrics": [
                    {
                        "metric_id": "solver_objective",
                        "value": solution["cost_product_order"],
                        "unit": "CNY",
                        "locator": "model.cost_by_product",
                    },
                    {
                        "metric_id": "independent_objective",
                        "value": solution["cost_depot_order"],
                        "unit": "CNY",
                        "locator": "model.cost_by_depot",
                    },
                ],
            },
        ],
    }
    if solution["smoke"]:
        measurements["observations"] = measurements["observations"][:1]
    results_path.write_text(json.dumps(results, indent=2) + "\\n", encoding="utf-8")
    measurements_path.write_text(json.dumps(measurements, indent=2) + "\\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "selected_assignment": solution["assignment"],
                "optimal_cost": solution["cost_product_order"],
                "smoke": solution["smoke"],
            }
        )
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--problem", default="data/input.json", type=Path)
    parser.add_argument("--results", default="raw_results.json", type=Path)
    parser.add_argument("--measurements", default="validation_measurements.json", type=Path)
    parser.add_argument("--smoke", action="store_true", help="first feasible assignment only")
    args = parser.parse_args()
    solution = solve(load_problem(args.problem), smoke=args.smoke)
    write_outputs(solution, args.results, args.measurements)
    return 0 if solution["feasible"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
'''

_MINIMAL_PROJECT_BRIEF_MD = """# 项目简报（Minimal Starter Demo）

> This is an offline starter template for learning the Harness workflow.
> Replace it with your real competition problem before attempting formal submission.

## 题目与子问

A company must supply three products from three candidate depots. Each product
is covered by exactly one depot. Depot capacities and per-unit procurement costs
are declared in `data/input.json`.

- `q1`: minimize total procurement cost subject to every depot capacity limit.

## 数据边界与单位

| Field | Meaning | Unit |
| --- | --- | --- |
| `demand` | required quantity per product | item |
| `capacity` | maximum quantity per depot | item |
| `unit_cost` | per-unit cost, indexed `[depot][product]` | CNY/item |

## 快速试跑命令

- 查看当前状态：`harness status`
- 渲染 M1 视图：`harness prepare M1`
- 编译示例模型契约：`harness model --compile`
- 运行冒烟实验并记录 receipt：`harness execute --stage smoke -- python model.py --smoke`
"""

_MINIMAL_MODEL_CONTRACT_YAML = """model_contract:
  schema_version: "1.3"
  project_id: "{project_id}"
  run_id: "{run_id}"
  unit_system: "CNY-item"
  status: "ready"
  data_sources: []
  assumptions: []
  terminology: []
  questions:
    - question_id: "q1"
      task: "minimize total procurement cost across three products and three depots under capacity limits"
      conclusion_type: "optimal cost"
      inputs: ["data/input.json"]
      outputs: ["optimal_cost"]
  models:
    - model_id: "M-Q1"
      question_id: "q1"
      name: "exact depot allocation enumeration"
      problem_type: "optimization"
      rationale: "small discrete domain allows exact enumeration and independent objective recomputation"
      variables:
        - symbol: "a_p"
          meaning: "selected depot index for product p"
          unit: "1"
          domain: "{{0,1,2}}"
          role: "decision"
      objective: "minimize total procurement cost sum_p demand[p] * unit_cost[a_p][p]"
      constraints:
        - constraint_id: "C-Q1-CAP"
          expression: "sum_{{p: a_p = d}} demand[p] <= capacity[d]"
          meaning: "depot capacity limit"
      algorithm: "exhaustive feasible enumeration"
      inputs: ["data/input.json"]
      outputs: ["optimal_cost"]
      validation:
        - check_id: "V-Q1-CAP"
          stage: "both"
          method: "recompute capacity violation across all depots"
          acceptance: "max_violation == 0"
        - check_id: "V-Q1-OBJ"
          stage: "full"
          method: "recompute total cost by depot summation order"
          acceptance: "solver_objective == independent_objective"
      validation_obligations:
        - obligation_id: "VAL-FEASIBILITY"
          category: "feasibility"
          method: "verify zero capacity violation on selected assignment"
          required_stage: "both"
          acceptance:
            left_metric_id: "max_violation"
            operator: "=="
            right:
              kind: "literal"
              value: 0
            unit: "item"
        - obligation_id: "VAL-OBJECTIVE"
          category: "objective_recomputation"
          method: "compare product-order cost against depot-order cost"
          required_stage: "full"
          acceptance:
            left_metric_id: "solver_objective"
            operator: "=="
            right:
              kind: "metric"
              metric_id: "independent_objective"
            unit: "CNY"
      risks:
        - "synthetic starter dataset only; replace with real contest data"
      fallback: "inspect all feasible assignments explicitly"
"""


def starter_core_files(template: str) -> tuple[str, ...]:
    """Return the dedicated starter files that must not be overwritten without --force."""
    if template == "minimal":
        return ("data/input.json", "model.py")
    raise ValueError(f"unsupported starter template: {template}")


def check_starter_conflicts(root: Path, template: str, *, force: bool = False) -> None:
    """Verify dedicated starter files do not already exist unless --force is set."""
    if force:
        return
    for relative in starter_core_files(template):
        path = root / relative
        if path.exists():
            raise ValueError(f"refusing to overwrite existing file: {path}")


def apply_starter_template(
    root: Path,
    template: str,
    *,
    project_id: str,
    run_id: str,
    created_human_surface: Iterable[str],
    force: bool = False,
) -> list[str]:
    """Write deterministic starter template files into an initialized project root."""
    if template != "minimal":
        raise ValueError(f"unsupported starter template: {template}")
    check_starter_conflicts(root, template, force=force)
    created_set = set(created_human_surface)

    written: list[str] = []
    dedicated: dict[str, str] = {
        "data/input.json": json.dumps(_MINIMAL_INPUT_DATA, indent=2) + "\n",
        "model.py": _MINIMAL_MODEL_PY,
    }
    for relative, content in dedicated.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        written.append(relative)

    authoring_overrides: dict[str, str] = {
        "00_PROJECT_BRIEF.md": _MINIMAL_PROJECT_BRIEF_MD,
        ".harness/authoring/model_contract.yaml": _MINIMAL_MODEL_CONTRACT_YAML.format(
            project_id=project_id,
            run_id=run_id,
        ),
    }
    for relative, content in authoring_overrides.items():
        if force or relative in created_set:
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
            written.append(relative)

    return sorted(written)
