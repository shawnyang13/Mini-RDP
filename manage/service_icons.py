"""Keyboard-accessible medium service icons, drawn with native Tk canvas shapes."""

import time
from tkinter import Canvas


ONLINE = {"online", "connected", "active", "running"}


class ServiceIcons(Canvas):
    CELL_WIDTH = 156
    CELL_HEIGHT = 126

    def __init__(self, parent, activate, **kwargs):
        super().__init__(parent, height=252, background="#f8fafc", highlightthickness=0,
                         takefocus=True, **kwargs)
        self.items = []
        self.selected_key = None
        self.activate = activate
        self.last_activation = (None, 0.0)
        self.columns = 1
        self.bind("<Configure>", lambda _: self.draw())
        self.bind("<Button-1>", self.click)
        self.bind("<Double-Button-1>", self.double_click)
        self.bind("<Return>", lambda _: self.activate_selected())
        self.bind("<MouseWheel>", self.wheel)
        for key in ("Left", "Right", "Up", "Down", "Home", "End"):
            self.bind(f"<{key}>", self.navigate)

    def set_items(self, items):
        self.items = items
        if self.selected_key not in {item["name"] for item in items}:
            self.selected_key = None
        self.draw()

    def selected(self):
        return next((item for item in self.items if item["name"] == self.selected_key), None)

    def size(self):
        return len(self.items)

    def get(self, index):
        return str(self.items[index])

    def wheel(self, event):
        self.yview_scroll(-1 if event.delta > 0 else 1, "units")
        return "break"

    def click(self, event):
        self.focus_set()
        column = int(self.canvasx(event.x) // self.CELL_WIDTH)
        row = int(self.canvasy(event.y) // self.CELL_HEIGHT)
        index = row * self.columns + column
        self.selected_key = self.items[index]["name"] if column < self.columns and index < len(self.items) else None
        self.draw()

    def double_click(self, event):
        self.click(event)
        # Double click opens the service directly: RDP window, SSH terminal or Files.
        self.activate_selected()

    def activate_selected(self):
        item = self.selected()
        if not item:
            return
        # Rapid repeated activation must not open two windows for the same service.
        now = time.monotonic()
        name, when = self.last_activation
        if name == item["name"] and now - when < 1.5:
            return
        self.last_activation = (item["name"], now)
        self.activate()

    def navigate(self, event):
        index = next((i for i, item in enumerate(self.items) if item["name"] == self.selected_key), 0)
        offset = {"Left": -1, "Right": 1, "Up": -self.columns, "Down": self.columns}
        index = 0 if event.keysym == "Home" else len(self.items) - 1 if event.keysym == "End" else index + offset[event.keysym]
        if self.items:
            index = max(0, min(index, len(self.items) - 1))
            self.selected_key = self.items[index]["name"]
            self.draw()
            top = (index // self.columns) * self.CELL_HEIGHT
            bottom = top + self.CELL_HEIGHT
            if top < self.canvasy(0):
                self.yview_moveto(top / self.content_height)
            elif bottom > self.canvasy(self.winfo_height()):
                self.yview_moveto((bottom - self.winfo_height()) / self.content_height)
        return "break"

    def draw(self):
        self.delete("all")
        self.columns = max(1, self.winfo_width() // self.CELL_WIDTH)
        self.content_height = max(1, ((len(self.items) + self.columns - 1) // self.columns) * self.CELL_HEIGHT)
        self.configure(scrollregion=(0, 0, self.winfo_width(), self.content_height))
        if not self.items:
            self.create_text(24, 30, anchor="w", text="No services configured", fill="#64748b")
        for index, item in enumerate(self.items):
            x = (index % self.columns) * self.CELL_WIDTH
            y = (index // self.columns) * self.CELL_HEIGHT
            online = item["status"].lower() in ONLINE
            selected = item["name"] == self.selected_key
            if selected:
                self.create_rectangle(x + 5, y + 4, x + 151, y + 122, fill="#e0f2fe", outline="#38bdf8")
            self.icon(x + 50, y + 12, item["service"], online)
            label = item.get("label") or item["name"]
            if len(label) > 34:
                label = label[:16] + "…" + label[-16:]
            self.create_text(x + 78, y + 77, text=label, width=144, anchor="n",
                             font=("Segoe UI", 9), fill="#172033" if online else "#768293")
            state = "Connected" if online else "No response" if item["status"].lower() == "unreachable" else "Disconnected"
            self.create_text(x + 78, y + 111, text=f'{item["service"]} · {state}',
                             font=("Segoe UI", 8), fill="#0f766e" if online else "#8993a1")

    def icon(self, x, y, service, online):
        dark = "#263449" if online else "#9aa3af"
        accent = "#38bdf8" if online else "#c2c8d0"
        light = "#e0f2fe" if online else "#e5e7eb"
        if service == "SSH":
            self.create_rectangle(x, y + 4, x + 56, y + 46, fill="#151b25" if online else "#a4aab2", outline=dark, width=2)
            self.create_rectangle(x, y + 4, x + 56, y + 13, fill=dark, outline="")
            for dx in (6, 12, 18):
                self.create_oval(x + dx, y + 7, x + dx + 3, y + 10, fill=accent, outline="")
            self.create_line(x + 10, y + 23, x + 17, y + 29, x + 10, y + 35,
                             fill="#4ade80" if online else "#e5e7eb", width=3)
            self.create_line(x + 24, y + 35, x + 36, y + 35, fill=light, width=3)
        elif service == "FILE":
            self.create_polygon(x, y + 10, x + 20, y + 10, x + 26, y + 17, x + 56, y + 17,
                                x + 56, y + 47, x, y + 47, fill="#fbbf24" if online else "#bec4cc", outline=dark)
            self.create_rectangle(x + 1, y + 22, x + 55, y + 47, fill="#fcd34d" if online else "#d1d5db", outline="")
            self.create_line(x + 23, y + 35, x + 40, y + 27, x + 40, y + 44, x + 23, y + 35, fill=dark, width=2)
            for dx, dy in ((23, 35), (40, 27), (40, 44)):
                self.create_oval(x + dx - 4, y + dy - 4, x + dx + 4, y + dy + 4, fill="#0f766e" if online else dark, outline="")
        else:
            self.create_rectangle(x, y + 3, x + 56, y + 39, fill=dark, outline=dark)
            self.create_rectangle(x + 4, y + 7, x + 52, y + 34, fill=accent, outline="")
            self.create_polygon(x + 4, y + 34, x + 52, y + 7, x + 52, y + 34, fill=light, outline="")
            self.create_rectangle(x + 24, y + 40, x + 32, y + 46, fill=dark, outline="")
            self.create_rectangle(x + 15, y + 46, x + 41, y + 49, fill=dark, outline="")
