# FRP RDP setup

This repository installs `frpc` on Windows and exposes local RDP through an
existing `frps` server.

Server ports:

- `7000`: frp server control port
- `63389`: Windows A RDP tunnel
- `63390`: Windows B RDP tunnel

## Server

Create `/etc/frp/frps.toml` from `frps.example.toml`, then set a strong token:

```toml
bindPort = 7000

auth.method = "token"
auth.token = "YOUR_TOKEN"
```

Run `frps` as a systemd service and open only the required ports in the server
firewall or cloud security group.

Useful server commands:

```bash
sudo systemctl status frps
sudo journalctl -u frps -f
sudo cat /etc/frp/frps.toml
```

## Windows clients

Run PowerShell as Administrator.

Windows A:

```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope Process
.\install-frpc-service.ps1 -ClientName A -ServerAddr YOUR_FRP_SERVER -Token YOUR_TOKEN
```

Windows B:

```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope Process
.\install-frpc-service.ps1 -ClientName B -ServerAddr YOUR_FRP_SERVER -Token YOUR_TOKEN
```

The script downloads `frpc` 0.71.0, writes `C:\Program Files\frp\frpc.toml`,
enables Windows RDP, and installs a startup scheduled task named `FRP Client A`
or `FRP Client B`.

After both clients are online:

- A controls B with Remote Desktop: `YOUR_FRP_SERVER:63390`
- B controls A with Remote Desktop: `YOUR_FRP_SERVER:63389`

## Uninstall

Remove only the scheduled task:

```powershell
.\uninstall-frpc-service.ps1 -ClientName A
```

Remove the scheduled task and `C:\Program Files\frp`:

```powershell
.\uninstall-frpc-service.ps1 -ClientName A -RemoveFiles
```

## Troubleshooting

```powershell
Get-ScheduledTask -TaskName "FRP Client A"
Get-ScheduledTaskInfo -TaskName "FRP Client A"
Start-ScheduledTask -TaskName "FRP Client A"
Stop-ScheduledTask -TaskName "FRP Client A"
Get-Content "C:\Program Files\frp\frpc.toml"
Get-Content "C:\Program Files\frp\frpc.log" -Tail 100
Test-NetConnection YOUR_FRP_SERVER -Port 7000
mstsc /v:YOUR_FRP_SERVER:63389
```

## Security notes

This setup exposes RDP tunnel ports on the server. Keep strong Windows passwords
enabled, avoid using administrator accounts for daily RDP, and restrict
`63389-63390` at the cloud firewall/security group if you know the allowed
source IP addresses.

Do not commit real `frpc.toml` files or installation logs. If a token was ever
committed to a shared repository, rotate it on the server and reinstall the
clients with the new token.

