param(
    [switch] $IncludeLocalConfig,
    [string] $OutputDirectory
)

$ErrorActionPreference = "Stop"
$packageDir = $PSScriptRoot
$projectRoot = Split-Path -Parent $packageDir
$entryPoint = Join-Path $projectRoot "manage\frp_ui.py"
$iconPath = Join-Path $packageDir "assets\wfh-app-logo.png"
$exampleConfigPath = Join-Path $projectRoot "config\frp-ui.config.example.json"
$versionPath = Join-Path $projectRoot "deploy\frp-version.txt"
$rcloneVersionPath = Join-Path $projectRoot "deploy\rclone-version.txt"
$distPath = Join-Path $packageDir "dist"
if ($OutputDirectory) {
    $distPath = if ([System.IO.Path]::IsPathRooted($OutputDirectory)) {
        [System.IO.Path]::GetFullPath($OutputDirectory)
    } else {
        [System.IO.Path]::GetFullPath((Join-Path $projectRoot $OutputDirectory))
    }
}
$buildPath = Join-Path $packageDir "build"
$targetExe = [System.IO.Path]::GetFullPath((Join-Path $distPath "WFH.exe"))

# Match the application's config lookup, and fail before stopping services or building.
$localConfig = $null
if ($IncludeLocalConfig) {
    $configCandidates = @(
        (Join-Path $projectRoot "config\frp-ui.config.json")
        (Join-Path $projectRoot "frp-ui.config.json")
    )
    $localConfig = $configCandidates | Where-Object {
        Test-Path -LiteralPath $_ -PathType Leaf
    } | Select-Object -First 1
    if (-not $localConfig) {
        throw "Local config was not found. Expected config\frp-ui.config.json or frp-ui.config.json in the project root. Omit -IncludeLocalConfig to build without copying private config; existing dist config will be preserved."
    }
}

function Get-TargetProcesses {
    @(Get-Process -Name WFH -ErrorAction SilentlyContinue | Where-Object {
        $_.Path -and [string]::Equals($_.Path, $targetExe, [System.StringComparison]::OrdinalIgnoreCase)
    })
}

$running = @(Get-TargetProcesses)
if ($running.Count -gt 0) {
    Write-Host "WFH is running from $targetExe"
    Write-Host "Closing it stops its background services and may interrupt connections or pending file transfers."
    $answer = Read-Host "Close this WFH and its process trees, then build? [y/N]"
    if ($answer -notmatch '^(?i:y|yes)$') {
        throw "Build cancelled. Close WFH and its background services before retrying."
    }
    # Stop supervisors first so they cannot recreate workers.
    $details = @(Get-CimInstance Win32_Process | Where-Object { $_.ExecutablePath -eq $targetExe })
    $ordered = @($details | Sort-Object @{ Expression = { if ($_.CommandLine -like '*--supervisor*') { 0 } else { 1 } } })
    foreach ($item in $ordered) {
        $current = Get-Process -Id $item.ProcessId -ErrorAction SilentlyContinue
        if ($current -and $current.Path -eq $targetExe) {
            & taskkill.exe /PID $item.ProcessId /T /F | Out-Host
        }
    }
    $deadline = (Get-Date).AddSeconds(15)
    while (@(Get-TargetProcesses).Count -gt 0 -and (Get-Date) -lt $deadline) {
        Start-Sleep -Milliseconds 200
    }
    if (@(Get-TargetProcesses).Count -gt 0) {
        throw "WFH is still running or was restarted. Stop its startup task and retry; output was not overwritten."
    }
}

python -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('PyInstaller') else 1)"
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller is not installed. Run: python -m pip install pyinstaller"
}
python -c "import psutil, paramiko"
if ($LASTEXITCODE -ne 0) {
    throw "WFH dependencies are missing. Run: python -m pip install -r manage\requirements.txt"
}

# Build stamp shown in About: commit (with -dirty for uncommitted changes) and build time.
$buildInfoDir = Join-Path $buildPath "info"
New-Item -ItemType Directory -Path $buildInfoDir -Force | Out-Null
$buildInfoPath = Join-Path $buildInfoDir "wfh-build.json"
$commit = ""
if (Get-Command git -ErrorAction SilentlyContinue) {
    $commit = (& git -C $projectRoot rev-parse --short HEAD 2>$null | Out-String).Trim()
    if ($commit -and (& git -C $projectRoot status --porcelain 2>$null | Out-String).Trim()) {
        $commit += "-dirty"
    }
}
$buildInfo = [ordered]@{ commit = $commit; built = (Get-Date -Format "yyyy-MM-dd HH:mm") }
[System.IO.File]::WriteAllText($buildInfoPath, ($buildInfo | ConvertTo-Json), (New-Object System.Text.UTF8Encoding $false))

Push-Location $projectRoot
try {
    python -m PyInstaller `
        --noconfirm `
        --clean `
        --onefile `
        --windowed `
        --name WFH `
        --icon $iconPath `
        --distpath $distPath `
        --workpath $buildPath `
        --specpath $packageDir `
        --add-data "${iconPath};assets" `
        --add-data "${exampleConfigPath};config" `
        --add-data "${versionPath};deploy" `
        --add-data "${rcloneVersionPath};deploy" `
        --add-data "${buildInfoPath};deploy" `
        $entryPoint
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller failed with exit code $LASTEXITCODE."
    }

    $distConfigDir = Join-Path $distPath "config"
    New-Item -ItemType Directory -Path $distConfigDir -Force | Out-Null
    Copy-Item -LiteralPath $exampleConfigPath -Destination (Join-Path $distConfigDir "frp-ui.config.example.json") -Force

    $rclonePath = Join-Path $projectRoot "tools\rclone.exe"
    if (Test-Path -LiteralPath $rclonePath) {
        $distToolsDir = Join-Path $distPath "tools"
        New-Item -ItemType Directory -Path $distToolsDir -Force | Out-Null
        Copy-Item -LiteralPath $rclonePath -Destination (Join-Path $distToolsDir "rclone.exe") -Force
    }

    if ($IncludeLocalConfig) {
        Copy-Item -LiteralPath $localConfig -Destination (Join-Path $distConfigDir "frp-ui.config.json") -Force
        Write-Host "Copied local config: $localConfig"
    }

    Write-Host "Built: $(Join-Path $distPath 'WFH.exe')"
} finally {
    Pop-Location
}
