import { CheckCircle2, Clock, RefreshCw, Settings, Sparkles } from "lucide-react";
import type { PipelineState } from "../types/pipeline";
import type { RepoSettings } from "../services/githubState";

interface Props {
  state: PipelineState;
  settings: RepoSettings;
  lastRefresh: string;
  onRefresh: () => void;
  onOpenSettings: () => void;
  onSwitchProject: (target: string) => void;
  onApproveSpec: () => void;
  onRunNext: () => void;
}

const STAGES: { key: string; label: string; sub: string }[] = [
  { key: "soul", label: "1. Душа (Spec)", sub: "Capability Map + SPEC" },
  { key: "gate", label: "2. Шлюз", sub: "Утверждение плана" },
  { key: "bones", label: "3. Кости", sub: "Жёсткий граф + Роли" },
  { key: "meat", label: "4. Мясо (Слон)", sub: "Рыбки Gemini в ветках" },
  { key: "judge", label: "5. Сверка", sub: "Zeroshot + Claude" },
  { key: "sync", label: "6. GitHub & ПК", sub: "PR / Теги / Win-Sync" },
];

export function ProcessSwimlane({
  state,
  settings,
  lastRefresh,
  onRefresh,
  onOpenSettings,
  onSwitchProject,
  onApproveSpec,
  onRunNext,
}: Props) {
  const nodes = Object.values(state.nodes);
  const doneCount = nodes.filter((n) => n.status === "DONE").length;
  const totalCount = Math.max(nodes.length, state.graph.nodes.length, 1);
  const pct = Math.round((doneCount / totalCount) * 100);

  const geminiTok =
    (state.token_usage.gemini?.input_tokens ?? 0) +
    (state.token_usage.gemini?.output_tokens ?? 0);
  const claudeTok =
    (state.token_usage.claude?.input_tokens ?? 0) +
    (state.token_usage.claude?.output_tokens ?? 0);

  const activeStageIdx =
    state.phase_label === "completed"
      ? 5
      : state.phase_label === "meat"
        ? state.elephant.active_minnows.some((m) => m.stage === "judge")
          ? 4
          : 3
        : state.bones_ready
          ? 2
          : state.spec_approved
            ? 2
            : 1;

  return (
    <header className="border-b border-slate-800 bg-slate-900/90 px-5 py-3.5 backdrop-blur">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <div className="flex h-9 w-9 items-center justify-center rounded-lg bg-indigo-500/20 text-indigo-300 ring-1 ring-indigo-500/40">
            <Sparkles className="h-5 w-5" />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <h1 className="text-base font-semibold tracking-tight text-slate-100">
                {state.project_name}
              </h1>
              <span
                className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
                  settings.mode === "demo"
                    ? "bg-amber-500/15 text-amber-300 ring-1 ring-amber-500/30"
                    : "bg-emerald-500/15 text-emerald-300 ring-1 ring-emerald-500/30"
                }`}
              >
                {settings.mode === "demo" ? "DEMO MODE" : `LIVE · ${settings.repo}`}
              </span>
            </div>
            <p className="text-xs text-slate-400">
              Готово блоков: <strong className="text-slate-200">{doneCount}</strong> из{" "}
              <strong className="text-slate-200">{totalCount}</strong> ({pct}%) · Обновлено{" "}
              {lastRefresh}
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs">
          <div className="rounded-lg border border-slate-800 bg-slate-950/70 px-3 py-1.5 font-mono">
            <span className="text-sky-400">Gemini:</span> {(geminiTok / 1000).toFixed(1)}k tok
            <span className="mx-2 text-slate-700">|</span>
            <span className="text-violet-400">Claude Judge:</span>{" "}
            {(claudeTok / 1000).toFixed(1)}k tok
          </div>

          <label className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-950/80 px-2.5 py-1 text-slate-300">
            <span className="text-[11px] text-slate-400">Проект:</span>
            <select
              aria-label="Переключение проекта"
              value={settings.mode === "demo" ? "__demo__" : settings.repo}
              onChange={(e) => onSwitchProject(e.target.value)}
              className="max-w-[200px] bg-transparent text-xs font-medium text-slate-100 focus:outline-none"
            >
              <option value="__demo__" className="bg-slate-900 text-slate-100">
                Demo Mode
              </option>
              {settings.savedRepos.map((repo) => (
                <option key={repo} value={repo} className="bg-slate-900 text-slate-100">
                  {repo}
                </option>
              ))}
            </select>
          </label>

          {!state.spec_approved && (
            <button
              type="button"
              onClick={onApproveSpec}
              className="rounded-lg bg-emerald-600 px-3 py-1.5 font-medium text-white hover:bg-emerald-500"
            >
              Approve Spec
            </button>
          )}
          {state.spec_approved && state.phase_label !== "completed" && (
            <button
              type="button"
              onClick={onRunNext}
              className="rounded-lg bg-indigo-600 px-3 py-1.5 font-medium text-white hover:bg-indigo-500"
            >
              Run Next Window
            </button>
          )}

          <button
            type="button"
            onClick={onRefresh}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800/80 px-2.5 py-1.5 text-slate-200 hover:bg-slate-700"
            title="Обновить состояние"
          >
            <RefreshCw className="h-3.5 w-3.5" />
            Обновить
          </button>
          <button
            type="button"
            onClick={onOpenSettings}
            className="inline-flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800/80 px-2.5 py-1.5 text-slate-200 hover:bg-slate-700"
          >
            <Settings className="h-3.5 w-3.5" />
            GitHub / Demo
          </button>
        </div>
      </div>

      {/* Interactive process rail */}
      <div className="mt-3 grid grid-cols-2 gap-2 sm:grid-cols-3 lg:grid-cols-6">
        {STAGES.map((st, idx) => {
          const isDone = idx < activeStageIdx || state.phase_label === "completed";
          const isCurrent = idx === activeStageIdx && state.phase_label !== "completed";
          return (
            <div
              key={st.key}
              className={`flex items-center gap-2 rounded-lg border px-2.5 py-1.5 transition ${
                isCurrent
                  ? "border-indigo-500/60 bg-indigo-500/15 text-indigo-100"
                  : isDone
                    ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-200"
                    : "border-slate-800 bg-slate-950/50 text-slate-500"
              }`}
            >
              {isDone ? (
                <CheckCircle2 className="h-4 w-4 shrink-0 text-emerald-400" />
              ) : (
                <Clock
                  className={`h-4 w-4 shrink-0 ${
                    isCurrent ? "animate-pulse text-indigo-400" : "text-slate-600"
                  }`}
                />
              )}
              <div className="min-w-0">
                <div className="truncate text-xs font-medium">{st.label}</div>
                <div className="truncate text-[10px] opacity-75">{st.sub}</div>
              </div>
            </div>
          );
        })}
      </div>
    </header>
  );
}
