# Управление мостами ИИ-агентов на этом ПК.
#   bridge.ps1 status                       — одна таблица: служба, MCP-серверы, Jio, Hermes, Chrome, подключения
#   bridge.ps1 start | stop                 — запустить / остановить службу pc_bridge_service
#   bridge.ps1 restart [-DryRun] [-ServiceOnly] [-Force]
#                                           — привести всё к текущему коду (служба, MCP на старом коде, окно Jio)
#   bridge.ps1 doctor                       — проверить точки подключения мостов
#   bridge.ps1 install [-DryRun]            — привести их к нужному виду (копии прежних файлов — agent_hub\state\setup_backups)
#   bridge.ps1 install -Takeover            — забрать подключения у другой папки мостов на этом ПК
#   bridge.ps1 test [-Fast | -Live]         — проверки мостов (быстрые идут сами перед каждым коммитом)
#   bridge.ps1 show                         — показать скрытый рабочий стол агентов (вернуться — кнопкой вверху)
# Подробности — bridge_control.py, bridge_setup.py.
param(
    [Parameter(Position = 0)][ValidateSet('status', 'start', 'stop', 'restart', 'doctor', 'install', 'test', 'show')][string]$Command = 'status',
    [switch]$DryRun,
    [switch]$ServiceOnly,
    [switch]$Force,
    [switch]$Json,
    [switch]$Fast,
    [switch]$Live,
    [switch]$Takeover
)
$ErrorActionPreference = 'Stop'
$root = $PSScriptRoot
$env:PYTHONIOENCODING = 'utf-8'
[Console]::OutputEncoding = [Text.Encoding]::UTF8

# Python: записанный установкой, затем 3.10, затем запускалка py, затем python из PATH
$py = $null
$saved = Join-Path $root 'agent_hub\state\python_path.txt'
if (Test-Path -LiteralPath $saved) { $py = (Get-Content -LiteralPath $saved -Encoding Unicode -TotalCount 1).Trim() }
if (-not $py -or -not (Test-Path -LiteralPath $py)) { $py = Join-Path $env:LOCALAPPDATA 'Programs\Python\Python310\python.exe' }
if (-not (Test-Path -LiteralPath $py)) {
    $py = if (Get-Command py -ErrorAction SilentlyContinue) { 'py' } else { 'python' }
}

if ($Command -eq 'test') {
    $a = @((Join-Path $root 'agent_hub\bridge_audit_tests.py'))
    if ($Fast) { $a += '--fast' }
    if ($Live) { $a += '--live' }
} elseif ($Command -eq 'show') {
    $a = @((Join-Path $root 'hidden_desktop.py'), 'show')
} elseif ($Command -in @('doctor', 'install')) {
    $a = @((Join-Path $root 'bridge_setup.py'), $Command)
    if ($DryRun -and $Command -eq 'install') { $a += '--dry-run' }
    if ($Takeover -and $Command -eq 'install') { $a += '--takeover' }
} else {
    $a = @((Join-Path $root 'bridge_control.py'), $Command)
    if ($DryRun) { $a += '--dry-run' }
    if ($ServiceOnly) { $a += '--service-only' }
    if ($Force) { $a += '--force' }
    if ($Json) { $a += '--json' }
}
& $py @a
exit $LASTEXITCODE
