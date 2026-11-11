[CmdletBinding()]
param(
    [string]$SourceDir = '',
    [bool]$CreateDesktopShortcut = $true
)
$ErrorActionPreference = 'Stop'
if (-not $SourceDir) {
    $ReaderNestedSource = Join-Path $PSScriptRoot 'YueReader'
    $SourceDir = if (Test-Path -LiteralPath (Join-Path $ReaderNestedSource 'YueReader.exe')) { $ReaderNestedSource } else { $PSScriptRoot }
}
$ReaderSource = [System.IO.Path]::GetFullPath($SourceDir)
$ReaderSourceExe = Join-Path $ReaderSource 'YueReader.exe'
if (-not (Test-Path -LiteralPath $ReaderSourceExe -PathType Leaf)) { throw 'Cannot find YueReader.exe. Extract the complete desktop package first.' }
$ReaderPrograms = [System.IO.Path]::GetFullPath((Join-Path $env:LOCALAPPDATA 'Programs'))
$ReaderTarget = [System.IO.Path]::GetFullPath((Join-Path $ReaderPrograms 'YueReader'))
if (-not $ReaderTarget.StartsWith($ReaderPrograms + [System.IO.Path]::DirectorySeparatorChar, [System.StringComparison]::OrdinalIgnoreCase)) { throw 'Invalid installation directory.' }
if ($ReaderSource.Equals($ReaderTarget,[System.StringComparison]::OrdinalIgnoreCase)) { throw 'The application is already in the installation directory.' }
$ReaderTargetExe = Join-Path $ReaderTarget 'YueReader.exe'
foreach ($ReaderProcess in @(Get-Process -Name 'YueReader' -ErrorAction SilentlyContinue)) {
    if ($ReaderProcess.Path -and $ReaderProcess.Path.Equals($ReaderTargetExe,[System.StringComparison]::OrdinalIgnoreCase)) { throw 'Close the installed YueReader window before updating.' }
}
# Copy only the application bundle; never include or overwrite the reading database.
$ReaderItems = Get-ChildItem -LiteralPath $ReaderSource -Force
foreach ($ReaderItem in $ReaderItems) {
    if ($ReaderItem.Name -in @('data','local-config.json','translation-settings.json','.env')) { throw ('Private data found in package: ' + $ReaderItem.Name) }
}
New-Item -ItemType Directory -Force -Path $ReaderTarget | Out-Null
foreach ($ReaderItem in $ReaderItems) {
    Copy-Item -LiteralPath $ReaderItem.FullName -Destination $ReaderTarget -Recurse -Force
}
if ($CreateDesktopShortcut) {
    $ReaderDesktop = [Environment]::GetFolderPath('Desktop')
    $ReaderShell = New-Object -ComObject WScript.Shell
    $ReaderShortcut = $ReaderShell.CreateShortcut((Join-Path $ReaderDesktop 'YueReader.lnk'))
    $ReaderShortcut.TargetPath = $ReaderTargetExe
    $ReaderShortcut.WorkingDirectory = $ReaderTarget
    $ReaderShortcut.IconLocation = $ReaderTargetExe + ',0'
    $ReaderShortcut.Description = 'Local academic PDF reader'
    $ReaderShortcut.Save()
}
Write-Host ('Installed: ' + $ReaderTargetExe)
Write-Host 'Reading data stays in the application data directory. No documents were imported.'
