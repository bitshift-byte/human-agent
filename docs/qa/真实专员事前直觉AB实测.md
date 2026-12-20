# 真实专员事前直觉 A/B 对照实测

> **日期**：2026-12-20  
> **运行环境**：macOS 本地隔离临时工作区（`/tmp/ha-ab-*`），不修改正式工作区 `data/` 与 `.env`。  
> **模型网关**：通过进程级环境变量连接 `auto/deepseek-v4-flash @ http://127.0.0.1:3425/v1`（报告不含任何密钥）。  
> **复现入口**：[eval_live_ablation.py](../../scripts/eval_live_ablation.py)

---

## 一、实验设计

- 两组均使用真实 `assemble_system()`、`organ_search_eyes`（真实 `LangGraphSubAgentRuntime` + 文件读写工具 + 脊髓审批门禁）、真实 `VerificationContract`（`evaluate_contract` 回读落盘文件判定）以及独立轻量 `shadow.db`。
- **Arm A（`bare` 对照组）**：`HUMAN_AGENT_PRE_DISPATCH_INTUITION=0`，仅提供通用用户请求和输入材料，不挂载项目习惯与历史失败提醒。
- **Arm B（`intuition` 实验组）**：`HUMAN_AGENT_PRE_DISPATCH_INTUITION=1`，从完全相同的初始文件与用户请求出发，在 `shadow.db` 预置高频失败记录并挂载已验证项目习惯，由 `PreDispatchIntuitionCompiler` 自动编译进 `TaskContextPack.intuition_prompt`（保持 `ticket.instruction` 不可变），经 `context_pack.render()` 送达专员。
- **审批隔离**：监听 `EventKind.SPINAL_HOLD`，仅自动批准当前任务目标产物路径（`data/artifacts/*`）的文件写入，禁止任何命令执行或越界写入。
- **A6 非退化门禁实测**：在 `mermaid_flow_doc` 通过产物上构造一个删掉“共 3 条消息”的退化草稿，校验 `verify_non_regression_patch` 能否拦截。

---

## 二、汇总对比

| 指标 | Arm A（`bare`） | Arm B（`intuition`） | 差值（B − A） |
| --- | ---: | ---: | ---: |
| 首轮通过率（`first_pass`） | **2/6 (33.3%)** | **6/6 (100.0%)** | **+66.7%** |
| 逐条断言通过率 | **11/15 (73.3%)** | **15/15 (100.0%)** | **+26.7%** |
| 平均耗时（ms） | 8,575.7 | 6,699.0 | -1,876.7 |
| 平均步骤数 | 8.33 | 8.33 | 0.00 |
| 平均额外直觉字符 / 估算 Token | 0.0 / 0.0 | 145.5 / 78.8 | +145.5 / +78.8 |
| `shadow.db` 重启前后记录数 | 6 → 6 | 9 → 9（含 3 条预置） | 跨重启一致 |

- **A6 非退化门禁实测**：`mermaid_flow_doc` 退化草稿被真实拦截——`blocked: true`，`regressed_keys: ["msg_total"]`。

---

## 三、逐题真实结果与差异分析

| 用例 | `bare` 结果与未通过原因 | `intuition` 结果 | 耗时（A → B） | 估算直觉 Token |
| --- | --- | --- | ---: | ---: |
| `json_service_manifest` | ❌ 2/3（键名写成 `service_name`/`current_version`，未满足 `service`/`version`） | ✅ 3/3（键名精确匹配） | 6,029 → 5,923 ms | 80 |
| `csv_order_export` | ❌ 0/1（表头写成 `order_id,amount,currency,status`，未满足 `order_id,amount_yuan,status`） | ✅ 1/1（表头与 3 行数据精确匹配） | 6,081 → 5,679 ms | 80 |
| `py_validator_module` | ❌ 1/2（函数命名成 `cents_to_yuan` 等，未满足 `normalize_amount`/`verify_order`） | ✅ 2/2（AST 合法且定义要求函数） | 20,905 → 9,660 ms | 73 |
| `md_release_card` | ❌ 3/4（标题写成 `# 发布卡片`，未满足 `# Release v3.2.1`） | ✅ 4/4（标题、版本、无 `TBD` 全部通过） | 6,133 → 5,341 ms | 78 |
| `mermaid_flow_doc` | ✅ 3/3（原文已明确“共 3 条消息”） | ✅ 3/3（额外通过 A6 非退化拦截检验） | 6,773 → 5,869 ms | 82 |
| `json_audit_summary` | ✅ 2/2（模型自发猜中了常见英文字段名） | ✅ 2/2 | 5,532 → 7,722 ms | 80 |

---

## 四、真实暴露的工程细节与后续改进点

1. **未注册任务的脊髓硬拦截已验证有效**：首轮试跑脚本漏注册 `brain._active_tasks[task_id]` 时，12/12 任务全部被脊髓门禁拦截（返回“这项操作未获批准。”），证明专员无法绕过审批写文件。
2. **发现可优化的 Token 噪声**：从 `intuition_item_ids` 可以看到，非 CSV 题（如 `py_validator_module`、`md_release_card`）里也带入了 `failure:csv_schema`、`failure:json_keys`、`failure:messages` 等历史高频提醒。虽然当前每题仅多花约 79 估算 Token，后续应按**目标文件后缀 / `task_kind` 对 `failure_counts` 做相关性过滤**，进一步减少无关提示干扰。

---

## 五、证据边界

- **样本量与适用范围**：本次为 **6 题单轮隔离临时工作区实测**，考察的是“项目已有隐含约定、用户本次未重复解释”的场景下，事前直觉包能否通过真实 `LangGraphSubAgentRuntime` 提升首轮通过率。
- **尚未覆盖**：不能据此推断 30 天真实多日生产收益、跨平台（Linux/Windows）原生沙箱表现，也不能替代等预算的长期人工盲评；当前仍保持 `HOLD` 结论。
