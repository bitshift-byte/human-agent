"""Checklists metadata for goal-step review endpoints."""

from __future__ import annotations

CHECKLISTS = {
    "文档引文": ("citation", "逐条标注本次来源与行号，回查对象、版本、限定条件和证据范围。"),
    "代码回归": ("regression", "固定当前项目的基线和授权路径，保留失败断言、回归和独立反例。"),
}


def checklist_for(spec: dict) -> str:
    if spec.get("profile"):
        return "文档引文"
    if spec.get("regression_required"):
        return "代码回归"
    return ""


class ReportMethods:
    """Thin read-only facade retained for `/api/skill-growth?view=methods`."""

    def __init__(self, history, project: str) -> None:
        self.history = history
        self.project = project

    def manage(self, session: str, data: dict) -> dict:
        action = data.get("action", "")
        if action:
            raise ValueError("旧模板字段映射已下线，请使用统一验收清单。")
        return {"items": [], "slots": {}, "checklists": list(CHECKLISTS)}

    def select(self, session: str, spec: dict) -> dict:
        return {}
