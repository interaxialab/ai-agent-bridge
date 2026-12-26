# Второй Codex и второй Antigravity

Зачем: отдельный рабочий аккаунт для задач агентов. Ваше личное окно остаётся вам, его чаты и настройки агенты не занимают. Нужны
не все: можно подключить только второй Codex, только второй Antigravity или ничего. Не используйте это для обхода лимитов.

В коде второй профиль называется `Jio`. Имя пользователя Windows должно быть именно таким.

## Второй Codex, простой способ
Тот же пользователь Windows, другая папка входа:

```powershell
New-Item -ItemType Directory -Force "$env:USERPROFILE\.codex-2"
$env:CODEX_HOME = "$env:USERPROFILE\.codex-2"
codex login
codex login status
```
Откроется браузер: выберите второй аккаунт. Закройте этот терминал — переменная нужна только для входа.

При установке выберите `codex` и `codex_jio`, а в `codex_second` — `folder`:
```json
{ "agents": ["claude", "codex", "codex_jio"], "codex_second": "folder" }
```
Дальше обращайтесь просто к `codex`: мост сначала отдаёт задачу `codex_jio`, а при исчерпанном лимите, отсутствии входа или нужной модели —
основному. Порядок меняет раздел `prefer` в `agent_hub/rules.local.json`; без него `codex` — всегда основной.

```text
ask_agent(to="codex", prompt="Найди причину падения теста test_login и исправь", cwd="C:\\Users\\name\\project")
ask_agent(to="codex", prompt="Проверь эту правку как второй рецензент", model="sol", effort="medium", cwd="C:\\Users\\name\\project")
```

## Второй пользователь Windows
Нужен для второго Antigravity: он хранит вход в профиле Windows, и двух аккаунтов у одного пользователя не бывает.

1. Создайте пользователя в терминале администратора. Пароль Windows спросит сама:
   ```powershell
   net user Jio * /add
   ```
2. Один раз войдите под ним в Windows, чтобы появилась папка `C:\Users\Jio`, и вернитесь к себе.

## Второй Antigravity
Обычный Antigravity уже должен быть установлен. Из папки моста:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\second_antigravity.ps1 -Setup
powershell -NoProfile -ExecutionPolicy Bypass -File .\second_antigravity.ps1
```
`-Setup` копирует программу в `C:\Users\Public\Antigravity_Jio_Bin`, даёт пользователю Jio права на папку моста, Python и npm и просит
Windows запомнить пароль. Вторая команда открывает окно; войдите в нём в рабочий аккаунт. Затем повторите настройку моста: она
увидит второе окно сама.

```powershell
python bridge_onboard.py apply answers.json
powershell -NoProfile -ExecutionPolicy Bypass -File .\bridge.ps1 install
powershell -NoProfile -ExecutionPolicy Bypass -File .\bridge.ps1 restart
```
При каждом запуске скрипт обновляет копию программы вслед за основной и переносит ваши `GEMINI.md` и `mcp_config.json`. Файл
`mcp_config.json` второго профиля при этом заменяется. Дальше мост открывает окно сам, на скрытом рабочем столе.

Ярлык на рабочий стол:
```powershell
$s = (New-Object -ComObject WScript.Shell).CreateShortcut([Environment]::GetFolderPath('Desktop') + '\Antigravity Jio.lnk')
$s.TargetPath = 'powershell.exe'
$s.Arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$PWD\second_antigravity.ps1`""
$s.Save()
```

```text
ask_agent(to="antigravity", prompt="Проверь правку в src/login", role="reviewer", cwd="C:\\Users\\name\\project")
```
Папку проекта второй пользователь тоже должен видеть. Дайте права только на неё:
```powershell
icacls "C:\Users\name\project" /grant "Jio:(OI)(CI)M"
```

## Второй Codex у второго пользователя
Полностью отдельный: своё приложение и свой браузер. Приложение Codex — из Microsoft Store, программа для моста — `npm install -g @openai/codex`.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\codex_jio.ps1 -Login
powershell -NoProfile -ExecutionPolicy Bypass -File .\codex_jio.ps1 -Status
powershell -NoProfile -ExecutionPolicy Bypass -File .\codex_jio.ps1
```
Если Windows ещё не помнит пароль Jio, сначала выполните `runas /user:Jio /savecred "cmd /c exit"`. Последняя команда открывает само
приложение. Чтобы мост видел этот вход, под пользователем Jio дайте права себе (замените `name`):
```powershell
icacls "$env:USERPROFILE\.codex" /grant "name:(OI)(CI)F" /T
```
В ответах установки — `"codex_second": "windows_user"`.

## Безопасность
- `/savecred` хранит пароль Jio в диспетчере Windows. Любая программа под вашим пользователем сможет запускать команды от имени Jio.
  Не давайте Jio прав администратора. Забыть пароль: `cmdkey /list`, затем `cmdkey /delete:…`.
- Второй профиль — это разделение аккаунтов, а не песочница: ему открыты папка моста и всё, на что вы дали права.
- Не закрывайте Antigravity командой `taskkill /IM`: она закроет и ваше окно.
