"""RD 啟動器：選牌組、選模式，按「開始」。

    python launcher.py        （或直接雙擊 啟動器.bat）

加新牌組：複製 decks/巨扭.json 改名、改 dice / layout / codes / settings，
重開啟動器（或按「重新整理」）就會出現（新骰子要先用 collect.py 收模板）。
"""
import os as _os
_os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")   # 多執行緒時 OpenBLAS 偶爾要不到記憶體而當掉

import glob
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont

def _app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _res_dir(sub=""):
    base = _app_dir()
    if sub:
        ext = os.path.join(base, sub)
        if os.path.isdir(ext):
            return ext
    root = getattr(sys, "_MEIPASS", base)
    return os.path.join(root, sub) if sub else root


HERE = _app_dir()
DECK_DIR = _res_dir("decks")
STATE_FILE = os.path.join(HERE, ".launcher_state.json")
ADB = r"C:\LDPlayer\LDPlayer9\adb.exe"
LDCONSOLE = r"C:\LDPlayer\LDPlayer9\ldconsole.exe"
SECOND_DECK = "倒轉殺（第二台）"     # 第 1 台沒有記錄時的預設牌組
NOWIN = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
EXIT_CLOSED = 4        # 跟 recover.EXIT_CLOSED 一樣；不 import recover，免得啟動器一開就載入 numpy
CLOSED_TEXT = "■ 已停止：模擬器被關掉了"

# 模式：(標題, 說明, 指令參數產生函式, 要不要秒數, 分組)
MODES = [
    ("正式跑", "跑到按停止或關模擬器", lambda s: ["bot.py"], False, "對局"),
    ("練習測試 N 秒", "自動進空盤練習 → 跑 N 秒，存截圖", lambda s: ["trial.py", str(s), "--fresh"], True, "練習模式"),
    ("測試 N 秒", "照目前盤面跑，存截圖", lambda s: ["trial.py", str(s)], True, "對局"),
    ("只跑 N 秒", "跑完自動停", lambda s: ["bot.py", "--seconds", str(s)], True, "對局"),
    ("只辨識盤面", "印出盤面，不操作", lambda s: ["bot.py", "--dry"], False, "對局"),
    ("擺滿 7 點版面", "照目標版面擺好", lambda s: ["setup_layout.py"], False, "練習模式"),
    ("進空盤練習", "大廳或對局中都可，自動判斷", lambda s: ["restart_practice.py", "--fresh"], False, "練習模式"),
]

# 深色配色
BG = "#12141a"
CARD = "#1b1e27"
CARD2 = "#232733"
LINE = "#2d3240"
TEXT = "#e6e8ee"
DIM = "#8a90a0"
ACCENT = "#7aa2ff"
OK = "#3ccf8e"
BAD = "#f0566a"
WARN = "#f2b84b"
CELL_COLOR = {
    "warp": "#b8bcc8", "boulder_red": "#ff5fa2", "boulder_blue": "#39c6e0",
    "melody": "#d48cff",
    "holysword": "#f2c94c", "moon": "#7aa2ff", "soul": "#56d6b0",
    "snowball": "#9be2f7", "scope": "#f08c55",
}
DICE_ZH = {
    "boulder": "巨石", "warp": "扭曲", "transfer": "轉換", "melody": "旋律", "joker": "小丑", "sword": "魔劍",
    "holysword": "聖劍", "moon": "月", "soul": "搜魂", "snowball": "雪球", "scope": "狙擊",
    "assassin": "暗殺", "echo": "回音", "timewinder": "時光", "metastasis": "轉移",
}


def list_decks():
    decks = []
    for p in sorted(glob.glob(os.path.join(_res_dir("decks"), "*.json"))):
        try:
            with open(p, encoding="utf-8") as f:
                d = json.load(f)
            decks.append((d.get("name", os.path.basename(p)[:-5]), p, d))
        except (OSError, ValueError) as e:
            decks.append((os.path.basename(p) + "（讀不到）", p, {"說明": str(e)}))
    return decks


def list_emulators():
    """問 ldconsole 有哪幾台雷電：[(編號, 名稱, 開著嗎)]；失敗回空清單。"""
    try:
        out = subprocess.run([LDCONSOLE, "list2"], capture_output=True, timeout=8,
                             creationflags=NOWIN).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return []
    emus = []
    for line in out.splitlines():
        f = line.split(",")
        if len(f) >= 5 and f[0].strip().isdigit():
            emus.append((int(f[0]), f[1].strip(), f[4].strip() == "1"))
    return emus


def adb_alive(index):
    """第 index 台的 adb 連得上嗎（連不上就 connect 一次）。"""
    port = 5555 + 2 * index
    cands = (f"127.0.0.1:{port}", f"emulator-{5554 + 2 * index}")

    def has_live():
        out = subprocess.run([ADB, "devices"], capture_output=True, text=True, timeout=8,
                             creationflags=NOWIN).stdout
        return any(len(p) >= 2 and p[0] in cands and p[1] == "device"
                   for p in (l.split() for l in out.splitlines()))
    try:
        ok = has_live()
        if not ok:
            subprocess.run([ADB, "disconnect", cands[0]], capture_output=True, timeout=6, creationflags=NOWIN)
            subprocess.run([ADB, "connect", cands[0]], capture_output=True, timeout=8, creationflags=NOWIN)
            ok = has_live()
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    return ok


def build_cmd(d, mode_i, secs, index):
    """組出子程式的 (指令, 環境變數)；d = (牌組名, 路徑, 內容)。不碰 tkinter。"""
    script = MODES[mode_i][2](int(secs) if float(secs).is_integer() else secs)
    if script[0] == "bot.py" and d[0].startswith("巨扭"):
        script[0] = "juniu.py"      # 巨扭／巨扭（旋律）用專用主程式（維持期、斷線恢復），參數照傳
    elif script[0] == "bot.py" and d[2].get("strategy") == "rewind":
        script[0] = "daozhuan.py"   # 倒轉殺（有／無特性）用專用主程式（存檔爆發、召回），參數照傳
    if getattr(sys, "frozen", False):
        args = [sys.executable, "--run"] + script
        meipass = getattr(sys, "_MEIPASS", None)
        deck_env = (os.path.splitext(os.path.basename(d[1]))[0]
                    if meipass and os.path.abspath(d[1]).startswith(os.path.abspath(meipass))
                    else d[1])
        env = dict(os.environ, RDBOT_DECK=deck_env, PYTHONIOENCODING="utf-8", PYTHONUNBUFFERED="1")
    else:
        args = [sys.executable, "-X", "utf8", "-u"] + script
        env = dict(os.environ, RDBOT_DECK=d[1], PYTHONIOENCODING="utf-8")
    env.pop("RDBOT_DEVICE", None)           # 別繼承到別台的連線
    env["RDBOT_LD_INDEX"] = str(index)
    return args, env


class FlatButton(tk.Label):
    """扁平按鈕：tk.Button 在 Windows 改不了邊框，用 Label 自己做。"""

    def __init__(self, master, text, command, bg=CARD2, fg=TEXT, hover=None, font=None, padx=14, pady=7,
                 disabled_bg=CARD2):
        super().__init__(master, text=text, bg=bg, fg=fg, font=font, padx=padx, pady=pady, cursor="hand2")
        self.command, self.base, self.hover_bg, self.disabled_bg = command, bg, hover or LINE, disabled_bg
        self.enabled = True
        self.bind("<Enter>", lambda e: self.enabled and self.config(bg=self.hover_bg))
        self.bind("<Leave>", lambda e: self.config(bg=self.base if self.enabled else self.disabled_bg))
        self.bind("<Button-1>", lambda e: self.enabled and self.command())

    def set_enabled(self, on, bg=None, fg=None):
        self.enabled = on
        if bg:
            self.base = bg
        self.config(bg=self.base if on else self.disabled_bg, fg=(fg or TEXT) if on else DIM,
                    cursor="hand2" if on else "arrow")


class Tile(tk.Frame):
    """可選取的卡片（牌組、模式）。"""

    def __init__(self, master, title, sub, on_click, fonts, wraplength=0):
        super().__init__(master, bg=CARD2, highlightthickness=2, highlightbackground=CARD2, cursor="hand2")
        self.t = tk.Label(self, text=title, bg=CARD2, fg=TEXT, font=fonts["b"], anchor="w", justify="left")
        self.t.pack(fill="x", padx=12, pady=(6, 0))
        sub_kw = {"wraplength": wraplength} if wraplength else {}
        self.s = tk.Label(self, text=sub, bg=CARD2, fg=DIM, font=fonts["s"], anchor="w", justify="left", **sub_kw)
        self.s.pack(fill="x", padx=12, pady=(0, 6))
        for w in (self, self.t, self.s):
            w.bind("<Button-1>", lambda e: on_click())
            w.bind("<Enter>", lambda e: self.hover(True))
            w.bind("<Leave>", lambda e: self.hover(False))
        self.selected = False

    def set(self, title, sub, color=DIM):
        self.t.config(text=title)
        self.s.config(text=sub, fg=color)

    def hover(self, on):
        if not self.selected:
            self.config(highlightbackground=LINE if on else CARD2)

    def select(self, on):
        self.selected = on
        self.config(highlightbackground=ACCENT if on else CARD2)
        self.t.config(fg=ACCENT if on else TEXT)


class Slot:
    """一台模擬器各自的狀態。"""

    def __init__(self, index, name, up=False):
        self.index, self.name, self.up = index, name, up
        self.deck, self.mode, self.secs = None, MODES[1][0], "300"   # 牌組名稱、模式標題、秒數
        self.proc = None
        self.closed = False             # 上次是因為模擬器被關掉而停的
        self.status = ("待命", DIM)
        self.adb = None                 # None＝檢查中、True／False＝結果
        self.log = self.wrap = self.tile = None


class App:
    def __init__(self, root):
        self.root = root
        self.q = queue.Queue()
        self.slots = {}
        self.queued = []                # 一起開始：還在排隊、沒開的（after 編號）
        self.polling = False
        root.title("RD 啟動器")
        root.configure(bg=BG)
        sh = root.winfo_screenheight()
        root.geometry(f"860x{min(960, sh - 80)}+60+20")
        root.minsize(760, 720)

        fam = "Microsoft JhengHei UI" if "Microsoft JhengHei UI" in tkfont.families() else "Microsoft JhengHei"
        self.f = {
            "h1": (fam, 17, "bold"), "h2": (fam, 10, "bold"), "b": (fam, 11, "bold"),
            "n": (fam, 10), "s": (fam, 9), "big": (fam, 12, "bold"), "mono": ("Consolas", 10),
        }

        # ---- 標題列 ----
        head = tk.Frame(root, bg=BG)
        head.pack(fill="x", padx=20, pady=(10, 6))
        left = tk.Frame(head, bg=BG)
        left.pack(side="left")
        tk.Label(left, text="Random Dice 自動腳本", bg=BG, fg=TEXT, font=self.f["h1"]).pack(anchor="w")
        tk.Label(left, text="雷電模擬器 540×960 · 合作模式排版面", bg=BG, fg=DIM, font=self.f["s"]).pack(anchor="w")
        right = tk.Frame(head, bg=BG)
        right.pack(side="right")
        pill = tk.Frame(right, bg=CARD)
        pill.pack(side="left", padx=(0, 8))
        self.adb_dot = tk.Label(pill, text="●", bg=CARD, fg=DIM, font=self.f["n"])
        self.adb_dot.pack(side="left", padx=(10, 2), pady=5)
        self.adb_text = tk.Label(pill, text="ADB 檢查中…", bg=CARD, fg=DIM, font=self.f["s"])
        self.adb_text.pack(side="left", padx=(0, 10))
        FlatButton(right, "重新連線", self.check_adb, font=self.f["s"], padx=10, pady=5).pack(side="left")

        body = tk.Frame(root, bg=BG)
        body.pack(fill="both", expand=True, padx=20)

        # ---- 模擬器 ----
        emu_card = self.card(body, None)
        tk.Label(emu_card, text="模擬器", bg=CARD, fg=DIM, font=self.f["h2"]).pack(side="left", padx=(0, 12))
        self.emu_btns = tk.Frame(emu_card, bg=CARD)
        self.emu_btns.pack(side="right", padx=(10, 0))
        self.emu_row = tk.Frame(emu_card, bg=CARD)
        self.emu_row.pack(side="left", fill="x", expand=True)

        # ---- 牌組 ----
        deck_card = self.card(body, "牌組", action=("重新整理", self.reload_decks))
        self.deck_row = tk.Frame(deck_card, bg=CARD)
        self.deck_row.pack(fill="x")
        info = tk.Frame(deck_card, bg=CARD)
        info.pack(fill="x", pady=(10, 0))
        self.grid_canvas = tk.Canvas(info, width=5 * 22 + 4, height=3 * 22 + 4, bg=CARD, highlightthickness=0)
        self.grid_canvas.pack(side="left")
        txt = tk.Frame(info, bg=CARD)
        txt.pack(side="left", fill="x", expand=True, padx=(14, 0))
        self.deck_desc = tk.Label(txt, text="", bg=CARD, fg=TEXT, font=self.f["n"], justify="left",
                                  anchor="w", wraplength=540)
        self.deck_desc.pack(fill="x")
        self.deck_dice = tk.Label(txt, text="", bg=CARD, fg=DIM, font=self.f["s"], justify="left", anchor="w")
        self.deck_dice.pack(fill="x", pady=(4, 0))

        # ---- 模式 ----
        mode_card = self.card(body, "模式")
        self.mode_tiles = []
        groups = {}
        group_counts = {}
        mode_cols = 4
        for g in dict.fromkeys(m[4] for m in MODES):
            tk.Label(mode_card, text=g, bg=CARD, fg=DIM, font=self.f["s"]).pack(anchor="w", pady=(2, 4))
            grid = tk.Frame(mode_card, bg=CARD)
            grid.pack(fill="x", pady=(0, 6))
            for col in range(mode_cols):
                grid.columnconfigure(col, weight=1, uniform=f"mode_{g}")
            groups[g] = grid
            group_counts[g] = 0
        for i, (title, sub, _, _, g) in enumerate(MODES):
            idx = group_counts[g]
            group_counts[g] += 1
            r, col = divmod(idx, mode_cols)
            t = Tile(groups[g], title, sub, lambda i=i: self.pick_mode(i), self.f, wraplength=170)
            t.grid(row=r, column=col, sticky="nsew", padx=(0, 8 if col < mode_cols - 1 else 0),
                   pady=(0, 6))
            self.mode_tiles.append(t)

        # ---- 控制列 ----
        ctl = tk.Frame(body, bg=BG)
        ctl.pack(fill="x", pady=(2, 10))
        self.secs_box = tk.Frame(ctl, bg=CARD)
        self.secs_box.pack(side="left")
        tk.Label(self.secs_box, text="秒數", bg=CARD, fg=DIM, font=self.f["s"]).pack(side="left", padx=(10, 6))
        self.secs = tk.StringVar(value="300")
        self.secs.trace_add("write", lambda *a: setattr(self.cur, "secs", self.secs.get()))
        self.secs_entry = tk.Entry(self.secs_box, textvariable=self.secs, width=6, bg=CARD2, fg=TEXT, bd=0,
                                   insertbackground=TEXT, font=self.f["n"], justify="center",
                                   disabledbackground=CARD, disabledforeground=DIM)
        self.secs_entry.pack(side="left", ipady=5, pady=4, padx=(0, 6))
        self.secs_btns = []
        for v in (60, 300, 600):
            b = FlatButton(self.secs_box, f"{v // 60} 分", lambda v=v: self.secs.set(str(v)), bg=CARD,
                           font=self.f["s"], padx=7, pady=4, disabled_bg=CARD)
            b.pack(side="left")
            self.secs_btns.append(b)
        tk.Frame(self.secs_box, bg=CARD, width=6).pack(side="left")

        self.status = tk.Label(ctl, text="待命", bg=BG, fg=DIM, font=self.f["s"], anchor="w")
        self.status.pack(side="left", padx=14)
        self.stop_btn = FlatButton(ctl, "■ 停止", lambda: self.stop(), bg="#3a1f27", fg=BAD, hover="#4a2530",
                                   font=self.f["big"], padx=18, pady=8)
        self.stop_btn.pack(side="right")
        self.start_btn = FlatButton(ctl, "▶ 開始", self.start, bg="#1f6f4a", fg="#ffffff", hover="#26875a",
                                    font=self.f["big"], padx=22, pady=8)
        self.start_btn.pack(side="right", padx=8)

        # ---- 輸出（每台各一個 Text，切換時換顯示哪個）----
        log_card = self.card(body, "輸出", expand=True, action=("清除", lambda: self.cur.log.delete("1.0", "end")))
        self.log_host = tk.Frame(log_card, bg=CARD2)
        self.log_host.pack(fill="both", expand=True)

        self.decks = list_decks()
        self._load_state()
        for i, name in ((0, "雷電 0"), (1, "雷電 1")):     # 清單還沒回來前先顯示兩台
            self.make_slot(i, name)
        self.cur = self.slots.get(self.sel, self.slots[0])
        self.build_tiles()
        self.select(self.cur, check=False)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(100, self.pump)
        root.after(300, self.check_adb)
        self.poll_emus()

    # ---- 版面工具 ----
    def card(self, parent, title, expand=False, action=None):
        outer = tk.Frame(parent, bg=CARD)
        outer.pack(fill="both" if expand else "x", expand=expand, pady=(0, 6))
        if title:
            top = tk.Frame(outer, bg=CARD)
            top.pack(fill="x", padx=16, pady=(10, 6))
            tk.Label(top, text=title, bg=CARD, fg=DIM, font=self.f["h2"]).pack(side="left")
            if action:
                FlatButton(top, action[0], action[1], bg=CARD, fg=ACCENT, hover=CARD2, font=self.f["s"],
                           padx=6, pady=1).pack(side="right")
        inner = tk.Frame(outer, bg=CARD)
        inner.pack(fill="both", expand=expand, padx=16, pady=(0 if title else 10, 10))
        return inner

    # ---- 模擬器 ----
    def make_slot(self, i, name, up=False):
        s = Slot(i, name, up)
        if i >= 1:      # 第二台以後沒記錄時：倒轉殺（第二台）、正式跑
            s.mode = MODES[0][0]
            if any(d[0] == SECOND_DECK for d in self.decks):
                s.deck = SECOND_DECK
        st = self.saved.get(str(i), {})
        s.deck = st.get("deck") or s.deck or (self.decks[0][0] if self.decks else None)
        if st.get("mode") in [m[0] for m in MODES]:
            s.mode = st["mode"]
        s.secs = str(st.get("secs", s.secs))
        s.wrap = tk.Frame(self.log_host, bg=CARD2)
        s.log = tk.Text(s.wrap, height=8, font=self.f["mono"], bg=CARD2, fg=TEXT, bd=0, padx=10, pady=4,
                        insertbackground=TEXT, wrap="none", highlightthickness=0)
        sb = tk.Scrollbar(s.wrap, command=s.log.yview, bg=CARD2, troughcolor=CARD2, bd=0, width=10)
        s.log.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        s.log.pack(side="left", fill="both", expand=True)
        for tag, color in (("time", DIM), ("head", ACCENT), ("boulder", "#39c6e0"), ("bad", BAD),
                           ("good", OK), ("warn", WARN)):
            s.log.tag_config(tag, foreground=color)
        self.slots[i] = s
        return s

    def build_tiles(self):
        for w in self.emu_row.winfo_children() + self.emu_btns.winfo_children():
            w.destroy()
        for col in range(8):
            self.emu_row.columnconfigure(col, weight=0, uniform="")
        ss = sorted(self.slots.values(), key=lambda s: s.index)
        for col, s in enumerate(ss):
            self.emu_row.columnconfigure(col, weight=1, uniform="emu")
            s.tile = Tile(self.emu_row, s.name, "", lambda s=s: self.pick_slot(s), self.f)
            s.tile.grid(row=0, column=col, sticky="nsew", padx=(0, 8 if col < len(ss) - 1 else 0))
            s.tile.select(s is self.cur)
            self.refresh_tile(s)
        if len(ss) > 1:
            FlatButton(self.emu_btns, "▶ 一起開始", self.start_all, bg="#1f6f4a", fg="#ffffff", hover="#26875a",
                       font=self.f["b"], padx=14, pady=7).pack(side="left", padx=(0, 8))
            FlatButton(self.emu_btns, "■ 全部停止", self.stop_all, bg="#3a1f27", fg=BAD, hover="#4a2530",
                       font=self.f["b"], padx=14, pady=7).pack(side="left")

    def refresh_tile(self, s):
        deck = s.deck or ""
        if s.proc:
            sub, color = f"● 執行中：{deck}", OK
        elif s.closed:
            sub, color = CLOSED_TEXT, WARN
        elif s.up:
            sub, color = f"待命：{deck}", DIM
        else:
            sub, color = "模擬器沒開", DIM
        s.tile.set(s.name, sub, color)

    def apply_emus(self, emus):
        if not emus:
            return
        changed = False
        ids = {i for i, _, _ in emus}
        for i, name, up in emus:
            s = self.slots.get(i)
            if s is None:
                s, changed = self.make_slot(i, name, up), True
            s.name, s.up = name, up
            if up:
                s.closed = False
        for i in list(self.slots):          # 清單裡沒有、也沒在跑的（例如預設的雷電 1）拿掉
            s = self.slots[i]
            if i not in ids and not s.proc:
                s.wrap.destroy()
                del self.slots[i]
                changed = True
        if self.cur.index not in self.slots:
            self.cur = self.slots[min(self.slots)]
        if changed:
            self.build_tiles()
            self.select(self.cur, check=False)
        for s in self.slots.values():
            self.refresh_tile(s)

    def poll_emus(self):
        """每 10 秒在背景問一次 ldconsole（一次約 80 ms CPU），結果走 self.q。"""
        if not self.polling:
            self.polling = True
            threading.Thread(target=lambda: self.q.put(("emus", list_emulators())), daemon=True).start()
        self.root.after(10000, self.poll_emus)

    def pick_slot(self, s):
        if s is not self.cur:
            self.select(s)

    def select(self, s, check=True):
        self.cur = s
        for t in self.slots.values():
            t.tile.select(t is s)
            t.wrap.pack_forget()
        s.wrap.pack(fill="both", expand=True)
        self.secs.set(s.secs)
        self.build_deck_tiles()
        self.pick_mode([m[0] for m in MODES].index(s.mode))
        self.status.config(text=s.status[0], fg=s.status[1])
        self.refresh_buttons()
        self.show_adb(s)
        if check:
            self.check_adb()

    def refresh_buttons(self):
        run = bool(self.cur.proc)
        self.start_btn.set_enabled(not run, fg="#ffffff")
        self.stop_btn.set_enabled(run, fg=BAD)

    def set_status(self, s, text, color):
        s.status = (text, color)
        if s is self.cur:
            self.status.config(text=text, fg=color)

    # ---- 牌組 ----
    def build_deck_tiles(self):
        for w in self.deck_row.winfo_children():
            w.destroy()
        self.deck_tiles = []
        if not self.decks:
            tk.Label(self.deck_row, text="decks/ 裡沒有牌組設定檔", bg=CARD, fg=BAD, font=self.f["n"]).pack(anchor="w")
            return
        cols = min(4, max(1, len(self.decks)))
        for col in range(cols):
            self.deck_row.columnconfigure(col, weight=1, uniform="deck")
        for i, (name, _, d) in enumerate(self.decks):
            sub = f"{len(d.get('dice', []))} 顆骰子 · {d.get('strategy', 'layout')}"
            r, col = divmod(i, cols)
            t = Tile(self.deck_row, name, sub, lambda i=i: self.pick_deck(i), self.f, wraplength=180)
            t.grid(row=r, column=col, sticky="nsew", padx=(0, 8 if col < cols - 1 else 0), pady=(0, 6))
            self.deck_tiles.append(t)
        names = [d[0] for d in self.decks]
        self.pick_deck(names.index(self.cur.deck) if self.cur.deck in names else 0)

    def _load_state(self):
        self.saved, self.sel = {}, 0
        try:
            with open(STATE_FILE, encoding="utf-8") as f:
                st = json.load(f)
            if isinstance(st.get("slots"), dict):
                self.saved = {str(k): v for k, v in st["slots"].items() if isinstance(v, dict)}
            else:
                self.saved = {"0": st}      # 舊格式：{"deck":…, "mode":…} 套用到第 0 台
            self.sel = int(st.get("selected", 0))
        except (OSError, ValueError, AttributeError, TypeError):
            pass

    def _save_state(self):
        try:
            for s in self.slots.values():
                self.saved[str(s.index)] = {"deck": s.deck, "mode": s.mode, "secs": s.secs}
            payload = {"slots": self.saved, "selected": self.cur.index}
            with open(STATE_FILE, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    def pick_deck(self, i):
        self.cur.deck = self.decks[i][0]
        for j, t in enumerate(self.deck_tiles):
            t.select(j == i)
        d = self.decks[i][2]
        self.deck_desc.config(text=d.get("說明", ""))
        dice = d.get("dice", [])
        zh = {**DICE_ZH, **d.get("zh", {})}
        self.deck_dice.config(text="骰子：" + "　".join(zh.get(x, x) for x in dice) if dice else "")
        cv = self.grid_canvas
        cv.delete("all")
        codes = d.get("codes", {})
        for r, row in enumerate(d.get("layout", [])):
            for c, ch in enumerate(row.split()):
                x, y = 2 + c * 22, 2 + r * 22
                cv.create_rectangle(x, y, x + 19, y + 19, fill=CELL_COLOR.get(codes.get(ch), DIM), outline="")
                cv.create_text(x + 10, y + 10, text=ch, fill="#12141a", font=self.f["s"])
        self.refresh_tile(self.cur)
        self._save_state()

    def reload_decks(self):
        self.decks = list_decks()
        self.build_deck_tiles()

    def deck_of(self, s):
        return next((d for d in self.decks if d[0] == s.deck), self.decks[0] if self.decks else None)

    # ---- 模式 ----
    def pick_mode(self, i):
        self.cur.mode = MODES[i][0]
        for j, t in enumerate(self.mode_tiles):
            t.select(j == i)
        need = MODES[i][3]
        self.secs_entry.config(state="normal" if need else "disabled")
        for b in self.secs_btns:
            b.set_enabled(need, bg=CARD, fg=TEXT)
        self._save_state()

    # ---- ADB（只看目前選的那台）----
    def show_adb(self, s):
        if s.adb is None:
            self.adb_dot.config(fg=DIM)
            self.adb_text.config(text=f"{s.name} ADB 檢查中…", fg=DIM)
        else:
            self.adb_dot.config(fg=OK if s.adb else BAD)
            self.adb_text.config(text=f"{s.name} ADB 已連線" if s.adb else f"{s.name} ADB 連不到（雷電有開嗎？）",
                                 fg=TEXT if s.adb else BAD)

    def check_adb(self):
        s = self.cur
        s.adb = None
        self.show_adb(s)
        threading.Thread(target=lambda: self.q.put(("adb", s.index, adb_alive(s.index))), daemon=True).start()

    # ---- 執行 ----
    def start(self):
        self.start_slot(self.cur)

    def start_slot(self, s):
        if s.proc:
            return
        d = self.deck_of(s)
        if not d:
            self.write(s, "沒有牌組設定檔\n", "bad")
            return
        mi = [m[0] for m in MODES].index(s.mode)
        title, _, _, need, _ = MODES[mi]
        try:
            secs = float(s.secs) if need else 0
        except ValueError:
            self.write(s, "秒數要是數字\n", "bad")
            return
        if need and secs <= 0:
            self.write(s, "秒數要大於 0\n", "bad")
            return
        args, env = build_cmd(d, mi, secs, s.index)
        self.write(s, f"\n━━ {title}｜牌組 {d[0]} ━━\n", "head")
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        s.closed = False
        s.proc = subprocess.Popen(args, cwd=HERE, env=env, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, creationflags=flags)
        threading.Thread(target=self.reader, args=(s, s.proc), daemon=True).start()
        self.set_status(s, f"● 執行中：{title}｜{d[0]}", OK)
        self.refresh_tile(s)
        if s is self.cur:
            self.refresh_buttons()
        self._save_state()

    def start_all(self):
        """把還沒在跑、而且模擬器開著的每一台都開始（一台都沒開著就全部試），每台間隔 1.5 秒。"""
        todo = [s for s in sorted(self.slots.values(), key=lambda s: s.index) if not s.proc]
        self.queued = [self.root.after(1500 * k, lambda s=s: self.start_slot(s))
                       for k, s in enumerate([s for s in todo if s.up] or todo)]

    def reader(self, s, p):
        with p.stdout:
            for raw in p.stdout:
                self.q.put(("log", s, raw.decode("utf-8", "replace")))
        p.wait()
        self.q.put(("done", s, p, p.returncode))

    def stop(self, s=None, sync=False):
        s = s or self.cur
        p = s.proc
        if p and p.poll() is None:
            if s is self.cur:
                self.stop_btn.set_enabled(False)
            # trial.py 會再開子程式，要連子程序一起停；平常放背景避免卡住視窗
            def kill():
                try:
                    subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True,
                                   timeout=5, creationflags=NOWIN)
                except (OSError, subprocess.SubprocessError):
                    try:
                        p.kill()
                    except OSError:
                        pass
            if sync:
                kill()
            else:
                threading.Thread(target=kill, daemon=True).start()
                self.write(s, "已停止\n", "warn")

    def stop_all(self):
        for a in self.queued:
            self.root.after_cancel(a)
        self.queued = []
        for s in self.slots.values():
            self.stop(s)

    def pump(self):
        wrote = set()
        try:
            while True:
                kind, *val = self.q.get_nowait()
                if kind == "log":
                    self.write_line(val[0], val[1], flush=False)
                    wrote.add(val[0])
                elif kind == "done":
                    s, proc, rc = val
                    if proc is s.proc:
                        s.proc = None
                        ok = rc == 0
                        s.closed = rc == EXIT_CLOSED
                        text = CLOSED_TEXT if s.closed else "✓ 完成" if ok else f"結束（代碼 {rc}）"
                        self.set_status(s, text, OK if ok else WARN)
                        self.refresh_tile(s)
                        if s is self.cur:
                            self.refresh_buttons()
                elif kind == "adb":
                    s = self.slots.get(val[0])
                    if s:
                        s.adb = val[1]
                        if s is self.cur:       # 別台的結果不顯示在這台
                            self.show_adb(s)
                elif kind == "emus":
                    self.polling = False
                    self.apply_emus(val[0])
        except queue.Empty:
            pass
        for s in wrote:
            self._flush_log(s)
        self.root.after(100, self.pump)

    def write_line(self, s, line, flush=True):
        """bot 輸出上色：時間灰、巨石觸發藍、錯誤紅、正確格數綠。"""
        m = re.match(r"^(\d\d:\d\d:\d\d )(.*)$", line, re.S)
        if m:
            self.write(s, m.group(1), "time", flush=False)
            line = m.group(2)
        if "Error" in line or "Traceback" in line or "沒反應" in line:
            tag = "bad"
        elif "位置正確" in line:
            tag = "good"
        elif "巨石觸發" in line:
            tag = "boulder"
        else:
            tag = None
        self.write(s, line, tag, flush=flush)

    def _flush_log(self, s):
        if int(s.log.index("end-1c").split(".")[0]) > 2000:
            s.log.delete("1.0", "500.0")
        s.log.see("end")

    def write(self, s, text, tag=None, flush=True):
        s.log.insert("end", text, tag)
        if flush:
            self._flush_log(s)

    def on_close(self):
        for s in self.slots.values():
            self.stop(s, sync=True)
        self.root.destroy()


def _clean_old_unpack():
    """exe 每次啟動都解壓一份到 %TEMP%\\_MEI…（約 80 MB），正常關閉會自己刪掉，被強制結束或當機就一直留著。
    這裡把以前留下的清掉：只認裡面有 templates_boss 的（我們自己的）；改得了資料夾名稱 = 沒有程式在用，才刪。"""
    mine = getattr(sys, "_MEIPASS", None)
    if not mine:
        return
    for d in glob.glob(os.path.join(os.path.dirname(mine), "_MEI*")):
        if os.path.normcase(d) == os.path.normcase(mine) or not os.path.isdir(os.path.join(d, "templates_boss")):
            continue
        try:
            os.rename(d, d + "_old")
        except OSError:
            continue            # 還有程式在用（例如開了兩個啟動器）
        shutil.rmtree(d + "_old", ignore_errors=True)


def _dispatch_subcommand(argv):
    """打包成 exe 時，啟動器／trial.py 用 `exe --run <script.py> [args...]` 呼叫子腳本。"""
    if len(argv) < 2 or argv[0] != "--run":
        return False
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
            except (OSError, ValueError):
                pass
    target = os.path.basename(argv[1])
    sys.argv = [target] + argv[2:]
    if target == "juniu.py":
        import juniu
        juniu.run_forever()
    elif target == "daozhuan.py":
        import daozhuan
        daozhuan.run_forever()
    elif target == "bot.py":
        import bot
        bot.run_forever()
    elif target == "trial.py":
        import trial
        trial.main()
    elif target == "setup_layout.py":
        import setup_layout
        setup_layout.main()
    elif target == "restart_practice.py":
        import restart_practice
        if "--enter" in sys.argv:
            restart_practice.enter()
        elif "--fresh" in sys.argv:
            sys.exit(0 if restart_practice.fresh() else 1)
        else:
            restart_practice.main()
    else:
        print(f"未知子腳本：{target}", file=sys.stderr)
        sys.exit(2)
    return True


if __name__ == "__main__":
    try:
        if _dispatch_subcommand(sys.argv[1:]):
            sys.exit(0)
    except Exception:
        # 無主控台的 exe 遇到沒接住的例外會跳對話框卡住不退出，啟動器就一直顯示「執行中」→ 印出來直接結束
        import traceback
        if sys.stderr is not None:
            traceback.print_exc()
        sys.exit(1)
    try:   # 高 DPI 螢幕字不要糊
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass
    threading.Thread(target=_clean_old_unpack, daemon=True).start()
    root = tk.Tk()
    app = App(root)
    # 命令列直接開跑：launcher.py --index 1 --mode 練習測試 --secs 300
    argv = sys.argv[1:]

    def opt(k):
        return argv[argv.index(k) + 1] if k in argv and argv.index(k) + 1 < len(argv) else None
    if opt("--index") and opt("--index").isdigit() and int(opt("--index")) in app.slots:
        app.pick_slot(app.slots[int(opt("--index"))])
    if opt("--mode"):
        hit = [i for i, m in enumerate(MODES) if opt("--mode") in m[0]]
        if hit:
            app.pick_mode(hit[0])
            if opt("--secs"):
                app.secs.set(opt("--secs"))
            root.after(800, app.start)
    root.mainloop()
