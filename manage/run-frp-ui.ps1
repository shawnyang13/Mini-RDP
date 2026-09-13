param(
    [switch] $Check,
    [switch] $SmokeTest
)

$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$script = Join-Path $root "frp_ui.py"

$candidates = @()
$commands = Get-Command python.exe -All -ErrorAction SilentlyContinue
foreach ($command in $commands) {
    if ($command.Source -and ($command.Source -notlike "*\Microsoft\WindowsApps\python.exe")) {
        $candidates += $command.Source
    }
}

$localPrograms = Join-Path $env:LOCALAPPDATA "Programs\Python"
if (Test-Path $localPrograms) {
    $candidates += Get-ChildItem -Path $localPrograms -Filter python.exe -Recurse -ErrorAction SilentlyContinue |
        Select-Object -ExpandProperty FullName
}

$python = $candidates | Select-Object -First 1
if (-not $python) {
    throw "Python was not found. Install Python 3 first, then run this script again."
}

if ($Check) {
    Write-Host "Python: $python"
    & $python --version
    & $python $script --check
    exit $LASTEXITCODE
}

if ($SmokeTest) {
    & $python $script --smoke-test
    exit $LASTEXITCODE
}

& $python $script
