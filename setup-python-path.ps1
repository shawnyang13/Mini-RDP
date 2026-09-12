param(
    [switch] $SetExecutionPolicy
)

$ErrorActionPreference = "Stop"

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

$pythonDir = Split-Path $python -Parent
$scriptsDir = Join-Path $pythonDir "Scripts"
$userPath = [Environment]::GetEnvironmentVariable("Path", "User")
$pathParts = @($pythonDir, $scriptsDir) + (($userPath -split ";") | Where-Object {
    $_ -and $_ -ne $pythonDir -and $_ -ne $scriptsDir
})

[Environment]::SetEnvironmentVariable("Path", ($pathParts -join ";"), "User")
$env:Path = (@($pythonDir, $scriptsDir) + (($env:Path -split ";") | Where-Object {
    $_ -and $_ -ne $pythonDir -and $_ -ne $scriptsDir
})) -join ";"

if ($SetExecutionPolicy) {
    try {
        Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser -Force
    } catch {
        Write-Warning "Could not change the effective execution policy in this process: $($_.Exception.Message)"
        Write-Warning "The Python PATH update was still applied. Use -ExecutionPolicy Bypass when running .ps1 files if needed."
    }
}

Write-Host "Python path configured for current user:"
Write-Host $python
& $python --version
Write-Host "Open a new PowerShell window, then run: python --version"
