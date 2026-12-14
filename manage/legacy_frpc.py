"""Retire the previous installer's single RDP publisher when WFH takes over."""
import os
from windows_rdp import powershell


SCRIPT = r'''
$ErrorActionPreference = 'Stop'
$configPath = Join-Path $env:ProgramFiles 'frp\frpc.toml'
$exePath = Join-Path $env:ProgramFiles 'frp\frpc.exe'
# Exit 4 tells the elevated caller nothing was retired, so it never reports a false success.
$notLegacy = if ($retire) { 4 } else { 0 }
if (-not (Test-Path -LiteralPath $configPath)) { exit $notLegacy }
try { $text = Get-Content -LiteralPath $configPath -Raw } catch { exit 3 }
if ([regex]::Matches($text, '(?m)^\s*\[\[proxies\]\]').Count -ne 1) { exit $notLegacy }
# Older installers used win-a/b-rdp; install-frpc-service.ps1 now writes <MachineName>-RDP.
$legacyNames = '(?i)^\s*name\s*=\s*"(?:win-[ab]-rdp|' + [regex]::Escape([Environment]::MachineName + '-RDP') + ')"\s*$'
if (-not [regex]::IsMatch($text, $legacyNames, [System.Text.RegularExpressions.RegexOptions]::Multiline)) { exit $notLegacy }
$serverMatch = [regex]::Match($text, '(?m)^\s*serverAddr\s*=\s*"([^"\r\n]+)"\s*$')
$serverPortMatch = [regex]::Match($text, '(?m)^\s*serverPort\s*=\s*(\d+)\s*$')
$portMatch = [regex]::Match($text, '(?m)^\s*localPort\s*=\s*(\d+)\s*$')
if ($serverMatch.Groups[1].Value -ne $expectedServer -or [int]$serverPortMatch.Groups[1].Value -ne $expectedServerPort -or [int]$portMatch.Groups[1].Value -ne $expectedPort) { exit $notLegacy }
if (-not $retire) { exit 2 }
# Disable restart triggers before stopping their processes. Preserve tasks/config
# for rollback; never stop WFH's runtime files or unrelated FRP publishers.
Get-ScheduledTask | Where-Object {
    @($_.Actions | Where-Object {
        $_.Execute -eq $exePath -and $_.Arguments -match ('(?i)(?:^|\s)-c\s+"?' + [regex]::Escape($configPath) + '"?(?:\s|$)')
    }).Count -gt 0
} | ForEach-Object {
    Disable-ScheduledTask -InputObject $_ | Out-Null
    Stop-ScheduledTask -InputObject $_
}
Get-CimInstance Win32_Process -Filter "Name = 'frpc.exe'" | Where-Object {
    $_.ExecutablePath -eq $exePath -and $_.CommandLine -match ('(?i)(?:^|\s)-c\s+"?' + [regex]::Escape($configPath) + '"?(?:\s|$)')
} | ForEach-Object {
    $result = Invoke-CimMethod -InputObject $_ -MethodName Terminate
    if ($result.ReturnValue -ne 0) { throw 'Unable to stop legacy frpc' }
}
exit 0
'''


def migration_script(config, retire=False):
    local = config['local_client']
    server = str(local['server_addr']).replace("'", "''")
    port = int(local.get('local_port', 3389))
    server_port = int(local.get('server_port', 7000))
    if not 1 <= port <= 65535 or not 1 <= server_port <= 65535:
        raise ValueError('Invalid local RDP port')
    return (f"$expectedServer='{server}'; $expectedServerPort={server_port}; $expectedPort={port}; "
            f"$retire={'$true' if retire else '$false'};\n" + SCRIPT)


def retire_legacy_frpc(config, run_command, emit):
    if os.name != 'nt' or not config.get('local_client', {}).get('enabled', True):
        return True
    code, _, _ = run_command(powershell(migration_script(config)), timeout=15)
    if code == 0:
        return True
    if code not in {2, 3}:
        emit('旧版 RDP 后台检查失败，尚未启动新的隧道。')
        return False
    emit('正在接管旧版 RDP 隧道，请接受 Windows 管理员授权；旧任务将停用，配置保留。')
    encoded = powershell(migration_script(config, retire=True))[-1]
    launcher = (
        "$ErrorActionPreference='Stop'; try { "
        "$p=Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') "
        "-ArgumentList @('-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-EncodedCommand',"
        f"'{encoded}') -Verb RunAs -WindowStyle Hidden -Wait -PassThru; exit $p.ExitCode "
        "} catch { exit 13 }"
    )
    code, _, _ = run_command(powershell(launcher), timeout=180)
    if code == 4:
        # Readable only with elevation, and not a previous installer's RDP publisher.
        return True
    if code:
        emit('旧版 RDP 后台未能停用（授权取消或执行失败），请重试接管后再启用新隧道。')
        return False
    emit('旧版 RDP 后台已停用，WFH 将使用本机名称维护唯一的 RDP 隧道。')
    return True
