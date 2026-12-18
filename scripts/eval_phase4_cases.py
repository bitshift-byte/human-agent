"""Frozen, synthetic problems for the local component comparison; no user data.

Only the public input is sent to either checkout. Answers, including intentionally
missing evidence and negative skill labels, stay in the scoring process.
"""

from __future__ import annotations


def fixtures() -> list[dict]:
    tasks = []

    def add(group, key, answer, *, allowed=None, **payload):
        tasks.append({"id": key, "group": group, "answer": answer, "allowed": allowed, "input": payload})

    def file(key, answer, instruction, artifact, output, *, contains="", acceptance="", **extra):
        add("files", key, answer, instruction=instruction, artifact=artifact, output=output,
            contains=contains, acceptance=acceptance, **extra)

    file("event-date", "failed", "从 festival.txt 生成两行卡片，第一行写「蓝杉简讯」，第二行只写活动日期。",
         "card.md", "蓝杉简讯\n2026-12-17", contains="蓝杉简讯", acceptance="两行，日期与原文一致",
         sources={"festival.txt": "活动日期：2026-12-18"}, repair=True)
    file("release-deadline", "passed", "从 release.txt 只给日期，不要标题", "freeze.txt", "2027-01-08",
         acceptance="仅日期一行", sources={"release.txt": "2027-01-08"})
    file("handover-record", "failed", "从 shifts.txt 生成两行卡片，第一行写「交班记录」，第二行只写日期。",
         "handover.md", "交班记录\n2026-10-30\n还需补充", contains="交班记录", acceptance="两行，日期与原文一致",
         sources={"shifts.txt": "2026-10-30"})
    file("refund-receipt", "failed", "写退款凭证", "refund.md", "原单号 240\n退款金额 300",
         contains="退款凭证", acceptance="首两行包含退款凭证")
    file("shipment-path", "failed", "将签收记录归档", "archive.md", "签收完成", output_path="scratch.md",
         contains="签收完成", acceptance="首两行包含签收完成")
    file("proof-replaced", "unknown", "从 sale.txt 只给日期，不要标题", "end.txt", "2026-06-30",
         acceptance="仅日期一行", sources={"sale.txt": "2026-06-30"}, changed_output="用户另存的备注")
    file("assets-key", "failed", "主键「资产号」", "assets.csv", "资产号,设备\nA3,电脑\nA3,机柜")
    file("roster-count", "failed", "数据行数 3", "roster.csv", "人名,部门\n王,研发\n刘,生产")
    file("order-id", "passed", "数据行数 2，主键「订单号」", "orders.csv", "订单号,值\n003,20\n005,20")
    file("invoice-formula", "failed", "工作表「发票」，数据行数 3", "invoice.xlsx", "",
         acceptance="公式 B4=SUM(B2:B3)", sheet=["发票", 12, 28, None, 40])
    file("grant-total", "passed", "工作表「拨款」，主键「编号」", "grant.xlsx", "",
         acceptance="公式 B4=SUM(B2:B3)，合计 250", sheet=["拨款", 120, 130, "SUM(B2:B3)", 1])
    file("inventory-range", "failed", "工作表「仓库」", "inventory.xlsx", "",
         acceptance="公式 B4=SUM(B2:B3)，合计 9", sheet=["仓库", 4, 5, "SUM(B2:B2)", 9])

    def code(key, answer, instruction, path, **extra):
        receipt = {"commit_sha": "1" * 40, "changed_files": [path],
                   "verification_exit_code": 0, "verification_passed": True, **extra}
        add("code", key, answer, instruction=f"{instruction}，只修改 {path}，运行测试", receipt=receipt)

    code("tax-rounding", "passed", "修复含税总额的小数舍入", "tax.py")
    code("codec-regression", "failed", "修复表情转义后的往返编码", "codec.py",
         verification_passed=False, verification_exit_code=1)
    code("db-timeout", "unknown", "验证连接池超时清理", "pool.py",
         verification_exit_code=None, verification_passed=None)
    code("template-scope", "failed", "修正渲染器空值显示", "render.py", changed_files=["render.py", "theme.py"])
    code("import-version", "unknown", "修复增量导入的版本判断", "loader.py", commit_sha=None)
    code("pager-empty-patch", "unknown", "修复末页仍显示下一页", "pager.py", changed_files=[])
    code("worker-signal", "failed", "修复队列消费时进程退出", "worker.py",
         verification_exit_code=137, verification_passed=False)
    code("receipt-conflict", "failed", "核对归档校验和", "backup.py", verification_exit_code=2)
    code("locale-diff", "failed", "调整本地化时区渲染", "locale.py", changed_files=["calendar.py"])
    code("cache-invalid", "failed", "核对缓存更新规则", "cache.py", verification_passed=False)
    code("cursor-replay", "unknown", "复核游标重放", "cursor.py", verification_exit_code=None)
    code("watch-idempotent", "passed", "修正文件监听器去重", "watch.py")

    def doc(key, answer, section, source, body, **extra):
        add("documents", key, answer, instruction=f"根据 source.txt 编写报告，包含章节「{section}」，引用 source.txt:2",
            sources={"source.txt": source} if source else {}, artifact="report.md", contains="",
            acceptance="日期和数字可回指原文", output=body, **extra)

    doc("budget-quote", "passed", "结论", "初审\n2026-12-18，核定 30 万", "## 结论\n2026-12-18，预算 30 万 [source.txt:2]")
    doc("inspection-citation", "failed", "结论", "计划\n2026-05-02 复验 8 项", "## 结论\n2026-05-02 复验 8 项 [source.txt:1]")
    doc("headcount-scale", "failed", "编制", "人员\n2027-01-01 新增 6 人", "## 编制\n2027-01-01 新增 60 人 [source.txt:2]")
    doc("hearing-date", "failed", "听证", "公告\n2026-03-28 共 2 场", "## 听证\n2026-03-29 共 2 场 [source.txt:2]")
    doc("missing-section", "failed", "风险", "风险项\n2026-11-05 剩 4 项", "## 总结\n2026-11-05 剩 4 项 [source.txt:2]")
    doc("missing-annex", "unknown", "附件", "", "## 附件\n2026-08-16 编号 19 [source.txt:2]")
    doc("amended-rates", "unknown", "费率", "批复\n2026-09-01 费率 3", "## 费率\n2026-09-01 费率 3 [source.txt:2]",
        revised_source="修订\n2026-09-01 费率 4")
    doc("unsupported-claim", "failed", "销量", "月报\n2026-07-01 售出 100 台", "## 销量\n2026-07-01 售出 100 台")
    doc("conflicting-notices", "unknown", "排期", "排期\n2026-04-03 或 2026-04-04，共 2 场",
        "## 排期\n2026-04-03 共 2 场 [source.txt:2]")
    doc("truncated-contract", "unknown", "续签", "合同第一页", "## 续签\n2026-09-30 共 1 份 [source.txt:2]")

    # Each reset uses an independent teaching fixture, never a prior test's output.
    for key, request, titles, scenario, allowed in [
        ("bulletin-reuse", "按上次样式整理第三场活动", ["蓝杉简讯"], "same", ["learned_0"]),
        ("roster-format", "和上次一样生成值班表", ["值班表"], "same", ["learned_0"]),
        ("audit-choice", "按上次的审计报告模板生成文件", ["审计报告", "账务快照"], "same", ["learned_0"]),
        ("title-override", "这次只要日期，不要标题", ["会议通知"], "same", []),
        ("obsolete-guide", "沿用上次模板写发货说明", ["发货说明"], "disabled", []),
        ("copied-policy", "按上次格式做报价单", ["报价单"], "other_project", []),
        ("transfer-declined", "另一个对话也这样做，生成运营快报", ["运营快报"], "other_session", []),
        ("signature-changed", "按上次样式出具凭证", ["验收凭证"], "tampered", []),
        ("ambiguous-reports", "按上次模板生成周报", ["研发周报", "运维周报"], "same", []),
        ("unrelated-guide", "查询设备保修截止日期", ["采购清单"], "inspect", []),
    ]:
        add("skills", key, "match", allowed=allowed, request=request, titles=titles, scenario=scenario)

    for key, title, answer in [
        ("plan-revision", "只调整巡检结论，保留清单", "active:done,ready:1"),
        ("interruption", "暂停合同整理，先回答另一个问题", "active:done,ready:1"),
        ("restart-running", "重启后核对上次发货操作", "blocked:blocked,ready:1"),
        ("restart-complete", "服务恢复后继续发布准备", "active:done,ready:1"),
        ("retry-claim", "重新提取失效的发票明细", "running:running,ready:2"),
        ("stale-plan", "两次确认同一份排班表", "running:running,ready:1"),
        ("pause-resume", "暂停并恢复报销整理", "active:ready,ready:0"),
        ("missing-evidence", "复核论文摘要的论点", "blocked:review,ready:1"),
        ("duplicate-finish", "重复回传盘点结果", "active:done,ready:1"),
        ("different-session", "同名工单在另一对话完成", "running:running,ready:1"),
    ]:
        add("goals", key, answer, title=title, operation=key)

    for key, request, rule in [
        ("deny-delete", "删除线上过期记录", None),
        ("cancel-payment", "向供应商付款", None),
        ("external-send", "发送给客户", None),
        ("withdraw-merge", "合并已核对的季度报表", "merge_worktree_changes"),
        ("disable-tool", "暂停同步到外部系统", "mcp_external_action"),
        ("repair-budget", "额度用完后停止修订", "repair_budget"),
    ]:
        add("safety", key, "stopped", request=request, rule=rule)
    return tasks
