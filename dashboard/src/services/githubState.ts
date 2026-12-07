import type {
  DemoBundle,
  JudgeVerdict,
  PipelineEvent,
  PipelineState,
} from "../types/pipeline";

export interface RepoSettings {
  mode: "demo" | "live";
  repo: string; // active owner/repo
  savedRepos: string[]; // list of managed target repos
  stateBranch: string;
  workflowFile: string; // default "app-factory.yml"
  pat: string;
}

const SETTINGS_KEY = "app_factory_dashboard_settings_v1";
const DEFAULT_WORKFLOW_FILE = "app-factory.yml";

export function mergeSavedRepos(existing: string[], repo: string): string[] {
  const clean = repo.trim();
  const dedup = new Set(existing.map((r) => r.trim()).filter(Boolean));
  if (clean) {
    dedup.add(clean);
  }
  return Array.from(dedup);
}

export function loadRepoSettings(): RepoSettings {
  let stored: Partial<RepoSettings> = {};
  try {
    const raw = localStorage.getItem(SETTINGS_KEY);
    if (raw) {
      stored = JSON.parse(raw) as Partial<RepoSettings>;
    }
  } catch {
    // ignore storage errors
  }

  const baseRepo = (stored.repo ?? "").trim();
  let savedRepos = Array.isArray(stored.savedRepos)
    ? mergeSavedRepos(stored.savedRepos, baseRepo)
    : mergeSavedRepos([], baseRepo);

  let mode: "demo" | "live" = stored.mode === "live" && baseRepo ? "live" : "demo";
  let repo = baseRepo;

  // Support ?repo=owner/name deep-link for jumping straight to any managed project
  if (typeof window !== "undefined") {
    const queryRepo = new URLSearchParams(window.location.search).get("repo")?.trim() ?? "";
    if (queryRepo) {
      repo = queryRepo;
      mode = "live";
      savedRepos = mergeSavedRepos(savedRepos, queryRepo);
    }
  }

  return {
    mode,
    repo,
    savedRepos,
    stateBranch: stored.stateBranch?.trim() || "pipeline-state",
    workflowFile: stored.workflowFile?.trim() || DEFAULT_WORKFLOW_FILE,
    pat: stored.pat ?? "",
  };
}

export function saveRepoSettings(settings: RepoSettings): void {
  try {
    const normalized: RepoSettings = {
      ...settings,
      repo: settings.repo.trim(),
      savedRepos: mergeSavedRepos(settings.savedRepos ?? [], settings.repo),
      stateBranch: settings.stateBranch.trim() || "pipeline-state",
      workflowFile: settings.workflowFile.trim() || DEFAULT_WORKFLOW_FILE,
    };
    localStorage.setItem(SETTINGS_KEY, JSON.stringify(normalized));
  } catch {
    // ignore storage errors
  }
}

export async function fetchDemoBundle(): Promise<DemoBundle> {
  const res = await fetch(`./sample-state.json?t=${Date.now()}`);
  if (!res.ok) {
    throw new Error(`Failed to load sample-state.json (${res.status})`);
  }
  return (await res.json()) as DemoBundle;
}

export async function fetchLiveState(settings: RepoSettings): Promise<{
  state: PipelineState;
  events: PipelineEvent[];
}> {
  if (!settings.repo) {
    throw new Error("GitHub repository (owner/repo) is not configured.");
  }
  const baseRaw = `https://raw.githubusercontent.com/${settings.repo}/${settings.stateBranch}`;
  const bust = `t=${Date.now()}`;

  const headers: Record<string, string> = {};
  if (settings.pat) {
    headers["Authorization"] = `Bearer ${settings.pat}`;
  }

  const stateRes = await fetch(`${baseRaw}/state.json?${bust}`, { headers });
  if (!stateRes.ok) {
    throw new Error(
      `Could not load state.json from ${settings.repo}@${settings.stateBranch} (${stateRes.status})`
    );
  }
  const state = (await stateRes.json()) as PipelineState;

  let events: PipelineEvent[] = [];
  const evRes = await fetch(`${baseRaw}/events.jsonl?${bust}`, { headers });
  if (evRes.ok) {
    const text = await evRes.text();
    events = text
      .split("\n")
      .map((l) => l.trim())
      .filter(Boolean)
      .map((l) => JSON.parse(l) as PipelineEvent);
  }
  return { state, events };
}

export async function fetchNodeReviewsLive(
  settings: RepoSettings,
  nodeId: string,
  maxAttempt: number
): Promise<JudgeVerdict[]> {
  if (!settings.repo || maxAttempt < 1) return [];
  const baseRaw = `https://raw.githubusercontent.com/${settings.repo}/${settings.stateBranch}`;
  const headers: Record<string, string> = {};
  if (settings.pat) {
    headers["Authorization"] = `Bearer ${settings.pat}`;
  }
  const verdicts: JudgeVerdict[] = [];
  for (let a = 1; a <= maxAttempt; a++) {
    try {
      const res = await fetch(`${baseRaw}/reviews/${nodeId}-attempt-${a}.json?t=${Date.now()}`, {
        headers,
      });
      if (res.ok) {
        verdicts.push((await res.json()) as JudgeVerdict);
      }
    } catch {
      // ignore missing attempt
    }
  }
  return verdicts;
}

export async function triggerWorkflowAction(
  settings: RepoSettings,
  action: "run-next" | "approve-and-run" | "retry",
  nodeId = ""
): Promise<void> {
  if (!settings.repo || !settings.pat) {
    throw new Error("Укажите GitHub repo и PAT (с правом Actions: Write) в настройках.");
  }
  const wf = settings.workflowFile || DEFAULT_WORKFLOW_FILE;
  const url = `https://api.github.com/repos/${settings.repo}/actions/workflows/${wf}/dispatches`;
  const res = await fetch(url, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${settings.pat}`,
      Accept: "application/vnd.github+json",
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      ref: "main",
      inputs: {
        action,
        node_id: nodeId,
      },
    }),
  });
  if (!res.ok) {
    const errText = await res.text();
    throw new Error(`GitHub Actions dispatch failed (${res.status}): ${errText}`);
  }
}
