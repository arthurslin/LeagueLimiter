"""
League Limiter - "take a break, then play N games" for League of Legends.

* When the League client opens and you have no active plan, it asks for one:
  e.g. "break for 2 hours, then play 3 games".
* During the break, the client is closed whenever it's opened.
* Between games you take a short forced break (default 10 minutes): the
  client closes after each game and stays closed until the break is over.
* After the break, a small always-on-top counter shows how many games you
  have left (hidden while you're in a match).
* A game counts when it actually starts (unique game ID from the client's
  local API), so reconnects and champ-select dodges don't count.
* When the games are used up, the client is closed; next time you open it
  you plan your next break. The client is NEVER closed during champ select
  or a match, so you never get a dodge or leaver penalty.
* Plans survive restarts (the unlock time is saved as a clock time).

Standard library only. Run with pythonw.exe so no console window appears.
Right-click the counter to play fewer games or lengthen a break.
"""

import base64
import ctypes
import ctypes.wintypes as wt
import datetime
import json
import os
import socket
import ssl
import sys
import threading
import time
import tkinter as tk
import urllib.error
import urllib.request

__version__ = "1.2.0"

FROZEN = getattr(sys, "frozen", False)  # running as the packaged LeagueLimiter.exe
# Folder holding config.json (next to the .exe when packaged, else next to this script)
APP_DIR = os.path.dirname(sys.executable if FROZEN else os.path.abspath(__file__))
# Folder holding bundled resources (the icon)
RES_DIR = getattr(sys, "_MEIPASS", APP_DIR)
ICON_FILE = os.path.join(RES_DIR, "assets", "icon.ico")
DEMO = "--demo" in sys.argv
DATA_DIR = os.path.join(os.environ.get("LOCALAPPDATA", APP_DIR), "LeagueLimiter")
if DEMO:
    DATA_DIR = os.path.join(DATA_DIR, "demo")
os.makedirs(DATA_DIR, exist_ok=True)
STATE_FILE = os.path.join(DATA_DIR, "plan.json")
UI_FILE = os.path.join(DATA_DIR, "ui.json")
LAST_CHOICE_FILE = os.path.join(DATA_DIR, "last_choice.json")  # pre-fills the prompt
LOG_FILE = os.path.join(DATA_DIR, "limiter.log")
CONFIG_FILE = os.path.join(APP_DIR, "config.json")

DEFAULT_CONFIG = {
    "default_break_minutes": 120,  # pre-selected break length in the prompt
    "min_break_minutes": 0,        # shortest break you're allowed to pick (0 = play right away)
    "max_break_hours": 24,
    "break_step_minutes": 30,      # how much the -/+ buttons change the break
    "default_games": 3,            # pre-selected number of games
    "max_games_choice": 10,
    "default_between_games_minutes": 10,  # forced break after each game
    "min_between_games_minutes": 0,
    "max_between_games_minutes": 60,
    "count_custom_games": False,
    "count_practice_tool": False,
    "close_delay_seconds": 15,     # after your last game: time to look at stats
    "break_close_seconds": 10,     # client opened during a break: time before it closes
    "league_dir": r"C:\Riot Games\League of Legends",
}

CLIENT_EXES = ("leagueclient.exe", "leagueclientux.exe", "leagueclientuxrender.exe")
GAME_EXE = "league of legends.exe"
# Phases where closing the client would cost you (dodge / leaver penalty).
PROTECTED_PHASES = {"ChampSelect", "GameStart", "InProgress", "Reconnect", "WaitingForStats"}
# Phases where you're trying to start another game - close right away when out.
QUEUE_PHASES = {"Lobby", "Matchmaking", "ReadyCheck"}
COUNT_PHASES = {"GameStart", "InProgress", "Reconnect"}


def log(msg):
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S}  {msg}\n")
    except OSError:
        pass


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(load_json(CONFIG_FILE, {}))
    return cfg


# --------------------------------------------------------------------------
# Windows process helpers (ctypes, no psutil needed)
# --------------------------------------------------------------------------
k32 = ctypes.WinDLL("kernel32", use_last_error=True)


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD), ("cntUsage", wt.DWORD), ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD), ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", ctypes.c_long), ("dwFlags", wt.DWORD),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


k32.CreateToolhelp32Snapshot.restype = wt.HANDLE
k32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
k32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
k32.Process32NextW.argtypes = [wt.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
k32.OpenProcess.restype = wt.HANDLE
k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
k32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
k32.TerminateProcess.argtypes = [wt.HANDLE, wt.UINT]
k32.CloseHandle.argtypes = [wt.HANDLE]
INVALID_HANDLE = ctypes.c_void_p(-1).value


def list_procs():
    """[(pid, lowercase exe name)] for every running process."""
    snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if not snap or snap == INVALID_HANDLE:
        return []
    out = []
    entry = PROCESSENTRY32W()
    entry.dwSize = ctypes.sizeof(entry)
    try:
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            out.append((entry.th32ProcessID, entry.szExeFile.lower()))
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return out


def exe_path(pid):
    h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wt.DWORD(len(buf))
        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return buf.value
    finally:
        k32.CloseHandle(h)
    return None


def kill_pid(pid):
    h = k32.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
    if not h:
        return False
    try:
        return bool(k32.TerminateProcess(h, 1))
    finally:
        k32.CloseHandle(h)


# --------------------------------------------------------------------------
# League client local API (LCU)
# --------------------------------------------------------------------------
SSL_CTX = ssl.create_default_context()
SSL_CTX.check_hostname = False
SSL_CTX.verify_mode = ssl.CERT_NONE  # the client uses a self-signed cert on 127.0.0.1


def find_lcu_creds(procs, cfg):
    dirs = []
    for pid, name in procs:
        if name in ("leagueclient.exe", "leagueclientux.exe"):
            p = exe_path(pid)
            if p:
                dirs.append(os.path.dirname(p))
    dirs.append(cfg["league_dir"])
    for d in dirs:
        try:
            with open(os.path.join(d, "lockfile"), encoding="utf-8") as f:
                parts = f.read().strip().split(":")
            return parts[2], parts[3]  # port, password
        except (OSError, IndexError):
            continue
    return None


def lcu_get(creds, path):
    port, password = creds
    req = urllib.request.Request(f"https://127.0.0.1:{port}{path}")
    token = base64.b64encode(f"riot:{password}".encode()).decode()
    req.add_header("Authorization", "Basic " + token)
    try:
        with urllib.request.urlopen(req, context=SSL_CTX, timeout=1.5) as r:
            body = r.read()
            return json.loads(body) if body else None
    except urllib.error.HTTPError as e:
        if e.code == 404:  # no gameflow session = idle in client
            return {"phase": "None"}
        return None
    except (OSError, ValueError):
        return None


# --------------------------------------------------------------------------
# Plan state: "break until <unlock_at>, then play <games> games"
# --------------------------------------------------------------------------
NONE, BREAK, PLAY, COOLDOWN, DONE = "none", "break", "play", "cooldown", "done"


def plan_status(snap, now=None):
    """(status, seconds_left_in_break_or_cooldown, games_left) for a State snapshot."""
    now = time.time() if now is None else now
    plan = snap["plan"]
    if not plan:
        return NONE, 0, 0
    if now < plan["unlock_at"]:
        return BREAK, plan["unlock_at"] - now, plan["games"]
    left = plan["games"] - len(snap["games"])
    if left <= 0:
        return DONE, 0, 0
    cooldown_until = plan.get("cooldown_until", 0)
    if now < cooldown_until:
        return COOLDOWN, cooldown_until - now, left
    return PLAY, 0, left


def fmt_duration(seconds):
    seconds = max(0, int(seconds + 0.999))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h {m:02d}m"
    if m:
        return f"{m}m" if m >= 10 else f"{m}m {s:02d}s"
    return f"{s}s"


def fmt_minutes(m):
    return f"{m // 60}h {m % 60:02d}m" if m >= 60 else (f"{m}m" if m else "none")


def fmt_clock(ts):
    return datetime.datetime.fromtimestamp(ts).strftime("%I:%M %p").lstrip("0")


class State:
    def __init__(self, cfg):
        self.cfg = cfg
        self.lock = threading.Lock()
        data = load_json(STATE_FILE, {})
        if not isinstance(data, dict) or "plan" not in data:
            data = {"plan": None, "games": []}
        self.data = data

    def _save(self):
        save_json(STATE_FILE, self.data)

    def snapshot(self):
        with self.lock:
            plan = self.data["plan"]
            return {"plan": dict(plan) if plan else None, "games": list(self.data["games"])}

    def start_plan(self, break_minutes, games, between_minutes=0, now=None):
        now = time.time() if now is None else now
        with self.lock:
            self.data = {"plan": {"break_minutes": int(break_minutes), "games": int(games),
                                  "between_minutes": int(between_minutes),
                                  "set_at": now, "unlock_at": now + int(break_minutes) * 60,
                                  "cooldown_until": 0, "game_running": False},
                         "games": []}
            self._save()
        log(f"plan: break {break_minutes} min (until {fmt_clock(now + break_minutes * 60)}), "
            f"then {games} game(s), {between_minutes} min between games")
        try:  # remembered so the next prompt starts with the same choices
            save_json(LAST_CHOICE_FILE, {"break_minutes": int(break_minutes), "games": int(games),
                                         "between_minutes": int(between_minutes)})
        except OSError:
            pass

    def lower_games(self, games):
        """Only ever makes the plan stricter."""
        with self.lock:
            plan = self.data["plan"]
            if not plan:
                return
            games = max(int(games), len(self.data["games"]))
            if games < plan["games"]:
                plan["games"] = games
                self._save()
                log(f"plan lowered to {games} game(s)")

    def extend_break(self, minutes):
        with self.lock:
            plan = self.data["plan"]
            if not plan or minutes <= 0:
                return
            plan["unlock_at"] = max(plan["unlock_at"], time.time()) + int(minutes) * 60
            self._save()
            log(f"break extended by {minutes} min (until {fmt_clock(plan['unlock_at'])})")

    def raise_between_games(self, minutes, now=None):
        """Lengthen the break between games (also the one you're on right now)."""
        now = time.time() if now is None else now
        with self.lock:
            plan = self.data["plan"]
            extra = int(minutes) - plan.get("between_minutes", 0) if plan else 0
            if extra <= 0:
                return
            plan["between_minutes"] = int(minutes)
            if plan.get("cooldown_until", 0) > now:
                plan["cooldown_until"] += extra * 60
            self._save()
            log(f"break between games raised to {minutes} min")

    def end_game(self, now=None):
        """A counted game just ended: start the break between games."""
        now = time.time() if now is None else now
        with self.lock:
            plan = self.data["plan"]
            if not plan or not plan.get("game_running"):
                return False
            plan["game_running"] = False
            minutes = plan.get("between_minutes", 0)
            plan["cooldown_until"] = now + minutes * 60
            self._save()
        if minutes:
            log(f"game ended; break between games until {fmt_clock(now + minutes * 60)}")
        return True

    def lock_out(self):
        """Stop playing now: no games left in this plan (a running game still finishes)."""
        with self.lock:
            plan = self.data["plan"]
            if not plan:
                return
            played = len(self.data["games"])
            if plan["games"] > played:
                plan["games"] = played
                plan["locked_out"] = True
                self._save()
                log(f"locked out by request after {played} game(s)")

    def retire_plan(self):
        """Finished plan: clear it so the next client launch asks for a new one."""
        with self.lock:
            if self.data["plan"]:
                self.data = {"plan": None, "games": []}
                self._save()
                log("plan finished")

    def add_game(self, game_id, desc, now=None):
        now = time.time() if now is None else now
        with self.lock:
            plan = self.data["plan"]
            # Only games started after the break count toward the plan.
            if not plan or now < plan["unlock_at"] or game_id in self.data["games"]:
                return False
            self.data["games"].append(game_id)
            plan["game_running"] = True
            self._save()
            log(f"counted game {game_id} ({desc}); {len(self.data['games'])}/{plan['games']}")
            return True


def last_choice(cfg):
    """What to pre-select in the plan prompt: your previous plan, else the config defaults."""
    choice = {"break_minutes": cfg["default_break_minutes"], "games": cfg["default_games"],
              "between_minutes": cfg["default_between_games_minutes"]}
    saved = load_json(LAST_CHOICE_FILE, {})
    if isinstance(saved, dict):
        for k in choice:
            if isinstance(saved.get(k), int):
                choice[k] = saved[k]
    return choice


def counts_toward_limit(session, cfg):
    gd = session.get("gameData") or {}
    queue = gd.get("queue") or {}
    mode = (queue.get("gameMode") or "").upper()
    if mode == "PRACTICETOOL" and not cfg["count_practice_tool"]:
        return False
    if gd.get("isCustomGame") and mode != "PRACTICETOOL" and not cfg["count_custom_games"]:
        return False
    return True


# --------------------------------------------------------------------------
# Background watcher
# --------------------------------------------------------------------------
class Watcher(threading.Thread):
    def __init__(self, cfg, state):
        super().__init__(daemon=True)
        self.cfg, self.state = cfg, state
        self.status = {"client": False, "game": False, "phase": "None", "client_pids": []}

    def poll(self):
        if DEMO:
            procs = [(0, "leagueclientux.exe")]
            if os.path.exists(os.path.join(DATA_DIR, "demo_game")):
                procs.append((1, GAME_EXE))
            session = load_json(os.path.join(DATA_DIR, "demo_session.json"), {"phase": "None"})
        else:
            procs = list_procs()
            session = None
        client_pids = [pid for pid, n in procs if n in CLIENT_EXES]
        game = any(n == GAME_EXE for _, n in procs)
        if client_pids and not DEMO:
            creds = find_lcu_creds(procs, self.cfg)
            if creds:
                session = lcu_get(creds, "/lol-gameflow/v1/session")
        phase = (session or {}).get("phase") or ("Unknown" if client_pids else "None")

        if session and phase in COUNT_PHASES:
            gd = session.get("gameData") or {}
            gid = gd.get("gameId")
            if gid and counts_toward_limit(session, self.cfg):
                q = gd.get("queue") or {}
                self.state.add_game(gid, q.get("description") or q.get("gameMode") or "?")

        elif not game and phase not in COUNT_PHASES:
            # Match is over (or was, before a restart): start the between-games break.
            self.state.end_game()

        self.status = {"client": bool(client_pids), "game": game, "phase": phase,
                       "client_pids": client_pids}

    def run(self):
        while True:
            try:
                self.poll()
            except Exception as e:  # never die
                log(f"poll error: {e!r}")
            time.sleep(2)


# --------------------------------------------------------------------------
# UI
# --------------------------------------------------------------------------
BG = "#10141c"
FG = "#e8e6e3"
GOLD = "#c8aa6e"
GREEN = "#4cc38a"
AMBER = "#e6a23c"
RED = "#e5484d"
FONT = ("Segoe UI", 10, "bold")


class App:
    def __init__(self):
        self.cfg = load_config()
        self.state = State(self.cfg)
        self.watcher = Watcher(self.cfg, self.state)
        try:  # own taskbar identity/icon instead of Python's
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("LeagueLimiter")
        except (AttributeError, OSError):
            pass
        self.root = tk.Tk()
        self.root.withdraw()
        try:
            self.root.iconbitmap(default=ICON_FILE)  # applies to every window
        except tk.TclError:
            pass
        self.dialog = None
        self.close_deadline = None
        self._build_overlay()
        self.watcher.start()
        self.root.after(500, self.tick)
        log(f"started v{__version__}" + (" (demo)" if DEMO else ""))

    # ---- overlay counter -------------------------------------------------
    def _build_overlay(self):
        ov = self.overlay = tk.Toplevel(self.root)
        ov.overrideredirect(True)
        ov.attributes("-topmost", True)
        ov.attributes("-alpha", 0.92)
        ov.configure(bg=GOLD)
        inner = tk.Frame(ov, bg=BG, padx=10, pady=4)
        inner.pack(padx=1, pady=1)
        self.icon_lbl = tk.Label(inner, text="\u2694", bg=BG, fg=GOLD, font=("Segoe UI Symbol", 11))
        self.icon_lbl.pack(side="left", padx=(0, 6))
        self.count_lbl = tk.Label(inner, text="", bg=BG, fg=FG, font=FONT)
        self.count_lbl.pack(side="left")
        self.sub_lbl = tk.Label(inner, text="", bg=BG, fg="#8a8f98", font=("Segoe UI", 9))
        self.sub_lbl.pack(side="left", padx=(6, 0))
        self.lock_btn = tk.Label(inner, text="\U0001F512 Lock out", bg="#2a1d1f", fg=RED,
                                 font=("Segoe UI", 8, "bold"), padx=6, cursor="hand2")
        self.lock_btn.bind("<Button-1>", lambda _e: self.open_lockout_dialog())
        self.lock_btn.bind("<Button-3>", self._menu)
        self.lock_btn_visible = False

        ui = load_json(UI_FILE, {})
        x = ui.get("x", ov.winfo_screenwidth() - 320)
        y = ui.get("y", 12)
        ov.geometry(f"+{x}+{y}")
        ov.withdraw()
        self.overlay_visible = False

        for w in (ov, inner, self.icon_lbl, self.count_lbl, self.sub_lbl):
            w.bind("<ButtonPress-1>", self._drag_start)
            w.bind("<B1-Motion>", self._drag_move)
            w.bind("<ButtonRelease-1>", self._drag_end)
            w.bind("<Button-3>", self._menu)

        self.menu = tk.Menu(self.root, tearoff=0)
        self.menu.add_command(label="Make my plan stricter\u2026", command=self.open_edit_dialog)
        self.menu.add_command(label="Lock me out now\u2026", command=self.open_lockout_dialog)

    def _drag_start(self, e):
        self._dx, self._dy = e.x_root - self.overlay.winfo_x(), e.y_root - self.overlay.winfo_y()

    def _drag_move(self, e):
        self.overlay.geometry(f"+{e.x_root - self._dx}+{e.y_root - self._dy}")

    def _drag_end(self, _e):
        try:
            save_json(UI_FILE, {"x": self.overlay.winfo_x(), "y": self.overlay.winfo_y()})
        except OSError:
            pass

    def _menu(self, e):
        self.menu.tk_popup(e.x_root, e.y_root)

    def show_overlay(self, show):
        if show and not self.overlay_visible:
            self.overlay.deiconify()
            self.overlay.attributes("-topmost", True)
        elif not show and self.overlay_visible:
            self.overlay.withdraw()
        self.overlay_visible = show

    # ---- dialogs ---------------------------------------------------------
    def _dialog_window(self, title):
        d = tk.Toplevel(self.root)
        d.title("League Limiter")
        d.configure(bg=BG)
        d.resizable(False, False)
        d.attributes("-topmost", True)
        tk.Label(d, text=title, bg=BG, fg=GOLD, font=("Segoe UI", 13, "bold")
                 ).pack(pady=(16, 4), padx=22)
        return d

    def _stepper(self, parent, label, value, lo, hi, step, fmt, on_change=None):
        """A '-  value  +' row. Returns an IntVar."""
        tk.Label(parent, text=label, bg=BG, fg="#8a8f98", font=("Segoe UI", 9)).pack(pady=(10, 0))
        var = tk.IntVar(value=min(max(value, lo), hi))
        row = tk.Frame(parent, bg=BG)
        row.pack(pady=2)
        btn = {"bg": "#1e2430", "fg": FG, "activebackground": "#2a3242", "activeforeground": FG,
               "relief": "flat", "font": ("Segoe UI", 14, "bold"), "width": 3, "bd": 0}

        def change(delta):
            var.set(min(max(var.get() + delta, lo), hi))
            num.config(text=fmt(var.get()))
            if on_change:
                on_change()

        tk.Button(row, text="−", command=lambda: change(-step), **btn).pack(side="left")
        num = tk.Label(row, text=fmt(var.get()), bg=BG, fg=FG, font=("Segoe UI", 20, "bold"), width=8)
        num.pack(side="left", padx=6)
        tk.Button(row, text="+", command=lambda: change(step), **btn).pack(side="left")
        return var

    def _finish_dialog(self, d, button_text, on_confirm, on_close):
        tk.Button(d, text=button_text, command=on_confirm, bg=GOLD, fg=BG,
                  activebackground="#d8bc84", relief="flat", font=("Segoe UI", 10, "bold"),
                  padx=16, pady=5, bd=0).pack(pady=(14, 18))
        d.protocol("WM_DELETE_WINDOW", on_close)
        d.bind("<Return>", lambda _e: on_confirm())
        d.bind("<Escape>", lambda _e: on_close())
        d.update_idletasks()
        w, h = d.winfo_width(), d.winfo_height()
        d.geometry(f"+{(d.winfo_screenwidth() - w) // 2}+{(d.winfo_screenheight() - h) // 3}")
        d.focus_force()

    def _close_dialog(self):
        if self.dialog is not None:
            self.dialog.destroy()
            self.dialog = None

    def open_plan_dialog(self):
        """Ask for a new plan: break length, then number of games."""
        if self.dialog is not None:
            self.dialog.lift()
            return
        cfg = self.cfg
        step = max(5, cfg["break_step_minutes"])
        lo_break = max(0, cfg["min_break_minutes"])
        hi_break = max(lo_break, cfg["max_break_hours"] * 60)

        d = self.dialog = self._dialog_window("Plan your next session")
        tk.Label(d, text="Take a break first (or skip it), then play a set number of games.",
                 bg=BG, fg="#8a8f98", font=("Segoe UI", 9), wraplength=270, justify="center"
                 ).pack(padx=22)
        info = tk.Label(d, text="", bg=BG, fg=FG, font=("Segoe UI", 9), justify="center")

        def update_info():
            unlock = time.time() + brk.get() * 60
            g = games.get()
            when = "right away" if brk.get() == 0 else f"at {fmt_clock(unlock)}"
            text = f"You can play {g} game{'s' if g != 1 else ''} {when}."
            if between is not None and g > 1 and between.get():
                text += f"\n{fmt_minutes(between.get())} break after each game."
            info.config(text=text)

        between = None  # created below; update_info runs before it exists
        last = last_choice(cfg)
        brk = self._stepper(d, "Don't play for", last["break_minutes"], lo_break, hi_break,
                            step, lambda m: fmt_duration(m * 60) if m else "No break", lambda: update_info())
        games = self._stepper(d, "Then play", last["games"], 1, cfg["max_games_choice"], 1,
                              lambda g: f"{g} game{'s' if g != 1 else ''}", update_info)
        lo_between = max(0, cfg["min_between_games_minutes"])
        between = self._stepper(d, "Break between games", last["between_minutes"],
                                lo_between, max(lo_between, cfg["max_between_games_minutes"]), 5,
                                fmt_minutes, update_info)
        info.pack(pady=(12, 0), padx=22)
        update_info()

        def confirm():
            self.state.start_plan(brk.get(), games.get(), between.get())
            self._close_dialog()

        def close():  # closing without choosing still starts the default plan
            confirm()

        self._finish_dialog(d, "Start my plan", confirm, close)

    def open_edit_dialog(self):
        """Make the current plan stricter: a longer break or fewer games."""
        if self.dialog is not None:
            self.dialog.lift()
            return
        snap = self.state.snapshot()
        status, secs, left = plan_status(snap)
        if status in (NONE, DONE):
            return
        plan = snap["plan"]
        played = len(snap["games"])
        d = self.dialog = self._dialog_window("Make my plan stricter")
        if status == BREAK:
            note = f"Break ends at {fmt_clock(plan['unlock_at'])}."
        elif status == COOLDOWN:
            note = f"Played {played} of {plan['games']}. Next game at {fmt_clock(plan['cooldown_until'])}."
        else:
            note = f"Played {played} of {plan['games']}."
        tk.Label(d, text=note + " You can only make it stricter.", bg=BG, fg="#8a8f98",
                 font=("Segoe UI", 9), wraplength=270, justify="center").pack(padx=22)
        extra = None
        if status == BREAK:
            step = max(5, self.cfg["break_step_minutes"])
            extra = self._stepper(d, "Add to my break", 0, 0, self.cfg["max_break_hours"] * 60,
                                  step, lambda m: "+" + (fmt_duration(m * 60) if m else "0m"))
        games = self._stepper(d, "Games after the break" if status == BREAK else "Total games",
                              plan["games"], max(played, 1 if status == BREAK else played),
                              plan["games"], 1, lambda g: f"{g} game{'s' if g != 1 else ''}")
        cur_between = plan.get("between_minutes", 0)
        between = self._stepper(d, "Break between games", cur_between, cur_between,
                                max(cur_between, self.cfg["max_between_games_minutes"]), 5,
                                fmt_minutes)

        def confirm():
            if extra is not None:
                self.state.extend_break(extra.get())
            self.state.lower_games(games.get())
            self.state.raise_between_games(between.get())
            self._close_dialog()

        self._finish_dialog(d, "Save", confirm, self._close_dialog)

    def open_lockout_dialog(self):
        """Confirm, then set the games left to 0."""
        if self.dialog is not None:
            self.dialog.lift()
            return
        snap = self.state.snapshot()
        status, _secs, left = plan_status(snap)
        if status in (NONE, DONE):
            return
        d = self.dialog = self._dialog_window("Lock me out?")
        if status == BREAK:
            text = (f"You won't get the {left} game{'s' if left != 1 else ''} after this break. "
                    "When it ends you'll plan a new session.")
        else:
            text = (f"You have {left} game{'s' if left != 1 else ''} left. Locking out sets that "
                    "to 0 and closes the client. You can't undo this.")
        tk.Label(d, text=text, bg=BG, fg=FG, font=("Segoe UI", 9), wraplength=270,
                 justify="center").pack(padx=22, pady=(6, 0))
        tk.Label(d, text="A game in progress always gets to finish.", bg=BG, fg="#8a8f98",
                 font=("Segoe UI", 9)).pack(padx=22, pady=(6, 0))

        def confirm():
            self.state.lock_out()
            self._close_dialog()

        self._finish_dialog(d, "Lock me out", confirm, self._close_dialog)

    # ---- enforcement -----------------------------------------------------
    def close_client(self, pids):
        # Last-second safety check with a fresh process list (status can be ~2s old).
        procs = [(0, self._demo_game())] if DEMO else list_procs()
        if any(n == GAME_EXE for _, n in procs):
            log("skipped closing client: a game is running")
            return
        log(f"closing client (pids {pids})")
        if DEMO:
            return
        for pid in pids:
            kill_pid(pid)

    @staticmethod
    def _demo_game():
        return GAME_EXE if os.path.exists(os.path.join(DATA_DIR, "demo_game")) else ""

    def tick(self):
        try:
            self._tick()
            self._keep_overlay_on_screen()
        except Exception as e:
            log(f"tick error: {e!r}")
        self.root.after(500, self.tick)

    def _keep_overlay_on_screen(self):
        if not self.overlay_visible:
            return
        ov = self.overlay
        ov.update_idletasks()
        x, y, w = ov.winfo_x(), ov.winfo_y(), ov.winfo_reqwidth()
        max_x = ov.winfo_screenwidth() - w - 8
        if x > max_x:
            ov.geometry(f"+{max(0, max_x)}+{y}")

    def _tick(self):
        st = self.watcher.status
        snap = self.state.snapshot()
        status, break_left, games_left = plan_status(snap)

        if not st["client"]:
            self.close_deadline = None
            self.show_overlay(False)
            if status == DONE:
                self.state.retire_plan()  # next launch asks for a new plan
            return

        phase = st["phase"]
        # Never close while a match is running - checked both by the client's
        # reported phase AND by the game process itself, so it holds even if
        # the client API can't be reached.
        in_match = st["game"] or phase in PROTECTED_PHASES

        if status == NONE and self.dialog is None and not in_match:
            self.open_plan_dialog()

        # hide the counter during a match (fullscreen game)
        self.show_overlay(not st["game"])
        show_lock = status in (BREAK, PLAY, COOLDOWN)
        if show_lock != self.lock_btn_visible:
            if show_lock:
                self.lock_btn.pack(side="left", padx=(10, 0))
            else:
                self.lock_btn.pack_forget()
            self.lock_btn_visible = show_lock

        allowed, delay = False, None
        if status == NONE:
            self.count_lbl.config(text="Plan your session", fg=FG)
            sub = ""
        elif status == BREAK:
            self.count_lbl.config(text="On a break", fg=AMBER)
            sub = f"{fmt_duration(break_left)} left"
            delay = self.cfg["break_close_seconds"]
        elif status == PLAY:
            played = len(snap["games"])
            color = GREEN if games_left > 1 else AMBER
            self.count_lbl.config(text=f"{games_left} game{'s' if games_left != 1 else ''} left",
                                  fg=color)
            sub = f"{played}/{snap['plan']['games']} played"
            allowed = True
        elif status == COOLDOWN:
            self.count_lbl.config(text="Break between games", fg=AMBER)
            sub = f"{fmt_duration(break_left)} left"
            delay = self.cfg["close_delay_seconds"]
        else:  # DONE
            self.count_lbl.config(text="All games played", fg=RED)
            sub = "time for a break"
            delay = self.cfg["close_delay_seconds"]

        if allowed or in_match:
            self.close_deadline = None
            self.sub_lbl.config(text=sub)
            return

        now = time.monotonic()
        if phase in QUEUE_PHASES:
            # Trying to queue when you're not allowed to play: close almost immediately.
            if self.close_deadline is None or self.close_deadline - now > 3:
                self.close_deadline = now + 3
        elif delay is None:  # no plan yet: wait for the prompt
            self.close_deadline = None
            self.sub_lbl.config(text=sub)
            return
        elif self.close_deadline is None:
            self.close_deadline = now + delay

        remaining = int(self.close_deadline - now + 0.999)
        self.sub_lbl.config(text=f"{sub} · closing in {max(0, remaining)}s".lstrip(" ·"))
        if now >= self.close_deadline:
            self.close_client(st["client_pids"])
            self.close_deadline = None

    def run(self):
        self.root.mainloop()


def single_instance():
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        s.bind(("127.0.0.1", 47811 if not DEMO else 47812))
    except OSError:
        return None
    return s


if __name__ == "__main__":
    _lock = single_instance()
    if _lock is None:
        sys.exit(0)
    App().run()
