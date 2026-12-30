"""Standalone Tk control strip for City Life's local real-game seat."""
import json
import os
import threading
import time
import tkinter as tk
from http.client import HTTPConnection, HTTPException
from queue import Empty, Queue
from tkinter.font import Font

PETS = ("gpt", "dafeiyu", "hajimi", "mang")
BG, MUTED, AMBER = "#121622", "#64748b", "#f59e0b"
BASE = "/api/v2/real-game/"


def request(payload=None, server_id=""):
    conn = HTTPConnection("127.0.0.1", 8765, timeout=1)
    try:
        if payload is None:
            conn.request("GET", BASE + "state")
        else:
            conn.request("POST", BASE + "action", json.dumps(payload), {
                "Content-Type": "application/json", "X-CityLife-Server-Id": server_id,
            })
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError(response.status)
        state = json.load(response)["data"]
        if not isinstance(state.get("takeover"), bool) or state["dealer_cid"] not in PETS:
            raise ValueError("Invalid state")
        return state
    finally:
        conn.close()


def worker(commands, results):
    # Serialize polling and actions so a late GET cannot undo a confirmed release.
    server_id = ""
    deadline = 0
    while True:
        try:
            command = commands.get(timeout=max(0, deadline - time.monotonic()))
            if command is None:
                return
        except Empty:
            command = {}
            deadline = time.monotonic() + 0.8
        try:
            if not command or not server_id:
                state = request()
                server_id = state["server_id"]
            if command:
                state = request(command, server_id)
        except (OSError, HTTPException, ValueError, TypeError, KeyError, AttributeError):
            server_id = ""
            state = None
        results.put((command, state))


class RealGameOverlay:
    def __init__(self):
        root = self.root = tk.Tk()
        root.title("同席 · 真实游戏")
        root.overrideredirect(True)
        root.attributes("-topmost", True)
        root.attributes("-alpha", 0.92)
        root.geometry(f"580x48+{max(0, (root.winfo_screenwidth()-580)//2)}+16")
        root.configure(bg=BG, highlightbackground="#364055", highlightthickness=1)
        self.font = Font(root, family="Microsoft YaHei UI", size=-13)
        self.commands, self.results = Queue(), Queue()
        self.state = None
        self.pending = self.releasing = False
        self.notice_until = 0
        self.drag = (0, 0)

        def label(x, width, color):
            widget = tk.Label(root, bg=BG, fg=color, font=self.font, anchor="w", bd=0)
            widget.place(x=x, rely=0.5, anchor="w", width=width)
            return widget

        def button(x, width, text, callback):
            widget = tk.Button(root, text=text, command=callback, font=self.font, relief="flat",
                               bd=0, bg="#222b3e", fg="#edf2ff", activebackground="#34415b",
                               activeforeground="white", cursor="hand2")
            widget.place(x=x, rely=0.5, anchor="w", width=width, height=28)
            return widget

        self.dot = label(12, 18, MUTED)
        self.dot.configure(text="●")
        self.name = label(32, 78, "#f5f7ff")
        self.name.configure(text="连接中")
        self.info = label(110, 126, "#c5d3ed")
        self.speech = label(238, 178, "#aab8d2")
        self.swap = button(422, 49, "换宠", self.switch)
        self.control = button(476, 54, "接管", self.toggle)
        button(535, 33, "✕", self.close)
        root.bind("<ButtonPress-1>", self.start_drag)
        root.bind("<B1-Motion>", self.move)
        root.bind("<Escape>", self.release)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.esc_down = False
        if os.name == "nt":
            from ctypes import windll
            self.key_state = windll.user32.GetAsyncKeyState
        else:
            self.key_state = None
        self.enable(False)
        threading.Thread(target=worker, args=(self.commands, self.results), daemon=True).start()
        self.tick()

    def start_drag(self, event):
        self.drag = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def move(self, event):
        if not isinstance(event.widget, tk.Button):
            self.root.geometry(f"+{event.x_root-self.drag[0]}+{event.y_root-self.drag[1]}")

    def enable(self, enabled):
        for widget in (self.swap, self.control):
            widget.configure(state="normal" if enabled else "disabled")

    def send(self, **command):
        self.pending = True
        self.enable(False)
        self.commands.put(command)

    def switch(self):
        index = PETS.index(self.state["dealer_cid"])
        self.send(action="configure", dealer_cid=PETS[(index + 1) % len(PETS)])

    def toggle(self):
        if self.state["takeover"]:
            self.release()
        else:
            self.send(action="toggle_takeover", value=True)

    def release(self, event=None):
        if not self.releasing:
            self.releasing = True
            self.speech.configure(text="正在交还原版 AI…")
            self.send(action="toggle_takeover", value=False)

    def render(self, command, state):
        if self.releasing and command.get("value") is not False:
            return
        if command:
            self.pending = self.releasing = False
        self.state = state
        self.enable(bool(state) and not self.pending)
        if not state:
            self.dot.configure(fg=MUTED)
            self.name.configure(text="连接中断")
            self.info.configure(text="")
            self.speech.configure(text="交还未确认" if command.get("value") is False else "等待本地服务…")
            self.notice_until = 0
            return
        active = state["takeover"]
        self.dot.configure(fg=AMBER if active else MUTED)
        duel = state.get("match_mode") == "pet_vs_pet"
        name = state["dealer_name"]
        if duel:
            name = f"{state['player_name']} vs {name}"
        extra = max(0, self.font.measure(name) + 6 - 78)
        self.name.place_configure(width=78 + extra)
        self.info.place_configure(x=110 + extra)
        self.speech.place_configure(x=238 + extra, width=178 - extra)
        self.name.configure(text=name)
        self.control.configure(text="交还" if active else "接管", fg=AMBER if active else "#edf2ff")
        live = state["live"]
        self.info.configure(text=f"♥{live.get('health_player','–')}:{live.get('health_dealer','–')} "
                                 f"实{live.get('live_count','–')}/空{live.get('blank_count','–')}")
        if command.get("value") is False and not active:
            self.notice_until = time.monotonic() + 1.6
        if not active and time.monotonic() < self.notice_until:
            line = "已交还原版 AI"
        else:
            line = live.get("last", {}).get("speech") or ("接管中" if active else "原版 AI")
        line = " ".join(line.split())
        if self.font.measure(line) > 174 - extra:
            while line and self.font.measure(line + "…") > 174 - extra:
                line = line[:-1]
            line += "…"
        self.speech.configure(text=line)

    def tick(self):
        if self.key_state:
            # The game can have focus. Observe ESC without swallowing its input.
            down = bool(self.key_state(0x1B) & 0x8000)
            if down and not self.esc_down and (self.pending or (self.state and self.state["takeover"])):
                self.release()
            self.esc_down = down
        while not self.results.empty():
            self.render(*self.results.get_nowait())
        self.root.after(30, self.tick)

    def close(self):
        self.commands.put(None)
        self.root.destroy()

    def run(self):
        self.root.mainloop()


def open_overlay():
    RealGameOverlay().run()


if __name__ == "__main__":
    open_overlay()
