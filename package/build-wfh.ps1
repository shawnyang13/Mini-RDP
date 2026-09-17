param(
    [switch] $IncludeLocalConfig
)

$ErrorActionPreference = "Stop"
$packageDir = $PSScriptRoot
$projectRoot = Split-Path -Parent $packageDir
$entryPoint = Join-Path $projectRoot "manage\frp_ui.py"
$iconPath = Join-Path $packageDir "assets\wfh-app-logo.png"
$exampleConfigPath = Join-Path $projectRoot "config\frp-ui.config.example.json"
$versionPath = Join-Path $projectRoot "deploy\frp-version.txt"
$distPath = Join-Path $packageDir "dist"
$buildPath = Join-Path $packageDir "build"

python -c "import importlib.util, sys; sys.exit(0 if importlib.util.find_spec('PyInstaller') else 1)"
if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller is not installed. Run: python -m pip install pyinstaller"
}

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
        $localConfig = Join-Path $projectRoot "config\frp-ui.config.json"
        if (-not (Test-Path -LiteralPath $localConfig)) {
            throw "Local config\frp-ui.config.json was not found."
        }
        Copy-Item -LiteralPath $localConfig -Destination (Join-Path $distConfigDir "frp-ui.config.json") -Force
    }

    Write-Host "Built: $(Join-Path $distPath 'WFH.exe')"
} finally {
    Pop-Location
}
