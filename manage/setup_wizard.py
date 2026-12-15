"""First-run configuration and read-only connection diagnostics."""
import copy
import os
import secrets
import socket
import threading
import webbrowser
from pathlib import Path
from tkinter import BooleanVar, Canvas, StringVar, Toplevel, Text, filedialog, messagebox, ttk
from windows_rdp import prepare_rdp
from legacy_frpc import retire_legacy_frpc
from ssh_password import password_login


def missing(value):
    return not str(value or "").strip() or str(value).strip().startswith("YOUR_")


def resolve(root, value):
    path = Path(os.path.expandvars(str(value or ""))).expanduser()
    return path if path.is_absolute() else Path(root) / path


def port_range(value, label):
    try:
        start, end = [int(part.strip()) for part in str(value).split("-")]
        if not 1 <= start <= end <= 65535:
            raise ValueError()
    except (TypeError, ValueError):
        raise ValueError(f"{label}请填写起止端口，例如 63380-63390，范围为 1–65535。") from None
    return [start, end]


def range_text(value):
    return "-".join(map(str, value)) if isinstance(value, (list, tuple)) else ""


def winfsp_installed():
    if os.name != "nt":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WinFsp", 0,
                            winreg.KEY_READ | winreg.KEY_WOW64_32KEY):
            return True
    except OSError:
        return False


def setup_issues(config, root):
    local, remote = config.get("local_client", {}), config.get("remote_server", {})
    problems = []
    for value, label in ((local.get("server_addr"), "FRP 服务器地址"),
                         (local.get("token"), "服务器现有的 FRP Token"),
                         (remote.get("ssh_host"), "SSH 服务器地址"),
                         (remote.get("ssh_user"), "SSH 登录账号")):
        if missing(value):
            problems.append(f"请填写{label}。")
    for value, label in ((local.get("server_port", 7000), "FRP 端口"),
                         (remote.get("ssh_port", 22), "SSH 端口")):
        try:
            if isinstance(value, bool) or not 1 <= int(value) <= 65535:
                raise ValueError()
        except (TypeError, ValueError):
            problems.append(f"{label}必须是 1–65535 的整数。")
    files = config.get("files", {})
    tunnel = local.get("enabled", True)
    file_service = files.get("auto_start", False) and bool(files.get("shares") or files.get("mounts"))
    if (tunnel or file_service) and not resolve(root, local.get("frpc_path")).is_file():
        problems.append("缺少 frpc.exe：到官方发布页下载 Windows 压缩包，解压后在“本机服务”选择 frpc.exe。")
    if file_service and not resolve(root, files.get("rclone_path")).is_file():
        problems.append("文件共享缺少 rclone.exe：下载解压后选择程序路径，或暂不启用文件共享。")
    if file_service:
        if files.get("mounts") and not winfsp_installed():
            problems.append("挂载网络盘缺少 WinFsp：请在“本机服务”下载并安装，或暂不启用文件共享。")
        for share in files.get("shares", []):
            folder = Path(str(share.get("path", "")))
            if not folder.is_absolute() or not Path(folder.anchor).exists():
                problems.append("共享目录必须使用本机存在的磁盘；可选择用户目录下的 WFH-Share。")
    return problems


def form_config(original, values):
    """Preserve advanced configuration; only replace fields exposed by the wizard."""
    config = copy.deepcopy(original)
    local, remote = config.setdefault("local_client", {}), config.setdefault("remote_server", {})
    local.update(server_addr=values["server"].strip(), token=values["token"].strip(),
                 frpc_path=values["frpc"].strip(), enabled=values["tunnel"])
    remote.update(ssh_host=values["ssh_host"].strip() or local["server_addr"],
                  public_ip=values["public_ip"].strip() or local["server_addr"],
                  ssh_user=values["ssh_user"].strip(), ssh_key=values["ssh_key"].strip())
    if local.get("auto_allocate_remote_port", False):
        local["remote_port_range"] = port_range(values["rdp_range"], "RDP 公网端口范围")
    for target, key, field, label in ((local, "server_port", "server_port", "FRP 端口"),
                                      (remote, "ssh_port", "ssh_port", "SSH 端口")):
        try:
            value = int(values[field])
            if not 1 <= value <= 65535:
                raise ValueError()
        except (TypeError, ValueError):
            raise ValueError(f"{label}必须是 1–65535 的整数。") from None
        target[key] = value
    proxies = config.setdefault("extra_proxies", [])
    if values["ssh_proxy"] and not any(str(p.get("service", "")).upper() == "SSH" or
                                       "ssh" in str(p.get("name", "")).lower() for p in proxies):
        proxies.append({"name": "auto", "service": "SSH", "type": "tcp", "local_ip": "127.0.0.1",
                        "local_port": 22, "auto_allocate_remote_port": True, "remote_port": None})
    for proxy in proxies:
        service = str(proxy.get("service", "")).upper()
        if service == "SSH" or (not service and "ssh" in str(proxy.get("name", "")).lower()):
            proxy["enabled"] = values["ssh_proxy"] and values["tunnel"]
            if proxy["enabled"] and proxy.get("auto_allocate_remote_port", False):
                proxy["remote_port_range"] = port_range(values["ssh_range"], "SSH 公网端口范围")
    files = config.setdefault("files", {})
    files.update(auto_start=values["files"], rclone_path=values["rclone"].strip())
    if values["files"] and not files.get("shares") and not files.get("mounts"):
        occupied = {p.get("local_port") for p in proxies} | {local.get("local_port")}
        files["shares"] = [{"name": "wfh-share", "create_directory": True,
                            "port": next(p for p in range(18780, 19000) if p not in occupied),
                            "credentials": "derived", "read_only": False}]
    if files.get("shares"):
        files["shares"][0]["path"] = values["share_path"].strip()
    return config


def connection_checks(config, root, remote_factory, run_command, emit, enable_rdp=False):
    """Remote checks are read-only; committing setup may enable local Windows RDP."""
    issues = setup_issues(config, root)
    for issue in issues:
        emit("待完成：" + issue)
    if issues:
        return False
    local = config["local_client"]
    success = True
    if local.get("enabled", True):
        success = prepare_rdp(run_command, int(local.get("local_port", 3389)), emit, enable=enable_rdp)
        if not success:
            return False
    if local.get("enabled", True) or config.get("files", {}).get("auto_start", False):
        code, output, error = run_command([str(resolve(root, local["frpc_path"])), "--version"], timeout=5)
        emit("frpc：" + (output if code == 0 else "无法执行，请确认选择了兼容本机的 frpc.exe。"))
        success = success and code == 0
    try:
        with socket.create_connection((local["server_addr"], int(local.get("server_port", 7000))), timeout=5):
            pass
        emit("FRP 端口：可达。Token 将在实际隧道连接时验证，此检查不代表认证成功。")
    except OSError:
        emit("FRP 端口：无法连接。检查地址、FRP 端口、服务器 frps 服务和防火墙。")
        success = False
    remote = remote_factory(config)
    code, _, _ = remote.ssh("true", timeout=10)
    if code:
        emit("SSH：登录失败或已取消。检查地址、账号、端口及密钥；无密钥时使用密码弹窗。")
        success = False
    else:
        emit("SSH：登录成功。此结果不代表账号具有 sudo 管理权限。")
        ranges = []
        if local.get("enabled", True) and local.get("auto_allocate_remote_port"):
            ranges.append(local.get("remote_port_range"))
        for proxy in config.get("extra_proxies", []):
            if local.get("enabled", True) and proxy.get("enabled", True) and proxy.get("auto_allocate_remote_port"):
                ranges.append(proxy.get("remote_port_range"))
        for bounds in ranges:
            try:
                start, end = map(int, bounds)
                used = remote.used_ports(start, end)
                if not any(port not in used for port in range(start, end + 1)):
                    raise ValueError()
                emit(f"公网端口 {start}–{end}：检测到空闲端口；还需包含在服务器 allowPorts 中。")
            except (TypeError, ValueError, RuntimeError):
                emit("公网端口：查询失败、范围错误或已用满。请在配置编辑器核对 remote_port_range。")
                success = False
    if local.get("enabled", True):
        try:
            with socket.create_connection(("127.0.0.1", int(local.get("local_port", 3389))), timeout=1):
                pass
            emit("本机 RDP 端口：正在监听。")
        except OSError:
            emit("本机 RDP 端口无法连接，请检查远程桌面监听器后重试；本次设置尚未完成。")
            success = False
    if any(p.get("enabled", True) and (str(p.get("service", "")).upper() == "SSH" or "ssh" in str(p.get("name", "")).lower())
           for p in config.get("extra_proxies", [])):
        emit("提醒：SSH 转发不会安装 SSH 服务；本机需已有 Windows OpenSSH Server 或 WSL SSH。")
    if config.get("files", {}).get("mounts") and config["files"].get("auto_start"):
        emit("提醒：挂载网络盘还需要 WinFsp，可从“本机服务”页面打开下载入口。")
    if success and enable_rdp:
        success = retire_legacy_frpc(config, run_command, emit)
    return success


class SetupWizard:
    def __init__(self, app, root_path, config_path, save, remote_factory, run_command, validate):
        self.app, self.root_path, self.save = app, root_path, save
        self.base_config = copy.deepcopy(app.config)
        self.remote_factory, self.run_command, self.validate = remote_factory, run_command, validate
        self.busy = False
        self.token_dialog = None
        parent = getattr(app, "settings_window", None)
        self.window = Toplevel(parent or app.root)
        if parent is not None:
            self.window.transient(parent)
        self.window.title("WFH — 连接设置")
        self.window.geometry("780x650")
        self.window.minsize(700, 580)
        self.window.protocol("WM_DELETE_WINDOW", self.close)
        body = ttk.Frame(self.window, padding=16)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text="先完成设置，再连接服务器和本机服务", font=("Segoe UI", 15, "bold")).pack(anchor="w")
        ttk.Label(body, text="需要：已部署 FRP 的服务器地址、现有 Token、SSH 账号，以及本机 frpc.exe。",
                  wraplength=710).pack(anchor="w", pady=(6, 3))
        ttk.Label(body, text=f"保存位置：{config_path}", wraplength=710).pack(anchor="w", pady=(0, 10))
        self.tabs = ttk.Notebook(body)
        self.tabs.pack(fill="both", expand=True)
        pages = []
        for index, title in enumerate(("1  服务器与 SSH", "2  本机服务", "3  检查结果", "高级配置")):
            container = ttk.Frame(self.tabs)
            self.tabs.add(container, text=title)
            if index != 2:
                canvas = Canvas(container, highlightthickness=0)
                scrollbar = ttk.Scrollbar(container, orient="vertical", command=canvas.yview)
                canvas.configure(yscrollcommand=scrollbar.set)
                scrollbar.pack(side="right", fill="y")
                canvas.pack(side="left", fill="both", expand=True)
                page = ttk.Frame(canvas, padding=12)
                item = canvas.create_window(0, 0, window=page, anchor="nw")
                page.bind("<Configure>", lambda event, c=canvas: c.configure(scrollregion=c.bbox("all")))
                canvas.bind("<Configure>", lambda event, c=canvas, i=item: c.itemconfigure(i, width=event.width))
            else:
                page = ttk.Frame(container, padding=12)
                page.pack(fill="both", expand=True)
            pages.append(page)
            page.columnconfigure(1, weight=1)
        local, remote = app.config.get("local_client", {}), app.config.get("remote_server", {})
        files = app.config.get("files", {})
        self.values = {}
        fields = [("server", "FRP 地址 *", local.get("server_addr", "")),
                  ("server_port", "FRP 端口 *", local.get("server_port", 7000)),
                  ("token", "FRP Token *", local.get("token", "")),
                  ("ssh_host", "SSH 地址（留空同上）", remote.get("ssh_host", "")),
                  ("ssh_user", "SSH 账号 *", remote.get("ssh_user", "")),
                  ("ssh_port", "SSH 端口 *", remote.get("ssh_port", 22)),
                  ("ssh_key", "SSH 私钥（可不填）", remote.get("ssh_key", "")),
                  ("public_ip", "公网连接地址（留空同上）", remote.get("public_ip", ""))]
        for index, (key, label, value) in enumerate(fields):
            self.field(pages[0], index, key, label, "" if missing(value) else str(value), secret=key == "token", browse=key == "ssh_key")
        ttk.Label(pages[0], text="Token：向服务器管理员获取现有 auth.token；它不是 SSH 密码。\n"
                  "SSH：用于查询空闲端口和服务器状态。无可用密钥时，检查连接会弹窗输入账号密码。\n"
                  "请确认 SSH 账号；默认 root 可能不允许登录。新电脑请填写真实 IP 或域名。",
                  wraplength=680, justify="left").grid(row=8, column=0, columnspan=3, sticky="w", pady=12)
        ssh_actions = ttk.Frame(pages[0])
        ssh_actions.grid(row=9, column=0, columnspan=3, sticky="w")
        self.ssh_button = ttk.Button(ssh_actions, text="SSH 登录测试", command=lambda: self.check(ssh_only=True))
        self.ssh_button.pack(side="left", padx=(0, 8))
        self.forget_button = ttk.Button(ssh_actions, text="忘记此账号的 SSH 密码", command=self.forget_password)
        self.forget_button.pack(side="left")
        self.values["tunnel"] = BooleanVar(value=local.get("enabled", True))
        self.values["ssh_proxy"] = BooleanVar(value=any(
            p.get("enabled", True) and (str(p.get("service", "")).upper() == "SSH" or "ssh" in str(p.get("name", "")).lower())
            for p in app.config.get("extra_proxies", [])))
        self.values["files"] = BooleanVar(value=files.get("auto_start", False))
        ttk.Checkbutton(pages[1], text="启用本机 RDP 隧道", variable=self.values["tunnel"]).grid(row=0, column=0, columnspan=2, sticky="w")
        self.rdp_button = ttk.Button(pages[1], text="一键启用远程桌面", command=lambda: self.check(rdp_only=True))
        self.rdp_button.grid(row=0, column=2)
        ttk.Checkbutton(pages[1], text="同时转发本机 SSH（需自行启用 SSH 服务；WSL 不是必需项）", variable=self.values["ssh_proxy"]).grid(row=1, column=0, columnspan=3, sticky="w", pady=6)
        self.field(pages[1], 2, "frpc", "frpc.exe *", local.get("frpc_path", ""), browse=True)
        ttk.Button(pages[1], text="下载 frpc（官方）", command=lambda: webbrowser.open("https://github.com/fatedier/frp/releases")).grid(row=3, column=2, pady=3)
        ttk.Label(pages[1], text="下载与服务器版本一致的 Windows 包，解压后选择 frpc.exe。", wraplength=490).grid(row=3, column=0, columnspan=2, sticky="w")
        self.field(pages[1], 4, "rdp_range", "RDP 公网端口范围", range_text(local.get("remote_port_range", [63380, 63390])))
        ssh_proxy = next((p for p in app.config.get("extra_proxies", []) if str(p.get("service", "")).upper() == "SSH" or "ssh" in str(p.get("name", "")).lower()), {})
        self.field(pages[1], 5, "ssh_range", "SSH 公网端口范围", range_text(ssh_proxy.get("remote_port_range", [6000, 6010])))
        ttk.Label(pages[1], text="范围须由服务器管理员提供，并已在 frps allowPorts 和防火墙中放行。", wraplength=680).grid(row=6, column=0, columnspan=3, sticky="w", pady=3)
        ttk.Checkbutton(pages[1], text="启用文件共享（可稍后在 Files 配置）", variable=self.values["files"]).grid(row=7, column=0, columnspan=3, sticky="w", pady=6)
        self.field(pages[1], 8, "rclone", "rclone.exe", files.get("rclone_path", r".\tools\rclone.exe"), browse=True)
        shares = files.get("shares", [])
        folder = str(Path.home() / "WFH-Share") if not shares else shares[0].get("path", "")
        self.field(pages[1], 9, "share_path", "共享目录", folder, folder=True)
        links = ttk.Frame(pages[1])
        links.grid(row=10, column=0, columnspan=3, sticky="w", pady=10)
        ttk.Button(links, text="下载 rclone", command=lambda: webbrowser.open("https://rclone.org/downloads/")).pack(side="left", padx=(0, 8))
        ttk.Button(links, text="下载 WinFsp（挂载需要）", command=lambda: webbrowser.open("https://winfsp.dev/rel/")).pack(side="left")
        ttk.Button(links, text="Windows 远程桌面设置", command=self.rdp_settings).pack(side="left", padx=8)
        ttk.Label(pages[1], text="启用 RDP 时，“检查并保存连接”会自动设置 Windows 远程桌面、防火墙和服务，按需弹出管理员授权。设置仅需一次；必要时重启服务会断开已有 RDP 会话。",
                  wraplength=640, justify="left").grid(row=11, column=0, columnspan=3, sticky="w", pady=6)
        self.output = Text(pages[2], wrap="word", height=14, state="disabled")
        self.output.pack(fill="both", expand=True)
        ttk.Label(pages[3], text=f"配置文件：{config_path}", wraplength=650, justify="left").pack(anchor="w", pady=(0, 12))
        ttk.Label(pages[3], text="基础连接信息请在前两页填写。JSON 编辑用于服务名称、固定端口等高级选项，编辑器会包含表单中尚未保存的修改。\n\n保存 JSON 与保存草稿都不会启用后台；统一通过“检查并保存连接”应用。",
                  wraplength=650, justify="left").pack(anchor="w", pady=(0, 16))
        self.config_button = ttk.Button(pages[3], text="编辑高级配置（JSON）", command=lambda: self.app.open_config_editor())
        self.config_button.pack(anchor="w", pady=(0, 12))
        self.reload_button = ttk.Button(pages[3], text="从文件重新加载（丢弃未保存修改）", command=lambda: self.app.reload_config_file())
        self.reload_button.pack(anchor="w")
        ttk.Separator(pages[3]).pack(fill="x", pady=20)
        ttk.Label(pages[3], text="服务器 Token 管理（仅服务器管理员使用）", font=("Segoe UI", 10, "bold")).pack(anchor="w")
        ttk.Label(pages[3], text="其他电脑只需在第一页填入管理员给的 Token。更换 Token 会生成新值，在服务器上改配置并重启 frps，"
                  "再让本机改用新 Token；其他电脑随后各自填入新 Token。",
                  wraplength=650, justify="left").pack(anchor="w", pady=10)
        self.generate_button = ttk.Button(pages[3], text="更换 Token…", command=self.rotate_token)
        self.generate_button.pack(anchor="w")
        navigation = ttk.Frame(body)
        navigation.pack(fill="x", pady=(12, 0))
        ttk.Button(navigation, text="上一步", command=lambda: self.move(-1)).pack(side="left")
        ttk.Button(navigation, text="下一步", command=lambda: self.move(1)).pack(side="left", padx=8)
        self.check_button = ttk.Button(navigation, text="检查连接", command=self.check)
        self.check_button.pack(side="left")
        self.save_button = ttk.Button(navigation, text="保存草稿", command=self.draft)
        self.save_button.pack(side="right")
        self.connect_button = ttk.Button(navigation, text="检查并保存连接", command=lambda: self.check(connect=True))
        self.connect_button.pack(side="right", padx=8)
        ttk.Label(body, text="以后从 Settings → 连接设置进入。首次设置完成前不会自动启动后台。", wraplength=710).pack(anchor="w", pady=(8, 0))
        try:
            issues = setup_issues(self.candidate(), root_path)
        except ValueError as exc:
            issues = [str(exc)]
        for issue in issues:
            self.append("待完成：" + issue)
        if parent is not None:
            self.window.grab_set()

    def field(self, parent, row, key, label, value, secret=False, browse=False, folder=False):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=5, padx=(0, 8))
        self.values[key] = StringVar(value=value)
        ttk.Entry(parent, textvariable=self.values[key], show="*" if secret else "").grid(row=row, column=1, sticky="ew", pady=5)
        if browse or folder:
            def choose():
                path = filedialog.askdirectory(parent=self.window) if folder else filedialog.askopenfilename(parent=self.window)
                if path:
                    self.values[key].set(path)
            ttk.Button(parent, text="选择…", command=choose).grid(row=row, column=2, padx=(8, 0))

    def move(self, direction):
        self.tabs.select(max(0, min(self.tabs.index("end") - 1, self.tabs.index(self.tabs.select()) + direction)))

    def append(self, line):
        if self.window.winfo_exists():
            self.output.configure(state="normal")
            self.output.insert("end", line + "\n\n")
            self.output.see("end")
            self.output.configure(state="disabled")

    def candidate(self):
        return form_config(self.base_config, {key: var.get() for key, var in self.values.items()})

    @staticmethod
    def validate_form_config(config):
        if not isinstance(config, dict) or any(not isinstance(config.get(key), dict)
                                              for key in ("local_client", "remote_server")):
            raise ValueError("配置必须包含 local_client 和 remote_server 对象。")
        if not isinstance(config.get("files", {}), dict):
            raise ValueError("files 必须是对象。")
        for items in (config.get("extra_proxies", []), config.get("files", {}).get("shares", []),
                      config.get("files", {}).get("mounts", [])):
            if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
                raise ValueError("代理、分享和挂载配置必须是对象列表。")

    def load_form(self, config):
        self.validate_form_config(config)
        self.base_config = copy.deepcopy(config)
        local, remote, files = config["local_client"], config["remote_server"], config.get("files", {})
        proxies = [p for p in config.get("extra_proxies", []) if str(p.get("service", "")).upper() == "SSH"
                   or "ssh" in str(p.get("name", "")).lower()]
        values = dict(server=local.get("server_addr", ""), server_port=local.get("server_port", 7000),
                      token=local.get("token", ""), frpc=local.get("frpc_path", ""), tunnel=local.get("enabled", True),
                      rdp_range=range_text(local.get("remote_port_range", [63380, 63390])),
                      ssh_host=remote.get("ssh_host", ""), ssh_user=remote.get("ssh_user", ""),
                      ssh_key=remote.get("ssh_key", ""), ssh_port=remote.get("ssh_port", 22),
                      public_ip=remote.get("public_ip", ""), ssh_proxy=any(p.get("enabled", True) for p in proxies),
                      ssh_range=range_text(proxies[0].get("remote_port_range", [6000, 6010]) if proxies else [6000, 6010]),
                      files=files.get("auto_start", False), rclone=files.get("rclone_path", r".\tools\rclone.exe"),
                      share_path=files["shares"][0].get("path", "") if files.get("shares") else str(Path.home() / "WFH-Share"))
        for key, value in values.items():
            self.values[key].set(value if isinstance(value, bool) else ("" if missing(value) else str(value)))

    def forget_password(self):
        if self.busy:
            return
        try:
            remote = self.candidate()["remote_server"]
            if missing(remote.get("ssh_host")) or missing(remote.get("ssh_user")):
                raise ValueError("请先填写 SSH 地址和账号。")
            password_login.forget(remote)
            self.append(f"已忘记 {remote['ssh_user']}@{remote['ssh_host']} 的 SSH 密码。")
            self.tabs.select(2)
        except (ValueError, OSError) as exc:
            messagebox.showerror("SSH 密码", str(exc), parent=self.window)

    def action_buttons(self):
        return (self.check_button, self.save_button, self.connect_button, self.rdp_button,
                self.ssh_button, self.forget_button, self.config_button, self.reload_button,
                self.generate_button)

    def rotate_token(self):
        if self.busy:
            return
        remote = self.candidate()["remote_server"]
        if missing(remote.get("ssh_host")) or missing(remote.get("ssh_user")):
            messagebox.showerror("更换 Token", "请先在第一页填写 SSH 地址和账号。", parent=self.window)
            return
        self.token_dialog = TokenRotation(self, remote)

    def use_new_token(self, token):
        """The relay already runs the new token: save it at once (the old one can no longer log in),
        then run the read-only checks for feedback."""
        try:
            self.app.apply_new_token(token)
        except (ValueError, OSError, RuntimeError) as exc:
            messagebox.showerror("更换 Token", f"未能保存新 Token：{exc}", parent=self.window)
            return
        self.values["token"].set(token)
        self.base_config.setdefault("local_client", {})["token"] = token
        self.check()
        self.append("新 Token 已保存，后台正在重连。其他电脑请在各自的连接设置第一页填入新 Token。")

    def draft(self):
        if self.busy:
            return
        try:
            config = self.candidate()
            config["setup_pending"] = True
            self.save(config)
            self.app.apply_setup_config(config, connect=False)
            self.tabs.select(2)
            self.append("草稿已保存，本次修改尚未应用到后台。完成后点击“检查并保存连接”。")
        except (ValueError, OSError) as exc:
            messagebox.showerror("无法保存", str(exc), parent=self.window)

    def check(self, connect=False, rdp_only=False, ssh_only=False):
        if self.busy:
            return
        try:
            config = self.candidate()
            if ssh_only and any(missing(config["remote_server"].get(key)) for key in ("ssh_host", "ssh_user")):
                raise ValueError("请先填写 SSH 地址和账号。")
            if not rdp_only and not ssh_only and not setup_issues(config, self.root_path):
                self.validate(config)
        except ValueError as exc:
            messagebox.showerror("请检查设置", str(exc), parent=self.window)
            return
        self.tabs.select(2)
        self.output.configure(state="normal")
        self.output.delete("1.0", "end")
        self.output.configure(state="disabled")
        self.busy = True
        for button in self.action_buttons():
            button.configure(state="disabled")
        self.append("正在检查，请稍候；首次 SSH 登录可能需要输入密码或确认服务器指纹。")

        def worker():
            def emit(text):
                self.app.post_ui(lambda: self.append(text))
            try:
                if ssh_only:
                    password_login.reset()
                    code, _, _ = self.remote_factory(config).ssh("true", timeout=10)
                    ok = code == 0
                    emit("SSH 登录成功。" if ok else "SSH 登录失败或已取消；请检查地址、账号和登录方式。")
                elif rdp_only:
                    ok = prepare_rdp(self.run_command, int(config.get("local_client", {}).get("local_port", 3389)), emit, enable=True)
                else:
                    ok = connection_checks(config, self.root_path, self.remote_factory, self.run_command, emit, enable_rdp=connect)
            except Exception:
                ok = False
                emit("检查未能完成，请检查配置和网络后重试。")
            def finish():
                self.busy = False
                for button in self.action_buttons():
                    button.configure(state="normal")
                if ssh_only:
                    self.append("此次仅测试表单中的 SSH 登录信息；未保存配置或启用后台。")
                elif rdp_only:
                    self.append("本机远程桌面已就绪；填写服务器信息后可继续检查并保存连接。" if ok else "本机远程桌面尚未就绪，请按上方提示处理。")
                elif ok and connect:
                    try:
                        if self.candidate() != config:
                            self.append("检查期间设置已修改，请重新检查后保存。")
                            return
                        config["setup_pending"] = False
                        self.save(config)
                        self.app.apply_setup_config(config, connect=True)
                        self.close()
                    except (ValueError, OSError) as exc:
                        self.append(f"保存失败：{exc}")
                else:
                    self.append("基础检查通过；可点击“检查并保存连接”启用。" if ok else "尚未就绪，请按上方提示修改；也可以保存草稿稍后继续。")
            self.app.post_ui(finish)
        threading.Thread(target=worker, daemon=True).start()

    def rdp_settings(self):
        try:
            os.startfile("ms-settings:remotedesktop")
        except (OSError, AttributeError):
            messagebox.showinfo("远程桌面", "请打开 Windows 设置 → 系统 → 远程桌面。", parent=self.window)

    def close(self):
        if self.busy:
            return
        if self.token_dialog is not None:
            self.token_dialog.close()
        if getattr(self.app, "config_editor_window", None) is not None:
            self.app.close_config_editor()
        self.window.grab_release()
        self.window.destroy()
        # Release Tk variables on the UI thread, before later worker-thread collection.
        self.values.clear()
        self.app.setup_window = None
        parent = getattr(self.app, "settings_window", None)
        if parent is not None and parent.winfo_exists():
            parent.grab_set()
            parent.lift()


class TokenRotation:
    """Generate a new FRP token, apply it on the relay in a terminal (sudo answered by the user), then here."""

    def __init__(self, wizard, remote):
        self.wizard = wizard
        self.remote = remote
        self.token = StringVar(value=secrets.token_urlsafe(32))
        self.status = StringVar(value="")
        self.window = window = Toplevel(wizard.window)
        window.title("更换 FRP Token")
        window.transient(wizard.window)
        window.resizable(False, False)
        window.protocol("WM_DELETE_WINDOW", self.close)
        body = ttk.Frame(window, padding=16)
        body.pack(fill="both", expand=True)
        target = f"{remote.get('ssh_user')}@{remote.get('ssh_host')}"
        ttk.Label(body, text="新 Token（先复制保存，其他电脑要用）：").pack(anchor="w")
        row = ttk.Frame(body)
        row.pack(fill="x", pady=(4, 12))
        ttk.Entry(row, textvariable=self.token, state="readonly", width=50, font=("Consolas", 10)).pack(side="left", fill="x", expand=True)
        ttk.Button(row, text="复制", command=self.copy).pack(side="left", padx=(6, 0))
        self.regenerate_button = ttk.Button(row, text="重新生成", command=self.regenerate)
        self.regenerate_button.pack(side="left", padx=(6, 0))
        ttk.Label(body, text=(
            f"1. 在服务器上应用：打开终端 SSH 到 {target}，按提示输入 sudo 密码；终端会备份并修改 "
            f"{remote.get('frps_config_path') or '/etc/frp/frps.toml'}，然后重启 {remote.get('service_name') or 'frps'}。\n"
            "2. 终端显示完成后，让本机改用新 Token（自动检查并保存连接，后台随之重连）。\n\n"
            "注意：frps 重启后，还在用旧 Token 的电脑都会断开，直到在那台电脑的“连接设置”第一页填入新 Token "
            "并检查并保存连接。若你正通过远程桌面使用某台电脑，请先确保能在本地操作它。"),
            wraplength=540, justify="left").pack(anchor="w")
        actions = ttk.Frame(body)
        actions.pack(fill="x", pady=(14, 0))
        self.server_button = ttk.Button(actions, text="1. 在服务器上应用…", command=self.apply_on_server)
        self.server_button.pack(side="left")
        self.local_button = ttk.Button(actions, text="2. 服务器已更新，本机改用新 Token", command=self.use_locally)
        self.local_button.pack(side="left", padx=8)
        ttk.Button(actions, text="取消", command=self.close).pack(side="right")
        ttk.Label(body, textvariable=self.status, wraplength=540, justify="left").pack(anchor="w", pady=(10, 0))
        self.previous_grab = window.grab_current()
        window.grab_set()

    def copy(self):
        self.window.clipboard_clear()
        self.window.clipboard_append(self.token.get())
        self.status.set("新 Token 已复制到剪贴板。")

    def regenerate(self):
        self.token.set(secrets.token_urlsafe(32))
        self.status.set("已重新生成。")

    def apply_on_server(self):
        try:
            self.wizard.app.open_token_terminal(self.remote, self.token.get())
        except (ValueError, RuntimeError, OSError) as exc:
            messagebox.showerror("更换 Token", f"无法打开服务器终端：{exc}", parent=self.window)
            return
        # The server may now hold this value: regenerating would leave the two sides different.
        self.regenerate_button.configure(state="disabled")
        self.status.set("已打开服务器终端。在终端中完成后，点击第 2 步。")

    def use_locally(self):
        if self.regenerate_button.instate(["!disabled"]):  # step 1 was not used
            if not messagebox.askyesno("更换 Token", "还没有通过第 1 步更新服务器。确定服务器已经在使用这个新 Token 吗？",
                                       parent=self.window):
                return
        token = self.token.get()
        self.close()
        self.wizard.use_new_token(token)

    def close(self):
        if self.window.winfo_exists():
            self.window.grab_release()
            self.window.destroy()
        previous = self.previous_grab
        if previous is not None and previous.winfo_exists():
            previous.grab_set()
        self.wizard.token_dialog = None
