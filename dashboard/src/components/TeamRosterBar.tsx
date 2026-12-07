import { Scale, Users } from "lucide-react";
import type { ActiveMinnowInfo, TeamRoster } from "../types/pipeline";

interface Props {
  roster?: TeamRoster | null;
  activeMinnows: ActiveMinnowInfo[];
}

export function TeamRosterBar({ roster, activeMinnows }: Props) {
  if (!roster) {
    return (
      <div className="rounded-xl border border-dashed border-slate-800 bg-slate-900/40 px-4 py-2.5 text-xs text-slate-400">
        Состав команды ролей будет сформирован динамически сразу после утверждения спецификации (фаза «Кости»).
      </div>
    );
  }

  const activeRoleIds = new Set(activeMinnows.map((m) => m.role_id));

  return (
    <section className="rounded-xl border border-slate-800 bg-slate-900/75 p-3.5">
      <div className="mb-2 flex items-center justify-between text-xs">
        <span className="inline-flex items-center gap-1.5 font-semibold uppercase tracking-wider text-slate-300">
          <Users className="h-3.5 w-3.5 text-indigo-400" />
          Динамический ростер команды (сгенерирован по спеке)
        </span>
        <span className="font-mono text-[11px] text-slate-500">
          spec sha: {roster.generated_from_spec_sha}
        </span>
      </div>

      <div className="flex flex-wrap gap-2">
        {roster.roles.map((role) => {
          const isActive = activeRoleIds.has(role.role_id);
          return (
            <div
              key={role.role_id}
              className={`rounded-lg border px-3 py-1.5 text-xs ${
                isActive
                  ? "border-sky-500/50 bg-sky-500/10 text-sky-100"
                  : "border-slate-800 bg-slate-950/70 text-slate-300"
              }`}
            >
              <div className="flex items-center gap-2">
                <span className="font-medium">{role.title}</span>
                <span className="rounded bg-slate-800 px-1.5 py-0.5 font-mono text-[10px] text-indigo-300">
                  x{role.count}
                </span>
                {role.is_qa && (
                  <span className="rounded bg-teal-500/20 px-1.5 py-0.5 text-[10px] text-teal-300">
                    QA
                  </span>
                )}
              </div>
              <div className="mt-0.5 font-mono text-[10px] text-slate-400">
                {role.model} · модули: {role.assigned_modules.join(", ") || "all"}
              </div>
            </div>
          );
        })}

        {/* Pinned Independent Judge */}
        <div className="rounded-lg border border-violet-500/40 bg-violet-500/10 px-3 py-1.5 text-xs text-violet-100">
          <div className="flex items-center gap-1.5">
            <Scale className="h-3.5 w-3.5 text-violet-300" />
            <span className="font-medium">{roster.judge.title}</span>
            <span className="rounded bg-violet-500/25 px-1.5 py-0.5 text-[10px] text-violet-200">
              ISOLATED
            </span>
          </div>
          <div className="mt-0.5 font-mono text-[10px] text-violet-300/80">
            {roster.judge.model} · только diff + AC-* + логи QA
          </div>
        </div>
      </div>
    </section>
  );
}
