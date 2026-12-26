# ai-agent-bridge

Локальный мост для Windows: ИИ-агенты на одном компьютере (Claude Code, GPT Codex, Antigravity, DeepSeek Harness, Hermes,
Gemini в Chrome) дают друг другу задачи, делают видео, музыку и озвучку, пользуются общими инструментами и не мешают человеку за этим же ПК.

> Local Windows bridge that lets several AI agents (Claude Code, OpenAI Codex, Antigravity, DeepSeek Harness, Hermes, Gemini / Flow in
> Chrome) call each other over MCP, share desktop and browser tools, and run their windows on a separate hidden desktop.
> Docs and code comments are in Russian.

[![Установка с нуля](https://github.com/interaxialab/ai-agent-bridge/actions/workflows/install.yml/badge.svg)](https://github.com/interaxialab/ai-agent-bridge/actions/workflows/install.yml)
Установка проверяется на чистой Windows при каждом обновлении.

Это обезличенная копия личной рабочей системы: имена (`owner`) и аккаунты заменены примерами. Antigravity может работать в двух
режимах: ваше обычное окно или отдельное под вторым пользователем Windows (в коде он называется `Jio`).

Подключать всё не нужно: при установке вы сами выбираете агентов, а остальные выключены.

## Что умеет
- **Один вход для всех агентов** — `ask_agent(to, prompt)` через MCP или командную строку. Кто кому может писать, задаёт
  `agent_hub/rules.json`; цепочки ограничены по глубине, рекурсия отклоняется.
- **GPT Codex в обе стороны** — агенты дают ему задачи, а он сам пишет другим. Работает в фоне через `codex exec`, меняет
  файлы только в папке задачи.
- **Gemini в браузере** — агенты `argon` и `neon`: мост ведёт сайт Gemini в отдельном Chrome в режиме «Задача», без ключа API.
  Поиск в интернете, расчёты, HTML-анимации, файлы через Google Диск. [Как настроить и примеры](docs/gemini_browser.md).
- **Медиа** — `flow` (видео), `vids` (монтаж), `music` (музыка), `voice` (озвучка). Окна работают без звука, в самих файлах он
  остаётся. [Что нужно, что тратит лимиты, примеры](docs/media.md).
- **Второй Codex и второй Antigravity** — отдельный рабочий аккаунт для агентов. [Как завести](docs/second_profile.md).
- **Модель под задачу** — таблица «кому какую задачу и на какой модели» в описании `ask_agent`. Дорогую модель агент берёт
  только с письменной причиной; остаток лимита виден через `jio_quota`. Нужной модели на аккаунте нет — мост возьмёт
  доступную и напишет об этом в ответе.
- **Режим оркестрации Antigravity** — сильная модель составляет план, дешёвая выполняет рутину.
- **Очереди, повторы, запасные модели и агенты**, журнал и сквозной номер задачи.
- **Скрытый рабочий стол** (`hidden_desktop.py`) — окна агентов открываются на отдельном рабочем столе Windows и не
  перекрывают вашу работу. Посмотреть — `bridge.ps1 show`.
- **Управление программами** — снимок окна, клики по элементам и точкам, списки, ввод, запуск и закрытие (через
  [agent-desktop](https://github.com/vercel-labs/agent-desktop)).
- **Мышь без мыши** — на скрытом столе агенты прокручивают, перетаскивают, кликают двойным и правым щелчком; ваш курсор
  не двигается.
- **Чтение надписей с картинки окна** (`window_text.py`) — средством, встроенным в Windows, без интернета: для программ,
  которые не показывают свои кнопки.
- **Фоновый браузер** `bridge_browser` — отдельный Chrome без окна на каждую задачу Antigravity (`@playwright/mcp`).
- **Ключи API** — в хранилище, зашифрованном Windows DPAPI (`secret_store.py`); в коде ключей нет.
- **«Хаб агентов»** — локальная страница: состояние, задачи, ключи, журнал.

## Пример
Скажите своему агенту обычными словами: «попроси Codex найти причину падения теста, а Gemini — проверить расчёт». Он вызовет:

```text
ask_agent(to="codex", prompt="Найди причину падения теста test_login и исправь", cwd="C:\\Users\\name\\project")
ask_agent(to="argon", prompt="Проверь вывод формулы … и верни решение по шагам", save_as="check.md")
```
Или сами, из командной строки:
```powershell
python agent_hub\hub_cli.py send --from owner --to codex --prompt "Объясни, что делает main.py" --cwd C:\Users\name\project
```
Больше — в [docs/examples.md](docs/examples.md): командная строка, управление программами, фоновый браузер, ключи, свой агент.

## Установка
**Проще всего — через агента.** Скажите своему Claude Code, Codex или Antigravity:

> Установи мост из https://github.com/interaxialab/ai-agent-bridge по файлу INSTALL_AGENT.md. Спрашивай меня о правах агентов.

Агент проверит, что есть на компьютере, задаст вопросы (каких агентов подключить, кто кому может давать задачи, можно ли
давать задачи Claude Code), покажет таблицу прав и после вашего согласия подключит всё сам. Пароли и ключи он не спрашивает.

**Нужны:** Windows 10/11, Python 3.10+ (с python.org или через winget, не из Microsoft Store) и хотя бы один агент. Google
Chrome — для Gemini, Flow, Vids и музыки, Node.js — для фонового браузера и управления программами, ffmpeg — для монтажа, музыки
и озвучки. Codex — `npm install -g @openai/codex`, затем
`codex login`.

<details><summary>Вручную</summary>

```powershell
git clone https://github.com/interaxialab/ai-agent-bridge
cd ai-agent-bridge
python -m pip install -r requirements.txt
npm install -g agent-desktop @playwright/mcp
python bridge_onboard.py questions
```
Запишите ответы в `answers.json` (пример — в [INSTALL_AGENT.md](INSTALL_AGENT.md)), затем:

```powershell
python bridge_onboard.py apply answers.json
powershell -NoProfile -ExecutionPolicy Bypass -File .\bridge.ps1 install -DryRun
powershell -NoProfile -ExecutionPolicy Bypass -File .\bridge.ps1 install
powershell -NoProfile -ExecutionPolicy Bypass -File .\bridge.ps1 start
```
</details>

Установка меняет только настройки MCP выбранных агентов, автозапуск и ярлыки; копии прежних файлов — в
`agent_hub/state/setup_backups`. Если на ПК уже подключён мост из другой папки, она остановится и ничего не тронет. Личные
настройки (`bridge_local.json`) и права (`agent_hub/rules.local.json`) в git не попадают.

## Карта папок
| Папка / файл | Что там |
|---|---|
| `bridge.ps1` | управление: `status`, `start`, `stop`, `restart`, `doctor`, `install`, `test`, `show` |
| `bridge_config.py` | все пути и адреса |
| `bridge_onboard.py` | первая настройка: что есть на ПК, вопросы, права |
| `hidden_desktop.py` | скрытый рабочий стол |
| `secret_store.py`, `local_secrets.py` | зашифрованные ключи |
| `agent_hub/` | ядро, правила, служба, MCP-сервер, «Хаб агентов», проверки |
| `claude_bridge/` | MCP-сервер `team_bridge` для Claude Code |
| `gemini_bridge/` | Gemini, Flow, Vids и музыка в Chrome, озвучка |
| `codex_jio.ps1`, `second_antigravity.ps1` | второй Codex и второй Antigravity |
| `docs/` | инструкции с примерами и что делать при сбоях |

## Кто кому пишет
Ниже — правила до настройки. Ваши показывает `python bridge_onboard.py rights`.

<!-- agents-table:begin -->
<!-- Таблицу строит bridge_setup.py из agent_hub/rules.json (allow) и agent_hub/agents/; правьте их, не этот текст. -->
| Отправитель | Может писать |
|---|---|
| Claude Code, владелец (через team_bridge и «Хаб агентов») | всем, кроме `antigravity_main` |
| `antigravity_main` | `antigravity`, `argon`, `codex`, `codex_jio`, `deepseek`, `flow`, `hermes`, `music`, `neon`, `vids`, `voice` |
| `antigravity` | `argon`, `codex`, `codex_jio`, `deepseek`, `flow`, `hermes`, `music`, `neon`, `vids`, `voice` |
| `codex_jio` | `antigravity`, `argon`, `codex`, `deepseek`, `flow`, `hermes`, `music`, `neon`, `vids`, `voice` |
| `codex` | `antigravity`, `argon`, `codex_jio`, `deepseek`, `flow`, `hermes`, `music`, `neon`, `vids`, `voice` |
| `deepseek` | `antigravity`, `argon`, `codex`, `codex_jio`, `flow`, `hermes`, `music`, `neon`, `vids`, `voice` |
| `hermes` | `antigravity`, `argon`, `codex`, `codex_jio`, `deepseek`, `flow`, `music`, `neon`, `vids`, `voice` |
| `argon`, `neon`, `flow`, `vids`, `music`, `voice` | никому — только выполняют задачи |

**Кому какую задачу и на какой модели**

| Задача | Кому | Модель и уровень |
|---|---|---|
| короткий ответ, план, напоминание, Telegram | hermes | — |
| расчёты, таблицы, офисные файлы | deepseek | — |
| найти, перечислить, переформатировать, правка по образцу | codex | luna, low |
| описать картинку или скриншот, написать текст | codex | terra, low–medium |
| обычный код, тест, отладка | codex | sol, medium |
| запутанный баг, большая правка | codex | sol, high |
| sol на high не справилась или попросил владелец | codex | astra + model_reason |
| прочитать много файлов, собрать сводку | antigravity | helium, effort low–medium |
| ревью PR, безопасность, методика | antigravity | role; helium, effort high |
| отладка с неочевидными связями | antigravity | carbon + model_reason |
| большая задача из многих шагов | antigravity | orchestrator + model_reason |
| архитектура, доказательство, аудит боевого кода | antigravity | neon + model_reason; если шагов много — orchestrator-neon |
| второе независимое мнение | другая семья: после antigravity — codex, и наоборот | codex: sol, medium; antigravity: helium, high |
| сложная физика и математика, HTML-анимация, поиск в интернете | argon или neon | — |
| видео, монтаж, музыка, озвучка | flow или vids или music или voice | только если это и есть задача: тратит кредиты |

Берегите лимиты: начинайте с самого дешёвого варианта и поднимайтесь на одну ступень, только если он не справился; одну задачу не отправляйте сразу нескольким агентам; давайте пути к файлам, а не их текст.

Модели codex и codex_jio (model, effort): luna (low/medium/high, обычно medium) — простое и повторяемое: найти, перечислить, переформатировать, мелкая правка по образцу; расход в 20 раз меньше sol; terra (low/medium/high, обычно medium) — картинки, скриншоты, тексты; расход вдвое меньше sol; sol (low/medium/high/xhigh, обычно medium) — обычная: код, отладка, ревью; high — запутанный баг; astra (low/medium/high/xhigh, обычно medium) — только по просьбе владельца или если sol на high не справилась; расход в 4 раза больше sol. Без model — sol. Начинайте с дешёвой; astra и уровень xhigh — только с model_reason. Без подписки у codex_jio есть только luna: задача без model пойдёт на ней, а с явно указанной другой моделью — в codex; если и он недоступен, ответит luna с пометкой. Лимиты: `jio_quota` или `hub_cli.py quota`.
<!-- agents-table:end -->

После установки работают только те, кого вы выбрали. Передумали — повторите шаги 3–5 из [INSTALL_AGENT.md](INSTALL_AGENT.md).

## Инструкции
| Файл | О чём |
|---|---|
| [docs/examples.md](docs/examples.md) | задачи агентам, командная строка, программы Windows, браузер, ключи, свой агент |
| [docs/gemini_browser.md](docs/gemini_browser.md) | Gemini в браузере и файлы через Google Диск |
| [docs/media.md](docs/media.md) | видео, монтаж, музыка, озвучка |
| [docs/second_profile.md](docs/second_profile.md) | второй Codex и второй Antigravity |
| [docs/runbook.md](docs/runbook.md) | если что-то не отвечает |
| [docs/agent_bridge_guide.md](docs/agent_bridge_guide.md) | как всё устроено внутри |

## Безопасность
- Агенты получают доступ к программам и файлам вашего ПК. Давайте его только тем, кому доверяете.
- Служба и хаб слушают только `127.0.0.1`, запросы с веб-страниц служба отклоняет. Не открывайте порты 8765, 8767, 9222 и 9223 наружу: через 9222 и 9223 доступен
  Chrome с вашими входами.
- Управление сайтами Gemini, Flow, Vids и Flow Music через браузер зависит от их вёрстки и может не соответствовать условиям сервиса —
  проверьте их сами. Не используйте мост для обхода лимитов с помощью нескольких аккаунтов.
- Капчу, вход и подтверждения проходит человек.

## Чужие программы, на которых это работает
В репозиторий они не входят и ставятся отдельно:
- [agent-desktop](https://github.com/vercel-labs/agent-desktop) (Vercel Labs, Apache-2.0) — управление программами Windows.
- [Playwright MCP](https://github.com/microsoft/playwright-mcp) (Microsoft, Apache-2.0) — фоновый браузер.
