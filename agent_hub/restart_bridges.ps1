# Перезапуск мостов после правки кода — оставлен для совместимости.
# Теперь это bridge.ps1 restart (bridge_control.py): служба, MCP-серверы на старом коде
# (team_bridge, gemini_desktop, agent_hub) и окно Jio, если его MCP устарел и Jio ничем не занят.
# Запуск:  powershell -ExecutionPolicy Bypass -File restart_bridges.ps1 [-DryRun] [-ServiceOnly] [-Force]
param(
    [switch]$DryRun,
    [switch]$ServiceOnly,
    [switch]$Force
)
$bridge = Join-Path (Split-Path $PSScriptRoot -Parent) 'bridge.ps1'
$a = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $bridge, 'restart')
if ($DryRun) { $a += '-DryRun' }
if ($ServiceOnly) { $a += '-ServiceOnly' }
if ($Force) { $a += '-Force' }
& powershell @a
exit $LASTEXITCODE
