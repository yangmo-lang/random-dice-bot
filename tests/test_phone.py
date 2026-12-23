"""phone.py（手機版那一層）的測試：假的 Java 物件、暫存資料夾，不碰模擬器、不連 adb。
執行：OPENBLAS_NUM_THREADS=1 python -X utf8 tests/test_phone.py"""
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
def test_view():
    for sw, sh, fw, fh in ((1080, 1920, 540, 960), (1080, 2400, 540, 1200), (1280, 2772, 640, 1386)):
        v = phone.View(sw, sh, fw, fh)
        k = sw / 540
        top = (540 * sh / sw - 960) / 2
        ok = all(close(v.point(x, y), (x * k, (top + y) * k)) for x, y in ((0, 0), (270, 785), (515, 700), (539, 959)))
        check(f"View {sw}x{sh} 置中 point", ok)
        check(f"View {sw}x{sh} point 夾在螢幕內",
              v.point(-999, -999) == (0.0, 0.0) and v.point(9999, 9999) == (sw - 1.0, sh - 1.0))
        tall = 540 * sh / sw
        v2 = phone.View(sw, sh, fw, fh, [(0, 300, 0), (300, 600, tall / 2 - 150), (600, 960, tall - 360)])
        ok = (close(v2.point(100, 10), (100 * k, 10 * k))
              and close(v2.point(100, 450), (100 * k, tall / 2 * k))
              and close(v2.point(100, 700), (100 * k, (tall - 260) * k)))
        check(f"View {sw}x{sh} 三段 point", ok)
        # 影像：每個手機列一個灰階值，看各段取到的是哪裡
        ys = (np.arange(fh) + 0.5) * 540 / fw          # frame 每列中心在寬 540 單位的位置
        frame = np.repeat((ys / tall * 250).astype(np.uint8)[:, None], fw, 1)
        img = v2.image(rgba_of(np.dstack([frame] * 3)))
        ok = img.shape == (960, 540, 3) and all(
            abs(int(img[row, 270, 0]) - (src + 0.5) / tall * 250) <= 2
            for row, src in ((10, 10), (290, 290), (450, tall / 2), (700, tall - 260), (950, tall - 10)))
        check(f"View {sw}x{sh} 三段影像", ok)
    for bad in ([(0, 900, 0)], [(0, 500, 0), (600, 960, 0)], [(10, 960, 0)], [(0, 500, 0), (400, 960, 0)], []):
        check(f"View 沒接滿丟 ValueError {bad}", raises(ValueError, lambda: phone.View(1080, 2400, 540, 1200, bad)))

    rng = np.random.default_rng(1)
    src = rng.integers(1, 256, (1200, 540, 3), dtype=np.uint8)
    v = phone.View(1080, 2400, 540, 1200)
    a, b = v.image(rgba_of(src)), v.image(rgba_of(src))
    check("540 寬整數 top：逐像素等於原圖", np.array_equal(a, src[120:1080]))
    check("每張都是新的陣列", a is not b and not np.shares_memory(a, b))
    img = phone.View(1080, 1600, 540, 800).image(rgba_of(src[:800]))
    check("超出畫面補黑（直接切片）", not img[:80].any() and not img[880:].any() and np.array_equal(img[80:880], src[:800]))
    white = np.full((1066, 720, 3), 255, np.uint8)     # 1440x2133：tall 799.875，720 寬要走 Pillow
    img = phone.View(1440, 2133, 720, 1066).image(rgba_of(white))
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
        self.queue = None           # None = 每次都給全黑畫面；list = 依序給，給完回 None
        self.why = ""
        self.front = phone.GAME
        self.sent, self.results, self.lines = [], [], []

    def size(self):
        return self._size

    def frame(self, timeout_ms):
        self.frames += 1
        if self.clock:
            self.clock.t += timeout_ms / 1000
        if self.queue is None:
            return bytes(self._size[2] * self._size[3] * 4)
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


# ---------------------------------------------------------------- 5. run()
def make_data(tmp):
    shutil.copytree(os.path.join(HERE, "decks"), os.path.join(tmp, "decks"))
    shutil.copytree(os.path.join(HERE, "templates_boss"), os.path.join(tmp, "templates_boss"))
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
    phone.Device = lambda *a: made.append(real(*a)) or made[-1]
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


# ---------------------------------------------------------------- 6. Watchdog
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


# ---------------------------------------------------------------- 7. script_for
def test_script_for():
    import launcher
    for p in sorted(glob.glob(os.path.join(HERE, "decks", "*.json"))):
        with open(p, encoding="utf-8") as f:
            d = json.load(f)
        name = d.get("name", os.path.basename(p)[:-5])
        args, _ = launcher.build_cmd((name, p, d), 0, 300, 0)
        want = next(a for a in args if a.endswith(".py"))[:-3]
        check(f"script_for {name} = {want}", phone.script_for(name, d) == want)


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
        test_run(tmp)
        test_watchdog()
        test_script_for()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"耗時 {time.time() - t0:.1f} 秒，通過 {N_OK} 項，失敗 {len(FAILS)} 項")
    if FAILS:
        print("失敗項目：" + "、".join(FAILS))
        sys.exit(1)
    print("全部通過")


if __name__ == "__main__":
    main()
