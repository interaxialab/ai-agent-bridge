# Инструкции агенту

Это локальный мост между ИИ-агентами для Windows.

- **Человек просит установить, настроить или подключить мост** — работайте строго по [INSTALL_AGENT.md](INSTALL_AGENT.md):
  там вопросы, которые нужно задать человеку, и порядок команд. Права агентов выбирает человек, не вы.
- **Человек просит сменить права агентов** — раздел «Потом» того же файла.
- **Что-то сломалось** — `docs/runbook.md`, начните с `bridge.ps1 status` и `bridge.ps1 doctor`.
- **Правите код** — после правок `bridge.ps1 test -Fast`; секреты, `bridge_local.json` и `agent_hub/rules.local.json` в git
  не добавляйте.

EN: to install, follow INSTALL_AGENT.md step by step and ask the user its questions in the user's language. The user, not the
agent, decides which agents may send tasks to which.
