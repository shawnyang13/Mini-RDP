# FRP RDP setup

`Mars` is running `frps` 0.71.0 as a systemd service.

Server ports:

- `7000`: frp server control port
- `63389`: Windows A RDP tunnel
- `63390`: Windows B RDP tunnel

On Windows A, run PowerShell as Administrator:

```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope Process
.\install-frpc-service.ps1 -ClientName A -ServerAddr YOUR_FRP_SERVER
```

On Windows B, run PowerShell as Administrator:

```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope Process
.\install-frpc-service.ps1 -ClientName B -ServerAddr YOUR_FRP_SERVER
```

The script installs `frpc` as a Windows startup scheduled task named `FRP Client`.

After both clients are online:

- A controls B with Remote Desktop: `YOUR_FRP_SERVER:63390`
- B controls A with Remote Desktop: `YOUR_FRP_SERVER:63389`

Useful server commands:

```bash
sudo systemctl status frps
sudo journalctl -u frps -f
sudo cat /etc/frp/frps.toml
```

Useful Windows commands:

```powershell
Get-ScheduledTask -TaskName "FRP Client"
Get-ScheduledTaskInfo -TaskName "FRP Client"
Get-Content "C:\Program Files\frp\frpc.toml"
```

Security note: this setup exposes two RDP tunnel ports on the server. Keep strong Windows passwords enabled, avoid using administrator accounts for daily RDP, and restrict ports `63389-63390` at the cloud firewall/security group if you know the two Windows public IP addresses.

