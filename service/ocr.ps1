# Local Windows OCR, only for samples/scan.png. No network or third-party service.
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime]
$asyncBridge = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetGenericArguments().Count -eq 1 -and
    $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -like 'IAsyncOperation*'
} | Select-Object -First 1
function Resolve-LabOperation($operation,[type]$type) {
    $method = $asyncBridge.MakeGenericMethod($type)
    $task = $method.Invoke($null,@($operation))
    return $task.GetAwaiter().GetResult()
}
$fileName = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot 'samples/scan.png')).Path
$file = Resolve-LabOperation ([Windows.Storage.StorageFile]::GetFileFromPathAsync($fileName)) ([Windows.Storage.StorageFile])
$stream = Resolve-LabOperation ($file.OpenReadAsync()) ([Windows.Storage.Streams.IRandomAccessStreamWithContentType])
try {
    $decoder = Resolve-LabOperation ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $image = Resolve-LabOperation ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $lang = [Windows.Globalization.Language]::new('zh-Hans-CN')
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
    if ($null -eq $engine) {throw 'Windows Chinese OCR is not installed'}
    $result = Resolve-LabOperation ($engine.RecognizeAsync($image)) ([Windows.Media.Ocr.OcrResult])
    $words = foreach ($line in $result.Lines) {
        foreach ($word in $line.Words) {
            $box = $word.BoundingRect
            [pscustomobject]@{x=$box.X; y=$box.Y; w=$box.Width; h=$box.Height; text=$word.Text}
        }
    }
    $hasher = [System.Security.Cryptography.SHA256]::Create()
    try {
        $digest = [BitConverter]::ToString($hasher.ComputeHash([System.IO.File]::ReadAllBytes($fileName))).Replace('-','').ToLowerInvariant()
    } finally { $hasher.Dispose() }
    [pscustomobject]@{engine='Windows.Media.Ocr'; lang=$lang.LanguageTag; width=$image.PixelWidth; height=$image.PixelHeight;
      sha256=$digest;words=@($words)
    } | ConvertTo-Json -Depth 5 -Compress
} finally {
    if ($null -ne $image) {$image.Dispose()}
    $stream.Dispose()
}
