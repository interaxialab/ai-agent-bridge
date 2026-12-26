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
- `ffmpeg: null` — агенты `vids`, `music` и `voice` недоступны. Если человеку нужны монтаж, музыка или озвучка, предложите
  `winget install --id Gyan.FFmpeg -e`, откройте новый терминал и повторите `detect`.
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

Перед вопросом «каких агентов подключить» коротко объясните, что есть. Решает человек, ничего не навязывайте и не пропускайте:

| Агент | Коротко | Подробно |
|---|---|---|
| `argon`, `neon` | Gemini на сайте, в отдельном Chrome: поиск, расчёты, анимации | [docs/gemini_browser.md](docs/gemini_browser.md) |
| `flow`, `vids`, `music`, `voice` | видео, монтаж, музыка, озвучка; тратят лимиты сервисов | [docs/media.md](docs/media.md) |
| `codex_jio` | второй Codex с отдельным входом, например рабочим | [docs/second_profile.md](docs/second_profile.md) |
| второй Antigravity | отдельное окно под вторым пользователем Windows; настраивается до шага 4 | [docs/second_profile.md](docs/second_profile.md) |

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
  "agents": ["claude", "codex", "codex_jio", "antigravity", "hermes", "argon", "vids", "voice"],
  "antigravity_shared": true,
  "rights": "custom",
  "custom_rights": {"antigravity": ["hermes"], "hermes": []},
  "claude_inbound": [],
  "max_depth": 2,
  "per_hour": 20,
  "project_dir": "C:\\Users\\name\\project",
  "autostart": true,
  "shortcuts": true,
  "codex_second": "folder",
  "voice_engine": "gemini",
  "google_account": {"email": "", "subscription": false}
}
```
Это пример со всем сразу: оставьте только то, что выбрал человек. Ответы, которых нет, берутся по умолчанию. Чтобы ограничить и Claude Code, добавьте в `custom_rights` строку `"claude"`; без неё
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
4. Для Gemini, Flow, Vids и музыки откроется отдельное окно Chrome: человек входит в Google сам. Окна агентов показывает
   `bridge.ps1 show`. Проверить вход без трат: `python gemini_bridge\vids_bridge.py check`, `python gemini_bridge\flow_music.py check`.
5. Для озвучки человек сам добавляет ключ в «Хабе агентов» → «Ключи» (для кого — `tts`). Для второго Codex — входит по
   [docs/second_profile.md](docs/second_profile.md) и повторяет `bridge.ps1 install`, чтобы и он видел мост.
6. Flow, Vids с ИИ-клипами, музыку и озвучку для проверки не запускайте: они тратят лимиты. Только если человек попросил.

## 7. Отчёт
Скажите, какие агенты подключены, кто кому может писать, что проверено, а что нет, и удалите `answers.json`.

## Потом
- **Сменить права или добавить агента:** повторите шаги 3–5 и перезапустите (`bridge.ps1 restart`), затем переподключите MCP.
  Посмотреть текущие — `python bridge_onboard.py rights`.
- **Обновить:** `git pull`, затем `bridge.ps1 install` и `bridge.ps1 restart`. Личные настройки и права не затираются.
- **Удалить:** `bridge.ps1 stop`; уберите серверы `team_bridge`, `gemini_desktop`, `agent_hub`, `bridge_browser` из настроек
  MCP (`~/.claude.json`, `~/.gemini/config/mcp_config.json`, `~/.codex/config.toml`, `config.yaml` Hermes), раздел между метками `bridge:begin` и
  `bridge:end` в `~/.gemini/GEMINI.md`, файл `Agent_Hub_Bridge.vbs` из автозагрузки, два ярлыка с рабочего стола и саму папку.

## Чего права не делают
Они действуют для задач, которые идут через мост, и не мешают агенту сделать то, что ему и так разрешено на этом ПК. Это
порядок в работе агентов, а не защита от вредоносной программы.
