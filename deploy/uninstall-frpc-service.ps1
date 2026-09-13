param(
    [ValidateSet("A", "B")]
    [string] $ClientName,

    [string] $TaskName,

    [switch] $RemoveFiles
)

$ErrorActionPreference = "Stop"

$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)
if (-not $isAdmin) {
    throw "Please run PowerShell as Administrator."
}

if (-not $TaskName) {
    if ($ClientName) {
        $TaskName = "FRP Client $ClientName"
    } else {
        $TaskName = "FRP Client"
    }
}

$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($task) {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Removed scheduled task '$TaskName'."
} else {
    Write-Host "Scheduled task '$TaskName' was not found."
}

if ($RemoveFiles) {
    $installDir = Join-Path $env:ProgramFiles "frp"
    if (Test-Path $installDir) {
        Remove-Item -Recurse -Force $installDir
        Write-Host "Removed $installDir."
    }
}
