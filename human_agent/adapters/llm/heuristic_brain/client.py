"""Offline / no-key heuristic brain adapter using activated neurons & organ triggers."""

from __future__ import annotations

from human_agent.contracts import (
    ActionType, BrainDecision, DesktopSnapshot, LearnedHabitSpec, NeuronType,
    explicit_habit_rule, is_forget_request, is_remember_request,
)


class HeuristicBrainClient:
    """Zero-dependency smart fallback brain when OPENAI_API_KEY is not configured."""

    @property
    def provider_name(self) -> str:
        return "local-heuristic-fallback (未配置 OPENAI_API_KEY)"

    async def decide(self, desktop: DesktopSnapshot) -> BrainDecision:
        text = desktop.current_input.strip()
        habits = [n for n in desktop.lit_neurons if n.neuron.neuron_type == NeuronType.HABIT]
        if is_forget_request(text):
            matched = [n for n in habits if n.neuron.title in text or any(
                len(cue) >= 2 and cue.casefold() in text.casefold() for cue in n.neuron.trigger_cues
            )]
            if len(matched) == 1:
                return BrainDecision(ActionType.REPLY_NOW, "", forgotten_habit_id=matched[0].neuron.neuron_id)
            return BrainDecision(ActionType.REPLY_NOW, "你想停用哪条偏好？")

        # 1. Detect explicit habit teaching: e.g. "记住以后周报改成五段式..."
        learned: LearnedHabitSpec | None = None
        if is_remember_request(text):
            rule_body = explicit_habit_rule(text)
            if not rule_body:
                return BrainDecision(ActionType.REPLY_NOW, "你想记住什么？")
            topic = "weekly_format" if "周报" in text else "custom_habit"
            cues = ["周报", "总结"] if "周报" in text else [rule_body[:4]]
            learned = LearnedHabitSpec(
                topic_key=topic,
                title=f"新习惯：{rule_body[:12]}",
                trigger_cues=cues,
                core_summary=rule_body,
                linked_organ_id="organ_search_eyes" if "周报" in text else None,
            )
            return BrainDecision(
                action=ActionType.REPLY_NOW,
                reply_text=f"记住了。{rule_body}",
                learned_habit=learned,
            )

        # 2. Check if user asks about active task progress
        if any(text.startswith(prefix) for prefix in ("查进度", "查一下进度", "查看进度", "查任务进度", "查看任务进度", "进度如何", "在忙啥", "忙什么", "任务到哪")):
            if not desktop.task_board:
                return BrainDecision(
                    action=ActionType.REPLY_NOW,
                    reply_text="当前没有进行中的任务。",
                )
            lines = "\n".join(f"{t.organ_name}（{t.one_line_status}）" for t in desktop.task_board)
            return BrainDecision(
                action=ActionType.REPLY_NOW,
                reply_text=lines,
            )

        # 3. Route code / ops / risky commands to code_hands
        organ_ids = {o["organ_id"] for o in desktop.available_organs}
        if "organ_code_hands" in organ_ids and any(
            k in text
            for k in ("代码", "脚本", "统计", "扫描", "执行", "删库", "删除数据", "rm -rf", "转账", "群发外部邮件")
        ):
            return BrainDecision(
                action=ActionType.DISPATCH_ORGAN,
                reply_text="交给代码专员处理。",
                target_organ="organ_code_hands",
                organ_instruction=text,
            )

        # 4. Route search / weekly report / lookup tasks to search_eyes
        if "organ_search_eyes" in organ_ids and any(
            k in text for k in ("周报", "总结", "检索", "查一下", "查找", "调研", "整理")
        ):
            applied = habits[:2]
            style_notes = "；".join(f"「{node.neuron.title}：{node.neuron.core_summary}」" for node in applied)
            instruction = f"{text} | 相关偏好：{style_notes}" if style_notes else text
            return BrainDecision(
                action=ActionType.DISPATCH_ORGAN,
                reply_text="交给检索专员查找。",
                target_organ="organ_search_eyes",
                organ_instruction=instruction,
                used_edge_ids=list(dict.fromkeys(edge for node in applied for edge in node.via_edges)),
                applied_habit_ids=[node.neuron.neuron_id for node in applied],
            )

        return BrainDecision(
            action=ActionType.REPLY_NOW,
            reply_text=(
                "你好！" if text.rstrip("！!。.\t \n").casefold() in {"你好", "您好", "嗨", "hi", "hello"}
                else "当前未连接模型，暂时无法回答这个问题。"
            ),
        )
