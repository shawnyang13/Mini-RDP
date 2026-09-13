param(
    [string] $Version = "latest"
)

$ErrorActionPreference = "Stop"
$repoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$versionFile = Join-Path $repoRoot "frp-version.txt"

if ($Version -eq "latest") {
    $releasePage = Invoke-WebRequest `
        -UseBasicParsing `
        -Uri "https://github.com/fatedier/frp/releases/latest"
    if ($releasePage.BaseResponse.ResponseUri) {
        $releaseUri = $releasePage.BaseResponse.ResponseUri.AbsoluteUri
    } elseif ($releasePage.BaseResponse.RequestMessage.RequestUri) {
        $releaseUri = $releasePage.BaseResponse.RequestMessage.RequestUri.AbsoluteUri
    } else {
        throw "Unable to determine the latest official FRP release URL."
    }
    if ($releaseUri -notmatch '/tag/v(?<version>\d+\.\d+\.\d+)/?$') {
        throw "Unable to parse the latest FRP version from $releaseUri."
    }
    $Version = $Matches.version
}

$Version = $Version.Trim().TrimStart("v")
if ($Version -notmatch '^\d+\.\d+\.\d+$') {
    throw "Invalid FRP version '$Version'. Expected a version such as 0.71.0."
}

$checksumsUrl = "https://github.com/fatedier/frp/releases/download/v$Version/frp_sha256_checksums.txt"
try {
    Invoke-WebRequest -UseBasicParsing -Method Head -Uri $checksumsUrl | Out-Null
} catch {
    throw "FRP v$Version was not found in the official fatedier/frp releases."
}

Set-Content -Path $versionFile -Value $Version -Encoding ascii
Write-Host "Pinned FRP version updated to $Version."
Write-Host "Deploy the server first, then rerun the Windows client installer."
