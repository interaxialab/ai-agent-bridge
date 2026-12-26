# Codex под пользователем Windows «Jio»: своё окно, свой вход в ChatGPT, ссылки открываются в браузере Jio.
#   codex_jio.ps1          — открыть приложение (так его запускает ярлык на рабочем столе)
#   codex_jio.ps1 -Login   — войти в аккаунт без приложения (codex login); -Status — проверить вход
# Программа та же, что у владельца (Магазин Windows), поэтому обновляется сама. Вход общий с агентом моста codex_jio.
param([switch]$Login, [switch]$Status, [string]$User = 'Jio', [string]$RunExe, [string]$RunArgs = '')
$ErrorActionPreference = 'Stop'

if ($RunExe) {
    # Эта часть уже работает под Jio.
    $env:CODEX_HOME = Join-Path $env:USERPROFILE '.codex'
    New-Item -ItemType Directory -Force $env:CODEX_HOME | Out-Null
    Set-Location $env:USERPROFILE
    if ($RunArgs) { & $RunExe $RunArgs.Split(' '); Start-Sleep -Seconds 4 }
    else { Start-Process -FilePath $RunExe -WorkingDirectory $env:USERPROFILE }
    exit
}

if ($Login -or $Status) {
    $exe = "$env:APPDATA\npm\node_modules\@openai\codex\node_modules\@openai\codex-win32-x64\vendor\x86_64-pc-windows-msvc\bin\codex.exe"
    $run = if ($Login) { 'login' } else { 'login status' }
} else {
    $app = Get-AppxPackage -Name OpenAI.Codex | Select-Object -First 1
    $exe = if ($app) { Join-Path $app.InstallLocation 'app\ChatGPT.exe' }
    $run = ''
}
if (-not $exe -or -not (Test-Path -LiteralPath $exe)) {
    Add-Type -AssemblyName System.Windows.Forms
    [void][Windows.Forms.MessageBox]::Show('Codex не найден: установите его из Магазина Windows.', 'Codex Jio')
    exit 1
}
$style = if ($run) { 'Normal' } else { 'Hidden' }
$inner = "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle $style -File \`"$PSCommandPath\`" -RunExe \`"$exe\`""
if ($run) { $inner += " -RunArgs \`"$run\`"" }
Start-Process -FilePath 'runas.exe' -ArgumentList "/user:$User", '/savecred', "`"$inner`"" -WindowStyle Hidden
