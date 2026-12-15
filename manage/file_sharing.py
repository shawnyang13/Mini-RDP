"""Private WebDAV shares and drive mounts over an independent FRP tunnel."""

import base64
import ctypes
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
import urllib.request
from pathlib import Path


def text(value):
    return json.dumps(str(value), ensure_ascii=False).replace("\x7f", "\\u007f")


def atomic_write(path, content, attempts=10, delay=0.05):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    try:
        temporary.write_text(content, encoding="utf-8")
        # Windows refuses the replace while a reader (UI/supervisor polling) holds the target open.
        for attempt in range(attempts):
            try:
                os.replace(temporary, path)
                break
            except PermissionError:
                if attempt == attempts - 1:
                    raise
                time.sleep(delay * (attempt + 1))
    finally:
        temporary.unlink(missing_ok=True)


def required(item, key):
    value = item.get(key)
    if not isinstance(value, str) or not value.strip() or value.startswith("YOUR_"):
        raise ValueError(f"{key} must be configured")
    if any(ord(char) < 32 for char in value):
        raise ValueError(f"{key} cannot contain control characters")
    return value


def port(value, label):
    if isinstance(value, bool) or not isinstance(value, int) or not 1024 <= value <= 65535:
        raise ValueError(f"{label} must be an integer from 1024 to 65535")
    return value


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", value):
        raise ValueError("name must use 1-48 lowercase letters, digits, hyphens or underscores")
    return value


def derived_credentials(token, share_name):
    """Per-share WebDAV password and tunnel key, computable by every machine that holds the FRP token."""
    key = str(token).encode("utf-8")

    def part(label):
        digest = hmac.new(key, f"wfh-files/v1/{label}/{share_name}".encode("utf-8"), hashlib.sha256).digest()
        return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return {"username": "wfh", "password": part("password"), "secret_key": part("secret")}


def credential_mode(item):
    """Entries default to token-derived credentials; old entries with explicit secrets stay manual."""
    mode = item.get("credentials")
    if mode is None:
        # Any stored secret marks a legacy hand-configured entry; it is validated as such.
        mode = "manual" if any(key in item for key in ("password", "secret_key")) else "derived"
    if mode not in {"derived", "manual"}:
        raise ValueError('credentials must be "derived" or "manual"')
    return mode


def migrate_to_derived_credentials(config):
    """Switch existing shares and mounts to token-derived credentials. Returns True when changed."""
    changed = False
    files = config.get("files")
    if not isinstance(files, dict):
        return False
    for role in ("shares", "mounts"):
        for item in files.get(role) or []:
            if isinstance(item, dict) and "credentials" not in item:
                for key in ("password", "secret_key", "username"):
                    item.pop(key, None)
                item["credentials"] = "derived"
                changed = True
    return changed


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


def free_drive(used, exists=None):
    exists = exists or os.path.exists
    for letter in "ZYXWVUTSRQPONMLKJIHGFED":
        drive = f"{letter}:"
        if drive not in used and not exists(drive + "\\"):
            return drive
    raise ValueError("No free drive letter from D: to Z:")


def auto_mount_entry(files, share_name, exists=None):
    """A mount for a remote share with a free drive letter and local port, using derived credentials."""
    identifier(share_name)
    entries = (files.get("shares") or []) + (files.get("mounts") or [])
    names = {item.get("name") for item in entries}
    base = (share_name[:40] + "-remote")
    name, suffix = base, 2
    while name in names:
        name, suffix = f"{base[:44]}-{suffix}", suffix + 1
    ports = {item.get("port", item.get("bind_port")) for item in entries}
    bind_port = next(number for number in range(18780, 19000) if number not in ports)
    drive = free_drive({str(item.get("drive", "")).upper() for item in files.get("mounts") or []}, exists)
    return {"name": name, "share_name": share_name, "bind_port": bind_port, "drive": drive,
            "credentials": "derived", "fallback_timeout_ms": 1000, "read_only": False}


def validate_files(config, root):
    files = config.get("files", {})
    if not isinstance(files, dict):
        raise ValueError("files must be an object")
    result = {"rclone_path": files.get("rclone_path", r".\tools\rclone.exe"),
              "auto_start": files.get("auto_start", True), "shares": [], "mounts": []}
    if not isinstance(result["auto_start"], bool):
        raise ValueError("files.auto_start must be a boolean")
    names, ports, drives = set(), set(), set()
    for role in ("shares", "mounts"):
        entries = files.get(role, [])
        if not isinstance(entries, list):
            raise ValueError(f"files.{role} must be a list")
        for index, original in enumerate(entries):
            try:
                if not isinstance(original, dict):
                    raise ValueError("entry must be an object")
                item = dict(original)
                name = identifier(item.get("name"))
                if name in names:
                    raise ValueError("duplicate name")
                names.add(name)
                if credential_mode(item) == "derived":
                    share_name = name if role == "shares" else identifier(item.get("share_name"))
                    item.update(derived_credentials(required(config.get("local_client", {}), "token"), share_name))
                for key in ("secret_key", "username", "password"):
                    required(item, key)
                if ":" in item["username"]:
                    raise ValueError("username cannot contain a colon")
                item.setdefault("read_only", False)
                if not isinstance(item["read_only"], bool):
                    raise ValueError("read_only must be a boolean")
                key = "port" if role == "shares" else "bind_port"
                number = port(item.get(key), key)
                if number in ports:
                    raise ValueError("duplicate local port")
                ports.add(number)
                if role == "shares":
                    folder = Path(required(item, "path"))
                    if not folder.is_absolute() or (not folder.is_dir() and not item.get("create_directory", False)):
                        raise ValueError("path must be an existing absolute local directory")
                    item["path"] = str(folder.resolve())
                    # Never expose this application's credentials or upload cache.
                    runtime = (Path(root) / "runtime" / "files").resolve()
                    private = (Path(root) / "config").resolve()
                    for protected in (runtime, private):
                        if protected.is_relative_to(folder.resolve()) or folder.resolve().is_relative_to(protected):
                            raise ValueError("shared directory overlaps application config or file runtime")
                else:
                    identifier(item.get("share_name"))
                    drive = required(item, "drive").upper()
                    if not re.fullmatch(r"[D-Z]:", drive) or drive in drives:
                        raise ValueError("drive must be a unique drive letter from D: to Z:")
                    drives.add(drive)
                    item["drive"] = drive
                    timeout = item.setdefault("fallback_timeout_ms", 1000)
                    if isinstance(timeout, bool) or not isinstance(timeout, int) or not 100 <= timeout <= 30000:
                        raise ValueError("fallback_timeout_ms must be between 100 and 30000")
                result[role].append(item)
            except ValueError as exc:
                raise ValueError(f"files.{role}[{index}]: {exc}") from exc
    return result


def settings_signature(config):
    settings = dict(config.get("files", {}))
    settings.pop("auto_start", None)
    local = config.get("local_client", {})
    settings["connection"] = {key: local.get(key) for key in ("server_addr", "server_port", "token", "frpc_path")}
    return hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()


def frpc_config(config, files, log_path):
    local = config.get("local_client", {})
    server = required(local, "server_addr")
    token = required(local, "token")
    server_port = local.get("server_port", 7000)
    if isinstance(server_port, bool) or not isinstance(server_port, int) or not 1 <= server_port <= 65535:
        raise ValueError("local_client.server_port must be between 1 and 65535")
    output = [f"serverAddr = {text(server)}", f"serverPort = {server_port}",
              'auth.method = "token"', f"auth.token = {text(token)}",
              "loginFailExit = false", "transport.tls.enable = true",
              f"log.to = {text(log_path)}", 'log.level = "info"', "log.maxDays = 7"]
    for item in files["shares"]:
        for kind in ("stcp", "xtcp"):
            output += ["", "[[proxies]]", f'name = "wfh-files-{item["name"]}-{kind}"',
                       f'type = "{kind}"', f'secretKey = {text(item["secret_key"])}',
                       'localIP = "127.0.0.1"', f'localPort = {item["port"]}',
                       "transport.useEncryption = true"]
    for item in files["mounts"]:
        for kind in ("stcp", "xtcp"):
            output += ["", "[[visitors]]", f'name = "wfh-mount-{item["name"]}-{kind}"',
                       f'type = "{kind}"', f'serverName = "wfh-files-{item["share_name"]}-{kind}"',
                       f'secretKey = {text(item["secret_key"])}', 'bindAddr = "127.0.0.1"',
                       f'bindPort = {item["bind_port"] if kind == "xtcp" else -1}',
                       "transport.useEncryption = true"]
            if kind == "xtcp":
                output += ['protocol = "quic"', "keepTunnelOpen = true",
                           f'fallbackTo = "wfh-mount-{item["name"]}-stcp"',
                           f'fallbackTimeoutMs = {item["fallback_timeout_ms"]}']
    return "\n".join(output) + "\n"


def clean_env():
    # Do not inherit user rclone flags, credentials, proxies or remote definitions.
    return {key: value for key, value in os.environ.items()
            if not key.upper().startswith("RCLONE_")
            and key.upper() not in {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"}}


def hidden_run(command, **kwargs):
    return subprocess.run(command, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                          encoding="utf-8", errors="replace", capture_output=True, timeout=30, **kwargs)


def obscure(executable, password):
    result = hidden_run([executable, "obscure", "-"], input=password + "\n", env=clean_env())
    if result.returncode:
        raise RuntimeError("rclone could not prepare WebDAV credentials")
    return result.stdout.strip()


def share_command(executable, item, runtime):
    env = clean_env()
    env.update(RCLONE_USER=item["username"], RCLONE_PASS=item["password"])
    command = [executable, "serve", "webdav", item["path"], "--config=",
               "--addr", f'127.0.0.1:{item["port"]}', "--dir-cache-time", "2s",
               "--log-file", str(runtime / f'share-{item["name"]}.log'), "--log-level", "INFO",
               "--log-file-max-size", "10M", "--log-file-max-backups", "3"]
    if item["read_only"]:
        command.append("--read-only")
    return command, env


def mount_command(executable, item, runtime, obscured, rc_port, rc_password, server):
    # Keep a stable remote name; isolate caches when the destination changes.
    identity = hashlib.sha256(f'{server}/{item["share_name"]}/{item["username"]}'.encode()).hexdigest()[:16]
    env = clean_env()
    env.update(RCLONE_CONFIG_WFH_TYPE="webdav", RCLONE_CONFIG_WFH_VENDOR="rclone",
               RCLONE_CONFIG_WFH_URL=f'http://127.0.0.1:{item["bind_port"]}/',
               RCLONE_CONFIG_WFH_USER=item["username"], RCLONE_CONFIG_WFH_PASS=obscured,
               RCLONE_RC_USER="wfh", RCLONE_RC_PASS=rc_password)
    command = [executable, "mount", "wfh:", item["drive"], "--config=",
               "--network-mode", "--volname", f'WFH-{item["name"]}',
               "--vfs-cache-mode", "writes", "--vfs-write-back", "1s",
               "--cache-dir", str(runtime / "cache" / item["name"] / identity),
               "--dir-cache-time", "5s", "--poll-interval", "0",
               "--rc", "--rc-addr", f"127.0.0.1:{rc_port}",
               "--log-file", str(runtime / f'mount-{item["name"]}.log'), "--log-level", "INFO",
               "--log-file-max-size", "10M", "--log-file-max-backups", "3"]
    if item["read_only"]:
        command.append("--read-only")
    return command, env


def rc_call(number, password, endpoint):
    request = urllib.request.Request(f"http://127.0.0.1:{number}/{endpoint}", data=b"{}",
                                     headers={"Content-Type": "application/json"})
    request.add_header("Authorization", "Basic " + base64.b64encode(f"wfh:{password}".encode()).decode())
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(request, timeout=2) as response:
        return json.load(response)


def pending_writes(stats):
    cache = stats.get("diskCache")
    if not isinstance(cache, dict):
        return True
    # Top-level inUse is the VFS reference count, not a count of open files.
    return bool(cache.get("uploadsQueued", 0)
                or cache.get("uploadsInProgress", 0) or cache.get("erroredFiles", 0))


class WindowsJob:
    """Only this daemon's child processes are killed when its handle closes."""

    def __init__(self):
        from ctypes import wintypes

        class Limits(ctypes.Structure):
            _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64),
                        ("flags", wintypes.DWORD), ("min_ws", ctypes.c_size_t),
                        ("max_ws", ctypes.c_size_t), ("active", wintypes.DWORD),
                        ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD),
                        ("scheduling", wintypes.DWORD)]

        class Extended(ctypes.Structure):
            _fields_ = [("limits", Limits), ("io", ctypes.c_uint64 * 6),
                        ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
                        ("peak_process", ctypes.c_size_t), ("peak_job", ctypes.c_size_t)]

        self.api = ctypes.WinDLL("kernel32", use_last_error=True)
        self.api.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        self.api.CreateJobObjectW.restype = ctypes.c_void_p
        self.api.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        self.api.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        self.api.CloseHandle.argtypes = [ctypes.c_void_p]
        self.handle = self.api.CreateJobObjectW(None, None)
        settings = Extended()
        settings.limits.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.handle or not self.api.SetInformationJobObject(self.handle, 9, ctypes.byref(settings), ctypes.sizeof(settings)):
            self.close()
            raise ctypes.WinError(ctypes.get_last_error())

    def assign(self, process):
        if not self.api.AssignProcessToJobObject(self.handle, int(process._handle)):
            process.terminate()
            process.wait(timeout=5)
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self):
        if self.handle:
            self.api.CloseHandle(self.handle)
            self.handle = None


class InstanceLock:
    def __init__(self, root):
        if os.name != "nt":
            raise RuntimeError("File sharing management currently requires Windows")
        name = hashlib.sha256(str(Path(root).resolve()).lower().encode()).hexdigest()[:24]
        self.api = ctypes.WinDLL("kernel32", use_last_error=True)
        self.api.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        self.api.CreateMutexW.restype = ctypes.c_void_p
        self.api.CloseHandle.argtypes = [ctypes.c_void_p]
        self.handle = self.api.CreateMutexW(None, False, "Local\\WFHFiles-" + name)
        self.existing = ctypes.get_last_error() == 183
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self):
        if self.handle:
            self.api.CloseHandle(self.handle)
            self.handle = None


class FileManager:
    def __init__(self, config, root, application_command):
        self.config = config
        self.root = Path(root)
        self.runtime = self.root / "runtime" / "files"
        self.application_command = application_command

    def status(self):
        try:
            status = json.loads((self.runtime / "status.json").read_text(encoding="utf-8"))
            if time.time() - status.get("updated", 0) > 15 and status.get("state") not in {"stopped", "error"}:
                return {"state": "unavailable", "message": "Background process is not responding"}
            return status
        except (OSError, ValueError, TypeError):
            return {"state": "stopped", "message": "Not started"}

    def is_running(self):
        lock = InstanceLock(self.root)
        try:
            return lock.existing
        finally:
            lock.close()

    def executable(self, value):
        value = str(value)
        path = Path(value)
        if not path.is_absolute():
            path = self.root / path
        if path.is_file():
            return str(path.resolve())
        found = shutil.which(value)
        if found:
            return found
        raise ValueError(f"Executable not found: {value}. Run deploy/install-files-tools.ps1 or configure its path.")

    def prepare(self):
        files = validate_files(self.config, self.root)
        for share in files["shares"]:
            if share.get("create_directory", False):
                folder = Path(share["path"])
                if not Path(folder.anchor).is_dir():
                    raise ValueError(f"Share drive is unavailable: {folder.anchor}; edit the share path in Shared folders")
                folder.mkdir(parents=True, exist_ok=True)
        if not files["shares"] and not files["mounts"]:
            raise ValueError("Add a shared folder or remote mount first")
        rclone = self.executable(files["rclone_path"])
        frpc = self.executable(self.config.get("local_client", {}).get("frpc_path", r"C:\Program Files\frp\frpc.exe"))
        content = frpc_config(self.config, files, self.runtime / "frpc.log")
        if files["mounts"]:
            if not winfsp_installed():
                raise ValueError("Install WinFsp on this computer before mounting a drive")
            for item in files["mounts"]:
                if os.path.exists(item["drive"] + "\\"):
                    raise ValueError(f'Drive {item["drive"]} is already in use')
        for item in files["shares"] + files["mounts"]:
            number = item.get("port", item.get("bind_port"))
            with socket.socket() as probe:
                if os.name == "nt":
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                try:
                    probe.bind(("127.0.0.1", number))
                except OSError as exc:
                    raise ValueError(f"Local port {number} is already in use") from exc
        self.runtime.mkdir(parents=True, exist_ok=True)
        # Generated files contain FRP secrets; limit access before creating them.
        if os.name == "nt":
            who = hidden_run(["whoami", "/user", "/fo", "csv", "/nh"])
            match = re.search(r"S-1-5-[\d-]+", who.stdout)
            if who.returncode or not match:
                raise RuntimeError("Unable to determine current Windows user")
            acl = hidden_run(["icacls", str(self.runtime), "/inheritance:r", "/grant:r",
                              f"*{match.group(0)}:(OI)(CI)F", "*S-1-5-18:(OI)(CI)F"])
            if acl.returncode:
                raise RuntimeError("Unable to protect file-sharing runtime directory")
        path = self.runtime / "frpc.toml"
        atomic_write(path, content)
        result = hidden_run([frpc, "verify", "-c", str(path)])
        if result.returncode:
            raise ValueError("frpc rejected the generated file-sharing configuration; check the FRP version")
        return files, rclone, frpc, path

    def start(self):
        if self.is_running():
            return "File sharing is already running"
        self.prepare()
        environment = os.environ.copy()
        # A one-file child must unpack its own bundle; the launching UI's _MEI dir vanishes on exit.
        environment["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        creationflags = 0
        if os.name == "nt":
            creationflags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        process = subprocess.Popen(self.application_command("--files-daemon"), cwd=str(self.root),
                                   env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, close_fds=True, creationflags=creationflags)
        threading.Thread(target=process.wait, daemon=True).start()
        return f"File sharing starting (PID {process.pid})"

    def stop(self, force=False):
        status = self.status()
        if not self.is_running():
            return "File sharing is stopped"
        if not status.get("run_id"):
            raise RuntimeError("Still starting; retry Stop after initialization")
        atomic_write(self.runtime / "stop.json", json.dumps({"run_id": status["run_id"], "force": force}))
        return "Stop requested. Close files; waiting for pending uploads before unmounting."

    def run(self):
        lock = InstanceLock(self.root)
        if lock.existing:
            lock.close()
            return
        children, job = [], None
        run_id = secrets.token_hex(16)
        state, message = "starting", "Preparing file sharing"

        def report():
            try:
                write_status()
            except OSError:
                # A transient status write failure must not tear down running shares and mounts.
                if state in ("starting", "stopped", "error"):
                    raise

        def write_status():
            atomic_write(self.runtime / "status.json", json.dumps({
                "run_id": run_id, "pid": os.getpid(), "updated": time.time(),
                "config_signature": settings_signature(self.config),
                "state": state, "message": message,
                "children": [{"name": c["name"], "pid": c["process"].pid if c.get("process") else None,
                              "running": bool(c.get("process") and c["process"].poll() is None)}
                             for c in children]}, ensure_ascii=False))

        def spawn(child):
            process = subprocess.Popen(child["command"], env=child["env"], cwd=str(self.root),
                                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
            job.assign(process)
            child["process"] = process
            child["started"] = time.monotonic()

        try:
            report()
            files, rclone, frpc, config_path = self.prepare()
            job = WindowsJob()
            for item in files["shares"]:
                command, env = share_command(rclone, item, self.runtime)
                children.append({"name": "share:" + item["name"], "command": command, "env": env})
            children.append({"name": "tunnel", "command": [frpc, "-c", str(config_path)], "env": clean_env()})
            reserved = {i.get("port", i.get("bind_port")) for i in files["shares"] + files["mounts"]}
            for item in files["mounts"]:
                while True:
                    with socket.socket() as probe:
                        probe.bind(("127.0.0.1", 0))
                        rc_port = probe.getsockname()[1]
                    if rc_port not in reserved:
                        reserved.add(rc_port)
                        break
                password = secrets.token_urlsafe(32)
                server = self.config["local_client"]
                command, env = mount_command(rclone, item, self.runtime, obscure(rclone, item["password"]),
                                             rc_port, password, f'{server["server_addr"]}:{server.get("server_port", 7000)}')
                children.append({"name": "mount:" + item["name"], "command": command, "env": env,
                                 "rc_port": rc_port, "rc_password": password})
            for child in children:
                spawn(child)
            idle_checks = 0
            while True:
                stopping = False
                force = False
                try:
                    request = json.loads((self.runtime / "stop.json").read_text())
                    stopping = request["run_id"] == run_id
                    force = stopping and request.get("force", False)
                except (OSError, ValueError, KeyError):
                    pass
                state, message = "running", "Processes running; XTCP preferred with STCP fallback"
                for child in children:
                    if child["process"].poll() is not None:
                        state, message = "retrying", f'{child["name"]} exited; see its log in runtime/files'
                        if time.monotonic() - child["started"] >= 5:
                            spawn(child)
                if stopping:
                    if force:
                        break
                    state, message = "draining", "Close open files; waiting for uploads and mount readiness"
                    ready = True
                    for child in children:
                        if "rc_port" in child:
                            try:
                                stats = rc_call(child["rc_port"], child["rc_password"], "vfs/stats")
                                ready = ready and not pending_writes(stats)
                            except (OSError, ValueError):
                                ready = False
                    idle_checks = idle_checks + 1 if ready else 0
                    if idle_checks >= 3:
                        for child in children:
                            if "rc_port" in child:
                                rc_call(child["rc_port"], child["rc_password"], "core/quit")
                                child["process"].wait(timeout=10)
                        break
                report()
                time.sleep(2)
            state, message = "stopped", "File sharing stopped; upload cache preserved"
        except Exception as exc:
            # Never include command lines or environment variables in status.
            state, message = "error", str(exc)
        finally:
            if job:
                job.close()
            for child in children:
                process = child.get("process")
                if process:
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)
            try:
                report()
            finally:
                lock.close()
