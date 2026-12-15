# Linux 守护进程（wfh_linux.py）

`linux/wfh_linux.py` 把 Linux 机器的 SSH（也可以是其他 TCP 服务）通过同一个 FRP 中转发布出去，让 Windows 上的 WFH 在服务列表里看到它（例如 `buildbox-ssh`），双击就能打开已经连上的 SSH 终端。

- 只用 Python 3 标准库（3.8 及以上），不需要 pip。
- 以 systemd **用户服务**运行，不需要 root。开机常驻依赖当前用户开启 linger（`loginctl show-user $USER -p Linger`；未开启时执行 `sudo loginctl enable-linger $USER`）。
- frpc 版本须与 frps 一致，默认 0.71.0（与 `deploy/frp-version.txt` 相同）。安装时从 GitHub 官方 Release 下载，并用官方 `frp_sha256_checksums.txt` 校验 SHA256。

## 安装

把脚本复制到 Linux 机器后执行：

```bash
python3 wfh_linux.py install --server YOUR_FRP_SERVER      # 交互输入 FRP Token（不显示）
```

Token 也可以从标准输入读取，避免出现在命令行或进程列表里：

```bash
printf '%s\n' "$TOKEN" | python3 wfh_linux.py install --server YOUR_FRP_SERVER --token-stdin
```

常用选项：`--ssh-user`（WFH 双击连接时的登录用户，默认当前用户）、`--port-range 6000-6010`、`--server-port`、`--frp-version`、`--frpc /path/to/frpc`（使用已有的 frpc，不下载）、`--no-start`。

安装会写入：

| 路径 | 内容 |
|---|---|
| `~/.config/wfh/wfh.json` | 配置，含 Token，权限 600 |
| `~/.local/share/wfh/` | 脚本副本和 frpc |
| `~/.local/state/wfh/` | 生成的 frpc.toml（600）、端口记录、状态 |
| `~/.config/systemd/user/wfh.service` | 用户服务 |

## 查看和维护

```bash
python3 ~/.local/share/wfh/wfh_linux.py status     # 配置、服务状态、登录结果、远端端口
journalctl --user -u wfh -f                        # 日志（含 frpc 输出）
python3 ~/.local/share/wfh/wfh_linux.py uninstall [--purge]
```

更换 Token：编辑 `~/.config/wfh/wfh.json` 的 `token`，或重新执行 `install --token-stdin`。守护进程检测到配置变化后会自动重启 frpc；Token 与服务器不一致时 `status` 显示 `token mismatch`。

## 行为

- 服务名为 `auto` 时使用 `<主机名>-<服务>`，例如 `buildbox-ssh`。
- 代理带 annotations：`service`、`hostname`、`platform = "linux"`、`ssh_user`。WFH 据此显示服务类型和主机，并用 `ssh_user` 登录；需要别的账号时，在 Windows 配置里写 `ssh_users.<服务名>` 覆盖。
- 远端端口在范围内选择：优先上次成功的端口；服务器回复端口已被占用或不允许时自动换下一个，全部被拒后从头重试。
- frpc 异常退出后按 5 秒起、最长 5 分钟的退避重启；连接中断由 frpc 自身重连（`loginFailExit = false`）。

## 多个服务

`services` 是列表，可以再加一项，例如发布本机 8080 的 Web 服务：

```json
{"name": "auto", "service": "HTTP", "local_port": 8080, "remote_port_range": [6000, 6010]}
```

远端端口必须在 frps 的 `allowPorts` 中并已在防火墙放行。
