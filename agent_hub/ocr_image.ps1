# Распознаёт текст на картинке встроенным в Windows средством (Windows.Media.Ocr), без интернета.
# Вывод — JSON: { languages: [..], results: { "<язык>": [ [ {t,x,y,w,h}, … слова строки ], … ] } }
param([Parameter(Mandatory = $true)][string]$Path, [string]$Languages = "ru,en")
$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding $false
Add-Type -AssemblyName System.Runtime.WindowsRuntime
[void][Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]
[void][Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType = WindowsRuntime]
[void][Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics, ContentType = WindowsRuntime]
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq "AsTask" -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq "IAsyncOperation``1" } | Select-Object -First 1
function Wait-Async($op, [Type]$type) {
    $task = $asTask.MakeGenericMethod($type).Invoke($null, @($op)); $task.Wait(); $task.Result
}
$file = Wait-Async ([Windows.Storage.StorageFile]::GetFileFromPathAsync($Path)) ([Windows.Storage.StorageFile])
$stream = Wait-Async ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
try {
    $decoder = Wait-Async ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Wait-Async ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $installed = @([Windows.Media.Ocr.OcrEngine]::AvailableRecognizerLanguages)
    $results = [ordered]@{}
    foreach ($want in $Languages.Split(",")) {
        $lang = $installed | Where-Object { $_.LanguageTag -eq $want -or $_.LanguageTag -like "$want-*" } | Select-Object -First 1
        if (-not $lang) { continue }
        $found = Wait-Async ([Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang).RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
        $lines = New-Object System.Collections.ArrayList
        foreach ($line in $found.Lines) {
            $words = @(foreach ($w in $line.Words) { $r = $w.BoundingRect; @{ t = $w.Text; x = $r.X; y = $r.Y; w = $r.Width; h = $r.Height } })
            [void]$lines.Add($words)
        }
        $results[$want] = $lines
    }
    ConvertTo-Json -Depth 6 -Compress @{ languages = @($installed | ForEach-Object { $_.LanguageTag }); results = $results }
} finally { $stream.Dispose() }
