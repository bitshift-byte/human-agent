"""Controlled task categories shared by assignment history and trial proposals."""

from __future__ import annotations

from human_agent.contracts import ORGAN_TASK_CUES, organ_task_tags

_EXTRA = {
    "sheets": ("电子表格", "表格", "Excel", "CSV", ".xlsx", "spreadsheet"),
    "translation": ("翻译", "译文", "中译英", "英译中", "translate", "translation"),
    "report": ("周报", "月报", "季报", "工作汇报", "weekly report", "monthly report"),
    "presentation": ("幻灯片", "演示文稿", "PPT", "PowerPoint", ".pptx", "slides"),
    "analysis": ("数据分析", "统计分析", "数据清洗", "数据核对", "data analysis", "dataset"),
}
DOMAIN_CUES = {**ORGAN_TASK_CUES, **_EXTRA}
DOMAINS = {
    "frontend": ("前端", "按视口核对交互前后的页面状态，回归边界输入。"),
    "backend": ("后端", "逐项核对接口输入、返回值和失败分支。"),
    "python": ("Python", "核对解释器和依赖版本，先验证最小复现用例。"),
    "javascript": ("JavaScript", "核对依赖锁文件和运行环境，分别检查类型与运行结果。"),
    "tests": ("自动化测试", "先定位失败用例，区分环境问题与断言失败。"),
    "docs": ("文档", "按原始资料检查章节、引用来源和遗漏项。"),
    "coding": ("代码", "先锁定最小复现，再回归直接受影响的调用方。"),
    "sheets": ("表格", "先核对列名、单位和行数，再交叉核对分组合计与总计。"),
    "translation": ("翻译", "先核对术语，再比对原文中的数字、专名和遗漏段落。"),
    "report": ("工作汇报", "核对统计周期，分别列出已完成事项、风险和下一步。"),
    "presentation": ("演示文稿", "按页核对标题、关键数字、来源和图文对应关系。"),
    "analysis": ("数据分析", "确认样本范围和缺失值处理方式，再验证统计口径。"),
}


def _matches_ascii_cue(text_lower: str, cue_lower: str) -> bool:
    start = 0
    clen = len(cue_lower)
    tlen = len(text_lower)
    dot_prefix = cue_lower.startswith(".")
    while True:
        idx = text_lower.find(cue_lower, start)
        if idx == -1:
            return False
        before_ok = dot_prefix or idx == 0 or not ("a" <= text_lower[idx - 1] <= "z")
        end = idx + clen
        after_ok = end == tlen or not ("a" <= text_lower[end] <= "z")
        if before_ok and after_ok:
            return True
        start = idx + 1


def assignment_domain(text: str) -> str:
    tags = organ_task_tags(text)
    if tags:
        return tags[0]
    text_lower = text.casefold()
    for key, cues in _EXTRA.items():
        if any(
            (_matches_ascii_cue(text_lower, cue.casefold()) if cue.isascii() else cue in text)
            for cue in cues
        ):
            return key
    return "general"
