# App Factory — Центральный агентский конвейер (1 движок → N проектов)

Готовая переиспользуемая система для разработки приложений по стандарту **Spec-Driven Development** с паттерном **«Слон и рыбки»**, защитой контекста на **400k токенов**, динамическим подбором ролей, проверкой через **Zeroshot + изолированного судью Claude** и бесплатным облачным исполнением в **GitHub Actions + GitHub Pages**.

## Архитектура: единый движок и чистые проекты

- **Этот репозиторий (`agentic-dev-pipeline`)** — единственный источник правды для оркестратора (`orchestrator/`), базовых промптов (`orchestrator/prompts/`), переиспользуемых workflows (`.github/workflows/reusable-*.yml`), Windows-синхронизации (`scripts/`) и центрального дашборда (`dashboard/`).
- **Целевые проекты (десятки и сотни отдельных репозиториев)** не содержат копий движка. В них лежат только их собственные исходники, `specs/`, `graph/`, `pipeline.config.yaml` и два тонких файла `.github/workflows/app-factory*.yml`, вызывающих этот движок через `workflow_call`.
- **Одно обновление здесь** сразу применяется ко всем подключённым проектам.

## Как устроен процесс («Душа → Кости → Мясо»)

1. **Триггер в любом новом чате:** напишите `app-factory: хочу сделать приложение ...` (подключён глобальный скилл `~/.gemini/config/skills/app-factory/SKILL.md`).
2. **Душа (Matt Pocock `grill-with-docs` → `codebase-design` → `to-spec`):**
   - **Гриллинг и доменная модель (`grilling` + `domain-modeling`):** пошаговое интервью по дереву решений (frontier rounds с рекомендованными ответами), формирование `GLOSSARY.md` и редких ADR в `docs/adr/`, сохранение итогов в `specs/GRILL_NOTES.md` (или `app-factory grill`).
   - **Глубокие модули и швы (`codebase-design`):** проектирование глубоких модулей с минимальным интерфейсом и верхнеуровневыми тестируемыми швами (seams).
   - **Спецификация и финальный прогон Claude (`to-spec` → `app-factory spec` → `app-factory audit-soul`):** синтез `specs/PRD.md`, генерация `specs/CAPABILITY_MAP.yaml`, `specs/SPEC-<module>.md` и `.zeroshot/plans/*.md`, затем обязательный **финальный изолированный прогон у Claude** (`app-factory audit-soul` / встроенный gate в `app-factory approve`) и **пауза на ваше утверждение**.
3. **Кости (после утверждения спеки):** строится жёсткий граф `graph/PROJECT_GRAPH.yaml`, динамически подбираются роли и их количество (`specs/TEAM_ROSTER.yaml` + `prompts/generated/*.md`) и создаётся профиль сверки `.zeroshot/`.
4. **Мясо (облако 24/7 при выключенном ПК):**
   - **Слон (оркестратор)** раздаёт готовые узлы DAG **рыбкам** (изолированные контексты + ветки `feat/*` на Gemini).
   - Каждая рыбка проходит QA-проверку (реальные тесты/линтер) и **строго изолированную сверку через Zeroshot / Claude Judge** (до 3 попыток).
   - На пороге **300k токенов** (до жёсткого потолка **400k**) Слон входит в режим `DRAINING`: новых задач не даёт, дожидается завершения уже запущенных рыбок, сохраняет `handoff.json` и переходит в **новый чистый чат/окно** (локально — автоматически создаёт новый чат Antigravity через `ConversationService` или перезапускает окно CLI; в облаке — запускает новое окно GitHub Actions).
   - Все принятые блоки попадают в GitHub (`PR / main / теги iter-NNN`) и автоматически прилетают на ваш Windows-ПК.

## Подготовка центрального движка (1 раз)

1. Запушьте этот репозиторий (`agentic-dev-pipeline`) на GitHub (например, `owner/agentic-dev-pipeline`).
2. В настройках репозитория `agentic-dev-pipeline` включите **GitHub Pages** (`Settings → Pages → Source: GitHub Actions`) — развернётся единый мульти-проектный дашборд.

## Подключение нового или существующего проекта за 2 минуты

### Новый чистый проект
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\bootstrap-project.ps1 -ProjectName my-app -PipelineRepo owner/agentic-dev-pipeline
```

### Подключение к уже существующему проекту (без перезаписи кода)
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\bootstrap-project.ps1 -ProjectName existing-app -TargetDir C:\path\to\existing-app -PipelineRepo owner/agentic-dev-pipeline -Attach
```

### Локальный запуск CLI из центрального движка для любого проекта
```powershell
app-factory status --repo-dir C:\path\to\my-app
app-factory grill --repo-dir C:\path\to\my-app --idea "Описание идеи"
app-factory spec --repo-dir C:\path\to\my-app --idea "Описание идеи"
app-factory spec --repo-dir C:\path\to\my-app --from-prd C:\path\to\my-app\specs\PRD.md
app-factory audit-soul --repo-dir C:\path\to\my-app
app-factory approve --repo-dir C:\path\to\my-app
app-factory check-context --repo-dir C:\path\to\my-app --json
app-factory verify-node --repo-dir C:\path\to\my-app --node-id <node-id> --commit-on-approve --push
app-factory rollover --repo-dir C:\path\to\my-app --execution-mode antigravity_native --push-state
```

### Механическая защита 300k Drain и Zero-Stop в Antigravity (`app-factory-guard`)
Установите глобальный плагин-хук (`PreInvocation` + `PreToolUse` + `Stop`) один раз:
```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install-guard-plugin.ps1
```
Он автоматически отслеживает реальный объём токенов чата, блокирует запуск новых субагентов после 300k (`DRAINING`), добавляет `NotificationTimeoutSeconds` к командам и не даёт чату остановиться без явного `[HUMAN_BLOCKER]`.

### Облачный запуск, квота судьи и автосинхронизация
- **Цепочка провайдеров судьи (строго изолированный контекст):**
  1. **Внутренняя квота Antigravity на Claude** (`judge_backend: "antigravity_internal"`, модель `Claude Sonnet 5.5 (thinking)` через `agy` CLI или локальный `ConversationService`).
  2. **Anthropic API** (`ANTHROPIC_API_KEY`), если задан и включён `fallback_to_anthropic_api: true`.
  3. **DeepSeek API** (`DEEPSEEK_API_KEY`, модель `deepseek-reasoner`, `fallback_to_deepseek_api: true`) — автоматически подхватывается, если Claude недоступен или упал/исчерпал квоту.
- **Куда положить ключ DeepSeek:**
  - локально — в `.env` в корне репозитория (`DEEPSEEK_API_KEY=sk-...`) или в переменные окружения Windows (`setx DEEPSEEK_API_KEY "sk-..."`);
  - в облаке — в секреты GitHub (`Settings → Secrets and variables → Actions → DEEPSEEK_API_KEY`).

1. В целевом репозитории на GitHub добавьте секреты (`Settings → Secrets and variables → Actions`):
   - `GEMINI_API_KEY` — ключ Google AI Studio
   - `DEEPSEEK_API_KEY` и/или `ANTHROPIC_API_KEY` — ключ судьи для облачного fallback в GitHub Actions
   - `PIPELINE_PAT` — Fine-grained GitHub PAT (`Contents: Write`, `Pull requests: Write`, `Actions: Write`, `Issues: Write`) для авто-rollover между окнами Actions (и доступа к приватному `agentic-dev-pipeline`, если он private).
2. Отправьте код и ветку телеметрии на GitHub:
   ```powershell
   git push -u origin main
   git push -u origin pipeline-state
   ```
3. Зарегистрируйте автосинхронизацию на Windows из центрального движка для нужного проекта:
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\scripts\install-sync-task.ps1 -RepoDir C:\path\to\my-app
   ```

## Центральный мульти-проектный дашборд
```powershell
cd dashboard
npm install
npm run dev
```
В шапке дашборда есть переключатель между `Demo Mode` и сохранёнными GitHub-репозиториями, а также поддерживается прямая ссылка вида `?repo=owner/my-app`.
