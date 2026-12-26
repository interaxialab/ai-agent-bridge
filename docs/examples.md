# Примеры: как агенты и вы пользуетесь мостом

Подробно о частях: [Gemini в браузере](gemini_browser.md), [медиа](media.md), [второй Codex и Antigravity](second_profile.md).

## Дать задачу другому агенту
Адресаты: `claude`, `codex`, `antigravity`, `deepseek`, `hermes`, `argon`, `neon`, `flow`, `vids`, `music`, `voice` — из тех, что вы подключили.

```text
ask_agent(to="codex", prompt="Напиши тесты для utils/date.py", cwd="C:\\Users\\name\\project")
ask_agent(to="antigravity", prompt="Проверь правку", role="reviewer", cwd="C:\\Users\\name\\project")
ask_agent(to="hermes", prompt="Собери сводку новостей по теме …", save_as="news.md")
ask_agent(to="deepseek", prompt="Придумай 5 вариантов заголовка для …")
```
- Другой агент не видит ваш разговор: пишите задачу целиком, с путями и тем, что считать готовым.
- `session` продолжает прошлый разговор, `role`, `model` и `effort` есть не у всех.
- Дорогой модели нужен `model_reason` — почему не хватает обычной.
- Агент `claude` закрыт, пока вы не разрешите писать ему при установке.

## Командная строка
```powershell
python agent_hub\hub_cli.py agents --from owner
python agent_hub\hub_cli.py send --from owner --to codex --prompt "Объясни, что делает main.py" --cwd C:\Users\name\project
python agent_hub\hub_cli.py send --from owner --to antigravity --prompt-file task.md --role reviewer
python agent_hub\hub_cli.py log
python agent_hub\hub_cli.py chain <номер>
python agent_hub\hub_cli.py quota
python agent_hub\hub_cli.py limits
```
`owner` — это вы. `log` — последние задачи, `chain` — кто кому писал по одной задаче, `quota` — остаток Antigravity и Codex, `limits` — кто
на паузе.

## Управление программами Windows
Программа, запущенная агентом, открывается на скрытом столе и вам не мешает.

```text
desktop_action(action="launch", app="notepad.exe")                      → в ответе id окна
desktop_snapshot(window_id="w-123")                                     → кнопки и поля с номерами @…
desktop_action(action="type_text", ref="@s1:e2", text="Привет")
desktop_action(action="press", keys="ctrl+s", window_id="w-123")
```
Если программа не показывает свои кнопки, работайте по картинке:
```text
desktop_action(action="find_text", window_id="w-123", text="Сохранить")  → x, y
desktop_action(action="click_point", window_id="w-123", x=412, y=188)
```
Несколько шагов одним вызовом:
```text
desktop_batch(steps=[
  {"action": "type_text", "ref": "@s1:e2", "text": "Отчёт"},
  {"action": "press", "keys": "enter", "window_id": "w-123"},
  {"action": "wait", "ms": 500},
  {"action": "snapshot", "window_id": "w-123"}
])
```
Нужен `npm install -g agent-desktop`. Посмотреть скрытый стол — `bridge.ps1 show`.

## Фоновый браузер
Сервер `bridge_browser` подключается к Antigravity: у каждой задачи свой Chrome без окна и без ваших входов. Инструменты — из
[Playwright MCP](https://github.com/microsoft/playwright-mcp):
```text
browser_navigate(url="http://localhost:3000")
browser_snapshot()
browser_take_screenshot(filename="page.png")
```
Нужны Node.js, Chrome и `npm install -g @playwright/mcp`.

## Ключи API
Добавляйте в «Хабе агентов» → «Ключи». Проверить, что хранилище читается, без показа ключей:
```powershell
python secret_store.py status
```
Взять ключ в своём скрипте:
```python
from local_secrets import get_secret

key = get_secret("google", "tts", env="GEMINI_API_KEY")   # провайдер, для кого, запасная переменная
```

## Добавить своего агента
Один файл `agent_hub/agents/myagent.py`:
```python
"""Мой агент: что он делает."""
from . import Agent, Call


async def _call(c: Call) -> str:
    return f"Сделано: {c.prompt[-100:]}"


AGENT = Agent(name="myagent", kind="web", call=_call, order=90, title="Мой агент", app_kind="исполнитель", color="#64748b",
              description="Что умеет и какую задачу ему давать.")
```
И строки в разделе `allow` файла `agent_hub/rules.local.json`: `"myagent": []` (сам никому не пишет) и `"myagent"` в списках тех, кто может
ему писать. Затем `bridge.ps1 restart` и переподключение MCP. Он сразу появится в `ask_agent` и «Хабе агентов».
