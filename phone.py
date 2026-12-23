"""手機版：同一套腳本直接在 Android 手機上跑（App 用 Java 錄螢幕和點擊，Chaquopy 內嵌 Python）。

電腦版碰雷電／adb 的部分在這裡整組換掉：
- View：手機整張畫面 ↔ 腳本的 540x960 座標。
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
MODULES = ("bot", "juniu", "daozhuan", "vision", "pips", "recover", "ld_disk", "blackbox", "restart_practice", "core")
FIRST_FRAME_WAIT = 5.0      # 一開始最多等幾秒要收到畫面
AWAY_LOG_EVERY = 30.0       # 遊戲不在最前面時，最多每幾秒講一次


class Stopped(SystemExit):
    """使用者按停止、或錄螢幕被系統停掉。用 SystemExit 是因為主程式的「出錯就重來」不接它，會正常收尾。"""

    def __init__(self, reason=""):
        super().__init__(0)
        self.reason = reason


class View:
    """手機整張畫面和腳本的 540x960 互換。screen = 手機真正的像素（點擊用）；frame = App 給的影像大小。
    一律用「寬 540」當單位。segs = [(v0, v1, top), ...]：腳本畫面的第 v0～v1 行，來自手機畫面第 top 行開始。"""

    def __init__(self, screen_w, screen_h, frame_w, frame_h, segs=None):
        self.screen_w, self.screen_h = screen_w, screen_h
        self.frame_w, self.frame_h = frame_w, frame_h
        self.tall = 540 * screen_h / screen_w
        if segs is None:
            segs = [(0, 960, (self.tall - 960) / 2)]
        at = 0
        for v0, v1, _ in segs:
            if v0 != at or v1 <= v0:
                raise ValueError(f"畫面分段沒接好：{segs}")
            at = v1
        if at != 960:
            raise ValueError(f"畫面分段沒接滿 0～960：{segs}")
        self.segs = list(segs)

    def image(self, rgba):
        """rgba 是長度 frame_w*frame_h*4 的一維 uint8；回傳新的 (960, 540, 3) RGB。超出手機畫面的部分補黑。"""
        fw, fh = self.frame_w, self.frame_h
        a = rgba.reshape(fh, fw, 4)
        out = np.zeros((960, 540, 3), np.uint8)
        f = fw / 540
        for v0, v1, top in self.segs:
            n = v1 - v0
            if fw == 540 and top == int(top):
                t = int(top)
                y0, y1 = max(t, 0), min(t + n, fh)
                if y1 > y0:
                    out[v0 + y0 - t:v0 + y1 - t] = a[y0:y1, :, :3]
                continue
            y0, y1 = top * f, (top + n) * f
            above = max(0, math.ceil(-y0 - 1e-6))
            below = max(0, math.ceil(y1 - fh - 1e-6))
            src = a
            if above or below:          # Pillow 的 box 不能超出影像：先在上下補黑
                src = np.zeros((fh + above + below, fw, 4), np.uint8)
                src[above:above + fh] = a
            h = src.shape[0]
            im = Image.frombuffer("RGBX", (fw, h), src, "raw", "RGBX", 0, 1)
            box = (0, max(0.0, y0 + above), fw, min(float(h), y1 + above))
            out[v0:v1] = np.asarray(im.resize((540, n), Image.BILINEAR, box=box))[:, :, :3]
        return out

    def point(self, x, y):
        """腳本座標 → 手機真正的像素。"""
        for v0, v1, top in self.segs:
            if y < v1:
                break
        k = self.screen_w / 540
        px, py = x * k, (top + y - v0) * k
        return (float(min(max(px, 0), self.screen_w - 1)), float(min(max(py, 0), self.screen_h - 1)))


class Device:
    """把 App 的 Java 物件包起來。j：frame(timeout_ms)、tap、swipe、stopped()、foreground()、log(text)。"""

    def __init__(self, j, view, game=GAME):
        self.j, self.view, self.game = j, view, game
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
        self.on_back()

    def screencap(self):
        import core as c
        self._check_stop()
        self._wait_front()
        t0 = time.monotonic()
        while True:
            self._check_stop()
            data = self.j.frame(40)
            if data is not None:
                self.last = self.view.image(np.frombuffer(data, np.uint8))
                break
            if self.last is not None:
                break                   # 畫面沒變：回上一張
            if time.monotonic() - t0 >= FIRST_FRAME_WAIT:
                raise OSError("收不到手機畫面")
            time.sleep(0.01)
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
        dev = Device(j, view)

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
