import { useMemo, useState } from "react";
import {
  Background,
  Controls,
  Handle,
  MiniMap,
  Position,
  ReactFlow,
  type Edge,
  type Node,
  type NodeProps,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";
import dagre from "@dagrejs/dagre";
import type { GraphLayer, GraphNode, NodeRuntimeState, NodeStatus } from "../types/pipeline";

interface Props {
  graphNodes: GraphNode[];
  runtimeMap: Record<string, NodeRuntimeState>;
  selectedNodeId: string | null;
  onSelectNode: (nodeId: string) => void;
}

interface CustomNodeData extends Record<string, unknown> {
  node: GraphNode;
  runtime?: NodeRuntimeState;
  selected: boolean;
}

const STATUS_STYLE: Record<NodeStatus, string> = {
  PENDING: "border-slate-700 bg-slate-900/95 text-slate-300",
  AWAITING_APPROVAL: "border-amber-500/60 bg-amber-950/40 text-amber-100",
  IN_PROGRESS: "border-sky-400 bg-sky-950/60 text-sky-50 shadow-[0_0_20px_rgba(56,189,248,0.22)]",
  CHANGES_REQUESTED: "border-orange-500 bg-orange-950/50 text-orange-100",
  DONE: "border-emerald-500/60 bg-emerald-950/40 text-emerald-50",
  BLOCKED: "border-rose-500 bg-rose-950/60 text-rose-100",
};

const LAYER_BADGE: Record<GraphLayer, { label: string; cls: string }> = {
  soul: { label: "ДУША", cls: "bg-fuchsia-500/20 text-fuchsia-300" },
  bones: { label: "КОСТИ", cls: "bg-amber-500/20 text-amber-300" },
  meat: { label: "МЯСО", cls: "bg-sky-500/20 text-sky-300" },
};

function PipelineNodeCard({ data }: NodeProps<Node<CustomNodeData>>) {
  const { node, runtime, selected } = data;
  const status: NodeStatus = runtime?.status ?? "PENDING";
  const layer = LAYER_BADGE[node.layer];

  return (
    <div
      className={`w-[260px] rounded-xl border-2 px-3.5 py-2.5 transition ${
        STATUS_STYLE[status]
      } ${selected ? "ring-2 ring-indigo-400 ring-offset-2 ring-offset-slate-950" : ""}`}
    >
      <Handle type="target" position={Position.Left} className="!bg-slate-400" />
      <div className="flex items-center justify-between gap-1.5">
        <span className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${layer.cls}`}>
          {layer.label}
        </span>
        <span className="font-mono text-[10px] opacity-75">{status}</span>
      </div>
      <div className="mt-1.5 text-sm font-semibold leading-snug">{node.title}</div>
      <div className="mt-1 flex items-center justify-between text-[11px] opacity-80">
        <span className="truncate font-mono">
          {runtime?.worker_instance ?? node.assigned_role ?? node.module_id}
        </span>
        {runtime?.last_score != null && (
          <span className="rounded bg-violet-500/25 px-1.5 py-0.5 font-mono text-[10px] text-violet-200">
            ⚖️ {runtime.last_score}/100
          </span>
        )}
      </div>
      {runtime && runtime.attempt > 0 && (
        <div className="mt-1 text-[10px] opacity-65">Attempt #{runtime.attempt}</div>
      )}
      <Handle type="source" position={Position.Right} className="!bg-slate-400" />
    </div>
  );
}

const nodeTypes = { pipelineNode: PipelineNodeCard };

function layoutDagre(nodes: Node<CustomNodeData>[], edges: Edge[]): Node<CustomNodeData>[] {
  const g = new dagre.graphlib.Graph();
  g.setDefaultEdgeLabel(() => ({}));
  g.setGraph({ rankdir: "LR", nodesep: 42, ranksep: 85 });

  for (const n of nodes) {
    g.setNode(n.id, { width: 264, height: 112 });
  }
  for (const e of edges) {
    g.setEdge(e.source, e.target);
  }
  dagre.layout(g);

  return nodes.map((n) => {
    const pos = g.node(n.id);
    return {
      ...n,
      position: { x: pos.x - 132, y: pos.y - 56 },
    };
  });
}

export function PipelineGraph({
  graphNodes,
  runtimeMap,
  selectedNodeId,
  onSelectNode,
}: Props) {
  const [layerFilter, setLayerFilter] = useState<"all" | GraphLayer>("all");

  const { nodes, edges } = useMemo(() => {
    const visible =
      layerFilter === "all"
        ? graphNodes
        : graphNodes.filter((n) => n.layer === layerFilter);
    const visibleSet = new Set(visible.map((n) => n.id));

    const rfEdges: Edge[] = [];
    for (const n of visible) {
      for (const dep of n.depends_on) {
        if (!visibleSet.has(dep)) continue;
        const targetStatus = runtimeMap[n.id]?.status;
        const isAnimated = targetStatus === "IN_PROGRESS" || targetStatus === "CHANGES_REQUESTED";
        rfEdges.push({
          id: `${dep}->${n.id}`,
          source: dep,
          target: n.id,
          animated: isAnimated,
          style: {
            stroke: isAnimated ? "#38bdf8" : "#475569",
            strokeWidth: isAnimated ? 2.2 : 1.5,
          },
        });
      }
    }

    const rawNodes: Node<CustomNodeData>[] = visible.map((gn) => ({
      id: gn.id,
      type: "pipelineNode",
      position: { x: 0, y: 0 },
      data: {
        node: gn,
        runtime: runtimeMap[gn.id],
        selected: gn.id === selectedNodeId,
      },
    }));

    return {
      nodes: rawNodes.length ? layoutDagre(rawNodes, rfEdges) : [],
      edges: rfEdges,
    };
  }, [graphNodes, runtimeMap, selectedNodeId, layerFilter]);

  return (
    <div className="relative h-[540px] w-full overflow-hidden rounded-xl border border-slate-800 bg-slate-950">
      <div className="absolute left-3 top-3 z-10 flex items-center gap-1 rounded-lg border border-slate-800 bg-slate-900/90 p-1 text-xs backdrop-blur">
        {(["all", "soul", "bones", "meat"] as const).map((key) => (
          <button
            key={key}
            type="button"
            onClick={() => setLayerFilter(key)}
            className={`rounded-md px-2.5 py-1 font-medium transition ${
              layerFilter === key
                ? "bg-indigo-600 text-white"
                : "text-slate-400 hover:text-slate-200"
            }`}
          >
            {key === "all"
              ? "Все слои"
              : key === "soul"
                ? "Душа"
                : key === "bones"
                  ? "Кости"
                  : "Мясо"}
          </button>
        ))}
      </div>

      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodeTypes={nodeTypes}
        fitView
        fitViewOptions={{ padding: 0.2 }}
        onNodeClick={(_, node) => onSelectNode(node.id)}
      >
        <Background color="#1e293b" gap={20} />
        <Controls />
        <MiniMap
          nodeColor={(n) => {
            const rt = (n.data as CustomNodeData | undefined)?.runtime?.status;
            if (rt === "DONE") return "#10b981";
            if (rt === "IN_PROGRESS") return "#38bdf8";
            if (rt === "BLOCKED") return "#f43f5e";
            return "#475569";
          }}
          maskColor="rgba(2, 6, 23, 0.75)"
          style={{ backgroundColor: "#0f172a" }}
        />
      </ReactFlow>
    </div>
  );
}
