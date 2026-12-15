import argparse
import base64
import ctypes
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import queue
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from ctypes import wintypes
import psutil
from tkinter import BOTH, END, LEFT, RIGHT, TOP, X, Y, Button, Canvas, Frame, Label, Listbox, PhotoImage, Scrollbar, StringVar, TclError, Text, Tk, Toplevel, messagebox
from tkinter import font as tkfont

from file_sharing import (FileManager, auto_mount_entry, migrate_to_derived_credentials, validate_files,
                          winfsp_installed, settings_signature as file_settings_signature)
from files_ui import FilesWindow
from service_icons import ServiceIcons
from instance_session import InstanceSession, InstanceBusy, existing_ui_command
from ssh_password import password_login, needs_password_fallback
from ssh_dialog import ask_ssh
from setup_wizard import SetupWizard, setup_issues, missing as setup_value_missing
from rdp_probe import rdp_available, ssh_banner

if os.name == "nt":
    import winreg


APP_DIR = Path(__file__).resolve().parent
FROZEN = bool(getattr(sys, "frozen", False))
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR.parent))
PROJECT_DIR = Path(sys.executable).resolve().parent if FROZEN else APP_DIR.parent
CONFIG_PATH = PROJECT_DIR / "config" / "frp-ui.config.json"
LEGACY_CONFIG_PATH = PROJECT_DIR / "frp-ui.config.json"
EXAMPLE_CONFIG_PATH = BUNDLE_DIR / "config" / "frp-ui.config.example.json"
VERSION_FILE = BUNDLE_DIR / "deploy" / "frp-version.txt"
RCLONE_VERSION_FILE = BUNDLE_DIR / "deploy" / "rclone-version.txt"
BUILD_INFO_FILE = BUNDLE_DIR / "deploy" / "wfh-build.json"
APP_VERSION = "1.0.0"
REPOSITORY_URL = "https://github.com/shawnyang13/Mini-RDP"
ICON_PATH = (BUNDLE_DIR / "assets" / "wfh-app-logo.png") if FROZEN else (PROJECT_DIR / "package" / "assets" / "wfh-app-logo.png")
CONFIG_LOCK = threading.Lock()


def normalize_version(value):
    match = re.search(r"(?<!\d)(\d+\.\d+\.\d+)(?!\d)", str(value or ""))
    return match.group(1) if match else ""


def version_tuple(value):
    version = normalize_version(value)
    return tuple(int(part) for part in version.split(".")) if version else ()


def update_summary(frps_version, frpc_version, pinned_version, latest_version):
    installed = {"frps": frps_version, "frpc": frpc_version}
    target = latest_version or pinned_version
    target_tuple = version_tuple(target)
    pinned = f"pinned v{pinned_version}" if pinned_version else "no pinned version"
    outdated = [name for name, value in installed.items() if value and target_tuple and version_tuple(value) < target_tuple]
    if outdated:
        return f"Update available for {', '.join(outdated)}: v{target}    {pinned}"
    if frps_version and frpc_version and frps_version != frpc_version:
        return f"Version mismatch: frps v{frps_version}, frpc v{frpc_version}    {pinned}"
    if latest_version:
        return f"Up to date: latest v{latest_version}    {pinned}"
    return f"Latest release unavailable    {pinned}"


BUILD_INFO = None


def app_build_info():
    """Version shown in About: packaged builds carry wfh-build.json, source runs ask git."""
    global BUILD_INFO
    if BUILD_INFO is not None:
        return BUILD_INFO
    info = {"version": APP_VERSION, "commit": "", "built": "", "source": not FROZEN}
    try:
        data = json.loads(BUILD_INFO_FILE.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict):
            info.update({key: str(data.get(key) or "") for key in ("commit", "built")})
    except (OSError, ValueError):
        if not FROZEN and shutil.which("git"):
            code, stdout, _ = run_command(["git", "-C", str(PROJECT_DIR), "rev-parse", "--short", "HEAD"], timeout=5)
            if not code and stdout.strip():
                info["commit"] = stdout.strip()
                code, stdout, _ = run_command(["git", "-C", str(PROJECT_DIR), "status", "--porcelain"], timeout=5)
                if not code and stdout.strip():
                    info["commit"] += "-dirty"
    BUILD_INFO = info
    return info


def app_version_text(info=None):
    info = info or app_build_info()
    parts = [f"v{info['version']}"]
    if info.get("commit"):
        parts.append(f"commit {info['commit']}")
    parts.append(f"构建于 {info['built']}" if info.get("built") else ("源码运行" if info.get("source") else "构建时间未知"))
    return " · ".join(parts)


def relay_summary(config):
    """Relay facts for About, without secrets (no token, no passwords)."""
    remote = config.get("remote_server", {}) if isinstance(config, dict) else {}
    local = config.get("local_client", {}) if isinstance(config, dict) else {}
    dashboard = config.get("frps_dashboard", {}) if isinstance(config, dict) else {}

    def real(value):
        text = str(value or "").strip()
        return "" if not text or text.startswith("YOUR_") else text

    address = real(local.get("server_addr")) or real(remote.get("public_ip")) or real(remote.get("ssh_host"))
    port = local.get("server_port")
    ssh_host = real(remote.get("ssh_host"))
    ssh = ""
    if ssh_host:
        ssh = f"{remote.get('ssh_user') or 'root'}@{ssh_host}"
        if str(remote.get("ssh_port") or 22).strip() != "22":
            ssh += f":{remote.get('ssh_port')}"
    panel = ""
    if dashboard.get("enabled", True) and real(dashboard.get("url")):
        panel = dashboard["url"] + ("（经 SSH 隧道访问）" if dashboard.get("access", "ssh") == "ssh" else "")
    return {
        "address": f"{address}:{port}" if address and port else (address or "未设置"),
        "ssh": ssh or "未设置",
        "service": f"{remote.get('service_name') or 'frps'}（配置 {remote.get('frps_config_path') or '/etc/frp/frps.toml'}）",
        "dashboard": panel or "未启用",
    }


def active_config_path():
    # Packaged installations always own their adjacent config directory.
    if FROZEN or CONFIG_PATH.exists():
        return CONFIG_PATH
    if LEGACY_CONFIG_PATH.exists():
        return LEGACY_CONFIG_PATH
    return CONFIG_PATH


def load_config():
    private_path = active_config_path()
    path = private_path if private_path.exists() else EXAMPLE_CONFIG_PATH
    with path.open("r", encoding="utf-8-sig") as f:
        return json.load(f)


def initialize_service_defaults(config):
    """Persist installation defaults once; never resurrect deleted/disabled services."""
    before = json.dumps(config, sort_keys=True)
    local = config.setdefault("local_client", {})
    first_setup = not config.get("setup_pending") and (
        setup_value_missing(local.get("server_addr")) or setup_value_missing(local.get("token")))
    if setup_value_missing(local.get("server_addr")) or setup_value_missing(local.get("token")):
        config["setup_pending"] = True
    for key, value in {"enabled": True, "name": "auto", "local_port": 3389,
                       "auto_allocate_remote_port": True, "remote_port_range": [63380, 63390],
                       "remote_port": None, "auto_restart": True}.items():
        local.setdefault(key, value)
    if not config.get("service_defaults_initialized"):
        proxies = config.setdefault("extra_proxies", [])
        if not any(proxy_service_label(p.get("name"), p) == "SSH" for p in proxies):
            proxies.append({"name": "auto", "service": "SSH", "type": "tcp",
                            "enabled": True, "local_ip": "127.0.0.1", "local_port": 22,
                            "auto_allocate_remote_port": True,
                            "remote_port_range": [6000, 6010], "remote_port": None})
        files = config.setdefault("files", {})
        files.setdefault("auto_start", True)
        files.setdefault("mounts", [])
        if not files.get("shares"):
            host = re.sub(r"[^a-z0-9_-]", "-", socket.gethostname().lower()).strip("-_") or "host"
            used_ports = {item.get("bind_port") for item in files["mounts"]}
            share_port = next(port for port in range(18780, 19000) if port not in used_ports)
            files["shares"] = [{"name": host[:38] + "-share", "path": str(Path.home() / "WFH-Share"),
                                "create_directory": True, "port": share_port,
                                "credentials": "derived", "read_only": False}]
        config["service_defaults_initialized"] = True
    # Share credentials come from the FRP token so every own machine can open every share.
    migrate_to_derived_credentials(config)
    if first_setup:
        config.setdefault("files", {})["auto_start"] = False
        for proxy in config.get("extra_proxies", []):
            if proxy_service_label(proxy.get("name"), proxy) == "SSH":
                proxy["enabled"] = False
    if json.dumps(config, sort_keys=True) != before:
        save_config(config)
    return config


def save_config(config):
    remote = config.get("remote_server") if isinstance(config, dict) else None
    local = config.get("local_client") if isinstance(config, dict) else None
    if not isinstance(remote, dict) or not isinstance(local, dict):
        raise ValueError("Refusing to save an incomplete FRP configuration.")
    if "ssh_host" not in remote or "server_addr" not in local or "token" not in local:
        raise ValueError("Refusing to save an incomplete FRP configuration.")
    content = json.dumps(config, indent=2) + "\n"
    config_path = active_config_path()
    atomic_write_text(config_path, content)
    if not config.get("setup_pending"):
        atomic_write_text(applied_config_path(), content)


def applied_config_path():
    """Last configuration confirmed by setup; background services keep using it while a draft is pending."""
    path = active_config_path()
    return path.with_name(path.name.removesuffix(".json") + ".applied.json")


def read_applied_config():
    try:
        with applied_config_path().open("r", encoding="utf-8-sig") as f:
            applied = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    return applied if isinstance(applied, dict) and not applied.get("setup_pending") else None


def load_background_config():
    """Configuration for daemons: a saved draft must not stop already-applied services."""
    config = load_config()
    if not config.get("setup_pending"):
        return config
    return read_applied_config() or config


def ensure_applied_snapshot():
    """Installations from before the snapshot existed: record the current confirmed config once."""
    if not active_config_path().exists() or applied_config_path().exists():
        return
    config = load_config()
    if not config.get("setup_pending"):
        try:
            atomic_write_text(applied_config_path(), json.dumps(config, indent=2) + "\n")
        except OSError:
            pass


def patch_applied_config(update):
    """Apply an explicit service action (e.g. Reconnect) to the applied snapshot during a draft."""
    applied = read_applied_config()
    if applied is None:
        return False
    update(applied)
    atomic_write_text(applied_config_path(), json.dumps(applied, indent=2) + "\n")
    return True


def replace_with_retry(source, target, attempts=10, delay=0.05):
    # Windows refuses to replace a file another process has open without FILE_SHARE_DELETE.
    for attempt in range(attempts):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(delay * (attempt + 1))


def atomic_write_text(config_path, content):
    config_path.parent.mkdir(parents=True, exist_ok=True)
    temp_name = f"{config_path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    temp_path = config_path.with_name(temp_name)
    with CONFIG_LOCK:
        try:
            temp_path.write_text(content, encoding="utf-8")
            replace_with_retry(temp_path, config_path)
        finally:
            try:
                temp_path.unlink()
            except OSError:
                pass


def toml_string(value):
    return json.dumps(str(value), ensure_ascii=False).replace("\x7f", "\\u007f")


PROXY_FAILURE_MARKERS = ("port not allowed", "port already used", "start error")


def proxy_failure_names(lower_tail, names):
    """Names of proxies whose start failed; [] when a failure has no proxy name; None when nothing failed."""
    failed_lines = [line for line in lower_tail.splitlines() if any(m in line for m in PROXY_FAILURE_MARKERS)]
    if not failed_lines:
        return None
    failed = []
    for name in names:
        bracketed = f"[{name.lower()}]"
        if any(bracketed in line for line in failed_lines) and name not in failed:
            failed.append(name)
    return failed


SSH_PROBE_TTL = 60
SSH_PROBES = {}
SSH_PROBE_LOCK = threading.Lock()


def ssh_reachable(host, port, fresh=False):
    """Cached SSH banner check, so refreshes do not knock on remote sshd every few seconds."""
    key = (str(host), str(port))
    now = time.monotonic()
    with SSH_PROBE_LOCK:
        cached = SSH_PROBES.get(key)
    if cached and not fresh and now - cached[0] < SSH_PROBE_TTL:
        return cached[1]
    reachable = bool(ssh_banner(host, port))
    with SSH_PROBE_LOCK:
        SSH_PROBES[key] = (now, reachable)
    return reachable


def proxy_is_online(clients, name, port):
    for client in clients:
        try:
            same_port = int(client.get("remote_port")) == int(port)
        except (TypeError, ValueError):
            continue
        if (client.get("name") == name and same_port
                and str(client.get("status", "")).lower() in {"online", "running", "active"}):
            return True
    return False


def run_command(args, timeout=10):
    startupinfo = None
    if os.name == "nt":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW

    try:
        completed = subprocess.run(
            args,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            startupinfo=startupinfo,
        )
    except subprocess.TimeoutExpired as exc:
        stdout = exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or "")
        stderr = exc.stderr.decode(errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        message = stderr.strip() or f"Command timed out after {timeout} seconds."
        return 124, stdout.strip(), message
    except OSError as exc:
        return 1, "", str(exc)
    stdout = completed.stdout or ""
    stderr = completed.stderr or ""
    return completed.returncode, stdout.strip(), stderr.strip()


def windows_processes_by_name(name):
    if os.name != "nt":
        return []
    records = []
    for pid, executable_name in windows_process_names():
        if executable_name.casefold() != name.casefold():
            continue
        try:
            process = psutil.Process(pid)
            records.append({"ProcessId": pid, "ExecutablePath": process.exe(),
                            "CommandLine": subprocess.list2cmdline(process.cmdline())})
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return records


def windows_process_names():
    """Enumerate names without WMI or opening unrelated, potentially protected processes."""
    class ProcessEntry(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_size_t),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", wintypes.LONG),
                    ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260)]
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    for method in (kernel.Process32FirstW, kernel.Process32NextW):
        method.argtypes = [wintypes.HANDLE, ctypes.POINTER(ProcessEntry)]
        method.restype = wintypes.BOOL
    handle = kernel.CreateToolhelp32Snapshot(2, 0)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = ProcessEntry()
        entry.dwSize = ctypes.sizeof(entry)
        found = kernel.Process32FirstW(handle, ctypes.byref(entry))
        records = []
        while found:
            records.append((entry.th32ProcessID, entry.szExeFile))
            found = kernel.Process32NextW(handle, ctypes.byref(entry))
        if ctypes.get_last_error() != 18:  # ERROR_NO_MORE_FILES
            raise ctypes.WinError(ctypes.get_last_error())
        return records
    finally:
        close_windows_handle(handle)


def active_rdp_sessions():
    if os.name != "nt":
        return []

    class WtsSessionInfo(ctypes.Structure):
        _fields_ = [
            ("session_id", ctypes.c_ulong),
            ("station_name", ctypes.c_wchar_p),
            ("state", ctypes.c_int),
        ]

    class WtsClientAddress(ctypes.Structure):
        _fields_ = [
            ("family", ctypes.c_ulong),
            ("address", ctypes.c_ubyte * 20),
        ]

    api = ctypes.WinDLL("wtsapi32", use_last_error=True)
    api.WTSEnumerateSessionsW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_ulong,
        ctypes.POINTER(ctypes.POINTER(WtsSessionInfo)),
        ctypes.POINTER(ctypes.c_ulong),
    ]
    api.WTSEnumerateSessionsW.restype = ctypes.c_int
    api.WTSQuerySessionInformationW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_ulong),
    ]
    api.WTSQuerySessionInformationW.restype = ctypes.c_int
    api.WTSFreeMemory.argtypes = [ctypes.c_void_p]

    def query_text(session_id, info_class):
        buffer = ctypes.c_void_p()
        size = ctypes.c_ulong()
        if not api.WTSQuerySessionInformationW(None, session_id, info_class, ctypes.byref(buffer), ctypes.byref(size)):
            return ""
        try:
            return ctypes.wstring_at(buffer.value) if buffer.value else ""
        finally:
            api.WTSFreeMemory(buffer)

    def query_protocol(session_id):
        buffer = ctypes.c_void_p()
        size = ctypes.c_ulong()
        if not api.WTSQuerySessionInformationW(None, session_id, 16, ctypes.byref(buffer), ctypes.byref(size)):
            return None
        try:
            return ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ushort)).contents.value
        finally:
            api.WTSFreeMemory(buffer)

    def query_address(session_id):
        buffer = ctypes.c_void_p()
        size = ctypes.c_ulong()
        if not api.WTSQuerySessionInformationW(None, session_id, 14, ctypes.byref(buffer), ctypes.byref(size)):
            return ""
        try:
            value = ctypes.cast(buffer, ctypes.POINTER(WtsClientAddress)).contents
            if value.family == socket.AF_INET:
                return socket.inet_ntop(socket.AF_INET, bytes(value.address[2:6]))
            if value.family == socket.AF_INET6:
                return socket.inet_ntop(socket.AF_INET6, bytes(value.address[:16]))
            return ""
        finally:
            api.WTSFreeMemory(buffer)

    sessions = ctypes.POINTER(WtsSessionInfo)()
    count = ctypes.c_ulong()
    if not api.WTSEnumerateSessionsW(None, 0, 1, ctypes.byref(sessions), ctypes.byref(count)):
        raise ctypes.WinError(ctypes.get_last_error())
    result = []
    try:
        for index in range(count.value):
            item = sessions[index]
            station = item.station_name or ""
            if item.state != 0:
                continue
            protocol = query_protocol(item.session_id)
            if protocol != 2 and not station.lower().startswith("rdp-tcp"):
                continue
            username = query_text(item.session_id, 5)
            domain = query_text(item.session_id, 7)
            result.append(
                {
                    "session_id": int(item.session_id),
                    "client_name": query_text(item.session_id, 10),
                    "client_address": query_address(item.session_id),
                    "username": f"{domain}\\{username}" if domain and username else username,
                }
            )
    finally:
        api.WTSFreeMemory(sessions)
    return result


def format_rdp_session_status(sessions):
    if not sessions:
        return "Not currently controlled through RDP"
    labels = []
    for session in sessions:
        client = session.get("client_name") or session.get("client_address") or "unknown client"
        address = session.get("client_address")
        if address and address not in {client, "127.0.0.1", "::1"}:
            client = f"{client} ({address})"
        username = session.get("username")
        labels.append(f"{client} -> {username}" if username else client)
    return "RDP active: " + "; ".join(labels)


def frp_daemon_processes():
    if os.name != "nt":
        return []
    if FROZEN:
        return [
            item
            for item in windows_processes_by_name(Path(sys.executable).name)
            if "--daemon" in str(item.get("CommandLine") or "").lower()
            and os.path.normcase(str(item.get("ExecutablePath") or "")) == os.path.normcase(sys.executable)
        ]
    script_path = str(Path(__file__).resolve()).lower()
    processes = windows_processes_by_name("python.exe") + windows_processes_by_name("pythonw.exe")
    return [
        item
        for item in processes
        if script_path in str(item.get("CommandLine") or "").lower()
        and "--daemon" in str(item.get("CommandLine") or "").lower()
    ]


def frp_supervisor_processes():
    if os.name != "nt":
        return []
    if FROZEN:
        return [
            item
            for item in windows_processes_by_name(Path(sys.executable).name)
            if "--supervisor" in str(item.get("CommandLine") or "").lower()
            and os.path.normcase(str(item.get("ExecutablePath") or "")) == os.path.normcase(sys.executable)
        ]
    script_path = str(Path(__file__).resolve()).lower()
    processes = windows_processes_by_name("python.exe") + windows_processes_by_name("pythonw.exe")
    return [
        item
        for item in processes
        if script_path in str(item.get("CommandLine") or "").lower()
        and "--supervisor" in str(item.get("CommandLine") or "").lower()
    ]


def frp_files_processes():
    if os.name != "nt":
        return []
    if FROZEN:
        return [
            item
            for item in windows_processes_by_name(Path(sys.executable).name)
            if "--files-daemon" in str(item.get("CommandLine") or "").lower()
            and os.path.normcase(str(item.get("ExecutablePath") or "")) == os.path.normcase(sys.executable)
        ]
    script_path = str(Path(__file__).resolve()).lower()
    processes = windows_processes_by_name("python.exe") + windows_processes_by_name("pythonw.exe")
    return [
        item
        for item in processes
        if script_path in str(item.get("CommandLine") or "").lower()
        and "--files-daemon" in str(item.get("CommandLine") or "").lower()
    ]


def process_ids(items):
    return sorted({int(item["ProcessId"]) for item in items if item.get("ProcessId")} - {os.getpid()})


CONTROL_REQUEST_TTL = 120


def control_path():
    return PROJECT_DIR / "runtime" / "wfh-control.json"


def request_background_quit():
    request = {"action": "quit", "id": secrets.token_hex(8), "requested": time.time()}
    atomic_write_text(control_path(), json.dumps(request))
    return request


def clear_background_request():
    try:
        control_path().unlink()
    except FileNotFoundError:
        pass


def background_quit_requested(started):
    """A quit request addressed to a supervisor started at `started` (never a later one)."""
    try:
        request = json.loads(control_path().read_text(encoding="utf-8"))
        requested = float(request.get("requested", 0))
    except (OSError, ValueError, TypeError, AttributeError):
        return False
    now = time.time()
    return (request.get("action") == "quit" and started <= requested <= now + 5
            and now - requested <= CONTROL_REQUEST_TTL)


def acquire_windows_mutex(name):
    if os.name != "nt":
        return None, False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    ctypes.set_last_error(0)
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    return handle, ctypes.get_last_error() == 183


def close_windows_handle(handle):
    if handle and os.name == "nt":
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle(handle)


def activate_existing_ui(pids=()):
    if os.name != "nt":
        return
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
    activated = False

    @callback_type
    def visit(window, _):
        nonlocal activated
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
        title = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(window, title, len(title))
        if pid.value in pids and title.value == "WFH":
            user32.ShowWindow(window, 9)
            user32.SetForegroundWindow(window)
            activated = True
            return False
        return True

    user32.EnumWindows(visit, 0)
    return activated


def open_existing_session(records):
    current_root = os.path.normcase(str(PROJECT_DIR.resolve()))
    foreign = next((record for record in records if record["root"] != current_root), None)
    if foreign:
        raise RuntimeError(f"另一个目录的 WFH 仍在运行：{foreign['root']}\n"
                           f"当前程序的配置位置：{active_config_path()}\n"
                           "切换前请停用旧目录的启动任务并停止其后台。不会改为打开旧目录的配置。")
    records = [record for record in records if record["root"] == current_root]
    ui_pids = [record["pid"] for record in records if record["role"] == "ui"]
    if ui_pids:
        # The owner registers before Tk creates its window.
        for _ in range(30):
            if activate_existing_ui(ui_pids):
                return
            time.sleep(0.1)
        raise RuntimeError("WFH 界面仍在启动或暂时无法显示，请稍后重试。")
    owner = next((record for record in records
                  if record["role"] in ("supervisor", "daemon", "files")), None)
    if owner is None:
        raise RuntimeError("WFH 正在执行后台操作，请稍后重试。")
    command = existing_ui_command(owner)
    # A one-file child must unpack independently of this short-lived launcher.
    environment = os.environ.copy()
    environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    subprocess.Popen(command, cwd=owner["root"], env=environment,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def daemon_log(config, text):
    path = resolve_path(config.get("local_client", {}).get("daemon_log_path", r".\runtime\frp-daemon.log"))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            stream.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")
    except OSError:
        pass


def resolve_path(value):
    path = Path(os.path.expandvars(value or ""))
    if not path.is_absolute():
        path = PROJECT_DIR / path
    return path


def require_text(mapping, key, section="local_client"):
    value = str(mapping.get(key, "")).strip()
    if not value or value.startswith("YOUR_"):
        raise ValueError(f"{section}.{key} must be configured")
    return value


def require_port(mapping, key, section="local_client"):
    if key not in mapping:
        raise ValueError(f"{section}.{key} must be configured")
    try:
        value = int(mapping[key])
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{section}.{key} must be an integer") from exc
    if value < 1 or value > 65535:
        raise ValueError(f"{section}.{key} must be between 1 and 65535")
    return value


def optional_port(mapping, key):
    value = mapping.get(key)
    if value is None or value == "":
        return None
    return require_port(mapping, key)


def require_port_range(mapping, key):
    value = mapping.get(key)
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError(f"local_client.{key} must be a two-item list")
    start = int(value[0])
    end = int(value[1])
    if start < 1 or end > 65535 or start > end:
        raise ValueError(f"local_client.{key} must be an ascending range within 1-65535")
    return start, end


def validated_local_client(config):
    local = config.get("local_client", {})
    raw_name = str(local.get("name", "auto")).strip()
    name = (f"{socket.gethostname()}-RDP" if raw_name.lower() in {"auto", "win-a-rdp", "win-b-rdp"}
            else require_text(local, "name"))
    auto_allocate = bool(local.get("auto_allocate_remote_port", False))
    remote_port = optional_port(local, "remote_port")
    remote_range = require_port_range(local, "remote_port_range") if auto_allocate else None
    if remote_port is None and not auto_allocate:
        raise ValueError("local_client.remote_port must be configured")
    return {
        "name": name,
        "server_addr": require_text(local, "server_addr"),
        "server_port": require_port(local, "server_port"),
        "token": require_text(local, "token"),
        "local_port": require_port(local, "local_port"),
        "remote_port": remote_port,
        "auto_allocate_remote_port": auto_allocate,
        "remote_port_range": remote_range,
        "frpc_path": local.get("frpc_path", r"C:\Program Files\frp\frpc.exe"),
        "config_path": local.get("config_path", r".\runtime\frpc-ui.toml"),
        "log_path": local.get("log_path", r".\runtime\frpc-ui.log"),
    }


def proxy_service_label(name, annotations=None):
    annotations = annotations if isinstance(annotations, dict) else {}
    explicit = str(annotations.get("service") or "").strip()
    if explicit:
        return explicit.upper()
    parts = {part for part in re.split(r"[^a-z0-9]+", str(name or "").lower()) if part}
    if "ssh" in parts:
        return "SSH"
    if "rdp" in parts:
        return "RDP"
    return "TCP"


def validated_extra_proxies(config):
    proxies = config.get("extra_proxies", [])
    if not isinstance(proxies, list):
        raise ValueError("extra_proxies must be a list")

    validated = []
    for index, proxy in enumerate(proxies):
        section = f"extra_proxies[{index}]"
        if not isinstance(proxy, dict):
            raise ValueError(f"{section} must be an object")
        if not proxy.get("enabled", True):
            continue
        service = proxy_service_label(proxy.get("name"), proxy)
        local = config.get("local_client", {})
        if (service == "RDP" and local.get("enabled", True)
                and str(proxy.get("local_ip", "127.0.0.1")).lower() in {"127.0.0.1", "localhost", "::1"}
                and proxy.get("local_port") == local.get("local_port", 3389)):
            # The primary client already publishes this exact local RDP endpoint.
            continue
        name = require_text(proxy, "name", section)
        if name.lower() == "auto":
            name = f"{socket.gethostname()}-{service}"
        auto = bool(proxy.get("auto_allocate_remote_port", False))
        remote_port = optional_port(proxy, "remote_port") if auto else require_port(proxy, "remote_port", section)
        remote_range = require_port_range(proxy, "remote_port_range") if auto else None
        proxy_type = str(proxy.get("type", "tcp")).strip().lower()
        if proxy_type != "tcp":
            raise ValueError(f"{section}.type must be tcp")
        validated.append(
            {
                "name": name,
                "type": proxy_type,
                "local_ip": str(proxy.get("local_ip", "127.0.0.1")).strip() or "127.0.0.1",
                "local_port": require_port(proxy, "local_port", section),
                "remote_port": remote_port,
                "auto_allocate_remote_port": auto,
                "remote_port_range": remote_range,
                "service": service,
            }
        )
    return validated


def parse_frpc_config(path):
    result = {}
    try:
        text = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    except OSError:
        return result
    patterns = {
        "name": r'(?m)^\s*name\s*=\s*("(?:\\.|[^"\\])*")',
        "server_port": r"(?m)^\s*serverPort\s*=\s*(\d+)",
        "local_port": r"(?m)^\s*localPort\s*=\s*(\d+)",
        "remote_port": r"(?m)^\s*remotePort\s*=\s*(\d+)",
    }
    for key, pattern in patterns.items():
        match = re.search(pattern, text)
        if match:
            value = match.group(1)
            try:
                result[key] = int(value) if key.endswith("_port") else json.loads(value)
            except ValueError:
                pass
    return result


def pythonw_path():
    executable = Path(sys.executable)
    if os.name == "nt" and executable.name.lower() == "python.exe":
        candidate = executable.with_name("pythonw.exe")
        if candidate.exists():
            return str(candidate)
    return str(executable)


def application_command(mode):
    if FROZEN:
        return [str(Path(sys.executable).resolve()), mode]
    return [pythonw_path(), str(Path(__file__).resolve()), mode]


def background_popen_options():
    """Spawn options for long-lived WFH helpers that must outlive the launching UI."""
    environment = os.environ.copy()
    # A one-file child must unpack its own bundle; the parent's _MEI dir disappears when it exits.
    environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    creationflags = 0
    if os.name == "nt":
        creationflags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    return {"cwd": str(PROJECT_DIR), "env": environment, "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "close_fds": True,
            "creationflags": creationflags}


def spawn_ui_after_exit():
    """Relaunch the UI once this process has left the single-instance registry."""
    command = application_command("--after-pid") + [str(os.getpid())]
    process = subprocess.Popen(command, **background_popen_options())
    threading.Thread(target=process.wait, daemon=True).start()
    return process


def wait_for_process_exit(pid, timeout=30):
    try:
        psutil.Process(int(pid)).wait(timeout=timeout)
    except (psutil.NoSuchProcess, psutil.TimeoutExpired, ValueError):
        pass


def spawn_background(mode):
    process = subprocess.Popen(application_command(mode), **background_popen_options())
    threading.Thread(target=process.wait, daemon=True).start()
    return process


def unique_rdp_services(clients):
    """One RDP entry per known machine; retain the chosen proxy's actual routing."""
    entries, hosts = [], {}
    for original in clients:
        item = dict(original)
        name = str(item.get("name", ""))
        if (item.get("service") or proxy_service_label(name, item)) != "RDP":
            entries.append(item)
            continue
        legacy = name.lower() in {"win-a-rdp", "win-b-rdp"}
        hostname = str(item.get("hostname") or "").strip()
        if not hostname and name.lower().endswith("-rdp") and not legacy:
            hostname = name[:-4]
        if setup_value_missing(hostname) or hostname.upper() == "WINDOWS-HOSTNAME":
            if not legacy:
                entries.append(item)
            continue
        item["label"] = f"{hostname}-RDP"
        key = hostname.casefold()
        if key not in hosts:
            entries.append(key)
        def rank(record):
            return (bool(record.get("rdp_verified")),
                    str(record.get("status", "")).lower() in {"online", "running", "active", "connected"},
                    record["name"].casefold() == f"{hostname}-RDP".casefold(),
                    record["name"].lower() not in {"win-a-rdp", "win-b-rdp"})
        if key not in hosts or rank(item) > rank(hosts[key]):
            hosts[key] = item
    return [hosts[entry] if isinstance(entry, str) else entry for entry in entries]


class StartupManager:
    RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
    DEFAULT_TASK_NAME = "FRP Windows frpc Daemon"
    LEGACY_NAMES = ("FRP Windows UI Daemon",)

    def __init__(self, config):
        self.config = config

    def task_name(self):
        startup = self.config.get("startup", {})
        name = startup.get("name", startup.get("task_name", self.DEFAULT_TASK_NAME))
        return self.DEFAULT_TASK_NAME if name in self.LEGACY_NAMES else name

    def task_names(self):
        return tuple(dict.fromkeys((self.task_name(), *self.LEGACY_NAMES)))

    @staticmethod
    def _powershell_quote(value):
        return "'" + str(value).replace("'", "''") + "'"

    def _powershell(self, script, timeout=15):
        return run_command(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
            timeout=timeout,
        )

    def _task_info(self, name):
        quoted_name = self._powershell_quote(name)
        script = (
            "$ErrorActionPreference = 'Stop'; "
            f"$task = Get-ScheduledTask -TaskName {quoted_name} -ErrorAction SilentlyContinue | Select-Object -First 1; "
            "if ($null -eq $task) { exit 3 }; "
            "[pscustomobject]@{ "
            "state = [string]$task.State; "
            "enabled = [bool]$task.Settings.Enabled; "
            "restart_count = [int]$task.Settings.RestartCount; "
            "restart_interval = [string]$task.Settings.RestartInterval; "
            "execute = [string](@($task.Actions)[0].Execute); "
            "arguments = [string](@($task.Actions)[0].Arguments) "
            "} | ConvertTo-Json -Compress"
        )
        code, stdout, stderr = self._powershell(script, timeout=10)
        if code == 3:
            return None
        if code != 0:
            raise RuntimeError(stderr or stdout or f"Unable to query scheduled task {name}.")
        try:
            return json.loads(stdout)
        except (TypeError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Invalid scheduled task status for {name}.") from exc

    def _registry_entry(self):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, self.RUN_KEY) as key:
                for name in self.task_names():
                    try:
                        winreg.QueryValueEx(key, name)
                        return name
                    except FileNotFoundError:
                        continue
        except FileNotFoundError:
            pass
        return ""

    def details(self):
        if not self.is_supported():
            return {"status": "unsupported", "restart": "unsupported", "entry": self.task_name()}

        query_failed = False
        for name in self.task_names():
            try:
                info = self._task_info(name)
            except RuntimeError:
                query_failed = True
                continue
            if info is None:
                continue
            enabled = bool(info.get("enabled", str(info.get("state", "")).lower() != "disabled"))
            restart_enabled = int(info.get("restart_count") or 0) > 0 and bool(info.get("restart_interval"))
            status = "enabled" if enabled else "disabled"
            if name != self.task_name():
                status += " (legacy task)"
            return {
                "status": status,
                "restart": "enabled" if restart_enabled else "disabled",
                "entry": name,
            }

        registry_name = self._registry_entry()
        if registry_name:
            return {
                "status": "enabled (legacy Run entry)",
                "restart": "disabled",
                "entry": registry_name,
            }
        if query_failed:
            return {"status": "error", "restart": "unknown", "entry": self.task_name()}
        return {"status": "disabled", "restart": "disabled", "entry": self.task_name()}

    def is_supported(self):
        return os.name == "nt"

    def status(self):
        return self.details()["status"]

    def _delete_registry_entries(self):
        errors = []
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                self.RUN_KEY,
                0,
                winreg.KEY_SET_VALUE,
            ) as key:
                for name in self.task_names():
                    try:
                        winreg.DeleteValue(key, name)
                    except FileNotFoundError:
                        pass
                    except OSError as exc:
                        errors.append(f"{name}: {exc}")
        except FileNotFoundError:
            pass
        except OSError as exc:
            errors.append(str(exc))
        return errors

    def start_task(self):
        if not self.is_supported():
            return 1, "", "frpc daemon startup is only supported on Windows."
        name = self._powershell_quote(self.task_name())
        script = "$ErrorActionPreference = 'Stop'; " f"Start-ScheduledTask -TaskName {name}"
        return self._powershell(script, timeout=15)

    def stop_task(self):
        """Stop the running task instance; a manual stop is not a failure, so no automatic restart."""
        if not self.is_supported():
            return 0, "", ""
        name = self._powershell_quote(self.task_name())
        script = ("$ErrorActionPreference = 'Stop'; "
                  f"if (Get-ScheduledTask -TaskName {name} -ErrorAction SilentlyContinue) "
                  f"{{ Stop-ScheduledTask -TaskName {name} }}")
        return self._powershell(script, timeout=20)

    def task_matches_current_program(self, task_info):
        command = application_command("--supervisor")
        return (bool(task_info)
                and os.path.normcase(str(task_info.get("execute") or "")) == os.path.normcase(command[0])
                and str(task_info.get("arguments") or "") == subprocess.list2cmdline(command[1:]))

    def enable(self):
        if not self.is_supported():
            return 1, "", "frpc daemon startup is only supported on Windows."

        name = self._powershell_quote(self.task_name())
        command = application_command("--supervisor")
        executable = self._powershell_quote(command[0])
        arguments = self._powershell_quote(subprocess.list2cmdline(command[1:]))
        working_directory = self._powershell_quote(str(PROJECT_DIR))
        legacy_names = ", ".join(self._powershell_quote(item) for item in self.LEGACY_NAMES if item != self.task_name())
        remove_legacy = ""
        if legacy_names:
            remove_legacy = (
                f"@({legacy_names}) | ForEach-Object {{ "
                "Disable-ScheduledTask -TaskName $_ -ErrorAction SilentlyContinue | Out-Null }; "
            )
        script = (
            "$ErrorActionPreference = 'Stop'; "
            f"$existing = Get-ScheduledTask -TaskName {name} -ErrorAction SilentlyContinue; "
            "$actionChanged = $false; "
            "if ($null -ne $existing) { "
            f"$actionChanged = ($existing.Actions.Execute -ne {executable}) -or "
            f"($existing.Actions.Arguments -ne {arguments}) -or "
            f"($existing.Actions.WorkingDirectory -ne {working_directory}); "
            f"if ($actionChanged -and $existing.State -eq 'Running') {{ Stop-ScheduledTask -TaskName {name} }}; "
            "}; "
            "$user = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name; "
            f"$action = New-ScheduledTaskAction -Execute {executable} -Argument {arguments} "
            f"-WorkingDirectory {working_directory}; "
            "$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user; "
            "$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited; "
            "$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries "
            "-StartWhenAvailable -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) "
            "-ExecutionTimeLimit (New-TimeSpan -Seconds 0) -MultipleInstances IgnoreNew; "
            f"Register-ScheduledTask -TaskName {name} -Action $action -Trigger $trigger -Principal $principal "
            "-Settings $settings -Description 'Restores configured RDP, SSH and private file services.' -Force | Out-Null; "
            f"if ($actionChanged) {{ Start-ScheduledTask -TaskName {name} }}; "
            + remove_legacy
        )
        code, stdout, stderr = self._powershell(script, timeout=30)
        if code:
            return code, stdout, stderr or "Unable to register the frpc daemon scheduled task."

        warnings = []
        if not frp_supervisor_processes():
            code, stdout, stderr = self.start_task()
            if code:
                warnings.append(stderr or stdout or "The task was registered but its supervisor could not be started now.")

        registry_errors = self._delete_registry_entries()
        warnings.extend(registry_errors)
        message = "frpc daemon enabled at sign-in with automatic restart after failure."
        if warnings:
            message += " Warning: " + "; ".join(warnings)
        return 0, message, ""

    def disable(self):
        if not self.is_supported():
            return 1, "", "frpc daemon startup is only supported on Windows."
        names = ", ".join(self._powershell_quote(item) for item in self.task_names())
        script = (
            "$ErrorActionPreference = 'Stop'; "
            f"@({names}) | ForEach-Object {{ "
            "$task = Get-ScheduledTask -TaskName $_ -ErrorAction SilentlyContinue; "
            "if ($null -ne $task) { Disable-ScheduledTask -TaskName $_ | Out-Null } "
            "}"
        )
        code, stdout, stderr = self._powershell(script, timeout=20)
        if code:
            return code, stdout, stderr or "Unable to remove the frpc daemon scheduled task."
        registry_errors = self._delete_registry_entries()
        if registry_errors:
            return 1, "", "Unable to remove legacy startup entries: " + "; ".join(registry_errors)
        return 0, "frpc daemon sign-in startup disabled. The currently running daemon was not stopped.", ""


class RemoteServer:
    def __init__(self, config):
        self.config = config

    def ssh_base_args(self):
        remote = self.config.get("remote_server", {})
        args = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5"]
        port = remote.get("ssh_port")
        if port:
            args += ["-p", str(port)]
        key = remote.get("ssh_key")
        if key:
            args += ["-i", key]
        target = f"{remote.get('ssh_user', 'root')}@{remote.get('ssh_host')}"
        args.append(target)
        return args

    def ssh(self, command, timeout=10):
        if shutil.which("ssh") is None:
            return password_login.run(self.config.get("remote_server", {}), command, timeout)
        code, stdout, stderr = run_command(self.ssh_base_args() + [command], timeout=timeout)
        if needs_password_fallback(code, stderr):
            return password_login.run(self.config.get("remote_server", {}), command, timeout)
        return code, stdout, stderr

    def service_command(self, action):
        remote = self.config.get("remote_server", {})
        service = remote.get("service_name", "frps")
        prefix = "sudo -n " if remote.get("use_sudo") else ""
        return f"{prefix}systemctl {action} {service}"

    def status(self):
        remote = self.config.get("remote_server", {})
        command = (
            "printf 'user='; whoami; "
            "printf 'host='; hostname; "
            f"printf 'service='; systemctl is-active {remote.get('service_name', 'frps')} || true"
        )
        code, stdout, stderr = self.ssh(command)
        result = {
            "ssh_user": remote.get("ssh_user", ""),
            "hostname": "",
            "public_ip": remote.get("public_ip") or remote.get("ssh_host", ""),
            "service": "unknown",
            "error": stderr if code else "",
        }
        for line in stdout.splitlines():
            if line.startswith("user="):
                result["ssh_user"] = line.split("=", 1)[1]
            elif line.startswith("host="):
                result["hostname"] = line.split("=", 1)[1]
            elif line.startswith("service="):
                result["service"] = line.split("=", 1)[1]
        return result

    def start_service(self):
        return self.ssh(self.service_command("start"), timeout=15)

    def restart_service(self):
        return self.ssh(self.service_command("restart"), timeout=15)

    def stop_service(self):
        return self.ssh(self.service_command("stop"), timeout=15)

    def frps_version(self):
        command = "if command -v frps >/dev/null 2>&1; then frps --version; else /usr/local/bin/frps --version; fi"
        code, stdout, stderr = self.ssh(command)
        return normalize_version(stdout), stderr if code else ""

    def frps_config_path(self):
        return self.config.get("remote_server", {}).get("frps_config_path", "/etc/frp/frps.toml")

    def used_ports(self, start, end):
        command = (
            f"for p in $(seq {int(start)} {int(end)}); do "
            "if ss -ltn \"sport = :$p\" | grep -q LISTEN; then echo $p; fi; "
            "done"
        )
        code, stdout, stderr = self.ssh(command, timeout=15)
        if code:
            raise RuntimeError(stderr or "failed to query remote used ports")
        ports = set()
        for line in stdout.splitlines():
            line = line.strip()
            if line:
                ports.add(int(line))
        return ports

    def allocate_port(self, start, end):
        used = self.used_ports(start, end)
        for port in range(start, end + 1):
            if port not in used:
                return port, used
        raise RuntimeError(f"no free remote port in {start}-{end}; used={sorted(used)}")

    def can_control_service(self):
        remote = self.config.get("remote_server", {})
        service = remote.get("service_name", "frps")
        prefix = "sudo -n " if remote.get("use_sudo") else ""
        command = f"{prefix}systemctl status {service} >/dev/null"
        code, _, stderr = self.ssh(command)
        return code == 0, stderr


class FrpcDaemon:
    def __init__(self, config, log, persist_allocations=True, run_monitor=True):
        self.config = config
        self.log = log
        self.persist_allocations = persist_allocations
        self.run_monitor = run_monitor
        self.enabled = bool(config.get("local_client", {}).get("enabled", True)) if run_monitor else False
        self.process = None
        self.lock = threading.Lock()
        self.control_lock = threading.Lock()
        self.allocate_on_next_launch = False
        self.blocked_ports = set()
        self.extra_blocked_ports = {}
        self.extra_allocations = {}
        self.settings_snapshot = self.service_settings(config)
        self.thread = None
        if run_monitor:
            self.thread = threading.Thread(target=self._loop, daemon=True)
            self.thread.start()

    def config_path(self):
        local = self.config.get("local_client", {})
        return resolve_path(local.get("config_path", r".\runtime\frpc-ui.toml"))

    def process_snapshot(self):
        return windows_processes_by_name("frpc.exe")

    @staticmethod
    def service_settings(config):
        return json.dumps({"local_client": config.get("local_client", {}),
                           "extra_proxies": config.get("extra_proxies", [])}, sort_keys=True)

    def reload_service_settings(self):
        fresh = load_background_config()
        if fresh.get("setup_pending"):
            return
        snapshot = self.service_settings(fresh)
        if snapshot == self.settings_snapshot:
            return
        desired = fresh.get("local_client", {}).get("enabled", True)
        if desired:
            validated_local_client(fresh)
            validated_extra_proxies(fresh)
        self.stop_process(self.process)
        self.process = None
        for pid in self.managed_pids():
            error = self.terminate_pid(pid, allow_elevation=False)
            if error:
                raise RuntimeError(error)
        self.config = fresh
        self.enabled = bool(desired)
        self.settings_snapshot = snapshot
        self.blocked_ports.clear()
        self.extra_blocked_ports.clear()
        self.extra_allocations.clear()
        self.allocate_on_next_launch = False
        self.log("Saved RDP/SSH configuration changed; restarting the managed tunnel.")

    def managed_processes(self, processes=None):
        if os.name != "nt":
            return []
        if processes is None:
            processes = self.process_snapshot()
        config_path = os.path.normcase(str(self.config_path().resolve()))
        executable = resolve_path(self.config.get("local_client", {}).get("frpc_path", r"C:\Program Files\frp\frpc.exe"))
        matches = []
        for item in processes:
            command_line = str(item.get("CommandLine") or "")
            match = re.search(r'(?:^|\s)(?:-c|--config)(?:\s+|=)(?:"([^"]+)"|(\S+))', command_line)
            image_path = item.get("ExecutablePath")
            if (match and image_path
                    and os.path.normcase(str(Path(image_path).resolve())) == os.path.normcase(str(executable.resolve()))
                    and os.path.normcase(str(resolve_path(match.group(1) or match.group(2)).resolve())) == config_path):
                matches.append(item)
        return matches

    def managed_pids(self, processes=None):
        return [int(item["ProcessId"]) for item in self.managed_processes(processes) if item.get("ProcessId")]

    def all_frpc_pids(self, processes=None):
        if processes is None:
            processes = self.process_snapshot()
        return [int(item["ProcessId"]) for item in processes if item.get("ProcessId")]

    def active_config_paths(self, processes=None):
        if processes is None:
            processes = self.process_snapshot()
        return [self.config_path()] if self.managed_processes(processes) else []

    def active_profile(self, processes=None):
        profiles = []
        managed_path = str(self.config_path()).lower()
        for path in self.active_config_paths(processes):
            parsed = parse_frpc_config(path)
            if parsed:
                parsed["config_path"] = str(path)
                parsed["managed"] = str(path).lower() == managed_path
                profiles.append(parsed)
        if not profiles:
            try:
                local = validated_local_client(self.config)
                return {"name": local["name"], "remote_port": local["remote_port"], "managed": False}
            except ValueError:
                return {"name": self.config.get("local_client", {}).get("name", "local"), "remote_port": None, "managed": False}
        managed = [profile for profile in profiles if profile.get("managed")]
        return (managed or profiles)[0]

    def local_identity(self):
        names = set(self.config.get("local_client", {}).get("aliases", []))
        preferred = ""
        default_config = Path(r"C:\Program Files\frp\frpc.toml")
        for path in (default_config, self.config_path()):
            profile = parse_frpc_config(path)
            name = profile.get("name")
            if name:
                names.add(name)
                if not preferred:
                    preferred = name
        try:
            configured_name = validated_local_client(self.config)["name"]
            names.add(configured_name)
            preferred = preferred or configured_name
        except ValueError:
            pass
        return names, preferred or socket.gethostname().lower()

    def allocate_remote_port(self):
        local = validated_local_client(self.config)
        if not local["auto_allocate_remote_port"]:
            return local["remote_port"]
        start, end = local["remote_port_range"]
        used = RemoteServer(self.config).used_ports(start, end)
        port = None
        for candidate in range(start, end + 1):
            if candidate not in used and candidate not in self.blocked_ports:
                port = candidate
                break
        if port is None and self.blocked_ports:
            self.log("All free remote ports failed previously; retrying the pool.")
            self.blocked_ports.clear()
            port = next((candidate for candidate in range(start, end + 1) if candidate not in used), None)
        if port is None:
            raise RuntimeError(f"no free remote port in {start}-{end}; used={sorted(used)} blocked={sorted(self.blocked_ports)}")
        self.config.setdefault("local_client", {})["remote_port"] = port
        if self.persist_allocations:
            self.save_allocation(port)
        self.log(f"Allocated remote port {port}; used ports: {', '.join(map(str, sorted(used))) or 'none'}.")
        return port

    def is_remote_port_active(self, port):
        try:
            return proxy_is_online(ClientInventory(self.config).clients(),
                                   validated_local_client(self.config)["name"], port)
        except (RuntimeError, ValueError, OSError):
            return False

    def state_path(self):
        return self.config_path().with_suffix(".state.json")

    def read_allocation_state(self):
        """Saved allocations, only when they belong to the current client and server."""
        try:
            local = validated_local_client(self.config)
            state = json.loads(self.state_path().read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return {}
        if not isinstance(state, dict) or any(state.get(key) != local[key] for key in ("name", "server_addr", "server_port")):
            return {}
        return state

    def write_allocation_state(self, remote_port=None, extra_ports=None):
        local = validated_local_client(self.config)
        state = self.read_allocation_state()
        state.update({"name": local["name"], "server_addr": local["server_addr"],
                      "server_port": local["server_port"]})
        if remote_port is not None:
            state["remote_port"] = remote_port
        if extra_ports is not None:
            state["extra_ports"] = dict(extra_ports)
        atomic_write_text(self.state_path(), json.dumps(state))

    def save_allocation(self, port):
        self.write_allocation_state(remote_port=port)

    def restore_allocation(self):
        local = validated_local_client(self.config)
        state = self.read_allocation_state()
        extra = state.get("extra_ports")
        if isinstance(extra, dict):
            for name, port in extra.items():
                try:
                    self.extra_allocations.setdefault(str(name), int(port))
                except (TypeError, ValueError):
                    pass
        if not local["auto_allocate_remote_port"] or "remote_port" not in state:
            return
        try:
            port = optional_port(state, "remote_port")
            start, end = local["remote_port_range"]
            if port is None or start <= port <= end:
                self.config["local_client"]["remote_port"] = port
        except (ValueError, TypeError):
            pass

    def log_lines(self):
        log_path = resolve_path(self.config.get("local_client", {}).get("log_path", r".\runtime\frpc-ui.log"))
        if not log_path.exists():
            return []
        try:
            return log_path.read_text(errors="ignore").splitlines()
        except OSError:
            return []

    def log_tail(self, lines=40, after=0):
        content = self.log_lines()[after:]
        return "\n".join(content[-lines:])

    def stop_process(self, process):
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()

    def allocated_extra_proxies(self):
        proxies = validated_extra_proxies(self.config)
        reserved = {validated_local_client(self.config)["remote_port"]}
        reserved.update(p["remote_port"] for p in proxies if not p["auto_allocate_remote_port"])
        skipped = []
        for proxy in proxies:
            if not proxy["auto_allocate_remote_port"]:
                continue
            name = proxy["name"]
            start, end = proxy["remote_port_range"]
            blocked = self.extra_blocked_ports.setdefault(name, set())
            preferred = self.extra_allocations.get(name, proxy["remote_port"])
            try:
                used = RemoteServer(self.config).used_ports(start, end) | reserved
            except (RuntimeError, OSError, ValueError) as exc:
                # The management SSH login must not keep RDP down: reuse the last working port.
                if preferred is not None and start <= preferred <= end and preferred not in reserved | blocked:
                    proxy["remote_port"] = preferred
                    self.extra_allocations[name] = preferred
                    reserved.add(preferred)
                    self.log(f"{name}: remote port lookup failed ({exc}); reusing port {preferred}.")
                    continue
                self.log(f"{name}: remote port lookup failed ({exc}); starting without this proxy.")
                skipped.append(name)
                continue
            candidates = list(range(start, end + 1))
            if preferred in candidates:
                candidates.remove(preferred)
                candidates.insert(0, preferred)
            available = [p for p in candidates if p not in used]
            chosen = next((p for p in available if p not in blocked), None)
            if chosen is None and available:
                blocked.clear()
                chosen = available[0]
            if chosen is None:
                raise RuntimeError(f"{name}: no free remote port in {start}-{end}")
            proxy["remote_port"] = chosen
            if self.extra_allocations.get(name) != chosen:
                self.log(f"{name}: allocated remote port {chosen}.")
            self.extra_allocations[name] = chosen
            reserved.add(chosen)
        if self.persist_allocations and self.extra_allocations:
            try:
                self.write_allocation_state(extra_ports=self.extra_allocations)
            except (OSError, ValueError):
                pass
        return [proxy for proxy in proxies if proxy["name"] not in skipped]

    def extra_proxies_online(self):
        proxies = validated_extra_proxies(self.config)
        if not proxies:
            return True
        clients = ClientInventory(self.config).clients()
        return all(proxy_is_online(clients, p["name"], self.extra_allocations.get(p["name"], p["remote_port"]))
                   for p in proxies)

    def write_config(self):
        local = validated_local_client(self.config)
        extra_proxies = self.allocated_extra_proxies()
        self.last_extra_proxies = extra_proxies
        if local["remote_port"] is None:
            raise ValueError("local_client.remote_port must be allocated before writing frpc config")
        config_path = resolve_path(local["config_path"])
        log_path = resolve_path(local["log_path"])
        config_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        content = f'''serverAddr = {toml_string(local["server_addr"])}
serverPort = {local["server_port"]}

loginFailExit = false

auth.method = "token"
auth.token = {toml_string(local["token"])}

log.to = {toml_string(log_path)}
log.level = "info"
log.maxDays = 7

[[proxies]]
name = {toml_string(local["name"])}
type = "tcp"
localIP = "127.0.0.1"
localPort = {local["local_port"]}
remotePort = {local["remote_port"]}

[proxies.annotations]
hostname = {toml_string(socket.gethostname())}
client_id = {toml_string(local["name"])}
'''
        for proxy in extra_proxies:
            content += f'''
[[proxies]]
name = {toml_string(proxy["name"])}
type = {toml_string(proxy["type"])}
localIP = {toml_string(proxy["local_ip"])}
localPort = {proxy["local_port"]}
remotePort = {proxy["remote_port"]}

[proxies.annotations]
service = {toml_string(proxy["service"])}
hostname = {toml_string(socket.gethostname())}
'''
        atomic_write_text(config_path, content)
        return config_path

    def start(self):
        if not self.run_monitor:
            self.start_background_daemon()
            return
        with self.lock:
            self.enabled = bool(self.config.get("local_client", {}).get("enabled", True))
            self.allocate_on_next_launch = False
            self.blocked_ports.clear()
        self.log("Local frpc monitor enabled.")

    def start_background_daemon(self):
        with self.control_lock:
            existing = [
                int(item["ProcessId"])
                for item in frp_daemon_processes()
                if item.get("ProcessId") and int(item["ProcessId"]) != os.getpid()
            ]
            if existing:
                self.log(f"Local frpc daemon already running: pid {', '.join(map(str, existing))}.")
                return
            supervisors = [
                int(item["ProcessId"])
                for item in frp_supervisor_processes()
                if item.get("ProcessId") and int(item["ProcessId"]) != os.getpid()
            ]
            if supervisors:
                self.log(f"Local frpc supervisor already running: pid {', '.join(map(str, supervisors))}.")
                return

            startup = StartupManager(self.config)
            try:
                task_info = startup._task_info(startup.task_name())
            except RuntimeError:
                task_info = None
            if task_info and str(task_info.get("state", "")).lower() != "disabled":
                code, stdout, stderr = startup.start_task()
                if code == 0:
                    self.log("Local frpc supervisor start requested from Task Scheduler.")
                    return
                self.log(stderr or stdout or "Unable to start the frpc supervisor task; starting daemon directly.")

            process = spawn_background("--daemon")
            self.log(f"Local frpc daemon started with pid {process.pid}.")

    def stop_background_daemon(self):
        current_pid = os.getpid()
        errors = []
        for item in frp_supervisor_processes():
            pid = int(item.get("ProcessId") or 0)
            if pid and pid != current_pid:
                error = self.terminate_pid(pid, allow_elevation=False)
                if error:
                    errors.append(error)
        for item in frp_daemon_processes():
            pid = int(item.get("ProcessId") or 0)
            if pid and pid != current_pid:
                error = self.terminate_pid(pid, allow_elevation=False)
                if error:
                    errors.append(error)
        return errors

    def restart_tunnel_daemon(self):
        """Apply saved settings with current code, without stopping the file supervisor."""
        with self.control_lock:
            for item in frp_daemon_processes():
                pid = int(item.get("ProcessId") or 0)
                if pid and pid != os.getpid():
                    error = self.terminate_pid(pid, allow_elevation=False)
                    if error:
                        raise RuntimeError(error)
            for pid in self.managed_pids():
                error = self.terminate_pid(pid, allow_elevation=False)
                if error:
                    raise RuntimeError(error)
            process = spawn_background("--daemon")
            self.log(f"RDP/SSH daemon restarted with saved settings (pid {process.pid}).")

    def terminate_pid(self, pid, allow_elevation):
        pid = int(pid)
        try:
            process = psutil.Process(pid)
            children = process.children(recursive=True)
            process.kill()
            for child in children:
                try:
                    child.kill()
                except psutil.NoSuchProcess:
                    pass
            _, alive = psutil.wait_procs([process, *children], timeout=5)
            if alive:
                return f"PID {pid}: processes did not exit: {', '.join(str(item.pid) for item in alive)}"
            return ""
        except psutil.NoSuchProcess:
            return ""
        except (psutil.AccessDenied, OSError) as exc:
            first_error = str(exc)
        if not allow_elevation or os.name != "nt":
            return f"PID {pid}: {first_error}"

        self.log(f"PID {pid} requires administrator approval to stop.")
        script = (
            "$process = Start-Process -FilePath 'taskkill.exe' "
            f"-ArgumentList @('/PID','{pid}','/T','/F') "
            "-Verb RunAs -WindowStyle Hidden -Wait -PassThru; "
            "exit $process.ExitCode"
        )
        code, stdout, stderr = run_command(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
            timeout=90,
        )
        if code == 0:
            return ""
        elevated_error = stderr or stdout or f"elevated taskkill exited with code {code}"
        return f"PID {pid}: {elevated_error}; initial error: {first_error}"

    def stop(self):
        errors = []
        if not self.run_monitor:
            errors.extend(self.stop_background_daemon())
        with self.lock:
            self.enabled = False
            process = self.process
            self.process = None
        self.stop_process(process)
        current_pid = os.getpid()
        stop_all = bool(self.config.get("local_client", {}).get("stop_all_frpc_on_disconnect", False))
        processes = self.process_snapshot()
        pids = self.all_frpc_pids(processes) if stop_all else self.managed_pids(processes)
        for pid in pids:
            if pid == current_pid:
                continue
            error = self.terminate_pid(pid, allow_elevation=True)
            if error:
                errors.append(error)

        remaining_processes = self.process_snapshot()
        remaining = (
            self.all_frpc_pids(remaining_processes)
            if stop_all
            else self.managed_pids(remaining_processes)
        )
        if remaining:
            errors.append(f"frpc is still running: pid {', '.join(map(str, remaining))}")
        if errors:
            message = "; ".join(errors)
            self.log(f"Local frpc stop failed: {message}")
            return False, message

        auto_allocate = bool(self.config.get("local_client", {}).get("auto_allocate_remote_port", False))
        if auto_allocate:
            self.log("Keeping the allocated remote port for the next connection.")
        self.log("Local frpc stopped.")
        return True, ""

    def is_running(self, processes=None):
        with self.lock:
            own_process_running = self.process is not None and self.process.poll() is None
        return own_process_running or bool(self.managed_pids(processes))

    def is_managed_running(self, processes=None):
        with self.lock:
            own_process_running = self.process is not None and self.process.poll() is None
        return own_process_running or bool(self.managed_pids(processes))

    def _launch(self):
        if self.run_monitor:
            try:
                fresh = load_background_config()
                if fresh.get("setup_pending"):
                    return None
                self.config = fresh
                self.settings_snapshot = self.service_settings(self.config)
                if not self.config.get("local_client", {}).get("enabled", True):
                    self.enabled = False
                    return None
            except (OSError, json.JSONDecodeError) as exc:
                self.log(f"Unable to reload config: {exc}")
                return None
        try:
            if self.run_monitor:
                self.restore_allocation()
            local = validated_local_client(self.config)
        except ValueError as exc:
            self.log(f"Invalid local client config: {exc}")
            return None
        with self.lock:
            allocate = self.allocate_on_next_launch or local["remote_port"] is None
            self.allocate_on_next_launch = False
        if (
            local["auto_allocate_remote_port"]
            and local["remote_port"] is not None
            and int(local["remote_port"]) in self.blocked_ports
        ):
            allocate = True
        if allocate:
            try:
                self.allocate_remote_port()
            except (RuntimeError, ValueError) as exc:
                self.log(f"Remote port allocation failed: {exc}")
                return None
            local = validated_local_client(self.config)
        frpc_path = resolve_path(local["frpc_path"])
        if not frpc_path.exists():
            self.log(f"frpc.exe not found: {frpc_path}")
            return None

        existing = self.managed_pids()
        if existing:
            self.log(f"frpc already running for this config: pid {', '.join(map(str, existing))}.")
            return None
        self.last_extra_proxies = []
        try:
            config_path = self.write_config()
            extra_proxies = self.last_extra_proxies
        except (RuntimeError, ValueError, OSError) as exc:
            self.log(f"Unable to write frpc config: {exc}")
            return None
        startupinfo = None
        if os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        log_start = len(self.log_lines())
        process = subprocess.Popen(
            [str(frpc_path), "-c", str(config_path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            startupinfo=startupinfo,
        )
        self.log(f"frpc started with pid {process.pid}.")
        deadline = time.time() + 8
        while time.time() < deadline:
            if process.poll() is not None:
                break
            if self.is_remote_port_active(local["remote_port"]) and self.extra_proxies_online():
                self.log(f"Proxy {local['name']} is online on remote port {local['remote_port']}.")
                return process
            time.sleep(1)
        tail = self.log_tail(after=log_start)
        lower_tail = tail.lower()
        failures = proxy_failure_names(lower_tail, [local["name"], *(p["name"] for p in extra_proxies)])
        if failures is not None:
            extra_failed = [p for p in extra_proxies if p["name"] in failures]
            rdp_failed = local["name"] in failures or not failures
            auto_extra = [p for p in extra_failed if p["auto_allocate_remote_port"]]
            for proxy in extra_failed:
                if not proxy["auto_allocate_remote_port"]:
                    self.log(f"{proxy['name']}: fixed remote port {proxy['remote_port']} was rejected; "
                             "change it in the configuration. Other tunnels keep running.")
            if not rdp_failed and not auto_extra:
                return process if process.poll() is None else None
            for proxy in auto_extra:
                port = self.extra_allocations.get(proxy["name"], proxy["remote_port"])
                self.extra_blocked_ports.setdefault(proxy["name"], set()).add(port)
                self.log(f"{proxy['name']}: remote port {port} failed; retrying its configured range.")
            if not rdp_failed:
                self.stop_process(process)
                return None
            self.log(f"Remote port {local['remote_port']} failed to start; trying another port.")
            self.blocked_ports.add(int(local["remote_port"]))
            if self.config.get("local_client", {}).get("auto_allocate_remote_port", False):
                self.config.setdefault("local_client", {})["remote_port"] = None
            self.stop_process(process)
            return None
        return process

    def _loop(self):
        while True:
            try:
                self._monitor_once()
            except Exception as exc:
                self.log(f"frpc monitor check failed: {exc}")
            time.sleep(3)

    def _monitor_once(self):
        if self.run_monitor:
            self.reload_service_settings()
        with self.lock:
            enabled = self.enabled
            process = self.process

        if not enabled:
            self.stop_process(process)
            self.process = None
            for pid in self.managed_pids():
                error = self.terminate_pid(pid, allow_elevation=False)
                if error:
                    raise RuntimeError(error)
            return

        if enabled:
            if process is not None and process.poll() is not None:
                self.log(f"frpc exited with code {process.returncode}; restarting.")
                with self.lock:
                    self.process = None
                process = None

            processes = self.process_snapshot()
            if process is None and not self.managed_pids(processes):
                new_process = self._launch()
                with self.lock:
                    self.process = new_process


class ClientInventory:
    def __init__(self, config):
        self.config = config
        self.remote = RemoteServer(config)

    def dashboard_request(self, path):
        dashboard = self.config.get("frps_dashboard", {})
        base_url = dashboard.get("url", "").rstrip("/")
        if not base_url:
            return None
        if str(dashboard.get("access", "direct")).lower() == "ssh":
            parsed = urllib.parse.urlsplit(base_url)
            if parsed.scheme not in {"http", "https"} or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
                raise ValueError("SSH dashboard URL must use a loopback address")
            headers = []
            username = dashboard.get("username")
            password = dashboard.get("password")
            if username or password:
                raw = f"{username}:{password}".encode("utf-8")
                auth = "Basic " + base64.b64encode(raw).decode("ascii")
                headers = ["-H", f"Authorization: {auth}"]
            command_parts = ["curl", "--fail", "--silent", "--show-error", *headers, base_url + path]
            command = " ".join(shlex.quote(part) for part in command_parts)
            code, stdout, stderr = self.remote.ssh(command, timeout=10)
            if code:
                raise urllib.error.URLError(stderr or "dashboard request over SSH failed")
            return json.loads(stdout)
        request = urllib.request.Request(base_url + path)
        username = dashboard.get("username")
        password = dashboard.get("password")
        if username or password:
            raw = f"{username}:{password}".encode("utf-8")
            request.add_header("Authorization", "Basic " + base64.b64encode(raw).decode("ascii"))
        with urllib.request.urlopen(request, timeout=5) as response:
            return json.loads(response.read().decode("utf-8"))

    def dashboard_clients(self):
        dashboard = self.config.get("frps_dashboard", {})
        if not dashboard.get("enabled"):
            return []

        client_details = {}
        try:
            payload = self.dashboard_request("/api/clients")
            records = payload.get("clients", []) if isinstance(payload, dict) else payload
            for record in records if isinstance(records, list) else []:
                client_id = record.get("clientID") or record.get("runID") or record.get("key")
                if client_id:
                    client_details[str(client_id)] = record
        except (urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError):
            pass

        clients = []
        for endpoint in ("/api/proxy/tcp", "/api/proxies/tcp"):
            try:
                payload = self.dashboard_request(endpoint)
            except (urllib.error.URLError, TimeoutError, ValueError, json.JSONDecodeError):
                continue
            proxies = payload if isinstance(payload, list) else payload.get("proxies", [])
            for item in proxies:
                conf = item.get("conf") if isinstance(item.get("conf"), dict) else {}
                annotations = item.get("annotations") if isinstance(item.get("annotations"), dict) else {}
                if not annotations and isinstance(conf.get("annotations"), dict):
                    annotations = conf["annotations"]
                name = item.get("name") or item.get("proxy_name") or conf.get("name")
                remote_port = item.get("remote_port") or conf.get("remotePort")
                status = item.get("status") or item.get("phase") or "unknown"
                if name:
                    client = {
                        "name": name,
                        "remote_port": remote_port,
                        "status": status,
                        "service": proxy_service_label(name, annotations),
                    }
                    client_id = item.get("clientID") or annotations.get("client_id") or annotations.get("clientID")
                    detail = client_details.get(str(client_id), {})
                    hostname = annotations.get("hostname") or annotations.get("host") or detail.get("hostname")
                    if hostname:
                        client["hostname"] = hostname
                    # Linux machines (linux/wfh_linux.py) advertise the account to log in with.
                    ssh_user = str(annotations.get("ssh_user") or "").strip()
                    if ssh_user and valid_ssh_user(ssh_user):
                        client["ssh_user"] = ssh_user
                    if annotations.get("platform"):
                        client["platform"] = str(annotations["platform"])
                    if client_id:
                        client["client_id"] = client_id
                    if detail.get("clientIP"):
                        client["client_ip"] = detail["clientIP"]
                    clients.append(client)
            if clients:
                break
        return clients

    def clients(self):
        by_name = {}
        for item in self.dashboard_clients():
            if str(item.get("status", "online")).lower() not in {"online", "running", "active"}:
                continue
            existing = by_name.get(item.get("name"), {})
            existing.update(item)
            by_name[item.get("name", "")] = existing
        return [item for key, item in by_name.items() if key]

    def service_clients(self):
        """RDP entries require a real protocol response, not merely FRP registration."""
        clients = [item for item in self.dashboard_clients()
                   if str(item.get("status", "")).lower() in {"online", "running", "active"}
                   or item.get("remote_port")]
        host = self.config.get("remote_server", {}).get("public_ip") or self.config.get("remote_server", {}).get("ssh_host")
        def verify(item):
            service = item.get("service") or proxy_service_label(item.get("name"), item)
            if service == "SSH" and str(item.get("status", "")).lower() in {"online", "running", "active"}:
                # FRP registration alone does not mean the far-end sshd answers.
                if ssh_reachable(host, item.get("remote_port")):
                    return dict(item, service="SSH", ssh_verified=True)
                return dict(item, service="SSH", status="unreachable", ssh_verified=False)
            if service != "RDP":
                return item
            if str(item.get("status", "")).lower() not in {"online", "running", "active"}:
                return None
            if rdp_available(host, item.get("remote_port")):
                return dict(item, service="RDP", rdp_verified=True)
            return None
        if clients:
            with ThreadPoolExecutor(max_workers=4) as pool:
                clients = [item for item in pool.map(verify, clients) if item is not None]
        clients = unique_rdp_services(clients)
        if not self.config.get("frps_dashboard", {}).get("enabled"):
            return clients
        shares = {}
        for kind in ("stcp", "xtcp"):
            for endpoint in (f"/api/proxy/{kind}", f"/api/proxies/{kind}"):
                try:
                    payload = self.dashboard_request(endpoint)
                    proxies = payload if isinstance(payload, list) else payload.get("proxies", [])
                except (urllib.error.URLError, TimeoutError, ValueError):
                    continue
                for proxy in proxies:
                    conf = proxy.get("conf") or {}
                    raw_name = proxy.get("name") or conf.get("name") or ""
                    if not raw_name.startswith("wfh-files-") or not raw_name.endswith("-" + kind):
                        continue
                    name = raw_name[:-(len(kind) + 1)]
                    status = proxy.get("status") or proxy.get("phase") or "unknown"
                    if not conf and str(status).lower() not in {"online", "running", "active"}:
                        continue
                    existing = shares.get(name)
                    if existing and existing["status"] in {"online", "running", "active"}:
                        continue
                    shares[name] = {"name": name, "label": name[len("wfh-files-"):],
                                    "service": "FILE", "status": str(status).lower(),
                                    "hostname": (conf.get("annotations") or {}).get("hostname", "")}
                break
        return clients + list(shares.values())


class FrpUi:
    COLORS = {
        "bg": "#edf2f7",
        "panel": "#ffffff",
        "panel_alt": "#f8fafc",
        "line": "#d8e0ea",
        "text": "#172033",
        "muted": "#64748b",
        "accent": "#0f766e",
        "accent_hover": "#0d5f59",
        "success": "#15803d",
        "success_hover": "#166534",
        "danger": "#b42318",
        "danger_hover": "#8f1d14",
        "secondary": "#334155",
        "secondary_hover": "#1f2937",
        "list_bg": "#0f172a",
        "list_fg": "#dbeafe",
        "log_bg": "#111827",
        "log_fg": "#cbd5e1",
    }

    def __init__(self, root, config, smoke_test=False):
        self.root = root
        self.config = config
        self.remote = RemoteServer(config)
        self.inventory = ClientInventory(config)
        self.startup = StartupManager(config)
        self.local_hostname = socket.gethostname().lower()

        self.server_text = StringVar(value="Server: loading...")
        self.local_text = StringVar(value="Local frpc: stopped")
        self.startup_text = StringVar(value="Service supervisor at sign-in: checking...")
        self.background_text = StringVar(value="后台：检查中…")
        self.background_busy = False
        self.rdp_session_text = StringVar(value="RDP session: checking...")
        self.token_text = StringVar(value=self.mask_token())
        self.frps_version_text = StringVar(value="检查中…")
        self.frpc_version_text = StringVar(value="检查中…")
        self.update_text = StringVar(value="Update information: checking...")
        self.rclone_version_text = StringVar(value="检查中…")
        self.about_window = None
        self.config_path_text = StringVar(value=f"Editing: {active_config_path()}")
        self.local_tunnel_active = False
        self.local_status_refreshing = False
        self.version_refreshing = False
        self.settings_window = None
        self.files_window = None
        self.config_editor_window = None
        self.config_editor_text = None
        self.setup_window = None
        self.setup_status = StringVar(value="")
        self.tick_count = 0
        self.closed = False
        self.ui_queue = queue.Queue()
        self.refresh_lock = threading.Lock()
        self.local_action_lock = threading.Lock()
        if not smoke_test:
            password_login.prompt = self.request_ssh_input

        root.title("WFH")
        if ICON_PATH.exists():
            self.app_icon = PhotoImage(file=str(ICON_PATH))
            root.iconphoto(True, self.app_icon)
        root.geometry("940x740")
        root.minsize(820, 600)
        root.configure(bg=self.COLORS["bg"])
        root.protocol("WM_DELETE_WINDOW", self.close)

        self.font_title = tkfont.Font(family="Segoe UI", size=18, weight="bold")
        self.font_section = tkfont.Font(family="Segoe UI", size=10, weight="bold")
        self.font_body = tkfont.Font(family="Segoe UI", size=10)
        self.font_small = tkfont.Font(family="Segoe UI", size=9)
        self.font_mono = tkfont.Font(family="Consolas", size=10)

        shell = Frame(root, bg=self.COLORS["bg"])
        shell.pack(side=TOP, fill=BOTH, expand=True, padx=20, pady=18)

        header = Frame(shell, bg=self.COLORS["bg"])
        header.pack(side=TOP, fill=X, pady=(0, 14))
        Label(
            header,
            text="FRP Windows Manager",
            bg=self.COLORS["bg"],
            fg=self.COLORS["text"],
            font=self.font_title,
        ).pack(side=LEFT, anchor="w")
        self._action_button(header, "Settings", self.open_settings, "accent").pack(side=RIGHT, anchor="e")
        self._action_button(header, "About", self.open_about, "secondary").pack(side=RIGHT, padx=(0, 8))

        Label(shell, textvariable=self.setup_status, bg=self.COLORS["bg"], fg=self.COLORS["text"],
              justify="left", anchor="w", wraplength=880).pack(fill=X, pady=(0, 10))

        status_grid = Frame(shell, bg=self.COLORS["bg"])
        status_grid.pack(side=TOP, fill=X, pady=(0, 12))
        status_grid.columnconfigure(0, weight=1, uniform="status")
        status_grid.columnconfigure(1, weight=1, uniform="status")

        # Each control sits on the card it affects: frps on the relay, frpc on this machine's tunnel.
        server = self._card(status_grid, "Remote server", header_action=[
            ("Restart", self.restart_frps, "success"),
            ("Stop", self.stop_frps, "danger"),
        ])
        server.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        self._status_label(server, self.server_text).pack(fill=X, padx=14, pady=(0, 14))

        local = self._card(status_grid, "Local tunnel", header_action=[
            ("Reconnect", self.reconnect_local, "success"),
            ("Disconnect", self.disconnect_local, "danger"),
        ])
        local.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        self._status_label(local, self.local_text).pack(fill=X, padx=14, pady=(0, 14))

        rdp_session = self._card(status_grid, "Inbound RDP session")
        rdp_session.grid(row=1, column=0, columnspan=2, sticky="nsew", pady=(12, 0))
        self._status_label(rdp_session, self.rdp_session_text).pack(fill=X, padx=14, pady=(0, 14))

        middle = self._card(
            shell,
            "Client services",
            header_action=("Refresh status", self.refresh_async, "secondary"),
        )
        middle.pack(side=TOP, fill=BOTH, expand=True, pady=(0, 12))
        client_body = Frame(middle, bg=self.COLORS["panel"])
        client_body.pack(fill=BOTH, expand=True, padx=14, pady=(0, 10))
        self.client_list = ServiceIcons(client_body, self.open_selected_service)
        client_scroll = Scrollbar(client_body, orient="vertical", command=self.client_list.yview)
        self.client_list.configure(yscrollcommand=client_scroll.set)
        self.client_list.pack(side=LEFT, fill=BOTH, expand=True)
        client_scroll.pack(side=RIGHT, fill=Y)
        client_actions = Frame(middle, bg=self.COLORS["panel"])
        client_actions.pack(fill=X, padx=14, pady=(0, 14))
        Label(client_actions, text="双击图标连接：RDP 打开远程桌面，SSH 打开终端，FILE 打开文件共享。",
              bg=self.COLORS["panel"], fg=self.COLORS["muted"]).pack(side=LEFT)

        bottom = self._card(shell, "Activity log")
        bottom.pack(side=TOP, fill=BOTH, expand=True)
        log_body = Frame(bottom, bg=self.COLORS["panel"])
        log_body.pack(fill=BOTH, expand=True, padx=14, pady=(0, 14))
        self.log_list = Listbox(
            log_body,
            height=7,
            bg=self.COLORS["log_bg"],
            fg=self.COLORS["log_fg"],
            selectbackground=self.COLORS["secondary"],
            selectforeground="#ffffff",
            borderwidth=0,
            highlightthickness=1,
            highlightbackground=self.COLORS["line"],
            highlightcolor=self.COLORS["accent"],
            activestyle="none",
            font=self.font_mono,
        )
        log_scroll = Scrollbar(log_body, orient="vertical", command=self.log_list.yview)
        self.log_list.configure(yscrollcommand=log_scroll.set)
        self.log_list.pack(side=LEFT, fill=BOTH, expand=True)
        log_scroll.pack(side=RIGHT, fill=Y)

        self.daemon = FrpcDaemon(config, self.log, run_monitor=False)
        self.local_proxy_names, self.local_display_name = self.daemon.local_identity()
        self.update_setup_status()
        self.update_startup_text_async()
        self.drain_ui_queue()
        self.tick()
        self.schedule_refresh()
        if smoke_test:
            self.root.after(100, self.open_settings)
            self.root.after(200, self.open_about)
            self.root.after(7000, self.smoke_report_and_close)
        elif self.configuration_ready():
            threading.Thread(target=self.attach_background, daemon=True).start()
        else:
            self.root.after(200, self.open_setup)

    def configuration_ready(self):
        return not self.config.get("setup_pending", False) and not setup_issues(self.config, PROJECT_DIR)

    def attach_background(self):
        """Opening the UI takes over a running background as-is; it never restarts it."""
        controller = BackgroundController(self.config, self.log)
        snapshot = controller.snapshot()
        self.post_ui(lambda: self.background_text.set("后台：" + controller.describe(snapshot)))
        if not snapshot["supervisor"]:
            self.apply_persistent_services()
            return
        self.log("已接管正在运行的后台，不重新启动：" + controller.describe(snapshot) + "。")
        if self.config.get("startup", {}).get("enabled") is False:
            return
        try:
            task_info = self.startup._task_info(self.startup.task_name()) if self.startup.is_supported() else None
        except RuntimeError as exc:
            self.log(f"无法检查登录任务：{exc}")
            return
        if task_info is None or not self.startup.task_matches_current_program(task_info):
            # Missing or pointing at another program directory: register, the only case that touches the task.
            self.apply_persistent_services()

    def refresh_background_text_async(self):
        def work():
            controller = BackgroundController(self.config, self.log)
            text = "后台：" + controller.describe(controller.snapshot())
            self.post_ui(lambda: self.background_text.set(text))
        threading.Thread(target=work, daemon=True).start()

    @staticmethod
    def remote_desktop_session():
        return str(os.environ.get("SESSIONNAME", "")).upper().startswith("RDP")

    def confirm_background_action(self, title, message):
        if self.remote_desktop_session():
            message += ("\n\n注意：你当前正通过远程桌面使用本机。"
                        + ("退出后远程连接会断开，且无法再远程打开 WFH，需要在本机或通过其他方式重新启动。"
                           if title == "彻底退出" else "重启期间远程连接会短暂断开，隧道恢复后可重新连接。"))
        parent = self.settings_window if self.settings_window is not None else self.root
        return messagebox.askyesno(title, message, icon="warning", parent=parent)

    def quit_everything(self):
        if self.background_busy:
            return
        if not self.confirm_background_action(
                "彻底退出",
                "将停止 RDP/SSH 隧道和文件共享，并关闭 WFH 界面。\n"
                "未上传完的文件保留在缓存中，下次启动后继续。\n"
                "登录启动设置不变：下次登录 Windows 时会自动启动。\n\n确定彻底退出吗？"):
            return
        self.run_background_action("quit")

    def restart_everything(self):
        if self.background_busy:
            return
        if not self.confirm_background_action(
                "重启 WFH",
                "将停止并重新启动后台（RDP/SSH 隧道、文件共享），然后重新打开 WFH 界面。\n\n确定重启吗？"):
            return
        self.run_background_action("restart")

    def run_background_action(self, action):
        self.background_busy = True
        self.background_text.set("后台：正在停止…")
        threading.Thread(target=self._background_action, args=(action,), daemon=True).start()

    def _background_action(self, action):
        controller = BackgroundController(self.config, self.log)
        try:
            errors = controller.shutdown()
            if errors:
                message = "；".join(errors)
                self.log(f"后台未能全部停止：{message}")
                self.post_ui(lambda: messagebox.showerror("WFH", f"后台未能全部停止：\n{message}"))
                return
            self.log("后台已全部停止。")
            if action == "restart":
                self.log(controller.start())
                spawn_ui_after_exit()
            self.post_ui(self.close)
        except Exception as exc:
            self.log(f"{'重启' if action == 'restart' else '退出'}失败：{exc}")
            self.post_ui(lambda: messagebox.showerror("WFH", str(exc)))
        finally:
            self.background_busy = False
            self.refresh_background_text_async()

    def update_setup_status(self):
        issues = setup_issues(self.config, PROJECT_DIR)
        if issues:
            self.setup_status.set(f"尚未完成连接设置（{len(issues)} 项）：{issues[0]} 在 Settings → 连接设置查看全部缺项。")
        elif self.config.get("setup_pending"):
            self.setup_status.set("配置已保存为草稿。在 Settings → 连接设置 → 检查并保存连接完成设置。")
        else:
            self.setup_status.set("连接配置已填写。连接失败时，可通过 Settings → 连接设置 → 检查连接定位原因。")

    def open_setup(self):
        if self.setup_window is not None and self.setup_window.window.winfo_exists():
            self.setup_window.window.deiconify()
            self.setup_window.window.lift()
            if self.settings_window is not None:
                self.setup_window.window.grab_set()
            return
        if self.config_editor_window is not None:
            self.close_config_editor()
        def validate(config):
            if config.get("local_client", {}).get("enabled", True):
                validated_local_client(config)
                validated_extra_proxies(config)
            if config.get("files", {}).get("auto_start"):
                from file_sharing import validate_files
                validate_files(config, PROJECT_DIR)
        self.setup_window = SetupWizard(self, PROJECT_DIR, active_config_path(), save_config,
                                        RemoteServer, run_command, validate)

    def apply_setup_config(self, config, connect):
        self.config.clear()
        self.config.update(config)
        self.token_text.set(self.mask_token())
        self.update_setup_status()
        if connect:
            # Completing setup explicitly enables sign-in startup (documented behaviour).
            self.apply_persistent_services(force=True)
            self.refresh_async()

    def open_files(self):
        if not self.configuration_ready():
            self.open_setup()
            return
        if self.files_window is not None and self.files_window.window.winfo_exists():
            self.files_window.window.lift()
            return
        self.files_window = FilesWindow(self, PROJECT_DIR, application_command, load_config, save_config)

    def open_settings(self):
        if self.settings_window is not None and self.settings_window.winfo_exists():
            self.settings_window.deiconify()
            self.settings_window.lift()
            self.settings_window.focus_force()
            return

        self.config_path_text.set(f"Editing: {active_config_path()}")

        window = Toplevel(self.root)
        self.settings_window = window
        window.title("FRP Manager Settings")
        window.geometry("580x550")
        window.resizable(True, True)
        window.minsize(580, 350)
        window.configure(bg=self.COLORS["bg"])
        window.transient(self.root)
        window.protocol("WM_DELETE_WINDOW", self.close_settings)
        window.bind("<Escape>", lambda _event: self.close_settings())

        shell = Frame(window, bg=self.COLORS["bg"])
        shell.pack(fill=BOTH, expand=True, padx=18, pady=16)

        heading = Frame(shell, bg=self.COLORS["bg"])
        heading.pack(fill=X, pady=(0, 12))
        Label(
            heading,
            text="Settings",
            bg=self.COLORS["bg"],
            fg=self.COLORS["text"],
            font=self.font_title,
        ).pack(side=LEFT)
        self._action_button(heading, "Close", self.close_settings, "secondary").pack(side=RIGHT)

        viewport = Frame(shell, bg=self.COLORS["bg"])
        viewport.pack(fill=BOTH, expand=True)
        canvas = Canvas(viewport, bg=self.COLORS["bg"], highlightthickness=0)
        scrollbar = Scrollbar(viewport, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side=RIGHT, fill=Y)
        canvas.pack(side=LEFT, fill=BOTH, expand=True)
        shell = Frame(canvas, bg=self.COLORS["bg"])
        item = canvas.create_window(0, 0, window=shell, anchor="nw")
        shell.bind("<Configure>", lambda _event: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(item, width=event.width))
        self.settings_canvas = canvas

        def scroll_settings(event):
            if event.widget.winfo_toplevel() != window or not event.delta:
                return
            if canvas.yview() != (0.0, 1.0):
                units = max(1, abs(event.delta) // 120)
                canvas.yview_scroll(-units if event.delta > 0 else units, "units")
            return "break"
        window.bind("<MouseWheel>", scroll_settings)

        config_card = self._card(shell, "连接设置")
        config_card.pack(fill=X, pady=(0, 12))
        Label(config_card, text="服务器与 SSH 登录、本机服务、连接检查及高级配置", bg=self.COLORS["panel"],
              fg=self.COLORS["text"], wraplength=490, justify="left", anchor="w").pack(fill=X, padx=14, pady=(0, 10))
        config_actions = Frame(config_card, bg=self.COLORS["panel"])
        config_actions.pack(fill=X, padx=14, pady=(0, 14))
        self._action_button(config_actions, "打开连接设置", self.open_setup, "accent").pack(side=LEFT)

        files_card = self._card(shell, "文件共享")
        files_card.pack(fill=X, pady=(0, 12))
        Label(files_card, text="本机共享给其他电脑的文件夹，以及挂载到本机的远程共享（盘符）。"
              "双击主界面里其他电脑的 FILE 图标会自动挂载。",
              bg=self.COLORS["panel"], fg=self.COLORS["text"], wraplength=490, justify="left", anchor="w").pack(
            fill=X, padx=14, pady=(0, 10))
        files_actions = Frame(files_card, bg=self.COLORS["panel"])
        files_actions.pack(fill=X, padx=14, pady=(0, 14))
        self._action_button(files_actions, "管理共享文件夹", self.open_files, "accent").pack(side=LEFT)

        startup = self._card(shell, "Background services at sign-in")
        startup.pack(fill=X, pady=(0, 12))
        self._status_label(startup, self.startup_text).pack(fill=X, padx=14, pady=(0, 10))
        startup_actions = Frame(startup, bg=self.COLORS["panel"])
        startup_actions.pack(fill=X, padx=14, pady=(0, 14))
        self._action_button(startup_actions, "Enable at sign-in", self.enable_startup, "secondary").pack(side=LEFT, padx=(0, 8))
        self._action_button(startup_actions, "Disable at sign-in", self.disable_startup, "secondary").pack(side=LEFT)

        lifecycle = self._card(shell, "退出与重启")
        lifecycle.pack(fill=X, pady=(0, 12))
        self._status_label(lifecycle, self.background_text).pack(fill=X, padx=14, pady=(0, 6))
        Label(lifecycle, text="关闭窗口只关闭界面，后台继续运行。彻底退出会同时停止后台；重启会先停止前后台再全部重新启动。",
              bg=self.COLORS["panel"], fg=self.COLORS["muted"], wraplength=490, justify="left").pack(
            fill=X, padx=14, pady=(0, 10))
        lifecycle_actions = Frame(lifecycle, bg=self.COLORS["panel"])
        lifecycle_actions.pack(fill=X, padx=14, pady=(0, 14))
        self._action_button(lifecycle_actions, "重启（前后台）", self.restart_everything, "success").pack(side=LEFT, padx=(0, 8))
        self._action_button(lifecycle_actions, "彻底退出", self.quit_everything, "danger").pack(side=LEFT)

        window.grab_set()
        self.refresh_background_text_async()
        self.update_startup_text_async()

    def open_about(self):
        if self.about_window is not None and self.about_window.winfo_exists():
            self.about_window.deiconify()
            self.about_window.lift()
            self.about_window.focus_force()
            return

        window = Toplevel(self.root)
        self.about_window = window
        window.title("关于 WFH")
        window.geometry("620x760")
        window.minsize(520, 420)
        window.configure(bg=self.COLORS["bg"])
        window.transient(self.root)
        window.protocol("WM_DELETE_WINDOW", self.close_about)
        window.bind("<Escape>", lambda _event: self.close_about())

        shell = Frame(window, bg=self.COLORS["bg"])
        shell.pack(fill=BOTH, expand=True, padx=18, pady=16)
        heading = Frame(shell, bg=self.COLORS["bg"])
        heading.pack(fill=X, pady=(0, 12))
        if getattr(self, "app_icon", None) is not None:
            # Scale the window icon down to a heading-sized logo.
            factor = max(1, self.app_icon.width() // 48)
            self.about_logo = self.app_icon.subsample(factor, factor)
            Label(heading, image=self.about_logo, bg=self.COLORS["bg"]).pack(side=LEFT, padx=(0, 12))
        title = Frame(heading, bg=self.COLORS["bg"])
        title.pack(side=LEFT, fill=X, expand=True)
        Label(title, text="WFH", bg=self.COLORS["bg"], fg=self.COLORS["text"],
              font=self.font_title, anchor="w").pack(fill=X)
        Label(title, text="FRP Windows Manager · 远程桌面、SSH 与文件共享", bg=self.COLORS["bg"],
              fg=self.COLORS["muted"], anchor="w").pack(fill=X)
        self._action_button(heading, "Close", self.close_about, "secondary").pack(side=RIGHT, anchor="n")

        info = app_build_info()
        software = self._card(shell, "软件")
        software.pack(fill=X, pady=(0, 12))
        self._info_rows(software, [
            ("版本", app_version_text(info)),
            ("本机", getattr(self, "local_display_name", "") or socket.gethostname()),
            ("程序目录", str(PROJECT_DIR)),
            ("配置文件", str(active_config_path())),
            ("项目主页", REPOSITORY_URL),
        ])

        relay = relay_summary(self.config)
        server = self._card(shell, "中转服务器")
        server.pack(fill=X, pady=(0, 12))
        self._info_rows(server, [
            ("frps 地址", relay["address"]),
            ("管理 SSH", relay["ssh"]),
            ("服务", relay["service"]),
            ("管理面板", relay["dashboard"]),
            ("运行状态", self.server_text),
        ])

        versions = self._card(shell, "组件版本",
                              header_action=("检查更新", self.refresh_versions_async, "accent"))
        versions.pack(fill=X, pady=(0, 12))
        self._info_rows(versions, [
            ("frps（服务器）", self.frps_version_text),
            ("frpc（本机）", self.frpc_version_text),
            ("rclone（文件）", self.rclone_version_text),
            ("更新", self.update_text),
        ])
        # Size to the content (fonts scale with DPI), within the screen.
        window.update_idletasks()
        height = min(shell.winfo_reqheight() + 40, window.winfo_screenheight() - 80)
        window.geometry(f"{max(620, shell.winfo_reqwidth() + 36)}x{height}")
        self.refresh_versions_async()

    def close_about(self):
        window = self.about_window
        self.about_window = None
        if window is not None and window.winfo_exists():
            window.destroy()

    def _info_rows(self, card, rows):
        body = Frame(card, bg=self.COLORS["panel"])
        body.pack(fill=X, padx=14, pady=(0, 12))
        body.columnconfigure(1, weight=1)
        for row, (name, value) in enumerate(rows):
            Label(body, text=name, bg=self.COLORS["panel"], fg=self.COLORS["muted"], font=self.font_small,
                  anchor="nw", justify=LEFT).grid(row=row, column=0, sticky="nw", padx=(0, 14), pady=3)
            options = {"textvariable": value} if isinstance(value, StringVar) else {"text": value}
            label = Label(body, bg=self.COLORS["panel"], fg=self.COLORS["text"], font=self.font_body,
                          anchor="w", justify=LEFT, wraplength=420, **options)
            label.grid(row=row, column=1, sticky="ew", pady=3)
        return body

    def close_settings(self):
        window = self.settings_window
        self.settings_window = None
        if window is not None and window.winfo_exists():
            try:
                window.grab_release()
            except TclError:
                pass
            window.destroy()

    def refresh_versions_async(self):
        if not self.configuration_ready():
            self.frps_version_text.set("请先完成连接设置")
            self.frpc_version_text.set("在连接设置中选择并检查程序")
            self.rclone_version_text.set(self.rclone_version())
            self.update_text.set("完成连接设置后检查更新")
            return
        if self.version_refreshing:
            return
        self.version_refreshing = True
        for variable in (self.frps_version_text, self.frpc_version_text, self.rclone_version_text):
            variable.set("检查中…")
        self.update_text.set("Update information: checking...")
        threading.Thread(target=self._refresh_versions, daemon=True).start()

    def rclone_version(self):
        try:
            pinned = normalize_version(RCLONE_VERSION_FILE.read_text(encoding="ascii")) if RCLONE_VERSION_FILE.exists() else ""
        except OSError:
            pinned = ""
        path = resolve_path(self.config.get("files", {}).get("rclone_path") or r".\tools\rclone.exe")
        suffix = f"    推荐 v{pinned}" if pinned else ""
        if not path.is_file():
            return f"未找到 {path}" + suffix
        code, stdout, stderr = run_command([str(path), "version"], timeout=10)
        version = normalize_version(stdout) if not code else ""
        return (f"v{version}" if version else f"无法获取：{(stderr or stdout).strip()[:80]}") + suffix

    def _refresh_versions(self):
        pinned_version = ""
        frps_version = ""
        frpc_version = ""
        latest_version = ""
        errors = []
        try:
            pinned_version = normalize_version(VERSION_FILE.read_text(encoding="ascii"))
        except OSError as exc:
            errors.append(f"version file: {exc}")

        frps_version, frps_error = self.remote.frps_version()
        if frps_error:
            errors.append(f"frps: {frps_error}")

        frpc_path = None
        try:
            frpc_path = resolve_path(validated_local_client(self.config)["frpc_path"])
            code, stdout, stderr = run_command([str(frpc_path), "--version"])
            if code:
                errors.append(f"frpc: {stderr or stdout or 'version check failed'}")
            else:
                frpc_version = normalize_version(stdout)
        except (OSError, TypeError, ValueError) as exc:
            errors.append(f"frpc: {exc}")

        try:
            request = urllib.request.Request(
                "https://api.github.com/repos/fatedier/frp/releases/latest",
                headers={"Accept": "application/vnd.github+json", "User-Agent": "frp-windows-manager"},
            )
            with urllib.request.urlopen(request, timeout=8) as response:
                latest_version = normalize_version(json.loads(response.read().decode("utf-8")).get("tag_name"))
        except (OSError, ValueError, json.JSONDecodeError, urllib.error.URLError) as exc:
            errors.append(f"latest release: {exc}")

        frps_text = f"v{frps_version}" if frps_version else "无法获取（检查 SSH 登录）"
        frpc_text = f"v{frpc_version}" if frpc_version else "无法获取"
        if frpc_path is not None:
            frpc_text += f"    {frpc_path}"
        rclone_text = self.rclone_version()
        summary = update_summary(frps_version, frpc_version, pinned_version, latest_version)
        self.post_ui(lambda: self.frps_version_text.set(frps_text))
        self.post_ui(lambda: self.frpc_version_text.set(frpc_text))
        self.post_ui(lambda: self.rclone_version_text.set(rclone_text))
        self.post_ui(lambda: self.update_text.set(summary))
        if errors:
            self.log("Version check: " + "; ".join(errors))
        self.version_refreshing = False

    def _card(self, parent, title, header_action=None):
        frame = Frame(
            parent,
            bg=self.COLORS["panel"],
            highlightbackground=self.COLORS["line"],
            highlightthickness=1,
            bd=0,
        )
        header = Frame(frame, bg=self.COLORS["panel"])
        header.pack(fill=X, padx=14, pady=(9, 5))
        Label(
            header,
            text=title,
            bg=self.COLORS["panel"],
            fg=self.COLORS["muted"],
            font=self.font_section,
            anchor="w",
        ).pack(side=LEFT, fill=X, expand=True, pady=3)
        actions = header_action if isinstance(header_action, list) else ([header_action] if header_action else [])
        for index, (text, command, variant) in enumerate(reversed(actions)):
            self._action_button(header, text, command, variant).pack(side=RIGHT, padx=(0, 6) if index else 0)
        return frame

    def _status_label(self, parent, variable):
        return Label(
            parent,
            textvariable=variable,
            bg=self.COLORS["panel_alt"],
            fg=self.COLORS["text"],
            font=self.font_body,
            anchor="w",
            justify=LEFT,
            padx=12,
            pady=10,
            wraplength=390,
        )

    def _action_button(self, parent, text, command, variant):
        bg = self.COLORS.get(variant, self.COLORS["secondary"])
        hover = self.COLORS.get(f"{variant}_hover", bg)
        button = Button(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg="#ffffff",
            activebackground=hover,
            activeforeground="#ffffff",
            relief="flat",
            borderwidth=0,
            cursor="hand2",
            font=self.font_small,
            padx=12,
            pady=7,
        )
        button.bind("<Enter>", lambda _event: button.configure(bg=hover))
        button.bind("<Leave>", lambda _event: button.configure(bg=bg))
        return button

    def close(self):
        self.closed = True
        password_login.prompt = None
        if self.config_editor_window is not None:
            self.close_config_editor()
        if self.settings_window is not None:
            self.close_settings()
        if self.about_window is not None:
            self.close_about()
        self.root.destroy()

    def request_ssh_input(self, kind, payload):
        done = threading.Event()
        result = []

        def show():
            try:
                if not self.closed:
                    wizard = getattr(self, "setup_window", None)
                    parent = wizard.window if wizard is not None else (self.settings_window or self.root)
                    result.append(ask_ssh(parent, kind, payload))
            finally:
                done.set()

        self.post_ui(show)
        while not done.wait(0.1):
            if self.closed:
                return None
        return result[0] if result else None

    def retry_ssh_login(self):
        def retry():
            password_login.reset()
            code, _, error = self.remote.ssh("true")
            self.log(error if code else "SSH login succeeded.")
            self.refresh_async(wait=False)
        threading.Thread(target=retry, daemon=True).start()

    def forget_ssh_password(self):
        def forget():
            try:
                password_login.forget(self.config.get("remote_server", {}))
                self.log("Saved SSH password removed. Use SSH login to sign in again.")
            except (OSError, ValueError) as exc:
                self.log(f"Unable to remove SSH password: {exc}")
        threading.Thread(target=forget, daemon=True).start()

    def smoke_report_and_close(self):
        print(f"SMOKE_SERVER={self.server_text.get()}", flush=True)
        print(f"SMOKE_LOCAL={self.local_text.get()}", flush=True)
        print(f"SMOKE_RDP_SESSION={self.rdp_session_text.get()}", flush=True)
        print(f"SMOKE_STARTUP={self.startup_text.get()}", flush=True)
        print(f"SMOKE_FRPS_VERSION={self.frps_version_text.get()}", flush=True)
        print(f"SMOKE_FRPC_VERSION={self.frpc_version_text.get()}", flush=True)
        print(f"SMOKE_UPDATE={self.update_text.get()}", flush=True)
        print(f"SMOKE_RCLONE_VERSION={self.rclone_version_text.get()}", flush=True)
        print(f"SMOKE_APP_VERSION={app_version_text()}", flush=True)
        print(f"SMOKE_HEARTBEATS={self.tick_count}", flush=True)
        print(f"SMOKE_CLIENTS={self.client_list.size()}", flush=True)
        for index in range(self.client_list.size()):
            print(f"SMOKE_CLIENT_{index}={self.client_list.get(index)}", flush=True)
        self.close()

    def safe_after(self, delay_ms, callback):
        if self.closed:
            return
        try:
            self.root.after(delay_ms, callback)
        except (RuntimeError, TclError):
            self.closed = True

    def post_ui(self, callback):
        if not self.closed:
            self.ui_queue.put(callback)

    def root_alive(self):
        try:
            return bool(self.root.winfo_exists())
        except (RuntimeError, TclError):
            return False

    def drain_ui_queue(self):
        if self.closed:
            return
        try:
            while True:
                try:
                    callback = self.ui_queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    callback()
                except Exception as exc:
                    # One failing callback (e.g. a destroyed dialog) must not stop every later UI update.
                    if not self.root_alive():
                        self.closed = True
                        return
                    self.report_ui_error(exc)
        finally:
            if not self.closed:
                self.safe_after(100, self.drain_ui_queue)

    def report_ui_error(self, exc):
        text = f"{time.strftime('%H:%M:%S')} UI update failed: {type(exc).__name__}: {exc}"
        daemon_log(self.config, text)
        try:
            self.log_list.insert(END, text)
        except (AttributeError, TclError):
            pass

    def log(self, text):
        def append():
            timestamp = time.strftime("%H:%M:%S")
            self.log_list.insert(END, f"{timestamp} {text}")
            self.log_list.yview_moveto(1)
        self.post_ui(append)

    def refresh_async(self, wait=True):
        threading.Thread(target=self.refresh, args=(wait,), daemon=True).start()

    def schedule_refresh(self):
        seconds = int(self.config.get("poll_seconds", 5) or 5)
        self.refresh_async(wait=False)
        self.safe_after(max(seconds, 1) * 1000, self.schedule_refresh)

    def refresh(self, wait=True):
        if not self.configuration_ready():
            self.post_ui(lambda: self.server_text.set("服务器：尚未完成连接设置，点击“连接设置”填写和检查。"))
            self.post_ui(lambda: self.rdp_session_text.set("RDP 会话：完成连接设置后检测。"))
            return
        if not self.refresh_lock.acquire(blocking=wait):
            return
        try:
            generation = getattr(self, "local_action_generation", 0)
            status = self.remote.status()
            line = (
                f"Server user: {status.get('ssh_user') or '-'}    "
                f"host: {status.get('hostname') or '-'}    "
                f"IP: {status.get('public_ip') or '-'}    "
                f"frps: {status.get('service') or 'unknown'}"
            )
            if status.get("error"):
                self.log(status["error"])
            self.post_ui(lambda: self.server_text.set(line))
            try:
                rdp_text = format_rdp_session_status(active_rdp_sessions())
            except OSError as exc:
                rdp_text = f"RDP session status unavailable: {exc}"
            self.post_ui(lambda text=rdp_text: self.rdp_session_text.set(text))
            clients = self.inventory.service_clients()
            processes = self.daemon.process_snapshot()
            profile = self.daemon.active_profile(processes)
            profile["rdp_available"] = rdp_available("127.0.0.1", self.config.get("local_client", {}).get("local_port", 3389))
            profile["local_rdp_proxies"] = {
                proxy.get("name") for proxy in self.config.get("extra_proxies", [])
                if proxy_service_label(proxy.get("name"), proxy) == "RDP"
                and rdp_available(proxy.get("local_ip", "127.0.0.1"), proxy.get("local_port"))
            }
            local_running = self.daemon.is_running(processes)
            local_active = local_running and proxy_is_online(clients, profile.get("name"), profile.get("remote_port"))
            self.post_ui(lambda: self.apply_client_snapshot(generation, clients, local_active, profile, local_running))
        finally:
            self.refresh_lock.release()

    def apply_client_snapshot(self, generation, clients, local_active, profile, local_running):
        if generation == getattr(self, "local_action_generation", 0):
            self.set_clients(clients, local_active, profile, local_running)

    def set_clients(self, clients, local_active, profile, local_running):
        self.last_clients = clients
        self.local_tunnel_active = local_active = bool(local_active and local_running)
        config = getattr(self, "config", {})
        local = config.get("local_client", {})
        active_name = profile.get("name")
        if local_running and active_name:
            self.local_proxy_names.add(active_name)
            self.local_display_name = active_name
        local_name = self.local_display_name
        configured = {}
        if local_name and profile.get("rdp_available", False):
            configured[local_name] = {"name": local_name, "service": "RDP",
                                      "remote_port": profile.get("remote_port"), "enabled": local.get("enabled", True)}
        for proxy in config.get("extra_proxies", []):
            service = proxy_service_label(proxy.get("name"), proxy)
            name = proxy.get("name")
            if name == "auto":
                name = f"{socket.gethostname()}-{service}"
            if name:
                if service == "RDP" and proxy.get("name") not in profile.get("local_rdp_proxies", set()):
                    continue
                configured[name] = dict(proxy, name=name, service=service,
                                        enabled=local.get("enabled", True) and proxy.get("enabled", True))
        files = config.get("files", {})
        for share in files.get("shares", []):
            name = "wfh-files-" + share["name"]
            configured[name] = {"name": name, "label": share["name"], "service": "FILE",
                                "enabled": files.get("auto_start", True)}
        # Each snapshot replaces remote records; local entries are kept only to identify (and hide) them.
        records = {}
        for name, item in configured.items():
            records[name] = dict(item, status="disconnected", is_local=True)
        for client in clients:
            name = client.get("name")
            if not name:
                continue
            if (client.get("service") or proxy_service_label(name, client)) == "RDP" and not client.get("rdp_verified"):
                continue
            item = dict(records.get(name, {}), **client)
            item["service"] = client.get("service") or proxy_service_label(name, client)
            item["is_local"] = name in configured or str(client.get("hostname", "")).lower() == self.local_hostname
            if name in configured and not configured[name].get("enabled", True):
                item["status"] = "disconnected"
            if name in configured and item["service"] != "FILE" and not local_running:
                item["status"] = "disconnected"
            records[name] = item
        if local_name in records:
            records[local_name].update(status="connected" if local_active else "disconnected",
                                       remote_port=profile.get("remote_port") if local_running else None)
        # Only other machines are connection targets; this machine's own tunnel status lives in
        # the "Local tunnel" card and its shares under "Files".
        self.service_items = sorted((item for item in unique_rdp_services(records.values()) if not self.is_own_service(item)),
                                    key=lambda item: (item.get("label") or item["name"]).lower())
        self.client_list.set_items(self.service_items)

    def is_own_service(self, item):
        if item.get("is_local"):
            return True
        names = {str(name).casefold() for name in getattr(self, "local_proxy_names", set())}
        if str(item.get("name", "")).casefold() in names:
            return True
        hostname = str(item.get("hostname") or "").strip().casefold()
        return bool(hostname) and hostname == str(getattr(self, "local_hostname", "")).casefold()

    def stop_frps(self):
        threading.Thread(target=self._service_action, args=("stop",), daemon=True).start()

    def restart_frps(self):
        threading.Thread(target=self._service_action, args=("restart",), daemon=True).start()

    def _service_action(self, action):
        if not self.configuration_ready():
            self.post_ui(self.open_setup)
            return
        operation = self.remote.stop_service if action == "stop" else self.remote.restart_service
        code, stdout, stderr = operation()
        if code:
            self.log(stderr or f"systemctl {action} failed")
        else:
            self.log(stdout or f"frps {action} requested.")
        self.refresh()

    def reconnect_local(self):
        threading.Thread(target=self._reconnect_local, daemon=True).start()

    def _reconnect_local(self):
        self._set_local_enabled(True)

    def disconnect_local(self):
        threading.Thread(target=self._disconnect_local, daemon=True).start()

    def _disconnect_local(self):
        self._set_local_enabled(False)

    def _set_local_enabled(self, enabled):
        if enabled and not self.configuration_ready():
            self.post_ui(self.open_setup)
            return
        try:
            with self.local_action_lock:
                config = load_config()
                config.setdefault("local_client", {}).update(enabled=enabled, restart_requested_at=time.time_ns())
                if enabled:
                    validated_local_client(config)
                    validated_extra_proxies(config)
                save_config(config)
                if config.get("setup_pending"):
                    stamp = config["local_client"]["restart_requested_at"]
                    patch_applied_config(lambda applied: applied.setdefault("local_client", {}).update(
                        enabled=enabled, restart_requested_at=stamp))
                self.local_action_generation = getattr(self, "local_action_generation", 0) + 1
                self.local_tunnel_active = False
                self.config.clear()
                self.config.update(config)
                self.daemon.restart_tunnel_daemon()
                self.apply_persistent_services()
        except Exception as exc:
            self.log(f"Local {'reconnect' if enabled else 'disconnect'} failed: {exc}")
        finally:
            self.post_ui(self.update_local_text_async)
            self.refresh_async()

    def enable_startup(self):
        threading.Thread(target=self._startup_action, args=("enable",), daemon=True).start()

    def apply_persistent_services(self, force=False):
        """Register the durable user task after saving service configuration."""
        if not self.configuration_ready():
            self.post_ui(self.update_setup_status)
            return
        if not force and self.config.get("startup", {}).get("enabled") is False:
            # The user chose "Disable at sign-in"; opening WFH or Reconnect must not undo it.
            return
        self.enable_startup()

    def persist_startup_choice(self, enabled):
        try:
            with self.local_action_lock:
                config = load_config()
                if config.get("startup", {}).get("enabled") == enabled:
                    return
                config.setdefault("startup", {})["enabled"] = enabled
                save_config(config)
                if config.get("setup_pending"):
                    patch_applied_config(lambda applied: applied.setdefault("startup", {}).update(enabled=enabled))
            self.config.setdefault("startup", {})["enabled"] = enabled
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            self.log(f"Unable to save the sign-in startup choice: {exc}")

    def disable_startup(self):
        threading.Thread(target=self._startup_action, args=("disable",), daemon=True).start()

    def _startup_action(self, action):
        if action == "enable" and not self.configuration_ready():
            self.post_ui(self.open_setup)
            return
        code, stdout, stderr = self.startup.enable() if action == "enable" else self.startup.disable()
        if code:
            self.log(stderr or f"Startup {action} failed.")
            if action == "enable" and not frp_supervisor_processes():
                spawn_background("--supervisor")
                self.log("Service supervisor started for this session; sign-in registration failed.")
        else:
            self.persist_startup_choice(action == "enable")
            self.log(stdout or f"Startup {action} completed.")
        self.update_startup_text_async()

    def open_config_editor(self):
        if self.setup_window is None:
            self.open_setup()
        if self.setup_window.busy:
            return
        if self.config_editor_window is not None and self.config_editor_window.winfo_exists():
            self.config_editor_window.deiconify()
            self.config_editor_window.lift()
            self.config_editor_window.focus_force()
            return

        path = active_config_path()
        try:
            text = json.dumps(self.setup_window.candidate(), indent=2, ensure_ascii=False) + "\n"
        except (OSError, ValueError) as exc:
            messagebox.showerror("Configuration file", f"Could not read the configuration file: {exc}")
            return

        window = Toplevel(self.setup_window.window)
        self.config_editor_window = window
        window.title(f"Edit {path.name}")
        window.geometry("640x680")
        window.configure(bg=self.COLORS["bg"])
        window.transient(self.setup_window.window)
        window.protocol("WM_DELETE_WINDOW", self.close_config_editor)
        window.bind("<Escape>", lambda _event: self.close_config_editor())

        shell = Frame(window, bg=self.COLORS["bg"])
        shell.pack(fill=BOTH, expand=True, padx=16, pady=14)

        Label(
            shell,
            text=str(path),
            bg=self.COLORS["bg"],
            fg=self.COLORS["muted"],
            font=self.font_small,
            anchor="w",
        ).pack(fill=X, pady=(0, 8))

        text_frame = Frame(shell, bg=self.COLORS["panel"])
        text_frame.pack(fill=BOTH, expand=True, pady=(0, 10))
        scroll = Scrollbar(text_frame)
        scroll.pack(side=RIGHT, fill=Y)
        editor = Text(
            text_frame,
            wrap="none",
            font=self.font_mono,
            bg=self.COLORS["log_bg"],
            fg=self.COLORS["log_fg"],
            insertbackground=self.COLORS["text"],
            yscrollcommand=scroll.set,
            undo=True,
        )
        editor.pack(side=LEFT, fill=BOTH, expand=True)
        scroll.config(command=editor.yview)
        editor.insert("1.0", text)
        self.config_editor_text = editor

        actions = Frame(shell, bg=self.COLORS["bg"])
        actions.pack(fill=X)
        self._action_button(actions, "保存草稿", self.save_config_editor, "accent").pack(side=LEFT, padx=(0, 8))
        self._action_button(actions, "Cancel", self.close_config_editor, "secondary").pack(side=LEFT)

        window.grab_set()

    def close_config_editor(self):
        window = self.config_editor_window
        self.config_editor_window = None
        self.config_editor_text = None
        if window is not None and window.winfo_exists():
            try:
                window.grab_release()
            except TclError:
                pass
            window.destroy()
        if self.setup_window is not None and self.setup_window.window.winfo_exists():
            self.setup_window.window.grab_set()

    def save_config_editor(self):
        raw = self.config_editor_text.get("1.0", "end-1c")
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            messagebox.showerror("Configuration file", f"Invalid JSON: {exc}")
            return
        try:
            self.setup_window.validate_form_config(parsed)
            parsed["setup_pending"] = True
            save_config(parsed)
        except (ValueError, OSError) as exc:
            messagebox.showerror("Configuration file", str(exc))
            return
        self.config.clear()
        self.config.update(parsed)
        self.token_text.set(self.mask_token())
        self.config_path_text.set(f"Editing: {active_config_path()}")
        self.update_setup_status()
        self.log("Saved configuration file.")
        self.setup_window.load_form(parsed)
        self.close_config_editor()
        self.setup_window.append("高级配置已保存为草稿；检查并保存连接后应用到后台。")

    def reload_config_file(self):
        try:
            fresh = load_config()
            if self.setup_window is not None:
                self.setup_window.validate_form_config(fresh)
        except (OSError, ValueError) as exc:
            messagebox.showerror("Configuration file", f"Could not reload the configuration file: {exc}")
            return
        self.config.clear()
        self.config.update(fresh)
        if self.setup_window is not None:
            self.setup_window.load_form(fresh)
        self.update_setup_status()
        self.token_text.set(self.mask_token())
        self.log("Reloaded configuration from disk.")
        self.refresh_async()

    def mask_token(self):
        token = self.config.get("local_client", {}).get("token", "")
        if not token or token == "YOUR_TOKEN":
            return "Token: not configured"
        return f"Token: configured ({len(token)} chars)"

    def generate_token(self):
        token = secrets.token_urlsafe(32)
        self.config.setdefault("local_client", {})["token"] = token
        save_config(self.config)
        try:
            self.daemon.write_config()
        except ValueError as exc:
            self.log(f"Token saved, but frpc config was not written: {exc}")
        self.token_text.set(self.mask_token())
        self.log("Generated a new local token and saved frp-ui.config.json.")

    def apply_new_token(self, token):
        """The relay already runs `token`, so the old one cannot log in: switch every saved copy now
        (also the applied snapshot a draft would otherwise keep using) and restart the tunnel."""
        if not TOKEN_PATTERN.fullmatch(str(token or "")):
            raise ValueError("Token 格式无效。")
        with self.local_action_lock:
            config = load_config()
            stamp = time.time_ns()
            config.setdefault("local_client", {}).update(token=token, restart_requested_at=stamp)
            save_config(config)
            patch_applied_config(lambda applied: applied.setdefault("local_client", {}).update(
                token=token, restart_requested_at=stamp))
            self.config.clear()
            self.config.update(config)
            self.local_action_generation = getattr(self, "local_action_generation", 0) + 1
            self.local_tunnel_active = False
        self.token_text.set(self.mask_token())
        self.log("本机已改用新 Token，正在重连隧道和文件共享。")

        def restart():
            try:
                self.daemon.restart_tunnel_daemon()
            except Exception as exc:
                self.log(f"重启隧道失败：{exc}")
            finally:
                self.post_ui(self.update_local_text_async)
                self.refresh_async()
        threading.Thread(target=restart, daemon=True).start()

    def open_token_terminal(self, remote, token):
        """Apply a new token on the relay in a terminal where the user answers sudo themselves."""
        script = frps_token_script(token, remote.get("frps_config_path"), remote.get("service_name"))
        encoded = base64.b64encode(script.encode("utf-8")).decode("ascii")
        command, flags = server_terminal_command(remote, f"echo {encoded} | base64 -d | bash", "更换 FRP Token")
        subprocess.Popen(command, creationflags=flags)
        self.log("已打开服务器终端更换 Token；在终端中按提示输入 sudo 密码。")

    def update_local_text_async(self):
        if self.local_status_refreshing:
            return
        self.local_status_refreshing = True
        threading.Thread(target=self._update_local_text, daemon=True).start()

    def _update_local_text(self):
        if not self.configuration_ready():
            self.post_ui(lambda: self._apply_local_text("本机服务：等待连接设置；完成后才能启动隧道。"))
            return
        generation = getattr(self, "local_action_generation", 0)
        try:
            processes = self.daemon.process_snapshot()
            profile = self.daemon.active_profile(processes)
            managed_running = self.daemon.is_managed_running(processes)
            running = self.daemon.is_running(processes)
            if running and self.local_tunnel_active:
                state = "connected"
            elif managed_running:
                state = "starting"
            elif running:
                state = "external running"
            else:
                state = "stopped"
            port = profile.get("remote_port") or self.config.get("local_client", {}).get("remote_port") or "-"
            text = f"Local frpc: {state}    host: {socket.gethostname()}    remote port: {port}"
            if state != "connected":
                problem = frpc_login_problem(resolve_path(self.config.get("local_client", {}).get("log_path")
                                                          or r".\runtime\frpc-ui.log"))
                if problem:
                    text = f"Local frpc: 无法登录服务器    {problem}"
            self.post_ui(lambda: self.apply_client_snapshot(
                generation, getattr(self, "last_clients", []),
                self.local_tunnel_active and running, profile, running))
        except Exception as exc:
            text = f"Local frpc: error    host: {socket.gethostname()}    remote port: -"
            self.log(f"Local status check failed: {exc}")
        def apply():
            if generation == getattr(self, "local_action_generation", 0):
                self._apply_local_text(text)
            else:
                self.local_status_refreshing = False
        self.post_ui(apply)

    def _apply_local_text(self, text):
        self.local_text.set(text)
        self.local_status_refreshing = False

    def update_startup_text_async(self):
        threading.Thread(target=self._update_startup_text, daemon=True).start()

    def _update_startup_text(self):
        try:
            details = self.startup.details()
        except Exception as exc:
            details = {"status": "error", "restart": "unknown", "entry": self.startup.task_name()}
            self.log(f"Startup status check failed: {exc}")
        text = (
            f"frpc daemon at sign-in: {details['status']}    "
            f"restart after failure: {details['restart']}    task: {details['entry']}"
        )
        self.post_ui(lambda: self.startup_text.set(text))

    def open_selected_service(self):
        if not self.configuration_ready():
            self.open_setup()
            return
        item = self.client_list.selected()
        if not item:
            messagebox.showinfo("WFH", "请先选择一个服务。")
        elif item["service"] == "FILE":
            self.open_remote_share(item)
        elif item["service"] == "RDP":
            self.open_rdp()
        elif item["service"] == "SSH":
            self.open_ssh()

    def open_remote_share(self, item):
        """Mount another machine's share as a drive (once) and open it in Explorer."""
        share = item.get("label") or str(item["name"]).removeprefix("wfh-files-")
        if winfsp_installed():
            threading.Thread(target=self._mount_and_open, args=(share,), daemon=True).start()
            return
        if messagebox.askyesno(
                "打开远端共享",
                f"把 {share} 挂载成盘符需要 WinFsp（只需安装一次）。\n"
                "将通过 winget 安装 WinFsp，安装过程中会弹出管理员授权。\n\n现在安装吗？",
                parent=self.root):
            threading.Thread(target=self._install_winfsp_then_mount, args=(share,), daemon=True).start()

    def _install_winfsp_then_mount(self, share):
        self.log("正在安装 WinFsp（请在弹出的管理员授权中确认）…")
        if not shutil.which("winget"):
            self.log("找不到 winget，已打开 WinFsp 官方下载页，请手动安装后再双击共享。")
            os.startfile("https://winfsp.dev/rel/")
            return
        code, stdout, stderr = run_command(
            ["winget", "install", "--id", "WinFsp.WinFsp", "-e", "--silent",
             "--accept-package-agreements", "--accept-source-agreements"], timeout=900)
        if not winfsp_installed():
            detail = (stderr or stdout or f"winget exit code {code}").strip().splitlines()[-1:] or [""]
            self.log(f"WinFsp 安装未完成：{detail[0]}")
            self.post_ui(lambda: messagebox.showerror("WinFsp", f"WinFsp 安装未完成：{detail[0]}"))
            return
        self.log("WinFsp 已安装。")
        self._mount_and_open(share)

    def _mount_and_open(self, share):
        try:
            with self.local_action_lock:
                config = load_config()
                files = config.setdefault("files", {})
                mount = next((m for m in files.get("mounts") or [] if m.get("share_name") == share), None)
                changed = not files.get("auto_start", True)
                if mount is None:
                    mount = auto_mount_entry(files, share)
                    files.setdefault("mounts", []).append(mount)
                    changed = True
                files["auto_start"] = True
                if changed:
                    validate_files(config, PROJECT_DIR)
                    save_config(config)
                    self.post_ui(lambda: (self.config.clear(), self.config.update(config)))
        except (ValueError, OSError) as exc:
            message = f"无法挂载 {share}：{exc}"
            self.log(message)
            self.post_ui(lambda: messagebox.showerror("打开远端共享", message))
            return
        drive = mount["drive"] + "\\"
        if not os.path.exists(drive):
            self.log(f"正在把 {share} 挂载到 {mount['drive']}，后台应用配置约需十几秒…")
            if not frp_supervisor_processes():
                spawn_background("--supervisor")
            deadline = time.monotonic() + 90
            while not os.path.exists(drive) and time.monotonic() < deadline:
                time.sleep(1)
        if not os.path.exists(drive):
            message = (f"{share} 在 90 秒内没有挂载到 {mount['drive']}。"
                       f"请查看 runtime\\files\\mount-{mount['name']}.log，或在 Files 窗口查看状态。")
            self.log(message)
            self.post_ui(lambda: messagebox.showerror("打开远端共享", message))
            return
        os.startfile(drive)
        self.log(f"已打开远端共享 {share}（{mount['drive']}）。")

    def service_endpoint(self, item, title):
        """Public server and port of a service; None (with an error) when it has no port yet."""
        if not self.configuration_ready():
            self.open_setup()
            return None
        port = item.get("remote_port")
        if (not port or port == "-") and item.get("is_local"):
            port = self.saved_extra_port(item["name"])
        remote = self.config.get("remote_server", {})
        server = remote.get("public_ip") or remote.get("ssh_host")
        if not port or port == "-" or not server:
            messagebox.showerror(title, f"{item.get('label') or item['name']} 还没有分配远端端口，请等隧道连接后再试。")
            return None
        if str(item.get("status", "")).lower() not in {"online", "connected", "active", "running"}:
            self.log(f"{item.get('label') or item['name']} 当前显示未连接，仍尝试连接。")
        return server, int(port)

    def saved_extra_port(self, name):
        try:
            state = json.loads(self.daemon.state_path().read_text(encoding="utf-8"))
            return int(state.get("extra_ports", {}).get(name))
        except (OSError, ValueError, TypeError, AttributeError):
            return None

    def open_rdp(self):
        if not self.configuration_ready():
            self.open_setup()
            return
        item = self.client_list.selected()
        if not item or item["service"] != "RDP":
            messagebox.showinfo("RDP", "请先选择一个 RDP 服务。")
            return
        endpoint = self.service_endpoint(item, "RDP")
        if endpoint:
            server, port = endpoint
            subprocess.Popen(["mstsc", f"/v:{server}:{port}"])
            self.log(f"Opening Remote Desktop to {server}:{port} ({item.get('label') or item['name']}).")

    def open_ssh(self):
        if not self.configuration_ready():
            self.open_setup()
            return
        item = self.client_list.selected()
        if not item or item["service"] != "SSH":
            return
        name = item.get("label") or item["name"]
        if item.get("is_local") and not local_port_listening(item.get("local_port") or 22):
            self.log(f"本机 SSH 服务（端口 {item.get('local_port') or 22}）没有响应；SSH 由 WSL 提供时请确认 WSL 中的 ssh 已启动，"
                     "否则启动 Windows 的 OpenSSH SSH Server。")
        endpoint = self.service_endpoint(item, "SSH")
        if not endpoint:
            return
        server, port = endpoint
        threading.Thread(target=self._launch_ssh, args=(dict(item), name, server, port), daemon=True).start()

    def _launch_ssh(self, item, name, server, port):
        # Probing and resolving the WSL user may take a moment; keep them off the Tk thread.
        if not ssh_reachable(server, port, fresh=True):
            host = item.get("hostname") or name
            message = (f"{name} 的 SSH 没有响应：隧道已在服务器上注册（端口 {port}），"
                       f"但 {host} 上的 SSH 服务没有应答，通常是那台机器的 WSL 或 sshd 没有启动。\n\n"
                       f"请在 {host} 上启动 SSH 服务后再双击连接。")
            self.log(f"SSH to {server}:{port} ({name}) got no SSH banner; the far-end SSH service is down.")
            self.post_ui(lambda: messagebox.showerror("SSH", message))
            return
        user = resolve_ssh_user(self.config, item)
        try:
            command, flags = ssh_terminal_command(server, port, user, f"SSH {name}")
            subprocess.Popen(command, creationflags=flags)
        except (OSError, RuntimeError) as exc:
            message = f"无法打开终端：{exc}"
            self.post_ui(lambda: messagebox.showerror("SSH", message))
            return
        self.log(f"Opening SSH terminal to {user + '@' if user else ''}{server}:{port} ({name}).")

    def tick(self):
        self.tick_count += 1
        self.update_local_text_async()
        self.safe_after(1000, self.tick)


SSH_USER_PATTERN = re.compile(r"^[A-Za-z0-9._\\-]{1,64}$")


def valid_ssh_user(user):
    return bool(SSH_USER_PATTERN.match(user or ""))


WSL_USERS = {}


def local_ssh_banner(port, timeout=1.0):
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout) as connection:
            connection.settimeout(timeout)
            return connection.recv(256).decode("ascii", errors="replace").strip()
    except (OSError, ValueError):
        return ""


def wsl_default_user(config):
    """User of the configured WSL distribution, or of the default one ("" when WSL is unavailable)."""
    if os.name != "nt":
        return ""
    distribution = str(config.get("startup", {}).get("wsl_distribution") or "").strip()
    if distribution in WSL_USERS:
        return WSL_USERS[distribution]
    command = ["wsl.exe", *(["-d", distribution] if distribution else []), "--exec", "whoami"]
    try:
        code, stdout, _ = run_command(command, timeout=8)
    except (OSError, subprocess.SubprocessError):
        return ""
    user = stdout.strip().splitlines()[-1].strip() if code == 0 and stdout.strip() else ""
    user = user if valid_ssh_user(user) else ""
    if user:
        WSL_USERS[distribution] = user
    return user


def resolve_ssh_user(config, item):
    """Login for an SSH service without asking: this machine's ssh_users setting, the account the far end
    advertises, then WSL (local), then the Windows user."""
    name = item.get("name")
    configured = config.get("ssh_users", {}).get(name) or item.get("ssh_user")
    if configured and valid_ssh_user(str(configured)):
        return str(configured)
    if item.get("is_local"):
        local_ssh = next((p for p in config.get("extra_proxies", [])
                          if proxy_service_label(p.get("name"), p) == "SSH" and p.get("ssh_user")), None)
        if local_ssh and valid_ssh_user(str(local_ssh["ssh_user"])):
            return str(local_ssh["ssh_user"])
        # Port 22 answered by Linux (WSL) rather than Windows OpenSSH: log in as the WSL user.
        banner = local_ssh_banner(item.get("local_port") or 22)
        if banner and "windows" not in banner.lower():
            wsl_user = wsl_default_user(config)
            if wsl_user:
                return wsl_user
    user = os.environ.get("USERNAME") or ""
    return user if valid_ssh_user(user) else ""


def ssh_client_path():
    native = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "OpenSSH" / "ssh.exe"
    if native.is_file():
        return str(native)
    found = shutil.which("ssh")
    if not found:
        raise RuntimeError("找不到 ssh.exe。请在 Windows“可选功能”中安装 OpenSSH 客户端。")
    return found


def ssh_terminal_command(server, port, user, title):
    """Command and creation flags that open an interactive terminal already connecting over SSH."""
    if user and not valid_ssh_user(user):
        raise RuntimeError("invalid SSH user name")
    ssh = ssh_client_path()
    target = f"{user}@{server}" if user else str(server)
    terminal = shutil.which("wt")
    if terminal:
        # Windows Terminal keeps the tab open when ssh fails, so errors stay readable.
        return [terminal, "new-tab", "--title", title, ssh, "-p", str(int(port)), target], 0
    # Classic console: cmd /k keeps the window after ssh exits so its message is visible.
    flags = subprocess.CREATE_NEW_CONSOLE if os.name == "nt" else 0
    return ["cmd.exe", "/k", ssh, "-p", str(int(port)), target], flags


FRPC_LOGIN_FAILURES = (
    ("token in login doesn't match", "Token 与服务器不一致：在 Settings → 连接设置第一页填入服务器当前的 Token"),
    ("authorization failed", "服务器拒绝认证：检查 Token"),
)


def frpc_login_problem(log_path, tail_bytes=16384):
    """The newest login outcome in an frpc log, when it is a failure that only the user can fix."""
    try:
        with open(log_path, "rb") as stream:
            stream.seek(0, os.SEEK_END)
            stream.seek(max(0, stream.tell() - tail_bytes))
            text = stream.read().decode("utf-8", "replace")
    except OSError:
        return ""
    success = text.rfind("login to server success")
    for marker, message in FRPC_LOGIN_FAILURES:
        if text.rfind(marker) > success:
            return message
    return ""


TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{16,128}")
SSH_HOST_PATTERN = re.compile(r"[A-Za-z0-9._:\[\]-]+")


def frps_token_script(token, config_path="/etc/frp/frps.toml", service="frps"):
    """Shell run on the relay in an interactive SSH session: sudo asks for its password in that terminal,
    so WFH never handles the sudo password."""
    if not TOKEN_PATTERN.fullmatch(str(token or "")):
        raise ValueError("Token 只能包含字母、数字、- 和 _，长度 16–128。")
    path = shlex.quote(str(config_path or "/etc/frp/frps.toml"))
    unit = shlex.quote(str(service or "frps"))
    return "\n".join([
        f"f={path}",
        f'echo "将更新 $f 中的 auth.token 并重启 {service}。sudo 可能要求输入此账号的密码。"',
        'stamp=$(date +%Y%m%d%H%M%S)',
        'if sudo cp -p "$f" "$f.bak.$stamp"; then',
        "  if sudo grep -q '^auth\\.token' \"$f\"; then",
        f"    sudo sed -i 's|^auth\\.token *=.*|auth.token = \"{token}\"|' \"$f\"",
        "  else",
        f"    printf '\\nauth.method = \"token\"\\nauth.token = \"{token}\"\\n' | sudo tee -a \"$f\" >/dev/null",
        "  fi",
        f"  sudo systemctl restart {unit}; sleep 2",
        f"  if systemctl is-active --quiet {unit}; then",
        f'    echo; echo "完成：{service} 已使用新 Token 重启。回到 WFH 点击“服务器已更新，本机改用新 Token”。"',
        "  else",
        f'    echo; echo "{service} 未能启动。原配置备份在 $f.bak.$stamp，可用 sudo cp 还原后重启。"',
        "  fi",
        "else",
        '  echo; echo "未能修改服务器配置（sudo 失败或已取消），服务器未改动。"',
        "fi",
        'read -r -p "按回车关闭此窗口…" _ < /dev/tty',
    ]) + "\n"


def server_terminal_command(remote, remote_command, title):
    """A terminal with an interactive SSH session (-t) to the relay that runs remote_command."""
    host = str(remote.get("ssh_host") or "").strip()
    user = str(remote.get("ssh_user") or "").strip()
    if not SSH_HOST_PATTERN.fullmatch(host):
        raise ValueError("SSH 地址无效。")
    if user and not valid_ssh_user(user):
        raise ValueError("SSH 账号无效。")
    args = [ssh_client_path(), "-t", "-p", str(int(remote.get("ssh_port") or 22))]
    if str(remote.get("ssh_key") or "").strip():
        args += ["-i", str(remote["ssh_key"]).strip()]
    args += [f"{user}@{host}" if user else host, remote_command]
    terminal = shutil.which("wt")
    if terminal:
        return [terminal, "new-tab", "--title", title, *args], 0
    return ["cmd.exe", "/k", *args], subprocess.CREATE_NEW_CONSOLE if os.name == "nt" else 0


def local_port_listening(port, timeout=0.5):
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def installation_id():
    identity = os.path.normcase(str(PROJECT_DIR.resolve()))
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]


def service_mutex_name(role):
    return rf"Local\FRPWindowsUI{role}-{installation_id()}"


def run_daemon(config):
    def log(text):
        daemon_log(config, text)
        if sys.stdout is not None:
            print(time.strftime("%Y-%m-%d %H:%M:%S"), text, flush=True)

    mutex, already_running = acquire_windows_mutex(service_mutex_name("Daemon"))
    if already_running:
        close_windows_handle(mutex)
        log("Another frpc daemon instance is already running.")
        return

    try:
        daemon = FrpcDaemon(config, log)
        daemon.start()
        while True:
            time.sleep(60)
    finally:
        close_windows_handle(mutex)


def start_wsl_services(config):
    startup = config.get("startup", {})
    distribution = str(startup.get("wsl_distribution") or "").strip()
    services = startup.get("wsl_services") or []
    if not distribution or not services:
        return

    for service in services:
        service = str(service).strip()
        if not service:
            continue
        code, stdout, stderr = run_command(
            ["wsl.exe", "-d", distribution, "--exec", "systemctl", "start", service],
            timeout=30,
        )
        if code:
            daemon_log(
                config,
                f"Unable to start WSL service {service} in {distribution}: "
                f"{stderr or stdout or f'exit code {code}'}",
            )
        else:
            daemon_log(config, f"WSL service {service} in {distribution} is ready.")


def maintain_wsl_services(config):
    startup = config.get("startup", {})
    distribution = str(startup.get("wsl_distribution") or "").strip()
    if not distribution:
        return
    for service in startup.get("wsl_services", []):
        service = str(service).strip()
        if not service:
            continue
        code, _, _ = run_command(
            ["wsl.exe", "-d", distribution, "--exec", "systemctl", "is-active", "--quiet", service], timeout=15)
        if code:
            start_wsl_services({**config, "startup": {**startup, "wsl_services": [service]}})


class BackgroundController:
    """Find, stop and start the persistent background (supervisor, RDP/SSH daemon, file sharing)."""

    def __init__(self, config, log, wait=time.sleep):
        self.config = config
        self.log = log
        self.wait = wait

    def snapshot(self):
        return {"supervisor": process_ids(frp_supervisor_processes()),
                "daemon": process_ids(frp_daemon_processes()),
                "files": process_ids(frp_files_processes())}

    @staticmethod
    def describe(snapshot):
        labels = {"supervisor": "监督器", "daemon": "RDP/SSH 隧道", "files": "文件共享"}
        parts = [f"{labels[role]} pid {', '.join(map(str, pids))}" for role, pids in snapshot.items() if pids]
        return "；".join(parts) if parts else "后台未运行"

    def _wait_until(self, predicate, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            self.wait(0.5)
        return predicate()

    def _kill(self, pids, killer, errors):
        for pid in pids:
            error = killer.terminate_pid(pid, allow_elevation=False)
            if error:
                errors.append(error)

    def shutdown(self):
        """Stop every background component of this installation. Returns a list of errors."""
        errors = []
        killer = FrpcDaemon(self.config, self.log, run_monitor=False)
        # 1. Supervisor first, so it cannot resurrect the daemon or file sharing while they stop.
        if process_ids(frp_supervisor_processes()):
            request_background_quit()
            self.log("已请求后台监督器退出。")
            if not self._wait_until(lambda: not process_ids(frp_supervisor_processes()), 12):
                self.log("监督器未响应退出请求，停止登录任务并结束进程。")
                StartupManager(self.config).stop_task()
                self._kill(process_ids(frp_supervisor_processes()), killer, errors)
        # 2. File sharing: forced stop keeps the upload cache for the next start.
        if process_ids(frp_files_processes()):
            try:
                FileManager(self.config, PROJECT_DIR, application_command).stop(force=True)
            except (RuntimeError, OSError, ValueError) as exc:
                self.log(f"文件共享无法正常停止（{exc}），将直接结束。")
            if not self._wait_until(lambda: not process_ids(frp_files_processes()), 20):
                self._kill(process_ids(frp_files_processes()), killer, errors)
        # 3. RDP/SSH daemon and the frpc it manages.
        self._kill(process_ids(frp_daemon_processes()), killer, errors)
        self._kill(killer.managed_pids(), killer, errors)
        clear_background_request()
        remaining = self.snapshot()
        if any(remaining.values()):
            errors.append("仍在运行：" + self.describe(remaining))
        return errors

    def start(self):
        """Start the supervisor (it brings up the daemon and file sharing)."""
        startup = StartupManager(self.config)
        try:
            task_info = startup._task_info(startup.task_name()) if startup.is_supported() else None
        except RuntimeError:
            task_info = None
        if (task_info and str(task_info.get("state", "")).lower() != "disabled"
                and startup.task_matches_current_program(task_info)):
            code, stdout, stderr = startup.start_task()
            if code == 0:
                return "已通过登录任务启动后台。"
            self.log(stderr or stdout or "登录任务启动失败，改为直接启动后台。")
        process = spawn_background("--supervisor")
        return f"已启动后台监督器（pid {process.pid}）。"


class ServiceSupervisor:
    def __init__(self):
        self.last_dependencies = 0
        self.next_files_attempt = 0

    def tick(self, config):
        if config.get("setup_pending", False):
            return
        # Keep each subsystem independent: missing WinFsp must not stop RDP/SSH.
        if not frp_daemon_processes():
            spawn_background("--daemon")
            daemon_log(config, "RDP/SSH daemon started or recovered.")
        now = time.monotonic()
        if now - self.last_dependencies >= 30:
            self.last_dependencies = now
            maintain_wsl_services(config)
        settings = config.get("files", {})
        configured = bool(settings.get("shares") or settings.get("mounts"))
        desired = configured and settings.get("auto_start", True)
        manager = FileManager(config, PROJECT_DIR, application_command)
        if manager.is_running():
            status = manager.status()
            changed = status.get("config_signature") != file_settings_signature(config)
            if (not desired or changed) and status.get("state") != "draining":
                manager.stop()
                daemon_log(config, "Draining file services before applying saved configuration.")
        elif desired and now >= self.next_files_attempt:
            self.next_files_attempt = now + 15
            try:
                manager.start()
                daemon_log(config, "File-sharing daemon started or recovered.")
            except (ValueError, OSError, RuntimeError) as exc:
                daemon_log(config, f"File services will retry: {exc}")


def run_supervisor(config):
    mutex, already_running = acquire_windows_mutex(service_mutex_name("Supervisor"))
    if already_running:
        close_windows_handle(mutex)
        return

    started = time.time()
    try:
        supervisor = ServiceSupervisor()
        while True:
            if background_quit_requested(started):
                # Exit 0 so the sign-in task treats this as a normal stop, not a failure to restart.
                daemon_log(config, "Service supervisor exiting on request (quit/restart from WFH).")
                return
            try:
                config = load_background_config()
                supervisor.tick(config)
            except Exception as exc:
                daemon_log(config, f"Service supervisor will retry: {exc}")
            for _ in range(5):
                if background_quit_requested(started):
                    break
                time.sleep(1)
    finally:
        close_windows_handle(mutex)


def run_check(config, check_auto_port=False):
    if check_auto_port:
        config = json.loads(json.dumps(config))
        local = config.setdefault("local_client", {})
        local["auto_allocate_remote_port"] = True
        local["remote_port_range"] = local.get("remote_port_range") or [63380, 63390]
        local["remote_port"] = None

    print("Config: OK")

    remote = RemoteServer(config)
    status = remote.status()
    print(
        "Remote: "
        f"user={status.get('ssh_user') or '-'} "
        f"host={status.get('hostname') or '-'} "
        f"public_ip={status.get('public_ip') or '-'} "
        f"frps={status.get('service') or 'unknown'}"
    )
    if status.get("error"):
        print(f"Remote warning: {status['error']}")

    can_control, control_error = remote.can_control_service()
    print(f"Remote service status command: {'OK' if can_control else 'unavailable'}")
    if control_error:
        print(f"Remote control warning: {control_error}")

    startup = StartupManager(config)
    startup_details = startup.details()
    print(
        "frpc daemon at sign-in: "
        f"{startup_details['status']} "
        f"restart_after_failure={startup_details['restart']} "
        f"task={startup_details['entry']}"
    )
    daemon_pids = [int(item["ProcessId"]) for item in frp_daemon_processes() if item.get("ProcessId")]
    print(f"Daemon: {'running' if daemon_pids else 'stopped'} pids={daemon_pids}")
    print(f"Token: {'configured' if config.get('local_client', {}).get('token') not in ('', 'YOUR_TOKEN') else 'not configured'}")
    local = validated_local_client(config)
    if local["auto_allocate_remote_port"]:
        start, end = local["remote_port_range"]
        try:
            used = remote.used_ports(start, end)
            free = next((port for port in range(start, end + 1) if port not in used), None)
            print(f"Remote port pool: {start}-{end} used={sorted(used)} next={free if free else 'none'}")
        except RuntimeError as exc:
            print(f"Remote port pool: unavailable, {exc}")
            return 1

    daemon = FrpcDaemon(config, print, persist_allocations=False, run_monitor=False)
    try:
        if local["auto_allocate_remote_port"] and local["remote_port"] is None:
            daemon.allocate_remote_port()
        config_path = daemon.write_config()
    except ValueError as exc:
        print(f"Local frpc config: invalid, {exc}")
        return 1
    print(f"Local frpc config: {config_path}")

    frpc_path = resolve_path(validated_local_client(config)["frpc_path"])
    if frpc_path.exists():
        code, stdout, stderr = run_command([str(frpc_path), "verify", "-c", str(config_path)], timeout=10)
        if code:
            print(stderr or stdout or "frpc verify failed")
            return code
        print(stdout or "frpc verify: OK")
    else:
        print(f"frpc verify: skipped, frpc.exe not found at {frpc_path}")

    return 0


def main():
    parser = argparse.ArgumentParser(description="FRP Windows UI and local frpc daemon")
    parser.add_argument("--daemon", action="store_true", help="run only the local frpc auto-restart daemon")
    parser.add_argument("--supervisor", action="store_true", help="supervise and restart the local frpc daemon")
    parser.add_argument("--check", action="store_true", help="validate config, SSH status, startup entry, and frpc config")
    parser.add_argument("--check-auto-port", action="store_true", help="validate remote port auto-allocation")
    parser.add_argument("--smoke-test", action="store_true", help="open the UI briefly, then close it automatically")
    parser.add_argument("--after-pid", type=int, metavar="PID", help=argparse.SUPPRESS)
    parser.add_argument("--files-daemon", action="store_true", help="run private WebDAV shares and mounts")
    parser.add_argument("--files-start", action="store_true", help="start file sharing in the background")
    parser.add_argument("--files-stop", action="store_true", help="drain uploads and stop file sharing")
    parser.add_argument("--force", action="store_true", help="with --files-stop: stop without waiting for uploads; preserve cache")
    parser.add_argument("--files-status", action="store_true", help="show file sharing status")
    parser.add_argument("--files-check", action="store_true", help="check dependencies and generated file tunnel config")
    args = parser.parse_args()
    if args.after_pid:
        # Restart: the previous UI must leave the single-instance registry first.
        wait_for_process_exit(args.after_pid)

    background = args.supervisor or args.daemon or args.files_daemon
    control = any((args.check, args.check_auto_port, args.files_start, args.files_stop,
                   args.files_status, args.files_check))
    role = ("supervisor" if args.supervisor else "daemon" if args.daemon else
            "files" if args.files_daemon else f"control-{os.getpid()}" if control else "ui")
    try:
        with InstanceSession(PROJECT_DIR, role):
            return run_application(args, parser)
    except InstanceBusy as exc:
        if not background and not control:
            try:
                open_existing_session(exc.records)
            except (RuntimeError, OSError, psutil.Error) as error:
                messagebox.showerror("WFH", f"无法打开正在运行的 WFH 界面：{error}")
        elif control:
            parser.exit(1, str(exc) + "\n")


def run_application(args, parser):
    config = load_config()
    if not any((args.smoke_test, args.check, args.check_auto_port, args.files_status, args.files_check)):
        config = initialize_service_defaults(config)
    if args.daemon or args.files_daemon or args.supervisor:
        # Daemons keep running the last applied configuration while a draft is pending.
        ensure_applied_snapshot()
        config = load_background_config()
    if config.get("setup_pending") and (args.daemon or args.files_daemon):
        return
    if any((args.files_daemon, args.files_start, args.files_stop, args.files_status, args.files_check)):
        manager = FileManager(config, PROJECT_DIR, application_command)
        try:
            if args.files_daemon:
                manager.run()
            elif args.files_start:
                config.setdefault("files", {})["auto_start"] = True
                save_config(config)
                code, _, error = StartupManager(config).enable()
                if code:
                    raise RuntimeError(error or "Unable to register the service supervisor")
                print(manager.start())
            elif args.files_stop:
                config.setdefault("files", {})["auto_start"] = False
                save_config(config)
                print(manager.stop(force=args.force))
            elif args.files_status:
                print(json.dumps(manager.status(), indent=2))
            else:
                if manager.is_running():
                    raise ValueError("Stop file sharing before checking configuration")
                manager.prepare()
                print("File sharing dependencies and FRP configuration: OK")
        except (ValueError, RuntimeError, OSError) as exc:
            parser.exit(1, f"File sharing: {exc}\n")
        return
    if args.check or args.check_auto_port:
        raise SystemExit(run_check(config, check_auto_port=args.check_auto_port))
    if args.supervisor:
        run_supervisor(config)
        return
    if args.daemon:
        run_daemon(config)
        return

    ui_mutex = None
    if not args.smoke_test:
        ui_mutex, already_running = acquire_windows_mutex(service_mutex_name("UI"))
        if already_running:
            close_windows_handle(ui_mutex)
            session = InstanceSession(PROJECT_DIR, "ui")
            with session.locked():
                records = [record for record in session.records() if record["pid"] != os.getpid()]
            open_existing_session(records)
            return

    try:
        root = Tk()
        FrpUi(root, config, smoke_test=args.smoke_test)
        root.mainloop()
    finally:
        close_windows_handle(ui_mutex)


if __name__ == "__main__":
    main()
