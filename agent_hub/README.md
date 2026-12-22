# agent_hub — мост между ИИ-агентами на ПК

Правила для агентов — `RULES.md`, кто кому пишет — `rules.json` (меняется без перезапуска).

## Из чего состоит
| Файл | Что делает |
|---|---|
| `hub.py` | вход в ядро: `ask` (маршрут, запасные варианты, журнал); прежние имена переадресуются в `hubcore/` |
| `hubcore/` | части ядра: `paths`, `routing` (правила), `journal` (журнал `log/`, цепочки), `locks` (очереди, замки в `locks/`), `chain` (защита от рекурсии, номер задачи), `procs`, `fallback` (запасные модели), `roles`, `chrome` |
| `agents/` | по файлу на агента: описание и код вызова |
| `browser_mcp.py` | MCP `bridge_browser`: отдельный Chrome без окна на каждую фоновую задачу Antigravity (`@playwright/mcp`, профиль в памяти, без входов; различаются номером чата из `_meta`, до 6 сразу, закрываются после 10 мин простоя); подключает `bridge_setup.py`. Встроенный браузер Antigravity работает только в чате, открытом в окне |
| `hub_mcp.py` | MCP-сервер для агентов: `list_agents`, `ask_agent` (отправитель — `HUB_SENDER`) |
| `hub_cli.py` | то же из командной строки (`agents`, `send`, `log`) |
| `deepseek/bridge.patch.yml` | слой `dsh headless`: модель как в десктопе DeepSeek Harness |
| `work/<агент>/` | рабочие папки агентов по умолчанию, в каждой `AGENTS.md` с правилами |

## Как вызывается каждый агент
| Агент | Способ |
|---|---|
| DeepSeek Harness | `dsh --profile headless --patch bridge.patch.yml -` |
| Hermes | `hermes -z` (модель для моста — `rules.json` → `models.hermes`) |
| Antigravity | субагент `language_server agentapi new-conversation --model=gemini-helium-xhigh` (основная; другие — `rules.json` → `jio_models`, с причиной) или сообщение в чат по ID; при закрытом окне Jio запускается автоматически (`ensure_jio_running` → `start_jio_agy.ps1`) |
| Argon | приложение Gemini, режим «Задача» (CDP 9222), общая очередь `gemini_app` |
| Flow | Chrome Flow Studio (CDP 9223), общая очередь `flow`: «Новый проект» → настройки агента (без подтверждения, 1 видео, 9:16/16:9) → запрос агенту Flow → скачивание 720p в `agent_media\videos` |

Claude Code вызывает всех через team_bridge (`ask_agent`, `ask_deepseek`, `ask_hermes`, `hub_log`, а также прежние `ask_antigravity`, `ask_gemini_argon`, ). Входящих у Claude Code нет.

## Где подключён MCP agent_hub
- Hermes — `config.yaml` → `mcp_servers.agent_hub` (`HUB_SENDER=hermes`).
- Antigravity — `~/.gemini/config/mcp_config.json` (`HUB_SENDER=antigravity`).
- DeepSeek Harness — MCP не найден, пользуется `hub_cli.py` (правила в `work/deepseek/AGENTS.md`).

Правила также лежат в `~/.agents/AGENTS.md` (общие правила для агентов) и `~/.gemini/GEMINI.md` (Antigravity).

## Ключи
Ключи лежат в зашифрованном хранилище `agent_hub/state/secrets.dpapi` (DPAPI этого компьютера, права — владелец, Jio, SYSTEM, администраторы). Добавлять и менять — во вкладке «Ключи» «Хаба агентов»; читать из кода — `local_secrets.get_secret(provider, purpose)` или `keyring_hub.get_key(purpose)`. `python secret_store.py status` — сколько ключей (без самих ключей), `python secret_store.py migrate` — перенести из старого `api_keys.json`. На новом ПК: восстановить `api_keys.json` из зашифрованной копии, `migrate`, затем удалить файл.

## Проверки
`bridge.ps1 test` — все проверки; `-Fast` — быстрые (≈ 15 с, без живых агентов; идут сами перед каждым коммитом через git-хук, вывод — `agent_hub/state/precommit_last.txt`); `-Live` — настоящий ПК (процессы, конфиги, документы, служба). Новая проверка — функция `check_…` в `bridge_audit_tests.py` и её имя в `FAST_CHECKS` или `LIVE_CHECKS`.

## Агенты: реестр и как добавить нового
Каждый агент — файл `agents/<имя>.py` с `AGENT = Agent(...)`: имя, описание, вид (`direct` — напрямую, `local` — программа на ПК с очередью и запасными моделями, `web` — исполнитель в браузере, никому не пишет), псевдонимы, подпись и цвет в «Хабе агентов», функция вызова. Из реестра берутся список и описание адресатов `ask_agent` в обоих MCP-серверах, карточки «Хаба агентов» и таблицы «Кто кому пишет».

Новый агент: 1) файл-адаптер в `agents/`; 2) строка в `rules.json` → `allow` (кому он пишет, кто пишет ему); 3) `bridge.ps1 install` — перестроит таблицы в GEMINI.md, AGENTS.md, RULES.md и `work/*/AGENTS.md`; 4) `bridge.ps1 restart`. Фасады и документы руками не правятся.

## Отказы и перезапуски
Что делает мост при отказе агента — таблица в `failures.py`:

| Отказ | Повтор | Дальше |
|---|---|---|
| лимит или оплата (`quota`) | нет | пауза модели, следующая модель или запасной агент |
| временный сбой сервиса или сети (`transient`) | 2 раз через 5 с | запасной агент из rules.json (fallback.agents), иначе ошибка |
| агент не ответил за отведённое время (`timeout`) | нет | запасной агент из rules.json (fallback.agents), иначе ошибка |
| агент завершился без ответа (`no_answer`) | 1 раз через 3 с | запасной агент из rules.json (fallback.agents), иначе ошибка |
| ошибка в задаче или агенте (`other`) | нет | запасной агент из rules.json (fallback.agents), иначе ошибка |

Повторы пишутся в журнал (событие `retry`) и видны в `hub_cli.py chain`. Задачи службы (из Telegram и мини-приложения) лежат в `state/service_tasks/` и после перезапуска службы запускаются заново — не больше двух попыток, агент получает пометку проверить, что уже сделано. Отметки задач умерших процессов и записи о владельцах снятых замков служба убирает каждые 10 минут.

## Журнал, цепочки задач и уведомления
Каждое сообщение моста пишется в `log/ГГГГ-ММ-ДД.jsonl` со сквозным номером задачи (`task`) и родителем (`parent`): если агент во время задачи пересылает подзадачу другому агенту, она попадает в ту же задачу. Номер передаётся дочерним процессам (`HUB_TASK`, `HUB_PARENT`), а долгоживущим MCP-серверам (Jio) — через отметку о выполняемой задаче в `active/`.
- Вся цепочка: `python hub_cli.py chain <номер задачи или сообщения>`, инструмент `task_chain` в team_bridge и agent_hub, кнопка «Вся цепочка» в журнале «Хаба агентов».
- Срок хранения: журнал, отчёты ревизии и переписка старше 30 дней уходят в `archive/journal_ГГГГ-ММ.zip` и `archive/messages_ГГГГ-ММ.zip` (служба раз в сутки; вручную — `hub_cli.py prune [--dry-run]`); архивы вместе — не больше 300 МБ, лишние старые удаляются (`HUB_KEEP_DAYS`, `HUB_ARCHIVE_CAP_MB`).
- Уведомления: служба сообщает в Telegram (бот моста) о сбое агента и исчерпанном лимите модели, одинаковые — не чаще раза в 30 мин, и о пропаже службы без записи о причине. Отключить — `HUB_ALERTS=0`.
- Вкладка «Состояние» в «Хабе агентов» — то же, что `bridge.ps1 status`.

## Установка и проверка подключений
`powershell -ExecutionPolicy Bypass -File bridge.ps1 doctor` — проверяет, что Claude Code, Antigravity (основной и Jio), Hermes, автозагрузка службы, ярлык «Хаб агентов», задача резервной копии и раздел ролей в `GEMINI.md` указывают на эту папку. `bridge.ps1 install [-DryRun]` приводит их к нужному виду (копии прежних файлов — `agent_hub/state/setup_backups/`). Раздел ролей правится в `agent_hub/antigravity_rules.md`, не в `GEMINI.md`. После переезда папки или смены Python — `install`.

## Пути и настройки
Все пути (папки владельца, Jio и `Public`, соседние проекты, Hermes, Chrome, порты) — в `bridge_config.py` в корне мостов; любой можно переопределить переменной `BRIDGE_<ИМЯ>`. Вписывать `C:\Users\...` в код нельзя — это ловит проверка `check_no_hardcoded_paths` в `bridge_audit_tests.py` (данные для тестов помечаются `# path-ok`). Ключи — `local_secrets.get_secret` (единственная копия здесь; скрипты роликов подключают её через `agent_media/local_secrets.py`).

## Состояние и перезапуск мостов
```
powershell -ExecutionPolicy Bypass -File bridge.ps1 status    # одна таблица: служба, MCP-серверы, Jio (с квотами), Hermes, Chrome, подключения
powershell -ExecutionPolicy Bypass -File bridge.ps1 restart   # после правки кода: всё на новый код
powershell -ExecutionPolicy Bypass -File bridge.ps1 start | stop
```
`restart` перезапускает службу `pc_bridge_service`, завершает MCP-серверы на старом коде (запущенные раньше последней правки `.py`) и перезапускает окно Jio, если его MCP устарел и Jio не занят задачей. MCP-серверы в сессиях Claude Code нужно поднять самим: `/mcp` → Reconnect у team_bridge и gemini_desktop. `-DryRun` — только показать, `-ServiceOnly` — только служба, `-Force` — служба в любом случае. `agent_hub/restart_bridges.ps1` оставлен для совместимости и вызывает `bridge.ps1 restart`. Правки `rules.json` и `jio_roles.json` перезапуска не требуют.

Агенты видят это сами: инструмент `bridge_status` в team_bridge и agent_hub отвечает, свежий ли код у их MCP-сервера, а с `full=True` — всю таблицу.

Служба раз в 30 с пишет пульс (`agent_hub/state/pc_bridge_heartbeat.json`) и при остановке — причину. При следующем запуске в `log/pc_bridge.log` появляется строка «Служба: прошлый запуск … остановлен: …» или «… пропал без записи о причине; последний признак жизни — …» (процесс сняли снаружи или он упал, не успев записать).

## Запасные модели и агенты (при исчерпании лимита)
Если агент отвечает ошибкой лимита (402, 403, 429, quota, RESOURCE_EXHAUSTED), мост сам пробует дальше по `rules.json` → `fallback`:
1. следующая модель того же агента (`fallback.models`, например Hermes и DeepSeek: flash-lite → flash);
2. другой агент (`fallback.agents`, например deepseek → hermes → antigravity), только из тех, кому отправитель может писать, не он сам и не Аргон/Flow.

Исчерпанная модель ставится на паузу на срок, который назвал провайдер («retry in 2h23m»), иначе на `cooldown_minutes`; паузы — `state/cooldown.json`, посмотреть: `python hub_cli.py limits`. Ответ запасного агента начинается со строки `[мост: ответил … вместо …; пропущено: …]`, в журнале — событие `fallback`. Обычные ошибки (не лимит) не подменяются. Задачи с `--session` или чатом Antigravity по ID на другого агента не переходят. Аргон и Flow не подменяются: их не заменить.

Ключи: один ключ Google API (профиль DeepSeek). Подмена ключами других проектов или аккаунтов ради обхода лимитов не делается — это нарушает условия Gemini API.

## Ключи API (`keyring_hub.py`)
Ключи — в одном файле `C:\Users\Owner\Desktop\api_keys.json` (вне репозиториев), у каждого `purpose`: `hermes`, `deepseek` или имя подпроекта/бота; `paid: true` — платный.
- DeepSeek Harness в мосте берёт ключ с purpose `deepseek`; если его нет — как раньше, из профиля desktop.
- Hermes читает ключ из своего `.env` (он перекрывает окружение), поэтому ключ ему ставится командой `python hub_cli.py keys apply-hermes` (копия `.env.bak-keys`), затем перезапуск шлюза Hermes.
- Подпроекты: `from keyring_hub import get_key, call_with_key`.
- Отозванный/неверный ключ помечается (`state/bad_keys.json`) и пропускается; при исчерпании лимита бесплатного — платный того же purpose. Бесплатные ключи разных аккаунтов по кругу не перебираются.
- `python hub_cli.py keys list` — назначения и последние 4 символа, без самих ключей.

## Хаб агентов — приложение (`hub_app.py`, `ui/index.html`)
Запуск: `Хаб_агентов.bat` на рабочем столе (или `python hub_app.py`). Повторный запуск просто открывает уже работающий хаб. Адрес — `http://127.0.0.1:8765/?t=<пропуск>` (в `state/app_url.txt`; пропуск новый при каждом запуске сервера, API без него отвечает 403, сервер слушает только этот компьютер).
Разделы: «Агенты» (статус, модели, запросы за день, паузы, запуск Gemini и окна Flow), «Задача» (одному агенту или связкой до 4 шагов, отправитель — `owner`, пишет всем, как Claude Code), «Связки» (готовые цепочки `rules.json → pipelines`, матрица «кто кому пишет», порядок подмены), «Ключи» (добавить, проверить, платный/бесплатный, поставить в Hermes), «Журнал», «Настройки» (пределы, дневные лимиты моделей для полосок, аккаунт Argon `/u/N`, окно Flow).
Остаток бесплатной квоты Google никто не отдаёт: полоски считают наши запросы за день (событие `served` в журнале) против `daily_limits`. Для ключа DeepSeek проверка показывает настоящий баланс.
Argon: если приложение Gemini закрыто, мост запускает его сам (`ensure_gemini_running`).

## Чаты и улучшатель промтов
- В форме задачи у DeepSeek, Hermes и Antigravity выбирается чат: «Новый», «Продолжить последний из хаба» или существующий из списка (`sessions_hub.py`). Хаб запоминает чаты, которые создал (`state/chats.json`).
  - DeepSeek: все чаты, включая приложение (`~/.dsh/storages/session_projcache`), продолжение в папке чата.
  - Hermes: все чаты из `state.db` (Telegram, мост, терминал), продолжение `--resume`.
  - Antigravity: все чаты приложения; сообщение уходит в чат, хаб ждёт ответ в его журнале (`brain/<id>/.system_generated/logs/transcript.jsonl`).
  - Argon и Flow: всегда новый чат/проект.
- «Улучшить промт» (`improver.py`): переписывает задачу под агента, советует маршрут и инструменты, задаёт вопросы. Ничего не отправляет сам. Движок: ключ Gemini с назначением `hub` (модель в настройках), иначе Hermes, затем DeepSeek; вручную — Argon.
- Проекты: у каждого чата определяется проект по его папке (Antigravity — `workspace_uris`, DeepSeek и Hermes — `cwd`, Telegram у Hermes — отдельно). В форме сначала выбирается проект, затем чат из него или «Новый чат в проекте»: новый чат DeepSeek/Hermes запускается в папке проекта, Antigravity — в проекте приложения (`ANTIGRAVITY_PROJECT_ID`, параметр `project_id` в `antigravity_client.run_subagent`).
- Поле «Задача» можно оставить пустым, если указание есть у первого шага связки.

## Ежедневная ревизия мостов
Ревизию делает **только Antigravity Jio** в проекте `ai-agent-bridge` (основная модель Jio, промт —
`bridge_audit_prompt.md`, отчёт — `log/daily_audit_<дата>.md`). Основной Antigravity её не запускает.
Запуск — сайдкар `daily-bridge-audit` при первом за календарный день (Etc/GMT-10) старте окна Jio;
при включении ПК ничего не запускается.
Конфиг `~/.gemini/config` у основного и Jio общий (ссылка), поэтому сайдкар стартует и в основном
Antigravity — там запускатель сразу выходит (USERNAME ≠ Jio).
Отметка дня и замок — `state/daily_audit/`, журнал — `log/daily_bridge_launcher.log`.
Вручную (из-под владельца, ревизия откроется в Jio): `python daily_bridge_launcher.py --scheduled --force`; проверка без запуска — `--scheduled --dry-run`.
