# Scripts 目录说明

## 活跃运维与评测脚本

| 脚本 | 用途 |
| --- | --- |
| `eval_harness.py` | 记忆与调度离线回归基线（`README.md` 与 `test_eval_harness.py` 使用） |
| `eval_growth.py` | 成长机制回归、离线/在线/工作台快照入口 |
| `eval_semantic_retrieval.py` | 可选本地 ONNX 语义检索离线对照 |
| `peer_relay_server.py` | 自托管加密 WebSocket 中继参考实现 |
| `count_human_agent_lines.py` | 代码行数统计工具 |

## 历史阶段评测脚本（暂留原位以兼容单测导入）

以下脚本由 `tests/test_eval*.py` 直接通过 `scripts.eval*` 导入，属于历史阶段评测产物，不再新增平行阶段脚本；如需清理需同步迁移或移除对应测试：

- `eval56.py`、`eval56_collect.py`、`eval56_simulate.py`
- `eval67.py`、`eval67_replay.py`、`eval67_worker.py`
- `eval78.py`、`replay78.py`
- `eval_phase4.py`、`eval_phase4_cases.py`、`eval_phase4_worker.py`
- `eval_ablation.py`、`eval_live_ablation.py`、`eval_global.py`
