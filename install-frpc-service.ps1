param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("A", "B")]
    [string] $ClientName,

    [Parameter(Mandatory = $true)]
    [string] $ServerAddr
)

$ErrorActionPreference = "Stop"

$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)
if (-not $isAdmin) {
    throw "Please run PowerShell as Administrator."
}

$version = "0.71.0"
$token = "YOUR_TOKEN"
$installDir = Join-Path $env:ProgramFiles "frp"
$zipPath = Join-Path $env:TEMP "frp_${version}_windows_amd64.zip"
$extractDir = Join-Path $env:TEMP "frp_${version}_windows_amd64"
$url = "https://github.com/fatedier/frp/releases/download/v$version/frp_${version}_windows_amd64.zip"

New-Item -ItemType Directory -Force -Path $installDir | Out-Null
Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $extractDir

Invoke-WebRequest -Uri $url -OutFile $zipPath
Expand-Archive -Path $zipPath -DestinationPath $env:TEMP -Force
Copy-Item -Force (Join-Path $extractDir "frpc.exe") (Join-Path $installDir "frpc.exe")

if ($ClientName -eq "A") {
    $proxyName = "win-a-rdp"
    $remotePort = 63389
} else {
    $proxyName = "win-b-rdp"
    $remotePort = 63390
}

$config = @"
serverAddr = "$ServerAddr"
serverPort = 7000

auth.method = "token"
auth.token = "$token"

[[proxies]]
name = "$proxyName"
type = "tcp"
localIP = "127.0.0.1"
localPort = 3389
remotePort = $remotePort
"@

$configPath = Join-Path $installDir "frpc.toml"
Set-Content -Path $configPath -Value $config -Encoding ascii

Set-ItemProperty -Path "HKLM:\System\CurrentControlSet\Control\Terminal Server" -Name "fDenyTSConnections" -Value 0
Enable-NetFirewallRule -Name "RemoteDesktop-*" -ErrorAction SilentlyContinue

$taskName = "FRP Client"
$action = New-ScheduledTaskAction -Execute (Join-Path $installDir "frpc.exe") -Argument "-c `"$configPath`""
$trigger = New-ScheduledTaskTrigger -AtStartup
$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -ExecutionTimeLimit (New-TimeSpan -Seconds 0)

Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings | Out-Null
Start-ScheduledTask -TaskName $taskName

Write-Host "frpc installed and started as a scheduled task."
Write-Host "This Windows client is reachable through ${ServerAddr}:$remotePort"

