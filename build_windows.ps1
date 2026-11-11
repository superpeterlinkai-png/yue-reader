[CmdletBinding()]
param(
    [string]$Python = '',
    [string]$OutputDir = (Join-Path $PSScriptRoot 'dist'),
    [string]$WorkDir = (Join-Path $PSScriptRoot 'build'),
    [switch]$SkipSelfTest
)
$ErrorActionPreference = 'Stop'
$ReaderSourceRoot = [System.IO.Path]::GetFullPath($PSScriptRoot)
$ReaderOutputDir = [System.IO.Path]::GetFullPath($OutputDir)
$ReaderBuildDir = [System.IO.Path]::GetFullPath($WorkDir)
if ($ReaderOutputDir -eq $ReaderSourceRoot -or $ReaderBuildDir -eq $ReaderSourceRoot) {
    throw 'Build and output directories must be separate from the source root.'
}
if (-not $Python) {
    foreach ($ReaderCandidate in @((Join-Path $ReaderSourceRoot '.venv\Scripts\python.exe'), (Join-Path $ReaderSourceRoot 'runtime\Scripts\python.exe'))) {
        if (Test-Path -LiteralPath $ReaderCandidate -PathType Leaf) { $Python = $ReaderCandidate; break }
    }
}
if (-not $Python -or -not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    throw 'Specify -Python pointing to a Python environment with requirements-desktop.txt installed.'
}
$Python = [System.IO.Path]::GetFullPath($Python)
$ReaderVendorScript = Join-Path $ReaderSourceRoot 'prepare_vendor.py'
if (Test-Path -LiteralPath $ReaderVendorScript -PathType Leaf) {
    & $Python $ReaderVendorScript
    if ($LASTEXITCODE -ne 0) { throw 'Could not prepare the pinned PDF.js assets.' }
}
if (-not (Test-Path -LiteralPath (Join-Path $ReaderSourceRoot 'static\vendor\pdf.mjs'))) {
    throw 'PDF.js is missing. Run python prepare_vendor.py first.'
}
& $Python -m PyInstaller --noconfirm --clean --distpath $ReaderOutputDir --workpath $ReaderBuildDir (Join-Path $ReaderSourceRoot 'YueReader.spec')
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller build failed.' }
$ReaderExecutable = Join-Path $ReaderOutputDir 'YueReader\YueReader.exe'
$ReaderReleaseDirectory = Split-Path -Parent $ReaderExecutable
foreach ($ReaderReadme in @(@('WINDOWS_README.txt', 'README.txt'), @('VERSION.txt', 'VERSION.txt'))) {
    $ReaderReadmeSource = Join-Path $ReaderSourceRoot $ReaderReadme[0]
    if (Test-Path -LiteralPath $ReaderReadmeSource -PathType Leaf) {
        Copy-Item -LiteralPath $ReaderReadmeSource -Destination (Join-Path $ReaderReleaseDirectory $ReaderReadme[1]) -Force
    }
}
if (-not $SkipSelfTest) {
    $ReaderCheckReport = Join-Path $ReaderBuildDir 'desktop-self-test.json'
    $ReaderCheckProcess = Start-Process -FilePath $ReaderExecutable -ArgumentList @('--self-test', '--self-test-output', ('"' + $ReaderCheckReport + '"')) -WindowStyle Hidden -PassThru -Wait
    if ($ReaderCheckProcess.ExitCode -ne 0) { throw ('Frozen application self-test failed: ' + $ReaderCheckReport) }
    $ReaderCheck = Get-Content -LiteralPath $ReaderCheckReport -Raw -Encoding UTF8 | ConvertFrom-Json
    if (-not $ReaderCheck.ok) { throw ('Frozen application self-test failed: ' + $ReaderCheckReport) }
    Write-Host 'Frozen application self-test passed; no desktop window was opened.'
}
Write-Host ('Built: ' + $ReaderExecutable)
