# ai-agent-bridge

Локальный мост для Windows: ИИ-агенты на одном компьютере (Claude Code, Antigravity, DeepSeek Harness, Hermes, Gemini и
Google Flow в Chrome) дают друг другу задачи, пользуются общими инструментами и не мешают человеку за этим же ПК.

> Local Windows bridge that lets several AI agents (Claude Code, Antigravity, DeepSeek Harness, Hermes, Gemini / Flow in
> Chrome) call each other over MCP, share desktop and browser tools, and run their windows on a separate hidden desktop.
> Docs and code comments are in Russian.

[![Установка с нуля](https://github.com/interaxialab/ai-agent-bridge/actions/workflows/install.yml/badge.svg)](https://github.com/interaxialab/ai-agent-bridge/actions/workflows/install.yml)
Установка проверяется на чистой Windows при каждом обновлении.

Это обезличенная копия личной рабочей системы: имена (`owner`) и аккаунты заменены примерами. Antigravity может работать в двух
режимах: ваше обычное окно или отдельное под вторым пользователем Windows (в коде он называется `Jio`).

## Что умеет
- **Один вход для всех агентов** — `ask_agent(to, prompt)` через MCP или командную строку. Кто кому может писать, задаёт
  `agent_hub/rules.json`; цепочки ограничены по глубине, рекурсия отклоняется.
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

## Установка
**Проще всего — через агента.** Скажите своему Claude Code или Antigravity:

> Установи мост из https://github.com/interaxialab/ai-agent-bridge по файлу INSTALL_AGENT.md. Спрашивай меня о правах агентов.

Агент проверит, что есть на компьютере, задаст вопросы (каких агентов подключить, кто кому может давать задачи, можно ли
давать задачи Claude Code), покажет таблицу прав и после вашего согласия подключит всё сам. Пароли и ключи он не спрашивает.

**Нужны:** Windows 10/11, Python 3.10+ (с python.org или через winget, не из Microsoft Store) и хотя бы один агент. Google
Chrome и Node.js — для Gemini, Flow, фонового браузера и управления программами.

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
| `gemini_bridge/` | Gemini и Flow в Chrome |
| `docs/` | что делать при сбоях и как устроены мосты |

## Кто кому пишет
Ниже — правила до настройки. Ваши показывает `python bridge_onboard.py rights`.

<!-- agents-table:begin -->
<!-- Таблицу строит bridge_setup.py из agent_hub/rules.json (allow) и agent_hub/agents/; правьте их, не этот текст. -->
| Отправитель | Может писать |
|---|---|
| Claude Code, владелец (через team_bridge и «Хаб агентов») | всем, кроме `antigravity_main` |
| `antigravity_main` | `antigravity`, `argon`, `deepseek`, `flow`, `hermes`, `neon` |
| `antigravity` | `argon`, `deepseek`, `flow`, `hermes`, `neon` |
| `deepseek` | `antigravity`, `argon`, `flow`, `hermes`, `neon` |
| `hermes` | `antigravity`, `argon`, `deepseek`, `flow`, `neon` |
| `argon`, `neon`, `flow` | никому — только выполняют задачи |
<!-- agents-table:end -->

## Безопасность
- Агенты получают доступ к программам и файлам вашего ПК. Давайте его только тем, кому доверяете.
- Служба и хаб слушают только `127.0.0.1`, запросы с веб-страниц служба отклоняет. Не открывайте порты 8765, 8767, 9222 и 9223 наружу: через 9222 и 9223 доступен
  Chrome с вашими входами.
- Управление сайтами Gemini и Flow через браузер зависит от их вёрстки и может не соответствовать условиям сервиса —
  проверьте их сами. Не используйте мост для обхода лимитов с помощью нескольких аккаунтов.
- Капчу, вход и подтверждения проходит человек.

## Чужие программы, на которых это работает
В репозиторий они не входят и ставятся отдельно:
- [agent-desktop](https://github.com/vercel-labs/agent-desktop) (Vercel Labs, Apache-2.0) — управление программами Windows.
- [Playwright MCP](https://github.com/microsoft/playwright-mcp) (Microsoft, Apache-2.0) — фоновый браузер.
