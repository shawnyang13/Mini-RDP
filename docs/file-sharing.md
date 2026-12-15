# 私有文件夹共享与网络盘

Settings →“文件共享”→“管理共享文件夹”打开的 **Files** 窗口提供本地目录共享和远程盘符挂载。传输使用 XTCP 点对点连接，建立连接超时后回退到 STCP，由 frps 中转。

共享端和访问端都需要连接到同一台 frps，使用相同的 FRP Token。两台电脑不需要开启 RDP；文件功能使用独立的 `frpc.exe` 进程和配置，不依赖 RDP 端口分配或 SSH 管理权限。

## 1. 安装依赖

两台 Windows 电脑都需要 FRP 客户端和 rclone。现有安装中的 `local_client.frpc_path`、`server_addr`、`server_port` 和 `token` 会被文件功能复用。

在仓库根目录执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\deploy\install-files-tools.ps1
```

脚本从 rclone 官方下载站获取 [锁定版本](../deploy/rclone-version.txt)，校验官方 SHA-256 后安装到 `tools/rclone.exe`。它不修改系统执行策略。

**需要挂载盘符的电脑**还需要 WinFsp。可以使用官方安装程序，或者执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\deploy\install-files-tools.ps1 -InstallWinFsp
```

该选项通过 winget 安装 `WinFsp.WinFsp`，可能出现系统管理员授权提示。只提供共享目录的电脑无需 WinFsp。

运行 Manager 时使用日常登录账户；盘符属于该用户会话。不要为了挂载而以 SYSTEM 或其他账户运行。

## 2. 在 A 电脑共享文件夹

1. 打开 Settings → 文件共享 → **管理共享文件夹** → **Share folder**。
2. 填写唯一名称，例如 `home-documents`，通过 **Browse** 选择 `D:\Shared`；本地端口默认从 `18780` 起选取。
3. 需要禁止修改时勾选 **Read only**；默认允许读取、上传、创建目录、重命名和删除。
4. **Save** 后自动启用持久后台管理；也可以点击 **Start**。

不需要复制任何连接信息：WebDAV 密码和隧道密钥由 FRP Token 和共享名称通过 HMAC-SHA256 计算得出，用同一 frps、同一 Token 的电脑都能算出相同的值，配置文件中不保存它们。因此**持有 FRP Token 即可访问所有共享**，请像保管服务器密码一样保管 Token；更换 Token 会同时更换所有共享凭据，所有电脑需要使用新 Token。

共享名称在同一 frps 上应唯一。程序只监听 `127.0.0.1`，不会把 WebDAV 端口直接开放到公网或局域网。rclone 默认不跟随符号链接和目录联接。本程序不允许共享包含项目配置或文件运行目录的父目录。

## 3. 在 B 电脑打开

1. 确认 B 的 Manager 已配置相同的 frps 地址、端口和 FRP Token，并且是同一版本（凭据推导方式一致）。
2. 在主界面 Client services 中双击 A 的共享（黄色文件夹图标）。
3. 第一次挂载时如果没有 WinFsp，会提示通过 winget 安装（需要管理员授权一次）。
4. WFH 自动添加一个挂载条目（空闲盘符，从 `Z:` 向前选；空闲本地端口），开启文件服务，后台应用配置后（约十几秒）挂载出盘符并在资源管理器中打开。之后再双击直接打开该盘符。

也可以在 **Files** → **Mount remote** 手动添加挂载，只需填写共享名称、本地端口和盘符。

访问端的 WebDAV 请求发往本机 frpc visitor；它先尝试 XTCP，超时后自动使用不监听本地端口的 STCP visitor。服务端有两个代理，均指向同一个本地 WebDAV 服务。两种隧道都启用 FRP 代理加密，frpc 与 frps 的控制连接启用 TLS。

P2P 成功依赖两侧网络和 UDP/STUN 可达性。STCP 不需要分配新的公网文件端口，也不占用 `allowPorts` 中的 TCP 代理端口。现有 frps 控制端口仍需可达。

**P2P 与中转的选择发生在新连接建立时**，不会迁移正在传输的连接。Files 窗口中的 “XTCP preferred” 表示配置策略，不是当前每条连接实际使用 P2P 的检测结果。

## 4. 上传、停止和恢复

- 挂载启用 `--vfs-cache-mode writes`：写入先进入本地缓存，文件关闭后才上传。资源管理器复制完成不一定意味着共享端已经收到全部数据。
- 停止前先关闭正在编辑的文件，再点击 **Stop / unmount**。Manager 连续检查上传队列，待队列清空且无上传错误后请求 rclone 退出，再停止本功能的其他进程。
- 检查上传队列不能判断所有应用程序是否仍持有打开的文件，请先自行关闭这些文件。
- 网络故障时会等待恢复，不直接丢弃待上传内容。长期处于 `draining` 时查看 `runtime/files/mount-名称.log`。
- 不要删除 `runtime/files/cache`。正常停止、进程异常退出时均保留缓存；以相同共享身份重新启动后，rclone 可以继续处理未完成的缓存上传。
- 后台管理只重启它自己的子进程；关闭 Manager 窗口不会停止文件服务。文件共享和 RDP 的 Start/Stop 是独立的。
- 保存配置后 supervisor 会检测变化，先等待缓存上传，再重启文件服务应用配置。更换共享服务器、共享名称或用户名会使用新的缓存目录，应先处理完旧缓存的上传。
- WebDAV 网络盘适合个人文件交换，不提供多人同时编辑同一文件的冲突合并。避免两台电脑同时覆盖同一文件。

若挂载进程无法启动、无法响应，且确认要立即停止，可以使用 `--files-stop --force`。这会跳过上传等待，保留缓存，但未关闭文件中的应用程序数据可能尚未保存。

## 登录启动

Files 中新增共享或挂载时会自动设置 `auto_start: true`，并注册当前用户登录启动的 supervisor 计划任务。
supervisor 每 5 秒重新读取持久配置，恢复退出的 RDP/SSH daemon，并独立恢复文件 daemon；缺少依赖时每 15 秒重试文件服务，不影响 RDP/SSH。

Files 的 **Stop / unmount** 会持久保存 `auto_start: false`，避免后台立即重启刚手动停止的服务；**Start** 恢复为 `true`。
关闭界面不会停止服务。自动启动时机是 Windows 用户登录后，适用于 WSL 和用户盘符；未登录启动需要另外配置系统启动方式。

主界面的 **Disconnect** 持久关闭 RDP/SSH 隧道，**Reconnect** 重新启用并应用配置。文件服务不随 RDP/SSH 的手动断开而关闭。
如 SSH 在 WSL 中，配置 `startup.wsl_distribution` 与 `startup.wsl_services`（如 `ssh.socket`）；后台每 30 秒检查并恢复停止的 WSL 服务。FRP 代理只能转发到已安装的 SSH 服务，不会自动安装 SSH 服务端。

## 配置示例

Files 窗口会写入私有的 `config/frp-ui.config.json`。也可以通过现有配置编辑器手动维护 `files` 部分。下面是共享端示例，路径需存在，凭据需自行替换：

```json
"files": {
  "rclone_path": ".\\tools\\rclone.exe",
  "auto_start": true,
  "shares": [{
    "name": "home-documents",
    "path": "D:\\Shared",
    "port": 18780,
    "credentials": "derived",
    "read_only": false
  }],
  "mounts": []
}
```

访问端示例：

```json
"files": {
  "rclone_path": ".\\tools\\rclone.exe",
  "auto_start": true,
  "shares": [],
  "mounts": [{
    "name": "home-remote",
    "share_name": "home-documents",
    "bind_port": 18781,
    "drive": "Z:",
    "credentials": "derived",
    "fallback_timeout_ms": 1000,
    "read_only": false
  }]
}
```

一台电脑可以同时配置多个共享和挂载。本地端口不可重复，盘符必须空闲，条目名称只能包含小写字母、数字、连字符和下划线。

默认（`"credentials": "derived"`）不在 JSON 中保存共享密码和密钥，升级时会自动删除旧条目中保存的值。需要单独授权某个共享时，可以设为 `"credentials": "manual"` 并手动填写 `username`、`password`、`secret_key`，访问端填写相同的值。rclone 子进程通过环境变量接收凭据，不把密码放到命令行。生成的 FRP 配置位于 `runtime/files/frpc.toml`；Windows 下该目录限制为当前用户和 SYSTEM 访问。

## 命令行与排错

```powershell
python .\manage\frp_ui.py --files-check
python .\manage\frp_ui.py --files-start
python .\manage\frp_ui.py --files-status
python .\manage\frp_ui.py --files-stop
```

`--files-check` 检查依赖、本地端口、盘符和生成的 FRP 配置；需在文件共享停止时执行。它不代表远程共享已经在线。

日志位于 `runtime/files/`：`frpc.log`、`share-名称.log`、`mount-名称.log`。文件状态位于 `status.json`，不包含密码。

打包时，如果 `tools/rclone.exe` 存在，构建脚本会把它复制到 `package/dist/tools/`。分发时需要整个输出目录；挂载端仍需要单独安装 WinFsp。

## 验证

```powershell
python -m unittest discover -s .\manage -v

# 可选：运行真实 rclone 和 FRP 配置验证，仅使用临时目录及回环网络
$env:WFH_TEST_RCLONE = (Resolve-Path .\tools\rclone.exe).Path
$env:WFH_TEST_FRPC = "C:\Program Files\frp\frpc.exe"
python -m unittest discover -s .\manage -v

# 如有可运行的 frps，可额外验证 XTCP 不可用时的 STCP 上传/下载
$env:WFH_TEST_FRPS = "C:\Path\To\frps.exe"
python -m unittest discover -s .\manage -v
```

## 相关文档

- [FRP XTCP 与 STCP 回退](https://gofrp.org/zh-cn/docs/features/xtcp/)
- [rclone WebDAV 服务](https://rclone.org/commands/rclone_serve_webdav/)
- [rclone Windows 挂载及缓存](https://rclone.org/commands/rclone_mount/)
- [WinFsp 安装要求](https://rclone.org/install/)
