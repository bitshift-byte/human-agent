"""Starter brain graph seeder so first boot shows an intuitive, realistic neural network."""

from __future__ import annotations

from dataclasses import replace

from human_agent.contracts import Neuron, NeuronType, Synapse, SynapseStatus
from human_agent.ports import GraphStore

_LEGAL_SEED_ID = "peer_legal_expert"
_LEGAL_DEMO_SUMMARY = "共享空间旁观识别出的法务隐形高手（历史口碑 96分），跨界合同问题优先摇他"
_LEGAL_DESCRIPTION = "合同、法务资料与条款核对"


def seed_starter_brain(store: GraphStore) -> None:
    old_demo = store.get_neuron(_LEGAL_SEED_ID)
    if old_demo and old_demo.neuron_type == NeuronType.PEER and old_demo.core_summary == _LEGAL_DEMO_SUMMARY:
        store.upsert_neuron(replace(
            old_demo, neuron_type=NeuronType.CONCEPT, title="合同与法务资料", core_summary=_LEGAL_DESCRIPTION,
        ))
    if store.list_neurons():
        return

    starter_neurons = [
        Neuron(
            neuron_id="concept_weekly",
            neuron_type=NeuronType.CONCEPT,
            title="周报与总结",
            trigger_cues=["周报", "总结", "本周进展", "汇报"],
            core_summary="用户询问或要求整理项目周报、阶段总结时的入口概念节点",
        ),
        Neuron(
            neuron_id="habit_weekly_style",
            neuron_type=NeuronType.HABIT,
            title="极简三段式周报",
            trigger_cues=["周报格式", "三段式"],
            core_summary="周报一律按「核心成果 / 当前卡点 / 下周计划」三段输出，禁止客套废话",
            topic_key="weekly_format",
        ),
        Neuron(
            neuron_id="concept_engineering",
            neuron_type=NeuronType.CONCEPT,
            title="代码与系统运维",
            trigger_cues=["代码", "脚本", "测试", "数据库", "日志", "执行", "统计", "扫描"],
            core_summary="涉及工程脚本运行、工作区检查、数据变更与系统维护的入口概念节点",
        ),
        Neuron(
            neuron_id="habit_safe_ops",
            neuron_type=NeuronType.HABIT,
            title="先查后改·日志外置",
            trigger_cues=["安全操作", "跑脚本习惯"],
            core_summary="执行工程任务时将长日志卸载存文件，只向大脑回传一句话结论",
            topic_key="ops_style",
        ),
        Neuron(
            neuron_id="habit_trial_verbose",
            neuron_type=NeuronType.HABIT,
            title="附带表情符号（试用期）",
            trigger_cues=["语气轻松", "加表情"],
            core_summary="在周报末尾附带简短鼓励语（试用期细虚线，若你不喜欢随时剪断）",
            topic_key="tone_extra",
            habit_origin="demo",
        ),
        Neuron(
            neuron_id=_LEGAL_SEED_ID,
            neuron_type=NeuronType.CONCEPT,
            title="合同与法务资料",
            trigger_cues=["合同", "法务", "合规", "条款"],
            core_summary=_LEGAL_DESCRIPTION,
        ),
    ]

    for n in starter_neurons:
        store.upsert_neuron(n)

    starter_synapses = [
        Synapse(
            edge_id="syn_weekly_to_style",
            from_id="concept_weekly",
            to_id="habit_weekly_style",
            weight=0.92,
            status=SynapseStatus.ACTIVE,
            success_streak=6,
        ),
        Synapse(
            edge_id="syn_weekly_to_trial",
            from_id="concept_weekly",
            to_id="habit_trial_verbose",
            weight=0.52,
            status=SynapseStatus.TRIAL,
            success_streak=0,
        ),
        Synapse(
            edge_id="syn_eng_to_safe_ops",
            from_id="concept_engineering",
            to_id="habit_safe_ops",
            weight=0.88,
            status=SynapseStatus.ACTIVE,
            success_streak=5,
        ),
    ]

    for s in starter_synapses:
        store.upsert_synapse(s)


def wire_default_organ_synapses(store: GraphStore) -> None:
    """Ensure starter concepts connect to registered body organs if present."""
    existing_edges = {s.edge_id for s in store.list_synapses(include_expired=True)}
    links = [
        ("syn_style_to_eyes", "habit_weekly_style", "organ_search_eyes", 0.90),
        ("syn_safe_to_hands", "habit_safe_ops", "organ_code_hands", 0.89),
    ]
    for edge_id, src, dst, w in links:
        if edge_id not in existing_edges and store.get_neuron(src) and store.get_neuron(dst):
            store.upsert_synapse(
                Synapse(
                    edge_id=edge_id,
                    from_id=src,
                    to_id=dst,
                    weight=w,
                    status=SynapseStatus.ACTIVE,
                    success_streak=4,
                )
            )
