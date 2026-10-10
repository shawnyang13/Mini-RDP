"""Tk dialogs, invoked only on the UI thread."""
from tkinter import BooleanVar, Checkbutton, Entry, Label, messagebox, simpledialog


class PasswordDialog(simpledialog.Dialog):
    def __init__(self, parent, address):
        self.address = address
        super().__init__(parent, "WFH — SSH 密码登录")

    def body(self, master):
        host, port, username = self.address
        Label(master, text=f"密钥登录不可用，请输入 {username}@{host}:{port} 的登录密码。",
              wraplength=440, justify="left").pack(padx=12, pady=10)
        self.password = Entry(master, show="*", width=42)
        self.password.pack(padx=12, pady=8)
        self.remember = BooleanVar(value=True)
        Checkbutton(master, text="记住密码，供后台和下次登录使用（Windows 凭据管理器）",
                    variable=self.remember).pack(padx=12, pady=8)
        Label(master, text="不勾选时仅当前界面会话可用，后台自动分配端口仍需要凭据。",
              wraplength=440, justify="left").pack(padx=12, pady=8)
        return self.password

    def validate(self):
        return bool(self.password.get())

    def apply(self):
        self.result = (self.password.get(), self.remember.get())
        self.password.delete(0, "end")


def ask_ssh(parent, kind, payload):
    if kind == "password":
        return PasswordDialog(parent, payload).result
    host, algorithm, fingerprint = payload
    return messagebox.askyesno("WFH — 确认 SSH 服务器", f"首次连接 {host}\n\n{algorithm}\n{fingerprint}\n\n确认这是你的服务器并信任此指纹？", parent=parent)
