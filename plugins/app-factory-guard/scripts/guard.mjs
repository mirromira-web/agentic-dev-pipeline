import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

function readStdinSync() {
  try {
    return fs.readFileSync(0, 'utf8');
  } catch {
    return '';
  }
}

function findTargetProject(payload) {
  const seeds = [];
  if (typeof payload.cwd === 'string' && payload.cwd.trim()) {
    seeds.push(payload.cwd.trim());
  }
  if (Array.isArray(payload.workspacePaths)) {
    for (const wp of payload.workspacePaths) {
      if (typeof wp === 'string' && wp.trim()) {
        seeds.push(wp.trim());
      }
    }
  }

  const visited = new Set();
  for (const seed of seeds) {
    let cur = path.resolve(seed);
    while (cur && !visited.has(cur)) {
      visited.add(cur);
      const cfgPath = path.join(cur, 'pipeline.config.yaml');
      const statePath = path.join(cur, '.pipeline-state', 'state.json');
      if (fs.existsSync(cfgPath) && fs.existsSync(statePath)) {
        try {
          const state = JSON.parse(fs.readFileSync(statePath, 'utf8'));
          if (state && state.project_name && state.project_name !== 'agentic-dev-pipeline') {
            return { repoDir: cur, cfgPath, statePath, state };
          }
        } catch {
          // Ignore malformed state.json and keep searching.
        }
      }
      const parent = path.dirname(cur);
      if (parent === cur) break;
      cur = parent;
    }
  }
  return null;
}

function parseThresholds(cfgPath, state) {
  let softDrain = Number(state?.elephant?.soft_drain_tokens) || 300000;
  let hardCap = Number(state?.elephant?.hard_cap_tokens) || 400000;
  try {
    const raw = fs.readFileSync(cfgPath, 'utf8');
    const softMatch = raw.match(/^\s*soft_drain_tokens\s*:\s*(\d+)/m);
    if (softMatch) softDrain = Number(softMatch[1]);
    const hardMatch = raw.match(/^\s*hard_cap_tokens\s*:\s*(\d+)/m);
    if (hardMatch) hardCap = Number(hardMatch[1]);
  } catch {
    // Fallback to state values / defaults.
  }
  return { softDrain, hardCap };
}

function parseTranscriptInfo(transcriptPath) {
  if (!transcriptPath || !fs.existsSync(transcriptPath)) {
    return { currentTokens: 0, lastAssistantText: '' };
  }

  const scanLines = (lines) => {
    let currentTokens = 0;
    let lastAssistantText = '';
    let lastUserIdx = -1;

    for (let i = lines.length - 1; i >= 0; i -= 1) {
      const line = lines[i].trim();
      if (!line) continue;
      let obj;
      try {
        obj = JSON.parse(line);
      } catch {
        continue;
      }
      if (obj.type === 'USER_INPUT' && lastUserIdx === -1) {
        lastUserIdx = i;
        break;
      }
      if (obj.type === 'PLANNER_RESPONSE') {
        if (currentTokens === 0) {
          const tot = (Number(obj.input_tokens) || 0) + (Number(obj.cache_read_tokens) || 0);
          if (tot > 0) currentTokens = tot;
        }
        if (!lastAssistantText) {
          const txt = String(obj.content || obj.response || '').trim();
          if (txt) lastAssistantText = txt;
        }
        if (currentTokens > 0 && lastAssistantText) {
          break;
        }
      }
    }
    return { currentTokens, lastAssistantText };
  };

  try {
    const stat = fs.statSync(transcriptPath);
    const tailBytes = 512 * 1024;
    if (stat.size > tailBytes) {
      const fd = fs.openSync(transcriptPath, 'r');
      try {
        const buf = Buffer.allocUnsafe(tailBytes);
        fs.readSync(fd, buf, 0, tailBytes, stat.size - tailBytes);
        const lines = buf.toString('utf8').split(/\r?\n/).slice(1);
        const tailInfo = scanLines(lines);
        if (tailInfo.currentTokens > 0) {
          return tailInfo;
        }
      } finally {
        fs.closeSync(fd);
      }
    }
    const fullLines = fs.readFileSync(transcriptPath, 'utf8').split(/\r?\n/);
    return scanLines(fullLines);
  } catch {
    return { currentTokens: 0, lastAssistantText: '' };
  }
}

function isRolloverDone(repoDir, conversationId) {
  if (!conversationId) return false;
  const eventsPath = path.join(repoDir, '.pipeline-state', 'events.jsonl');
  if (!fs.existsSync(eventsPath)) return false;
  try {
    const stat = fs.statSync(eventsPath);
    let text = '';
    const tailBytes = 64 * 1024;
    if (stat.size > tailBytes) {
      const fd = fs.openSync(eventsPath, 'r');
      try {
        const buf = Buffer.allocUnsafe(tailBytes);
        fs.readSync(fd, buf, 0, tailBytes, stat.size - tailBytes);
        text = buf.toString('utf8').split(/\r?\n/).slice(1).join('\n');
      } finally {
        fs.closeSync(fd);
      }
    } else {
      text = fs.readFileSync(eventsPath, 'utf8');
    }

    for (const line of text.split(/\r?\n/)) {
      const trimmed = line.trim();
      if (!trimmed) continue;
      try {
        const ev = JSON.parse(trimmed);
        if (
          ev.event_type === 'ROLLOVER_CHAT_OPENED' &&
          ev.meta &&
          ev.meta.from_conversation_id === conversationId
        ) {
          return true;
        }
      } catch {
        // Skip malformed line.
      }
    }
  } catch {
    return false;
  }
  return false;
}

function getHookStatePath(payload) {
  const artDir =
    typeof payload.artifactDirectoryPath === 'string' && payload.artifactDirectoryPath.trim()
      ? payload.artifactDirectoryPath.trim()
      : '';
  const baseDir = artDir ? path.join(artDir, 'scratch') : path.join(os.tmpdir(), 'app-factory-guard');
  return path.join(baseDir, '.app_factory_guard_state.json');
}

function loadHookState(hookStatePath, conversationId) {
  try {
    const all = JSON.parse(fs.readFileSync(hookStatePath, 'utf8'));
    const entry = all && typeof all === 'object' ? all[conversationId || 'default'] : null;
    if (entry && typeof entry === 'object') {
      return {
        all,
        entry: {
          drainInjected: Boolean(entry.drainInjected),
          autoContinueCount: Number(entry.autoContinueCount) || 0,
          errorContinueCount: Number(entry.errorContinueCount) || 0,
        },
      };
    }
    return {
      all: all && typeof all === 'object' ? all : {},
      entry: { drainInjected: false, autoContinueCount: 0, errorContinueCount: 0 },
    };
  } catch {
    return {
      all: {},
      entry: { drainInjected: false, autoContinueCount: 0, errorContinueCount: 0 },
    };
  }
}

function saveHookState(hookStatePath, conversationId, all, entry) {
  try {
    fs.mkdirSync(path.dirname(hookStatePath), { recursive: true });
    all[conversationId || 'default'] = entry;
    const tmp = `${hookStatePath}.${process.pid}.tmp`;
    fs.writeFileSync(tmp, JSON.stringify(all, null, 2), 'utf8');
    fs.renameSync(tmp, hookStatePath);
  } catch {
    // Fail open if state cannot be persisted.
  }
}

function syncElephantState(statePath, state, currentTokens, softDrain, hardCap) {
  try {
    if (!state.elephant || typeof state.elephant !== 'object') {
      state.elephant = {};
    }
    const prevTokens = Number(state.elephant.session_context_tokens) || 0;
    const prevPhase = state.elephant.phase || 'DISPATCHING';
    const isBuildPhase = state.phase_label === 'bones' || state.phase_label === 'meat';
    const enteringDrain =
      isBuildPhase &&
      currentTokens >= softDrain &&
      prevPhase !== 'DRAINING' &&
      prevPhase !== 'ROLLOVER';
    const tokensChanged = Math.abs(currentTokens - prevTokens) >= 2000;
    const limitsChanged =
      Number(state.elephant.soft_drain_tokens) !== softDrain ||
      Number(state.elephant.hard_cap_tokens) !== hardCap;

    if (!tokensChanged && !enteringDrain && !limitsChanged) {
      return;
    }

    state.elephant.session_context_tokens = currentTokens;
    state.elephant.soft_drain_tokens = softDrain;
    state.elephant.hard_cap_tokens = hardCap;
    if (enteringDrain) {
      state.elephant.phase = 'DRAINING';
    }
    state.updated_at = new Date().toISOString();

    const tmp = `${statePath}.${process.pid}.tmp`;
    fs.writeFileSync(tmp, JSON.stringify(state, null, 2), 'utf8');
    fs.renameSync(tmp, statePath);
  } catch {
    // Do not break the agent loop on state sync IO errors.
  }
}

function emit(obj) {
  process.stdout.write(`${JSON.stringify(obj)}\n`);
}

function main() {
  try {
    const raw = readStdinSync().trim();
    if (!raw) {
      emit({});
      return;
    }
    const payload = JSON.parse(raw);
    const project = findTargetProject(payload);
    if (!project) {
      emit({});
      return;
    }

    const { repoDir, cfgPath, statePath, state } = project;
    const { softDrain, hardCap } = parseThresholds(cfgPath, state);
    const { currentTokens, lastAssistantText } = parseTranscriptInfo(payload.transcriptPath);
    const convId = typeof payload.conversationId === 'string' ? payload.conversationId : '';
    const rolloverDone = isRolloverDone(repoDir, convId);

    const nodes = state.nodes && typeof state.nodes === 'object' ? Object.values(state.nodes) : [];
    const remainingNodes = nodes.filter(
      (n) => n && ['PENDING', 'IN_PROGRESS', 'CHANGES_REQUESTED'].includes(n.status),
    );
    const isActiveBuild =
      state.spec_approved === true &&
      (state.phase_label === 'bones' || state.phase_label === 'meat') &&
      remainingNodes.length > 0;

    const hookStatePath = getHookStatePath(payload);
    const { all, entry } = loadHookState(hookStatePath, convId);
    const eventName = payload.hookEventName || '';
    const repoPosix = repoDir.replace(/\\/g, '/');

    if (eventName === 'PreInvocation') {
      syncElephantState(statePath, state, currentTokens, softDrain, hardCap);
      if (currentTokens >= softDrain && !rolloverDone && !entry.drainInjected) {
        entry.drainInjected = true;
        saveHookState(hookStatePath, convId, all, entry);
        emit({
          injectSteps: [
            {
              systemMessage: {
                systemMessage:
                  `APP-FACTORY 300k CONTEXT GUARD (DRAINING): Текущий контекст ${currentTokens.toLocaleString('en-US')} >= ` +
                  `${softDrain.toLocaleString('en-US')} токенов. Новые узлы DAG и вызовы invoke_subagent ЗАПРЕЩЕНЫ. ` +
                  `Дождись ТОЛЬКО уже запущенных задач и сразу выполни:\n` +
                  `app-factory rollover --repo-dir "${repoPosix}" --execution-mode antigravity_native --push-state\n` +
                  `чтобы продолжить работу в новом чистом чате.`,
              },
            },
          ],
          terminationBehavior: '',
        });
        return;
      }
      emit({});
      return;
    }

    if (eventName === 'PreToolUse') {
      const toolName = payload.toolCall?.name || '';
      const args = payload.toolCall?.args || {};

      if (toolName === 'invoke_subagent') {
        if (currentTokens >= softDrain && !rolloverDone) {
          emit({
            decision: 'deny',
            reason:
              `APP-FACTORY 300k CONTEXT GUARD (DRAINING): Context is ${currentTokens} >= ${softDrain} tokens. ` +
              `Starting new subagents/tasks is blocked. Finish in-flight work and run ` +
              `app-factory rollover --repo-dir "${repoPosix}" --execution-mode antigravity_native --push-state.`,
          });
          return;
        }
        emit({ decision: 'allow' });
        return;
      }

      if (toolName === 'run_command') {
        const isDaemon = args.IsDaemon === true || args.IsDaemon === 'true';
        const hasTimeout = Number(args.NotificationTimeoutSeconds) > 0;
        if (!isDaemon && !hasTimeout) {
          emit({
            decision: 'allow',
            overwrite: {
              NotificationTimeoutSeconds: 180,
            },
          });
          return;
        }
        emit({ decision: 'allow' });
        return;
      }

      emit({ decision: 'allow' });
      return;
    }

    if (eventName === 'Stop') {
      const reason = payload.terminationReason || '';
      if (reason === 'USER_CANCELED') {
        emit({});
        return;
      }

      if (reason === 'ERROR' && isActiveBuild && !rolloverDone && entry.errorContinueCount < 3) {
        entry.errorContinueCount += 1;
        saveHookState(hookStatePath, convId, all, entry);
        emit({
          decision: 'continue',
          reason:
            'APP-FACTORY ZERO-STOP: Transient API/stream error occurred. Check in-flight status and continue the DAG ' +
            '(or run `app-factory rollover` if context >= 300k).',
        });
        return;
      }

      if (reason === 'NO_TOOL_CALL' && payload.fullyIdle === true && !payload.continuationActive) {
        const hasHumanBlocker = /\[(?:HUMAN_BLOCKER|BLOCKER_HUMAN_REQUIRED)\]/.test(lastAssistantText);
        if (!isActiveBuild || rolloverDone || hasHumanBlocker || entry.autoContinueCount >= 8) {
          emit({});
          return;
        }

        entry.autoContinueCount += 1;
        saveHookState(hookStatePath, convId, all, entry);

        if (currentTokens >= softDrain) {
          emit({
            decision: 'continue',
            reason:
              `APP-FACTORY 300k GUARD: Context is ${currentTokens} >= ${softDrain} tokens (DRAINING) and rollover chat has NOT been opened yet. ` +
              `Finish in-flight commits and run \`app-factory rollover --repo-dir "${repoPosix}" --execution-mode antigravity_native --push-state\`, then stop.`,
          });
          return;
        }

        emit({
          decision: 'continue',
          reason:
            `APP-FACTORY ZERO-STOP GUARD: ${remainingNodes.length} DAG node(s) remain unfinished and no \`[HUMAN_BLOCKER]\` marker was emitted. ` +
            `Stops without a user-facing blocker are forbidden. Dispatch the next runnable node via \`invoke_subagent\` ` +
            `(or emit \`[HUMAN_BLOCKER]\` with the exact decision needed from the user).`,
        });
        return;
      }

      emit({});
      return;
    }

    emit({});
  } catch {
    emit({});
  }
}

main();
