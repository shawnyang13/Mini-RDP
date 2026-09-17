# WFH 默认服务

Client services 使用中等图标网格：蓝色电脑代表 RDP，黑色终端代表 SSH，黄色共享文件夹代表文件分享。连接时显示彩色，断开或未知状态显示灰色，并显示状态文字。文件分享的 STCP/XTCP 通道合并显示；仍有配置的离线服务显示灰色，服务端无配置的历史占位记录不显示，已从列表移除的远端服务不再保留。支持单击选择、方向键导航、双击或 Enter 打开 RDP/文件分享管理，窗口缩放时自动换行。

正常打开 WFH 管理时会补齐并保存安装默认配置，注册当前用户的登录启动任务，并启动后台 supervisor。关闭管理窗口后守护继续运行；任务注册失败时仍尝试启动当前会话的 supervisor，并在日志中显示原因。

| 服务 | 默认名称 | 本地目标 | 远端端口 |
| --- | --- | --- | --- |
| RDP | 主机名-RDP | 127.0.0.1:3389 | 63380–63390 自动分配 |
| SSH | 主机名-SSH | 127.0.0.1:22 | 6000–6010 自动分配 |
| Share FILE | 主机名-share | D:\WFH-Share | 私有 STCP/XTCP 分享 |

RDP 使用 `local_client`，SSH 使用 `extra_proxies` 中 `service: "SSH"` 的条目。`name: "auto"` 根据运行机器的主机名生成名称。`remote_port_range` 是 WFH 的配置字段：管理程序通过现有 SSH 通道查询服务器空闲端口，再让 frpc 向 frps 注册，冲突时在对应范围内重试。服务器必须放行这些端口（frps `allowPorts` 和防火墙），并配置可用的管理 SSH 登录。范围耗尽会记录错误，不会越界分配。

在 Settings → Configuration 的 JSON 编辑器中可修改名称、本地端口、远端范围或固定端口；固定端口需将 `auto_allocate_remote_port` 设为 `false`。SSH 条目的 `enabled: false` 可禁用 SSH；`local_client.enabled` 控制 RDP/SSH 隧道进程整体。

首次初始化为默认分享生成独立密码和 secret key，并保存到配置。文件守护准备启动时创建 `D:\WFH-Share`；D 盘不存在时显示错误并等待修改路径，不会改用其他磁盘。Shared folders → Edit 可修改目标、名称及凭据；开关对应 `files.auto_start`。`create_directory: true` 允许自动创建目标目录。要把另一台机器的分享挂成盘符，使用 Copy connection / Mount remote 指定对端和盘符。

RDP/SSH 和文件分享使用各自的 frpc 进程，由同一 supervisor 维护；文件分享故障不会阻止 RDP/SSH 守护。首次初始化保留已配置服务；`service_defaults_initialized: true` 记录初始化完成，此后删除的服务不会重新添加，关闭的服务也不会被默认值重新开启。

依赖仍需安装：frpc、文件分享所需 rclone，以及挂载远端盘符时所需 WinFsp。本机 RDP 和 SSH 服务必须已启用并监听配置的本地端口。
