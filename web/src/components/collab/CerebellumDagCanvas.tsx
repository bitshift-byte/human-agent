import { useMemo } from "react";
import {
  Background,
  BackgroundVariant,
  Controls,
  Handle,
  MarkerType,
  Position,
  ReactFlow,
  type Edge,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import { Eye, GitBranch, GitMerge, Lock, ShieldCheck, Terminal } from "lucide-react";
import { cn } from "@/lib/utils";
import type { PlanBoardSnapshot } from "@/types/neural";
import {
  computeStepLayers,
  getBoardStatusMeta,
  getStepRoleLabel,
  mergePlanSteps,
  shortBranchLabel,
  type MergedStep,
} from "./boardHelpers";

interface StepNodeData extends Record<string, unknown> {
  step: MergedStep;
  branchTag: string;
  selected: boolean;
  pulsing: boolean;
  onSelect: (stepId: string) => void;
}

interface JoinNodeData extends Record<string, unknown> {
  label: string;
  active: boolean;
}

interface GateNodeData extends Record<string, unknown> {
  status: string;
  requireApproval: boolean;
  onJumpApproval?: () => void;
}

function statusDotClass(status: string): string {
  switch (status) {
    case "completed":
      return "bg-[var(--status-ok)]";
    case "running":
      return "bg-[var(--accent-neural)] animate-pulse";
    case "failed":
    case "rejected":
      return "bg-[var(--status-danger)]";
    case "waiting_approval":
    case "needs_input":
    case "interrupted":
      return "bg-[var(--status-warn)]";
    default:
      return "bg-[var(--fg-muted)]/50";
  }
}

function LimbStepNode({ data }: NodeProps<Node<StepNodeData>>) {
  const { step, branchTag, selected, pulsing, onSelect } = data;
  const meta = getBoardStatusMeta(step.status);
  const isVerify = step.expected_result === "verify";
  const isRunning = step.status === "running";
  const { isWrite } = getStepRoleLabel(step);

  return (
    <div
      onClick={() => onSelect(step.step_id)}
      className={cn(
        "w-[258px] cursor-pointer rounded-2xl border bg-[var(--bg-surface)] px-3.5 py-3 text-left transition-all",
        isRunning
          ? "border-[var(--accent-neural)] bg-[var(--accent-neural-soft)]/55 shadow-[0_0_0_3px_color-mix(in_oklch,var(--accent-neural)_18%,transparent)]"
          : selected
            ? "border-[var(--accent-neural)] shadow-md"
            : "border-[var(--border-subtle)] shadow-xs hover:border-[var(--border-strong)]",
        pulsing && "ring-2 ring-[var(--accent-neural)] ring-offset-2 ring-offset-[var(--bg-app)]"
      )}
    >
      <Handle
        type="target"
        position={Position.Top}
        className="!h-2 !w-2 !border-[var(--border-strong)] !bg-[var(--bg-surface)]"
      />
      <Handle
        type="target"
        id="retry-in"
        position={Position.Left}
        className="!h-2 !w-2 !border-transparent !bg-transparent"
      />

      <div className="flex items-start justify-between gap-2">
        <div className="min-w-0">
          <div className="truncate font-mono text-sm font-semibold text-[var(--fg-primary)]">
            {step.step_id}
          </div>
          <div className="mt-1 flex items-center gap-1.5 text-xs">
            <span className={cn("size-2 rounded-full", statusDotClass(step.status))} />
            <span
              className={cn(
                "font-medium",
                step.status === "completed"
                  ? "text-[var(--status-ok)]"
                  : isRunning
                    ? "text-[var(--accent-neural)]"
                    : step.status === "failed"
                      ? "text-[var(--status-danger)]"
                      : "text-[var(--fg-secondary)]"
              )}
            >
              {meta.label}
            </span>
            {step.attempt > 1 && (
              <span className="rounded bg-[var(--bg-elevated)] px-1 font-mono text-[10px] text-[var(--fg-secondary)]">
                #{step.attempt}
              </span>
            )}
          </div>
        </div>
        <span className="shrink-0 rounded-md bg-[var(--bg-elevated)] px-2 py-0.5 text-[11px] font-medium text-[var(--fg-secondary)]">
          {step.organ_name}
        </span>
      </div>

      {isVerify && step.verify_command ? (
        <div className="mt-2.5 flex items-center gap-1.5 rounded-lg border border-[var(--border-subtle)] bg-[var(--bg-app)] px-2.5 py-1.5 font-mono text-[11px] text-[var(--fg-primary)]">
          <Terminal className="size-3 shrink-0 text-[var(--fg-muted)]" aria-hidden="true" />
          <span className="truncate" title={step.verify_command}>
            {step.verify_command}
          </span>
        </div>
      ) : (
        <div className="mt-2.5 space-y-1.5">
          <div className="inline-flex items-center gap-1.5 rounded-md bg-[var(--bg-elevated)] px-2 py-0.5 font-mono text-[11px] text-[var(--fg-secondary)]">
            <GitBranch className="size-3 text-[var(--fg-muted)]" aria-hidden="true" />
            <span>{branchTag}</span>
          </div>
          {step.scope_paths.length > 0 && (
            <div className="flex flex-wrap gap-1">
              {step.scope_paths.slice(0, 2).map((p) => (
                <span
                  key={p}
                  className={cn(
                    "inline-flex max-w-full items-center gap-1 rounded-md px-2 py-0.5 font-mono text-[11px]",
                    isWrite
                      ? "bg-[var(--accent-neural-soft)] text-[var(--fg-primary)]"
                      : "bg-[var(--bg-elevated)] text-[var(--fg-secondary)]"
                  )}
                  title={p}
                >
                  {isWrite ? (
                    <Lock className="size-2.5 shrink-0 text-[var(--accent-neural)]" aria-hidden="true" />
                  ) : (
                    <Eye className="size-2.5 shrink-0 text-[var(--fg-muted)]" aria-hidden="true" />
                  )}
                  <span className="truncate">{p}</span>
                </span>
              ))}
              {step.scope_paths.length > 2 && (
                <span className="rounded-md bg-[var(--bg-elevated)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--fg-muted)]">
                  +{step.scope_paths.length - 2}
                </span>
              )}
            </div>
          )}
        </div>
      )}

      {(step.milestone_note || step.detail) && (
        <p className="mt-2.5 line-clamp-2 border-t border-[var(--border-subtle)]/70 pt-2 text-[11px] leading-relaxed text-[var(--fg-secondary)]">
          {step.milestone_note || step.detail}
        </p>
      )}

      <Handle
        type="source"
        position={Position.Bottom}
        className="!h-2 !w-2 !border-[var(--border-strong)] !bg-[var(--bg-surface)]"
      />
      <Handle
        type="source"
        id="retry-out"
        position={Position.Left}
        className="!h-2 !w-2 !border-transparent !bg-transparent"
      />
    </div>
  );
}

function JoinNode({ data }: NodeProps<Node<JoinNodeData>>) {
  return (
    <div
      className={cn(
        "flex items-center gap-2 rounded-xl border bg-[var(--bg-surface)] px-3.5 py-2 text-xs font-medium shadow-2xs",
        data.active
          ? "border-[var(--accent-neural)] text-[var(--fg-primary)]"
          : "border-[var(--border-subtle)] text-[var(--fg-secondary)]"
      )}
    >
      <Handle type="target" position={Position.Top} className="!h-2 !w-2 !border-[var(--border-strong)] !bg-[var(--bg-surface)]" />
      <GitMerge className="size-3.5 text-[var(--accent-neural)]" aria-hidden="true" />
      <span className="font-mono">{data.label}</span>
      <Handle type="source" position={Position.Bottom} className="!h-2 !w-2 !border-[var(--border-strong)] !bg-[var(--bg-surface)]" />
    </div>
  );
}

function ApprovalGateNode({ data }: NodeProps<Node<GateNodeData>>) {
  const waiting = data.status === "waiting_approval";
  const completed = data.status === "completed";
  const rejected = data.status === "rejected";
  const subtitle = waiting
    ? "等待人工确认合并（点击跳转）"
    : completed
      ? "已批准并合入主分支"
      : rejected
        ? "已拒绝合并，主分支未改动"
        : data.requireApproval
          ? "等待验收后触发"
          : "自动合入（无需审批）";

  return (
    <button
      type="button"
      onClick={() => waiting && data.onJumpApproval?.()}
      className={cn(
        "flex min-w-[216px] flex-col items-center gap-0.5 rounded-xl border bg-[var(--bg-surface)] px-4 py-2.5 text-center shadow-2xs transition",
        waiting
          ? "cursor-pointer border-[var(--status-warn)] bg-[var(--accent-neural-soft)]/50 hover:opacity-90"
          : completed
            ? "border-[var(--status-ok)]/50"
            : rejected
              ? "border-[var(--status-danger)]/50"
              : "border-[var(--border-subtle)]"
      )}
    >
      <Handle type="target" position={Position.Top} className="!h-2 !w-2 !border-[var(--border-strong)] !bg-[var(--bg-surface)]" />
      <span className="flex items-center gap-1.5 text-xs font-semibold text-[var(--fg-primary)]">
        <ShieldCheck
          className={cn(
            "size-3.5",
            waiting
              ? "text-[var(--status-warn)]"
              : completed
                ? "text-[var(--status-ok)]"
                : rejected
                  ? "text-[var(--status-danger)]"
                  : "text-[var(--fg-secondary)]"
          )}
          aria-hidden="true"
        />
        脊髓合并审批闸门
      </span>
      <span className="text-[11px] text-[var(--fg-secondary)]">{subtitle}</span>
    </button>
  );
}

const NODE_TYPES = {
  limbStep: LimbStepNode,
  joinNode: JoinNode,
  approvalGate: ApprovalGateNode,
};

export function CerebellumDagCanvas({
  board,
  selectedStepId,
  pulsingStepId,
  onSelectStep,
  onJumpApproval,
}: {
  board: PlanBoardSnapshot;
  selectedStepId: string | null;
  pulsingStepId?: string | null;
  onSelectStep: (stepId: string) => void;
  onJumpApproval?: () => void;
}) {
  const { nodes, edges } = useMemo(() => {
    const steps = mergePlanSteps(board);
    const layers = computeStepLayers(steps);
    const documents = steps.some((step) => step.expected_result === "file");
    const builtNodes: Node[] = [];
    const builtEdges: Edge[] = [];

    const colWidth = 300;
    let currentY = 32;
    let joinCounter = 0;
    const stepPos = new Map<string, { x: number; y: number }>();

    layers.forEach((layer, layerIdx) => {
      // Check if any step in this layer joins >= 2 upstream dependencies
      const joinTargets = layer.filter((s) => s.depends_on.length >= 2);
      const joinNodeByStep = new Map<string, string>();
      if (joinTargets.length > 0) {
        joinTargets.forEach((target, idx) => {
          joinCounter++;
          const joinId = `_join_${joinCounter}`;
          joinNodeByStep.set(target.step_id, joinId);
          const x = (idx - (joinTargets.length - 1) / 2) * colWidth + 160;
          const allParentsDone = target.depends_on.every(
            (dep) => steps.find((s) => s.step_id === dep)?.status === "completed"
          );
          builtNodes.push({
            id: joinId,
            type: "joinNode",
            position: { x, y: currentY },
            data: {
              label: documents ? "汇集上游结果" : `${joinId} 集成合并 (Worktree Merge)`,
              active: allParentsDone && target.status !== "completed",
            },
          });
          for (const dep of target.depends_on) {
            const parent = steps.find((s) => s.step_id === dep);
            builtEdges.push({
              id: `e-${dep}-${joinId}`,
              source: dep,
              target: joinId,
              animated: parent?.status === "running",
              style: {
                stroke: parent?.status === "completed" ? "var(--status-ok)" : "var(--border-strong)",
                strokeWidth: 1.75,
              },
              markerEnd: { type: MarkerType.ArrowClosed, color: "var(--border-strong)" },
            });
          }
        });
        currentY += 86;
      }

      const rowWidth = (layer.length - 1) * colWidth;
      layer.forEach((step, idx) => {
        const x = 160 - rowWidth / 2 + idx * colWidth;
        const y = currentY;
        stepPos.set(step.step_id, { x, y });
        const stepGlobalIndex = steps.findIndex((s) => s.step_id === step.step_id);

        builtNodes.push({
          id: step.step_id,
          type: "limbStep",
          position: { x, y },
          data: {
            step,
            branchTag: documents ? getStepRoleLabel(step).label : shortBranchLabel(step.branch_name, stepGlobalIndex),
            selected: selectedStepId === step.step_id,
            pulsing: pulsingStepId === step.step_id,
            onSelect: onSelectStep,
          },
        });

        const joinId = joinNodeByStep.get(step.step_id);
        if (joinId) {
          builtEdges.push({
            id: `e-${joinId}-${step.step_id}`,
            source: joinId,
            target: step.step_id,
            animated: step.status === "running",
            style: { stroke: "var(--border-strong)", strokeWidth: 1.75 },
            markerEnd: { type: MarkerType.ArrowClosed, color: "var(--border-strong)" },
          });
        } else {
          for (const dep of step.depends_on) {
            const parent = steps.find((s) => s.step_id === dep);
            builtEdges.push({
              id: `e-${dep}-${step.step_id}`,
              source: dep,
              target: step.step_id,
              animated: parent?.status === "running" || step.status === "running",
              style: {
                stroke: parent?.status === "completed" ? "var(--status-ok)" : "var(--border-strong)",
                strokeWidth: 1.75,
              },
              markerEnd: { type: MarkerType.ArrowClosed, color: "var(--border-strong)" },
            });
          }
        }

        if (step.on_failure_retry_step && stepPos.has(step.on_failure_retry_step)) {
          const usedRetries = Math.max(0, step.attempt - 1);
          builtEdges.push({
            id: `retry-${step.step_id}-${step.on_failure_retry_step}`,
            source: step.step_id,
            sourceHandle: "retry-out",
            target: step.on_failure_retry_step,
            targetHandle: "retry-in",
            type: "smoothstep",
            animated: usedRetries > 0 && step.status === "running",
            label: `失败回打 (${usedRetries}/${step.max_retries})`,
            labelStyle: { fontSize: 11, fill: "var(--status-danger)", fontWeight: 500 },
            labelBgStyle: { fill: "var(--status-danger-soft)", rx: 6, ry: 6 },
            labelBgPadding: [6, 4],
            style: {
              stroke: "var(--status-danger)",
              strokeWidth: 1.5,
              strokeDasharray: "5 4",
            },
            markerEnd: { type: MarkerType.ArrowClosed, color: "var(--status-danger)" },
          });
        }
      });

      currentY += layerIdx === layers.length - 1 ? 175 : 210;
    });

    // Terminal spinal approval gate
    const hasWriters = steps.some((s) => !s.read_only && s.expected_result === "code_change");
    if (!documents && steps.length > 0 && (board.require_merge_approval || hasWriters)) {
      const gateId = "__approval_gate__";
      builtNodes.push({
        id: gateId,
        type: "approvalGate",
        position: { x: 180, y: currentY },
        data: {
          status: board.status,
          requireApproval: board.require_merge_approval,
          onJumpApproval,
        },
      });
      const lastLayer = layers[layers.length - 1] ?? [];
      for (const leaf of lastLayer) {
        builtEdges.push({
          id: `e-${leaf.step_id}-${gateId}`,
          source: leaf.step_id,
          target: gateId,
          animated: board.status === "waiting_approval",
          style: {
            stroke: board.status === "completed" ? "var(--status-ok)" : "var(--border-strong)",
            strokeWidth: 1.75,
          },
          markerEnd: { type: MarkerType.ArrowClosed, color: "var(--border-strong)" },
        });
      }
    }

    return { nodes: builtNodes, edges: builtEdges };
  }, [board, selectedStepId, pulsingStepId, onSelectStep, onJumpApproval]);

  return (
    <div className="h-full w-full bg-[var(--bg-app)]">
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={NODE_TYPES}
        fitView
        fitViewOptions={{ padding: 0.22 }}
        minZoom={0.45}
        maxZoom={1.5}
        nodesDraggable={false}
        nodesConnectable={false}
        elementsSelectable
        proOptions={{ hideAttribution: true }}
      >
        <Background variant={BackgroundVariant.Dots} gap={18} size={1} color="var(--border-strong)" />
        <Controls showInteractive={false} position="bottom-left" />
      </ReactFlow>
    </div>
  );
}
