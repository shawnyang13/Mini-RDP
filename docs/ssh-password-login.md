# SSH 密码登录

FRP Token 与 SSH 登录密码是两种不同的凭据。Token 用于 FRP 隧道认证；SSH 用于自动分配端口、读取服务器状态、通过 Dashboard 查询客户端以及管理 frps。

## 登录流程

- 程序先使用 Windows OpenSSH 的密钥或 SSH Agent 登录，继续支持已有的 `~/.ssh/config` 配置。
- 密钥认证失败后，UI 弹出密码窗口，显示实际服务器地址、端口和用户名。用户名取自 `remote_server.ssh_user`，需要先在配置中填写正确的服务器和账号。
- 首次使用密码连接未知服务器时，需要确认服务器 SHA-256 指纹。已知服务器的指纹变化时拒绝连接，不会自动忽略。
- 勾选“记住密码”后，验证成功的密码保存到当前用户的 Windows 凭据管理器（`WFH/SSH/…`），不会写入 JSON、日志或进程命令行。同一用户的后台 daemon 可以读取它，供自动分配端口使用。
- 不勾选时，仅当前 UI 会话可以使用密码；独立后台需要密钥或已保存的密码。
- 取消或密码错误后不会在每次刷新时重复弹窗。进入 **Settings → 连接设置 → 服务器与 SSH**，点击 **SSH 登录测试** 重试，或用 **忘记此账号的 SSH 密码** 删除表单当前账号保存的凭据。登录测试使用未保存的表单信息，不会自动保存配置或启用后台。
- 后台不显示密码窗口；缺少凭据时记录需要打开 UI 登录的提示。后台运行在其他 Windows 用户下时，无法使用当前用户保存的密码。

密码连接支持 `~/.ssh/config` 的 HostName 和 Port；当前不支持 ProxyJump、ProxyCommand、HostKeyAlias。新电脑没有 `Mars` 别名时，应直接填服务器 IP／域名。密码登录不会自动获得 sudo 权限；需要提权的服务器管理操作仍受服务器 sudo 配置限制。

源码运行或重新打包前安装依赖：

```powershell
python -m pip install -r .\manage\requirements.txt
```

## Mars 服务端设置

`deploy/enable-mars-password-login.sh` 为 `shawn` 开启密码登录，保留密钥登录，不改变其他账号的认证规则。脚本备份 `/etc/ssh/sshd_config`，检查配置和有效认证规则后 reload `ssh`，失败时还原备份。

```powershell
scp .\deploy\enable-mars-password-login.sh Mars:/tmp/wfh-enable-password-login.sh
ssh -t Mars "sudo bash /tmp/wfh-enable-password-login.sh"
```

登录密码是服务器上 `shawn` 账号已有的密码。脚本不会创建、重置或输出密码。
