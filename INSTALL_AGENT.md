# Установка моста агентом

Файл для ИИ-агента (Claude Code, Codex, Antigravity и других), которому человек сказал «установи этот мост». Идите по шагам и
говорите с человеком на его языке, коротко и без жаргона.

## Правила
- Решения о правах принимает человек. Не выбирайте за него и не расширяйте права «для удобства».
- Перед скачиванием программ и перед записью в настройки агентов скажите, что именно будет сделано, и дождитесь согласия.
- Пароли, ключи и коды в чат не просите и не принимайте. Входит в аккаунты человек сам.
- Окна и программы человека не закрывайте.
- Если шаг не прошёл, остановитесь и покажите ошибку. Не правьте настройки агентов руками в обход установщика.

Все команды `bridge.ps1` запускайте так, в PowerShell из папки репозитория:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\bridge.ps1 status
```

## 1. Подготовка
Нужны Windows 10/11 и Python 3.10 или новее **с python.org или через winget**. Python из Microsoft Store не подходит: Windows
прячет его файлы от других программ. Если чего-то нет, предложите человеку (это скачивание, нужно согласие):

```powershell
winget install --id Python.Python.3.13 -e
winget install --id OpenJS.NodeJS.LTS -e
```

Репозиторий должен лежать там, где останется: агенты будут запускать мост из этой папки. Если он в «Загрузках» или во
временной папке, предложите перенести, например в `Documents\ai-agent-bridge`.

## 2. Что есть на этом ПК
```powershell
python -m pip install -r requirements.txt
npm install -g agent-desktop @playwright/mcp
python bridge_onboard.py detect
```
- `npm` нужен только для управления программами (`agent-desktop`) и фонового браузера. Без них мост работает.
- `other_bridge_copies` не пустой — **мост уже подключён из другой папки. Остановитесь** и скажите человеку. Установщик сам
  ничего не тронет; `-Takeover` используйте, только если человек прямо попросил заменить старую копию.
- `python.from_store: true` или `python.ok: false` — вернитесь к шагу 1.
- `agents` со значением `null` на этом ПК не найдены: их не предлагайте. Codex ищется там, куда его ставит
  `npm install -g @openai/codex`; приложения из Microsoft Store для моста мало. Входит человек сам: `codex login`.

## 3. Вопросы человеку
```powershell
python bridge_onboard.py questions
```
Команда выдаёт вопросы под этот ПК. Задайте их по одному, если есть инструмент для вопросов — через него. Для каждого:
- перескажите вопрос простыми словами и предложите вариант из `default` первым, с пометкой «рекомендую»;
- `if` — задавайте, только если условие выполнено;
- `note` — скажите человеку, это про риск или расход лимитов.

Главное — **кто кому может давать задачи**:

| Ответ | Что значит |
|---|---|
| `claude_only` (рекомендуется) | Задачи раздают только человек и Claude Code. Остальные выполняют и отвечают |
| `everyone` | Любой агент может поручить задачу любому, кроме Claude Code |
| `custom` | По каждому агенту отдельно: «Кому может давать задачи Antigravity?», затем следующий |

Отдельно спросите, можно ли другим агентам давать задачи самому Claude Code (`claude_inbound`). Предупредите: он правит файлы
и расходует лимит человека. Без явного «да» оставьте пустым.

Ответы запишите в `answers.json` в папке репозитория (в git он не попадает):

```json
{
  "agents": ["claude", "antigravity", "hermes"],
  "antigravity_shared": true,
  "rights": "custom",
  "custom_rights": {"antigravity": ["hermes"], "hermes": []},
  "claude_inbound": [],
  "max_depth": 2,
  "per_hour": 20,
  "project_dir": "C:\\Users\\name\\project",
  "autostart": true,
  "shortcuts": true,
  "google_account": {"email": "", "subscription": false}
}
```
Ответы, которых нет, берутся по умолчанию. Чтобы ограничить и Claude Code, добавьте в `custom_rights` строку `"claude"`; без неё
он пишет всем подключённым.

## 4. Показать права и записать
```powershell
python bridge_onboard.py apply answers.json --dry-run
```
Покажите человеку таблицу «Кто кому пишет» и спросите, всё ли верно. После «да»:

```powershell
python bridge_onboard.py apply answers.json
```

## 5. Подключить агентов
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\bridge.ps1 install -DryRun
```
Покажите список файлов, которые изменятся. Это настройки MCP выбранных агентов, автозапуск и ярлыки; чужие настройки в этих
файлах сохраняются, копии прежних — в `agent_hub\state\setup_backups`. После согласия:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\bridge.ps1 install
powershell -NoProfile -ExecutionPolicy Bypass -File .\bridge.ps1 start
powershell -NoProfile -ExecutionPolicy Bypass -File .\bridge.ps1 doctor
```
Если Windows или антивирус что-то спросит, решает человек.

## 6. Проверить
1. Человек переподключает MCP: в Claude Code — новая сессия или `/mcp` → Reconnect, Codex, Antigravity и Hermes — перезапуск.
2. Вызовите `bridge_status` (сервер `team_bridge`) или `list_agents` (сервер `agent_hub`): должны быть видны только разрешённые агенты.
3. С согласия человека отправьте одному подключённому агенту пробную задачу «ответь словом готово»: она расходует его лимит.
4. Для Gemini и Flow откроется отдельное окно Chrome: человек входит в Google сам. Окна агентов показывает `bridge.ps1 show`.

## 7. Отчёт
Скажите, какие агенты подключены, кто кому может писать, что проверено, а что нет, и удалите `answers.json`.

## Потом
- **Сменить права:** повторите шаги 3–5 и перезапустите (`bridge.ps1 restart`), затем переподключите MCP.
  Посмотреть текущие — `python bridge_onboard.py rights`.
- **Обновить:** `git pull`, затем `bridge.ps1 install` и `bridge.ps1 restart`. Личные настройки и права не затираются.
- **Удалить:** `bridge.ps1 stop`; уберите серверы `team_bridge`, `gemini_desktop`, `agent_hub`, `bridge_browser` из настроек
  MCP (`~/.claude.json`, `~/.gemini/config/mcp_config.json`, `~/.codex/config.toml`, `config.yaml` Hermes), раздел между метками `bridge:begin` и
  `bridge:end` в `~/.gemini/GEMINI.md`, файл `Agent_Hub_Bridge.vbs` из автозагрузки, два ярлыка с рабочего стола и саму папку.

## Чего права не делают
Они действуют для задач, которые идут через мост, и не мешают агенту сделать то, что ему и так разрешено на этом ПК. Это
порядок в работе агентов, а не защита от вредоносной программы.
