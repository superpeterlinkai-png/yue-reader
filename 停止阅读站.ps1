[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
$ReaderRoot = [System.IO.Path]::GetFullPath($PSScriptRoot)
$ReaderAppPath = Join-Path $ReaderRoot 'app.py'
$ReaderProcessFile = Join-Path $ReaderRoot 'data\server-process.json'
try {
    if (-not (Test-Path -LiteralPath $ReaderProcessFile -PathType Leaf)) {
        Write-Host '没有本启动器记录的服务进程，无需停止。'
        exit 0
    }
    $ReaderRecord = Get-Content -LiteralPath $ReaderProcessFile -Raw -Encoding UTF8 | ConvertFrom-Json
    if ([System.IO.Path]::GetFullPath([string]$ReaderRecord.app_path) -ne $ReaderAppPath) { throw '进程记录不属于此阅读站，未停止任何程序。' }
    $ReaderLiveProcess = Get-Process -Id ([int]$ReaderRecord.pid) -ErrorAction SilentlyContinue
    if ($null -eq $ReaderLiveProcess) {
        Remove-Item -LiteralPath $ReaderProcessFile
        Write-Host '阅读站已经停止。'
        exit 0
    }
    $ReaderRecordedStart = if ($ReaderRecord.start_time_utc -is [DateTimeOffset]) {
        $ReaderRecord.start_time_utc.UtcDateTime
    } elseif ($ReaderRecord.start_time_utc -is [DateTime]) {
        $ReaderRecord.start_time_utc.ToUniversalTime()
    } else {
        [DateTimeOffset]::Parse([string]$ReaderRecord.start_time_utc, [Globalization.CultureInfo]::InvariantCulture, [Globalization.DateTimeStyles]::RoundtripKind).UtcDateTime
    }
    $ReaderStartDifference = [Math]::Abs(($ReaderLiveProcess.StartTime.ToUniversalTime() - $ReaderRecordedStart).TotalMilliseconds)
    if ($ReaderStartDifference -ge 1) { throw '进程编号已被其他程序使用，未停止任何程序。' }
    $ReaderCommand = Get-CimInstance Win32_Process -Filter ('ProcessId=' + [int]$ReaderRecord.pid) -ErrorAction Stop
    if ($ReaderCommand.CommandLine -notmatch [regex]::Escape($ReaderAppPath)) { throw '进程命令与此阅读站不匹配，未停止任何程序。' }
    Stop-Process -Id ([int]$ReaderRecord.pid) -ErrorAction Stop
    Remove-Item -LiteralPath $ReaderProcessFile
    Write-Host '文献阅读站已停止，阅读数据保留。'
} catch {
    Write-Host ('未能停止：' + $_.Exception.Message) -ForegroundColor Red
    exit 1
}
