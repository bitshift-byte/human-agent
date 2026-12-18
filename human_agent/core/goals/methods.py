"""Transfer only the sequence of checks. Inputs always belong to the destination."""

from hashlib import sha256
import json

from human_agent.core.acceptance import compile_requirements, evaluate

SLOTS = {
    "销售额": {"entity": ["地区", "区域"], "amount": ["销售额", "金额"]},
    "结存量": {"entity": ["仓库"], "amount": ["结存量", "库存量"]},
}
for options in SLOTS.values():
    options.update(period=["月份", "期间", "月度"], unit=["单位", "计量单位"])


CHECKLISTS = {
    "文档引文": ("citation", "逐条标注本次来源与行号，回查对象、版本、限定条件和证据范围。"),
    "代码回归": ("regression", "固定当前项目的基线和授权路径，保留失败断言、回归和独立反例。"),
}


def checklist_for(spec):
    if spec.get("enhanced"):
        if spec.get("profile"):
            return "文档引文"
        if spec.get("regression_required"):
            return "代码回归"
    return ""


def _eligible(kind,spec):
    if CHECKLISTS[kind][0] not in spec["required"] or "review" in spec["required"]:
        return False
    if kind=="文档引文":
        return bool(spec.get("sources")) and all(s.get("digest") for s in spec["sources"])
    return bool(spec.get("scope")) and spec.get("regression_required") is True


def _verify_mapping(metric, columns):
    if metric in CHECKLISTS:
        if columns != {}:
            raise ValueError("检查顺序不携带脚本或路径。")
        for valid in (True,False):
            target = dict(required=[CHECKLISTS[metric][0]],scope=["sample.py"] if valid else [],
                          regression_required=True,sources=[dict(digest="v")] if valid else [])
            if _eligible(metric,target)!=valid or _eligible(metric,{**target,"required":[]}):
                raise ValueError("检查顺序复验失败。")
        return
    if (
        not isinstance(columns, dict)
        or columns.keys() != SLOTS[metric].keys()
        or any(columns[k] not in options for k, options in SLOTS[metric].items())
    ):
        raise ValueError("请明确对象、月份、数值和单位的列名。")
    entity, unit = ("华东", "元") if metric == "销售额" else ("东仓", "件")
    prompt = f"从 input.csv 提取{SLOTS[metric]['entity'][0]}「{entity}」本月{metric}和环比"
    spec = compile_requirements(prompt, "output.csv", "", "")
    spec["columns"] = columns
    header = ",".join(columns[k] for k in ("entity", "period", "amount", "unit"))
    current = f"{entity},本月,360,{unit}\n"
    baseline = f"{entity},上月,300,{unit}\n"
    target = header + ",环比(%)\n" + current.strip() + ",20.0\n"
    for rows, valid in (
        (current + baseline, True),
        (current, False),
        (current + baseline * 2, False),
        (current + baseline.replace(unit, "吨"), False),
    ):
        checks = evaluate(spec, path=(True, ""), text=target, sources={"input.csv": header + "\n" + rows})
        if all(c["status"] == "passed" for c in checks) != valid:
            raise ValueError("目标映射复验失败，请核对列名或单位。")


def digest(origin, metric, columns):
    return sha256(json.dumps(["monthly-mom-v1", origin, metric, columns], sort_keys=True).encode()).hexdigest()


class ReportMethods:
    def __init__(self, history, project):
        self.history, self.project = history, project

    def manage(self, session, data):
        action = data.get("action", "")
        if not isinstance(action, str):
            raise ValueError("请指定操作。")
        fields = {k: data.get(k, "") for k in ("id", "version", "code", "generation", "metric", "operation")}
        if not all(isinstance(v, str) and len(v) <= 100 for v in fields.values()):
            raise ValueError("方法标识无效。")
        metric = fields["metric"]
        if action in ("method_source", "method_redeem", "method_map"):
            if metric not in SLOTS and metric not in CHECKLISTS:
                raise ValueError("请选择可验证的检查方法。")
            columns = {} if action == "method_source" else data.get("columns")
            if action != "method_source":
                _verify_mapping(metric, columns)
            fields["columns"] = columns
        result = self.history.method_request(self.project, session, action, fields, digest)
        return dict(**result, slots=SLOTS, checklists=list(CHECKLISTS))

    def select(self, session, spec):
        items = self.manage(session, {})["items"]
        checklist = checklist_for(spec)
        selected = [m for m in items if m["origin"] and m["metric"] == (checklist or spec.get("metric")) and m["state"] == "approved"]
        if not selected:
            return {}
        info = dict(candidates=[m["id"] for m in selected], loaded=False)
        if checklist:
            if len(selected)!=1 or not _eligible(checklist,spec):
                return info
            method=selected[0]
            _verify_mapping(checklist,method["columns"])
            return dict(**info,selected=method["id"],version=method["version"],checklist=checklist)
        if (
            len(selected) != 1
            or "mom" not in spec["required"]
            or "review" in spec["required"]
            or not spec["artifact"].endswith(".csv")
            or not spec["sources"]
            or not all(s["path"].endswith(".csv") for s in spec["sources"])
        ):
            return info
        method = selected[0]
        _verify_mapping(method["metric"], method["columns"])
        return dict(**info, selected=method["id"], version=method["version"], columns=method["columns"])
