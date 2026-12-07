import { ArrowRightLeft, Cpu, History } from "lucide-react";
import { useState } from "react";
import type { ElephantState } from "../types/pipeline";

interface Props {
  elephant: ElephantState;
}

export function ElephantMonitor({ elephant }: Props) {
  const [showHistory, setShowHistory] = useState(false);

  const ratio = Math.min(100, Math.round((elephant.session_context_tokens / elephant.hard_cap_tokens) * 100));
  const drainRatio = Math.min(
    100,
    Math.round((elephant.soft_drain_tokens / elephant.hard_cap_tokens) * 100),
  );
  const softDrainLabel = `${Math.round(elephant.soft_drain_tokens / 1000)}k`;
  const hardCapLabel = `${Math.round(elephant.hard_cap_tokens / 1000)}k`;
  const isDraining = elephant.phase === "DRAINING" || elephant.session_context_tokens >= elephant.soft_drain_tokens;
  const isRollover = elephant.phase === "ROLLOVER";

  const barColor = isRollover
    ? "bg-purple-500"
    : isDraining
      ? "bg-amber-500"
      : "bg-sky-500";

  const phaseBadge = isRollover
    ? "bg-purple-500/20 text-purple-300 ring-purple-500/40"
    : isDraining
      ? "bg-amber-500/20 text-amber-300 ring-amber-500/40"
      : elephant.phase === "COMPLETED"
        ? "bg-emerald-500/20 text-emerald-300 ring-emerald-500/40"
        : "bg-sky-500/20 text-sky-300 ring-sky-500/40";

  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900/75 p-3.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className="text-lg" aria-hidden="true">🐘</span>
          <div>
            <div className="flex items-center gap-2">
              <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-200">
                Оркестратор (Слон) · Окно #{elephant.window_index}
              </h2>
              <span className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ring-1 ${phaseBadge}`}>
                {elephant.phase}
              </span>
            </div>
            <p className="text-[11px] text-slate-400">
              {isDraining
                ? `Порог ${softDrainLabel} достигнут: новые задачи НЕ выдаются, ждём активных рыбок перед переходом в новый чат/окно.`
                : `Держит только граф и короткие квитанции; при ${softDrainLabel} (до лимита ${hardCapLabel}) планирует переход в новый чат без потери прогресса.`}
            </p>
          </div>
        </div>

        <div className="flex items-center gap-3 text-xs">
          <div className="font-mono text-slate-200">
            {(elephant.session_context_tokens / 1000).toFixed(1)}k /{" "}
            {(elephant.hard_cap_tokens / 1000).toFixed(0)}k tok ({ratio}%)
          </div>
          <button
            type="button"
            onClick={() => setShowHistory((v) => !v)}
            className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-800 px-2 py-1 text-[11px] text-slate-300 hover:bg-slate-700"
          >
            <History className="h-3 w-3" />
            Смен окон: {elephant.rollover_history.length}
          </button>
        </div>
      </div>

      {/* Context progress bar */}
      <div className="relative mt-2.5 h-2 w-full overflow-hidden rounded-full bg-slate-800">
        <div className={`h-full transition-all duration-500 ${barColor}`} style={{ width: `${ratio}%` }} />
        <div
          className="absolute inset-y-0 w-0.5 bg-amber-300/80"
          style={{ left: `${drainRatio}%` }}
          title={`Порог дренажа и перехода в новый чат: ${softDrainLabel}`}
        />
      </div>

      {/* Active Minnows */}
      <div className="mt-2.5 flex flex-wrap items-center gap-2">
        <span className="inline-flex items-center gap-1 text-[11px] font-medium text-slate-400">
          <Cpu className="h-3.5 w-3.5 text-sky-400" />
          Активные рыбки ({elephant.active_minnows.length}):
        </span>
        {elephant.active_minnows.length === 0 ? (
          <span className="text-[11px] text-slate-500">Нет активных воркеров</span>
        ) : (
          elephant.active_minnows.map((m) => (
            <span
              key={m.node_id}
              className="inline-flex items-center gap-1.5 rounded-md border border-sky-500/30 bg-sky-500/10 px-2 py-0.5 text-[11px] text-sky-200"
            >
              <span>🐟 {m.worker_instance}</span>
              <span className="text-slate-400">→</span>
              <span className="font-mono">{m.node_id}</span>
              <span className="rounded bg-slate-900/80 px-1 text-[10px] text-amber-300">
                {m.stage}
              </span>
            </span>
          ))
        )}
      </div>

      {showHistory && elephant.rollover_history.length > 0 && (
        <div className="mt-3 space-y-1.5 border-t border-slate-800 pt-2.5">
          {elephant.rollover_history.map((rec) => (
            <div
              key={rec.window_index}
              className="flex flex-wrap items-center justify-between gap-2 rounded-lg bg-slate-950/70 px-3 py-1.5 text-[11px] text-slate-300"
            >
              <span className="inline-flex items-center gap-1.5 font-medium text-purple-300">
                <ArrowRightLeft className="h-3.5 w-3.5" />
                Окно #{rec.window_index} → #{rec.window_index + 1}
              </span>
              <span className="font-mono text-slate-400">
                {(rec.tokens_at_close / 1000).toFixed(1)}k tok · завершено блоков:{" "}
                {rec.completed_nodes_in_window.join(", ") || "0"}
              </span>
            </div>
          ))}
        </div>
      )}
    </section>
  );
}
