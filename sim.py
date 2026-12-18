"""離線模擬器：拿錄影的畫面當截圖，跑 juniu.py 或 bot.py 的主迴圈（不碰雷電、不連 adb）。

用法：
    python -X utf8 sim.py juniu mon4              # 跑 juniu，印出完整 log
    python -X utf8 sim.py bot mon4 --boss         # 只印 boss／維持期相關行
    python -X utf8 sim.py compare mon4            # juniu 跟 bot 各跑一次，比較 boss 相關 log
    python -X utf8 sim.py juniu mon3 --spacing 10 --first 98 --last 120 --boss

模擬的東西：
- c.screencap 依序讀資料夾的幀：虛擬時鐘跟著幀時間走，回傳「時間 <= 現在」的最新一張。
  mon4 的檔名就是 unix 時間戳；其他資料夾（m###.png、f###.png）沒有時間，用 --spacing 秒排（預設 1 秒，mon3 預設 10 秒）。
- time.time／time.sleep／time.strftime 用虛擬時鐘；c.tap／swipe／drag_cell／shell／_service 只記錄不送出。
- Dash 關掉（不寫 dash/state.json）、不降低程序優先權、不寫 logs/、recover.Watchdog 換成假的。
- in_battle、boss_info、field 等辨識照真的算（模擬器只換掉輸入輸出）。
跑完會刪掉 logs/ 裡的 bot_1970*.log、juniu_1970*.log。
"""
import os as _os
_os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
_os.environ.setdefault("RDBOT_DECK", "巨扭")

import bisect
import glob
import io
import os
import re
import subprocess
import sys
import time

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
DEFAULT_SPACING = {"mon3": 10.0}
BOSS_RE = re.compile(r"boss|騎士|維持期|版面跑掉|版面排好")


class SimEnd(BaseException):
    """錄影放完了。"""


class Clock:
    def __init__(self, t):
        self.now = t

    def advance(self, s):
        self.now += max(0.0, float(s))


class Frames:
    def __init__(self, folder, spacing, first=0, last=None, degrade=False):
        self.degrade = degrade
        d = folder if os.path.isabs(folder) else os.path.join(HERE, folder)
        fs = [f for f in os.listdir(d) if f.lower().endswith((".png", ".jpg"))]

        def num(f):
            try:
                return float(os.path.splitext(f)[0])
            except ValueError:
                return None
        if all(num(f) is not None for f in fs):
            fs.sort(key=num)
            ts = [num(f) for f in fs]
        else:
            fs.sort(key=lambda s: [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)])
            base = time.mktime((2026, 12, 16, 12, 0, 0, 0, 0, -1))
            ts = [base + i * spacing for i in range(len(fs))]
        sl = slice(first, None if last is None else last + 1)
        self.files = [os.path.join(d, f) for f in fs[sl]]
        self.ts = ts[sl]
        self.gap = float(np.median(np.diff(self.ts))) if len(self.ts) > 1 else 1.0
        self._i, self._img = -1, None

    def at(self, t):
        if t > self.ts[-1] + self.gap:
            raise SimEnd()
        i = max(0, bisect.bisect_right(self.ts, t) - 1)
        if i != self._i:
            im = Image.open(self.files[i]).convert("RGB")
            if self.degrade:    # 模擬螢幕 125% 縮放：縮到 439x781 再照 core 的方式放大回 540x960
                import core as c
                im = im.resize((439, 781), Image.BILINEAR).resize((540, 960), c.SCALE_METHOD)
            self._img = np.array(im)
            self._i = i
        return self._img


class FakeDash:
    def __init__(self, *a, **k):
        pass

    def update(self, *a, **k):
        pass


class FakeWatchdog:
    """假的 recover.Watchdog：不碰 adb／雷電。"""
    ticks = 0

    def __init__(self, log=print, **k):
        pass

    def tick(self, img, in_battle_now):
        FakeWatchdog.ticks += 1

    def summary(self):
        return "模擬（假的 Watchdog）"


_REAL = {"time": time.time, "sleep": time.sleep, "strftime": time.strftime, "localtime": time.localtime}


def restore_time():
    """把 time.time／sleep／strftime 還原成真的（測試一個接一個跑時用）。"""
    time.time, time.sleep, time.strftime = _REAL["time"], _REAL["sleep"], _REAL["strftime"]


def install(frames, cost, record_dir, mods):
    import core as c
    clock = Clock(frames.ts[0])
    real_strftime = _REAL["strftime"]
    real_localtime = _REAL["localtime"]
    time.time = lambda: clock.now
    time.sleep = lambda s: clock.advance(s)
    time.strftime = lambda fmt, t=None: real_strftime(fmt, t if t is not None else real_localtime(clock.now))
    log = []

    def screencap():
        clock.advance(cost)
        return frames.at(clock.now)

    def tap(x, y):
        log.append(("tap", (x, y), clock.now))
        clock.advance(0.05)

    def swipe(x1, y1, x2, y2, ms=250):
        log.append(("swipe", (x1, y1, x2, y2), clock.now))
        clock.advance(ms / 1000 + 0.05)

    def drag_cell(a, b, ms=250):
        log.append(("drag", (a, b), clock.now))
        clock.advance(ms / 1000 + 0.05)

    def shell(cmd):
        log.append(("shell", cmd, clock.now))

    c.screencap = screencap
    c.tap, c.swipe, c.drag_cell, c.shell = tap, swipe, drag_cell, shell
    c._service = lambda service, timeout=15: b"mCurrentFocus=Window{royaldice}"
    c.reconnect = lambda: None
    c._MONKEY.run = lambda lines, gaps=None: False
    for m in mods:
        for name in ("Dash",):
            if hasattr(m, name):
                setattr(m, name, FakeDash)
        for name in ("_tee_log", "_prune_files", "_prune_logs"):
            if hasattr(m, name):
                setattr(m, name, lambda: None)
        if hasattr(m, "lower_priority"):
            m.lower_priority = lambda: "模擬：不動優先權"
        if hasattr(m, "Watchdog"):
            m.Watchdog = FakeWatchdog
        if hasattr(m, "LD_AUTO_RESTART"):
            m.LD_AUTO_RESTART = False
        if hasattr(m, "RECORD_LATE"):
            m.RECORD_LATE = bool(record_dir)
            if record_dir:
                m.LATE_DIR = record_dir
    return clock, log


def cleanup_logs():
    for pat in ("bot_1970*.log", "juniu_1970*.log"):
        for f in glob.glob(os.path.join(HERE, "logs", pat)):
            try:
                os.remove(f)
            except OSError:
                pass


def run(target, folder, spacing=None, first=0, last=None, cost=0.03, record_dir=None, extra=(), degrade=False):
    """回傳 (輸出文字, 動作紀錄, 結束時的虛擬時間)。"""
    spacing = spacing or DEFAULT_SPACING.get(os.path.basename(folder.rstrip("/\\")), 1.0)
    frames = Frames(folder, spacing, first, last, degrade)
    import bot as B
    mods = [B]
    try:
        import recover
        mods.append(recover)
    except ImportError:
        pass
    B.apply_deck("巨扭")
    if target == "juniu":
        import juniu as J
        mods.append(J)
        entry = lambda: J.main(list(extra))
    else:
        sys.argv = ["bot.py"] + list(extra)
        entry = B.main
    clock, log = install(frames, cost, record_dir, mods)
    buf = io.StringIO()
    old = sys.stdout
    sys.stdout = buf
    try:
        entry()
    except SimEnd:
        pass
    finally:
        sys.stdout = old
        restore_time()
        cleanup_logs()
    return buf.getvalue(), log, clock.now


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("target", choices=["juniu", "bot", "compare"])
    ap.add_argument("folder", nargs="?", default="mon4")
    ap.add_argument("--spacing", type=float, default=None, help="沒有時間戳的資料夾，幀間隔幾秒")
    ap.add_argument("--first", type=int, default=0)
    ap.add_argument("--last", type=int, default=None)
    ap.add_argument("--cost", type=float, default=0.03, help="每次截圖＋辨識的虛擬耗時（秒）")
    ap.add_argument("--boss", action="store_true", help="只印 boss／維持期相關行")
    ap.add_argument("--degrade", action="store_true", help="幀先縮到 439x781 再放大回 540x960（模擬 125%% 縮放的視窗擷取）")
    ap.add_argument("--late-dir", default=None, help="開 45 回合後錄影，存到這個資料夾")
    a = ap.parse_args()
    if a.target == "compare":
        outs = {}
        for t in ("juniu", "bot"):
            cmd = [sys.executable, "-X", "utf8", __file__, t, a.folder, "--boss", "--cost", str(a.cost)]
            if a.degrade:
                cmd += ["--degrade"]
            if a.spacing:
                cmd += ["--spacing", str(a.spacing)]
            if a.first:
                cmd += ["--first", str(a.first)]
            if a.last is not None:
                cmd += ["--last", str(a.last)]
            outs[t] = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8").stdout.splitlines()
        # 維持期行只有 juniu 有；小丑訊息 juniu 把「格 N」換成第幾行第幾列，先正規化再比；
        # 「升級」juniu 維持期 10 秒才按一次，跟 boss 判斷無關 → 拿掉
        def norm(ls):
            return [re.sub(r"；升級", "", re.sub(r"（(?:格 \d+|第\d+行第\d+列)）", "（格）", l)) for l in ls
                    if "維持期" not in l and "版面" not in l]
        j, b = norm(outs["juniu"]), norm(outs["bot"])
        print("=== juniu ===")
        print("\n".join(outs["juniu"]))
        print("=== bot ===")
        print("\n".join(outs["bot"]))
        print("=== 兩邊 boss 相關 log", "完全一致" if j == b else "不一致 ===")
        if j != b:
            import difflib
            print("\n".join(difflib.unified_diff(b, j, "bot", "juniu", lineterm="")))
        return
    text, log, end = run(a.target, a.folder, a.spacing, a.first, a.last, a.cost, a.late_dir, degrade=a.degrade)
    lines = text.splitlines()
    if a.boss:
        lines = [l for l in lines if BOSS_RE.search(l)]
    print("\n".join(lines))
    kinds = {}
    for k, *_ in log:
        kinds[k] = kinds.get(k, 0) + 1
    print(f"--- 模擬結束 {time.strftime('%H:%M:%S', time.localtime(end))}，動作 {kinds}", file=sys.stderr)


if __name__ == "__main__":
    main()
