import { useEffect, useMemo, useState } from "react";
import {
  CheckCircle2,
  Circle,
  CircleAlert,
  Clock,
  Expand,
  Eye,
  FileCode2,
  GitBranch,
  LoaderCircle,
  Lock,
  Network,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";
import { Badge, Button } from "@/components/ui/primitives";
import { cn } from "@/lib/utils";
import { useNeuralStore } from "@/store/useNeuralStore";
import { BoardProjectionView } from "./BoardProjectionView";
import { StigmergyTrail } from "./StigmergyTrail";
import {
  computeStepLayers,
  countParallelScopeOverlaps,
  formatPlanTitle,
  getBoardStatusMeta,
  getStepRoleLabel,
  mergePlanSteps,
} from "./boardHelpers";

export function ProprioceptionPanel({ visible }: { visible: boolean }) {
  const activeSessionId = useNeuralStore((s) => s.activeSessionId);
  const collabPlans = useNeuralStore((s) => s.collabPlans);
  const boardsByPlanId = useNeuralStore((s) => s.boardsByPlanId);
  const activeBoardPlanId = useNeuralStore((s) => s.activeBoardPlanId);
  const loadingBoard = useNeuralStore((s) => s.loadingBoard);
  const fetchCollabPlans = useNeuralStore((s) => s.fetchCollabPlans);
  const selectBoardPlan = useNeuralStore((s) => s.selectBoardPlan);
  const setBoardModalOpen = useNeuralStore((s) => s.setBoardModalOpen);
  const openSpecialistTask = useNeuralStore((s) => s.openSpecialistTask);

  const [lowerTab, setLowerTab] = useState<"trail" | "markdown">("trail");

  useEffect(() => {
    if (!visible) return;
    void fetchCollabPlans(activeSessionId);
  }, [visible, activeSessionId, fetchCollabPlans]);

  const board = activeBoardPlanId ? boardsByPlanId[activeBoardPlanId] : undefined;
  const steps = useMemo(() => (board ? mergePlanSteps(board) : []), [board]);
  const layers = useMemo(() => computeStepLayers(steps), [steps]);

  if (!board) {
    return (
      <div className="flex min-h-0 flex-1 flex-col items-center justify-center gap-2.5 p-6 text-center">
        <span className="flex size-10 items-center justify-center rounded-xl bg-[var(--bg-elevated)] text-[var(--fg-muted)]">
          <Network className="size-5" aria-hidden="true" />
        </span>
        <div className="text-xs font-medium text-[var(--fg-primary)]">当前没有多专员协作任务</div>
        <p className="max-w-[230px] text-[11px] leading-relaxed text-[var(--fg-muted)]">
          当复杂需求被拆交给多位专员并行或接力完成时，这里会展示分工步骤、进度与交接记录。
        </p>
        <Button
          type="button"
          variant="secondary"
          size="xs"
          onClick={() => void fetchCollabPlans(activeSessionId)}
          disabled={loadingBoard}
        >
          <RefreshCw className={cn("size-3", loadingBoard && "animate-spin")} />
          刷新状态
        </Button>
      </div>
    );
  }

  const statusMeta = getBoardStatusMeta(board.status);
  const completedCount = steps.filter((s) => s.status === "completed").length;
  const runningCount = steps.filter((s) => s.status === "running").length;
  const failedCount = steps.filter((s) => s.status === "failed").length;
  const progressPct = steps.length > 0 ? Math.round((completedCount / steps.length) * 100) : 0;
  const overlaps = countParallelScopeOverlaps(steps);
  const stepNameById = new Map(steps.map((s) => [s.step_id, s.organ_name || s.step_id]));
  const planTitle = formatPlanTitle(board.user_request, board.plan_id);

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
      {/* Header: Human-readable goal + Progress bar + Fullscreen canvas */}
      <div className="shrink-0 space-y-2.5 border-b border-[var(--border-subtle)] bg-[var(--bg-surface)] px-3.5 py-3">
        <div className="flex items-start justify-between gap-2">
          <div className="min-w-0 flex-1 space-y-1">
            {collabPlans.length > 1 ? (
              <select
                aria-label="切换协作任务"
                value={board.plan_id}
                onChange={(e) => selectBoardPlan(e.target.value)}
                className="w-full truncate rounded-md border border-[var(--border-subtle)] bg-[var(--bg-elevated)] px-2 py-1 text-xs font-medium text-[var(--fg-primary)]"
              >
                {collabPlans.map((p) => (
                  <option key={p.plan_id} value={p.plan_id}>
                    {formatPlanTitle(p.user_request, p.plan_id)}
                  </option>
                ))}
              </select>
            ) : (
              <h3
                className="line-clamp-2 text-xs font-semibold leading-snug text-[var(--fg-primary)]"
                title={board.user_request || board.plan_id}
              >
                {planTitle}
              </h3>
            )}
            <div className="flex flex-wrap items-center gap-1.5">
              <Badge tone={statusMeta.tone}>{statusMeta.label}</Badge>
              <span className="text-[11px] text-[var(--fg-secondary)]">
                已完成 {completedCount}/{steps.length} 步
                {runningCount > 0 ? ` · ${runningCount} 步进行中` : ""}
                {failedCount > 0 ? ` · ${failedCount} 步未通过` : ""}
              </span>
            </div>
          </div>

          <Button
            type="button"
            variant="secondary"
            size="xs"
            className="shrink-0"
            onClick={() => setBoardModalOpen(true)}
            title="全屏查看协作流程图与文件分工"
          >
            <Expand className="size-3" />
            全屏图
          </Button>
        </div>

        {/* Visual Progress Bar */}
        <div className="space-y-1">
          <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--bg-elevated)]">
            <div
              className={cn(
                "h-full rounded-full transition-all duration-300",
                failedCount > 0
                  ? "bg-[var(--status-danger)]"
                  : completedCount === steps.length && steps.length > 0
                  ? "bg-[var(--status-ok)]"
                  : "bg-[var(--accent-neural)]"
              )}
              style={{ width: `${Math.max(progressPct, runningCount > 0 ? 12 : 0)}%` }}
            />
          </div>
          <div className="flex items-center justify-between text-[10px] text-[var(--fg-muted)]">
            <span>共 {layers.length} 个阶段</span>
            <span className={overlaps === 0 ? "text-[var(--status-ok)]" : "text-[var(--status-danger)]"}>
              {overlaps === 0 ? "文件分区无冲突" : `发现 ${overlaps} 处文件重叠`}
            </span>
          </div>
        </div>

        {board.status === "waiting_approval" && (
          <div className="flex items-center gap-2 rounded-lg border border-[var(--status-warn)]/35 bg-[var(--accent-neural-soft)]/50 px-2.5 py-1.5 text-[11px] text-[var(--fg-primary)]">
            <ShieldCheck className="size-3.5 shrink-0 text-[var(--status-warn)]" />
            <span>改动已全部完成并验证，请在对话区确认是否合并。</span>
          </div>
        )}
      </div>

      {/* Scrollable Body */}
      <div className="flex min-h-0 flex-1 flex-col gap-3.5 overflow-y-auto p-3.5">
        {/* Stage-by-stage Pipeline */}
        <section aria-label="分工与执行步骤" className="space-y-3">
          {layers.map((layer, layerIdx) => (
            <div key={layerIdx} className="space-y-1.5">
              <div className="flex items-center justify-between text-[11px]">
                <span className="font-medium text-[var(--fg-secondary)]">
                  第 {layerIdx + 1} 阶段
                  {layer.length > 1 ? ` · ${layer.length} 位专员并行` : layerIdx > 0 ? " · 接力执行" : ""}
                </span>
                {layer.length > 1 && (
                  <span className="text-[10px] text-[var(--fg-muted)]">各自独立分支互不干扰</span>
                )}
              </div>

              <div className="space-y-1.5">
                {layer.map((step) => {
                  const role = getStepRoleLabel(step);
                  const stepMeta = getBoardStatusMeta(step.status);
                  const waitingDeps =
                    step.status === "pending" && step.depends_on.length > 0
                      ? step.depends_on.map((dep) => stepNameById.get(dep) ?? dep)
                      : [];
                  const StepIcon =
                    step.status === "completed"
                      ? CheckCircle2
                      : step.status === "running"
                        ? LoaderCircle
                        : step.status === "failed"
                          ? CircleAlert
                          : step.status === "pending"
                            ? Clock
                            : Circle;

                  return (
                    <button
                      key={step.step_id}
                      type="button"
                      onClick={() => openSpecialistTask(board.plan_id)}
                      className={cn(
                        "flex w-full cursor-pointer flex-col gap-1.5 rounded-xl border bg-[var(--bg-surface)] px-3 py-2.5 text-left transition hover:border-[var(--border-strong)]",
                        step.status === "running"
                          ? "border-[var(--accent-neural)]/70 bg-[var(--accent-neural-soft)]/25"
                          : step.status === "failed"
                          ? "border-[var(--status-danger)]/45"
                          : "border-[var(--border-subtle)]"
                      )}
                    >
                      {/* Row 1: Who + Role + Status */}
                      <div className="flex items-center justify-between gap-2">
                        <span className="flex min-w-0 items-center gap-1.5">
                          <StepIcon
                            className={cn(
                              "size-3.5 shrink-0",
                              step.status === "completed"
                                ? "text-[var(--status-ok)]"
                                : step.status === "running"
                                  ? "animate-spin text-[var(--accent-neural)]"
                                  : step.status === "failed"
                                    ? "text-[var(--status-danger)]"
                                    : "text-[var(--fg-muted)]"
                            )}
                          />
                          <span className="truncate text-xs font-semibold text-[var(--fg-primary)]">
                            {step.organ_name}
                          </span>
                          <span
                            className={cn(
                              "shrink-0 rounded px-1.5 py-0.5 text-[10px]",
                              role.isWrite
                                ? "bg-[var(--accent-neural-soft)] text-[var(--fg-primary)]"
                                : "bg-[var(--bg-elevated)] text-[var(--fg-secondary)]"
                            )}
                          >
                            {role.label}
                          </span>
                        </span>
                        <span className="shrink-0 text-[10px] font-medium text-[var(--fg-secondary)]">
                          {stepMeta.label}
                          {step.attempt > 1 ? ` (第${step.attempt}次)` : ""}
                        </span>
                      </div>

                      {/* Row 2: What this step is doing (plain language) */}
                      {step.instruction && (
                        <p className="line-clamp-2 text-[11px] leading-relaxed text-[var(--fg-primary)]">
                          {step.instruction}
                        </p>
                      )}

                      {/* Row 3: Live milestone / waiting reason */}
                      {waitingDeps.length > 0 ? (
                        <p className="text-[11px] text-[var(--fg-muted)]">
                          等待 {waitingDeps.join("、")} 完成后开始
                        </p>
                      ) : (step.milestone_note || step.detail) ? (
                        <p className="line-clamp-2 rounded-md bg-[var(--bg-sidebar)] px-2 py-1 text-[11px] text-[var(--fg-secondary)]">
                          {step.milestone_note || step.detail}
                        </p>
                      ) : null}

                      {/* Row 4: Files / Scope */}
                      {(step.scope_paths.length > 0 || step.branch_name || step.artifact_paths.length > 0) && (
                        <div className="flex flex-wrap items-center gap-1 pt-0.5">
                          {step.scope_paths.map((p) => (
                            <span
                              key={p}
                              className="inline-flex items-center gap-1 rounded bg-[var(--bg-elevated)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--fg-secondary)]"
                            >
                              {role.isWrite ? (
                                <Lock className="size-2.5 text-[var(--accent-neural)]" />
                              ) : (
                                <Eye className="size-2.5 text-[var(--fg-muted)]" />
                              )}
                              {p}
                            </span>
                          ))}
                          {step.branch_name && (
                            <span
                              className="inline-flex items-center gap-0.5 rounded bg-[var(--bg-elevated)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--fg-muted)]"
                              title={`独立分支：${step.branch_name}`}
                            >
                              <GitBranch className="size-2.5" />
                              独立分支
                            </span>
                          )}
                          {step.artifact_paths.length > 0 && (
                            <span className="inline-flex items-center gap-0.5 rounded bg-[var(--bg-elevated)] px-1.5 py-0.5 text-[10px] text-[var(--fg-muted)]">
                              <FileCode2 className="size-2.5" />
                              {step.artifact_paths.length} 个产物
                            </span>
                          )}
                        </div>
                      )}
                    </button>
                  );
                })}
              </div>
            </div>
          ))}
        </section>

        {/* Bottom Tabs: Handoff Notes / Raw Collaboration Doc */}
        <section className="flex min-h-0 flex-1 flex-col gap-2 border-t border-[var(--border-subtle)] pt-3">
          <div className="inline-flex w-full rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-elevated)] p-0.5 text-[11px]">
            <button
              type="button"
              onClick={() => setLowerTab("trail")}
              className={cn(
                "flex-1 cursor-pointer rounded-md py-1 font-medium transition",
                lowerTab === "trail"
                  ? "bg-[var(--bg-surface)] text-[var(--fg-primary)] shadow-2xs"
                  : "text-[var(--fg-secondary)]"
              )}
            >
              专员交接记录 ({board.notes.length})
            </button>
            <button
              type="button"
              onClick={() => setLowerTab("markdown")}
              className={cn(
                "flex-1 cursor-pointer rounded-md py-1 font-medium transition",
                lowerTab === "markdown"
                  ? "bg-[var(--bg-surface)] text-[var(--fg-primary)] shadow-2xs"
                  : "text-[var(--fg-secondary)]"
              )}
            >
              原始协作文档
            </button>
          </div>

          {lowerTab === "trail" ? (
            <StigmergyTrail notes={board.notes} compact />
          ) : (
            <BoardProjectionView board={board} compact />
          )}
        </section>
      </div>
    </div>
  );
}
