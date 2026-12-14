"""Password fallback for SSH; secrets live in Windows Credential Manager, not JSON."""
import base64
import ctypes
import hashlib
import os
import threading
import time
from ctypes import wintypes
from pathlib import Path

import paramiko


class Credential(ctypes.Structure):
    _fields_ = [("Flags", wintypes.DWORD), ("Type", wintypes.DWORD),
                ("TargetName", wintypes.LPWSTR), ("Comment", wintypes.LPWSTR),
                ("LastWritten", wintypes.FILETIME), ("CredentialBlobSize", wintypes.DWORD),
                ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
                ("Persist", wintypes.DWORD), ("AttributeCount", wintypes.DWORD),
                ("Attributes", ctypes.c_void_p), ("TargetAlias", wintypes.LPWSTR),
                ("UserName", wintypes.LPWSTR)]


class PasswordStore:
    def api(self):
        api = ctypes.WinDLL("advapi32", use_last_error=True)
        api.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                  ctypes.POINTER(ctypes.POINTER(Credential))]
        api.CredReadW.restype = wintypes.BOOL
        api.CredWriteW.argtypes = [ctypes.POINTER(Credential), wintypes.DWORD]
        api.CredWriteW.restype = wintypes.BOOL
        api.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        api.CredDeleteW.restype = wintypes.BOOL
        api.CredFree.argtypes = [ctypes.c_void_p]
        api.CredFree.restype = None
        return api

    def read(self, target):
        if os.name != "nt":
            return None
        api = self.api()
        value = ctypes.POINTER(Credential)()
        if not api.CredReadW(target, 1, 0, ctypes.byref(value)):
            if ctypes.get_last_error() == 1168:  # ERROR_NOT_FOUND
                return None
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return ctypes.string_at(value.contents.CredentialBlob,
                                    value.contents.CredentialBlobSize).decode("utf-16-le")
        finally:
            api.CredFree(value)

    def write(self, target, username, password):
        if os.name != "nt":
            raise OSError("记住密码需要 Windows 凭据管理器。")
        data = password.encode("utf-16-le")
        blob = (ctypes.c_ubyte * len(data)).from_buffer_copy(data)
        value = Credential(Type=1, TargetName=target, UserName=username,
                           CredentialBlobSize=len(data), CredentialBlob=blob, Persist=2)
        if not self.api().CredWriteW(ctypes.byref(value), 0):
            raise ctypes.WinError(ctypes.get_last_error())

    def delete(self, target):
        if os.name == "nt" and not self.api().CredDeleteW(target, 1, 0):
            if ctypes.get_last_error() != 1168:
                raise ctypes.WinError(ctypes.get_last_error())


def endpoint(remote):
    host = str(remote.get("ssh_host") or "").strip()
    if not host or host == "YOUR_FRP_SERVER":
        raise ValueError("请先配置 SSH 服务器地址和用户名。")
    settings = {}
    config_path = Path.home() / ".ssh" / "config"
    if config_path.exists():
        config = paramiko.SSHConfig()
        with config_path.open(encoding="utf-8-sig") as stream:
            config.parse(stream)
        settings = config.lookup(host)
    if settings.get("proxyjump") or settings.get("proxycommand") or settings.get("hostkeyalias"):
        raise ValueError("密码登录暂不支持 ProxyJump、ProxyCommand 或 HostKeyAlias；请使用直连地址。")
    return (settings.get("hostname", host),
            int(remote.get("ssh_port") or settings.get("port", 22)),
            str(remote.get("ssh_user", "root")))


def credential_target(address):
    host, port, username = address
    digest = hashlib.sha256(f"{username}@{host.lower()}:{port}".encode()).hexdigest()
    return "WFH/SSH/" + digest


def needs_password_fallback(code, error):
    error = error.lower()
    return code == 255 and ("permission denied (" in error or
                           "host key verification failed" in error) and not any(
        marker in error for marker in ("host identification has changed", "offending "))


class HostNotConfirmed(paramiko.SSHException):
    pass


class ConfirmHostKey(paramiko.MissingHostKeyPolicy):
    def __init__(self, prompt, path):
        self.prompt = prompt
        self.path = path

    def missing_host_key(self, client, hostname, key):
        fingerprint = "SHA256:" + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip("=")
        if not self.prompt or not self.prompt("host", (hostname, key.get_name(), fingerprint)):
            raise HostNotConfirmed("服务器指纹尚未确认，请打开 WFH 界面确认。")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        client.get_host_keys().add(hostname, key.get_name(), key)
        client.save_host_keys(str(self.path))


def read_command(client, command, timeout):
    stdin, stdout, _ = client.exec_command(command, timeout=timeout)
    stdin.close()
    channel = stdout.channel
    output, errors = bytearray(), bytearray()
    deadline = time.monotonic() + timeout
    try:
        while True:
            if channel.recv_ready():
                output.extend(channel.recv(65536))
            if channel.recv_stderr_ready():
                errors.extend(channel.recv_stderr(65536))
            if channel.exit_status_ready() and not channel.recv_ready() and not channel.recv_stderr_ready():
                return (channel.recv_exit_status(), output.decode("utf-8", errors="replace").strip(),
                        errors.decode("utf-8", errors="replace").strip())
            if time.monotonic() >= deadline:
                return 124, output.decode("utf-8", errors="replace").strip(), "SSH command timed out."
            time.sleep(0.01)
    finally:
        channel.close()


class PasswordLogin:
    def __init__(self, store=None):
        self.store = store or PasswordStore()
        self.prompt = None
        # `lock` serializes SSH sessions and may be held while a UI prompt is open;
        # `state_lock` guards cached passwords so the UI thread never waits on a session.
        self.lock = threading.Lock()
        self.state_lock = threading.Lock()
        self.passwords = {}
        self.dismissed = set()
        self.known_hosts = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "WFH" / "ssh_known_hosts"

    def reset(self):
        with self.state_lock:
            self.dismissed.clear()

    def forget(self, remote):
        target = credential_target(endpoint(remote))
        with self.state_lock:
            self.store.delete(target)
            self.passwords.pop(target, None)
            self.dismissed.add(target)

    def run(self, remote, command, timeout):
        try:
            address = endpoint(remote)
            with self.lock:
                return self._run(address, command, timeout)
        except (OSError, ValueError, paramiko.SSHException) as exc:
            return 255, "", f"SSH: {exc}"

    def _run(self, address, command, timeout):
        host, port, username = address
        target = credential_target(address)
        with self.state_lock:
            if target in self.dismissed:
                return 255, "", "SSH 登录已暂停；可在“连接设置”中重试 SSH 登录。"
            password = self.passwords.get(target) or self.store.read(target)
        for attempt in range(2):
            remember = False
            prompted = False
            if not password:
                if not self.prompt or target in self.dismissed:
                    return 255, "", "SSH 需要密码。请打开 WFH，在“连接设置”中测试 SSH 登录。"
                answer = self.prompt("password", address)
                if not answer:
                    with self.state_lock:
                        self.dismissed.add(target)
                    return 255, "", "SSH 密码登录已取消；可在“连接设置”中重试 SSH 登录。"
                password, remember = answer
                prompted = True
            client = paramiko.SSHClient()
            try:
                native_hosts = Path.home() / ".ssh" / "known_hosts"
                if native_hosts.exists():
                    client.load_system_host_keys(str(native_hosts))
                if self.known_hosts.exists():
                    client.load_host_keys(str(self.known_hosts))
                client.set_missing_host_key_policy(ConfirmHostKey(self.prompt, self.known_hosts))
                client.connect(host, port=port, username=username, password=password,
                               allow_agent=False, look_for_keys=False, timeout=timeout,
                               banner_timeout=timeout, auth_timeout=timeout)
                if prompted:
                    with self.state_lock:
                        if remember:
                            self.store.write(target, username, password)
                            self.passwords.pop(target, None)
                        else:
                            self.store.delete(target)
                            self.passwords[target] = password
                return read_command(client, command, timeout)
            except paramiko.AuthenticationException:
                with self.state_lock:
                    self.passwords.pop(target, None)
                    self.store.delete(target)
                    password = None
                    if prompted or attempt:
                        self.dismissed.add(target)
                        return 255, "", "SSH 密码认证失败。请检查密码和服务器密码登录设置，再在“连接设置”中重试。"
            except HostNotConfirmed:
                with self.state_lock:
                    self.dismissed.add(target)
                raise
            except (OSError, paramiko.SSHException):
                if prompted:
                    with self.state_lock:
                        self.dismissed.add(target)
                raise
            finally:
                client.close()
        return 255, "", "SSH 密码认证失败。"


password_login = PasswordLogin()
