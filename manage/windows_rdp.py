"""Configure the built-in Windows RDP host through a narrowly scoped UAC action."""
import base64
import json
import os


STATUS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$edition = (Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion').EditionID
$system = Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Terminal Server'
$tcp = Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Terminal Server\WinStations\RDP-Tcp'
$policy = Get-ItemProperty 'HKLM:\SOFTWARE\Policies\Microsoft\Windows NT\Terminal Services' -ErrorAction SilentlyContinue
$service = Get-CimInstance Win32_Service -Filter "Name='TermService'"
$listeners = @(Get-NetTCPConnection -State Listen -LocalPort $tcp.PortNumber -ErrorAction SilentlyContinue)
$rules = @(Get-NetFirewallRule -PolicyStore ActiveStore -Name 'RemoteDesktop-UserMode-In-TCP' -ErrorAction SilentlyContinue)
[ordered]@{
    edition = $edition
    supported = ($edition -match '^(Professional|Enterprise|Education|Server|Ultimate|Business|IoTEnterprise)')
    allowed = ($system.fDenyTSConnections -eq 0)
    policy_denied = ($null -ne $policy -and $policy.fDenyTSConnections -eq 1)
    port = [int]$tcp.PortNumber
    running = ($service.State -eq 'Running')
    listening = (@($listeners | Where-Object { $_.OwningProcess -eq $service.ProcessId }).Count -gt 0)
    firewall = (@($rules | Where-Object { $_.Enabled -eq 'True' -and $_.Action -eq 'Allow' }).Count -gt 0)
} | ConvertTo-Json -Compress
"""

ENABLE_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$edition = (Get-ItemProperty 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion').EditionID
if ($edition -notmatch '^(Professional|Enterprise|Education|Server|Ultimate|Business|IoTEnterprise)') { exit 10 }
$policy = Get-ItemProperty 'HKLM:\SOFTWARE\Policies\Microsoft\Windows NT\Terminal Services' -ErrorAction SilentlyContinue
if ($null -ne $policy -and $policy.fDenyTSConnections -eq 1) { exit 11 }
Set-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Terminal Server' -Name fDenyTSConnections -Value 0
Get-NetFirewallRule -Name 'RemoteDesktop-*' | Enable-NetFirewallRule
Set-Service TermService -StartupType Automatic
Start-Service TermService
$port = (Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Terminal Server\WinStations\RDP-Tcp').PortNumber
function Test-RdpListener {
    $service = Get-CimInstance Win32_Service -Filter "Name='TermService'"
    return @((Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue) |
        Where-Object { $_.OwningProcess -eq $service.ProcessId }).Count -gt 0
}
for ($attempt = 0; $attempt -lt 5; $attempt++) {
    if (Test-RdpListener) { exit 0 }
    Start-Sleep -Seconds 1
}
Restart-Service TermService -Force
for ($attempt = 0; $attempt -lt 15; $attempt++) {
    if (Test-RdpListener) { exit 0 }
    Start-Sleep -Seconds 1
}
exit 12
"""


def powershell(script):
    encoded = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
    return ['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass', '-EncodedCommand', encoded]


def rdp_status(run_command):
    if os.name != 'nt':
        raise ValueError('自动启用远程桌面仅支持 Windows。')
    code, output, _ = run_command(powershell(STATUS_SCRIPT), timeout=20)
    try:
        status = json.loads(output) if code == 0 else None
        if not isinstance(status, dict) or not all(key in status for key in
                ('edition', 'supported', 'allowed', 'policy_denied', 'port', 'running', 'listening', 'firewall')):
            raise ValueError()
        return status
    except (ValueError, TypeError):
        raise ValueError('无法读取 Windows 远程桌面状态，请确认系统服务和 PowerShell 可用。') from None


def rdp_problems(status, port):
    if not status['supported']:
        return ['Windows 家庭版或当前版本不支持内置 RDP 被连接；请使用专业版、企业版、教育版或 Windows Server。']
    if status['policy_denied']:
        return ['组策略禁止远程桌面，请联系系统管理员解除策略后重试。']
    problems = []
    if int(status['port']) != int(port):
        problems.append(f"Windows RDP 实际端口为 {status['port']}，请在配置编辑器将 local_client.local_port 改为该端口。")
    for key, message in (('allowed', 'Windows 尚未允许远程桌面连接。'),
                         ('running', '远程桌面服务尚未运行。'),
                         ('listening', '远程桌面服务尚未建立 RDP 监听器。'),
                         ('firewall', '远程桌面 TCP 入站防火墙规则尚未启用。')):
        if not status[key]:
            problems.append(message)
    return problems


def prepare_rdp(run_command, port, emit, enable=False):
    """Read by default; change Windows settings only for the explicit enable action."""
    status = rdp_status(run_command)
    problems = rdp_problems(status, port)
    if not problems:
        emit(f'Windows 远程桌面：已启用，端口 {port} 正在监听。')
        return True
    if not enable or not status['supported'] or status['policy_denied'] or int(status['port']) != int(port):
        for problem in problems:
            emit('待完成：' + problem)
        if status['supported'] and not status['policy_denied']:
            emit('可点击“一键启用远程桌面”，或“检查并保存连接”并接受 Windows 管理员授权。')
        return False
    emit('正在启用远程桌面，请接受 Windows UAC 管理员授权。将允许 RDP、启用系统防火墙规则并自动启动服务；必要时重启服务会断开已有 RDP 会话。')
    encoded = powershell(ENABLE_SCRIPT)[-1]
    launcher = (
        "$ErrorActionPreference='Stop'; try { "
        "$p=Start-Process -FilePath (Join-Path $PSHOME 'powershell.exe') "
        "-ArgumentList @('-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass','-EncodedCommand',"
        f"'{encoded}') -Verb RunAs -WindowStyle Hidden -Wait -PassThru; exit $p.ExitCode "
        "} catch { exit 13 }"
    )
    code, _, _ = run_command(powershell(launcher), timeout=180)
    if code:
        emit({10: '当前 Windows 版本不支持内置 RDP 被连接。',
              11: '组策略禁止远程桌面，请联系管理员。',
              12: '已启用设置，但 RDP 仍未监听，请检查 Windows 远程桌面事件日志。',
              13: '管理员授权已取消或无法启动；可重新点击“一键启用远程桌面”。'
              }.get(code, '远程桌面启用失败或超时，请检查 Windows 设置后重试。'))
        return False
    status = rdp_status(run_command)
    problems = rdp_problems(status, port)
    for problem in problems:
        emit('待完成：' + problem)
    if not problems:
        emit(f'Windows 远程桌面已启用并确认监听 {port}；设置将在重启后保留。')
    return not problems
