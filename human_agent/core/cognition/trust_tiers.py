"""Progressive trust tiers separating silent observation from irreversible actions."""

from __future__ import annotations

from human_agent.contracts import TrustDecision, TrustTier

_TIER_0_OPS = frozenset({
    "shadow_observe",
    "record_outcome",
    "calibrate",
    "log_metric",
    "summarize_gaps",
})
_TIER_1_OPS = frozenset({
    "pre_dispatch_hint",
    "readonly_check",
    "preview_plan",
    "simulate_readonly",
    "recommend_specialist",
})
_TIER_2_OPS = frozenset({
    "staged_repair",
    "temp_draft_write",
    "trial_skill",
    "targeted_patch",
})
_TIER_3_OPS = frozenset({
    "merge_branch",
    "delete_file",
    "external_send",
    "cross_project_transfer",
    "unapproved_command",
    "overwrite_existing",
})


class TrustPolicyEngine:
    """Deterministic risk-tiered gate preventing over-friction on Tier-0 and bypassing on Tier-3."""

    @staticmethod
    def classify(operation_kind: str) -> TrustTier:
        key = (operation_kind or "").strip().lower()
        if key in _TIER_0_OPS:
            return TrustTier.TIER_0_OBSERVE
        if key in _TIER_1_OPS:
            return TrustTier.TIER_1_ADVISORY
        if key in _TIER_2_OPS:
            return TrustTier.TIER_2_REVERSIBLE_WRITE
        # Fail closed: unknown operations default to irreversible requiring explicit approval.
        return TrustTier.TIER_3_IRREVERSIBLE

    def evaluate(
        self,
        operation_kind: str,
        *,
        observe_enabled: bool = True,
        advisory_enabled: bool = True,
        session_write_approved: bool = False,
        explicit_step_approved: bool = False,
    ) -> TrustDecision:
        tier = self.classify(operation_kind)
        if tier == TrustTier.TIER_0_OBSERVE:
            if observe_enabled:
                return TrustDecision(
                    tier=tier,
                    action=operation_kind,
                    allowed=True,
                    require_approval=False,
                    shadow_only=True,
                    reason="仅记录脱敏元数据，无副作用且不改变交付。",
                )
            return TrustDecision(
                tier=tier,
                action=operation_kind,
                allowed=False,
                require_approval=False,
                shadow_only=True,
                reason="影子观察已关闭。",
            )

        if tier == TrustTier.TIER_1_ADVISORY:
            if advisory_enabled:
                return TrustDecision(
                    tier=tier,
                    action=operation_kind,
                    allowed=True,
                    require_approval=False,
                    shadow_only=False,
                    reason="只读提示与预演，无写入副作用。",
                )
            return TrustDecision(
                tier=tier,
                action=operation_kind,
                allowed=False,
                require_approval=False,
                shadow_only=True,
                reason="只读建议已关闭。",
            )

        if tier == TrustTier.TIER_2_REVERSIBLE_WRITE:
            if session_write_approved or explicit_step_approved:
                return TrustDecision(
                    tier=tier,
                    action=operation_kind,
                    allowed=True,
                    require_approval=False,
                    shadow_only=False,
                    reason="已获会话级或单步可撤销写入授权。",
                )
            return TrustDecision(
                tier=tier,
                action=operation_kind,
                allowed=False,
                require_approval=True,
                shadow_only=True,
                reason="可撤销写入需会话授权，当前仅保留影子预演。",
            )

        # TIER_3_IRREVERSIBLE: never bypass explicit step approval.
        if explicit_step_approved:
            return TrustDecision(
                tier=tier,
                action=operation_kind,
                allowed=True,
                require_approval=False,
                shadow_only=False,
                reason="已获本步明确人工审批。",
            )
        return TrustDecision(
            tier=tier,
            action=operation_kind,
            allowed=False,
            require_approval=True,
            shadow_only=False,
            reason="高风险不可逆操作必须逐项人工审批。",
        )
