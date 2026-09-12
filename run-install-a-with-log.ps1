$ErrorActionPreference = "Continue"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$log = Join-Path $root "install-a-admin.log"
Start-Transcript -Path $log -Force
try {
    $serverAddr = Read-Host "FRP server address"
    $secureToken = Read-Host "FRP token" -AsSecureString
    $tokenPtr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secureToken)
    $token = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($tokenPtr)
    & (Join-Path $root "install-frpc-service.ps1") -ClientName A -ServerAddr $serverAddr -Token $token
    Write-Host "SCRIPT_EXIT_CODE=$LASTEXITCODE"
} catch {
    Write-Error $_
} finally {
    if ($tokenPtr) {
        [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($tokenPtr)
    }
}
Stop-Transcript
