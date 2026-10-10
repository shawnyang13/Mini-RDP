"""Per-user runtime ownership shared by source and packaged WFH launches."""
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path

import psutil


class InstanceBusy(RuntimeError):
    def __init__(self, message, records=()):
        super().__init__(message)
        self.records = list(records)


def existing_ui_command(record):
    """Reopen the owner's application, including registrations from older builds."""
    process = psutil.Process(record["pid"])
    if process.create_time() != record["created"]:
        raise RuntimeError("后台进程已退出，请重新打开 WFH。")
    root = Path(record["root"]).resolve()
    executable = Path(process.exe()).resolve()
    script = root / "manage" / "frp_ui.py"
    command = process.cmdline()
    if len(command) > 1 and Path(command[1]).resolve() == script and script.is_file():
        return [str(executable), str(script)]
    if executable.parent == root and executable.is_file():
        return [str(executable)]
    raise RuntimeError(f"无法找到后台对应的 WFH 启动程序：{root}")


class InstanceSession:
    def __init__(self, root, role, directory=None):
        self.root = os.path.normcase(str(Path(root).resolve()))
        self.role = role
        self.directory = Path(directory or Path(os.environ.get("LOCALAPPDATA", Path.home())) / "WFH" / "session")
        self.identity = {"pid": os.getpid(), "created": psutil.Process().create_time(),
                         "root": self.root, "role": role}

    @contextmanager
    def locked(self):
        import msvcrt
        self.directory.mkdir(parents=True, exist_ok=True)
        with (self.directory / "guard.lock").open("a+b") as guard:
            guard.seek(0, 2)
            if guard.tell() == 0:
                guard.write(b"0")
                guard.flush()
            deadline = time.monotonic() + 10
            while True:
                guard.seek(0)
                try:
                    msvcrt.locking(guard.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise RuntimeError("WFH startup is busy. Please retry.")
                    time.sleep(0.05)
            try:
                yield
            finally:
                guard.seek(0)
                msvcrt.locking(guard.fileno(), msvcrt.LK_UNLCK, 1)

    def records(self):
        path = self.directory / "owners.json"
        records = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        live = []
        for record in records:
            try:
                if psutil.Process(record["pid"]).create_time() == record["created"]:
                    live.append(record)
            except psutil.NoSuchProcess:
                pass
            except psutil.AccessDenied:
                live.append(record)  # Fail closed when ownership cannot be checked.
        return live

    def write(self, records):
        temporary = self.directory / "owners.tmp"
        temporary.write_text(json.dumps(records), encoding="utf-8")
        temporary.replace(self.directory / "owners.json")

    def __enter__(self):
        if os.name != "nt":
            return self
        with self.locked():
            records = self.records()
            for record in records:
                if record["root"] != self.root or record["role"] == self.role:
                    raise InstanceBusy("WFH 已在运行。请先关闭已有 WFH；切换程序目录时，还需停止旧目录的后台服务。\n"
                                       + record["root"], records)
            self.write(records + [self.identity])
        return self

    def __exit__(self, *args):
        if os.name == "nt":
            with self.locked():
                self.write([record for record in self.records() if record != self.identity])
