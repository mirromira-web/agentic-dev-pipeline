import { useState } from "react";
import { CheckCircle2, FileText, GitBranch, RotateCcw, Scale, Terminal, X, XCircle } from "lucide-react";
import type { GraphNode, JudgeVerdict, NodeRuntimeState, PipelineEvent } from "../types/pipeline";

interface Props {
  node: GraphNode | null;
  runtime?: NodeRuntimeState;
  reviews: JudgeVerdict[];
  events: PipelineEvent[];
  onClose: () => void;
  onRetry: (nodeId: string) => void;
}

type TabKey = "overview" | "spec" | "judge" | "logs";

export function NodeInspector({
  node,
  runtime,
  reviews,
  events,
  onClose,
  onRetry,
}: Props) {
  const [tab, setTab] = useState<TabKey>("overview");

  if (!node) return null;

  const nodeEvents = events.filter((e) => e.node_id === node.id);

  return (
    <aside className="flex h-[540px] w-full flex-col rounded-xl border border-slate-800 bg-slate-900/95 lg:w-[420px]">
      <div className="flex items-start justify-between border-b border-slate-800 px-4 py-3">
        <div className="min-w-0">
          <div className="font-mono text-[11px] text-indigo-300">{node.id}</div>
          <h3 className="truncate text-sm font-semibold text-slate-100">{node.title}</h3>
        </div>
        <button
          type="button"
          onClick={onClose}
          aria-label="Закрыть инспектор"
          className="rounded-md p-1 text-slate-400 hover:bg-slate-800 hover:text-slate-100"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      {/* Tabs */}
      <div className="grid grid-cols-4 border-b border-slate-800 text-xs">
        {(
          [
            ["overview", "Обзор"],
            ["spec", "Спека / AC"],
            ["judge", "Судья"],
            ["logs", "Логи"],
          ] as const
        ).map(([key, label]) => (
          <button
            key={key}
            type="button"
            onClick={() => setTab(key)}
            className={`border-b-2 py-2 font-medium transition ${
              tab === key
                ? "border-indigo-500 text-indigo-300"
                : "border-transparent text-slate-400 hover:text-slate-200"
            }`}
          >
            {label}
          </button>
        ))}
      </div>

      <div className="flex-1 overflow-y-auto p-4 text-xs text-slate-300">
        {tab === "overview" && (
          <div className="space-y-3">
            <p className="leading-relaxed text-slate-300">{node.description}</p>
            <div className="grid grid-cols-2 gap-2 rounded-lg bg-slate-950/70 p-3">
              <div>
                <div className="text-[10px] uppercase text-slate-500">Статус</div>
                <div className="font-mono font-semibold text-slate-100">
                  {runtime?.status ?? "PENDING"}
                </div>
              </div>
              <div>
                <div className="text-[10px] uppercase text-slate-500">Роль / Воркер</div>
                <div className="font-mono text-sky-300">
                  {runtime?.worker_instance ?? node.assigned_role ?? "-"}
                </div>
              </div>
              <div>
                <div className="text-[10px] uppercase text-slate-500">Попытка</div>
                <div className="font-mono">{runtime?.attempt ?? 0}</div>
              </div>
              <div>
                <div className="text-[10px] uppercase text-slate-500">Оценка Claude</div>
                <div className="font-mono text-violet-300">
                  {runtime?.last_score != null ? `${runtime.last_score}/100` : "—"}
                </div>
              </div>
            </div>

            {runtime?.branch && (
              <div className="flex items-center gap-2 rounded-lg border border-slate-800 bg-slate-950/70 px-3 py-2 font-mono text-[11px]">
                <GitBranch className="h-3.5 w-3.5 text-emerald-400" />
                <span>{runtime.branch}</span>
                {runtime.tag && (
                  <span className="ml-auto rounded bg-emerald-500/15 px-1.5 py-0.5 text-emerald-300">
                    {runtime.tag}
                  </span>
                )}
              </div>
            )}

            <div>
              <div className="mb-1 text-[11px] font-semibold text-slate-400">Зависимости (DAG):</div>
              <div className="flex flex-wrap gap-1.5">
                {node.depends_on.length ? (
                  node.depends_on.map((d) => (
                    <span key={d} className="rounded bg-slate-800 px-2 py-0.5 font-mono text-[11px]">
                      {d}
                    </span>
                  ))
                ) : (
                  <span className="text-slate-500">Корневой узел</span>
                )}
              </div>
            </div>

            {(runtime?.status === "BLOCKED" || runtime?.status === "CHANGES_REQUESTED") && (
              <button
                type="button"
                onClick={() => onRetry(node.id)}
                className="inline-flex w-full items-center justify-center gap-1.5 rounded-lg bg-amber-600 px-3 py-2 font-medium text-white hover:bg-amber-500"
              >
                <RotateCcw className="h-3.5 w-3.5" />
                Перезапустить блок (Retry)
              </button>
            )}
          </div>
        )}

        {tab === "spec" && (
          <div className="space-y-3">
            <div className="flex items-center gap-1.5 text-slate-400">
              <FileText className="h-3.5 w-3.5" />
              <span>Команда проверки:</span>
              <code className="rounded bg-slate-950 px-1.5 py-0.5 text-sky-300">
                {node.verify_cmd}
              </code>
            </div>
            <div className="space-y-2">
              <div className="font-semibold text-slate-200">Критерии приёмки (AC-*):</div>
              {node.acceptance_criteria.map((ac) => (
                <div key={ac.id} className="rounded-lg border border-slate-800 bg-slate-950/70 p-2.5">
                  <div className="font-mono text-[11px] font-semibold text-indigo-300">{ac.id}</div>
                  <div className="mt-0.5 text-slate-200">{ac.statement}</div>
                  <div className="mt-1 font-mono text-[10px] text-slate-400">Check: {ac.check}</div>
                </div>
              ))}
            </div>
            <div>
              <div className="mb-1 font-semibold text-slate-200">Артефакты:</div>
              <ul className="space-y-1 font-mono text-[11px] text-slate-400">
                {node.artifact_paths.map((p) => (
                  <li key={p}>• {p}</li>
                ))}
              </ul>
            </div>
          </div>
        )}

        {tab === "judge" && (
          <div className="space-y-3">
            {reviews.length === 0 ? (
              <div className="rounded-lg border border-dashed border-slate-800 p-4 text-center text-slate-500">
                <Scale className="mx-auto mb-1.5 h-5 w-5" />
                Этот узел ещё не проходил проверку Zeroshot / Claude Judge.
              </div>
            ) : (
              reviews.map((rev) => (
                <div
                  key={rev.attempt}
                  className="rounded-lg border border-slate-800 bg-slate-950/70 p-3 space-y-2"
                >
                  <div className="flex items-center justify-between">
                    <span className="font-semibold text-slate-200">
                      Attempt #{rev.attempt} · {rev.verifier_engine}
                    </span>
                    <span
                      className={`rounded px-2 py-0.5 font-mono text-[10px] font-semibold ${
                        rev.verdict === "APPROVE"
                          ? "bg-emerald-500/20 text-emerald-300"
                          : "bg-orange-500/20 text-orange-300"
                      }`}
                    >
                      {rev.verdict} ({rev.score}/100)
                    </span>
                  </div>
                  <p className="text-slate-300">{rev.summary}</p>
                  {rev.criteria_results.map((cr) => (
                    <div key={cr.id} className="flex items-start gap-1.5 text-[11px]">
                      {cr.passed ? (
                        <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-400" />
                      ) : (
                        <XCircle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-rose-400" />
                      )}
                      <div>
                        <span className="font-mono font-semibold">{cr.id}:</span> {cr.evidence}
                      </div>
                    </div>
                  ))}
                  {rev.blocking_issues.length > 0 && (
                    <div className="rounded bg-rose-500/10 p-2 text-[11px] text-rose-200">
                      <strong>Замечания:</strong> {rev.blocking_issues.join("; ")}
                    </div>
                  )}
                </div>
              ))
            )}
          </div>
        )}

        {tab === "logs" && (
          <div className="space-y-2 font-mono text-[11px]">
            {nodeEvents.length === 0 ? (
              <div className="text-slate-500">
                <Terminal className="mb-1 inline h-3.5 w-3.5" /> Событий по этому узлу пока нет.
              </div>
            ) : (
              nodeEvents.map((ev, i) => (
                <div key={i} className="rounded border border-slate-800 bg-slate-950/80 p-2">
                  <div className="flex justify-between text-[10px] text-slate-500">
                    <span>{ev.event_type}</span>
                    <span>W#{ev.window_index}</span>
                  </div>
                  <div className="mt-0.5 text-slate-200">{ev.message}</div>
                </div>
              ))
            )}
          </div>
        )}
      </div>
    </aside>
  );
}
