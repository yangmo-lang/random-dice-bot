"""phone.py（手機版那一層）的測試：假的 Java 物件、暫存資料夾，不碰模擬器、不連 adb。
執行：OPENBLAS_NUM_THREADS=1 python -X utf8 tests/test_phone.py"""
import ast
import glob
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import phone


def _forbidden(*a, **k):
    raise AssertionError("測試中不可以開外部程式或連線")


subprocess.Popen = _forbidden            # 保險：換掉 core 有漏的話，不會真的碰到雷電／adb
socket.create_connection = _forbidden
sys.modules["psutil"] = None             # 手機沒有 psutil；也免得主程式調高測試行程的優先權

N_OK = 0
FAILS = []


def check(name, cond, extra=""):
    global N_OK
    if cond:
        N_OK += 1
        print("通過", name)
    else:
        FAILS.append(name)
        print("失敗", name, extra)


def raises(exc, fn):
    try:
        fn()
    except exc:
        return True
    return False


def rgba_of(rgb):
    a = np.full(rgb.shape[:2] + (4,), 255, np.uint8)
    a[:, :, :3] = rgb
    return a.ravel()


def close(a, b):
    return all(abs(x - y) < 1e-6 for x, y in zip(a, b))


# ---------------------------------------------------------------- 1. View
# 名稱: (螢幕寬, 高, 遊戲視窗)
GEOMETRY = {
    "長螢幕 1080x2400": (1080, 2400, (0, 0, 1080, 2400)),
    "3:4 平板": (1668, 2224, (0, 0, 1668, 2224)),
    "摺疊機 1812x2176": (1812, 2176, (0, 0, 1812, 2176)),
    "橫放平板 2560x1600": (2560, 1600, (0, 0, 2560, 1600)),
    "分割畫面下半": (1080, 2400, (0, 1200, 1080, 2400)),
}


def test_view():
    for sw, sh, fw, fh in ((1080, 1920, 540, 960), (1080, 2400, 540, 1200), (1280, 2772, 640, 1386)):
        v = phone.View(sw, sh, fw, fh)
        k = sw / 540
        top = (540 * sh / sw - 960) / 2
        ok = all(close(v.point(x, y), (x * k, (top + y) * k)) for x, y in ((0, 0), (270, 785), (515, 700), (539, 959)))
        check(f"View {sw}x{sh} 置中 point", ok)
        check(f"View {sw}x{sh} point 夾在螢幕內",
              v.point(-999, -999) == (0.0, 0.0) and v.point(9999, 9999) == (sw - 1.0, sh - 1.0))

    # 一來一回：frame 的紅綠直接寫著座標，影像上每一點要等於 point() 指到的那裡
    for name, (sw, sh, win) in GEOMETRY.items():
        half = 2 if min(sw / 540, sh / 960) >= 2 else 1
        fw, fh = sw // half, sh // half
        place = phone.fit(*win)
        x, y, k = place
        l, t, r, b = win
        check(f"fit {name}：在視窗內、置中、貼滿一邊",
              close((x - l, y - t), (r - x - 540 * k, b - y - 960 * k)) and x >= l - 1e-6 and y >= t - 1e-6
              and min(x - l, y - t) < 1e-6, place)
        yy, xx = np.mgrid[0:fh, 0:fw]
        frame = np.dstack([xx * 255 // fw, yy * 255 // fh, np.zeros_like(xx)]).astype(np.uint8)
        v = phone.View(sw, sh, fw, fh, place)
        img = v.image(rgba_of(frame))
        errs = []
        for px, py in ((3, 3), (270, 480), (100, 800), (536, 956)):
            X, Y = v.point(px, py)
            want = (X / sw * 255, Y / sh * 255)
            errs.append(max(abs(int(img[py, px, i]) - want[i]) for i in (0, 1)))
        check(f"View {name}：影像和 point 對得上", img.shape == (960, 540, 3) and max(errs) <= 2, errs)

    rng = np.random.default_rng(1)
    src = rng.integers(1, 256, (1200, 540, 3), dtype=np.uint8)
    v = phone.View(1080, 2400, 540, 1200)
    a, b = v.image(rgba_of(src)), v.image(rgba_of(src))
    check("540 寬整數 top：逐像素等於原圖", np.array_equal(a, src[120:1080]))
    check("每張都是新的陣列", a is not b and not np.shares_memory(a, b))
    img = phone.View(1080, 1600, 540, 800, (0, -160, 2.0)).image(rgba_of(src[:800]))
    check("超出畫面補黑（直接切片）", not img[:80].any() and not img[880:].any() and np.array_equal(img[80:880], src[:800]))
    img = phone.View(1000, 1920, 500, 960, (-40, 0, 2.0)).image(rgba_of(src[:960, :500]))
    check("左右超出畫面補黑（直接切片）", not img[:, :20].any() and not img[:, 520:].any()
          and np.array_equal(img[:, 20:520], src[:960, :500]))
    white = np.full((1066, 720, 3), 255, np.uint8)     # 1440x2133：tall 799.875，720 寬要走 Pillow
    k = 1440 / 540
    img = phone.View(1440, 2133, 720, 1066, (0, (2133 - 960 * k) / 2, k)).image(rgba_of(white))
    check("超出畫面補黑（縮放）", not img[:78].any() and not img[882:].any() and bool((img[82:878] == 255).all()))


# ---------------------------------------------------------------- 2. 放大貼進手機畫面再換回來
SW, SH, FW, FH = 1280, 2772, 640, 1386


def through_phone(rgb, view):
    """540x960 → 照遊戲放大置中貼進 1280x2772 黑畫面 → 縮一半當 frame → View.image。"""
    k = SW / 540
    top = (540 * SH / SW - 960) / 2
    screen = Image.fromarray(rgb).transform((SW, SH), Image.AFFINE, (1 / k, 0, 0, 0, 1 / k, -top), Image.BILINEAR)
    half = np.asarray(screen.resize((FW, FH), Image.BILINEAR))
    return view.image(rgba_of(half))


def test_roundtrip():
    rng = np.random.default_rng(2)
    base = Image.fromarray(rng.integers(0, 256, (48, 27, 3), dtype=np.uint8)).resize((540, 960), Image.BICUBIC)
    src = np.array(base)
    for _ in range(60):                                # 加一些硬邊
        x, y = int(rng.integers(0, 500)), int(rng.integers(0, 920))
        src[y:y + 30, x:x + 30] = rng.integers(0, 256, 3, dtype=np.uint8)
    out = through_phone(src, phone.View(SW, SH, FW, FH))
    err = float(np.abs(out.astype(int) - src.astype(int)).mean())
    limit = 4.0
    check(f"放大再換回來平均誤差 {err:.2f}（門檻 {limit}）", err < limit)


# ---------------------------------------------------------------- 3. 錄影的辨識一致率
def test_recorded(data_dir):
    files = sorted(glob.glob(os.path.join(HERE, "mon4", "*.jpg")))
    if not files:
        print("略過 錄影辨識一致率（沒有 mon4）")
        return
    import bot as B
    import core as c
    import restart_practice
    from vision import Classifier
    deck = B.apply_deck("巨扭")
    clf = Classifier(tpl_dir=os.path.join(data_dir, "templates"), names=deck["dice"])
    view = phone.View(SW, SH, FW, FH)
    picks = [files[int(i)] for i in np.linspace(0, len(files) - 1, 20)]
    same = np.zeros(15, int)
    inb_same = inb_n = 0
    for f in picks:
        src = np.array(Image.open(f).convert("RGB"))
        out = through_phone(src, view)
        a_inb, b_inb = bool(B.in_battle(src)), bool(B.in_battle(out))
        inb_same += a_inb == b_inb
        inb_n += a_inb
        c.force_layout("practice" if restart_practice.screen_state(src) == "practice" else "coop")
        boards = []
        for img in (src, out):
            clf.__dict__.pop("_cache", None)           # 不清掉的話第二張會直接沿用第一張的結果
            boards.append(clf.read_board(img))
        for i in range(15):
            if boards[0][i] == boards[1][i]:
                same[i] += 1
            else:
                print(f"  不一致 {os.path.basename(f)} 第 {i // 5 + 1} 行第 {i % 5 + 1} 列：{boards[0][i]} → {boards[1][i]}")
    n = len(picks)
    for r in range(3):
        print(f"  第 {r + 1} 行一致率：" + "、".join(f"{same[r * 5 + k] / n:.0%}" for k in range(5)))
    total = same.sum() / (15 * n)
    check(f"in_battle 一致 {inb_same}/{n}（原圖在對戰 {inb_n} 張，門檻 100%）", inb_same == n)
    check(f"盤面一致率 {total:.1%}（{same.sum()}/{15 * n}，門檻 95%）", total >= 0.95)


# ---------------------------------------------------------------- 4. Device
class FakeTime:
    def __init__(self):
        self.t = 1000.0
        self.slept = []

    def monotonic(self):
        return self.t

    def time(self):
        return self.t

    def strftime(self, fmt):
        return time.strftime(fmt, time.localtime(self.t))

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


class FakeJ:
    def __init__(self, clock=None, stop_after=None, size=(1080, 1920, 540, 960)):
        self.clock, self.stop_after, self._size = clock, stop_after, size
        self.frames = 0
        self.queue = None           # None = 每次都給全灰畫面；list = 依序給，給完回 None
        self.why = ""
        self.win = (0, 0, 0, 0)    # 不知道遊戲視窗
        self.front = phone.GAME
        self.sent, self.results, self.lines = [], [], []

    def size(self):
        return self._size

    def window(self):
        return self.win

    def frame(self, timeout_ms):
        self.frames += 1
        if self.clock:
            self.clock.t += timeout_ms / 1000
        if self.queue is None:
            return b"\x40" * (self._size[2] * self._size[3] * 4)
        return self.queue.pop(0) if self.queue else None

    def stopped(self):
        if self.stop_after is not None and self.frames >= self.stop_after:
            return "測試停止"
        return self.why

    def foreground(self):
        return self.front

    def tap(self, x, y):
        self.sent.append(("tap", x, y))
        return self.results.pop(0) if self.results else True

    def swipe(self, x1, y1, x2, y2, ms):
        self.sent.append(("swipe", x1, y1, x2, y2, ms))
        return self.results.pop(0) if self.results else True

    def log(self, text):
        self.lines.append(text)


def test_device():
    import core as c
    real_time = phone.time
    clock = phone.time = FakeTime()
    try:
        view = phone.View(1080, 1920, 540, 960)
        j = FakeJ(clock)
        dev = phone.Device(j, view)
        dev.tap(10, 20)
        check("tap 換成手機像素、送完等 0.04", j.sent == [("tap", 20.0, 40.0)] and clock.slept == [0.04])
        dev.swipe(1, 2, 3, 4, 0)
        dev.release()
        check("swipe ms 至少 1、release 是點一下",
              j.sent[1:] == [("swipe", 2.0, 4.0, 6.0, 8.0, 1), ("tap", 1030.0, 1400.0)], j.sent)

        j.sent.clear()
        for front in ("com.example.other", ""):
            j.front = front
            dev.tap(10, 20)
            dev.swipe(1, 2, 3, 4)
            dev.release()
        check("遊戲不在最前面：完全沒送", j.sent == [] and dev.count["skip"] == 6)

        # 抓圖時不在最前面：停在那裡，不給腳本看別的 App 的畫面；回到遊戲才繼續
        shown = []
        j.foreground = lambda: shown.append(1) or (phone.GAME if len(shown) > 200 else "com.example.other")
        n0, t0, back = j.frames, clock.t, []
        dev.on_back = lambda: back.append(clock.t)
        img = dev.screencap()
        check("離開遊戲時暫停、回來才抓圖", img.shape == (960, 540, 3) and j.frames == n0 + 1 and clock.t - t0 > 35)
        check("暫停時 30 秒講一次、回來講一次，都有時間",
              all(re.match(r"\d\d:\d\d:\d\d ", l) for l in j.lines) and [l[9:] for l in j.lines] ==
              ["遊戲不在最前面，先暫停"] * 2 + ["回到遊戲，繼續"], j.lines)
        check("回來時叫一次 on_back", len(back) == 1, back)
        shown.clear()
        j.why = "使用者按停止"
        check("暫停中也能停", raises(phone.Stopped, dev.screencap))
        j.why = ""
        del j.foreground

        # 主程式睡覺時也能停（出錯重來會睡 60 秒）
        t0, nap = clock.t, phone._Time(dev)
        nap.sleep(1.0)
        check("_Time.sleep 睡足時間、其他照原本的 time", 1.0 <= clock.t - t0 < 1.01 and nap.time() == clock.t)
        j.stopped = lambda: "使用者按停止" if clock.t - t0 > 5 else ""
        check("睡 60 秒時按停止：1 秒內停", raises(phone.Stopped, lambda: nap.sleep(60)) and clock.t - t0 < 6)
        del j.stopped

        j.front, j.results = phone.GAME, [False, True]
        dev.tap(10, 20)
        check("tap 失敗會重試一次", len(j.sent) == 2 and dev.count["fail"] == 0)
        j.sent.clear()
        j.results = [False, False]
        dev.swipe(1, 2, 3, 4)
        check("兩次都失敗：不丟例外、記一行", len(j.sent) == 2 and dev.count["fail"] == 1 and "拖曳" in j.lines[-1])

        # 只辨識一次：等動畫跑完、進了對戰才讀；等的時候也能停
        answers, t0, n = [False, False, True], clock.t, len(j.lines)
        phone.wait_battle(dev, lambda img: answers.pop(0))
        check("wait_battle 進了對戰才回來，只講一次", not answers and 4.5 <= clock.t - t0 < 5.5
              and [l[9:] for l in j.lines[n:]] == ["還沒進對戰，進去就會讀盤面"], (clock.t - t0, j.lines[n:]))
        t0 = clock.t
        j.stopped = lambda: "使用者按停止" if clock.t - t0 > 10 else ""
        check("wait_battle 等的時候按停止會停", raises(phone.Stopped, lambda: phone.wait_battle(dev, lambda img: False)))
        del j.stopped

        rng = np.random.default_rng(3)
        src = rng.integers(0, 256, (960, 540, 3), dtype=np.uint8)
        j.queue = [rgba_of(src).tobytes()]
        n0 = c.STATS["window"]
        a = dev.screencap()
        b = dev.screencap()
        check("screencap 換算正確", np.array_equal(a, src))
        check("沒有新畫面回上一張、STATS 有加", b is a and c.STATS["window"] == n0 + 2)

        j.queue = []
        t0 = clock.t
        check("一開始收不到畫面丟 OSError", raises(OSError, phone.Device(j, view).screencap))
        check("等了大約 5 秒", 5.0 <= clock.t - t0 < 5.2, clock.t - t0)

        j.why, j.sent = "使用者按停止", []
        ok = all(raises(phone.Stopped, fn) for fn in
                 (dev.screencap, lambda: dev.tap(1, 1), lambda: dev.swipe(1, 1, 2, 2), dev.release))
        check("停止時丟 Stopped、不送觸控", ok and j.sent == [])
        e = phone.Stopped("x")
        check("Stopped 是代碼 0 的 SystemExit", isinstance(e, SystemExit) and e.code == 0 and e.reason == "x")
    finally:
        phone.time = real_time


# ---------------------------------------------------------------- 5. 自動對位
ANCHOR = os.path.join(HERE, "templates_phone", "anchor.npz")
# 名稱: (螢幕寬, 高, Java 回報的遊戲視窗, 對戰畫面實際位置；None = 視窗內置中)
SCREENS = {f"{w}x{h}": (w, h, (0, 0, w, h), None) for w, h in (
    (720, 1280), (1080, 1920), (1080, 2400), (1080, 2640), (720, 1600), (1440, 3200), (1220, 2712),
    (1200, 1920), (1600, 2560), (1668, 2388), (1812, 2176), (2208, 1840), (2560, 1600))}
SCREENS["瀏海 90"] = (1080, 2400, (0, 90, 1080, 2400), None)
SCREENS["導覽列"] = (1080, 1920, (0, 0, 0, 0), phone.fit(0, 0, 1080, 1776))     # 視窗不知道：要靠整張找
SCREENS["分割下半"] = (1080, 2400, (0, 1200, 1080, 2400), None)
SCREENS["怪位置"] = (1080, 2400, (0, 0, 1080, 2400), (40 + 37.8, 133 + 325.0, 1.86))


def phone_frame(img540, name, seed=0):
    """540x960 貼進那支手機（雜訊背景），照 Java 的規則縮放。回 (frame bytes, size, 視窗, 實際位置)。"""
    sw, sh, win, place = SCREENS[name]
    x, y, k = place or phone.fit(*(win if win[2] else (0, 0, sw, sh)))
    rng = np.random.default_rng(seed)
    back = Image.fromarray(rng.integers(0, 256, (sh // 8, sw // 8, 3), dtype=np.uint8)).resize((sw, sh))
    ix, iy, bw, bh = round(x), round(y), round(540 * k), round(960 * k)
    back.paste(Image.fromarray(img540).transform((bw, bh), Image.AFFINE, (1 / k, 0, (ix - x) / k, 0, 1 / k, (iy - y) / k),
                                                 Image.BILINEAR), (ix, iy))
    fw, fh = (sw // 2, sh // 2) if min(sw / 540, sh / 960) * 540 >= 1080 else (sw, sh)
    if fw != sw:
        back = back.resize((fw, fh), Image.BILINEAR)
    return rgba_of(np.asarray(back)).tobytes(), (sw, sh, fw, fh), win, (x, y, k)


def off_by(a, b):
    """兩個位置的四邊最多差幾個腳本單位。"""
    (x, y, k), (u, v, m) = a, b
    return max(abs(x - u), abs(y - v), abs(x + 540 * k - u - 540 * m), abs(y + 960 * k - v - 960 * m)) / m


def anchor_image(finder):
    """只有範本那部分的對戰畫面（沒有錄影也能測）。"""
    img = np.zeros((960, 540, 3), np.uint8)
    img[690:] = finder.gray.astype(np.uint8)[:, :, None]
    return img


def show(j, dev, img540, name):
    data, size, win, place = phone_frame(img540, name)
    j._size, j.win, j.queue = size, win, [data]
    return dev.screencap(), place


def test_align():
    import core as c
    finder = phone.Finder(ANCHOR)
    with np.load(ANCHOR) as z:
        check("範本：270x540、遮掉的地方是 0、暱稱和版本號有遮", z["gray"].shape == z["mask"].shape == (270, 540)
              and not z["gray"][~z["mask"]].any() and not z["mask"][800 - 690:830 - 690, 330:410].any()
              and not z["mask"][930 - 690:, :55].any())

    files = sorted(glob.glob(os.path.join(HERE, "mon4", "*.jpg")))
    if not files:
        print("略過 各種螢幕的錄影對位（沒有 mon4）")
    else:
        import bot as B
        import restart_practice
        from vision import Classifier
        clf = Classifier(tpl_dir=os.path.join(HERE, "templates"), names=B.apply_deck("巨扭")["dice"])
        same = total = 0
        picks = [np.array(Image.open(files[int(i)]).convert("RGB"))
                 for i in np.linspace(0, len(files) - 1, 2 * len(SCREENS))]     # 每支手機兩個局面
        for n, name in enumerate(SCREENS):
            src, src2 = picks[n], picks[n + len(SCREENS)]
            sw, sh, fw, fh = phone_frame(src, name)[1]
            j = FakeJ()
            dev = phone.Device(j, phone.View(sw, sh, fw, fh), finder=finder)
            out, place = show(j, dev, src, name)
            err = off_by(dev.view.place, place)
            check(f"對位 {name}：鎖定、誤差 {err:.2f} 單位（門檻 1）", dev.locked and err <= 1, j.lines)
            for a, b in ((src, out), (src2, show(j, dev, src2, name)[0])):
                c.force_layout("practice" if restart_practice.screen_state(a) == "practice" else "coop")
                boards = []
                for img in (a, b):
                    clf.__dict__.pop("_cache", None)
                    boards.append(clf.read_board(img))
                same += sum(boards[0][i] == boards[1][i] for i in range(15))
                total += 15
        check(f"各種螢幕盤面一致率 {same / total:.1%}（{same}/{total}，門檻 95%）", same >= 0.95 * total)

    real_time, real_search = phone.time, finder.search
    clock = phone.time = FakeTime()
    looked = []
    finder.search = lambda *a: looked.append(clock.t) or real_search(*a)
    try:
        battle = anchor_image(finder)
        j = FakeJ()
        dev = phone.Device(j, phone.View(1080, 1920, 540, 960), finder=finder)
        noise = np.random.default_rng(5).integers(0, 256, (960, 540, 4), dtype=np.uint8).tobytes()
        flat = bytes(540 * 960 * 4)
        j = FakeJ(clock)
        dev.j = j
        for i in range(100):                        # 10 秒：雜訊、全黑輪流
            j.queue = [noise if i % 2 else flat]
            dev.screencap()
            clock.t += 0.06
        check("不是對戰畫面：不鎖定、不說話", not dev.locked and not j.lines, j.lines)
        check(f"找不到時最少隔 4 秒才再找（10 秒找了 {len(looked)} 次）",
              len(looked) == 3 and min(np.diff(looked)) >= 4, looked)

        out, place = show(j, dev, battle, "1080x1920")
        check("進了對戰就鎖定，講一行位置", dev.locked and off_by(dev.view.place, place) <= 1
              and len(j.lines) == 1 and "對戰畫面位置：左 0、上 0、寬 1080" in j.lines[0], j.lines)
        n = len(looked)
        j.queue = [noise]
        dev.screencap()
        check("鎖定後不再找", dev.locked and len(looked) == n)

        out, place = show(j, dev, battle, "2560x1600")
        check("旋轉：換 View、重新對位、座標跟著換", dev.locked and dev.view.size == (2560, 1600, 2560, 1600)
              and off_by(dev.view.place, place) <= 1 and any("螢幕大小改變：2560x1600" in l for l in j.lines), j.lines)
        dev.tap(270, 480)
        check("鎖定後清掉整張找的暫存", not finder._fft and not finder._tpl)
        check("旋轉後點在新的位置", j.sent[-1] == ("tap", 1280.0, 800.0), j.sent[-1])
        check("沒有新畫面回上一張", dev.screencap() is out)

        show(j, dev, battle, "1080x2400")
        where, lines = dev.view.place, len(j.lines)
        for i in range(40):                         # 動畫中視窗亂跳
            j.win = (0, i % 7 * 50, 1080, 2400)
            dev.screencap()
            clock.t += 0.2
        check("視窗抖動：不解除鎖定", dev.locked and dev.view.place == where and len(j.lines) == lines, j.lines[lines:])
        j.win = (0, 1200, 1080, 2400)
        dev.screencap()
        clock.t += 0.9
        dev.screencap()
        still = dev.locked
        clock.t += 0.2
        data, _, _, place = phone_frame(battle, "分割下半")
        j.queue = [data]
        dev.screencap()
        check("視窗穩定 1 秒才重新對位", still and dev.locked and off_by(dev.view.place, place) <= 1, (still, dev.view.place))

        for bad in ((0, 0, 0, 0), (0, 0, 2000, 3000), (0, 0, 300, 300), (500, 500, 100, 100)):
            dev.win = bad
            check(f"視窗不合理當整個螢幕 {bad}", dev._area() == (0, 0, 1080, 2400))

        show(j, dev, battle, "1080x2400")
        front = [phone.GAME, "com.example.other"]
        j.foreground = lambda: front.pop() if front else phone.GAME
        j.queue = [bytes(j._size[2] * j._size[3] * 4)]
        dev.screencap()
        del j.foreground
        check("離開過遊戲：解除鎖定重新確認", not dev.locked)

        # 特效蓋住、或遊戲改版換背景：範本對不上，但目前位置看得到 SP 圖示
        other = np.random.default_rng(6).integers(0, 256, (960, 540, 3), dtype=np.uint8)
        other[795:812, 75:100] = (133, 201, 204)
        j = FakeJ()
        dev = phone.Device(j, phone.View(1080, 1920, 540, 960), finder=finder)
        n = len(looked)
        show(j, dev, other, "1080x1920")
        clock.t += 5
        show(j, dev, other, "1080x1920")
        quiet = not j.lines and not dev.locked
        show(j, dev, battle, "1080x1920")
        check("特效蓋住一下：不說話、不整張找，之後照樣鎖定", quiet and dev.locked and len(looked) == n, j.lines)
        dev._unlock()
        j.lines.clear()
        for _ in range(9):
            show(j, dev, other, "1080x1920")
            clock.t += 3
        check("背景不同但在對戰：照目前位置跑、只講一次、不整張找", dev.view.place == (0, 0, 2) and len(looked) == n
              and [l[9:] for l in j.lines] == ["對戰畫面的背景跟範本不同，照目前位置跑"], (len(looked) - n, j.lines))

        j = FakeJ(clock)                            # 雲手機可能不給錄：一張全黑（只有透明度有值），之後沒有新畫面
        j.queue = [bytes((0, 0, 0, 255)) * (540 * 960)]
        dev = phone.Device(j, phone.View(1080, 1920, 540, 960), finder=finder)
        for _ in range(9):
            dev.screencap()
            clock.t += 1
        quiet = not j.lines
        for _ in range(9):
            dev.screencap()
            clock.t += 1
        check("錄到全黑 10 秒：講一次", quiet and [l[9:] for l in j.lines] ==
              ["錄到的畫面全黑：這台手機（或雲手機）不讓 App 錄螢幕"], j.lines)
    finally:
        phone.time, finder.search = real_time, real_search


# ---------------------------------------------------------------- 6. run()
def make_data(tmp):
    shutil.copytree(os.path.join(HERE, "decks"), os.path.join(tmp, "decks"))
    shutil.copytree(os.path.join(HERE, "templates_boss"), os.path.join(tmp, "templates_boss"))
    shutil.copytree(os.path.join(HERE, "templates_phone"), os.path.join(tmp, "templates_phone"))
    dst = os.path.join(tmp, "templates")
    os.makedirs(dst)
    for f in glob.glob(os.path.join(HERE, "templates", "*.npy")):
        to = os.path.join(dst, os.path.basename(f))
        try:
            os.link(f, to)
        except OSError:
            shutil.copy2(f, to)


def listing(d):
    return {os.path.join(r, f) for r, _, fs in os.walk(d) for f in fs}


def test_run(tmp):
    env_keys = ("RDBOT_DECK", "RDBOT_LD_INDEX", "OPENBLAS_NUM_THREADS")
    before = listing(os.path.join(HERE, "logs"))
    mods, made, real = {}, [], phone.Device
    phone.Device = lambda *a, **k: made.append(real(*a, **k)) or made[-1]
    for deck, script in (("月劍魂", "bot"), ("巨扭", "juniu"), ("倒轉殺（有特性）", "daozhuan"), ("巨扭", "juniu")):
        state = ({k: os.environ.get(k) for k in env_keys}, sys.argv, sys.stdout, sys.stderr)
        j = FakeJ(stop_after=5, size=(SW, SH, FW, FH))
        old_logs = listing(os.path.join(tmp, "logs"))
        res = phone.run(j, tmp, deck)
        text = "\n".join(j.lines)
        name = f"run {deck}" + ("（第二次）" if script in mods else "")
        check(f"{name}：回傳已停止", res == "已停止：測試停止", f"{res}\n{text}")
        check(f"{name}：環境、argv、stdout 有還原",
              state == ({k: os.environ.get(k) for k in env_keys}, sys.argv, sys.stdout, sys.stderr))
        check(f"{name}：沒有 Traceback、沒有點擊", "Traceback" not in text and not j.sent, text)
        check(f"{name}：跑的是 {script}.py", script in sys.modules and "牌組：" in text, text)
        new = listing(os.path.join(tmp, "logs")) - old_logs
        logged = "".join(open(f, encoding="utf-8").read() for f in new if f.endswith(".log"))
        if not new:             # 同一秒重跑會接在同一個紀錄檔
            logged = "".join(open(f, encoding="utf-8").read() for f in listing(os.path.join(tmp, "logs")))
        check(f"{name}：紀錄檔寫在暫存資料夾", "牌組：" in logged)
        m = sys.modules[script]
        flags = [getattr(m, f) for f in ("RECORD_BLACKBOX", "RECORD_LATE", "SAVE_DECOMP") if hasattr(m, f)]
        check(f"{name}：錄影存檔都關了", not any(flags))
        check(f"{name}：主程式的 time 換成能中途停的", isinstance(m.time, phone._Time))
        gap = sys.modules["bot"].GAP
        gap.last = 5.0
        made[-1].on_back()
        check(f"{name}：離開遊戲的時間不算停頓", gap.last is None and gap.tick(99.0, True) == 0.0 and gap.n == 0)
        if script in mods:
            check(f"{name}：模組有重新載入", sys.modules[script] is not mods[script][0]
                  and sys.modules["core"] is not mods[script][1])
        mods[script] = (m, sys.modules["core"])
    phone.Device = real
    check("專案的 logs/ 沒有新檔", listing(os.path.join(HERE, "logs")) == before)

    j = FakeJ()
    check("run 找不到牌組", phone.run(j, tmp, "沒有這副") == "找不到牌組：沒有這副")
    j = FakeJ(size=None)
    old = sys.stdout
    res = phone.run(j, tmp, "巨扭")
    check("run 出錯回傳最後一行、traceback 送 j.log",
          res.startswith("出錯：TypeError") and j.lines[0].startswith("Traceback") and sys.stdout is old, res)


# ---------------------------------------------------------------- 7. Watchdog
def test_watchdog():
    import recover
    j = FakeJ()
    B = phone.make_backend(phone.Device(j, phone.View(1080, 1920, 540, 960)))
    check("make_backend 是 recover.Backend 的子類別", issubclass(B, recover.Backend))
    clock, log = FakeTime(), []
    wd = recover.Watchdog(log=log.append, backend=B(), clock=clock.time, sleep=clock.sleep)
    rng = np.random.default_rng(4)
    for _ in range(1200):                       # 10 分鐘：畫面會動、不在對戰
        clock.t += 0.5
        wd.tick(rng.integers(0, 256, (96, 54, 3), dtype=np.uint8), False)
    check("10 分鐘不重開任何東西", (wd.n_ld, wd.n_game, wd.n_adb, wd.n_cap) == (0, 0, 0, 0) and not log, log)
    still = np.zeros((96, 54, 3), np.uint8)
    for _ in range(120):                        # 對戰中畫面凍住：只重抓，不關遊戲
        clock.t += 0.5
        wd.tick(still, True)
    check("畫面凍住只重抓、不重開", wd.n_ld == 0 and wd.n_game == 0 and wd.n_cap > 0, wd.summary())
    wd.capture_failed(OSError("x"))
    check("capture_failed 不重開", wd.n_ld == 0)


# ---------------------------------------------------------------- 8. script_for
def test_script_for():
    import launcher
    for p in sorted(glob.glob(os.path.join(HERE, "decks", "*.json"))):
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        name = d.get("name", os.path.basename(p)[:-5])
        args, _ = launcher.build_cmd((name, p, d), 0, 300, 0)
        want = next(a for a in args if a.endswith(".py"))[:-3]
        check(f"script_for {name} = {want}", phone.script_for(name, d) == want)


# ---------------------------------------------------------------- 9. 打包清單
def test_modules():
    """腳本 import 的自家模組都要在 phone.MODULES：打包照這份清單複製，漏了手機上才會發現。"""
    ours = {os.path.basename(p)[:-3] for p in glob.glob(os.path.join(HERE, "*.py"))}
    missing = {}
    for name in phone.MODULES:
        with open(os.path.join(HERE, name + ".py"), encoding="utf-8") as f:
            tree = ast.parse(f.read())
        for node in ast.walk(tree):
            used = ([a.name for a in node.names] if isinstance(node, ast.Import)
                    else [node.module] if isinstance(node, ast.ImportFrom) else [])
            for m in used:
                if m in ours and m not in phone.MODULES:
                    missing.setdefault(m, set()).add(name)
    check("腳本用到的模組都有列在 phone.MODULES", not missing, missing)


def main():
    import time
    t0 = time.time()
    test_view()
    test_roundtrip()
    tmp = tempfile.mkdtemp(prefix="rdphone_")
    try:
        make_data(tmp)
        test_recorded(tmp)
        test_device()
        test_align()
        test_run(tmp)
        test_watchdog()
        test_script_for()
        test_modules()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"耗時 {time.time() - t0:.1f} 秒，通過 {N_OK} 項，失敗 {len(FAILS)} 項")
    if FAILS:
        print("失敗項目：" + "、".join(FAILS))
        sys.exit(1)
    print("全部通過")


if __name__ == "__main__":
    main()
