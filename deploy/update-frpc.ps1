param(
    [string] $Version
)

$ErrorActionPreference = "Stop"
$isAdmin = ([Security.Principal.WindowsPrincipal] [Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
    [Security.Principal.WindowsBuiltInRole]::Administrator
)
if (-not $isAdmin) {
    throw "Please run PowerShell as Administrator."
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
$configPath = Join-Path $installDir "frpc.toml"
if (-not (Test-Path $frpcPath) -or -not (Test-Path $configPath)) {
    throw "Existing frpc installation was not found. Run install-frpc-service.ps1 first."
}

$tempRoot = Join-Path $env:TEMP ("frp-update-" + [guid]::NewGuid().ToString("N"))
$assetName = "frp_${Version}_windows_${frpArchitecture}.zip"
$baseUrl = "https://github.com/fatedier/frp/releases/download/v$Version"
$zipPath = Join-Path $tempRoot $assetName
$checksumsPath = Join-Path $tempRoot "frp_sha256_checksums.txt"
$extractRoot = Join-Path $tempRoot "extract"
$backupPath = "$frpcPath.bak"
$tasks = @()
$tasksStopped = $false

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
    $newFrpc = Join-Path $extractRoot "frp_${Version}_windows_${frpArchitecture}\frpc.exe"
    & $newFrpc verify -c $configPath
    if ($LASTEXITCODE -ne 0) {
        throw "FRP v$Version rejected the existing configuration; the installed binary was not changed."
    }

    $tasks = @(Get-ScheduledTask -ErrorAction SilentlyContinue | Where-Object {
        $_.Actions.Execute -eq $frpcPath
    })
    foreach ($task in $tasks) {
        Stop-ScheduledTask -InputObject $task -ErrorAction SilentlyContinue
    }
    $tasksStopped = $true
    Get-CimInstance Win32_Process -Filter "Name = 'frpc.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.ExecutablePath -eq $frpcPath } |
        ForEach-Object { Invoke-CimMethod -InputObject $_ -MethodName Terminate | Out-Null }

    Copy-Item -Force $frpcPath $backupPath
    try {
        Copy-Item -Force $newFrpc $frpcPath
        $installedVersion = & $frpcPath --version
        if ($LASTEXITCODE -ne 0 -or $installedVersion.Trim() -ne $Version) {
            throw "The updated frpc binary failed its version check."
        }
    } catch {
        Copy-Item -Force $backupPath $frpcPath
        throw
    }

    Write-Host "frpc was updated to official FRP v$Version; the existing configuration was preserved."
    if ($tasks.Count -eq 0) {
        Write-Host "No FRP scheduled task was found. Start frpc from the Python UI or your service manager."
    }
} finally {
    if ($tasksStopped) {
        foreach ($task in $tasks) {
            Start-ScheduledTask -InputObject $task -ErrorAction SilentlyContinue
        }
    }
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue $tempRoot
}
