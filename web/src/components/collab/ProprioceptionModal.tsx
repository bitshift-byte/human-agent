import { useEffect, useMemo, useState } from "react";
import {
  ArrowRight,
  FileCode2,
  GitBranch,
  Lock,
  Network,
  ShieldCheck,
  Terminal,
  X,
} from "lucide-react";
import { Badge, Button } from "@/components/ui/primitives";
import { cn } from "@/lib/utils";
import { useNeuralStore } from "@/store/useNeuralStore";
import { BoardProjectionView } from "./BoardProjectionView";
import { CerebellumDagCanvas } from "./CerebellumDagCanvas";
import { ScopeMatrixView } from "./ScopeMatrixView";
import { StigmergyTrail } from "./StigmergyTrail";
import {
  countParallelScopeOverlaps,
  formatPlanTitle,
  getBoardStatusMeta,
  getStepRoleLabel,
  mergePlanSteps,
} from "./boardHelpers";

type ModalTab = "canvas" | "scope" | "projection";

export function ProprioceptionModal({
  onJumpToApproval,
}: {
  onJumpToApproval?: (approvalId: string) => void;
}) {
  const open = useNeuralStore((s) => s.boardModalOpen);
  const setOpen = useNeuralStore((s) => s.setBoardModalOpen);
  const activePlanId = useNeuralStore((s) => s.activeBoardPlanId);
  const boardsByPlanId = useNeuralStore((s) => s.boardsByPlanId);
  const collabPlans = useNeuralStore((s) => s.collabPlans);
  const selectBoardPlan = useNeuralStore((s) => s.selectBoardPlan);
  const lastPulseStepId = useNeuralStore((s) => s.lastBoardPulseStepId);
  const openSpecialistTask = useNeuralStore((s) => s.openSpecialistTask);
  const heldApprovals = useNeuralStore((s) => s.heldApprovals);

  const [tab, setTab] = useState<ModalTab>("canvas");
  const [selectedStepId, setSelectedStepId] = useState<string | null>(null);

  const board = activePlanId ? boardsByPlanId[activePlanId] : undefined;
  const steps = useMemo(() => (board ? mergePlanSteps(board) : []), [board]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, setOpen]);

  useEffect(() => {
    if (!steps.length) {
      setSelectedStepId(null);
      return;
    }
    if (!selectedStepId || !steps.some((s) => s.step_id === selectedStepId)) {
      const running = steps.find((s) => s.status === "running");
      setSelectedStepId((running ?? steps[0]).step_id);
    }
  }, [steps, selectedStepId]);

  if (!open || !board) return null;

  const statusMeta = getBoardStatusMeta(board.status);
  const completedCount = steps.filter((s) => s.status === "completed").length;
  const overlaps = countParallelScopeOverlaps(steps);
  const selectedStep = steps.find((s) => s.step_id === selectedStepId) ?? steps[0];
  const selectedRole = selectedStep ? getStepRoleLabel(selectedStep) : null;
  const matchingApproval = heldApprovals.find(
    (h) => h.task_id === board.plan_id || h.parent_task_id === board.plan_id
  );

  const handleJumpApproval = () => {
    setOpen(false);
    if (matchingApproval && onJumpToApproval) {
      onJumpToApproval(matchingApproval.task_id);
    }
  };

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label="多专员协作看板"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/45 p-4 backdrop-blur-[2px]"
      onClick={(e) => {
        if (e.target === e.currentTarget) setOpen(false);
      }}
    >
      <div className="flex h-[min(88vh,860px)] w-[min(94vw,1360px)] flex-col overflow-hidden rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-app)] shadow-2xl">
        {/* Top Bar */}
        <header className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b border-[var(--border-subtle)] bg-[var(--bg-surface)] px-4 py-2.5">
          <div className="flex min-w-0 items-center gap-2.5">
            <span className="flex size-7 shrink-0 items-center justify-center rounded-lg bg-[var(--accent-neural-soft)] text-[var(--accent-neural)]">
              <Network className="size-4" aria-hidden="true" />
            </span>
            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <h2 className="text-sm font-semibold text-[var(--fg-primary)]">多专员协作看板</h2>
                <Badge tone={statusMeta.tone}>{statusMeta.label}</Badge>
              </div>
              {collabPlans.length > 1 ? (
                <select
                  aria-label="切换协作任务"
                  value={board.plan_id}
                  onChange={(e) => selectBoardPlan(e.target.value)}
                  className="mt-0.5 max-w-[320px] truncate rounded border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-1.5 py-0.5 text-[11px] text-[var(--fg-secondary)]"
                >
                  {collabPlans.map((p) => (
                    <option key={p.plan_id} value={p.plan_id}>
                      {formatPlanTitle(p.user_request, p.plan_id)}
                    </option>
                  ))}
                </select>
              ) : (
                <p className="max-w-[360px] truncate text-[11px] text-[var(--fg-secondary)]" title={board.user_request}>
                  {formatPlanTitle(board.user_request, board.plan_id)}
                </p>
              )}
            </div>
          </div>

          {/* Center segmented tabs */}
          <div className="inline-flex rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-0.5 text-xs">
            {(
              [
                { id: "canvas", label: "协作流程图" },
                { id: "scope", label: "文件分工与隔离" },
                { id: "projection", label: "原始协作文档" },
              ] as const
            ).map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => setTab(item.id)}
                className={cn(
                  "cursor-pointer rounded-md px-3 py-1 font-medium transition",
                  tab === item.id
                    ? "bg-[var(--bg-surface)] text-[var(--fg-primary)] shadow-2xs"
                    : "text-[var(--fg-secondary)] hover:text-[var(--fg-primary)]"
                )}
              >
                {item.label}
              </button>
            ))}
          </div>

          {/* Right telemetry + close */}
          <div className="flex items-center gap-2">
            <span className="hidden items-center gap-1.5 rounded-full border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-2.5 py-1 text-[11px] text-[var(--fg-secondary)] xl:inline-flex">
              <span>进度 {completedCount}/{steps.length}</span>
              <span>·</span>
              <span className={overlaps === 0 ? "text-[var(--status-ok)]" : "text-[var(--status-danger)]"}>
                {overlaps === 0 ? "文件分区无冲突" : `${overlaps} 处文件重叠`}
              </span>
            </span>
            <Button type="button" variant="ghost" size="icon" onClick={() => setOpen(false)} aria-label="关闭协作看板">
              <X className="size-4" />
            </Button>
          </div>
        </header>

        {/* Body */}
        <div className="flex min-h-0 flex-1 flex-col md:flex-row">
          {/* Left Main Visualization */}
          <div className="flex min-h-[300px] flex-1 flex-col overflow-hidden border-b border-[var(--border-subtle)] md:min-h-0 md:border-b-0 md:border-r">
            {tab === "canvas" ? (
              <CerebellumDagCanvas
                board={board}
                selectedStepId={selectedStepId}
                pulsingStepId={lastPulseStepId}
                onSelectStep={setSelectedStepId}
                onJumpApproval={matchingApproval ? handleJumpApproval : undefined}
              />
            ) : tab === "scope" ? (
              <ScopeMatrixView
                board={board}
                selectedStepId={selectedStepId}
                onSelectStep={setSelectedStepId}
              />
            ) : (
              <div className="flex min-h-0 flex-1 flex-col p-4">
                <BoardProjectionView board={board} />
              </div>
            )}
          </div>

          {/* Right Inspector Sidebar */}
          <aside className="flex max-h-[42%] w-full shrink-0 flex-col overflow-y-auto bg-[var(--bg-sidebar)] md:max-h-none md:w-[320px] md:overflow-hidden lg:w-[360px] xl:w-[390px]">
            {/* Selected Step Details */}
            {selectedStep && (
              <div className="shrink-0 space-y-2.5 border-b border-[var(--border-subtle)] p-3.5">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-[var(--fg-primary)]">
                    选中步骤详情
                  </span>
                  <Badge tone={getBoardStatusMeta(selectedStep.status).tone}>
                    {getBoardStatusMeta(selectedStep.status).label}
                  </Badge>
                </div>

                {selectedStep.instruction && (
                  <p className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3 py-2 text-xs leading-relaxed text-[var(--fg-primary)]">
                    {selectedStep.instruction}
                  </p>
                )}

                <dl className="grid grid-cols-[72px_1fr] gap-x-2 gap-y-1.5 rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-3 text-xs">
                  <dt className="text-[var(--fg-secondary)]">负责专员</dt>
                  <dd className="flex items-center gap-1.5 font-medium text-[var(--fg-primary)]">
                    <span>{selectedStep.organ_name}</span>
                    {selectedRole && (
                      <span className="rounded bg-[var(--bg-elevated)] px-1.5 py-0.5 text-[10px] font-normal text-[var(--fg-secondary)]">
                        {selectedRole.label}
                      </span>
                    )}
                  </dd>

                  <dt className="text-[var(--fg-secondary)]">执行位置</dt>
                  <dd className="flex items-center gap-1 truncate font-mono text-[11px] text-[var(--fg-primary)]" title={selectedStep.branch_name ?? ""}>
                    <GitBranch className="size-3 shrink-0 text-[var(--fg-muted)]" />
                    <span className="truncate">{selectedStep.branch_name ?? (selectedStep.expected_result === "file" ? "工作区产物目录" : "主工作区只读")}</span>
                  </dd>

                  {selectedStep.source_needed && <>
                    <dt className="text-[var(--fg-secondary)]">核对材料</dt>
                    <dd className="max-h-24 overflow-y-auto whitespace-pre-line break-all font-mono text-[11px]">{selectedStep.source_needed}</dd>
                  </>}

                  <dt className="text-[var(--fg-secondary)]">负责文件</dt>
                  <dd className="flex flex-wrap gap-1 font-mono text-[11px]">
                    {selectedStep.scope_paths.length > 0 ? (
                      selectedStep.scope_paths.map((p) => (
                        <span
                          key={p}
                          className="inline-flex items-center gap-1 rounded bg-[var(--accent-neural-soft)] px-1.5 py-0.5 text-[var(--fg-primary)]"
                        >
                          <Lock className="size-2.5 text-[var(--accent-neural)]" />
                          {p}
                        </span>
                      ))
                    ) : (
                      <span className="text-[var(--fg-muted)]">无限定路径</span>
                    )}
                  </dd>

                  {selectedStep.verify_command && (
                    <>
                      <dt className="text-[var(--fg-secondary)]">验收命令</dt>
                      <dd className="flex items-center gap-1 truncate font-mono text-[11px] text-[var(--fg-secondary)]" title={selectedStep.verify_command}>
                        <Terminal className="size-3 shrink-0 text-[var(--fg-muted)]" />
                        <span className="truncate">{selectedStep.verify_command}</span>
                      </dd>
                    </>
                  )}

                  <dt className="text-[var(--fg-secondary)]">交付产物</dt>
                  <dd className="truncate font-mono text-[11px] text-[var(--fg-secondary)]">
                    {selectedStep.artifact_paths.length > 0 ? (
                      <span className="inline-flex items-center gap-1">
                        <FileCode2 className="size-3 shrink-0" />
                        {selectedStep.artifact_paths.join(", ")}
                      </span>
                    ) : (
                      "暂无产物"
                    )}
                  </dd>
                </dl>

                <div className="flex items-center gap-2">
                  <Button
                    type="button"
                    variant="secondary"
                    size="sm"
                    className="w-full justify-center"
                    onClick={() => {
                      setOpen(false);
                      openSpecialistTask(board.plan_id);
                    }}
                  >
                    <span>查看实时执行过程</span>
                    <ArrowRight className="size-3.5" />
                  </Button>
                  {matchingApproval && (
                    <Button
                      type="button"
                      variant="primary"
                      size="sm"
                      className="shrink-0"
                      onClick={handleJumpApproval}
                    >
                      <ShieldCheck className="size-3.5" />
                      去确认
                    </Button>
                  )}
                </div>
              </div>
            )}

            {/* Handoff Notes */}
            <div className="flex min-h-0 flex-1 flex-col p-3.5">
              <div className="mb-2.5 flex items-center justify-between gap-2">
                <span className="text-xs font-semibold text-[var(--fg-primary)]">
                  专员交接动态 ({board.notes.length})
                </span>
              </div>
              <div className="min-h-0 flex-1 overflow-y-auto pr-1">
                <StigmergyTrail
                  notes={board.notes}
                  selectedStepId={selectedStepId}
                  onSelectAuthorStep={(stepId) => {
                    if (steps.some((s) => s.step_id === stepId)) {
                      setSelectedStepId(stepId);
                    }
                  }}
                />
              </div>
            </div>
          </aside>
        </div>
      </div>
    </div>
  );
}
