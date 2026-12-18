import { CheckCircle2, Eye, GitBranch, Lock, ShieldCheck } from "lucide-react";
import { Badge } from "@/components/ui/primitives";
import { cn } from "@/lib/utils";
import type { PlanBoardSnapshot } from "@/types/neural";
import {
  countParallelScopeOverlaps,
  getBoardStatusMeta,
  getStepRoleLabel,
  mergePlanSteps,
  shortBranchLabel,
} from "./boardHelpers";

export function ScopeMatrixView({
  board,
  selectedStepId,
  onSelectStep,
}: {
  board: PlanBoardSnapshot;
  selectedStepId?: string | null;
  onSelectStep?: (stepId: string) => void;
}) {
  const steps = mergePlanSteps(board);
  const overlaps = countParallelScopeOverlaps(steps);
  const documents = steps.some((step) => step.expected_result === "file");
  const writers = steps.filter((step) => getStepRoleLabel(step).isWrite).length;

  const scopeRows = steps.flatMap((step, index) => {
    const { isWrite } = getStepRoleLabel(step);
    const paths = documents && !isWrite
      ? [step.source_needed || "参考上游结果"]
      : step.scope_paths.length > 0 ? step.scope_paths : ["（全仓库只读 / 未限定子路径）"];
    return paths.map((scopePath) => ({
      key: `${step.step_id}:${scopePath}`,
      scopePath,
      step,
      isWrite,
      branchLabel: documents ? "当前工作区" : shortBranchLabel(step.branch_name, index),
    }));
  });

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3 overflow-y-auto p-4">
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-[var(--status-ok)]/30 bg-[var(--status-ok)]/8 px-3.5 py-2.5 text-xs">
        <div className="flex items-center gap-2 font-medium text-[var(--fg-primary)]">
          <ShieldCheck className="size-4 text-[var(--status-ok)]" aria-hidden="true" />
          <span>
            {overlaps === 0
              ? "并行步骤的写入路径没有重叠"
              : `有 ${overlaps} 处文件路径存在并行修改重叠`}
          </span>
        </div>
        <span className="font-mono text-[11px] text-[var(--fg-secondary)]">
          {writers} 个{documents ? "文件交付" : "代码修改"}步骤 · {steps.length - writers} 个只读/验证步骤
        </span>
      </div>

      <div className="overflow-hidden rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)]">
        <table className="w-full border-collapse text-left text-xs">
          <thead>
            <tr className="border-b border-[var(--border-subtle)] bg-[var(--bg-elevated)] text-[11px] text-[var(--fg-secondary)]">
              <th className="px-3 py-2 font-medium">负责文件 / 目录</th>
              <th className="px-3 py-2 font-medium">操作权限</th>
              <th className="px-3 py-2 font-medium">负责专员</th>
              <th className="px-3 py-2 font-medium">{documents ? "工作区" : "隔离分支"}</th>
              <th className="px-3 py-2 font-medium">当前状态</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-[var(--border-subtle)]">
            {scopeRows.map(({ key, scopePath, step, isWrite, branchLabel }) => {
              const meta = getBoardStatusMeta(step.status);
              const selected = selectedStepId === step.step_id;
              return (
                <tr
                  key={key}
                  onClick={() => onSelectStep?.(step.step_id)}
                  className={cn(
                    "transition",
                    onSelectStep && "cursor-pointer hover:bg-[var(--bg-hover)]/60",
                    selected && "bg-[var(--accent-neural-soft)]/50"
                  )}
                >
                  <td className="whitespace-pre-line break-all px-3 py-2.5 font-mono text-[11px] font-medium text-[var(--fg-primary)]">
                    {scopePath}
                  </td>
                  <td className="px-3 py-2.5">
                    {isWrite ? (
                      <span className="inline-flex items-center gap-1 rounded-full bg-[var(--accent-neural-soft)] px-2 py-0.5 text-[11px] font-medium text-[var(--fg-primary)]">
                        <Lock className="size-3 text-[var(--accent-neural)]" aria-hidden="true" />
                        {documents ? "新建文件" : "独立修改"}
                      </span>
                    ) : (
                      <span className="inline-flex items-center gap-1 rounded-full bg-[var(--bg-elevated)] px-2 py-0.5 text-[11px] text-[var(--fg-secondary)]">
                        <Eye className="size-3" aria-hidden="true" />
                        只读查看
                      </span>
                    )}
                  </td>
                  <td className="px-3 py-2.5">
                    <div className="flex items-center gap-1.5">
                      <span className="font-mono font-medium text-[var(--fg-primary)]">{step.step_id}</span>
                      <span className="rounded bg-[var(--bg-elevated)] px-1.5 py-0.5 text-[10px] text-[var(--fg-secondary)]">
                        {step.organ_name}
                      </span>
                    </div>
                  </td>
                  <td className="px-3 py-2.5 font-mono text-[11px] text-[var(--fg-secondary)]">
                    <span className="inline-flex items-center gap-1">
                      <GitBranch className="size-3 text-[var(--fg-muted)]" aria-hidden="true" />
                      {step.branch_name ?? branchLabel}
                    </span>
                  </td>
                  <td className="px-3 py-2.5">
                    <Badge tone={meta.tone}>{meta.label}</Badge>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      <div className="rounded-xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] p-3 text-xs text-[var(--fg-secondary)]">
        <div className="flex items-center gap-1.5 font-medium text-[var(--fg-primary)]">
          <CheckCircle2 className="size-3.5 text-[var(--status-ok)]" aria-hidden="true" />
          安全隔离说明
        </div>
        <p className="mt-1 leading-relaxed">
          每位修改代码的专员都在独立的临时分支里工作，不会直接改动你的主分支；全部完成后系统会自动整合测试，最终经你确认后再合并。
        </p>
      </div>
    </div>
  );
}
