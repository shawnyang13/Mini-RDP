# FRP Windows RDP 一键部署包

> [!IMPORTANT]
> **使用前必读：你需要从云服务商租一台有公网 IP 地址的服务器，作为自己的中转服务器。**
>
> WFH 不提供任何公共服务器。所有电脑（Windows、Linux）都主动连到你自己的 FRP 中转服务器（frps），远程桌面、SSH 和文件共享都经它转发。家里或公司的电脑因此不需要公网 IP，也不用在路由器上开端口。
>
> - **要求**：向云服务商（阿里云、腾讯云、AWS 等）租一台带公网 IPv4 地址的 Linux 云服务器，系统带 `systemd`（Ubuntu / Debian 等都可以）。家用宽带通常没有固定公网 IP，不适合做中转。
> - **配置**：最低配就够，例如 1 核 CPU、1–2 GB 内存。frps 本身占用很少。
> - **费用**：入门级云服务器按年付费通常很便宜，常见每年几十到一两百元，以各云厂商当期活动价为准。
> - **带宽**：决定远程桌面的流畅度和经中转传文件的速度。办公用 RDP 有几 Mbps 即可；文件共享会优先走点对点（XTCP），打洞失败时才经服务器中转。
> - **地域**：选离你常用电脑近的地域，延迟更低。
> - **安全组/防火墙**放行：管理用 SSH（22）、frps 端口（默认 7000）、RDP 端口段（默认 63380–63390）、SSH 端口段（默认 6000–6010）。
>
> 服务器准备好后，按 [一键安装 frps（Linux）](#一键安装-frpslinux) 部署，再在每台 Windows 上运行 WFH 填写连接设置。服务器地址、FRP Token 和 SSH 账号只保存在各电脑本地的私有配置里，不要提交到仓库。

默认 RDP、SSH、Share FILE 的初始化、端口范围和编辑方式见 [WFH 默认服务](docs/default-services.md)。

Linux 机器（如编译服务器）可运行 `linux/wfh_linux.py`，把 SSH 发布到同一中转，WFH 列表中即出现 `<主机名>-ssh`，双击以其声明的用户登录，见 [Linux 守护进程](docs/linux-daemon.md)。

## 打包 WFH.exe

打包相关文件统一位于 `package` 目录。安装 PyInstaller 后运行：

```powershell
python -m pip install pyinstaller
python -m pip install -r .\manage\requirements.txt
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\package\build-wfh.ps1
```

输出程序为 `package\dist\WFH.exe`。脚本会创建 `package\dist\config` 并复制一份示例配置。
配置不会嵌入 EXE；将私有 `frp-ui.config.json` 放在 `package\dist\config` 目录即可。
本机测试时可自动复制当前配置：

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\package\build-wfh.ps1 -IncludeLocalConfig
```

`-IncludeLocalConfig` 优先复制项目中的 `config\frp-ui.config.json`，不存在时兼容根目录的旧版 `frp-ui.config.json`；两处均不存在时会在构建前报错。不加此参数会保留 `package\dist\config` 中已有的私有配置。

需要在现有 WFH 运行期间准备新版时，可添加 `-OutputDirectory package\dist-next`，将产物输出到另一个目录。升级时退出原目录的前后台进程，仅替换 EXE 并保留原 `config`；首次设置的自动启用功能需要运行新版才能生效。

打包程序运行时只使用 EXE 旁的 `config\frp-ui.config.json`。正式配置缺失时，首次正常启动在该位置生成默认配置，不读取 `frp-ui.config-back.json` 等备份，也不回退到源码目录。若源码版仍在运行，需先停用其启动任务并停止后台再切换；同目录后台不妨碍重新打开 UI。

构建时关闭确认、前后台单实例及切换目录的行为见 [WFH 单实例说明](docs/wfh-single-instance.md)。

应用图标为 `package\assets\wfh-app-logo.png`。

## 新 Windows 首次启动

双击 `WFH.exe`，缺少配置时会自动打开“连接设置”；以后统一从 **Settings → 连接设置** 进入：

1. 填写服务器实际 IP/域名、FRP 端口和服务器现有的 `auth.token`，再填写 SSH 账号。Token 由服务器管理员提供，与 SSH 密码不同；没有可用密钥时，检查连接会弹窗输入 SSH 密码。
2. 下载与服务器版本一致的 Windows FRP 包，解压后选择 `frpc.exe`，确认服务器允许的 RDP 公网端口范围。WSL 不是必需项。
3. 点击“检查并保存连接”。若启用本机 RDP 隧道，程序会检测 Windows 版本、远程桌面开关、服务、端口监听和防火墙；需要设置时弹出 UAC 管理员授权，自动允许远程桌面、启用系统入站规则并设置服务自动启动。也可单独点击“一键启用远程桌面”。设置只需一次，检查并确认监听后才完成连接设置；必要时重启服务会断开已有 RDP 会话。
4. 检查还会列出缺项、FRP 端口可达性、SSH 登录和空闲端口；通过后启用后台和登录启动。FRP Token 在实际隧道建立时验证，端口可达不代表认证成功。

Windows 家庭版无法作为内置 RDP 主机；组策略禁止远程桌面、管理员授权取消或端口仍未监听时，程序显示原因并保留设置窗口。若 Windows 使用自定义 RDP 端口，请在配置编辑器同步 `local_client.local_port`。仅“检查连接”和“保存草稿”不会修改 Windows 系统设置。

连接设置包含“服务器与 SSH”“本机服务”“检查结果”“高级配置”四页。SSH 登录测试和忘记密码使用表单当前填写的账号；高级配置包含 JSON 编辑、重新加载及“更换 Token…”。更换 Token 会生成新值并显示（可复制），第 1 步打开终端 SSH 到服务器，由你在终端里输入 sudo 密码，脚本备份 frps 配置、写入新 `auth.token` 并重启 frps（WFH 不接触 sudo 密码）；第 2 步本机改用新 Token 并自动检查并保存连接。frps 重启后，其他电脑需各自在连接设置第一页填入新 Token。JSON 编辑会带入未保存的表单修改，保存后同步回表单并保持草稿状态，统一通过“检查并保存连接”应用。主窗口右上角只有 **About** 和 **Settings**：About 显示 WFH 版本（打包时写入 commit 和构建时间）、中转服务器（frps 地址、管理 SSH、服务与管理面板，不显示 Token）以及 frps/frpc/rclone 版本和更新检查；Settings 包含连接设置、文件共享、登录启动、退出与重启。frps 的 Stop/Restart 在 Remote server 卡片上，本机隧道的 Reconnect/Disconnect 在 Local tunnel 卡片上。

SSH 转发和文件共享可按需勾选。文件共享需要 `rclone.exe`，挂载远端盘符还需要 WinFsp；引导提供官方下载入口。默认共享目录为当前用户目录下的 `WFH-Share`。

“保存草稿”允许稍后继续，不会将未确认的修改应用到后台：每次“检查并保存连接”后，程序在 `config\frp-ui.config.applied.json` 记录已应用配置，草稿期间后台（RDP/SSH 隧道、文件共享、supervisor）继续按这份配置运行和自动恢复，Reconnect/Disconnect 也作用于它。首次设置完成前不会自动启动服务或不断尝试连接。已有完整配置仍可直接启动。

本仓库不重新实现 FRP。它使用
[fatedier/frp](https://github.com/fatedier/frp) 官方二进制，为 Linux 公网服务器和
Windows 远程桌面主机提供安装、配置、开机启动、更新与卸载脚本。

```text
远程电脑 -> 公网服务器 frps:服务器允许端口 -> Windows frpc -> RDP:3389
```

仓库不保存 `frps` 或 `frpc` 二进制。安装脚本只从官方 GitHub Release 下载，并使用
官方发布的 `frp_sha256_checksums.txt` 校验 SHA-256。

## 目录结构

| 目录 | 用途 |
|---|---|
| `deploy/` | Linux/Windows 安装、更新、卸载和统一版本管理 |
| `config/` | `frps`、`frpc` 与 Python UI 的示例及本地配置 |
| `manage/` | Python 管理 UI、启动脚本、依赖和回归测试 |

## 版本策略

Linux 和 Windows 默认读取 [frp-version.txt](deploy/frp-version.txt)，从而安装完全相同的
FRP 版本。不要只更新一端。

查看当前锁定版本：

```powershell
Get-Content .\deploy\frp-version.txt
```

## 前置条件

- 一台从云服务商租用、具有公网 IP 地址的 Linux 服务器（最低配即可，见文首说明），使用 `systemd`，架构为 x86-64、ARM64、
  ARMv7、RISC-V 64 或 LoongArch 64
- Linux 服务器已安装 `curl`、`tar`、`sha256sum` 和 `systemctl`
- Windows Pro、Enterprise 或其他能够接受 RDP 连接的版本
- Windows 管理员权限和启用了密码的本地/微软账户
- 部署脚本需要 Windows OpenSSH 客户端；打包 UI 可使用 SSH 密钥/Agent 或内置密码登录，服务器须允许对应的登录方式
- Linux 和 Windows 均能访问 GitHub Release
- Linux 服务器提供 `ss` 命令（一般由 `iproute2` 软件包安装）

Windows 家庭版通常只能作为远程桌面客户端，不能使用系统自带服务接受 RDP 登录。

## 一键安装 frps（Linux）

先把脚本和版本文件上传到公网服务器：

```powershell
ssh YOUR_SSH_USER@YOUR_FRP_SERVER "mkdir -p /tmp/frp-rdp"
scp .\deploy\install-frps-linux.sh .\deploy\frp-version.txt YOUR_SSH_USER@YOUR_FRP_SERVER:/tmp/frp-rdp/
```

登录服务器并执行安装。脚本会以隐藏输入方式询问 Token：

```bash
cd /tmp/frp-rdp
sudo bash install-frps-linux.sh --allow-ports 63380-63390
```

这里的 `63380-63390` 仅为示例。应替换为该服务器实际允许开放、并已配置到云安全组
和 Linux 防火墙的端口范围。脚本会把范围写入 `/etc/frp/allowed-ports`，供 Windows
安装器自动发现；该文件只包含端口范围，不包含 Token。

脚本将完成：

- 下载并校验官方 `frps`
- 安装到 `/usr/local/bin/frps`
- 写入 `/etc/frp/frps.toml`
- 创建低权限系统用户 `frp`
- 注册并启动 `frps.service`
- 设置异常退出自动重启和开机启动

非交互式部署可以传入 `--token`，但参数可能被 shell 历史或进程列表记录：

```bash
sudo bash install-frps-linux.sh --token 'YOUR_TOKEN' --allow-ports 63380-63390
```

安装器默认在服务端回环地址 `127.0.0.1:5000` 启用 Dashboard API，供 Python Manager
通过 SSH 查询在线客户端及其真实主机名；无需、也不应在云安全组中放行 `5000`。需要认证时可设置密码：

```bash
sudo bash install-frps-linux.sh \
  --allow-ports 63380-63390 \
  --dashboard-password 'CHANGE_THIS_PASSWORD'
```

验证服务端：

```bash
/usr/local/bin/frps --version
sudo systemctl status frps --no-pager
sudo journalctl -u frps -n 100 --no-pager
sudo /usr/local/bin/frps verify -c /etc/frp/frps.toml
```

## 一键安装 frpc（Windows）

在 Windows 上下载或克隆本仓库，然后在仓库目录以管理员身份打开 PowerShell：

```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope Process
.\deploy\install-frpc-service.ps1 `
  -ClientName A `
  -ServerAddr YOUR_FRP_SERVER `
  -SshUser YOUR_SSH_USER
```

脚本会以隐藏输入方式询问与 `frps` 相同的 Token，然后完成：

- 下载并校验与服务端匹配的官方 `frpc.exe`
- 安装到 `C:\Program Files\frp\frpc.exe`
- 写入 `C:\Program Files\frp\frpc.toml`
- 将配置权限限制为 SYSTEM 和本机管理员，保护其中的 Token
- 通过 SSH 读取服务器实际 `allowPorts`，自动选择并验证第一个空闲公网端口
- 启用 Windows 远程桌面和系统防火墙规则
- 注册 SYSTEM 权限的开机计划任务
- 设置异常退出后自动重启

第二台 Windows 主机使用不同的名称和公网端口：

```powershell
.\deploy\install-frpc-service.ps1 `
  -ClientName B `
  -ServerAddr YOUR_FRP_SERVER `
  -SshUser YOUR_SSH_USER
```

SSH 使用非交互模式。密钥不在默认位置时传入 `-SshKey`；SSH 地址与 FRP 公网地址
不同时传入 `-SshHost`：

```powershell
.\deploy\install-frpc-service.ps1 `
  -ClientName A `
  -ServerAddr YOUR_FRP_SERVER `
  -SshHost YOUR_SSH_HOST `
  -SshUser YOUR_SSH_USER `
  -SshKey "$env:USERPROFILE\.ssh\id_ed25519"
```

只有在无法使用 SSH 自动查询时，才手动指定端口：

```powershell
.\deploy\install-frpc-service.ps1 `
  -ClientName A `
  -ServerAddr YOUR_FRP_SERVER `
  -RemotePort 63380
```

旧服务器尚未生成 `/etc/frp/allowed-ports` 时，可以临时显式提供服务器范围：

```powershell
.\deploy\install-frpc-service.ps1 `
  -ClientName A `
  -ServerAddr YOUR_FRP_SERVER `
  -SshUser YOUR_SSH_USER `
  -RemotePortStart 63380 `
  -RemotePortEnd 63390
```

验证客户端：

```powershell
& "C:\Program Files\frp\frpc.exe" --version
& "C:\Program Files\frp\frpc.exe" verify -c "C:\Program Files\frp\frpc.toml"
Get-ScheduledTask -TaskName "FRP Client A"
Get-Process frpc
Test-NetConnection YOUR_FRP_SERVER -Port 7000
```

从另一台电脑连接：

```powershell
mstsc /v:YOUR_FRP_SERVER:ALLOCATED_PORT
```

`ALLOCATED_PORT` 是安装脚本最后输出并写入 `frpc.toml` 的自动分配端口。

## 更新 frps 和 frpc

先在仓库目录查询官方最新 Release，并更新统一版本文件：

```powershell
.\deploy\set-frp-version.ps1
Get-Content .\deploy\frp-version.txt
```

也可以锁定指定版本：

```powershell
.\deploy\set-frp-version.ps1 -Version 0.71.0
```

更新顺序必须是服务端在前、客户端在后。

1. 将新版本文件和 Linux 脚本上传到服务器：

   ```powershell
   scp .\deploy\install-frps-linux.sh .\deploy\frp-version.txt YOUR_SSH_USER@YOUR_FRP_SERVER:/tmp/frp-rdp/
   ```

2. 更新 `frps`，保留已有配置：

   ```bash
   cd /tmp/frp-rdp
   sudo bash install-frps-linux.sh --update-only
   ```

   从旧版脚本首次迁移且服务器还没有 `/etc/frp/allowed-ports` 时，同时传入配置中
   真实的允许范围，生成客户端发现所需的元数据：

   ```bash
   sudo bash install-frps-linux.sh --update-only --allow-ports ACTUAL_START-ACTUAL_END
   ```

3. 在每台 Windows 主机上以管理员身份更新 `frpc`，保留已有配置：

   ```powershell
   .\deploy\update-frpc.ps1
   ```

4. 确认两端版本号完全相同：

   ```bash
   /usr/local/bin/frps --version
   ```

   ```powershell
   & "C:\Program Files\frp\frpc.exe" --version
   ```

更新脚本会先用新程序验证旧配置。Windows 会保留
`C:\Program Files\frp\frpc.exe.bak`；Linux 初次安装覆盖配置时会保留带时间戳的
`frps.toml.bak-*`。跨大版本更新前仍应阅读官方 Release Notes。

## 特别注意事项

以下事项无法由通用脚本安全地自动完成：

- **云安全组**：在阿里云等平台手动放行 TCP `7000` 和服务器实际允许的 RDP 端口
  范围。建议将 RDP 端口的来源 IP 限制为可信地址。
- **Linux 防火墙**：根据发行版使用 `ufw`、`firewalld` 或 `nftables` 放行相同端口。
- **端口一致性**：`frps.toml` 的 `allowPorts`、云安全组和 Windows 客户端的
  `remotePort` 必须一致；README 中的 `63380–63390` 只是示例。端口不能被其他程序
  占用。
- **连续端口池**：当前一键脚本管理一个连续的 `START-END` 范围。服务器使用多个不连续
  范围或单独端口时，需要手工维护 `frps.toml` 并使用 `-RemotePort` 指定客户端端口。
- **自动分配并发**：脚本会查询服务器实时监听端口，但两台新电脑在完全相同的时刻安装
  仍可能选择同一端口。批量部署时应错开执行，或显式指定不同端口。
- **离线端口保留**：FRP 服务端无法列出尚未连接的客户端配置。长期离线的旧客户端
  所用端口可能被判断为空闲；需要为这类设备使用 `-RemotePort` 固定保留端口。
- **SSH 登录**：PowerShell 部署脚本的自动分配使用 `BatchMode=yes`，要求密钥或 SSH Agent；
  也可使用 `-RemotePort` 手动指定。WFH 图形界面支持密钥认证失败后弹窗密码登录，
  并可将密码保存在 Windows 凭据管理器供后台使用，见 [SSH 密码登录](docs/ssh-password-login.md)。
- **版本一致性**：始终使用同一份 `frp-version.txt`，并先更新 `frps`。不要让两端
  长期运行不同版本。
- **RDP 主机能力**：Windows 家庭版不能原生作为 RDP 主机；专业版也必须设置账户
  密码，并允许该账户远程登录。
- **公网风险**：RDP 公网端口会被扫描。使用强 Windows 密码、NLA、FRP Token，
  并优先设置来源 IP 白名单。
- **Token 保密**：不要把真实 Token 写入仓库、截图或聊天记录。Token 变更后必须
  同时更新 `frps.toml` 和所有 `frpc.toml`。
- **GitHub 网络**：无法访问 GitHub 时，需要手动从官方 Release 下载对应压缩包与
  校验文件；不要使用来源不明的镜像二进制。
- **防病毒误报**：部分安全软件可能隔离反向代理程序。只对白名单中的官方校验通过
  文件放行。
- **Dashboard**：默认只监听 `127.0.0.1:5000`，由 Manager 通过 SSH 访问。不要在云安全组或
  Linux 防火墙中向公网开放 `5000`。
- **管理方式冲突**：计划任务和 Python UI 守护程序只能选择一种，否则可能启动两个
  `frpc.exe` 进程。

## 常用配置位置

| 组件 | 程序 | 配置 | 日志 |
|---|---|---|---|
| Linux `frps` | `/usr/local/bin/frps` | `/etc/frp/frps.toml` | `journalctl -u frps` |
| Windows `frpc` | `C:\Program Files\frp\frpc.exe` | `C:\Program Files\frp\frpc.toml` | `C:\Program Files\frp\frpc.log` |

## 卸载 Windows 客户端

只删除计划任务，保留程序和配置：

```powershell
.\deploy\uninstall-frpc-service.ps1 -ClientName A
```

删除计划任务以及 `C:\Program Files\frp`：

```powershell
.\deploy\uninstall-frpc-service.ps1 -ClientName A -RemoveFiles
```

## 可选 Python 管理界面

一键部署不依赖 Python UI。需要桌面状态查看、动态端口选择或 SSH 管理服务端时，才需
使用 [frp_ui.py](manage/frp_ui.py)。首次使用：

```powershell
Copy-Item .\config\frp-ui.config.example.json .\config\frp-ui.config.json
notepad .\config\frp-ui.config.json
python -m pip install -r .\manage\requirements.txt
.\manage\run-frp-ui.ps1
```

若由 UI 守护程序管理 `frpc`，先删除 `FRP Client A/B` 计划任务，但不要删除
`C:\Program Files\frp`。UI 配置中的 `local_client.frpc_path` 应指向
`C:\Program Files\frp\frpc.exe`。

Settings 中的 “Enable at sign-in” 注册的是后台 supervisor，不是 Manager 图形界面。
该计划任务在当前用户登录 Windows 时启动；supervisor 会在 daemon 异常退出后 5 秒重新拉起，
任务自身异常退出时 Windows 也会在一分钟后重启任务。daemon 运行期间会生成
`runtime/frpc-ui.toml`，并统一启动和监控其中配置的 RDP、SSH 等全部代理。
关闭窗口不会停止后台；要停止全部服务，请使用 Settings →“退出与重启”中的“彻底退出”，需要整体重启时用“重启（前后台）”，详见 [WFH 单实例说明](docs/wfh-single-instance.md)。启用或禁用登录启动只修改计划任务状态，不会中断当前的 `frpc` 连接。选择会保存为 `startup.enabled`：禁用后，重新打开 WFH 或 Reconnect/Disconnect 不会再自动重新注册；重新完成“检查并保存连接”或点击“Enable at sign-in”会再次启用。

frpc 连接时会向 frps 上报 Windows 主机名，本项目生成的配置还会写入主机名注解作为兼容信息。
Manager 从 `127.0.0.1:5000` 的 frps API 按 `clientID` 关联代理与客户端，因此
“Connected clients”不再依赖 `WINDOWS-A/WINDOWS-B` 之类的静态占位。Manager 还会通过
Windows WTS API 显示本机当前是否存在活动 RDP 会话，以及控制端计算机名、可识别的客户端
地址和登录用户。

`runtime/frpc-ui.toml` 是 Manager 在启动或重启 `frpc` 前生成的运行时文件，不应直接编辑。
需要持久添加其他 TCP 代理时，在私有的 `config/frp-ui.config.json` 中配置
`extra_proxies`：

```json
"extra_proxies": [
  {
    "name": "win-a-wsl-ssh",
    "type": "tcp",
    "service": "SSH",
    "local_ip": "127.0.0.1",
    "local_port": 22,
    "remote_port": 6000
  }
]
```

对应的远程端口还必须包含在服务端 `frps.toml` 的 `allowPorts` 中，并在云安全组和 Linux
防火墙中放行。Windows `frpc` 使用 `127.0.0.1` 访问 WSL 服务时，WSL 必须保持运行。

运行检查和回归测试：

```powershell
.\manage\run-frp-ui.ps1 -Check
python -m unittest discover -s .\manage -v
```

### Manager 实例隔离与运行状态

- 旧版 `known_clients` 已不再读取，可从私有配置中删除；远程客户端由 frps Dashboard 动态发现，本地客户端由配置与进程状态识别。

- Manager 根据 `frpc_path` 与 `config_path` 识别自己的 frpc 实例。其他实例不会阻止本实例启动，也不会被当作本实例正在运行。
- UI 的 Disconnect / Reconnect 只重启本项目的 RDP/SSH daemon 并应用已保存配置，不停止文件服务或其他目录的 frpc。
- 后台锁按项目目录隔离，源码版与打包版不会互相阻止启动。不同目录使用独立配置；同时连接同一 frps 时须使用不同代理名称与远程端口。
- 本地进程停止后，状态栏和该进程管理的客户端行同步显示断开，不等待远端 Dashboard 清除旧在线记录。
- 在线判断要求 Dashboard 返回的代理名称、远程端口和在线状态一致。Dashboard 禁用或不可用时，仅显示进程运行状态，不据此确认代理在线；代理在线也不代表 RDP 登录已验证。
- 自动分配端口保存在生成的 TOML 旁边，例如 `runtime/frpc-ui.state.json`，不再回写用户 JSON 配置。状态按服务器地址、服务器端口和代理名称匹配，并检查端口是否在当前范围内。
- 生成的 TOML 使用 UTF-8，支持中文路径及字符串转义；配置和状态文件均通过临时文件替换，避免读取到写入一半的内容；目标文件正被其他进程读取导致 Windows 拒绝替换时会短暂重试。附加代理（如 SSH）自动分配的远端端口与 RDP 端口一起保存在 `frpc-ui.state.json`，管理 SSH 暂时无法登录时沿用上次端口启动，不再阻止 RDP 隧道。
- 回归测试中的 TOML 解析检查需要 Python 3.11 或更高版本。

## 私有文件夹共享（WebDAV / P2P 优先）

Settings →“文件共享”→“管理共享文件夹”打开的 **Files** 窗口支持把本地目录共享给另一台电脑，并在访问端挂载为 `Z:` 等网络盘。
使用 XTCP 点对点连接，建立连接超时后自动回退到 STCP，经 frps 中转。文件功能使用独立进程，不要求启动 RDP。

共享端需要 rclone，挂载端还需要 WinFsp。安装、界面操作、双端配置及缓存恢复说明见：
[文件夹共享与网络盘指南](docs/file-sharing.md)。

## 持久配置与服务自动恢复

- 从配置编辑器或 Files 保存的设置写入私有 JSON，并自动注册当前用户登录后的后台 supervisor；关闭 UI 不影响后台服务。
- supervisor 持续读取配置，恢复 RDP/SSH daemon 和文件 daemon。文件依赖未就绪时独立重试，不阻断其他服务。
- RDP 与 `extra_proxies` 中的 SSH 等代理由同一个 frpc 管理。网络恢复后 frpc 自动重连，进程退出后 daemon 重启；已经分配的 RDP 端口保留，发生端口冲突时才尝试重新分配。
- 修改 RDP/SSH 配置会重启对应隧道；修改文件配置先等待待上传缓存，再重启文件服务。
- 配置了 WSL 服务时，每 30 秒检查其活动状态并恢复。仅配置 SSH 代理不会安装 SSH 服务端。
- 手动 Disconnect 会持久保存 `local_client.enabled: false`；Reconnect 重新启用。Files 的 Stop 保存 `files.auto_start: false`，Start 重新启用。
- 自动启动目前使用用户登录任务；用户尚未登录时的系统级启动需要另行配置，盘符挂载需要用户会话。
- 从源码切换到 EXE（或更换程序位置）后，保存配置会更新启动任务指向；目标路径变化时会重新启动该任务。保持相同路径时不会因保存而重启整个 supervisor。

## 上游项目

- 源码与文档：[fatedier/frp](https://github.com/fatedier/frp)
- 官方版本：[fatedier/frp Releases](https://github.com/fatedier/frp/releases)
