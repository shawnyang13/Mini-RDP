param(
    [string] $Version,
    [switch] $InstallWinFsp
)

$ErrorActionPreference = "Stop"
$projectRoot = Split-Path -Parent $PSScriptRoot
if (-not $Version) {
    $Version = (Get-Content -LiteralPath (Join-Path $PSScriptRoot "rclone-version.txt") -Raw).Trim()
}
if ($Version -notmatch '^\d+\.\d+\.\d+$') { throw "Invalid rclone version." }
$architecture = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString()
switch ($architecture) {
    "X64" { $targetArchitecture = "amd64" }
    "Arm64" { $targetArchitecture = "arm64" }
    default { throw "Unsupported Windows architecture: $architecture" }
}
$asset = "rclone-v${Version}-windows-${targetArchitecture}.zip"
$baseUrl = "https://downloads.rclone.org/v${Version}"
$temporary = Join-Path $env:TEMP ("wfh-rclone-" + [guid]::NewGuid().ToString("N"))
$toolsPath = Join-Path $projectRoot "tools"
New-Item -ItemType Directory -Path $temporary -Force | Out-Null
try {
    $archive = Join-Path $temporary $asset
    $checksums = Join-Path $temporary "SHA256SUMS"
    Invoke-WebRequest -UseBasicParsing "$baseUrl/$asset" -OutFile $archive
    Invoke-WebRequest -UseBasicParsing "$baseUrl/SHA256SUMS" -OutFile $checksums
    $escaped = [regex]::Escape($asset)
    $line = Get-Content -LiteralPath $checksums | Where-Object { $_ -match "^([a-fA-F0-9]{64})\s+\*?$escaped$" } | Select-Object -First 1
    if (-not $line) { throw "Official checksum was not found for $asset" }
    $expected = ($line -split '\s+')[0]
    if ((Get-FileHash -LiteralPath $archive -Algorithm SHA256).Hash -ne $expected) {
        throw "rclone SHA-256 verification failed"
    }
    Expand-Archive -LiteralPath $archive -DestinationPath $temporary
    $binary = Join-Path $temporary "rclone-v${Version}-windows-${targetArchitecture}\rclone.exe"
    & $binary version
    if ($LASTEXITCODE -ne 0) { throw "rclone executable verification failed" }
    New-Item -ItemType Directory -Path $toolsPath -Force | Out-Null
    Copy-Item -LiteralPath $binary -Destination (Join-Path $toolsPath "rclone.exe") -Force
    Write-Host "Installed verified rclone to $toolsPath"
} finally {
    $resolvedTemporary = [IO.Path]::GetFullPath($temporary)
    $resolvedTempRoot = [IO.Path]::GetFullPath($env:TEMP).TrimEnd('\') + '\'
    if (-not $resolvedTemporary.StartsWith($resolvedTempRoot, [StringComparison]::OrdinalIgnoreCase)) {
        throw "Refusing cleanup outside the temporary directory"
    }
    Remove-Item -LiteralPath $resolvedTemporary -Recurse -Force
}

if ($InstallWinFsp) {
    # Mounting needs this system driver; sharing a folder does not.
    winget install --id WinFsp.WinFsp --exact --source winget --accept-package-agreements --accept-source-agreements
    if ($LASTEXITCODE -ne 0) { throw "WinFsp installation failed: $LASTEXITCODE" }
} else {
    Write-Host "On mounting computers also install WinFsp: rerun with -InstallWinFsp."
}
