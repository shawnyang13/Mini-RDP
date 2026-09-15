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

python -c "import PyInstaller" 2>$null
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

    if ($IncludeLocalConfig) {
        $localConfig = Join-Path $projectRoot "frp-ui.config.json"
        if (-not (Test-Path -LiteralPath $localConfig)) {
            throw "Local frp-ui.config.json was not found."
        }
        $distConfigDir = Join-Path $distPath "config"
        New-Item -ItemType Directory -Path $distConfigDir -Force | Out-Null
        Copy-Item -LiteralPath $localConfig -Destination (Join-Path $distConfigDir "frp-ui.config.json") -Force
    }

    Write-Host "Built: $(Join-Path $distPath 'WFH.exe')"
} finally {
    Pop-Location
}
