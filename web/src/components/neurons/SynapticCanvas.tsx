import { useEffect, useMemo } from "react";
import dagre from "@dagrejs/dagre";
import {
  Background,
  BackgroundVariant,
  BaseEdge,
  Controls,
  EdgeLabelRenderer,
  Handle,
  Position,
  ReactFlow,
  getBezierPath,
  useEdgesState,
  useNodesState,
  type Edge,
  type EdgeProps,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import { Brain, Cpu, Sparkles, Users } from "lucide-react";
import type { Neuron, Synapse } from "@/types/neural";
import { cn } from "@/lib/utils";

interface NeuronNodeData extends Record<string, unknown> {
  neuron: Neuron;
  isSelected: boolean;
  litEnergy: number | null;
  isDimmed: boolean;
  isExpiredOnly: boolean;
}

interface SynapseEdgeData extends Record<string, unknown> {
  synapse: Synapse;
  isTraversed: boolean;
  isDimmed: boolean;
}

const NODE_WIDTH = 216;
const NODE_HEIGHT = 86;

function NeuronCardNode({ data }: NodeProps<Node<NeuronNodeData>>) {
  const { neuron, isSelected, litEnergy, isDimmed, isExpiredOnly } = data;
  const isLit = litEnergy !== null && litEnergy > 0;
  const pct = isLit ? Math.min(100, Math.round(litEnergy * 100)) : 0;

  const typeLabel =
    neuron.neuron_type === "concept"
      ? "主题概念"
      : neuron.neuron_type === "habit"
      ? "长期偏好"
      : neuron.neuron_type === "organ"
      ? "手脚专员"
      : "协作同伴";

  const surfaceTone = isSelected
    ? "border-2 border-[var(--accent-primary)] bg-[var(--bg-sidebar)] shadow-[var(--shadow-dock)]"
    : isLit
    ? "border-2 border-[var(--accent-primary-container)] bg-[var(--bg-surface)] ring-2 ring-[var(--accent-primary)]/15"
    : neuron.neuron_type === "habit"
    ? "border border-[var(--accent-primary-container)]/75 bg-[var(--bg-surface-variant)]/55 hover:border-[var(--accent-primary)]"
    : neuron.neuron_type === "organ"
    ? "border border-[var(--status-ok)]/55 bg-[var(--bg-surface)] hover:border-[var(--status-ok)]"
    : "border border-[var(--border-subtle)] bg-[var(--bg-surface)] hover:border-[var(--border-strong)]";

  return (
    <div
      className={cn(
        "w-[216px] rounded-xl px-3.5 py-2.5 text-left transition-all duration-150",
        surfaceTone,
        isDimmed ? "opacity-25" : isExpiredOnly ? "opacity-55" : "opacity-100"
      )}
    >
      <Handle
        type="target"
        position={Position.Left}
        className="!h-2 !w-2 !border-none !bg-[var(--border-strong)]"
      />

      <div className="flex items-center justify-between gap-1.5 text-[11px]">
        <span
          className={cn(
            "inline-flex items-center gap-1 font-medium",
            neuron.neuron_type === "organ"
              ? "text-[var(--status-ok)]"
              : neuron.neuron_type === "habit"
              ? "text-[var(--accent-on-primary-container)] dark:text-[var(--accent-neural-ink)]"
              : neuron.neuron_type === "concept"
              ? "text-[var(--accent-tertiary)]"
              : "text-[var(--fg-secondary)]"
          )}
        >
          {neuron.neuron_type === "organ" ? (
            <Cpu className="h-3 w-3" />
          ) : neuron.neuron_type === "habit" ? (
            <Sparkles className="h-3 w-3" />
          ) : neuron.neuron_type === "peer" ? (
            <Users className="h-3 w-3" />
          ) : (
            <Brain className="h-3 w-3" />
          )}
          <span>{typeLabel}</span>
          {isSelected && <span className="text-[var(--accent-primary)]">· 已选中</span>}
        </span>
        <span className="font-mono tabular-nums text-[var(--fg-muted)]">
          {isLit ? (
            <span className="font-semibold text-[var(--accent-primary)]">
              ⚡ {pct}%
            </span>
          ) : (
            `${neuron.activation_count}x`
          )}
        </span>
      </div>

      <div className="mt-1 truncate text-[13px] font-semibold text-[var(--fg-primary)]">
        {neuron.title}
      </div>

      <div className="mt-0.5 truncate text-[11px] text-[var(--fg-secondary)]">
        {neuron.core_summary}
      </div>

      <Handle
        type="source"
        position={Position.Right}
        className="!h-2 !w-2 !border-none !bg-[var(--border-strong)]"
      />
    </div>
  );
}

function SynapseCustomEdge({
  id,
  sourceX,
  sourceY,
  targetX,
  targetY,
  sourcePosition,
  targetPosition,
  data,
}: EdgeProps<Edge<SynapseEdgeData>>) {
  const [edgePath, labelX, labelY] = getBezierPath({
    sourceX,
    sourceY,
    sourcePosition,
    targetX,
    targetY,
    targetPosition,
  });

  const syn = data?.synapse;
  const isTraversed = Boolean(data?.isTraversed);
  const isDimmed = Boolean(data?.isDimmed);
  const status = syn?.status ?? "active";
  const weight = syn?.weight ?? 0.5;

  const strokeColor =
    status === "expired"
      ? "var(--fg-muted)"
      : status === "trial" || isTraversed
      ? "var(--status-warn)"
      : "var(--status-ok)";

  const strokeWidth =
    status === "expired"
      ? 1.2
      : isTraversed
      ? 2.5
      : Math.max(1.6, weight * 2.6);

  return (
    <>
      <BaseEdge
        id={id}
        path={edgePath}
        className={cn(
          status === "trial" || isTraversed ? "synapse-animated-dash" : ""
        )}
        style={{
          stroke: strokeColor,
          strokeWidth,
          strokeDasharray:
            status === "expired"
              ? "2 4"
              : status === "trial"
              ? "5 4"
              : undefined,
          opacity: isDimmed ? 0.16 : status === "expired" ? 0.35 : 0.88,
        }}
      />
      {!isDimmed && syn && (
        <EdgeLabelRenderer>
          <div
            style={{
              position: "absolute",
              transform: `translate(-50%, -50%) translate(${labelX}px,${labelY}px)`,
              pointerEvents: "none",
            }}
            className={cn(
              "rounded-full px-2 py-0.5 font-mono text-[10px] font-medium leading-none tabular-nums",
              status === "trial"
                ? "bg-[var(--status-warn-soft)] text-[var(--status-warn-ink)]"
                : status === "expired"
                ? "border border-[var(--border-subtle)] bg-[var(--bg-sidebar)] text-[var(--fg-muted)] line-through opacity-75"
                : "bg-[var(--status-ok-soft)] text-[var(--status-ok-ink)]"
            )}
          >
            {status === "trial"
              ? `试用 ${weight.toFixed(2)}`
              : `正式 ${weight.toFixed(2)}`}
          </div>
        </EdgeLabelRenderer>
      )}
    </>
  );
}

const nodeTypes = { neuronCard: NeuronCardNode };
const edgeTypes = { synapseEdge: SynapseCustomEdge };

function computeDagreLayout(
  neurons: Neuron[],
  synapses: Synapse[],
  selectedId: string | null,
  litMap: Map<string, number>,
  traversedSet: Set<string>,
  typeFilter: string
): { nodes: Node<NeuronNodeData>[]; edges: Edge<SynapseEdgeData>[] } {
  const g = new dagre.graphlib.Graph();
  g.setDefaultEdgeLabel(() => ({}));
  g.setGraph({
    rankdir: "LR",
    nodesep: 38,
    ranksep: 96,
    marginx: 28,
    marginy: 28,
  });

  // Sort neurons by biological flow: concept -> habit -> organ -> peer
  const rankOrder: Record<string, number> = {
    concept: 0,
    habit: 1,
    organ: 2,
    peer: 3,
  };
  const sortedNeurons = [...neurons].sort(
    (a, b) =>
      (rankOrder[a.neuron_type] ?? 9) - (rankOrder[b.neuron_type] ?? 9) ||
      b.activation_count - a.activation_count
  );

  const validIds = new Set(sortedNeurons.map((n) => n.neuron_id));
  for (const n of sortedNeurons) {
    g.setNode(n.neuron_id, { width: NODE_WIDTH, height: NODE_HEIGHT });
  }

  const validSynapses = synapses.filter(
    (s) => validIds.has(s.from_id) && validIds.has(s.to_id)
  );
  for (const s of validSynapses) {
    g.setEdge(s.from_id, s.to_id);
  }

  dagre.layout(g);

  // Determine habits whose all incoming synapses are expired
  const incomingByTarget = new Map<string, Synapse[]>();
  for (const s of validSynapses) {
    const arr = incomingByTarget.get(s.to_id) ?? [];
    arr.push(s);
    incomingByTarget.set(s.to_id, arr);
  }

  const neuronById = new Map(sortedNeurons.map((n) => [n.neuron_id, n]));

  const nodes: Node<NeuronNodeData>[] = sortedNeurons.map((n) => {
    const pos = g.node(n.neuron_id);
    const incoming = incomingByTarget.get(n.neuron_id) ?? [];
    const isExpiredOnly =
      n.neuron_type === "habit" &&
      incoming.length > 0 &&
      incoming.every((e) => e.status === "expired");
    const isDimmed = typeFilter !== "all" && n.neuron_type !== typeFilter;

    return {
      id: n.neuron_id,
      type: "neuronCard",
      position: {
        x: (pos?.x ?? 0) - NODE_WIDTH / 2,
        y: (pos?.y ?? 0) - NODE_HEIGHT / 2,
      },
      data: {
        neuron: n,
        isSelected: selectedId === n.neuron_id,
        litEnergy: litMap.get(n.neuron_id) ?? null,
        isDimmed,
        isExpiredOnly,
      },
    };
  });

  const edges: Edge<SynapseEdgeData>[] = validSynapses.map((s) => {
    const srcNeuron = neuronById.get(s.from_id);
    const dstNeuron = neuronById.get(s.to_id);
    const isDimmed =
      typeFilter !== "all" &&
      srcNeuron?.neuron_type !== typeFilter &&
      dstNeuron?.neuron_type !== typeFilter;

    return {
      id: s.edge_id,
      source: s.from_id,
      target: s.to_id,
      type: "synapseEdge",
      data: {
        synapse: s,
        isTraversed: traversedSet.has(s.edge_id),
        isDimmed,
      },
    };
  });

  return { nodes, edges };
}

export function SynapticCanvas({
  neurons,
  synapses,
  selectedNeuronId,
  onSelectNeuron,
  litMap,
  traversedSet,
  typeFilter,
}: {
  neurons: Neuron[];
  synapses: Synapse[];
  selectedNeuronId: string | null;
  onSelectNeuron: (neuronId: string) => void;
  litMap: Map<string, number>;
  traversedSet: Set<string>;
  typeFilter: string;
}) {
  const layouted = useMemo(
    () =>
      computeDagreLayout(
        neurons,
        synapses,
        selectedNeuronId,
        litMap,
        traversedSet,
        typeFilter
      ),
    [neurons, synapses, selectedNeuronId, litMap, traversedSet, typeFilter]
  );

  const [nodes, setNodes, onNodesChange] = useNodesState(layouted.nodes);
  const [edges, setEdges, onEdgesChange] = useEdgesState(layouted.edges);

  useEffect(() => {
    setNodes(layouted.nodes);
    setEdges(layouted.edges);
  }, [layouted, setNodes, setEdges]);

  return (
    <div className="relative h-[calc(100vh-320px)] min-h-[480px] w-full overflow-hidden rounded-2xl border border-[var(--border-subtle)] bg-[var(--bg-surface)] shadow-[var(--shadow-card)]">
      <ReactFlow
        nodes={nodes}
        edges={edges}
        onNodesChange={onNodesChange}
        onEdgesChange={onEdgesChange}
        nodeTypes={nodeTypes}
        edgeTypes={edgeTypes}
        onNodeClick={(_, node) => onSelectNeuron(node.id)}
        fitView
        fitViewOptions={{ padding: 0.2 }}
        minZoom={0.35}
        maxZoom={1.6}
        nodesConnectable={false}
        elementsSelectable
      >
        <Background
          variant={BackgroundVariant.Dots}
          gap={22}
          size={1}
          color="var(--border-strong)"
        />
        <Controls showInteractive={false} />
      </ReactFlow>
      <div className="pointer-events-none absolute bottom-3 right-3.5 rounded-full border border-[var(--border-subtle)] bg-[var(--bg-sidebar)]/90 px-2.5 py-1 font-mono text-[11px] text-[var(--fg-muted)]">
        点击节点查看详情
      </div>
    </div>
  );
}
