export type GraphLayer = "soul" | "bones" | "meat";

export type NodeStatus =
  | "PENDING"
  | "AWAITING_APPROVAL"
  | "IN_PROGRESS"
  | "CHANGES_REQUESTED"
  | "DONE"
  | "BLOCKED";

export type OrchestratorPhase =
  | "IDLE"
  | "AWAITING_APPROVAL"
  | "DISPATCHING"
  | "DRAINING"
  | "ROLLOVER"
  | "COMPLETED";

export type VerdictType = "APPROVE" | "CHANGES_REQUESTED" | "ESCALATE";

export interface AcceptanceCriterion {
  id: string;
  statement: string;
  check: string;
  manual?: boolean;
}

export interface GraphNode {
  id: string;
  title: string;
  layer: GraphLayer;
  module_id: string;
  description: string;
  depends_on: string[];
  assigned_role?: string | null;
  artifact_paths: string[];
  verify_cmd: string;
  acceptance_criteria: AcceptanceCriterion[];
}

export interface ProjectGraph {
  project_name: string;
  version: string;
  nodes: GraphNode[];
}

export interface DynamicRoleDef {
  role_id: string;
  title: string;
  provider: "google";
  model: string;
  count: number;
  assigned_modules: string[];
  assigned_nodes: string[];
  allowed_paths: string[];
  prompt_file: string;
  is_qa: boolean;
}

export interface JudgeRoleDef {
  role_id: string;
  title: string;
  provider: "anthropic";
  model: string;
  isolated_context: true;
}

export interface TeamRoster {
  generated_from_spec_sha: string;
  roles: DynamicRoleDef[];
  judge: JudgeRoleDef;
}

export interface RolloverRecord {
  window_index: number;
  closed_at: string;
  tokens_at_drain: number;
  tokens_at_close: number;
  completed_nodes_in_window: string[];
  reason: string;
}

export interface ActiveMinnowInfo {
  node_id: string;
  role_id: string;
  worker_instance: string;
  started_at: string;
  stage: string;
}

export interface ElephantState {
  window_index: number;
  phase: OrchestratorPhase;
  session_context_tokens: number;
  soft_drain_tokens: number;
  hard_cap_tokens: number;
  active_minnows: ActiveMinnowInfo[];
  rollover_history: RolloverRecord[];
}

export interface NodeRuntimeState {
  node_id: string;
  status: NodeStatus;
  active_role?: string | null;
  worker_instance?: string | null;
  attempt: number;
  branch?: string | null;
  pr_url?: string | null;
  tag?: string | null;
  last_verdict?: VerdictType | null;
  last_score?: number | null;
  started_at?: string | null;
  updated_at: string;
  error?: string | null;
}

export interface CriterionResult {
  id: string;
  passed: boolean;
  evidence: string;
}

export interface JudgeVerdict {
  verdict: VerdictType;
  score: number;
  summary: string;
  criteria_results: CriterionResult[];
  blocking_issues: string[];
  suggestions: string[];
  verifier_engine: string;
  model: string;
  attempt: number;
}

export interface PipelineEvent {
  ts: string;
  level: "info" | "warn" | "error" | "success";
  window_index: number;
  node_id?: string | null;
  role?: string | null;
  event_type: string;
  message: string;
}

export interface ProviderTokens {
  input_tokens: number;
  output_tokens: number;
}

export interface PipelineState {
  project_name: string;
  phase_label: "soul" | "bones" | "meat" | "completed";
  spec_approved: boolean;
  bones_ready: boolean;
  graph: ProjectGraph;
  roster?: TeamRoster | null;
  elephant: ElephantState;
  nodes: Record<string, NodeRuntimeState>;
  token_usage: Record<string, ProviderTokens>;
  updated_at: string;
}

export interface DemoBundle {
  state: PipelineState;
  events: PipelineEvent[];
  reviews: Record<string, JudgeVerdict[]>;
}
