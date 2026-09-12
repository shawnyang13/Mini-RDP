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

By default A uses remote port `63389` and B uses `63390`. You can also make the
port explicit:

```powershell
.\install-frpc-service.ps1 -ClientName A -ServerAddr YOUR_FRP_SERVER -Token YOUR_TOKEN -RemotePort 63389 -LocalPort 3389
```

After both clients are online:

- A controls B with Remote Desktop: `YOUR_FRP_SERVER:63390`
- B controls A with Remote Desktop: `YOUR_FRP_SERVER:63389`

## Python UI

Install Python 3 on Windows first, then run the UI from this repository.

If `python` still opens the WindowsApps placeholder or returns nothing in
PowerShell, run:

```powershell
powershell -ExecutionPolicy Bypass -File .\setup-python-path.ps1 -SetExecutionPolicy
```

Open a new PowerShell window afterward and verify:

```powershell
python --version
```

The Python UI provides a small Windows desktop manager for frp:

- shows remote SSH user, hostname, public IP, and `frps` service status
- starts or stops the remote `frps` systemd service over SSH
- shows configured clients and dashboard-discovered TCP proxies
- marks the local client separately from remote RDP clients
- starts or stops local `frpc`
- keeps local `frpc` running and restarts it after unexpected exits
- can install or remove a per-user Windows logon startup entry for the local daemon
- can generate a new token locally and upload it to the remote `frps.toml`

Create a local config from the example:

```powershell
Copy-Item .\frp-ui.config.example.json .\frp-ui.config.json
notepad .\frp-ui.config.json
```

Install Python dependencies. The current UI uses only the standard library, so
this command should finish without downloading third-party packages:

```powershell
python -m pip install -r requirements.txt
```

Then run:

```powershell
.\run-frp-ui.ps1
```

For a non-GUI validation pass:

```powershell
.\run-frp-ui.ps1 -Check
```

Run the standard-library regression tests with:

```powershell
python -m unittest -v
```

The startup option creates a per-user Windows startup entry named
`FRP Windows UI Daemon` that runs after sign-in without requiring administrator
permissions:

```powershell
pythonw .\frp_ui.py --daemon
```

If `python` points to `Microsoft\WindowsApps\python.exe`, use
`run-frp-ui.ps1`; it searches common Python install locations and ignores the
WindowsApps placeholder.

The UI starts a separate single-instance daemon process, so closing the UI does
not stop monitoring. The daemon writes `runtime\frpc-ui.toml`, starts
`frpc.exe`, and restarts it if it exits unexpectedly. Its activity is recorded
in `runtime\frp-daemon.log`. If `frpc.exe` is installed under
`C:\Program Files\frp`, normal user permissions are enough because the daemon
stores its own config and logs under `runtime`.

Disconnect normally needs no elevation. If an older `frpc.exe` was started by
an administrator, service, or elevated task, Windows will request UAC approval
once before the UI can stop that process. The UI reports success only after it
confirms that the selected `frpc.exe` processes have exited.

The manager UI is also single-instance within the Windows login session. The
Clients list shows only ports currently online on frps; local proxy names found
in this machine's managed and legacy configs remain classified as `local` after
disconnecting.

The local client config must explicitly set `server_addr`, `server_port`, and
`local_port`. Set `name` to `auto` when the same code is copied to multiple
machines; the UI will derive a proxy name from the Windows hostname. For the RDP public port, either set `remote_port`
explicitly or enable `auto_allocate_remote_port` with `remote_port_range`.
The default Python UI config uses the shared client port pool `63380-63390`.
Before each manual connect, the UI queries Mars over SSH, checks which ports in
that range are already listening, and assigns the first free port in ascending
order. Automatic reconnects reuse the assigned port unless `frpc` exits, in
which case the next attempt queries the port pool again. After disconnecting,
the next connect allocates again.

The UI treats local process state and tunnel state separately. If a local
`frpc.exe` process exists but the assigned remote port is not listening on
Mars, the local row is shown as running/starting instead of connected.

To list the real connected clients, enable the optional frps dashboard in
`frps.example.toml` and set `frps_dashboard.enabled` to `true` in
`frp-ui.config.json`. Keep the dashboard port restricted by firewall or expose
it only through an SSH tunnel.

Remote service start/stop requires the SSH user to be allowed to control the
systemd service without an interactive password prompt. Passwordless SSH alone
is enough for status checks, but not necessarily enough for `systemctl start`
or `systemctl stop`. Either grant the user suitable polkit/systemd permission,
or set `remote_server.use_sudo` to `true` and configure passwordless sudo for
only the required frps commands.

Token upload also requires write permission to `remote_server.frps_config_path`
on the server. The UI backs up the remote config before replacing
`auth.token`. Restart `frps` and reconnect `frpc` after uploading a new token.
On a typical server where `/etc/frp/frps.toml` is owned by `root` with `600`
permissions, the SSH user must either be `root` or have narrowly scoped
passwordless sudo/polkit permissions for editing that file and restarting
`frps`.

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
Get-ItemProperty 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name 'FRP Windows UI Daemon'
```

## Security notes

This setup exposes RDP tunnel ports on the server. Keep strong Windows passwords
enabled, avoid using administrator accounts for daily RDP, and restrict
`63389-63390` at the cloud firewall/security group if you know the allowed
source IP addresses.

Do not commit real `frpc.toml` files or installation logs. If a token was ever
committed to a shared repository, rotate it on the server and reinstall the
clients with the new token.

