Ежедневная полная ревизия и авто-починка мостов (без предварительного фильтра).

ГЛАВНЫЕ ПРАВИЛА БЕЗОПАСНОСТИ И ГРАНИЦ:
1. Работай СТРОГО внутри `C:\Users\Owner\Desktop\ai-agent-bridge` (и конфигураций мостов в `~/.gemini/config/`, `~/.claude.json`, `%USERPROFILE%\Desktop\Gemini.lnk`, если они сломаны).
2. КАТЕГОРИЧЕСКИ ЗАПРЕЩЕНО изменять файлы в основном репозитории `C:\Users\Owner\Desktop\project` (там действуют `AGENTS.md` и PR-режим).
3. Не отправляй лишних спам-задач живым агентам (Argon, Flow, Telegram), если живые процессы не сломаны; не убивай активный lock, если в `.owner` живой молодой процесс!
4. `ai-agent-bridge` — git-репозиторий. Копии `.bak` НЕ создавай. Перед правками проверь `git status`; после правок и зелёных тестов сделай коммит `git commit -m "fix(<мост>): что сделано"`. Откат — `git diff` / `git checkout -- <файл>`. Ключи и пароли в код не вписывай: они в `Desktop\api_keys.json`, в коде — `local_secrets.get_secret(...)`.

ОБЯЗАТЕЛЬНЫЙ ПОРЯДОК ПОЛНОЙ РЕВИЗИИ (ВЫПОЛНЯТЬ КАЖДЫЙ РАЗ ЦЕЛИКОМ):
1. Прогон автоматического набора тестов:
   `C:\Users\Owner\AppData\Local\Programs\Python\Python310\python.exe C:\Users\Owner\Desktop\ai-agent-bridge\agent_hub\bridge_audit_tests.py`
2. Полный аудит кода всех мостов (прочитай файлы, проверь деградации, устаревшие пути/версии/модели, логику фокуса окна и подтверждения модальных диалогов, единичный экземпляр службы, флаги анти-троттлинга Chromium/Electron):
   - `C:\Users\Owner\Desktop\ai-agent-bridge\agent_hub\hub.py`
   - `C:\Users\Owner\Desktop\ai-agent-bridge\agent_hub\pc_bridge_service.py`
   - `C:\Users\Owner\Desktop\ai-agent-bridge\agent_hub\agent_launcher.py`
   - `C:\Users\Owner\Desktop\ai-agent-bridge\agent_hub\claude_client.py`
   - `C:\Users\Owner\Desktop\ai-agent-bridge\agent_hub\desktop_bridge.py`
   - `C:\Users\Owner\Desktop\ai-agent-bridge\agent_hub\hub_mcp.py`
   - `C:\Users\Owner\Desktop\ai-agent-bridge\agent_hub\vpn_guard.py`
   - `C:\Users\Owner\Desktop\ai-agent-bridge\agent_hub\rules.json`
   - `C:\Users\Owner\Desktop\ai-agent-bridge\gemini_bridge\gemini_bridge.py`
   - `C:\Users\Owner\Desktop\ai-agent-bridge\gemini_bridge\flow_bridge.py`
   - `C:\Users\Owner\Desktop\ai-agent-bridge\gemini_bridge\gemini_desktop_mcp.py`
   - `C:\Users\Owner\Desktop\ai-agent-bridge\claude_bridge\antigravity_client.py`
   - `C:\Users\Owner\Desktop\ai-agent-bridge\claude_bridge\claude_unified_mcp.py`
   - `C:\Users\Owner\Desktop\ai-agent-bridge\claude_bridge\gemini_client.py`
3. Проверка логов и состояния окружения:
   - Прочитай последние 120 строк `C:\Users\Owner\Desktop\ai-agent-bridge\agent_hub\log\pc_bridge.log`.
   - Выполни `python C:\Users\Owner\Desktop\ai-agent-bridge\agent_hub\hub_cli.py limits` и проверь `agent_hub/state/bad_keys.json` — нет ли зависших cooldown/битых ключей.
   - Опроси `http://127.0.0.1:8767/api/status` и проверь статус агентов (`agent_launcher.get_agents_status()`).
   - Если `Gemini.exe` или Flow Chrome сейчас запущены, проверь доступность `http://127.0.0.1:9222/json/version` / `9223/json/version` и флаги командной строки живых процессов.
4. Авто-починка (если найдены проблемы или `[WARN]`/`[FAIL]`):
   - Если `Desktop\Gemini.lnk` указывает на устаревшую версию `Gemini.exe` или потерял CDP/анти-троттлинг флаги — обнови ярлык на актуальный `Gemini.exe` со всеми флагами.
   - Если `pc_bridge_service.py` не запущен или запущен в 2+ копиях или завис — аккуратно оставь 1 здоровый экземпляр (запуск через `wscript.exe C:\Users\Owner\Desktop\ai-agent-bridge\agent_hub\run_pc_bridge.vbs`).
   - Если найден баг в коде моста или селекторах — сделай точечную правку (отдельным коммитом git), добавь регрессионный тест в `bridge_audit_tests.py` и заново прогони `bridge_audit_tests.py` до `ALL_BRIDGE_AUDIT_TESTS_PASSED`.
5. Отчёт:
   - Сохрани краткий структурированный отчёт за текущую дату в `C:\Users\Owner\Desktop\ai-agent-bridge\agent_hub\log\daily_audit_YYYY-MM-DD.md` (что проверено, статус служб, найденные проблемы, применённые правки, итог `bridge_audit_tests.py`, что не проверялось).
   - Верни итоговый отчёт в ответе.
