param(
    [Parameter(Mandatory = $true)]
    [ValidateSet("A", "B")]
    [string] $ClientName,

    [Parameter(Mandatory = $true)]
    [string] $ServerAddr,

    [string] $SshUser,

    [string] $SshHost,

    [ValidateRange(1, 65535)]
    [int] $SshPort = 22,

    [string] $SshKey,

    [string] $Token,

    [int] $ServerPort = 7000,

    [string] $TaskName,

    [ValidateRange(1, 65535)]
    [int] $RemotePort,

    [int] $RemotePortStart = 0,

    [int] $RemotePortEnd = 0,

    [ValidateRange(1, 65535)]
    [int] $LocalPort = 3389,

    [string] $Version,

    [switch] $SkipDownload
)

$ErrorActionPreference = "Stop"

$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)
if (-not $isAdmin) {
    throw "Please run PowerShell as Administrator."
}

$windowsEdition = (Get-ItemProperty `
    -Path "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion" `
    -Name EditionID `
    -ErrorAction Stop).EditionID
if ($windowsEdition -match '^Core') {
    throw "Windows edition '$windowsEdition' cannot accept incoming Microsoft RDP connections. Use Windows Pro or Enterprise."
}

if (-not $Token) {
    $secureToken = Read-Host "FRP token" -AsSecureString
    $tokenPointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureToken)
    try {
        $Token = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($tokenPointer)
    } finally {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($tokenPointer)
    }
}
if (-not $Token) {
    throw "The FRP token must not be empty."
}

function ConvertTo-TomlString {
    param([string] $Value)

    if ($Value.Contains("`r") -or $Value.Contains("`n")) {
        throw "TOML string values must not contain newlines."
    }
    return $Value.Replace('\', '\\').Replace('"', '\"')
}

$repoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
if (-not $Version) {
    $versionFile = Join-Path $repoRoot "frp-version.txt"
    if (-not (Test-Path $versionFile)) {
        throw "frp-version.txt was not found. Pass -Version explicitly."
    }
    $Version = (Get-Content -Raw $versionFile).Trim()
}
$Version = $Version.Trim().TrimStart("v")
if ($Version -notmatch '^\d+\.\d+\.\d+$') {
    throw "Invalid FRP version '$Version'. Expected a version such as 0.71.0."
}

$architecture = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString()
switch ($architecture) {
    "X64" { $frpArchitecture = "amd64" }
    "Arm64" { $frpArchitecture = "arm64" }
    default { throw "Unsupported Windows architecture: $architecture" }
}

$installDir = Join-Path $env:ProgramFiles "frp"
$frpcPath = Join-Path $installDir "frpc.exe"
$tempRoot = Join-Path $env:TEMP ("frp-install-" + [guid]::NewGuid().ToString("N"))

New-Item -ItemType Directory -Force -Path $installDir | Out-Null

if (-not $SkipDownload) {
    $assetName = "frp_${Version}_windows_${frpArchitecture}.zip"
    $baseUrl = "https://github.com/fatedier/frp/releases/download/v$Version"
    $zipPath = Join-Path $tempRoot $assetName
    $checksumsPath = Join-Path $tempRoot "frp_sha256_checksums.txt"
    $extractRoot = Join-Path $tempRoot "extract"
    New-Item -ItemType Directory -Force -Path $tempRoot, $extractRoot | Out-Null

    try {
        Write-Host "Downloading official FRP v$Version for windows/$frpArchitecture..."
        Invoke-WebRequest -UseBasicParsing -Uri "$baseUrl/$assetName" -OutFile $zipPath
        Invoke-WebRequest -UseBasicParsing -Uri "$baseUrl/frp_sha256_checksums.txt" -OutFile $checksumsPath

        $escapedAssetName = [regex]::Escape($assetName)
        $checksumLine = Get-Content $checksumsPath | Where-Object { $_ -match "\s\*?$escapedAssetName$" } | Select-Object -First 1
        if (-not $checksumLine) {
            throw "Checksum for $assetName was not found in the official checksum file."
        }
        $expectedHash = ($checksumLine -split '\s+')[0].ToLowerInvariant()
        $actualHash = (Get-FileHash -Algorithm SHA256 -Path $zipPath).Hash.ToLowerInvariant()
        if ($actualHash -ne $expectedHash) {
            throw "SHA-256 verification failed for $assetName."
        }

        Expand-Archive -Path $zipPath -DestinationPath $extractRoot -Force
        $downloadedFrpc = Join-Path $extractRoot "frp_${Version}_windows_${frpArchitecture}\frpc.exe"
        if (-not (Test-Path $downloadedFrpc)) {
            throw "frpc.exe was not found in the downloaded official archive."
        }

        Get-CimInstance Win32_Process -Filter "Name = 'frpc.exe'" -ErrorAction SilentlyContinue |
            Where-Object { $_.ExecutablePath -eq $frpcPath } |
            ForEach-Object { Invoke-CimMethod -InputObject $_ -MethodName Terminate | Out-Null }
        Copy-Item -Force $downloadedFrpc $frpcPath
    } finally {
        Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $tempRoot
    }
}

if (-not (Test-Path $frpcPath)) {
    throw "frpc.exe was not found at $frpcPath. Run without -SkipDownload or copy frpc.exe there first."
}

$proxyName = [Environment]::MachineName + "-RDP"

$portWasAllocated = $false
$sshArgs = @()
$sshTarget = ""
if (-not $RemotePort) {
    if (-not $SshUser) {
        $SshUser = Read-Host "Linux server SSH user"
    }
    if ($SshUser -notmatch '^[A-Za-z0-9._-]+$') {
        throw "Invalid SSH user name '$SshUser'."
    }
    if (-not $SshHost) {
        $SshHost = $ServerAddr
    }
    if (-not $SshHost -or $SshHost.StartsWith("-") -or $SshHost -match '\s') {
        throw "Invalid SSH host '$SshHost'."
    }
    if (-not (Get-Command ssh.exe -ErrorAction SilentlyContinue)) {
        throw "Windows OpenSSH client was not found. Install it or pass -RemotePort explicitly."
    }

    $sshArgs = @(
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=10",
        "-o", "StrictHostKeyChecking=accept-new",
        "-p", $SshPort.ToString()
    )
    if ($SshKey) {
        $resolvedSshKey = (Resolve-Path -LiteralPath $SshKey -ErrorAction Stop).Path
        $sshArgs += @("-i", $resolvedSshKey)
    }
    $sshTarget = "${SshUser}@${SshHost}"

    $rangeWasProvided = $PSBoundParameters.ContainsKey("RemotePortStart") -or
        $PSBoundParameters.ContainsKey("RemotePortEnd")
    if ($rangeWasProvided) {
        if (-not $PSBoundParameters.ContainsKey("RemotePortStart") -or
            -not $PSBoundParameters.ContainsKey("RemotePortEnd")) {
            throw "Pass both -RemotePortStart and -RemotePortEnd when overriding server discovery."
        }
    } else {
        $remoteRangeOutput = @(& ssh.exe @sshArgs $sshTarget "cat /etc/frp/allowed-ports")
        if ($LASTEXITCODE -ne 0) {
            throw "Unable to read /etc/frp/allowed-ports. Redeploy frps with the Linux installer or pass both range parameters."
        }
        $remoteRange = ($remoteRangeOutput | Where-Object { $_ -match '^\d+-\d+$' } | Select-Object -First 1)
        if (-not $remoteRange) {
            throw "The server returned an invalid allowed port range."
        }
        $rangeParts = $remoteRange -split '-', 2
        $RemotePortStart = [int] $rangeParts[0]
        $RemotePortEnd = [int] $rangeParts[1]
        Write-Host "Discovered server allowed port range: $RemotePortStart-$RemotePortEnd."
    }
    if ($RemotePortStart -lt 1 -or $RemotePortEnd -gt 65535 -or
        $RemotePortStart -gt $RemotePortEnd) {
        throw "Invalid remote port range $RemotePortStart-$RemotePortEnd."
    }

    $remotePortQuery = 'command -v ss >/dev/null 2>&1 || exit 127; for p in $(seq ' +
        $RemotePortStart + ' ' + $RemotePortEnd +
        '); do if ss -H -ltn "sport = :$p" | grep -q LISTEN; then echo $p; fi; done'
    $usedPortOutput = @(& ssh.exe @sshArgs $sshTarget $remotePortQuery)
    if ($LASTEXITCODE -ne 0) {
        throw "Unable to query remote ports over SSH. Configure key/agent authentication and ensure the Linux 'ss' command is installed."
    }

    $usedPorts = @($usedPortOutput |
        Where-Object { $_ -match '^\d+$' } |
        ForEach-Object { [int] $_ })
    $RemotePort = $RemotePortStart..$RemotePortEnd |
        Where-Object { $_ -notin $usedPorts } |
        Select-Object -First 1
    if (-not $RemotePort) {
        throw "No free remote port is available in $RemotePortStart-$RemotePortEnd."
    }
    $portWasAllocated = $true
    Write-Host "Automatically allocated remote port $RemotePort (used: $($usedPorts -join ', '))."
}

$escapedServerAddr = ConvertTo-TomlString $ServerAddr
$escapedToken = ConvertTo-TomlString $Token
$escapedProxyName = ConvertTo-TomlString $proxyName
$escapedHostname = ConvertTo-TomlString ([Environment]::MachineName)

$config = @"
serverAddr = "$escapedServerAddr"
serverPort = $ServerPort

auth.method = "token"
auth.token = "$escapedToken"

log.to = "C:\\Program Files\\frp\\frpc.log"
log.level = "info"
log.maxDays = 7

[[proxies]]
name = "$escapedProxyName"
type = "tcp"
localIP = "127.0.0.1"
localPort = $LocalPort
remotePort = $RemotePort

[proxies.annotations]
hostname = "$escapedHostname"
client_id = "$escapedProxyName"
"@

$configPath = Join-Path $installDir "frpc.toml"
Set-Content -Path $configPath -Value $config -Encoding ascii

$configAcl = New-Object System.Security.AccessControl.FileSecurity
$configAcl.SetAccessRuleProtection($true, $false)
foreach ($sidValue in @("S-1-5-18", "S-1-5-32-544")) {
    $sid = New-Object System.Security.Principal.SecurityIdentifier($sidValue)
    $rule = New-Object System.Security.AccessControl.FileSystemAccessRule(
        $sid,
        [System.Security.AccessControl.FileSystemRights]::FullControl,
        [System.Security.AccessControl.AccessControlType]::Allow
    )
    $configAcl.AddAccessRule($rule)
}
Set-Acl -Path $configPath -AclObject $configAcl

& $frpcPath verify -c $configPath
if ($LASTEXITCODE -ne 0) {
    throw "frpc rejected the generated configuration."
}

Set-ItemProperty -Path "HKLM:\System\CurrentControlSet\Control\Terminal Server" -Name "fDenyTSConnections" -Value 0
Enable-NetFirewallRule -Name "RemoteDesktop-*" -ErrorAction SilentlyContinue

if (-not $TaskName) {
    $TaskName = "FRP Client $ClientName"
}

# Previous A/B tasks share this same config file. Retire their startup entries
# before registering its replacement, so only one process publishes the service.
Get-ScheduledTask | Where-Object {
    $_.TaskName -ne $TaskName -and @($_.Actions | Where-Object {
        $_.Execute -eq $frpcPath -and $_.Arguments -like "*$configPath*"
    }).Count -gt 0
} | ForEach-Object {
    Disable-ScheduledTask -InputObject $_ | Out-Null
    Stop-ScheduledTask -InputObject $_
}
Get-CimInstance Win32_Process -Filter "Name = 'frpc.exe'" | Where-Object {
    $_.ExecutablePath -eq $frpcPath -and $_.CommandLine -like "*$configPath*"
} | ForEach-Object { Invoke-CimMethod -InputObject $_ -MethodName Terminate | Out-Null }

$action = New-ScheduledTaskAction -Execute $frpcPath -Argument "-c `"$configPath`""
$trigger = New-ScheduledTaskTrigger -AtStartup
$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -RunLevel Highest
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -StartWhenAvailable `
    -RestartCount 999 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit (New-TimeSpan -Seconds 0)

Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Principal $principal -Settings $settings | Out-Null
Start-ScheduledTask -TaskName $TaskName

if ($portWasAllocated) {
    $remotePortCheck = 'for i in $(seq 1 10); do if ss -H -ltn "sport = :' +
        $RemotePort + '" | grep -q LISTEN; then exit 0; fi; sleep 1; done; exit 1'
    & ssh.exe @sshArgs $sshTarget $remotePortCheck
    if ($LASTEXITCODE -ne 0) {
        throw "frpc started, but remote port $RemotePort did not become active. Check C:\Program Files\frp\frpc.log."
    }
}

Write-Host "frpc installed and started as scheduled task '$TaskName'."
Write-Host "Installed official FRP version: $(& $frpcPath --version)"
Write-Host "This Windows client is reachable through ${ServerAddr}:$RemotePort"

