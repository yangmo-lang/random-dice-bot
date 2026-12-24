"""iPad 版：遊戲在 iPad（iPadOS 27 以上）跑、腳本在電腦跑。看畫面和送觸控走 ipad_link.py 開的本機畫面伺服器。

    python -X utf8 ipad.py                  小視窗
    python -X utf8 ipad.py --deck 巨扭 [--dry] [--room 房號]     有房號就先進那個合作房間
    python -X utf8 ipad.py --check 秒數     只連線和存圖，不點

用 phone.run(j, ...) 跑腳本，這裡只是把 iPad 包成它要的 j（Bridge）。要用裝了 pymobiledevice3 的那個 Python。
"""
import os
os.environ["OPENBLAS_NUM_THREADS"] = "1"

import argparse
import base64
import collections
import http.client
import json
import queue
import secrets
import socket
import subprocess
import sys
import threading
import time

import av
import numpy as np
from av.video.reformatter import VideoReformatter
from PIL import Image

import phone
import room

sys.modules["psutil"] = None     # 主程式有它就會去調雷電的優先權；手機上本來就沒有

HERE = os.path.dirname(os.path.abspath(__file__))
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
ABOVE = getattr(subprocess, "ABOVE_NORMAL_PRIORITY_CLASS", 0)       # 收畫面太慢會掉封包
RESTART_WAIT = 3.0          # 連線程式還沒連上就死掉，幾秒後重開
RESTART_FAST = 0.3          # 連上過才死的（斷線）：馬上重開
OFFLINE_WAIT = 3.0          # 伺服器說 iPad 沒聲音了（它自己已經等了 5 秒），再等這麼久還沒回來就重開連線
STUCK_TAPS, STUCK_SECS = 40, 15.0       # 同一點這麼多秒內點這麼多下 = 按鈕沒反應。72 份紀錄裡正常最多 30 下，壞掉那次 52 下
STUCK_AGAIN = 120.0         # 為了按鈕沒反應重開連線，最少隔幾秒
CLOSE_WAIT = 12.0           # 停連線程式最多等幾秒：它要讓 iPad 結束「被錄影中」
PLI_AFTER = 5.0             # 解碼壞掉這麼久還沒有關鍵影格，就跟伺服器要一張
BLIND_AFTER = 1.0           # 解碼壞掉這麼久就先暫停：手上的圖已經舊了，不能照著點
GRAY = 6                    # Y、U、V 跟 128 差不到這麼多算編碼器補的純灰
TAP_HOLD = 0.05
STOP_WAIT = 15.0            # 換房間：等上一支腳本停下來最多幾秒
STEP = 0.016                # 拖曳每一步


# ---------------------------------------------------------------- 幾何
def layout(dw, dh):
    """iPad 轉正後的像素 → 給 phone 的虛擬螢幕 (W, H)：對戰畫面剛好 1:1，phone.View 不用縮放。"""
    s = 1 / min(dw / 540, dh / 960)
    return 540 + 2 * round((dw * s - 540) / 2), 960 + 2 * round((dh * s - 960) / 2)


def native_point(u, v, rot):
    """轉正後畫面的比例座標 → 還沒轉之前的比例座標。rot = 順時針轉幾度才會正。"""
    rot %= 360
    if rot == 90:
        return v, 1 - u
    if rot == 180:
        return 1 - u, 1 - v
    if rot == 270:
        return 1 - v, u
    return u, v


def content_size(fw, fh, dw, dh):
    """影像裡真正是畫面的大小（同 viewer.js 的 contentSize）：編碼器右、下補到 16 的倍數，太寬會縮小。"""
    scale = min(1, fw / dw)
    return min(fw, round(dw * scale)), min(fh, round(dh * scale))


def geometry(fw, fh, display, rotation):
    """影像大小和 iPad 回報的 (原生寬, 高)、rotation → (內容寬, 內容高, 要轉幾度, W, H)。"""
    rot = 0
    if display:
        dw, dh = display
        # 跟 viewer.js 一樣：影像方向跟面板原生方向一樣才要轉；不一樣代表 iPad 已經照轉正的方向畫
        if (fw > fh) == (dw > dh):
            rot = rotation % 360
        else:
            dw, dh = dh, dw
        cw, ch = content_size(fw, fh, dw, dh)
    else:
        cw, ch = dw, dh = fw, fh
    if rot in (90, 270):
        dw, dh = dh, dw
    return (cw, ch, rot) + layout(dw, dh)


def _gray(y, u, v):
    """三個平面同位置都接近 128。用 uint8 減法繞回比較，省掉換型別（每張都要跑）。"""
    low, span = np.uint8(129 - GRAY), 2 * GRAY - 1
    return ((y - low) < span) & ((u - low) < span) & ((v - low) < span)


def content_crop(y, u, v, cw, ch):
    """畫面動得厲害時編碼器把整個畫面縮到左上角、其他補純灰（同 viewer.js 的 detectContentCrop）。
    y、u、v 是整張的原始平面（4:2:0）。回傳縮小後的 (寬, 高)；沒縮小回 None。準到 2 像素（色度的解析度）。"""
    y = y[::2, ::2]             # 跟色度同一個格子
    # 先看最右一欄和最下一列：沒縮小的畫面在這裡就結束
    if _gray(y[:, -1], u[:, -1], v[:, -1]).mean() < 0.98 or _gray(y[-1], u[-1], v[-1]).mean() < 0.98:
        return None
    # 右邊界：每一欄都看，列抽樣；下邊界反過來
    right = np.flatnonzero((~_gray(y[::2], u[::2], v[::2])).mean(axis=0) > 0.02)
    bottom = np.flatnonzero((~_gray(y[:, ::2], u[:, ::2], v[:, ::2])).mean(axis=1) > 0.02)
    if not len(right) or not len(bottom):
        return None
    nw, nh = 2 * int(right[-1] + 1), 2 * int(bottom[-1] + 1)
    if 0.2 * cw < nw < 0.92 * cw and 0.2 * ch < nh < 0.92 * ch:
        return nw, nh
    return None


def _planes(frame):
    if frame.format.name not in ("yuv420p", "yuvj420p"):
        return None
    return [np.frombuffer(p, np.uint8).reshape(-1, p.line_size)[:p.height, :p.width] for p in frame.planes]


def color_of(frame):
    """影像自己的 (colorspace, color_range)；沒標就當 BT.709、有限範圍。"""
    cs = int(getattr(frame, "colorspace", 2))
    cs = 5 if cs == 6 else cs if cs in (1, 4, 5, 7, 9) else 1
    return cs, 2 if int(getattr(frame, "color_range", 0)) == 2 else 1


# ---------------------------------------------------------------- 畫面
def _auth(password):
    return {"Authorization": "Basic " + base64.b64encode(f"rd:{password}".encode()).decode()}


class Stream:
    """一條執行緒收 /stream.bin、每張都解碼；frame() 被叫時才把最新一張換成 W×H 的 RGBA。"""

    def __init__(self, port, password, on_connect=None, on_dead=None):
        self.port, self.password, self.on_connect, self.on_dead = port, password, on_connect, on_dead
        self.cond = threading.Condition()
        self.closed = threading.Event()
        self.connected, self.online, self.error = False, True, ""
        self.latest, self.seq, self.taken = None, 0, 0
        self.display, self.rotation = None, 0
        self.last_size = None
        self.stats = collections.Counter()
        self.crop = None            # 最近一次換算偵測到的縮小
        self._hvcc, self._dec, self._sock = None, None, None
        self._waiting = 0.0         # 從什麼時候開始在等關鍵影格（0 = 沒在等）
        self._timer = None
        self._reformatter = VideoReformatter()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def close(self):
        self.closed.set()
        if self._timer:
            self._timer.cancel()
        sock = self._sock
        if sock:
            try:        # 讓卡在讀取的執行緒醒來：Windows 上只 shutdown 叫不醒，要真的關掉控制代碼
                sock.shutdown(socket.SHUT_RDWR)
                socket.close(sock.detach())
            except OSError:
                pass
        with self.cond:
            self.cond.notify_all()
        self.thread.join(5)

    def _request(self, method, path, timeout):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        conn.connect()
        sock = conn.sock
        conn.request(method, path, headers=_auth(self.password))
        return conn, sock, conn.getresponse()

    def _run(self):
        while not self.closed.is_set():
            try:
                self._session()
            except Exception as e:
                if not self.error:
                    self.error = f"{type(e).__name__}: {e}"
            with self.cond:
                self.connected = False
                self.cond.notify_all()
            self.closed.wait(0.5)

    @property
    def live(self):
        """手上有最新的畫面。"""
        waiting = self._waiting
        return (self.connected and self.online and self.latest is not None
                and not (waiting and time.monotonic() - waiting > BLIND_AFTER))

    def _session(self):
        conn, _, res = self._request("GET", "/codec", 10)
        body = res.read()
        conn.close()
        if res.status == 401:
            self.error = "畫面伺服器密碼不對"
            return
        if res.status != 200:       # 503 = 還沒準備好，等一下重試
            self.error = f"/codec {res.status}"
            return
        self._configure(json.loads(body))
        conn, sock, res = self._request("GET", "/stream.bin", 10)
        try:
            self._sock = sock
            if res.status != 200 or self.closed.is_set():
                self.error = f"/stream.bin {res.status}"
                return
            sock.settimeout(None)   # 畫面不動時很久都沒有資料
            self._dec, self._waiting = None, 0.0
            with self.cond:         # 斷線前的舊圖不要再用
                self.connected, self.online, self.error, self.latest = True, True, "", None
            if self.on_connect:
                self.on_connect()
            while not self.closed.is_set():
                head = res.read(4)
                if len(head) < 4:
                    return
                n = int.from_bytes(head, "big")
                data = res.read(n)
                if len(data) < n or not n:
                    return
                self._message(data[0], data[1:])
        finally:
            self._sock = None
            res.close()
            conn.close()

    def _configure(self, info):
        self._hvcc = base64.b64decode(info["description"])
        self._dec = None
        d = info.get("display")
        with self.cond:
            self.display = (d["width"], d["height"]) if d else None
            self.rotation = d.get("rotation", 0) if d else 0

    def _decoder(self):
        c = av.CodecContext.create("hevc", "r")
        c.extradata = self._hvcc
        c.thread_type = "SLICE"         # 不能用多張一起解：每一張都要馬上拿到
        c.flags |= av.codec.context.Flags.low_delay
        return c

    def _message(self, kind, data):
        if kind == 3:
            self._configure(json.loads(data))
            self._wait_key()
        elif kind == 4:
            with self.cond:
                self.rotation = json.loads(data)["rotation"]
                if self.latest is not None:
                    self.seq += 1       # 同一張也要照新方向再給一次
                self.cond.notify_all()
        elif kind == 5:
            with self.cond:
                self.online = bool(json.loads(data)["online"])
                self.cond.notify_all()
            if not self.online and self.on_dead:
                timer = threading.Timer(OFFLINE_WAIT, self._dead)
                timer.daemon = True
                timer.start()
        elif kind in (0, 1, 2):
            if kind == 2:
                self._dec = None
            elif kind == 1 and (self._waiting or self._dec is None):
                return
            t = time.perf_counter()
            try:
                if self._dec is None:
                    self._dec = self._decoder()
                frames = self._dec.decode(av.Packet(data))
            except Exception:
                self.stats["errors"] += 1
                self._dec = None
                self._wait_key()
                return
            self.stats["decode_ms"] += (time.perf_counter() - t) * 1000
            self._waiting = 0.0
            if frames:
                self.stats["frames"] += 1
                with self.cond:
                    self.latest = frames[-1]
                    self.seq += 1
                    self.cond.notify_all()

    def _dead(self):
        if not self.online and not self.closed.is_set():
            self.on_dead()

    def _wait_key(self):
        if not self._waiting:
            self._waiting = time.monotonic()
            self._arm()

    def _arm(self):
        self._timer = threading.Timer(PLI_AFTER, self._pli)
        self._timer.daemon = True
        self._timer.start()

    def _pli(self):
        if self.closed.is_set() or not self._waiting:
            return
        if time.monotonic() - self._waiting >= PLI_AFTER - 0.1:
            try:
                conn, _, res = self._request("POST", "/pli", 5)
                res.read()
                conn.close()
            except (OSError, http.client.HTTPException):
                pass
        self._arm()

    def geometry(self):
        """(內容寬, 高, 轉幾度, W, H)；frame() 給過圖之後就是那一張的。"""
        if self.last_size:
            return self.last_size
        with self.cond:
            return self._current_geometry()

    def _current_geometry(self):
        if self.latest is not None:
            fw, fh = self.latest.width, self.latest.height
        else:
            fw, fh = self.display or (1640, 2360)
        return geometry(fw, fh, self.display, self.rotation)

    def rewind(self):
        """下一次 frame() 就算沒有新影像也給最新一張（剛開始跑、剛回到遊戲）。"""
        with self.cond:
            self.taken = 0

    def frame(self, timeout_ms):
        with self.cond:
            if not self.cond.wait_for(lambda: self.seq > self.taken or self.closed.is_set(), timeout_ms / 1000):
                return None
            if self.closed.is_set() or self.latest is None:
                return None
            self.taken = self.seq
            frame, geo = self.latest, self._current_geometry()
        t = time.perf_counter()
        data = self._convert(frame, geo)
        self.last_size = geo            # 跟剛給出去的這張對得上
        self.stats["converts"] += 1
        self.stats["convert_ms"] += (time.perf_counter() - t) * 1000
        return data

    def _convert(self, frame, geo):
        cw, ch, rot, W, H = geo
        planes = _planes(frame)
        self.crop = planes and content_crop(*planes, cw, ch)
        if self.crop:
            self.stats["crops"] += 1
            cw, ch = self.crop
        tw, th = (H, W) if rot in (90, 270) else (W, H)     # 轉正前內容要的大小
        cs, cr = color_of(frame)
        # 不能裁切：整張換到等比例放大的目標大小，再切出內容
        out = self._reformatter.reformat(
            frame, width=max(tw, round(frame.width * tw / cw)), height=max(th, round(frame.height * th / ch)),
            format="rgba", src_colorspace=cs, dst_colorspace=cs, src_color_range=cr, dst_color_range=2,
            interpolation="AREA", threads=1)
        a = out.to_ndarray()[:th, :tw]
        if rot:
            a = np.ascontiguousarray(a).view(np.uint32)[:, :, 0]
            a = np.rot90(a, -rot // 90)
        return a.tobytes()


# ---------------------------------------------------------------- 觸控
class Touch:
    """一條長連線送 /touch。座標是 0～65535。"""

    def __init__(self, port, password):
        self.port = port
        self.headers = dict(_auth(password), **{"Content-Type": "application/json"})
        self.lock = threading.Lock()
        self.conn = None

    def close(self):
        with self.lock:
            self._drop()

    def warm(self):
        """先送一個「放開」（沒按著，沒有作用）讓伺服器開好觸控服務。它等到第一次觸控才開，
        那一下的按下和放開會擠在一起送出去，iPad 不當一回事（2026-12-24 實測）。"""
        with self.lock:
            self._post("release", (0, 0))

    def _drop(self):
        if self.conn:
            self.conn.close()
            self.conn = None

    def _post(self, kind, p):
        body = json.dumps({"type": kind, "x": p[0], "y": p[1]})
        for _ in range(2):          # 連線斷了重連一次
            try:
                if self.conn is None:
                    self.conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=1)
                    self.conn.connect()         # 本機連不上要快點放棄（Windows 被拒絕要拖兩秒）
                    self.conn.sock.settimeout(3)
                self.conn.request("POST", "/touch", body, self.headers)
                res = self.conn.getresponse()
                res.read()
                if res.status == 200:
                    return True
                self._drop()
                return False
            except (OSError, http.client.HTTPException):
                self._drop()
        return False

    def tap(self, p):
        with self.lock:
            ok = False
            try:
                ok = self._post("contact", p)
                if ok:
                    time.sleep(TAP_HOLD)
            finally:
                released = self._post("release", p)     # contact 失敗也可能其實有送到
            return ok and released

    def swipe(self, p1, p2, ms):
        n = max(2, int(ms) // 16)
        with self.lock:
            ok, at = False, p1
            try:
                ok = self._post("contact", p1)
                t0 = time.perf_counter()
                for i in range(1, n + 2):               # 第 n+1 步：在終點停一步再放開
                    if not ok:
                        break
                    time.sleep(max(0.0, t0 + i * STEP - time.perf_counter()))   # 照絕對時間排，誤差不累積
                    if i <= n:
                        at = tuple(round(a + (b - a) * i / n) for a, b in zip(p1, p2))
                        ok = self._post("contact", at)
            finally:
                released = self._post("release", at)
            return ok and released


# ---------------------------------------------------------------- 連線程式
def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Link:
    """開 ipad_link.py、讀它的訊息；死掉就重開（它自己回報 error 的話不重開）。"""

    def __init__(self, on_message, log_path, cmd=None, game=phone.GAME):
        self.on_message, self.log_path, self.game = on_message, log_path, game
        self.cmd = cmd or [sys.executable, "-X", "utf8", "-u", os.path.join(HERE, "ipad_link.py")]
        self.stopping = threading.Event()
        self.lock = threading.Lock()
        self.proc = None
        self.opened = False         # 連上過了：之後重開不要再把遊戲叫到最前面
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        os.makedirs(os.path.dirname(self.log_path), exist_ok=True)
        mode = "wb"
        while not self.stopping.is_set():
            port, password = free_port(), secrets.token_urlsafe(16)
            fatal = ready = False
            try:
                with open(self.log_path, mode) as err, self.lock:
                    if self.stopping.is_set():
                        return
                    proc = self.proc = subprocess.Popen(
                        self.cmd + ["--port", str(port), "--game", self.game] + ["--no-launch"] * self.opened, cwd=HERE,
                        env=dict(os.environ, RD_IPAD_PW=password), stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE, stderr=err, creationflags=NOWIN | ABOVE)
                mode = "ab"
                for line in proc.stdout:
                    try:
                        msg = json.loads(line.decode("utf-8"))
                        fatal = fatal or msg["t"] == "error"
                        ready = ready or msg["t"] == "ready"
                        self.opened = self.opened or ready
                    except (ValueError, KeyError, TypeError):
                        continue
                    self.on_message(msg, port, password)
                proc.wait()
                proc.stdout.close()
            except OSError as e:
                self.on_message({"t": "step", "text": f"連線程式開不起來：{e}"}, port, password)
            self.on_message({"t": "down"}, port, password)
            if fatal or self.stopping.is_set():
                return
            self.on_message({"t": "step", "text": "連線斷了，重新連線中" if ready else "連線程式停了，3 秒後重開"}, port, password)
            self.stopping.wait(RESTART_FAST if ready else RESTART_WAIT)

    def restart(self, hard=False):
        """收掉現在這支，_run 會馬上重開。hard：iPad 已經沒聲音，讓它自己收尾會卡十幾秒，直接砍。"""
        with self.lock:
            proc = self.proc
        if proc is None or proc.poll() is not None or self.stopping.is_set():
            return
        try:
            proc.stdin.close()
        except OSError:
            pass
        if hard:
            proc.kill()
            return
        timer = threading.Timer(CLOSE_WAIT, proc.kill)      # 已經結束的話 kill 沒有作用
        timer.daemon = True
        timer.start()

    def close(self):
        """關 stdin 讓它自己收尾；等太久才砍（只砍自己開的這支）。"""
        with self.lock:
            self.stopping.set()
            proc = self.proc
        if proc:
            try:
                proc.stdin.close()
            except OSError:
                pass
            try:
                proc.wait(CLOSE_WAIT)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(5)
        self.thread.join(5)


# ---------------------------------------------------------------- 給 phone.run 的 j
def battery_text(b):
    """(字, 要不要提醒：0 = 沒事、1 = 沒接電、2 = 沒接電又快沒電)。b = 連線程式的 battery 訊息，還沒收到是 None。"""
    if not b:
        return "", 0
    if b["plugged"]:
        state = "已充飽" if b["full"] else "充電中" if b["charging"] else "有接電"     # 接電腦 USB 常常只夠打平，不算在充
        return f"電量 {b['level']}% · {state}", 0
    return f"電量 {b['level']}% · 沒接電", 2 if b["level"] <= 20 else 1


class Bridge:
    def __init__(self, data_dir=HERE, link_cmd=None, echo=None, game=phone.GAME):
        self.game = game
        self.why = ""           # 按了停止、關視窗
        self.fatal = ""         # 連線程式說做不下去
        self.step = "正在啟動連線程式"
        self.front = False
        self.panel = 0          # 面板裝的角度
        self.battery = None     # 最近一次的 battery 訊息
        self.joining = False    # 正在進房
        self.stream = self.touch = None
        self.lock = threading.Lock()
        self.was_front = False
        self.taps, self.stuck_ok = collections.deque(), 0.0
        self.echo = echo
        logs = os.path.join(data_dir, "logs")
        os.makedirs(logs, exist_ok=True)
        self.log_file = os.path.join(logs, time.strftime("ipad_%Y%m%d_%H%M%S.log"))
        self.link = Link(self._on_link, os.path.join(logs, "ipad_link.log"), link_cmd, game)

    def _on_link(self, msg, port, password):
        kind = msg["t"]
        if kind == "step":
            self.step = msg.get("text", "")
            self.log(self.step)
        elif kind == "ready":
            with self.lock:
                if self.stream is None or self.stream.port != port:
                    self._drop()
                    if not self.link_closing():
                        self.touch = Touch(port, password)
                        self.stream = Stream(port, password, self.touch.warm, self._dead)
            self.step = "iPad 畫面連線中"
        elif kind == "panel":
            self.panel = msg.get("rot", 0)
        elif kind == "battery":
            self.battery = msg
        elif kind == "front":
            self.front = bool(msg.get("on"))
        elif kind == "error":
            self.fatal = self.step = msg.get("text", "連不上 iPad")
            self.log(self.fatal)
        elif kind == "down":
            self.front = False
            with self.lock:
                self._drop()

    def _dead(self):
        self.log("iPad 沒有回應，重新連線")
        self.link.restart(hard=True)

    def _stuck(self, x, y):
        """按鈕沒反應：同一點一直點。有一次斷線接回來後拖曳有效、按鈕全部沒反應，SP 堆了 50 秒，
        重開連線就好（2026-12-24），所以這裡自己重開。"""
        now = time.monotonic()
        self.taps.append((now, x, y))
        while self.taps[0][0] < now - STUCK_SECS:
            self.taps.popleft()
        if now < self.stuck_ok or sum(abs(a - x) < 4 and abs(b - y) < 4 for _, a, b in self.taps) < STUCK_TAPS:
            return
        self.taps.clear()
        self.stuck_ok = now + STUCK_AGAIN
        self.log("按鈕好像沒反應，重新連線")
        self.link.restart()

    def link_closing(self):
        link = getattr(self, "link", None)
        return link is not None and link.stopping.is_set()

    def _drop(self):
        stream, touch, self.stream, self.touch = self.stream, self.touch, None, None
        if stream:
            stream.close()
        if touch:
            touch.close()

    def close(self):
        self.why = self.why or "關閉"
        self.link.close()
        with self.lock:
            self._drop()

    @property
    def connected(self):
        s = self.stream
        return bool(s and s.live) and not self.fatal

    def start(self):
        """每次開始跑之前：清掉上次的停止、讓第一次 frame() 一定拿得到圖。"""
        self.why = ""
        if self.stream:
            self.stream.rewind()

    def log(self, text):
        try:
            with open(self.log_file, "a", encoding="utf-8") as f:
                f.write(text + "\n")
        except OSError:
            pass
        if self.echo:
            self.echo(text)

    def stopped(self):
        return self.why or self.fatal

    def foreground(self):
        s = self.stream
        on = bool(self.front and s and s.live)
        if on and not self.was_front:
            s.rewind()          # phone.Device 回到遊戲時會丟掉舊圖，畫面沒動也要再給一張
        self.was_front = on
        return self.game if on else ""

    def size(self):
        s = self.stream
        W, H = s.geometry()[3:] if s else layout(1640, 2360)
        return (W, H, W, H)

    def window(self):
        W, H = self.size()[:2]
        return (0, 0, W, H)

    def frame(self, timeout_ms):
        s = self.stream
        if s is None:
            time.sleep(timeout_ms / 1000)
            return None
        return s.frame(timeout_ms)

    def _device_point(self, stream, x, y):
        """觸控座標永遠照 iPad 直拿的方向，跟面板怎麼裝無關（2026-12-24 在 iPad mini 6 上試出來的）。
        stream.rotation 是影像要轉的角度，加回面板的角度就是畫面目前相對於直拿轉了幾度。"""
        W, H = stream.geometry()[3:]
        u, v = native_point(x / W, y / H, stream.rotation + self.panel)
        return tuple(min(max(round(a * 65535), 0), 65535) for a in (u, v))

    def tap(self, x, y):
        stream, touch = self.stream, self.touch         # 連線執行緒隨時可能換掉
        if stream is None or touch is None or self.foreground() != self.game:
            return False
        ok = touch.tap(self._device_point(stream, x, y))
        self._stuck(x, y)
        return ok

    def swipe(self, x1, y1, x2, y2, ms):
        stream, touch = self.stream, self.touch
        if stream is None or touch is None or self.foreground() != self.game:
            return False
        return touch.swipe(self._device_point(stream, x1, y1), self._device_point(stream, x2, y2), ms)


def run_script(bridge, deck, dry, data_dir=HERE):
    result = phone.run(bridge, data_dir, deck, "--dry" if dry else "")
    bridge.log(result)
    return result


def join_and_run(bridge, number, deck, dry, data_dir=HERE, before=None):
    """先停掉還在跑的 before、走到房號 number 的房間，進去了才跑腳本。"""
    bridge.joining = True
    try:
        if before:
            bridge.why = "換房間"
            before.join(STOP_WAIT)
            if before.is_alive():
                bridge.log("上一支腳本停不下來")
                return
            if bridge.why not in ("", "換房間"):        # 等的時候按了停止、關視窗
                return
        bridge.start()
        error = room.join(bridge, number, bridge.log)
    finally:
        bridge.joining = False
    if error:
        bridge.log("沒有進房：" + error)
        if not (before and error == room.IN_BATTLE):
            return
        bridge.log("接著打原本這場")        # 為了換房間才停掉的，不能就這樣丟著不管
    return run_script(bridge, deck, dry, data_dir)


def valid_room(text):
    return 0 < len(text) <= 8 and text.isascii() and text.isdigit()


def can_join(connected, number, joining, has_deck):
    return bool(connected and has_deck and not joining and valid_room(number))


# ---------------------------------------------------------------- 命令列
def _print(text):
    out = sys.__stdout__        # phone.run 會換掉 sys.stdout；沒有主控台時是 None
    if out:
        try:
            out.write(text + "\n")
            out.flush()
        except (OSError, ValueError):
            pass


def wait_connected(bridge):
    while not bridge.connected:
        if bridge.fatal:
            return False
        time.sleep(0.2)
    return True


def check_link(bridge, seconds, data_dir=HERE):
    """只連線和存圖，不點。"""
    if not wait_connected(bridge):
        return 1
    out = os.path.join(data_dir, "logs", "ipad_check")
    os.makedirs(out, exist_ok=True)
    stream, last = bridge.stream, None
    stream.rewind()
    before = dict(stream.stats)
    t0 = time.monotonic()
    for i in range(max(1, int(seconds))):
        data = stream.frame(200)
        if data is not None:
            W, H = bridge.size()[:2]
            last = np.frombuffer(data, np.uint8).reshape(H, W, 4)
        if last is not None:
            Image.fromarray(last[:, :, :3]).save(os.path.join(out, f"{i:03d}.png"))
        time.sleep(max(0.0, t0 + i + 1 - time.monotonic()))
    took = time.monotonic() - t0
    n = {k: v - before.get(k, 0) for k, v in stream.stats.items()}
    f = stream.latest
    if f is None or last is None:
        bridge.log("沒有收到畫面")
        return 1
    cw, ch, rot, W, H = stream.geometry()
    bridge.log(f"影像 {f.width}x{f.height}，iPad 畫面 {stream.display}、rotation {stream.rotation}；"
               f"內容 {cw}x{ch}、轉 {rot} 度、虛擬螢幕 {W}x{H}")
    bridge.log(f"{n.get('frames', 0) / took:.1f} 張／秒，解碼平均 {n.get('decode_ms', 0) / max(1, n.get('frames', 0)):.1f} 毫秒，"
               f"換算平均 {n.get('convert_ms', 0) / max(1, n.get('converts', 0)):.1f} 毫秒，解碼錯誤 {n.get('errors', 0)} 次")
    bridge.log("colorspace {}、color_range {}、color_primaries {}".format(
        *(getattr(f, k, "拿不到") for k in ("colorspace", "color_range", "color_primaries"))))
    bridge.log(f"偵測到縮小 {n.get('crops', 0)} 次")
    finder = phone.Finder(os.path.join(HERE, "templates_phone", "anchor.npz"))
    hit = finder.search(last[:, :, 1], (0, 0, W, H))
    bridge.log("Finder：找不到" if hit is None else
               f"Finder：左 {hit[0]:.1f}、上 {hit[1]:.1f}、k {hit[2]:.4f}、分數 {hit[3]:.2f}")
    bridge.log(f"圖存在 {out}")
    return 0


def run_cli(args):
    bridge = Bridge(echo=_print)
    try:
        if args.check is not None:
            return check_link(bridge, args.check)
        if not wait_connected(bridge):
            return 1
        bridge.start()
        if args.room:
            worker = threading.Thread(target=join_and_run, args=(bridge, args.room, args.deck, args.dry), daemon=True)
        else:
            worker = threading.Thread(target=run_script, args=(bridge, args.deck, args.dry), daemon=True)
        worker.start()
        try:
            while worker.is_alive():
                worker.join(0.2)
        except KeyboardInterrupt:
            bridge.why = "按了 Ctrl+C"
            worker.join(20)
        return 0
    except KeyboardInterrupt:
        return 1
    finally:
        bridge.close()


# ---------------------------------------------------------------- 小視窗
class App:
    def __init__(self, root, data_dir=HERE, link_cmd=None):
        import tkinter as tk
        import tkinter.font as tkfont

        import launcher as L
        self.tk, self.L, self.root, self.data_dir = tk, L, root, data_dir
        self.lines = queue.Queue()
        self.worker = self.before = None      # before = 換房間時還沒停下來的舊執行緒
        self.closing = False
        self.state_file = os.path.join(data_dir, "logs", "ipad_state.json")
        root.title("RD iPad 版")
        root.configure(bg=L.BG)
        k = root.winfo_fpixels("1i") / 96       # 高 DPI：像素大小跟著放大
        root.geometry(f"{int(520 * k)}x{min(int(700 * k), root.winfo_screenheight() - 80)}")
        root.minsize(int(460 * k), int(560 * k))
        fam = "Microsoft JhengHei UI" if "Microsoft JhengHei UI" in tkfont.families() else "Microsoft JhengHei"
        f = self.f = {"h1": (fam, 17, "bold"), "b": (fam, 11, "bold"), "n": (fam, 10), "s": (fam, 9),
                      "big": (fam, 13, "bold"), "mono": ("Consolas", 10)}
        tk.Label(root, text="RD iPad 版", bg=L.BG, fg=L.TEXT, font=f["h1"]).pack(anchor="w", padx=16, pady=(10, 6))

        card = tk.Frame(root, bg=L.CARD)
        card.pack(fill="x", padx=16, pady=(0, 6))
        self.dot = tk.Label(card, text="●", bg=L.CARD, fg=L.WARN, font=f["b"])
        self.dot.pack(side="left", padx=(12, 6), pady=8, anchor="n")
        self.battery = tk.Label(card, text="", bg=L.CARD, fg=L.DIM, font=f["n"])
        self.battery.pack(side="right", padx=(0, 12), pady=8, anchor="n")     # 先放右邊，左邊的字才知道剩多寬
        self.status = tk.Label(card, text="", bg=L.CARD, fg=L.TEXT, font=f["n"], anchor="w", justify="left")
        self.status.pack(side="left", fill="x", expand=True, pady=8, padx=(0, 12))
        self.status.bind("<Configure>", lambda e: self.status.config(wraplength=e.width - 8))

        grid = tk.Frame(root, bg=L.BG)
        grid.pack(fill="x", padx=16)
        self.decks = [(os.path.basename(p)[:-5], name, d) for name, p, d in L.list_decks()]
        self.tiles = []
        for col in range(2):
            grid.columnconfigure(col, weight=1, uniform="deck")
        for i, (_, name, d) in enumerate(self.decks):
            t = L.Tile(grid, name, f"{len(d.get('dice', []))} 顆骰子 · {d.get('strategy', 'layout')}",
                       lambda i=i: self.pick(i), f)
            t.grid(row=i // 2, column=i % 2, sticky="nsew", padx=(0, 6 if i % 2 == 0 else 0), pady=(0, 6))
            self.tiles.append(t)

        self.dry = tk.BooleanVar(value=False)
        tk.Checkbutton(root, text="只辨識一次，不點", variable=self.dry, bg=L.BG, fg=L.TEXT, selectcolor=L.CARD2,
                       activebackground=L.BG, activeforeground=L.TEXT, font=f["n"]).pack(anchor="w", padx=12)
        row = tk.Frame(root, bg=L.BG)
        row.pack(fill="x", padx=16, pady=(4, 0))
        tk.Label(row, text="房號", bg=L.BG, fg=L.TEXT, font=f["n"]).pack(side="left", padx=(0, 8))
        digits = root.register(lambda s: s == "" or valid_room(s))
        self.number = tk.Entry(row, width=10, font=f["big"], bg=L.CARD2, fg=L.TEXT, insertbackground=L.TEXT, bd=0,
                               highlightthickness=2, highlightbackground=L.CARD2, highlightcolor=L.ACCENT,
                               validate="key", validatecommand=(digits, "%P"))
        self.number.pack(side="left", ipady=3)
        self.enter = L.FlatButton(row, "進房並開始", self.join_room, font=f["b"])
        self.enter.pack(side="left", fill="x", expand=True, padx=(8, 0))
        self.number.bind("<Return>", lambda e: self.join_room())
        self.button = L.FlatButton(root, "▶ 開始", self.toggle, font=f["big"], pady=9)
        self.button.pack(fill="x", padx=16, pady=6)

        box = tk.Frame(root, bg=L.CARD2)
        box.pack(fill="both", expand=True, padx=16, pady=(0, 12))
        bar = tk.Scrollbar(box)
        bar.pack(side="right", fill="y")
        self.text = tk.Text(box, height=8, font=f["mono"], bg=L.CARD2, fg=L.TEXT, bd=0, padx=10, pady=4,
                            wrap="char", highlightthickness=0, yscrollcommand=bar.set, state="disabled")
        self.text.pack(side="left", fill="both", expand=True)
        bar.config(command=self.text.yview)

        saved = self._load()
        names = [d[0] for d in self.decks]
        self.sel = names.index(saved) if saved in names else 0
        if self.decks:
            self.pick(self.sel)
        self.bridge = Bridge(data_dir, link_cmd, echo=self.lines.put)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.after = None
        self.tick()

    def _load(self):
        try:
            with open(self.state_file, encoding="utf-8") as fh:
                return json.load(fh).get("deck")
        except (OSError, ValueError, AttributeError):
            return None

    def pick(self, i):
        self.sel = i
        for j, t in enumerate(self.tiles):
            t.select(j == i)
        try:
            os.makedirs(os.path.dirname(self.state_file), exist_ok=True)
            with open(self.state_file, "w", encoding="utf-8") as fh:
                json.dump({"deck": self.decks[i][0]}, fh, ensure_ascii=False)
        except OSError:
            pass

    @property
    def running(self):
        return any(t and t.is_alive() for t in (self.worker, self.before))

    def toggle(self):
        if self.running:
            self.bridge.why = "按了停止"
        elif self.bridge.connected and self.decks:
            self.bridge.start()         # 在這條執行緒清，馬上按停止才不會被清掉
            self.worker = threading.Thread(target=run_script, daemon=True,
                                           args=(self.bridge, self.decks[self.sel][0], self.dry.get(), self.data_dir))
            self.worker.start()
        self.refresh()

    def _can_join(self):
        return can_join(self.bridge.connected, self.number.get(), self.bridge.joining, bool(self.decks))

    def join_room(self):
        if not self._can_join():
            return
        number = self.number.get()
        self.number.delete(0, "end")
        self.before = next((t for t in (self.worker, self.before) if t and t.is_alive()), None)
        self.bridge.joining = True      # 馬上鎖住按鈕，不要等執行緒起來
        self.worker = threading.Thread(target=join_and_run, daemon=True, args=(
            self.bridge, number, self.decks[self.sel][0], self.dry.get(), self.data_dir, self.before))
        self.worker.start()
        self.refresh()

    def refresh(self):
        L, b = self.L, self.bridge
        if b.fatal:
            color, text = L.BAD, b.fatal
        elif b.connected:
            color, text = L.OK, "iPad 已連線" + ("" if b.front else "（遊戲不在最前面）")
        else:
            color, text = L.WARN, b.step
        self.dot.config(fg=color)
        self.status.config(text=text)
        text, warn = battery_text(b.battery if b.connected else None)
        self.battery.config(text=text, fg=(L.DIM, L.WARN, L.BAD)[warn])
        if self.running:
            want = ("■ 停止", "#3a1f27", L.BAD, True)
        else:
            want = ("▶ 開始", "#1f6f4a", "#ffffff", b.connected and bool(self.decks))
        if want != getattr(self, "_shown", None):
            self._shown = want
            label, bg, fg, on = want
            self.button.config(text=label)
            self.button.hover_bg = "#4a2530" if self.running else "#26875a"
            self.button.set_enabled(on, bg=bg, fg=fg)
        on = self._can_join()
        if on != self.enter.enabled or not self.enter.base == L.LINE:
            self.enter.hover_bg = L.CARD2
            self.enter.set_enabled(on, bg=L.LINE)

    def drain(self):
        new = []
        while not self.lines.empty():
            new.append(self.lines.get())
        if not new:
            return
        self.text.config(state="normal")
        self.text.insert("end", "".join(line + "\n" for line in new[-500:]))
        extra = int(self.text.index("end-1c").split(".")[0]) - 1 - 500
        if extra > 0:
            self.text.delete("1.0", f"{extra + 1}.0")
        self.text.config(state="disabled")
        self.text.see("end")

    def tick(self):
        if self.closing:
            return
        self.drain()
        self.refresh()
        self.after = self.root.after(200, self.tick)

    def close(self):
        """停腳本、收掉連線程式再結束（先把視窗藏起來，不要看起來卡住）。"""
        self.closing = True
        if self.after:
            self.root.after_cancel(self.after)
        self.root.withdraw()
        self.bridge.why = "關視窗"
        for t in (self.worker, self.before):
            if t:
                t.join(10)
        self.bridge.close()
        self.root.destroy()


def main(argv=None):
    p = argparse.ArgumentParser(description="RD iPad 版")
    p.add_argument("--deck", help="decks/ 裡的牌組名稱；有給就不開視窗")
    p.add_argument("--dry", action="store_true", help="只辨識一次，不點")
    p.add_argument("--room", metavar="房號", help="先進這個合作房間再跑（跟 --deck 一起用）")
    p.add_argument("--check", type=float, metavar="秒數", help="只連線和存圖，不點")
    args = p.parse_args(argv)
    if args.room is not None and not (args.deck and valid_room(args.room)):
        p.error("--room 要跟 --deck 一起用，房號是最多 8 個數字")
    if ABOVE:           # 原本由主程式靠 psutil 調
        import ctypes
        k = ctypes.windll.kernel32
        k.GetCurrentProcess.restype = ctypes.c_void_p
        k.SetPriorityClass(ctypes.c_void_p(k.GetCurrentProcess()), ABOVE)
    if args.deck or args.check is not None:
        return run_cli(args)
    try:        # 高 DPI 螢幕字不要糊
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except (AttributeError, OSError):
        pass
    import tkinter as tk
    root = tk.Tk()
    App(root)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
