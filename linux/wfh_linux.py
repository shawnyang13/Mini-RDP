#!/usr/bin/env python3
"""WFH for Linux: publish this machine's SSH (and other TCP services) through the FRP relay so that
WFH on Windows lists it and connects with a double-click.

Standard library only. Runs as a systemd *user* service, so no root is needed:

    python3 wfh_linux.py install --server RELAY_IP          # asks for the FRP token
    python3 wfh_linux.py status
    python3 wfh_linux.py uninstall [--purge]

`run` is what the service executes; it keeps frpc running, moves to the next free remote port when the
relay reports a conflict, and restarts frpc when the configuration changes (for example a new token).
"""
import argparse
import getpass
import hashlib
import io
import json
import os
import platform
import queue
import re
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

FRP_VERSION = "0.71.0"
SERVICE_NAME = "wfh.service"
HOME = Path.home()
CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config") / "wfh"
DATA_DIR = Path(os.environ.get("XDG_DATA_HOME") or HOME / ".local" / "share") / "wfh"
STATE_DIR = Path(os.environ.get("XDG_STATE_HOME") or HOME / ".local" / "state") / "wfh"
CONFIG_PATH = CONFIG_DIR / "wfh.json"
UNIT_PATH = Path(os.environ.get("XDG_CONFIG_HOME") or HOME / ".config") / "systemd" / "user" / SERVICE_NAME

NAME_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}")
USER_PATTERN = re.compile(r"[a-z_][a-z0-9_.-]{0,31}")
SERVICES = {"SSH", "RDP", "TCP", "HTTP", "VNC"}
START_ERROR = re.compile(r"\[(?P<name>[^\]]+)\] start error: (?P<reason>.+)$")
PORT_CONFLICTS = ("port already used", "port not allowed", "port unavailable", "address already in use")
ARCHES = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64",
          "armv7l": "arm", "armv6l": "arm", "i686": "386", "i386": "386", "riscv64": "riscv64"}


def log(message):
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}", flush=True)


def hostname():
    return socket.gethostname().split(".")[0]


def toml_string(value):
    # JSON string escapes (\", \\, \n, \uXXXX) are valid TOML basic-string escapes.
    return json.dumps(str(value), ensure_ascii=True)


def atomic_write(path, text, mode=0o600):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.chmod(temp, mode)
        os.replace(temp, str(path))
    except BaseException:
        if os.path.exists(temp):
            os.remove(temp)
        raise


# ---------------------------------------------------------------- configuration

def default_service(user):
    return {"name": "auto", "service": "SSH", "local_ip": "127.0.0.1", "local_port": 22,
            "remote_port_range": [6000, 6010], "ssh_user": user}


def proxy_name(service, host):
    name = str(service.get("name") or "auto")
    if name == "auto":
        name = f"{host}-{service['service'].lower()}"
    name = re.sub(r"[^A-Za-z0-9_.-]+", "-", name).strip("-.") or "linux-service"
    return name[:63]


def validate(config, host=None):
    """Normalized configuration; raises ValueError with a message for the user."""
    host = host or hostname()
    if not isinstance(config, dict):
        raise ValueError("配置必须是 JSON 对象")
    server = str(config.get("server_addr") or "").strip()
    if not server or server.startswith("YOUR_"):
        raise ValueError("server_addr 未设置（中转服务器 IP 或域名）")
    try:
        port = int(config.get("server_port", 7000))
    except (TypeError, ValueError):
        port = 0
    if not 1 <= port <= 65535:
        raise ValueError("server_port 必须在 1–65535")
    token = str(config.get("token") or "")
    if not token or token.startswith("YOUR_") or any(ch in token for ch in "\r\n"):
        raise ValueError("token 未设置或格式无效")
    services, names = [], set()
    for index, raw in enumerate(config.get("services") or []):
        if not isinstance(raw, dict):
            raise ValueError(f"services[{index}] 必须是对象")
        if raw.get("enabled") is False:
            continue
        service = str(raw.get("service") or "TCP").upper()
        if service not in SERVICES:
            raise ValueError(f"services[{index}].service 只能是 {', '.join(sorted(SERVICES))}")
        item = {"service": service, "name": str(raw.get("name") or "auto"),
                "local_ip": str(raw.get("local_ip") or "127.0.0.1")}
        if item["name"] != "auto" and not NAME_PATTERN.fullmatch(item["name"]):
            raise ValueError(f"services[{index}].name 只能包含字母、数字、. _ -")
        item["proxy"] = proxy_name(item, host)
        if item["proxy"].casefold() in names:
            raise ValueError(f"服务名重复：{item['proxy']}")
        names.add(item["proxy"].casefold())
        try:
            item["local_port"] = int(raw.get("local_port"))
            if "remote_port" in raw and raw["remote_port"] not in (None, ""):
                start = end = int(raw["remote_port"])
            else:
                start, end = [int(value) for value in raw.get("remote_port_range") or []]
        except (TypeError, ValueError):
            raise ValueError(f"services[{index}] 的端口无效") from None
        if not (1 <= item["local_port"] <= 65535 and 1 <= start <= end <= 65535):
            raise ValueError(f"services[{index}] 的端口超出范围")
        item["remote_port_range"] = [start, end]
        user = str(raw.get("ssh_user") or "").strip()
        if user and not USER_PATTERN.fullmatch(user):
            raise ValueError(f"services[{index}].ssh_user 无效")
        item["ssh_user"] = user
        services.append(item)
    if not services:
        raise ValueError("没有启用的服务")
    frpc = str(config.get("frpc_path") or DATA_DIR / "frpc")
    return {"server_addr": server, "server_port": port, "token": token, "frpc_path": frpc,
            "hostname": str(config.get("hostname") or host), "services": services}


def load_config(path=CONFIG_PATH):
    with open(path, encoding="utf-8") as stream:
        return json.load(stream)


def frpc_config(config, ports):
    lines = [f"serverAddr = {toml_string(config['server_addr'])}",
             f"serverPort = {config['server_port']}",
             "loginFailExit = false",
             "",
             'auth.method = "token"',
             f"auth.token = {toml_string(config['token'])}",
             "",
             'log.to = "console"',
             'log.level = "info"',
             "log.disablePrintColor = true"]
    for item in config["services"]:
        if item["proxy"] not in ports:
            continue
        lines += ["", "[[proxies]]",
                  f"name = {toml_string(item['proxy'])}",
                  'type = "tcp"',
                  f"localIP = {toml_string(item['local_ip'])}",
                  f"localPort = {item['local_port']}",
                  f"remotePort = {ports[item['proxy']]}",
                  "",
                  "[proxies.annotations]",
                  f"service = {toml_string(item['service'])}",
                  f"hostname = {toml_string(config['hostname'])}",
                  'platform = "linux"']
        if item["ssh_user"]:
            lines.append(f"ssh_user = {toml_string(item['ssh_user'])}")
    return "\n".join(lines) + "\n"


class PortAllocator:
    """Remote ports without asking the relay: keep the last working port, move on when it is refused."""

    def __init__(self, saved=None):
        self.saved = dict(saved or {})
        self.blocked = {}

    def choose(self, services):
        ports = {}
        for item in services:
            start, end = item["remote_port_range"]
            candidates = list(range(start, end + 1))
            preferred = self.saved.get(item["proxy"])
            if preferred in candidates:
                candidates.remove(preferred)
                candidates.insert(0, preferred)
            blocked = self.blocked.setdefault(item["proxy"], set())
            free = [port for port in candidates if port not in blocked and port not in ports.values()]
            if not free:
                blocked.clear()  # every port refused once: start over, the relay may have freed some
                free = [port for port in candidates if port not in ports.values()]
            if free:
                ports[item["proxy"]] = free[0]
        return ports

    def refuse(self, proxy, port):
        self.blocked.setdefault(proxy, set()).add(port)
        if self.saved.get(proxy) == port:
            del self.saved[proxy]

    def confirm(self, proxy, port):
        self.saved[proxy] = port


def classify(line):
    """('login', None) / ('token', None) / ('started', name) / ('conflict', name) / ('error', name) / None."""
    if "login to server success" in line:
        return "login", None
    if "token in login doesn't match" in line or "authorization failed" in line:
        return "token", None
    match = START_ERROR.search(line)
    if match:
        reason = match.group("reason").lower()
        kind = "conflict" if any(text in reason for text in PORT_CONFLICTS) else "error"
        return kind, match.group("name")
    match = re.search(r"\[(?P<name>[^\]]+)\] start proxy success", line)
    if match:
        return "started", match.group("name")
    return None


# ---------------------------------------------------------------- daemon

class Daemon:
    def __init__(self, config_path=CONFIG_PATH, state_dir=STATE_DIR):
        self.config_path = Path(config_path)
        self.state_dir = Path(state_dir)
        self.stopping = threading.Event()
        self.process = None
        self.status = {}
        state = self.read_json(self.state_dir / "state.json") or {}
        self.allocator = PortAllocator(state.get("ports"))

    @staticmethod
    def read_json(path):
        try:
            with open(path, encoding="utf-8") as stream:
                return json.load(stream)
        except (OSError, ValueError):
            return None

    def save_state(self):
        atomic_write(self.state_dir / "state.json", json.dumps({"ports": self.allocator.saved}, indent=2) + "\n")
        atomic_write(self.state_dir / "status.json", json.dumps(self.status, indent=2, ensure_ascii=False) + "\n", 0o644)

    def config_stamp(self):
        try:
            stat = self.config_path.stat()
            return stat.st_mtime_ns, stat.st_size
        except OSError:
            return None

    def stop(self, *_):
        self.stopping.set()

    def run(self):
        signal.signal(signal.SIGTERM, self.stop)
        signal.signal(signal.SIGINT, self.stop)
        delay = 5
        while not self.stopping.is_set():
            stamp = self.config_stamp()
            try:
                config = validate(load_config(self.config_path))
            except (OSError, ValueError) as exc:
                log(f"配置无效：{exc}；60 秒后重试（{self.config_path}）")
                self.stopping.wait(60)
                continue
            started = time.monotonic()
            reason = self.run_frpc(config, stamp)
            if reason in ("config", "conflict"):
                delay = 5
                continue
            if time.monotonic() - started > 120:
                delay = 5  # it ran fine for a while: this is a fresh failure, not a crash loop
            if not self.stopping.is_set():
                log(f"frpc 已退出（{reason}），{delay} 秒后重启。")
                self.stopping.wait(delay)
                delay = min(delay * 2, 300)
        log("WFH Linux 守护进程已停止。")

    def run_frpc(self, config, stamp):
        ports = self.allocator.choose(config["services"])
        if not ports:
            log("所有服务都没有可用的远端端口。")
            return "no ports"
        runtime = self.state_dir / "frpc.toml"
        atomic_write(runtime, frpc_config(config, ports))
        self.status = {"pid": os.getpid(), "started": time.time(), "server": config["server_addr"],
                       "login": "connecting", "last_error": "",
                       "proxies": {name: {"remote_port": port, "status": "starting"} for name, port in ports.items()}}
        self.save_state()
        log("启动 frpc：" + ", ".join(f"{name} → {config['server_addr']}:{port}" for name, port in ports.items()))
        try:
            self.process = subprocess.Popen([config["frpc_path"], "-c", str(runtime)], stdout=subprocess.PIPE,
                                            stderr=subprocess.STDOUT, text=True, errors="replace", bufsize=1)
        except OSError as exc:
            self.status.update(login="error", last_error=f"无法启动 frpc：{exc}")
            self.save_state()
            log(self.status["last_error"])
            return "spawn failed"
        lines = queue.Queue()
        threading.Thread(target=self.pump, args=(self.process, lines), daemon=True).start()
        result = None
        try:
            while result is None:
                if self.stopping.is_set():
                    result = "stopped"
                    break
                try:
                    line = lines.get(timeout=1)
                except queue.Empty:
                    line = ""
                if line is None:
                    result = f"exit {self.process.wait()}"
                    break
                if line:
                    print(line, flush=True)
                    result = self.handle(line, ports)
                if result is None and self.config_stamp() != stamp:
                    log("配置已更改，重新启动 frpc。")
                    result = "config"
        finally:
            self.terminate()
        return result

    @staticmethod
    def pump(process, lines):
        for line in process.stdout:
            lines.put(line.rstrip("\n"))
        lines.put(None)

    def handle(self, line, ports):
        event = classify(line)
        if event is None:
            return None
        kind, name = event
        if kind == "login":
            self.status.update(login="ok", last_error="")
        elif kind == "token":
            if self.status.get("login") != "token mismatch":
                log("Token 与服务器不一致：更新 ~/.config/wfh/wfh.json 中的 token 后会自动重连。")
            self.status.update(login="token mismatch", last_error="token mismatch")
        elif name in ports:
            if kind == "started":
                self.status["proxies"][name]["status"] = "online"
                self.allocator.confirm(name, ports[name])
            elif kind == "conflict":
                self.allocator.refuse(name, ports[name])
                self.status["proxies"][name]["status"] = "port refused"
                self.save_state()
                log(f"{name}: 远端端口 {ports[name]} 不可用，换下一个端口。")
                return "conflict"
            else:
                self.status["proxies"][name]["status"] = "error"
                self.status["last_error"] = line
        self.save_state()
        return None

    def terminate(self):
        process, self.process = self.process, None
        if process is None or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


# ---------------------------------------------------------------- install / status

def frp_archive(version, machine=None):
    arch = ARCHES.get((machine or platform.machine()).lower())
    if not arch:
        raise SystemExit(f"不支持的架构：{machine or platform.machine()}；可用 --frpc 指定已有的 frpc")
    return f"frp_{version}_linux_{arch}"


def download(url, timeout=60):
    request = urllib.request.Request(url, headers={"User-Agent": "wfh-linux"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def expected_sha256(checksums, filename):
    for line in checksums.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[-1].lstrip("*") == filename and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            return parts[0].lower()
    return None


def frpc_version(path):
    try:
        result = subprocess.run([str(path), "--version"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    match = re.search(r"\d+\.\d+\.\d+", result.stdout)
    return match.group(0) if match else ""


def install_frpc(version, target):
    target = Path(target)
    if frpc_version(target) == version:
        print(f"frpc v{version} 已安装：{target}")
        return
    base = f"https://github.com/fatedier/frp/releases/download/v{version}"
    name = frp_archive(version)
    print(f"下载 {name}.tar.gz …")
    archive = download(f"{base}/{name}.tar.gz", timeout=300)
    expected = expected_sha256(download(f"{base}/frp_sha256_checksums.txt").decode("utf-8", "replace"), f"{name}.tar.gz")
    actual = hashlib.sha256(archive).hexdigest()
    if not expected or expected != actual:
        raise SystemExit("frpc 下载校验失败（SHA256 不匹配或缺少校验文件），未安装。")
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        member = tar.getmember(f"{name}/frpc")
        data = tar.extractfile(member).read()
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".new")
    temp.write_bytes(data)
    os.chmod(temp, 0o755)
    os.replace(temp, target)
    print(f"已安装 frpc v{version}（SHA256 已校验）：{target}")


def unit_text(python, script):
    return f"""[Unit]
Description=WFH: publish this machine's services through the FRP relay
After=network-online.target
Wants=network-online.target

[Service]
ExecStart={python} {script} run
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
"""


def systemctl(*args, check=True):
    result = subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True)
    if check and result.returncode:
        raise SystemExit(f"systemctl --user {' '.join(args)} 失败：{(result.stderr or result.stdout).strip()}")
    return result


def read_token(args):
    if args.token_stdin:
        token = sys.stdin.readline().strip()
    elif sys.stdin.isatty():
        token = getpass.getpass("FRP Token（输入不显示）：").strip()
    else:
        token = ""
    return token


def command_install(args):
    existing = {}
    if CONFIG_PATH.exists():
        existing = load_config()
    user = args.ssh_user or getpass.getuser()
    config = dict(existing)
    if args.server:
        config["server_addr"] = args.server
    if args.server_port:
        config["server_port"] = args.server_port
    config.setdefault("server_port", 7000)
    if args.token_stdin or not config.get("token"):
        token = read_token(args)
        if token:
            config["token"] = token
    if args.frpc:
        config["frpc_path"] = str(Path(args.frpc).expanduser().resolve())
    if not config.get("services"):
        config["services"] = [default_service(user)]
    if args.ssh_user or args.port_range:
        for service in config["services"]:
            if str(service.get("service", "")).upper() == "SSH":
                if args.ssh_user:
                    service["ssh_user"] = args.ssh_user
                if args.port_range:
                    start, _, end = args.port_range.partition("-")
                    service["remote_port_range"] = [int(start), int(end or start)]
    normalized = validate(config)
    atomic_write(CONFIG_PATH, json.dumps(config, indent=2, ensure_ascii=False) + "\n")
    print(f"配置已保存：{CONFIG_PATH}（权限 600）")
    if not args.frpc:
        install_frpc(args.frp_version, normalized["frpc_path"])
    script = DATA_DIR / "wfh_linux.py"
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if Path(__file__).resolve() != script.resolve():
        shutil.copyfile(__file__, script)
    os.chmod(script, 0o755)
    atomic_write(UNIT_PATH, unit_text(sys.executable, script), 0o644)
    if args.no_start:
        print(f"已写入 systemd 用户服务：{UNIT_PATH}（未启动）")
        return
    systemctl("daemon-reload")
    systemctl("enable", SERVICE_NAME)
    systemctl("restart", SERVICE_NAME)
    print(f"已启用并启动 {SERVICE_NAME}。查看日志：journalctl --user -u wfh -f")
    linger = subprocess.run(["loginctl", "show-user", getpass.getuser(), "-p", "Linger"], capture_output=True, text=True)
    if "Linger=yes" not in linger.stdout:
        print("提示：当前用户未开启 linger，退出登录后服务会停止。开机常驻请执行：sudo loginctl enable-linger " + getpass.getuser())


def command_status(_args):
    try:
        config = validate(load_config())
        print(f"中转：{config['server_addr']}:{config['server_port']}    主机名：{config['hostname']}")
        for item in config["services"]:
            print(f"  {item['proxy']}: {item['service']} 本机 {item['local_ip']}:{item['local_port']}"
                  f"  远端范围 {item['remote_port_range'][0]}-{item['remote_port_range'][1]}"
                  + (f"  登录用户 {item['ssh_user']}" if item["ssh_user"] else ""))
    except (OSError, ValueError) as exc:
        print(f"配置：{exc}")
    print("服务：" + (systemctl("is-active", SERVICE_NAME, check=False).stdout.strip() or "unknown"))
    status = Daemon.read_json(STATE_DIR / "status.json")
    if status:
        print(f"登录：{status.get('login')}" + (f"    最近错误：{status['last_error']}" if status.get("last_error") else ""))
        for name, item in (status.get("proxies") or {}).items():
            print(f"  {name}: 远端端口 {item.get('remote_port')}  {item.get('status')}")


def command_uninstall(args):
    systemctl("disable", "--now", SERVICE_NAME, check=False)
    if UNIT_PATH.exists():
        UNIT_PATH.unlink()
    systemctl("daemon-reload", check=False)
    print(f"已停止并移除 {SERVICE_NAME}。")
    if args.purge:
        for path in (CONFIG_DIR, DATA_DIR, STATE_DIR):
            shutil.rmtree(path, ignore_errors=True)
        print("已删除配置、frpc 和状态文件。")


def main(argv=None):
    parser = argparse.ArgumentParser(description="WFH for Linux: publish SSH through the FRP relay")
    commands = parser.add_subparsers(dest="command", required=True)
    install = commands.add_parser("install", help="写入配置、安装 frpc 并启用 systemd 用户服务")
    install.add_argument("--server", help="中转服务器 IP 或域名")
    install.add_argument("--server-port", type=int, help="frps 端口（默认 7000）")
    install.add_argument("--token-stdin", action="store_true", help="从标准输入读取 FRP Token（不在命令行出现）")
    install.add_argument("--ssh-user", help="WFH 双击连接时使用的登录用户（默认当前用户）")
    install.add_argument("--port-range", help="SSH 远端端口范围，例如 6000-6010")
    install.add_argument("--frp-version", default=FRP_VERSION, help=f"frpc 版本，需与 frps 一致（默认 {FRP_VERSION}）")
    install.add_argument("--frpc", help="使用已有的 frpc，不下载")
    install.add_argument("--no-start", action="store_true", help="只写入文件，不启动服务")
    commands.add_parser("run", help="前台运行（由 systemd 调用）")
    commands.add_parser("status", help="查看配置和连接状态")
    uninstall = commands.add_parser("uninstall", help="停止并移除服务")
    uninstall.add_argument("--purge", action="store_true", help="同时删除配置、frpc 和状态")
    args = parser.parse_args(argv)
    if args.command == "run":
        Daemon().run()
    elif args.command == "install":
        command_install(args)
    elif args.command == "status":
        command_status(args)
    else:
        command_uninstall(args)


if __name__ == "__main__":
    main()
