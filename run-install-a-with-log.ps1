$ErrorActionPreference = "Continue"
$log = "C:\Users\Shawn\Documents\Codex\2026-09-12\new-chat\outputs\frp-windows\install-a-admin.log"
Start-Transcript -Path $log -Force
try {
    & "C:\Users\Shawn\Documents\Codex\2026-09-12\new-chat\outputs\frp-windows\install-frpc-service.ps1" -ClientName A -ServerAddr YOUR_FRP_SERVER
    Write-Host "SCRIPT_EXIT_CODE=$LASTEXITCODE"
} catch {
    Write-Error $_
}
Stop-Transcript
