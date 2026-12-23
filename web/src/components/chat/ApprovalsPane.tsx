import { Check, CircleSlash, GitMerge, MessageCircle, Radar, ShieldAlert, X } from "lucide-react";
import { PanelRow, PanelSection } from "@/components/chat/PanelRow";
import { Button } from "@/components/ui/primitives";
import { useNeuralStore } from "@/store/useNeuralStore";
import type { HeldApproval } from "@/types/neural";

const DECISIONS: Record<string, { label: string; Icon: typeof Check; color: string }> = {
  approved: { label: "已允许", Icon: Check, color: "text-[var(--status-ok)]" },
  rejected: { label: "已拒绝", Icon: X, color: "text-[var(--status-danger)]" },
  interrupted: { label: "已中断", Icon: CircleSlash, color: "" },
};

function summarize(approval: HeldApproval): string {
  return (approval.instruction || approval.reason || approval.user_request).trim().replace(/\s+/g, " ");
}

/** Index of this chat's approvals. Decisions stay on the card in the thread, next to their context. */
export function ApprovalsPane({ onJumpToApproval }: { onJumpToApproval: (approvalId: string) => void }) {
  const turns = useNeuralStore((s) => s.turns);
  const sessions = useNeuralStore((s) => s.sessions);
  const activeSessionId = useNeuralStore((s) => s.activeSessionId);
  const proactiveCount = useNeuralStore((s) => s.proactiveSummary.pendingApprovalCount);
  const selectSession = useNeuralStore((s) => s.selectSession);
  const setRightPanelTab = useNeuralStore((s) => s.setRightPanelTab);

  const approvals = turns.flatMap((turn) => turn.approvals ?? (turn.heldApproval ? [turn.heldApproval] : [])).reverse();
  const pending = approvals.filter((item) => !item.resolved && (item.status ?? "pending") === "pending");
  const decided = approvals.filter((item) => !pending.includes(item));
  const elsewhere = sessions.filter((item) => item.session_id !== activeSessionId && item.pending_approvals > 0);
  const waiting = pending.length + proactiveCount;

  return (
    <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain px-2 pb-3">
      <PanelSection title="等你确认" count={waiting || undefined}>
        {pending.map((item) => (
          <PanelRow
            key={item.task_id}
            icon={
              item.approval_kind === "merge"
                ? <GitMerge className="size-[18px]" aria-hidden="true" />
                : <ShieldAlert className="size-[18px] text-[var(--status-warn)]" aria-hidden="true" />
            }
            title={item.organ_name || "专员"}
            detail={summarize(item)}
            trailing={
              <Button variant="primary" size="xs" className="mt-1.5 shrink-0" onClick={() => onJumpToApproval(item.task_id)}>
                前往确认
              </Button>
            }
          />
        ))}
        {proactiveCount > 0 && (
          <PanelRow
            icon={<Radar className="size-[18px]" aria-hidden="true" />}
            title="主动提醒"
            detail={`${proactiveCount} 项由自主感知发起，等你确认`}
            onClick={() => setRightPanelTab("proactive")}
          />
        )}
        {waiting === 0 && (
          <p className="px-2 text-[13px] leading-5 text-[var(--fg-secondary)]">
            没有等待确认的操作。需要你点头时，对话里会出现确认卡片。
          </p>
        )}
      </PanelSection>

      {elsewhere.length > 0 && (
        <PanelSection title="其他对话">
          {elsewhere.map((item) => (
            <PanelRow
              key={item.session_id}
              icon={<MessageCircle className="size-[18px]" aria-hidden="true" />}
              title={item.title}
              detail={`${item.pending_approvals} 项待确认`}
              onClick={() => selectSession(item.session_id)}
            />
          ))}
        </PanelSection>
      )}

      {decided.length > 0 && (
        <PanelSection title="处理记录" count={decided.length}>
          {decided.map((item) => {
            const { label, Icon, color } = DECISIONS[item.resolved ?? item.status ?? "interrupted"] ?? DECISIONS.interrupted;
            return (
              <PanelRow
                key={item.task_id}
                icon={<Icon className={`size-[18px] ${color}`} aria-hidden="true" />}
                title={item.organ_name || "专员"}
                detail={summarize(item)}
                meta={item.grant_scope === "session_rule" ? `${label} · 本会话同类免确认` : label}
                onClick={() => onJumpToApproval(item.task_id)}
              />
            );
          })}
        </PanelSection>
      )}
    </div>
  );
}
