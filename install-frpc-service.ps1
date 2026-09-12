param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("A", "B")]
    [string] $ClientName,

    [Parameter(Mandatory = $true)]
    [string] $ServerAddr,

    [Parameter(Mandatory = $true)]
    [string] $Token,

    [int] $ServerPort = 7000,

    [string] $TaskName,

    [ValidateRange(1, 65535)]
    [int] $RemotePort,

    [ValidateRange(1, 65535)]
    [int] $LocalPort = 3389,

    [switch] $SkipDownload
)

$ErrorActionPreference = "Stop"

$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)
if (-not $isAdmin) {
    throw "Please run PowerShell as Administrator."
}

$version = "0.71.0"
$installDir = Join-Path $env:ProgramFiles "frp"
$zipPath = Join-Path $env:TEMP "frp_${version}_windows_amd64.zip"
$extractDir = Join-Path $env:TEMP "frp_${version}_windows_amd64"
$url = "https://github.com/fatedier/frp/releases/download/v$version/frp_${version}_windows_amd64.zip"
$frpcPath = Join-Path $installDir "frpc.exe"

New-Item -ItemType Directory -Force -Path $installDir | Out-Null

if (-not $SkipDownload) {
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $extractDir

    Invoke-WebRequest -Uri $url -OutFile $zipPath
    Expand-Archive -Path $zipPath -DestinationPath $env:TEMP -Force
    Copy-Item -Force (Join-Path $extractDir "frpc.exe") $frpcPath
}

if (-not (Test-Path $frpcPath)) {
    throw "frpc.exe was not found at $frpcPath. Run without -SkipDownload or copy frpc.exe there first."
}

if ($ClientName -eq "A") {
    $proxyName = "win-a-rdp"
    if (-not $RemotePort) {
        $RemotePort = 63389
    }
} else {
    $proxyName = "win-b-rdp"
    if (-not $RemotePort) {
        $RemotePort = 63390
    }
}

$config = @"
serverAddr = "$ServerAddr"
serverPort = $ServerPort

auth.method = "token"
auth.token = "$Token"

log.to = "C:\\Program Files\\frp\\frpc.log"
log.level = "info"
log.maxDays = 7

[[proxies]]
name = "$proxyName"
type = "tcp"
localIP = "127.0.0.1"
localPort = $LocalPort
remotePort = $RemotePort
"@

$configPath = Join-Path $installDir "frpc.toml"
Set-Content -Path $configPath -Value $config -Encoding ascii

Set-ItemProperty -Path "HKLM:\System\CurrentControlSet\Control\Terminal Server" -Name "fDenyTSConnections" -Value 0
Enable-NetFirewallRule -Name "RemoteDesktop-*" -ErrorAction SilentlyContinue

if (-not $TaskName) {
    $TaskName = "FRP Client $ClientName"
}

if ($TaskName -ne "FRP Client") {
    Stop-ScheduledTask -TaskName "FRP Client" -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName "FRP Client" -Confirm:$false -ErrorAction SilentlyContinue
}

$action = New-ScheduledTaskAction -Execute $frpcPath -Argument "-c `"$configPath`""
$trigger = New-ScheduledTaskTrigger -AtStartup
$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds 0)

Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings | Out-Null
Start-ScheduledTask -TaskName $TaskName

Write-Host "frpc installed and started as scheduled task '$TaskName'."
Write-Host "This Windows client is reachable through ${ServerAddr}:$RemotePort"

