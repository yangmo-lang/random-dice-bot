"""手機版：同一套腳本直接在 Android 手機上跑（App 用 Java 錄螢幕和點擊，Chaquopy 內嵌 Python）。

電腦版碰雷電／adb 的部分在這裡整組換掉：
- View：手機整張畫面 ↔ 腳本的 540x960 座標。
- Finder：在手機畫面裡找對戰畫面在哪、多大（平板、摺疊機、橫放、黑邊、分割畫面都不一樣）。
- Device：把 App 給的 Java 物件包成 core 的 screencap／tap／swipe。遊戲不在最前面時什麼都不點。
- run()：App 在背景執行緒呼叫，跑完回傳給人看的一行字。

模組最上面不可以 import core／bot 等：run() 要先換掉 core 才能 import 其他的。
"""
import json
import math
import os
import sys
import time
import traceback
import warnings

import numpy as np
from PIL import Image

GAME = "com.percent.royaldice"
# 每次開始都要重新載入的自家模組
MODULES = ("bot", "juniu", "daozhuan", "vision", "pips", "recover", "ld_disk", "blackbox", "restart_practice", "spread", "core")
FIRST_FRAME_WAIT = 5.0      # 一開始最多等幾秒要收到畫面
AWAY_LOG_EVERY = 30.0       # 遊戲不在最前面時，最多每幾秒講一次
ANCHOR_OK = 0.65            # 範本相似度達到這個才算找到對戰畫面
SEARCH_EVERY = 4.0          # 找不到時最少隔幾秒才再整張找一次
WINDOW_SETTLE = 1.0         # 遊戲視窗要維持這麼久才算真的變了（動畫中會亂跳）
ODD_AFTER = 10.0            # 背景對不上、錄到全黑，連續這麼久才講


class Stopped(SystemExit):
    """使用者按停止、或錄螢幕被系統停掉。用 SystemExit 是因為主程式的「出錯就重來」不接它，會正常收尾。"""

    def __init__(self, reason=""):
        super().__init__(0)
        self.reason = reason


def fit(l, t, r, b):
    """範圍內放得下的最大 9:16、置中：(左, 上, k)，k = 腳本的 1 單位是幾像素。"""
    k = min((r - l) / 540, (b - t) / 960)
    return (l + (r - l - 540 * k) / 2, t + (b - t - 960 * k) / 2, k)


class View:
    """手機整張畫面和腳本的 540x960 互換。screen = 手機真正的像素（點擊用）；frame = App 給的影像大小。
    place = (左, 上, k)：對戰畫面在螢幕上的位置，大小是 540k × 960k。"""

    def __init__(self, screen_w, screen_h, frame_w, frame_h, place=None):
        self.screen_w, self.screen_h = screen_w, screen_h
        self.frame_w, self.frame_h = frame_w, frame_h
        self.size = (screen_w, screen_h, frame_w, frame_h)
        self.place = place or fit(0, 0, screen_w, screen_h)

    def image(self, rgba):
        """rgba 是長度 frame_w*frame_h*4 的一維 uint8；回傳新的 (960, 540, 3) RGB。超出手機畫面的部分補黑。"""
        fw, fh = self.frame_w, self.frame_h
        a = rgba.reshape(fh, fw, 4)
        out = np.zeros((960, 540, 3), np.uint8)
        f = fw / self.screen_w
        x, y, k = self.place
        x0, y0, w, h = x * f, y * f, 540 * k * f, 960 * k * f
        if abs(w - 540) < 1e-6 and abs(x0 - round(x0)) < 1e-6 and abs(y0 - round(y0)) < 1e-6:
            X, Y = round(x0), round(y0)
            l, r, t, b = max(X, 0), min(X + 540, fw), max(Y, 0), min(Y + 960, fh)
            if r > l and b > t:
                out[t - Y:b - Y, l - X:r - X] = a[t:b, l:r, :3]
            return out
        left = max(0, math.ceil(-x0 - 1e-6))
        right = max(0, math.ceil(x0 + w - fw - 1e-6))
        above = max(0, math.ceil(-y0 - 1e-6))
        below = max(0, math.ceil(y0 + h - fh - 1e-6))
        src = a
        if left or right or above or below:     # Pillow 的 box 不能超出影像：先補黑
            src = np.zeros((fh + above + below, fw + left + right, 4), np.uint8)
            src[above:above + fh, left:left + fw] = a
        sh, sw = src.shape[:2]
        im = Image.frombuffer("RGBX", (sw, sh), src, "raw", "RGBX", 0, 1)
        box = (max(0.0, x0 + left), max(0.0, y0 + above), min(float(sw), x0 + w + left), min(float(sh), y0 + h + above))
        out[:] = np.asarray(im.resize((540, 960), Image.BILINEAR, box=box))[:, :, :3]
        return out

    def point(self, x, y):
        """腳本座標 → 手機真正的像素。"""
        left, top, k = self.place
        return (float(min(max(left + x * k, 0), self.screen_w - 1)), float(min(max(top + y * k, 0), self.screen_h - 1)))


def _fast_len(n):
    """不小於 n、只含 2、3、5 因數的長度（FFT 比較快）。"""
    while True:
        m = n
        for p in (2, 3, 5):
            while m % p == 0:
                m //= p
        if m == 1:
            return n
        n += 1


def _peak(row, i):
    """三點拋物線：(最高點離第 i 格多遠 -0.5～0.5, 比第 i 格高多少)。"""
    if 0 < i < len(row) - 1:
        a, b, c = row[i - 1], row[i], row[i + 1]
        d = a - 2 * b + c
        if d < 0:
            off = float(np.clip((a - c) / (2 * d), -0.5, 0.5))
            return off, float((c - a) * off / 4)
    return 0.0, 0.0


class Finder:
    """用範本找對戰畫面。範本是腳本畫面第 690～960 行的綠色通道（背景機械、SP 圖示幾乎不變）：
    多場合作、練習實錄取中位數，會變的地方和帳號、牌組專屬的部分用 mask 蓋掉。"""

    def __init__(self, path):
        with np.load(path) as z:
            self.gray, self.mask = z["gray"].astype(np.float32), z["mask"]
        self.idx = np.flatnonzero(self.mask)
        t = self.gray.ravel()[self.idx]
        self.t = t - t.mean()
        self.tt = float((self.t * self.t).sum())
        self._tpl, self._fft = {}, {}

    def score(self, img540):
        """540x960 的圖在範本位置的相似度（遮罩內的正規化相關，-1～1）。"""
        v = img540[690:960, :, 1].ravel()[self.idx].astype(np.float32)
        v -= v.mean()
        d = float((v * v).sum()) * self.tt
        return float((v * self.t).sum()) / math.sqrt(d) if d > 0 else 0.0

    def refine(self, view, rgba, place):
        """search 找到的位置再挪一點點，看換算出來的 540x960 哪裡最像（大小差一點點，上下就差到 1 單位）。
        回 (位置, 相似度)，view.place 會被改掉。"""
        def score(p):               # p = (範本中心 x, y, k)：用中心當基準，改大小時範本才不會跑掉
            view.place = (p[0] - 270 * p[2], p[1] - 824 * p[2], p[2])
            return self.score(view.image(rgba))

        x, y, k = place
        p = [x + 270 * k, y + 824 * k, k]
        best = score(p)
        for step in (0.5, 0.25):    # 腳本單位
            for i, d in ((2, step * k / 270), (0, step * k), (1, step * k), (2, step * k / 270)):
                for d in (d, -d):
                    moved = 0
                    while moved < 4:
                        q = list(p)
                        q[i] += d
                        s = score(q)
                        if s <= best:
                            break
                        p, best, moved = q, s, moved + 1
                    if moved:
                        break
        k = p[2]
        return (p[0] - 270 * k, p[1] - 824 * k, k), best

    def forget(self):
        """整張找的暫存約 40 MB，找到以後就用不到了。"""
        self._tpl, self._fft = {}, {}

    def _template(self, width):
        """對戰畫面寬 width 時的範本：(去掉平均的灰階, 遮罩, 點數, 平方和)。"""
        if width not in self._tpl:
            size = (width, 268 * width // 540)      # 268 行：縮成 1/4 還是整數
            small = [np.asarray(Image.fromarray(a[:268].astype(np.float32)).resize(size, Image.BOX))
                     for a in (self.gray * self.mask, self.mask)]
            m = small[1] > 0.5
            t = np.where(m, small[0] / np.maximum(small[1], 1e-6), 0.0)
            t = np.where(m, t - t[m].mean(), 0.0)
            self._tpl[width] = t, m.astype(np.float32), int(m.sum()), float((t * t).sum())
        return self._tpl[width]

    def _match(self, plane, area, k, width):
        """在 plane 的 area 裡、假設 1 單位 = k 像素時最像的地方：(相似度, 範本左上 x, y)；放不下回 None。"""
        t, m, n, tt = self._template(width)
        th, tw = t.shape
        s = width / (540 * k)
        l, top, r, b = area
        w, h = int((r - l) * s + 1e-6), int((b - top) * s + 1e-6)
        if w < tw or h < th:
            return None
        box = (l, top, min(r, l + w / s), min(b, top + h / s))
        img = np.array(plane.resize((w, h), Image.BILINEAR, box=box), np.float64)
        img -= img.mean()
        shape = (_fast_len(h), _fast_len(w))
        if (width, shape) not in self._fft:
            self._fft[width, shape] = np.conj(np.fft.rfft2(t, shape)), np.conj(np.fft.rfft2(m, shape))
        ft, fm = self._fft[width, shape]
        f1 = np.fft.rfft2(img, shape)
        num, s1, s2 = (np.fft.irfft2(a, shape)[:h - th + 1, :w - tw + 1]
                       for a in (f1 * ft, f1 * fm, np.fft.rfft2(img * img, shape) * fm))
        var = s2 - s1 * s1 / n
        flat = var < n * 25             # 幾乎一片單色的地方不算
        ncc = np.where(flat, 0.0, num / np.sqrt(np.where(flat, 1.0, var) * tt))
        y, x = np.unravel_index(int(ncc.argmax()), ncc.shape)
        (dx, gx), (dy, gy) = _peak(ncc[y], x), _peak(ncc[:, x], y)
        # 分數也用內插的：只看整數格的話，不同大小之間會跟著對齊運氣跳
        return float(ncc[y, x]) + gx + gy, l + (x + dx) / s, top + (y + dy) / s

    def search(self, green, area):
        """在整張 frame 的綠色通道裡找對戰畫面：回 (左, 上, k, 相似度)（frame 像素）或 None。area = 搜尋範圍。"""
        pad = green.shape[1] // 32          # 對戰畫面貼齊邊緣時，稍大一點的 k 也要放得下
        plane = Image.fromarray(np.pad(green, pad))
        l, t, r, b = (v + pad for v in area)
        k_fit = fit(l, t, r, b)[2]

        def around(x, y, k, margin):
            return (max(l - pad, x - margin * k), max(t - pad, y - margin * k),
                    min(r + pad, x + (540 + margin) * k), min(b + pad, y + (268 + margin) * k))

        def best(levels, width):
            found = [(self._match(plane, a, k, width), k) for k, a in levels]
            return [(hit[0], hit[1], hit[2], k) for hit, k in found if hit]

        # 粗找：大小每級差 1.5%，對戰畫面縮到寬 135
        n = int(math.log(1.02 / 0.5) / math.log(1.015)) + 1
        hits = best([(k_fit * 1.02 / 1.015 ** i, (l, t, r, b)) for i in range(n)], 135)
        if not hits:
            return None
        _, x, y, k = max(hits)
        # 細找兩次：範圍和級距一次比一次小
        for width, step, count, margin in ((270, 0.005, 4, 10), (540, 0.0025, 2, 4)):
            hits = best([(k * (1 + i * step), around(x, y, k, margin)) for i in range(-count, count + 1)], width)
            if not hits:
                return None
            i = max(range(len(hits)), key=lambda j: hits[j][0])
            score, x, y, k = hits[i]
        k *= 1 + _peak([h[0] for h in hits], i)[0] * step
        return (x - pad, y - pad - 690 * k, k, score)


class Device:
    """把 App 的 Java 物件包起來。j：frame(timeout_ms)、size()、window()、tap、swipe、stopped()、foreground()、log(text)。
    finder 有給就自動對位：找到對戰畫面後鎖定，旋轉、視窗改變、離開過遊戲才重找。"""

    def __init__(self, j, view, game=GAME, finder=None):
        self.j, self.view, self.game, self.finder = j, view, game, finder
        self.locked = False
        self.next_search = 0.0
        self.win = self.win_new = None      # 遊戲視窗；剛看到、還沒穩定的新值
        self.win_since = 0.0
        self.said_place = None
        self.odd, self.said_odd = {}, set()     # 怪狀況 → 從什麼時候開始；講過的不再講
        self.last = None            # 上一張畫面
        self.on_back = lambda: None     # 從別的 App 回到遊戲時叫
        self.count = {"tap": 0, "swipe": 0, "skip": 0, "fail": 0}

    def _say(self, text):
        self.j.log(time.strftime("%H:%M:%S ") + text)

    def _check_stop(self):
        why = self.j.stopped()
        if why:
            raise Stopped(str(why))

    def _wait_front(self):
        """遊戲不在最前面就停在這裡，回到遊戲才繼續：別的 App 的畫面不給腳本看，也不會點到。"""
        if self.j.foreground() == self.game:
            return
        said = -AWAY_LOG_EVERY
        while self.j.foreground() != self.game:
            self._check_stop()
            now = time.monotonic()
            if now - said >= AWAY_LOG_EVERY:
                said = now
                self._say("遊戲不在最前面，先暫停")
            time.sleep(0.2)
        self._say("回到遊戲，繼續")
        self.last = None                # 離開前的舊畫面不要再用
        self._unlock()
        self.on_back()

    def _unlock(self):
        self.locked, self.next_search = False, 0.0

    def _watch_window(self):
        win, now = tuple(self.j.window()), time.monotonic()
        if self.win is None:
            self.win = win
        elif win == self.win:
            self.win_new = None
        elif win != self.win_new:
            self.win_new, self.win_since = win, now
        elif now - self.win_since >= WINDOW_SETTLE:
            self.win = win
            self._unlock()

    def _area(self):
        """找對戰畫面的範圍（螢幕像素）：遊戲視窗，不合理就整個螢幕。"""
        sw, sh = self.view.screen_w, self.view.screen_h
        l, t, r, b = self.win
        if 0 <= l < r <= sw and 0 <= t < b <= sh and (r - l) * (b - t) >= 0.15 * sw * sh:
            return self.win
        return (0, 0, sw, sh)

    def _lock(self, place, score):
        self.view.place, self.locked = place, True
        self.finder.forget()
        x, y, k = place
        now = (x, y, 540 * k)
        if self.said_place is None or max(abs(a - b) for a, b in zip(now, self.said_place)) > k:
            self.said_place = now
            self._say(f"對戰畫面位置：左 {x:.0f}、上 {y:.0f}、寬 {540 * k:.0f}（相似度 {score:.2f}）")

    def _odd(self, text, on):
        """連續 ODD_AFTER 秒都這樣才講，只講一次。"""
        now = time.monotonic()
        if not on:
            self.odd.pop(text, None)
        elif text not in self.said_odd and now - self.odd.setdefault(text, now) >= ODD_AFTER:
            self.said_odd.add(text)
            self._say(text)

    def _align(self, rgba):
        """還沒鎖定時：依序試目前位置、遊戲視窗、整個螢幕，都不像才整張找。回傳這張的 540x960。"""
        import bot
        view, area = self.view, self._area()
        screen = fit(0, 0, view.screen_w, view.screen_h)
        usual = [fit(*area), screen]
        tried = []
        for place in dict.fromkeys([view.place] + usual):
            view.place = place
            img = view.image(rgba)
            score = self.finder.score(img)
            if score >= ANCHOR_OK:
                self._lock(place, score)
                return img
            tried.append((place, img))
        # 對戰中範本卻對不上：特效蓋住，或遊戲改版換了背景。位置看來是對的就照用，
        # 不整張找（會卡住一兩秒），也不鎖定，下一張再比
        seen = next(((place, img) for place, img in tried if bot.in_battle(img)), None)
        self._odd("對戰畫面的背景跟範本不同，照目前位置跑", seen is not None)
        if seen:
            view.place = seen[0]
            return seen[1]
        view.place = usual[0]
        now = time.monotonic()
        if now < self.next_search:
            return view.image(rgba)
        f = view.frame_w / view.screen_w
        green = rgba.reshape(view.frame_h, view.frame_w, 4)[:, :, 1]
        l, t, r, b = area
        hit = self.finder.search(green, (int(l * f), int(t * f), min(view.frame_w, round(r * f)),
                                         min(view.frame_h, round(b * f))))
        if hit and hit[3] >= ANCHOR_OK - 0.1:       # 粗略位置的分數偏低一點，細修完再判定
            (x, y, k), _ = self.finder.refine(view, rgba, tuple(v / f for v in hit[:3]))
            for u in usual:     # 跟標準位置幾乎一樣就用標準的精確值
                ux, uy, uk = u
                if max(abs(x - ux), abs(y - uy), abs(x + 540 * k - ux - 540 * uk),
                       abs(y + 960 * k - uy - 960 * uk)) < 3 * uk:
                    x, y, k = u
                    break
            view.place = (x, y, k)
            img = view.image(rgba)
            score = self.finder.score(img)
            if score >= ANCHOR_OK:
                self._lock(view.place, score)
        end = time.monotonic()
        self.next_search = end + max(SEARCH_EVERY, (end - now) * 10)
        if self.locked:
            return img
        view.place = usual[0]
        return view.image(rgba)

    def screencap(self):
        import core as c
        self._check_stop()
        self._wait_front()
        if self.finder:
            self._watch_window()
        t0 = time.monotonic()
        while True:
            self._check_stop()
            data = self.j.frame(40)
            if data is not None:
                size = tuple(self.j.size())
                if size != self.view.size:      # 旋轉、摺疊
                    self.view = View(*size)
                    self._unlock()
                    if self.finder:
                        self.finder.forget()
                    self._say(f"螢幕大小改變：{size[0]}x{size[1]}")
                rgba = np.frombuffer(data, np.uint8)
                self.last = (self._align if self.finder and not self.locked else self.view.image)(rgba)
                break
            if self.last is not None:
                break                   # 畫面沒變：回上一張
            if time.monotonic() - t0 >= FIRST_FRAME_WAIT:
                raise OSError("收不到手機畫面")
            time.sleep(0.01)
        self._odd("錄到的畫面全黑：這台手機（或雲手機）不讓 App 錄螢幕", self.last[::9, ::9].max() < 8)
        c.STATS["window"] += 1
        return self.last

    def _send(self, kind, act):
        """送一個觸控；遊戲不在最前面（或不知道）就不送，絕對不能點到別的 App（下一次抓圖會停下來等）。"""
        for k in range(2):
            self._check_stop()
            if self.j.foreground() != self.game:
                self.count["skip"] += 1
                return
            if act():
                self.count[kind] += 1
                time.sleep(0.04)        # 跟 core 的 monkey 一樣，太快下一個動作會漏
                return
            if not k:
                time.sleep(0.05)
        self.count["fail"] += 1
        self._say("觸控送不出去：" + ("點擊" if kind == "tap" else "拖曳"))

    def tap(self, x, y):
        X, Y = self.view.point(x, y)
        self._send("tap", lambda: self.j.tap(X, Y))

    def swipe(self, x1, y1, x2, y2, ms=250):
        X1, Y1 = self.view.point(x1, y1)
        X2, Y2 = self.view.point(x2, y2)
        self._send("swipe", lambda: self.j.swipe(X1, Y1, X2, Y2, max(1, int(ms))))

    def release(self, x=515, y=700):
        self.tap(x, y)


class _Time:
    """給主程式的 time：睡的時候也看有沒有按停止（出錯重來最長會等 60 秒）。"""

    def __init__(self, dev):
        self.dev = dev

    def __getattr__(self, name):
        return getattr(time, name)

    def sleep(self, s):
        end = time.monotonic() + s
        while True:
            self.dev._check_stop()
            left = end - time.monotonic()
            if left <= 0:
                return
            time.sleep(min(left, 0.3))


def wait_battle(dev, in_battle):
    """只辨識一次時先等：切換 App 的動畫跑完、進了對戰畫面才讀，不然只會讀到大廳。"""
    nap, said = _Time(dev).sleep, False
    while True:
        dev.screencap()                 # 遊戲不在最前面會停在這裡
        nap(1.5)
        if in_battle(dev.screencap()):
            return
        if not said:
            said = True
            dev._say("還沒進對戰，進去就會讀盤面")


def make_backend(dev):
    """recover.Watchdog 用的手機版後端：全部不碰雷電／adb。"""
    import recover

    class PhoneBackend(recover.Backend):
        def adb_alive(self, timeout=None):
            return True

        def adb_moving(self):
            return None             # recover 只會重抓畫面、不關遊戲

        def shell(self, cmd):
            pass

        def ld_running(self):
            return True

        def ld_quit(self):
            pass

        def ld_launch(self):
            pass

        def adb_connect(self):
            pass

        def fix_disk(self):
            return ""

        def disk_async(self):
            return False

        def guest_resets(self):
            return 0

        def boot_log(self):
            return "", False

        def booted(self):
            return True

        def game_in_front(self, strict=False):
            return True             # 使用者離開遊戲就是要暫停，不要把人拉回來

        def reset_capture(self):
            pass

        def ld_mem_mb(self):
            return None

    return PhoneBackend


def script_for(deck_name, deck_dict):
    """哪副牌組跑哪支主程式，規則同 launcher.build_cmd。"""
    if deck_name.startswith("巨扭"):
        return "juniu"
    if deck_dict.get("strategy") == "rewind":
        return "daozhuan"
    return "bot"


def install(c, dev, data_dir):
    """把 core 裡碰 Windows／雷電／adb 的函式換成手機版。
    drag_cell、res_dir 本來就呼叫這些全域名稱，不用換。"""
    def no_adb(*args, **kwargs):
        raise OSError("手機版沒有 adb")

    c.app_dir = lambda: data_dir
    c.screencap = c.screencap_raw = dev.screencap
    c.tap, c.swipe, c.release = dev.tap, dev.swipe, dev.release
    c.shell = lambda cmd: None
    c._service = c.adb = no_adb
    c.reconnect = c.reset_capture = lambda: None
    c.claim = lambda keep=True: None


class _LogWriter:
    """代替 sys.stdout／stderr：每一整行送給 j.log。"""
    encoding = "utf-8"

    def __init__(self, log):
        self.log, self.buf = log, ""

    def write(self, text):
        *lines, self.buf = (self.buf + text).split("\n")
        for line in lines:
            self.log(line)
        return len(text)

    def flush(self):
        pass                # 不完整的一行先存著

    def isatty(self):
        return False

    def close_line(self):
        if self.buf:
            self.log(self.buf)
            self.buf = ""


def run(j, data_dir, deck, args="", view=None):
    """跑一副牌組直到停止。data_dir 底下要有 templates／templates_boss／decks；紀錄寫到 data_dir/logs。"""
    path = os.path.join(data_dir, "decks", deck + ".json")
    try:
        with open(path, encoding="utf-8") as f:
            info = json.load(f)
    except (OSError, ValueError):
        return f"找不到牌組：{deck}"
    script = script_for(info.get("name", deck), info)

    keys = ("RDBOT_DECK", "RDBOT_LD_INDEX", "OPENBLAS_NUM_THREADS")
    old_env = {k: os.environ.get(k) for k in keys}
    old_argv, old_out, old_err = sys.argv, sys.stdout, sys.stderr
    out = _LogWriter(j.log)
    try:
        for name in MODULES:            # 每次開始都是乾淨的；numpy、PIL 不清
            sys.modules.pop(name, None)
        os.environ.update(RDBOT_DECK=path, RDBOT_LD_INDEX="0", OPENBLAS_NUM_THREADS="1")
        sys.argv = [script + ".py"] + args.split()
        sys.stdout = sys.stderr = out
        # arm64 的 numpy 偶爾誤報這句。同一批圖跟電腦比過：1,200 格讀數相同、沒有 NaN
        warnings.filterwarnings("ignore", message="invalid value encountered in matmul")
        if view is None:
            view = View(*j.size())
        dev = Device(j, view, finder=Finder(os.path.join(data_dir, "templates_phone", "anchor.npz")))

        import core
        install(core, dev, data_dir)
        import recover
        recover.Backend = make_backend(dev)
        mod = __import__(script)
        for m in {mod, sys.modules.get("bot", mod)}:
            m.time = _Time(dev)
            for flag in ("RECORD_BLACKBOX", "RECORD_LATE", "SAVE_DECOMP"):      # 手機上不需要錄影存檔
                if hasattr(m, flag):
                    setattr(m, flag, False)
        gap = sys.modules["bot"].GAP
        dev.on_back = lambda: setattr(gap, "last", None)    # 離開遊戲的時間不算「停頓」
        if "--dry" in sys.argv:
            wait_battle(dev, sys.modules["bot"].in_battle)
        mod.run_forever()
        return "跑完了"
    except Stopped as e:
        return f"已停止：{e.reason}"
    except SystemExit as e:
        return f"結束（代碼 {e.code}）"
    except Exception as e:
        for line in traceback.format_exc().splitlines():
            j.log(line)
        return "出錯：" + traceback.format_exception_only(type(e), e)[-1].strip()
    finally:
        out.close_line()
        for f in getattr(sys.stdout, "fs", ())[1:]:     # 主程式的 _tee_log 開的紀錄檔
            f.close()
        sys.argv, sys.stdout, sys.stderr = old_argv, old_out, old_err
        for k, v in old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
