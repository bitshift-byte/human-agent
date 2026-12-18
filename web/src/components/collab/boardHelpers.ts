import type { PlanBoardSnapshot, PlanStepRecord, PlanStepSpec } from "@/types/neural";

export type BadgeTone = "neutral" | "neural" | "ok" | "warn" | "danger";

export const BOARD_STATUS_META: Record<string, { label: string; tone: BadgeTone }> = {
  pending: { label: "排队中", tone: "neutral" },
  running: { label: "执行中", tone: "neural" },
  waiting_approval: { label: "待你确认", tone: "warn" },
  completed: { label: "已完成", tone: "ok" },
  failed: { label: "未通过", tone: "danger" },
  needs_input: { label: "等你补充", tone: "warn" },
  interrupted: { label: "已中断", tone: "warn" },
  rejected: { label: "未合并", tone: "danger" },
};

export function getStepRoleLabel(step: Pick<MergedStep, "read_only" | "expected_result">): {
  label: string;
  isWrite: boolean;
} {
  if (!step.read_only && step.expected_result === "code_change") {
    return { label: "修改代码", isWrite: true };
  }
  if (!step.read_only && step.expected_result === "file") {
    return { label: "交付文件", isWrite: true };
  }
  if (step.expected_result === "verify") {
    return { label: "测试验证", isWrite: false };
  }
  return { label: "只读调研", isWrite: false };
}

export function formatPlanTitle(userRequest: string, planId: string): string {
  const cleaned = userRequest.trim().replace(/\s+/g, " ");
  if (!cleaned) return `协作任务 ${planId.slice(-6)}`;
  return cleaned.length > 48 ? `${cleaned.slice(0, 48)}…` : cleaned;
}

export function getBoardStatusMeta(status: string): { label: string; tone: BadgeTone } {
  return BOARD_STATUS_META[status] ?? { label: status || "未知", tone: "neutral" };
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  return `${(bytes / 1024).toFixed(1)} KB`;
}

export function estimateTokens(text: string): number {
  if (!text) return 0;
  // Approximate CJK + ASCII token count for projection telemetry
  let cjk = 0;
  for (let i = 0; i < text.length; i++) {
    if (text.charCodeAt(i) > 0x7f) cjk++;
  }
  const ascii = text.length - cjk;
  return Math.max(1, Math.round(cjk * 0.7 + ascii * 0.28));
}

export interface MergedStep {
  step_id: string;
  organ_id: string;
  organ_name: string;
  status: string;
  instruction: string;
  depends_on: string[];
  scope_paths: string[];
  source_needed: string | null;
  expected_result: string;
  verify_command: string | null;
  on_failure_retry_step: string | null;
  max_retries: number;
  read_only: boolean;
  worktree_path: string | null;
  branch_name: string | null;
  milestone_note: string;
  detail: string;
  attempt: number;
  artifact_paths: string[];
  updated_at: string;
}

export function mergePlanSteps(board: PlanBoardSnapshot): MergedStep[] {
  const specsById = new Map<string, PlanStepSpec>(board.step_specs.map((s) => [s.step_id, s]));
  const recordsById = new Map<string, PlanStepRecord>(board.steps.map((s) => [s.step_id, s]));
  const orderedIds: string[] = [];
  for (const spec of board.step_specs) {
    if (!orderedIds.includes(spec.step_id)) orderedIds.push(spec.step_id);
  }
  for (const rec of board.steps) {
    if (!orderedIds.includes(rec.step_id)) orderedIds.push(rec.step_id);
  }
  return orderedIds.map((stepId) => {
    const spec = specsById.get(stepId);
    const rec = recordsById.get(stepId);
    return {
      step_id: stepId,
      organ_id: rec?.organ_id ?? spec?.organ_id ?? "",
      organ_name: rec?.organ_name ?? spec?.organ_name ?? rec?.organ_id ?? spec?.organ_id ?? stepId,
      status: rec?.status ?? "pending",
      instruction: spec?.instruction ?? "",
      depends_on: spec?.depends_on ?? [],
      scope_paths: (rec?.scope_paths?.length ? rec.scope_paths : spec?.scope_paths) ?? [],
      expected_result: spec?.expected_result ?? "code_change",
      source_needed: spec?.source_needed ?? null,
      verify_command: spec?.verify_command ?? null,
      on_failure_retry_step: spec?.on_failure_retry_step ?? null,
      max_retries: spec?.max_retries ?? 1,
      read_only: spec?.read_only ?? false,
      worktree_path: rec?.worktree_path ?? null,
      branch_name: rec?.branch_name ?? null,
      milestone_note: rec?.milestone_note ?? "",
      detail: rec?.detail ?? "",
      attempt: rec?.attempt ?? 0,
      artifact_paths: rec?.artifact_paths ?? [],
      updated_at: rec?.updated_at ?? "",
    };
  });
}

export function computeStepLayers(steps: MergedStep[]): MergedStep[][] {
  const byId = new Map(steps.map((s) => [s.step_id, s]));
  const depth = new Map<string, number>();

  const getDepth = (id: string, visiting = new Set<string>()): number => {
    const cached = depth.get(id);
    if (cached !== undefined) return cached;
    if (visiting.has(id)) return 0;
    visiting.add(id);
    const step = byId.get(id);
    if (!step || step.depends_on.length === 0) {
      depth.set(id, 0);
      return 0;
    }
    const maxParent = Math.max(
      ...step.depends_on.map((dep) => (byId.has(dep) ? getDepth(dep, visiting) + 1 : 0))
    );
    depth.set(id, maxParent);
    return maxParent;
  };

  for (const s of steps) getDepth(s.step_id);
  const maxLayer = Math.max(0, ...Array.from(depth.values()));
  const layers: MergedStep[][] = Array.from({ length: maxLayer + 1 }, () => []);
  for (const s of steps) {
    layers[depth.get(s.step_id) ?? 0].push(s);
  }
  return layers.filter((layer) => layer.length > 0);
}

export function shortBranchLabel(branchName: string | null, index: number): string {
  if (!branchName) return `wt-${String.fromCharCode(97 + (index % 26))}`;
  const parts = branchName.split("/");
  return parts[parts.length - 1] || branchName;
}

export function scopePathsOverlap(a: string, b: string): boolean {
  const norm = (p: string) => p.replace(/^\/+|\/+$/g, "");
  const pa = norm(a);
  const pb = norm(b);
  if (!pa || !pb) return false;
  return pa === pb || pa.startsWith(`${pb}/`) || pb.startsWith(`${pa}/`);
}

export function countParallelScopeOverlaps(steps: MergedStep[]): number {
  const writers = steps.filter((s) => getStepRoleLabel(s).isWrite);
  const layers = computeStepLayers(steps);
  const layerOf = new Map<string, number>();
  layers.forEach((group, idx) => group.forEach((s) => layerOf.set(s.step_id, idx)));
  let overlaps = 0;
  for (let i = 0; i < writers.length; i++) {
    for (let j = i + 1; j < writers.length; j++) {
      const a = writers[i];
      const b = writers[j];
      if (a.depends_on.includes(b.step_id) || b.depends_on.includes(a.step_id)) continue;
      if (layerOf.get(a.step_id) !== layerOf.get(b.step_id)) continue;
      if (a.scope_paths.some((pa) => b.scope_paths.some((pb) => scopePathsOverlap(pa, pb)))) {
        overlaps++;
      }
    }
  }
  return overlaps;
}
