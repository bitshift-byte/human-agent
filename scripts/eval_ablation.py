"""Run the three-arm synthetic ablation comparing bare_baseline, post_hoc_only, and intuition_full."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from human_agent.contracts import (
    AssertionRule,
    ProceduralKnowledgeItem,
    TargetedReplacement,
    VerificationContract,
)
from human_agent.core.evaluation import AblationTaskCase, run_intuition_ablation


def default_cases() -> list[AblationTaskCase]:
    return [
        AblationTaskCase(
            case_id="json_api_manifest",
            task_kind="file",
            query="生成接口清单 json 配置文件",
            contract=VerificationContract(
                contract_id="c_json_manifest",
                version=1,
                artifact="manifest.json",
                rules=(
                    AssertionRule(key="json_keys", kind="json_keys", expected=["service", "version", "endpoints"]),
                    AssertionRule(key="no_todo", kind="regex_forbid", pattern=r"\bTODO\b"),
                ),
            ),
            bare_first_draft='{"service": "brain", "version": "1.0"}',
            intuition_first_draft='{"service": "brain", "version": "1.0", "endpoints": ["/api/state"]}',
            repair_replacements=(
                TargetedReplacement(
                    old='"version": "1.0"}',
                    new='"version": "1.0", "endpoints": ["/api/state"]}',
                ),
            ),
            knowledge_items=(
                ProceduralKnowledgeItem(
                    item_id="skill_json_manifest",
                    source_kind="skill",
                    scope="default",
                    trigger_tags=("json", "接口清单", "配置文件"),
                    guidance="输出 JSON 清单必须包含 service、version、endpoints 三个顶层键，禁止保留 TODO。",
                    confidence=0.9,
                    verified_count=3,
                    status="active",
                ),
            ),
            regressing_draft='{"service": "brain", "version": "1.0", "endpoints": [], "note": "TODO"}',
        ),
        AblationTaskCase(
            case_id="csv_order_summary",
            task_kind="file",
            query="整理订单汇总 csv 表格",
            contract=VerificationContract(
                contract_id="c_csv_orders",
                version=1,
                artifact="orders.csv",
                rules=(
                    AssertionRule(
                        key="csv_schema",
                        kind="csv_schema",
                        expected={"columns": ["order_id", "amount_yuan"], "exact_rows": 2},
                    ),
                ),
            ),
            bare_first_draft="id,amount\nO1,120\nO2,240\n",
            intuition_first_draft="order_id,amount_yuan\nO1,120\nO2,240\n",
            repair_replacements=(
                TargetedReplacement(old="id,amount\n", new="order_id,amount_yuan\n"),
            ),
            failure_counts={"csv_schema": 3},
        ),
        AblationTaskCase(
            case_id="python_helper_module",
            task_kind="code",
            query="编写校验辅助 python 模块",
            contract=VerificationContract(
                contract_id="c_py_helper",
                version=1,
                artifact="helper.py",
                rules=(
                    AssertionRule(
                        key="ast_symbols",
                        kind="python_ast_symbols",
                        expected=["normalize_row", "check_total"],
                    ),
                ),
            ),
            bare_first_draft="def normalize_row(row):\n    return row\n",
            intuition_first_draft=(
                "def normalize_row(row):\n    return row\n\n"
                "def check_total(rows):\n    return sum(rows)\n"
            ),
            repair_replacements=(
                TargetedReplacement(
                    old="return row\n",
                    new="return row\n\ndef check_total(rows):\n    return sum(rows)\n",
                ),
            ),
            knowledge_items=(
                ProceduralKnowledgeItem(
                    item_id="habit_py_symbols",
                    source_kind="habit",
                    scope="default",
                    trigger_tags=("python", "模块", "校验"),
                    guidance="提交 python 校验模块前核对 normalize_row 和 check_total 均已定义。",
                    confidence=0.85,
                    verified_count=2,
                    status="active",
                ),
            ),
            regressing_draft="def check_total(rows):\n    return sum(rows)\n",
        ),
        AblationTaskCase(
            case_id="release_note_numeric",
            task_kind="file",
            query="撰写发布说明包含 20 条消息图示",
            contract=VerificationContract(
                contract_id="c_release_note",
                version=1,
                artifact="flow.md",
                rules=(
                    AssertionRule(key="title_20", kind="regex_match", pattern=r"^# .*20 条消息"),
                    AssertionRule(key="body_20", kind="regex_match", pattern=r"共 20 条消息"),
                    AssertionRule(key="no_18", kind="regex_forbid", pattern=r"18 条消息"),
                ),
            ),
            bare_first_draft="# 流程图（18 条消息）\n\n流程共 18 条消息。\n",
            intuition_first_draft="# 流程图（20 条消息）\n\n流程共 20 条消息。\n",
            repair_replacements=(
                TargetedReplacement(old="# 流程图（18 条消息）", new="# 流程图（20 条消息）"),
                TargetedReplacement(old="共 18 条消息", new="共 20 条消息"),
            ),
            failure_counts={"messages": 2},
            regressing_draft="# 流程图（20 条消息）\n\n流程已完成。\n",
        ),
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description="Run 3-arm synthetic brain ablation.")
    parser.add_argument("--output", type=Path, default=None, help="Optional JSON output path.")
    args = parser.parse_args()

    result = run_intuition_ablation(default_cases()).to_dict()
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== Synthetic 3-Arm Ablation (NOT 30-day production evidence) ===")
    for arm_name, row in result["arms"].items():
        print(
            f"{arm_name:16s} | first_pass={row['first_pass_count']}/{row['total_cases']} "
            f"({row['first_pass_rate']:.2%}) | final_pass={row['final_pass_count']}/{row['total_cases']} "
            f"({row['final_pass_rate']:.2%}) | repairs={row['repair_triggered_count']} "
            f"| reg_blocked={row['regression_blocked_count']} | avg_tokens={row['avg_prompt_tokens']}"
        )
    print("Deltas:", json.dumps(result["deltas"], ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
