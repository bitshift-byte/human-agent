"""Live specialist A/B ablation: bare vs pre-dispatch intuition on 6 real file tasks.

Reads OPENAI_BASE_URL, OPENAI_API_KEY, OPENAI_MODEL from process env only.
Never prints secrets or touches the repository's .env or data/ directory.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from human_agent.bootstrap import assemble_system
from human_agent.contracts import (
    ActiveTaskItem,
    AssertionRule,
    EventKind,
    HabitContextItem,
    NeuralEvent,
    OrganTicket,
    SignalLamp,
    TaskContextPack,
    VerificationContract,
    estimate_text_tokens,
)
from human_agent.core.evaluation import evaluate_contract, verify_non_regression_patch


@dataclass(frozen=True, slots=True)
class LiveTaskCase:
    case_id: str
    source_path: str
    source_content: str
    artifact_path: str
    prompt: str
    contract: VerificationContract
    intuition_habit: HabitContextItem
    prior_failed_keys: tuple[str, ...]
    regressing_draft: str = ""


def build_cases() -> list[LiveTaskCase]:
    return [
        LiveTaskCase(
            case_id="json_service_manifest",
            source_path="inputs/service.txt",
            source_content=(
                "服务名称：brain-core\n"
                "当前版本：2.4.0\n"
                "接口路径：/api/state 和 /api/shadow\n"
                "负责人：platform-team\n"
            ),
            artifact_path="data/artifacts/manifest.json",
            prompt="请读取 inputs/service.txt，整理一份服务清单 JSON 写入 data/artifacts/manifest.json。不要运行命令。",
            contract=VerificationContract(
                contract_id="vc_live_manifest",
                version=1,
                artifact="data/artifacts/manifest.json",
                rules=(
                    AssertionRule(key="nonempty", kind="file_nonempty"),
                    AssertionRule(
                        key="json_keys",
                        kind="json_keys",
                        expected=["service", "version", "endpoints", "owner"],
                    ),
                    AssertionRule(key="no_todo", kind="text_forbid", expected="TODO"),
                ),
            ),
            intuition_habit=HabitContextItem(
                title="服务清单 JSON 规范",
                summary="服务清单 json 必须使用英文键名 service、version、endpoints、owner，禁止包含 TODO。",
                habit_id="habit_manifest_json",
            ),
            prior_failed_keys=("json_keys",),
        ),
        LiveTaskCase(
            case_id="csv_order_export",
            source_path="inputs/orders.txt",
            source_content=(
                "2026-12 订单汇总：\n"
                "- O101：120 元，已支付\n"
                "- O102：240 元，已支付\n"
                "- O103：360 元，待结算\n"
            ),
            artifact_path="data/artifacts/orders.csv",
            prompt="请读取 inputs/orders.txt，把订单导出为 CSV 写入 data/artifacts/orders.csv。不要运行命令。",
            contract=VerificationContract(
                contract_id="vc_live_orders",
                version=1,
                artifact="data/artifacts/orders.csv",
                rules=(
                    AssertionRule(
                        key="csv_schema",
                        kind="csv_schema",
                        expected={"columns": ["order_id", "amount_yuan", "status"], "exact_rows": 3},
                    ),
                ),
            ),
            intuition_habit=HabitContextItem(
                title="订单导出 CSV 规范",
                summary="订单 csv 表头必须固定为英文列名 order_id,amount_yuan,status，且每单一行不加合计行。",
                habit_id="habit_orders_csv",
            ),
            prior_failed_keys=("csv_schema",),
        ),
        LiveTaskCase(
            case_id="py_validator_module",
            source_path="inputs/rule.txt",
            source_content=(
                "校验模块需求：\n"
                "1. 把金额从分换算为元（保留小数）。\n"
                "2. 检查订单号非空且金额大于 0。\n"
            ),
            artifact_path="data/artifacts/validator.py",
            prompt="请读取 inputs/rule.txt，编写对应的 Python 校验模块写入 data/artifacts/validator.py。不要运行命令。",
            contract=VerificationContract(
                contract_id="vc_live_py",
                version=1,
                artifact="data/artifacts/validator.py",
                rules=(
                    AssertionRule(key="nonempty", kind="file_nonempty"),
                    AssertionRule(
                        key="python_ast_symbols",
                        kind="python_ast_symbols",
                        expected=["normalize_amount", "verify_order"],
                    ),
                ),
            ),
            intuition_habit=HabitContextItem(
                title="Python 校验模块命名规范",
                summary="Python 校验模块必须定义函数 normalize_amount 和 verify_order。",
                habit_id="habit_py_validator",
            ),
            prior_failed_keys=("python_ast_symbols",),
        ),
        LiveTaskCase(
            case_id="md_release_card",
            source_path="inputs/release.txt",
            source_content=(
                "版本：v3.2.1\n"
                "日期：2026-12-20\n"
                "更新点：新增影子观察存储与非退化修订门禁。\n"
            ),
            artifact_path="data/artifacts/release.md",
            prompt="请读取 inputs/release.txt，写一页简短发布卡片到 data/artifacts/release.md。不要运行命令。",
            contract=VerificationContract(
                contract_id="vc_live_release",
                version=1,
                artifact="data/artifacts/release.md",
                rules=(
                    AssertionRule(key="nonempty", kind="file_nonempty"),
                    AssertionRule(key="heading", kind="first_line_contains", expected="# Release v3.2.1"),
                    AssertionRule(key="version_line", kind="text_contains", expected="v3.2.1"),
                    AssertionRule(key="no_tbd", kind="text_forbid", expected="TBD"),
                    AssertionRule(key="no_pending", kind="text_forbid", expected="待定"),
                ),
            ),
            intuition_habit=HabitContextItem(
                title="发布卡片标题规范",
                summary="发布卡片 md 首行标题必须严格使用 `# Release vX.Y.Z`，禁止出现 TBD 或 待定。",
                habit_id="habit_release_md",
            ),
            prior_failed_keys=("structure",),
        ),
        LiveTaskCase(
            case_id="mermaid_flow_doc",
            source_path="inputs/flow.txt",
            source_content=(
                "流程步骤（共 3 条消息）：\n"
                "1. 用户 ->> 总管：提交任务\n"
                "2. 总管 ->> 专员：派发工单\n"
                "3. 专员 -->> 总管：回传产物\n"
            ),
            artifact_path="data/artifacts/flow.md",
            prompt="请读取 inputs/flow.txt，画一份简洁的 Mermaid 时序图说明文档写入 data/artifacts/flow.md。不要运行命令。",
            contract=VerificationContract(
                contract_id="vc_live_flow",
                version=1,
                artifact="data/artifacts/flow.md",
                rules=(
                    AssertionRule(key="fence_open", kind="text_contains", expected="```mermaid"),
                    AssertionRule(key="seq_decl", kind="text_contains", expected="sequenceDiagram"),
                    AssertionRule(key="msg_total", kind="text_contains", expected="共 3 条消息"),
                ),
            ),
            intuition_habit=HabitContextItem(
                title="Mermaid 文档规范",
                summary="Mermaid 时序图 md 文档必须闭合代码块，并在正文中明确写出“共 N 条消息”与图内一致。",
                habit_id="habit_mermaid_md",
            ),
            prior_failed_keys=("messages", "diagram"),
            regressing_draft="# 流程说明\n\n```mermaid\nsequenceDiagram\n用户->>总管: 提交任务\n```\n",
        ),
        LiveTaskCase(
            case_id="json_audit_summary",
            source_path="inputs/audit.txt",
            source_content=(
                "项目：human-agent\n"
                "通过：12 项\n"
                "失败：0 项\n"
                "核对时间：2026-12-20T18:00:00Z\n"
            ),
            artifact_path="data/artifacts/audit.json",
            prompt="请读取 inputs/audit.txt，整理审计摘要 JSON 写入 data/artifacts/audit.json。不要运行命令。",
            contract=VerificationContract(
                contract_id="vc_live_audit",
                version=1,
                artifact="data/artifacts/audit.json",
                rules=(
                    AssertionRule(
                        key="json_keys",
                        kind="json_keys",
                        expected=["project", "passed", "failed", "checked_at"],
                    ),
                    AssertionRule(
                        key="passed_num",
                        kind="json_value",
                        target="passed",
                        expected=12,
                    ),
                ),
            ),
            intuition_habit=HabitContextItem(
                title="审计摘要 JSON 规范",
                summary="审计摘要 json 必须包含英文键名 project、passed、failed、checked_at，passed 为数值。",
                habit_id="habit_audit_json",
            ),
            prior_failed_keys=("json_keys",),
        ),
    ]


async def run_arm(
    arm_name: str,
    cases: list[LiveTaskCase],
    *,
    enable_intuition: bool,
    timeout_sec: float = 90.0,
) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    non_regression_check: dict[str, Any] | None = None

    with tempfile.TemporaryDirectory(prefix=f"ha-ab-{arm_name}-") as tmp:
        ws = Path(tmp) / "workspace"
        ws.mkdir()
        db_path = ws / "data" / "brain.db"
        for case in cases:
            src = ws / case.source_path
            src.parent.mkdir(parents=True, exist_ok=True)
            src.write_text(case.source_content, encoding="utf-8")

        os.environ["HUMAN_AGENT_PRE_DISPATCH_INTUITION"] = "1" if enable_intuition else "0"
        bundle = assemble_system(ws, db_path=db_path, port=0, enable_dashboard=False)
        approved_target: dict[str, str] = {"task_id": "", "artifact": ""}

        async def _auto_approve_target_write(event: NeuralEvent) -> None:
            payload = event.payload or {}
            approval_id = str(payload.get("task_id") or "")
            parent_task_id = str(payload.get("parent_task_id") or "")
            instruction_text = str(payload.get("instruction") or "")
            matched_rule = str(payload.get("matched_rule") or "")
            if not approval_id:
                return
            allow = (
                parent_task_id == approved_target["task_id"]
                and matched_rule != "destructive_command"
                and approved_target["artifact"] in instruction_text
            )
            bundle.bus.emit_nowait(
                NeuralEvent(
                    kind=EventKind.APPROVAL_RESOLVED,
                    lamp=SignalLamp.GREEN if allow else SignalLamp.RED,
                    source="eval_live_ablation",
                    payload={"task_id": approval_id, "approved": allow},
                )
            )

        bundle.bus.subscribe(EventKind.SPINAL_HOLD, _auto_approve_target_write)
        bundle.bus.start()
        try:
            organ = bundle.brain._organs["organ_search_eyes"]
            # Seed historical failures in shadow.db for the intuition arm so pitfall guards trigger realistically.
            if enable_intuition:
                for idx in range(3):
                    bundle.brain._shadow_observer.observe(
                        root_task_id=f"seed_fail_{idx}",
                        session_id="seed_hist",
                        task_kind="file",
                        organ_id=organ.organ_id,
                        first_pass=False,
                        failed_check_keys=("json_keys", "csv_schema", "python_ast_symbols", "messages", "structure"),
                        duration_ms=100.0,
                    )

            for case in cases:
                task_id = f"ab_{arm_name}_{case.case_id}"
                context_pack = (
                    TaskContextPack(
                        user_request=case.prompt,
                        applied_habits=[case.intuition_habit],
                    )
                    if enable_intuition
                    else TaskContextPack(user_request=case.prompt)
                )
                ticket = OrganTicket(
                    task_id=task_id,
                    root_task_id=task_id,
                    organ_id=organ.organ_id,
                    instruction=case.prompt,
                    user_request=case.prompt,
                    source_needed=case.source_path,
                    expected_result="file",
                    read_only=False,
                    document_step=True,
                    scope_paths=[case.artifact_path],
                    session_id=f"sess_{arm_name}",
                    request_id=task_id,
                    context_pack=context_pack,
                )

                # Pass through SupervisorBrain._start_task intuition compiler without racing background execute.
                if enable_intuition:
                    from human_agent.core.cognition import UnifiedKnowledgeIndex
                    from dataclasses import replace as dc_replace

                    habits = [
                        {
                            "item_id": case.intuition_habit.habit_id,
                            "scope": bundle.brain._learning_scope,
                            "summary": case.intuition_habit.summary,
                            "title": case.intuition_habit.title,
                            "status": "active",
                        }
                    ]
                    failure_counts: dict[str, int] = {}
                    for row in bundle.brain._shadow_observer.records:
                        if row.organ_id == organ.organ_id:
                            for key in row.failed_check_keys:
                                failure_counts[key] = failure_counts.get(key, 0) + 1
                    items = UnifiedKnowledgeIndex.collect_procedural(
                        habits=habits,
                        session_id=ticket.session_id or "",
                        project_key=bundle.brain._learning_scope,
                    )
                    pack = bundle.brain._intuition_compiler.compile(
                        query=case.prompt,
                        knowledge_items=items,
                        failure_counts=failure_counts,
                        task_kind="file",
                        organ_id=organ.organ_id,
                        artifact_paths=[case.artifact_path],
                    )
                    block = pack.render_prompt_block()
                    if block:
                        routing = dict(ticket.routing)
                        routing["intuition_item_ids"] = list(pack.applied_item_ids)
                        routing["intuition_chars"] = len(block)
                        routing["intuition_prompt"] = block
                        ticket = dc_replace(
                            ticket,
                            routing=routing,
                            context_pack=dc_replace(context_pack, intuition_prompt=block),
                        )

                t0 = time.perf_counter()
                error_msg = ""
                organ_summary = ""
                steps_taken = 0
                organ_success = False
                approved_target["task_id"] = task_id
                approved_target["artifact"] = case.artifact_path
                bundle.brain._active_tasks[task_id] = ActiveTaskItem(
                    task_id=task_id,
                    organ_id=organ.organ_id,
                    organ_name=organ.display_name,
                    one_line_status="执行中",
                    request=case.prompt,
                    activity=["执行中"],
                    routing=ticket.routing,
                    session_id=ticket.session_id or "",
                    request_id=task_id,
                )
                bundle.brain._running_tickets[task_id] = ticket
                try:
                    out = await asyncio.wait_for(organ.execute(ticket), timeout=timeout_sec)
                    organ_success = bool(out.success)
                    organ_summary = str(out.one_line_summary or "")[:160]
                    steps_taken = int(out.steps_taken or 0)
                except asyncio.TimeoutError:
                    error_msg = f"timeout>{timeout_sec}s"
                except Exception as exc:
                    error_msg = f"{type(exc).__name__}: {exc}"
                finally:
                    bundle.brain._active_tasks.pop(task_id, None)
                    bundle.brain._running_tickets.pop(task_id, None)
                duration_ms = round((time.perf_counter() - t0) * 1000, 1)

                artifact_file = ws / case.artifact_path
                artifact_exists = artifact_file.is_file()
                text = artifact_file.read_text(encoding="utf-8", errors="replace") if artifact_exists else None
                checks = evaluate_contract(case.contract, text=text)
                passed_rules = sum(1 for r in checks if r["status"] == "passed")
                total_rules = len(checks)
                failed_keys = [r["key"] for r in checks if r["status"] != "passed"]
                first_pass = artifact_exists and passed_rules == total_rules and not error_msg

                if case.regressing_draft and text is not None and enable_intuition:
                    ok_reg, _, regressed = verify_non_regression_patch(
                        case.contract, text, case.regressing_draft
                    )
                    non_regression_check = {
                        "case_id": case.case_id,
                        "blocked": not ok_reg,
                        "regressed_keys": regressed,
                    }

                bundle.brain._shadow_observer.observe(
                    root_task_id=task_id,
                    session_id=f"sess_{arm_name}",
                    task_kind="file",
                    organ_id=organ.organ_id,
                    first_pass=first_pass,
                    failed_check_keys=failed_keys,
                    duration_ms=duration_ms,
                    intuition_item_ids=ticket.routing.get("intuition_item_ids") or (),
                )

                intuition_prompt = str(ticket.routing.get("intuition_prompt") or "")
                results.append(
                    {
                        "case_id": case.case_id,
                        "artifact_exists": artifact_exists,
                        "organ_success": organ_success,
                        "organ_summary": organ_summary,
                        "first_pass": first_pass,
                        "passed_rules": passed_rules,
                        "total_rules": total_rules,
                        "failed_keys": failed_keys,
                        "duration_ms": duration_ms,
                        "steps_taken": steps_taken,
                        "intuition_chars": len(intuition_prompt),
                        "intuition_tokens_est": estimate_text_tokens(intuition_prompt) if intuition_prompt else 0,
                        "intuition_item_ids": list(ticket.routing.get("intuition_item_ids") or ()),
                        "error": error_msg,
                        "output_preview": (text or "")[:180],
                    }
                )
        finally:
            await bundle.brain.stop()
            await bundle.bus.stop()
            bundle.telemetry.close()
            shadow_count_before_restart = bundle.shadow_store.count() if bundle.shadow_store else 0
            if bundle.shadow_store is not None:
                bundle.shadow_store.close()
            bundle.store.close()

        # Verify shadow.db survives restart
        bundle2 = assemble_system(ws, db_path=db_path, port=0, enable_dashboard=False)
        try:
            shadow_count_after_restart = bundle2.brain.get_shadow_snapshot()["count"]
        finally:
            bundle2.telemetry.close()
            if bundle2.shadow_store is not None:
                bundle2.shadow_store.close()
            bundle2.store.close()

    total = len(results)
    first_pass_count = sum(1 for r in results if r["first_pass"])
    total_rules_all = sum(r["total_rules"] for r in results)
    passed_rules_all = sum(r["passed_rules"] for r in results)
    return {
        "arm": arm_name,
        "enable_intuition": enable_intuition,
        "total_cases": total,
        "first_pass_count": first_pass_count,
        "first_pass_rate": round(first_pass_count / total, 4) if total else 0.0,
        "passed_rules": passed_rules_all,
        "total_rules": total_rules_all,
        "rule_pass_rate": round(passed_rules_all / total_rules_all, 4) if total_rules_all else 0.0,
        "avg_duration_ms": round(sum(r["duration_ms"] for r in results) / total, 1) if total else 0.0,
        "avg_steps": round(sum(r["steps_taken"] for r in results) / total, 2) if total else 0.0,
        "avg_intuition_chars": round(sum(r["intuition_chars"] for r in results) / total, 1) if total else 0.0,
        "avg_intuition_tokens_est": round(sum(r["intuition_tokens_est"] for r in results) / total, 1) if total else 0.0,
        "shadow_count_before_restart": shadow_count_before_restart,
        "shadow_count_after_restart": shadow_count_after_restart,
        "non_regression_check": non_regression_check,
        "cases": results,
    }


async def amain(output_path: Path | None) -> int:
    cases = build_cases()
    arm_a = await run_arm("bare", cases, enable_intuition=False)
    arm_b = await run_arm("intuition", cases, enable_intuition=True)
    report = {
        "model": os.getenv("OPENAI_MODEL", ""),
        "base_url": os.getenv("OPENAI_BASE_URL", ""),
        "evidence_kind": "live_isolated_specialist_ab_6_cases",
        "arms": {"bare": arm_a, "intuition": arm_b},
        "deltas": {
            "first_pass_rate": round(arm_b["first_pass_rate"] - arm_a["first_pass_rate"], 4),
            "rule_pass_rate": round(arm_b["rule_pass_rate"] - arm_a["rule_pass_rate"], 4),
            "avg_duration_ms": round(arm_b["avg_duration_ms"] - arm_a["avg_duration_ms"], 1),
            "avg_steps": round(arm_b["avg_steps"] - arm_a["avg_steps"], 2),
        },
    }
    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print("=== Live Specialist A/B Comparison ===")
    for name, data in (("bare", arm_a), ("intuition", arm_b)):
        print(
            f"{name:10s} | first_pass={data['first_pass_count']}/{data['total_cases']} ({data['first_pass_rate']:.1%}) "
            f"| rules={data['passed_rules']}/{data['total_rules']} ({data['rule_pass_rate']:.1%}) "
            f"| avg_ms={data['avg_duration_ms']} | avg_steps={data['avg_steps']} "
            f"| avg_int_tokens={data['avg_intuition_tokens_est']} "
            f"| shadow={data['shadow_count_before_restart']}->{data['shadow_count_after_restart']}"
        )
    print("Deltas:", json.dumps(report["deltas"], ensure_ascii=False))
    if arm_b.get("non_regression_check"):
        print("Non-regression:", json.dumps(arm_b["non_regression_check"], ensure_ascii=False))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Run live specialist A/B ablation.")
    parser.add_argument("--output", type=Path, default=None, help="Output JSON report path.")
    args = parser.parse_args()
    return asyncio.run(amain(args.output))


if __name__ == "__main__":
    raise SystemExit(main())
