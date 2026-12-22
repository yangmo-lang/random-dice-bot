"""自動黑盒子：長時間掛機時自動留下事故證據，事後不用人工截圖就能逐格找出早夭原因。

1. 事件存證 logs/events/：巨石沒反應（沉默）、boss 現身出口／左路、boss 出場逾時 → 存當下原圖（最多 EVENT_MAX 張）。
2. 事故慢動作回放 logs/crash/<時間>_<原因>/：記憶體裡一直保留最近 RING_SEC 秒、每 RING_EVERY 秒一張的半解析度畫面
   （平常完全不寫硬碟）；遇到版面跑掉、第 15 回合騎士、戰中掉出對戰畫面、程式例外、雷電／遊戲恢復時才一次倒出來，
   附當下原圖 now_full.jpg 與 info.txt（最多保留 CRASH_KEEP 份）。
   畫面完全沒變（模擬器凍結）時不覆蓋緩衝，保住凍結「之前」的畫面。
3. 高回合樣本 logs/milestones/：首次到 MILESTONES 回合各存一張永久樣本；45 回合後右上卡片 +N 認不出來
   （新倍率 +8／+24／+10／+30…）時，每個 500 回合級距的單、雙數波各存一張，之後拿來補模板。

所有方法都吞掉例外：黑盒子出任何問題都不能影響主程式。
"""
import collections
import glob
import os
import queue
import shutil
import threading
import time

import numpy as np

RING_SEC = 5.0          # 事故前保留幾秒
RING_EVERY = 0.25       # 緩衝取樣間隔（秒）
EVENT_MAX = 100         # logs/events/ 最多幾張
CRASH_KEEP = 30         # logs/crash/ 最多幾份
EVENT_GAP = 3.0         # 同一原因的事件存證最短間隔（秒）
CRASH_GAP = 20.0        # 同一原因的事故回放最短間隔（秒）
QUALITY = 88
RING_QUALITY = 82
MILESTONES = (1001, 1002, 1501, 1502, 2001, 2002, 2501, 2502, 3001, 3002, 3501, 3502,
              4001, 4002, 4501, 4502, 10000, 10001)
REASONS = {
    "layout": "版面跑掉",
    "knight": "第 15 回合騎士出生後 3 秒（每場存一份：打了幾發、有沒有被換盤）",
    "offbattle": "戰中掉出對戰畫面（含比賽結束）",
    "silence": "巨石觸發沒反應（被沉默？）",
    "bossexit": "boss 現身出口（出生偵測漏掉）",
    "bossleft": "boss 現身左路（出生偵測漏掉）",
    "timeout": "boss 出場逾時",
    "waveocr": "回合數讀不到，依橫幅推算（之後補模板用）",
    "bossorder": "上方 boss 圖示跟固定輪替不符（遊戲改順序？）",
    "exception": "程式例外",
    "ldrecover": "雷電／遊戲恢復（凍結、adb 斷線）",
}


def _stamp(t):
    return time.strftime("%Y%m%d_%H%M%S", time.localtime(t)) + f"_{int(t * 100) % 100:02d}"


class BlackBox:
    def __init__(self, root, enabled=True, async_io=True):
        self.root = root
        self.enabled = enabled
        self.async_io = async_io
        self.ring = collections.deque(maxlen=int(round(RING_SEC / RING_EVERY)))
        self.last_feed = -1e9
        self.last_sig = None
        self.last_event = {}
        self.last_crash = {}
        self.seen_keys = set()
        self.q = None
        self.n_event = self.n_crash = self.n_mile = 0
        self.wave_seen, self.wave_since, self.wave_checked = None, 0.0, True

    def _dir(self, sub):
        return os.path.join(self.root, sub)

    # ---- 環形緩衝 ----
    def feed(self, img, now):
        """每輪呼叫：每 RING_EVERY 秒收一張半解析度畫面；畫面跟上一張一模一樣（凍結）就不收。"""
        if not self.enabled or img is None:
            return
        try:
            if now - self.last_feed < RING_EVERY:
                return
            small = np.ascontiguousarray(np.asarray(img)[::2, ::2, :3])   # 跨步切片 → 一定是新複本
            sig = hash(small[::8, ::8].tobytes())
            if sig == self.last_sig:
                return
            self.last_sig = sig
            self.last_feed = now
            self.ring.append((now, small))
        except Exception:
            pass

    # ---- 單張事件 ----
    def event(self, reason, img, now=None, info=""):
        if not self.enabled or img is None:
            return None
        try:
            now = time.time() if now is None else now
            if now - self.last_event.get(reason, -1e9) < EVENT_GAP:
                return None
            self.last_event[reason] = now
            name = os.path.join(self._dir("events"), f"ev_{_stamp(now)}_{reason}.jpg")
            self._submit(("event", name, np.asarray(img)[:, :, :3].copy(), True))
            self.n_event += 1
            return name
        except Exception:
            return None

    # ---- 事故慢動作回放 ----
    def dump(self, reason, img=None, now=None, info=""):
        if not self.enabled:
            return None
        try:
            now = time.time() if now is None else now
            if now - self.last_crash.get(reason, -1e9) < CRASH_GAP:
                return None
            self.last_crash[reason] = now
            d = os.path.join(self._dir("crash"), f"{_stamp(now)}_{reason}")
            cur = None if img is None else np.asarray(img)[:, :, :3].copy()
            self._submit(("crash", d, list(self.ring), cur, now, reason, info))
            self.n_crash += 1
            return d
        except Exception:
            return None

    # ---- 高回合樣本 ----
    def wave_tick(self, img, wave, now, card_fn):
        """每輪呼叫：回合數變了先記時間，同一回合穩定 1 秒後（卡片圖示已換好）才檢查一次是否要存樣本。"""
        if not self.enabled or wave is None:
            return None
        try:
            if wave != self.wave_seen:
                self.wave_seen, self.wave_since, self.wave_checked = wave, now, False
                return None
            if self.wave_checked or wave < 45 or now - self.wave_since < 1.0:
                return None
            self.wave_checked = True
            return self.on_wave(img, wave, card_fn(img))
        except Exception:
            return None

    def on_wave(self, img, wave, cb):
        if not self.enabled or img is None or wave is None:
            return None
        try:
            saved = None
            md = self._dir("milestones")
            if wave in MILESTONES and ("m", wave) not in self.seen_keys:
                self.seen_keys.add(("m", wave))
                name = os.path.join(md, f"wave_{wave:05d}.jpg")
                if not os.path.exists(name):
                    self._submit(("event", name, np.asarray(img)[:, :, :3].copy(), False))
                    self.n_mile += 1
                    saved = name
            if wave >= 45 and cb is None:
                tier, par = (wave - 1) // 500, ("odd" if wave % 2 else "even")
                if ("c", tier, par) not in self.seen_keys:
                    self.seen_keys.add(("c", tier, par))
                    pref = os.path.join(md, f"card_unknown_t{tier}_{par}_")
                    if not glob.glob(pref + "*.jpg"):
                        name = pref + f"w{wave}.jpg"
                        self._submit(("event", name, np.asarray(img)[:, :, :3].copy(), False))
                        self.n_mile += 1
                        saved = saved or name
            return saved
        except Exception:
            return None

    def summary(self):
        return f"黑盒子：事件 {self.n_event}、事故回放 {self.n_crash}、高回合樣本 {self.n_mile}"

    # ---- 寫檔 ----
    def _submit(self, job):
        if not self.async_io:
            self._do(job)
            return
        if self.q is None:
            self.q = queue.Queue(maxsize=8)
            threading.Thread(target=self._worker, daemon=True).start()
        try:
            self.q.put_nowait(job)
        except queue.Full:
            pass

    def _worker(self):
        while True:
            job = self.q.get()
            try:
                self._do(job)
            except Exception:
                pass
            finally:
                self.q.task_done()

    def flush(self, timeout=None):
        """等背景寫檔做完（測試、程式結束前用）；timeout 秒後放棄，寫檔卡住也不擋程式結束。"""
        if self.q is None:
            return
        t0 = time.time()
        while self.q.unfinished_tasks and (timeout is None or time.time() - t0 < timeout):
            time.sleep(0.02)

    def _do(self, job):
        from PIL import Image
        if job[0] == "event":
            _, name, arr, prune = job
            d = os.path.dirname(name)
            os.makedirs(d, exist_ok=True)
            Image.fromarray(arr).save(name, quality=QUALITY)
            if prune:
                self._prune(sorted(glob.glob(os.path.join(d, "ev_*.jpg"))), EVENT_MAX, False)
            return
        _, d, frames, cur, t_end, reason, info = job
        os.makedirs(d, exist_ok=True)
        rows = [f"原因：{REASONS.get(reason, reason)}（{reason}）",
                f"時間：{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(t_end))}"]
        if info:
            rows.append(f"狀態：{info}")
        rows.append(f"回放：{len(frames)} 張（半解析度，檔名為相對事故時間的秒數；now_full.jpg 為當下原圖）")
        for k, (t, arr) in enumerate(frames):
            Image.fromarray(arr).save(os.path.join(d, f"f{k:02d}_{t - t_end:+.2f}s.jpg"), quality=RING_QUALITY)
        if cur is not None:
            Image.fromarray(cur).save(os.path.join(d, "now_full.jpg"), quality=QUALITY)
        with open(os.path.join(d, "info.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(rows) + "\n")
        root = os.path.dirname(d)
        self._prune(sorted(p for p in glob.glob(os.path.join(root, "*")) if os.path.isdir(p)), CRASH_KEEP, True)

    @staticmethod
    def _prune(paths, keep, is_dir):
        for p in paths[:-keep] if keep > 0 else paths:
            try:
                shutil.rmtree(p) if is_dir else os.remove(p)
            except OSError:
                pass
