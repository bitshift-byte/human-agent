"""Train bounded reminder selection on isolated variations, never on the task answers."""

from collections import defaultdict
import hashlib

LESSONS = {
    "mom": "先确认本期和上期的唯一键与单位。基期缺失或非正时停止计算环比。",
    "yoy": "同比要使用上年同月，缺少可比基期时保留未知。",
    "number": "逐项核对对象、时段和单位，遇到重复行不要猜值。",
    "citation": "按当前材料逐条核对引文行号，保留研究条件和反例。",
    "causality": "区分相关与因果，缺少可比对照时说明证据缺口。",
    "tests": "先复现失败，再验证同一断言、相关回归和独立反例。",
    "regression": "不得改变评分脚本。确认基线复现且目标用例、回归和独立反例全部执行。",
    "formula": "只读核对工作表、单元格及引用范围，外链或范围有歧义时列出差异。",
}


def failures(evidence):
    groups = defaultdict(set)
    for row in evidence:
        report = row["report"]
        if row["corrected"]:
            continue
        for c in report.get("first_checks") or report["checks"]:
            if c["key"] in LESSONS and c["status"] == "failed":
                groups[c["key"]].add(row["root"])
    return groups


def matches(policy, key, required, trusted, missing):
    return key in required and (policy < 1 or trusted) and (policy < 2 or not missing)


def exercise(key):
    # Only the check selector is trainable. Its labels are independent of user text.
    train = [
        ([key], True, False, True),
        ([key], False, False, False),
        ([key], True, True, False),
        ([], True, False, False),
    ]
    holdout = []
    legacy = []
    for companion in ("path", "scope", "structure", "version", "title", "date"):
        holdout.extend(
            [
                ([companion, key], True, False, True),
                (["review", key, companion], True, True, False),
                ([key, companion], False, False, False),
                ([companion, "review"], False, True, False),
                ([companion], True, False, False),
            ]
        )
        legacy.extend([([key, companion, "path"], True, False, True), ([companion], True, False, False)])

    def score(policy, rows):
        return sum(matches(policy, key, *row[:-1]) == row[-1] for row in rows)

    best = max(range(3), key=lambda n: score(n, train))
    return dict(
        policy=best,
        baseline=score(0, holdout),
        passed=score(best, holdout),
        total=len(holdout),
        retained=score(best, legacy),
        previous=score(0, legacy),
        retention_total=len(legacy),
    )


def reconcile(db):
    evidence = db.practice_evidence()
    groups = failures(evidence)
    items = db.decision_events("candidate")
    for item in items:
        if item["status"] == "disabled":
            continue
        grades = []
        for row in evidence:
            report = row["report"]
            if report.get("lesson") == item["id"]:
                grades.extend(
                    c["status"]
                    for c in report["checks"]
                    if c["key"] == item["key"] and c["status"] in ("passed", "failed")
                )
        if grades[:2] == ["failed", "failed"] or not set(item["support"]) <= groups[item["key"]]:
            item.update(status="disabled", reason="来源已变化或连续两次复验失败")
            db.put_decision("candidate", item["id"], item)
    return groups, items


def train(db, now):
    groups, items = reconcile(db)
    created = []
    for key, roots in sorted(groups.items(), key=lambda pair: (-len(pair[1]), pair[0])):
        if len(roots) < 3 or any(c["key"] == key and c["status"] != "disabled" for c in items):
            continue
        version = hashlib.sha256(repr((key, sorted(roots), LESSONS[key])).encode()).hexdigest()
        if any(c["id"] == version for c in items):
            continue
        scores = exercise(key)
        if (
            scores["passed"] != scores["total"]
            or scores["passed"] - scores["baseline"] < 3
            or scores["retained"] < scores["previous"]
        ):
            continue
        item = dict(
            id=version,
            key=key,
            support=sorted(roots),
            created=now,
            status="pending",
            hint=LESSONS[key],
            **scores,
        )
        created.append(item)
        db.put_decision("candidate", version, item)
        break  # At most one candidate per idle batch.
    return created
