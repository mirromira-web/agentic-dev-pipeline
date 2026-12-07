import { useCallback, useEffect, useRef, useState } from "react";
import { ElephantMonitor } from "./components/ElephantMonitor";
import { NodeInspector } from "./components/NodeInspector";
import { PipelineGraph } from "./components/PipelineGraph";
import { ProcessSwimlane } from "./components/ProcessSwimlane";
import { TeamRosterBar } from "./components/TeamRosterBar";
import {
  fetchDemoBundle,
  fetchLiveState,
  fetchNodeReviewsLive,
  loadRepoSettings,
  mergeSavedRepos,
  saveRepoSettings,
  triggerWorkflowAction,
  type RepoSettings,
} from "./services/githubState";
import type { JudgeVerdict, PipelineEvent, PipelineState } from "./types/pipeline";

export function App() {
  const [settings, setSettings] = useState<RepoSettings>(() => loadRepoSettings());
  const [state, setState] = useState<PipelineState | null>(null);
  const [events, setEvents] = useState<PipelineEvent[]>([]);
  const [demoReviews, setDemoReviews] = useState<Record<string, JudgeVerdict[]>>({});
  const [liveReviews, setLiveReviews] = useState<Record<string, JudgeVerdict[]>>({});
  const [selectedNodeId, setSelectedNodeId] = useState<string | null>(null);
  const [lastRefresh, setLastRefresh] = useState<string>("—");
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const dialogRef = useRef<HTMLDialogElement | null>(null);
  const [draftSettings, setDraftSettings] = useState<RepoSettings>(settings);

  const loadAll = useCallback(async () => {
    try {
      setErrorMsg(null);
      if (settings.mode === "demo") {
        const bundle = await fetchDemoBundle();
        setState(bundle.state);
        setEvents(bundle.events);
        setDemoReviews(bundle.reviews);
        setSelectedNodeId((prev) => prev ?? bundle.state.graph.nodes[0]?.id ?? null);
      } else {
        const live = await fetchLiveState(settings);
        setState(live.state);
        setEvents(live.events);
        setSelectedNodeId((prev) => prev ?? live.state.graph.nodes[0]?.id ?? null);
      }
      setLastRefresh(new Date().toLocaleTimeString());
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    }
  }, [settings]);

  useEffect(() => {
    void loadAll();
    const timer = window.setInterval(() => void loadAll(), 15000);
    return () => window.clearInterval(timer);
  }, [loadAll]);

  useEffect(() => {
    if (!state || !selectedNodeId || settings.mode !== "live") return;
    const rt = state.nodes[selectedNodeId];
    if (!rt || rt.attempt < 1) return;
    void fetchNodeReviewsLive(settings, selectedNodeId, rt.attempt).then((revs) => {
      setLiveReviews((prev) => ({ ...prev, [selectedNodeId]: revs }));
    });
  }, [state, selectedNodeId, settings]);

  const handleAction = async (action: "run-next" | "approve-and-run" | "retry", nodeId = "") => {
    if (settings.mode === "demo") {
      setErrorMsg("В Demo Mode управление GitHub Actions отключено. Переключитесь на Live в настройках.");
      return;
    }
    try {
      await triggerWorkflowAction(settings, action, nodeId);
      setErrorMsg(null);
      window.setTimeout(() => void loadAll(), 3000);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : String(err));
    }
  };

  const handleSwitchProject = (target: string) => {
    const next: RepoSettings =
      target === "__demo__"
        ? { ...settings, mode: "demo" }
        : {
            ...settings,
            mode: "live",
            repo: target,
            savedRepos: mergeSavedRepos(settings.savedRepos, target),
          };
    saveRepoSettings(next);
    setSettings(next);
    setSelectedNodeId(null);
  };

  const selectedNode =
    state?.graph.nodes.find((n) => n.id === selectedNodeId) ?? null;
  const activeReviews =
    selectedNodeId == null
      ? []
      : settings.mode === "demo"
        ? demoReviews[selectedNodeId] ?? []
        : liveReviews[selectedNodeId] ?? [];

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      {state && (
        <ProcessSwimlane
          state={state}
          settings={settings}
          lastRefresh={lastRefresh}
          onRefresh={() => void loadAll()}
          onOpenSettings={() => {
            setDraftSettings(settings);
            dialogRef.current?.showModal();
          }}
          onSwitchProject={handleSwitchProject}
          onApproveSpec={() => void handleAction("approve-and-run")}
          onRunNext={() => void handleAction("run-next")}
        />
      )}

      <main className="mx-auto max-w-[1600px] space-y-3 p-4">
        {errorMsg && (
          <div className="rounded-lg border border-rose-500/40 bg-rose-950/60 px-4 py-2.5 text-xs text-rose-200">
            {errorMsg}
          </div>
        )}

        {state ? (
          <>
            <div className="grid grid-cols-1 gap-3 xl:grid-cols-2">
              <ElephantMonitor elephant={state.elephant} />
              <TeamRosterBar roster={state.roster} activeMinnows={state.elephant.active_minnows} />
            </div>

            <div className="flex flex-col gap-3 lg:flex-row">
              <div className="min-w-0 flex-1">
                <PipelineGraph
                  graphNodes={state.graph.nodes}
                  runtimeMap={state.nodes}
                  selectedNodeId={selectedNodeId}
                  onSelectNode={setSelectedNodeId}
                />
              </div>
              {selectedNode && (
                <NodeInspector
                  node={selectedNode}
                  runtime={state.nodes[selectedNode.id]}
                  reviews={activeReviews}
                  events={events}
                  onClose={() => setSelectedNodeId(null)}
                  onRetry={(nid) => void handleAction("retry", nid)}
                />
              )}
            </div>
          </>
        ) : (
          <div className="rounded-xl border border-slate-800 bg-slate-900 p-8 text-center text-sm text-slate-400">
            Загрузка состояния конвейера...
          </div>
        )}
      </main>

      {/* Native accessible modal dialog for GitHub Repo / PAT / Demo configuration */}
      <dialog
        ref={dialogRef}
        aria-labelledby="settings-dialog-title"
        className="w-full max-w-md rounded-2xl border border-slate-700 bg-slate-900 p-5 text-slate-100 shadow-2xl"
      >
        <h1 id="settings-dialog-title" className="text-base font-semibold">
          Подключение к GitHub (pipeline-state)
        </h1>
        <p className="mt-1 text-xs text-slate-400">
          В Live-режиме дашборд каждые 15с читает ветку <code>pipeline-state</code>. PAT хранится
          только локально в браузере.
        </p>

        <form
          method="dialog"
          className="mt-4 space-y-3 text-xs"
          onSubmit={(e) => {
            e.preventDefault();
            const trimmedRepo = draftSettings.repo.trim();
            const normalized: RepoSettings = {
              ...draftSettings,
              mode: trimmedRepo ? draftSettings.mode : "demo",
              repo: trimmedRepo,
              savedRepos: mergeSavedRepos(draftSettings.savedRepos ?? [], trimmedRepo),
              stateBranch: draftSettings.stateBranch.trim() || "pipeline-state",
              workflowFile: draftSettings.workflowFile.trim() || "app-factory.yml",
            };
            saveRepoSettings(normalized);
            setSettings(normalized);
            setSelectedNodeId(null);
            dialogRef.current?.close();
          }}
        >
          {draftSettings.savedRepos.length > 0 && (
            <div>
              <span className="text-slate-300">Сохранённые проекты</span>
              <div className="mt-1.5 flex flex-wrap gap-1.5">
                {draftSettings.savedRepos.map((repo) => {
                  const active = draftSettings.repo === repo && draftSettings.mode === "live";
                  return (
                    <span
                      key={repo}
                      className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 font-mono text-[11px] ${
                        active
                          ? "border-indigo-500 bg-indigo-500/20 text-indigo-200"
                          : "border-slate-700 bg-slate-950 text-slate-300"
                      }`}
                    >
                      <button
                        type="button"
                        onClick={() =>
                          setDraftSettings({ ...draftSettings, mode: "live", repo })
                        }
                        className="hover:underline"
                      >
                        {repo}
                      </button>
                      <button
                        type="button"
                        aria-label={`Удалить ${repo}`}
                        onClick={() =>
                          setDraftSettings({
                            ...draftSettings,
                            savedRepos: draftSettings.savedRepos.filter((r) => r !== repo),
                            repo: draftSettings.repo === repo ? "" : draftSettings.repo,
                          })
                        }
                        className="ml-0.5 text-slate-400 hover:text-rose-300"
                      >
                        ×
                      </button>
                    </span>
                  );
                })}
              </div>
            </div>
          )}

          <label className="block">
            <span className="text-slate-300">Режим</span>
            <select
              value={draftSettings.mode}
              onChange={(e) =>
                setDraftSettings({ ...draftSettings, mode: e.target.value as "demo" | "live" })
              }
              className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100"
            >
              <option value="demo">Demo Mode (sample-state.json)</option>
              <option value="live">Live GitHub Repo</option>
            </select>
          </label>

          <label className="block">
            <span className="text-slate-300">GitHub Repo (owner/repo)</span>
            <input
              type="text"
              placeholder="username/my-app"
              value={draftSettings.repo}
              onChange={(e) => setDraftSettings({ ...draftSettings, repo: e.target.value })}
              className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-slate-100"
            />
          </label>

          <div className="grid grid-cols-2 gap-2">
            <label className="block">
              <span className="text-slate-300">Ветка состояния</span>
              <input
                type="text"
                value={draftSettings.stateBranch}
                onChange={(e) => setDraftSettings({ ...draftSettings, stateBranch: e.target.value })}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-slate-100"
              />
            </label>

            <label className="block">
              <span className="text-slate-300">Workflow файл</span>
              <input
                type="text"
                placeholder="app-factory.yml"
                value={draftSettings.workflowFile}
                onChange={(e) => setDraftSettings({ ...draftSettings, workflowFile: e.target.value })}
                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-slate-100"
              />
            </label>
          </div>

          <label className="block">
            <span className="text-slate-300">GitHub PAT (опционально, для кнопок Approve/Retry)</span>
            <input
              type="password"
              placeholder="github_pat_..."
              value={draftSettings.pat}
              onChange={(e) => setDraftSettings({ ...draftSettings, pat: e.target.value })}
              className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 font-mono text-slate-100"
            />
          </label>

          <div className="flex justify-end gap-2 pt-2">
            <button
              type="button"
              onClick={() => dialogRef.current?.close()}
              className="rounded-lg border border-slate-700 px-3 py-1.5 text-slate-300 hover:bg-slate-800"
            >
              Отмена
            </button>
            <button
              type="submit"
              autoFocus
              className="rounded-lg bg-indigo-600 px-4 py-1.5 font-medium text-white hover:bg-indigo-500"
            >
              Сохранить
            </button>
          </div>
        </form>
      </dialog>
    </div>
  );
}
export default App;
