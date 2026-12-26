# Второй Antigravity под отдельным пользователем Windows «Jio»: своё окно, свой вход, свои лимиты.
#   second_antigravity.ps1 -Setup   — один раз: права на папки, копия программы, вопрос о пароле Jio
#   second_antigravity.ps1          — открыть окно (так его запускает и мост)
#   second_antigravity.ps1 -Prepare — только обновить копию программы и настройки, окно не открывать
# Пользователя создаёт человек: net user Jio * /add (терминал администратора). Подробно — docs/second_profile.md.
param([switch]$Setup, [switch]$Prepare)
$ErrorActionPreference = 'Stop'

$user = 'Jio'                                            # это имя мост узнаёт в своём коде
$main = Join-Path $env:LOCALAPPDATA 'Programs\antigravity'
$copy = Join-Path $env:PUBLIC 'Antigravity_Jio_Bin'      # общая копия программы: в чужой профиль Windows не пускает
$share = Join-Path $env:PUBLIC 'Antigravity_Jio_Config'  # через неё Jio получает GEMINI.md и настройки MCP
$bat = Join-Path $env:PUBLIC 'run_jio_agy.bat'
$gemini = Join-Path $env:USERPROFILE '.gemini'

if (-not (Test-Path (Join-Path $main 'Antigravity.exe'))) { throw "Antigravity не найден: $main" }

function Grant([string]$path, [string]$right) {
    if (-not (Test-Path -LiteralPath $path)) { return }
    Write-Host "Права для ${user}: $path ($right)"
    & icacls.exe $path /grant "${user}:(OI)(CI)$right" /C /Q | Out-Null
    if ($LASTEXITCODE) { throw "icacls: $path, код $LASTEXITCODE" }
}

function Test-Changed([string]$rel) {
    $a = Get-Item (Join-Path $main $rel) -ErrorAction SilentlyContinue
    $b = Get-Item (Join-Path $copy $rel) -ErrorAction SilentlyContinue
    if (-not $a) { return $false }
    return (-not $b) -or ($a.Length -ne $b.Length) -or ($a.LastWriteTimeUtc -ne $b.LastWriteTimeUtc)
}

function Test-Busy([string]$file) {
    # Файл запущенной программы нельзя открыть на запись. Чужие процессы не закрываем.
    if (-not (Test-Path -LiteralPath $file)) { return $false }
    try { [IO.File]::Open($file, 'Open', 'ReadWrite', 'None').Close(); return $false } catch { return $true }
}

# 1. Копия программы: обновляется вместе с основной, пока второе окно закрыто.
if ((Test-Changed 'resources\bin\language_server.exe') -or (Test-Changed 'resources\app.asar')) {
    if ((Test-Busy (Join-Path $copy 'Antigravity.exe')) -or (Test-Busy (Join-Path $copy 'resources\bin\language_server.exe'))) {
        Write-Host 'Второе окно открыто: копия программы обновится при следующем запуске.'
    } else {
        & robocopy.exe $main $copy /MIR /R:2 /W:2 /NFL /NDL /NP /NJH /NJS | Out-Null
        if ($LASTEXITCODE -gt 7) { throw "robocopy: код $LASTEXITCODE" }
    }
}

# 2. Правила и настройки MCP. В mcp_config.json бывают ключи, поэтому папку видят только двое.
if (-not (Test-Path $share)) {
    New-Item -ItemType Directory $share | Out-Null
    & icacls.exe $share /inheritance:r /grant "${env:USERNAME}:(OI)(CI)F" "${user}:(OI)(CI)RX" /Q | Out-Null
    if ($LASTEXITCODE) { Remove-Item $share; throw "icacls: $share. Есть ли пользователь ${user}?" }
}
foreach ($f in 'GEMINI.md', 'config\mcp_config.json') {
    $src = Join-Path $gemini $f
    if (Test-Path $src) { Copy-Item $src $share -Force }
}

# 3. Что выполнится уже под Jio.
$npm = Join-Path $env:APPDATA 'npm'
$saved = Join-Path $PSScriptRoot 'agent_hub\state\python_path.txt'          # его пишет установка моста
$python = if (Test-Path $saved) { Split-Path ((Get-Content $saved -Raw).Trim()) } else { Split-Path (Get-Command python.exe).Source }
@"
@echo off
chcp 65001 >nul
if not exist "%USERPROFILE%\.gemini\config" mkdir "%USERPROFILE%\.gemini\config"
if not exist "%USERPROFILE%\.gemini\antigravity" mkdir "%USERPROFILE%\.gemini\antigravity"
if exist "$share\GEMINI.md" copy /y "$share\GEMINI.md" "%USERPROFILE%\.gemini\GEMINI.md" >nul
if exist "$share\mcp_config.json" copy /y "$share\mcp_config.json" "%USERPROFILE%\.gemini\config\mcp_config.json" >nul
icacls "%USERPROFILE%\.gemini\antigravity" /grant "${env:USERNAME}:(OI)(CI)F" /C /Q >nul 2>&1
set "NODE_PATH=$npm\node_modules"
set "PATH=$python;$python\Scripts;$npm;%PATH%"
start "" "$copy\Antigravity.exe"
"@ | ForEach-Object { [IO.File]::WriteAllText($bat, ($_ -replace "`r?`n", "`r`n"), (New-Object Text.UTF8Encoding $false)) }

if ($Setup) {
    # Мост, Python и npm лежат в вашем профиле: без этих прав второй Antigravity не запустит инструменты моста.
    Grant $PSScriptRoot 'M'
    Grant $python 'RX'
    Grant $npm 'RX'
    Write-Host "Сейчас Windows спросит пароль ${user} и запомнит его в диспетчере учётных данных."
    & runas.exe "/user:$user" /savecred 'cmd /c exit'
    if ($LASTEXITCODE) { throw 'Вход не получился: проверьте пароль и повторите -Setup.' }
    Write-Host 'Готово. Открыть окно: second_antigravity.ps1'
    exit
}
if ($Prepare) { exit }

Start-Process runas.exe -ArgumentList "/user:$user", '/savecred', "`"$bat`"" -WorkingDirectory $copy -WindowStyle Hidden
