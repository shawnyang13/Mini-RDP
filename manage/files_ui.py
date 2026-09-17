"""Folder-sharing controls, kept separate from the RDP dashboard."""

import json
import os
import secrets
import threading
from tkinter import BooleanVar, Checkbutton, Entry, Frame, Label, Listbox, StringVar, Toplevel, filedialog, messagebox

from file_sharing import FileManager, validate_files


class FilesWindow:
    def __init__(self, host, root, application_command, load_config, save_config):
        self.host, self.root = host, root
        self.application_command = application_command
        self.load_config, self.save_config = load_config, save_config
        self.window = Toplevel(host.root)
        self.window.title("Shared folders")
        self.window.geometry("820x540")
        self.window.configure(bg=host.COLORS["bg"])
        shell = Frame(self.window, padx=18, pady=18, bg=host.COLORS["bg"])
        shell.pack(fill="both", expand=True)
        Label(shell, text="Shared folders", font=host.font_title, bg=host.COLORS["bg"]).pack(anchor="w")
        Label(shell, text="Private WebDAV · P2P preferred · server relay fallback", bg=host.COLORS["bg"]).pack(anchor="w", pady=8)
        self.list = Listbox(shell, font=host.font_mono, height=9)
        self.list.pack(fill="both", expand=True)
        row = Frame(shell, bg=host.COLORS["bg"])
        row.pack(fill="x", pady=10)
        for label, callback in (("Share folder", lambda: self.edit("shares")),
                                ("Edit", self.edit_selected),
                                ("Mount remote", lambda: self.edit("mounts")),
                                ("Copy connection", self.copy_connection), ("Remove", self.remove)):
            host._action_button(row, label, callback, "secondary").pack(side="left", padx=(0, 6))
        self.auto = BooleanVar()
        Checkbutton(shell, text="Keep file services enabled; restore automatically at sign-in and after failures",
                    variable=self.auto, command=self.save_auto, bg=host.COLORS["bg"]).pack(anchor="w")
        row = Frame(shell, bg=host.COLORS["bg"])
        row.pack(fill="x", pady=10)
        host._action_button(row, "Start", lambda: self.action("start"), "success").pack(side="left", padx=(0, 6))
        host._action_button(row, "Stop / unmount", lambda: self.action("stop"), "danger").pack(side="left", padx=(0, 6))
        host._action_button(row, "Open folder", self.open_folder, "accent").pack(side="left", padx=(0, 6))
        host._action_button(row, "Configuration", host.open_config_editor, "secondary").pack(side="right")
        self.status = StringVar(value="Loading...")
        Label(shell, textvariable=self.status, wraplength=760, justify="left", bg=host.COLORS["bg"]).pack(anchor="w")
        Label(shell, text="Close files before stopping. Keep runtime/files/cache until uploads finish.\n"
              "Saved changes are applied by the background supervisor.",
              justify="left", fg=host.COLORS["muted"], bg=host.COLORS["bg"]).pack(anchor="w", pady=8)
        self.reload()
        self.poll()

    def manager(self):
        return FileManager(self.load_config(), self.root, self.application_command)

    def reload(self):
        self.entries = []
        config = self.load_config()
        self.list.delete(0, "end")
        files = config.get("files", {})
        self.auto.set(files.get("auto_start", True))
        for role in ("shares", "mounts"):
            for item in files.get(role, []):
                self.entries.append((role, item))
                description = item.get("path") if role == "shares" else f'{item.get("share_name")} → {item.get("drive")}'
                self.list.insert("end", f'{role:6}  {item["name"]}  {description}')

    def persist(self, config):
        validate_files(config, self.root)
        self.save_config(config)
        self.host.config.clear()
        self.host.config.update(config)
        self.reload()
        self.host.apply_persistent_services()

    def selected(self):
        selection = self.list.curselection()
        return self.entries[selection[0]] if selection else (None, None)

    def save_auto(self):
        try:
            config = self.load_config()
            config.setdefault("files", {})["auto_start"] = self.auto.get()
            self.persist(config)
        except (ValueError, OSError) as exc:
            messagebox.showerror("Shared folders", str(exc), parent=self.window)

    def edit_selected(self):
        role, item = self.selected()
        if item is not None:
            self.edit(role, item)

    def edit(self, role, original=None):
        window = Toplevel(self.window)
        window.title("Share a local folder" if role == "shares" else "Mount a remote folder")
        window.resizable(False, False)
        frame = Frame(window, padx=18, pady=18)
        frame.pack(fill="both", expand=True)
        config = self.load_config()
        files = config.get("files", {})
        used = {item.get("port", item.get("bind_port")) for key in ("shares", "mounts") for item in files.get(key, [])}
        number = next(number for number in range(18780, 19000) if number not in used)
        defaults = {"name": "", "username": "wfh", "password": secrets.token_urlsafe(24) if role == "shares" else "",
                    "secret_key": secrets.token_urlsafe(32) if role == "shares" else ""}
        if role == "shares":
            defaults.update(path="", port=str(number))
        else:
            defaults.update(share_name="", bind_port=str(number), drive="Z:", fallback_timeout_ms="1000")
        if original is not None:
            defaults.update({key: str(original.get(key, value)) for key, value in defaults.items()})
        values = {}
        for index, (key, value) in enumerate(defaults.items()):
            Label(frame, text=key.replace("_", " ").title()).grid(row=index, column=0, sticky="w", pady=5)
            variable = StringVar(value=value)
            values[key] = variable
            Entry(frame, textvariable=variable, width=48, show="*" if key in {"password", "secret_key"} else "").grid(row=index, column=1, padx=8)
            if key == "path":
                def browse():
                    folder = filedialog.askdirectory(parent=window)
                    if folder:
                        values["path"].set(folder)
                self.host._action_button(frame, "Browse", browse, "secondary").grid(row=index, column=2)
        read_only = BooleanVar(value=bool(original and original.get("read_only", False)))
        Checkbutton(frame, text="Read only", variable=read_only).grid(row=len(defaults), column=1, sticky="w")

        def paste():
            try:
                invite = json.loads(window.clipboard_get())
                for key in ("share_name", "username", "password", "secret_key"):
                    values[key].set(invite[key])
                if not values["name"].get():
                    values["name"].set(invite["share_name"] + "-remote")
            except Exception:
                messagebox.showerror("Connection", "Copy connection details from the sharing computer first.", parent=window)

        def save():
            try:
                item = dict(original or {})
                item.update({key: variable.get() for key, variable in values.items()})
                for key in ("port", "bind_port", "fallback_timeout_ms"):
                    if key in item:
                        item[key] = int(item[key])
                item["read_only"] = read_only.get()
                fresh = self.load_config()
                entries = fresh.setdefault("files", {}).setdefault(role, [])
                if original is None:
                    entries.append(item)
                else:
                    index = next((i for i, entry in enumerate(entries) if entry["name"] == original["name"]), None)
                    if index is None or entries[index] != original:
                        raise ValueError("Share configuration changed; reopen the editor")
                    entries[index] = item
                self.persist(fresh)
                window.destroy()
            except (ValueError, OSError, RuntimeError) as exc:
                messagebox.showerror("Shared folders", str(exc), parent=window)

        row = len(defaults) + 1
        self.host._action_button(frame, "Save", save, "accent").grid(row=row, column=1, sticky="e", pady=12)
        if role == "mounts":
            self.host._action_button(frame, "Paste connection", paste, "secondary").grid(row=row, column=0)

    def copy_connection(self):
        role, item = self.selected()
        if role != "shares":
            messagebox.showinfo("Connection", "Select a local share first.", parent=self.window)
            return
        invite = {key: item[key] for key in ("username", "password", "secret_key")}
        invite["share_name"] = item["name"]
        self.window.clipboard_clear()
        self.window.clipboard_append(json.dumps(invite))
        self.status.set("Connection details copied, including credentials. Paste on your other computer.")

    def remove(self):
        role, item = self.selected()
        if not item:
            return
        try:
            config = self.load_config()
            config["files"][role] = [entry for entry in config["files"][role] if entry["name"] != item["name"]]
            self.persist(config)
        except (ValueError, RuntimeError, OSError) as exc:
            messagebox.showerror("Shared folders", str(exc), parent=self.window)

    def open_folder(self):
        role, item = self.selected()
        if item:
            try:
                os.startfile(item["path"] if role == "shares" else item["drive"] + "\\")
            except OSError as exc:
                messagebox.showerror("Open folder", str(exc), parent=self.window)

    def action(self, name):
        try:
            config = self.load_config()
            config.setdefault("files", {})["auto_start"] = name == "start"
            self.persist(config)
        except (ValueError, OSError) as exc:
            messagebox.showerror("Shared folders", str(exc), parent=self.window)
            return
        self.status.set("Working...")
        def worker():
            try:
                message = getattr(self.manager(), name)()
            except Exception as exc:
                message = str(exc)
            self.host.log(message)
            self.host.post_ui(lambda value=message: self.status.set(value) if self.window.winfo_exists() else None)
        threading.Thread(target=worker, daemon=True).start()

    def poll(self):
        if not self.window.winfo_exists():
            return
        try:
            status = self.manager().status()
            self.status.set(f'{status["state"]}: {status.get("message", "")}')
        except (ValueError, OSError):
            pass
        self.window.after(3000, self.poll)
