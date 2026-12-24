"""ipad.py／ipad_link.py 的測試：假的畫面伺服器、假的連線程式，不接 iPad、不連外網。
執行（要用裝了 pymobiledevice3 的 Python）：D:\\devtools\\ipad\\venv\\Scripts\\python.exe -X utf8 tests\\test_ipad.py"""
import os
import sys

os.environ["OPENBLAS_NUM_THREADS"] = "1"
try:
    import av
except ImportError:
    print("跳過：這個 Python 沒有 av（要用 iPad 版的 venv）")
    sys.exit(0)

import asyncio
import base64
import glob
import io
import json
import queue
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
from av.video.reformatter import VideoReformatter

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
import ipad
import ipad_link
import phone
import room

NO_PSUTIL = sys.modules.get("psutil", 1) is None

_Popen, _connect = subprocess.Popen, socket.create_connection


def _popen(args, *a, **k):
    if not (isinstance(args, list) and args[0] == sys.executable):
        raise AssertionError(f"測試中不可以開外部程式：{args}")
    return _Popen(args, *a, **k)


def _local_only(address, *a, **k):
    if address[0] != "127.0.0.1":
        raise AssertionError(f"測試中不可以對外連線：{address}")
    return _connect(address, *a, **k)


subprocess.Popen = _popen           # 保險：換掉 core 有漏的話，不會真的碰到雷電／adb
socket.create_connection = _local_only
sys.modules["psutil"] = None        # 也免得主程式調高測試行程的優先權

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


def until(cond, timeout=5.0):
    end = time.monotonic() + timeout
    while not cond():
        if time.monotonic() > end:
            return False
        time.sleep(0.01)
    return True


# ---------------------------------------------------------------- 合成畫面和 HEVC
def nals(data):
    """Annex B → NAL 清單。"""
    return [p.rstrip(b"\x00") for p in bytes(data).split(b"\x00\x00\x01") if p.rstrip(b"\x00")]


class Encoder:
    def __init__(self, w, h):
        self.w, self.h = w, h
        c = self.c = av.CodecContext.create("libx265", "w")
        c.width, c.height, c.pix_fmt = w, h, "yuv420p"
        c.time_base = __import__("fractions").Fraction(1, 60)
        c.flags |= av.codec.context.Flags.global_header
        c.options = {"preset": "ultrafast", "tune": "zerolatency",
                     "x265-params": "bframes=0:repeat-headers=0:log-level=none:pools=1:frame-threads=1:qp=10"}
        c.open()
        from pymobiledevice3.remote.core_device.screen_stream import hevc_decoder_configuration_record
        sets = {(n[0] >> 1) & 0x3F: n for n in nals(c.extradata)}
        self.hvcc = hevc_decoder_configuration_record(sets[32], sets[33], sets[34])
        self.pts = 0

    def packet(self, planes):
        """(種類, 4-byte 長度前綴的 NAL)。"""
        frame = av.VideoFrame(self.w, self.h, "yuv420p")
        for p, a in zip(frame.planes, planes):
            buf = np.zeros((p.height, p.line_size), np.uint8)
            buf[:, :p.width] = a
            p.update(buf)
        frame.pts = self.pts
        self.pts += 1
        out = self.c.encode(frame)
        assert len(out) == 1, f"編碼器延遲了：{len(out)}"
        units = nals(bytes(out[0]))
        return 0 if out[0].is_keyframe else 1, b"".join(len(n).to_bytes(4, "big") + n for n in units)


def to_planes(rgb):
    """RGB → BT.709 有限範圍的 Y、U、V。"""
    f = av.VideoFrame.from_ndarray(np.ascontiguousarray(rgb), "rgb24")
    y = VideoReformatter().reformat(f, format="yuv420p", src_colorspace=1, dst_colorspace=1,
                                    src_color_range=2, dst_color_range=1)
    return [np.frombuffer(p, np.uint8).reshape(-1, p.line_size)[:p.height, :p.width].copy() for p in y.planes]


def padded(rgb, w, h, fill=(16, 128, 128)):
    """畫面貼在 w×h 影像的左上角，其他填 fill（黑 = 編碼器補 16 倍數；128 = 縮小時的純灰）。"""
    planes = [np.full((h >> s, w >> s), v, np.uint8) for s, v in zip((0, 1, 1), fill)]
    for dst, src in zip(planes, to_planes(rgb)):
        dst[:src.shape[0], :src.shape[1]] = src
    return planes


COLORS = [(220, 30, 30), (30, 200, 40), (40, 60, 220), (230, 220, 40)]   # 左上、右上、左下、右下


def quadrants(w, h):
    a = np.zeros((h, w, 3), np.uint8)
    for i, c in enumerate(COLORS):
        a[(i // 2) * h // 2:(i // 2 + 1) * h // 2, (i % 2) * w // 2:(i % 2 + 1) * w // 2] = c
    return a


def quad_errors(img):
    """四個角附近跟該有的顏色最多差多少。"""
    h, w = img.shape[:2]
    worst = 0
    for i, c in enumerate(COLORS):
        for x, y in ((4, 4), (w // 6, h // 6)):      # 最邊緣 2～3 像素的色度會混到補的那一邊，不比
            X = w - 1 - x if i % 2 else x
            Y = h - 1 - y if i // 2 else y
            worst = max(worst, int(np.abs(img[Y, X, :3].astype(int) - c).max()))
    return worst


# ---------------------------------------------------------------- 假的畫面伺服器（照 screen_stream.py 的格式）
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _ok(self):
        want = "Basic " + base64.b64encode(f"rd:{self.server.fake.password}".encode()).decode()
        if self.headers.get("Authorization") == want:
            return True
        self.server.fake.refused += 1
        self._reply(401, b"", close=True)
        return False

    def _reply(self, status, body, close=False):
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        if close:
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def setup(self):
        super().setup()
        self.server.fake.conns.append(self.connection)

    def do_GET(self):
        fake = self.server.fake
        if not self._ok():
            return
        if self.path == "/codec":
            self._reply(200, json.dumps(fake.config).encode(), close=True)
            return
        self.send_response(200)
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Connection", "close")
        self.end_headers()
        q = queue.Queue()
        for m in fake.initial:
            q.put(m)
        fake.subscribers.append(q)
        try:
            while True:
                m = q.get()
                if m is None:
                    self.wfile.write(b"0\r\n\r\n")
                    break
                self.wfile.write(f"{len(m):x}\r\n".encode() + m + b"\r\n")
        except OSError:
            pass
        finally:
            fake.subscribers.remove(q)
            self.close_connection = True

    def do_POST(self):
        fake = self.server.fake
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if not self._ok():
            return
        if self.path == "/pli":
            fake.plis += 1
            self._reply(202, b"ok", close=True)
            return
        d = json.loads(body)
        fake.touches.append((time.perf_counter(), d["type"], d["x"], d["y"]))
        if len(fake.touches) == fake.fail_at:       # 中途壞一下
            self._reply(500, b"", close=True)
            return
        self._reply(200, b"ok")


def message(kind, data):
    data = json.dumps(data).encode() if isinstance(data, dict) else data
    return (len(data) + 1).to_bytes(4, "big") + bytes([kind]) + data


class Fake:
    def __init__(self, enc, display=None, rotation=0, password="pw"):
        self.password = password
        self.config = self.make_config(enc, display, rotation)
        self.initial, self.subscribers, self.touches, self.conns = [], [], [], []
        self.plis = self.refused = 0
        self.fail_at = 0
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.server.fake = self
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()

    @staticmethod
    def make_config(enc, display, rotation):
        c = {"codec": "hev1", "description": base64.b64encode(enc.hvcc).decode()}
        if display:
            c["display"] = {"width": display[0], "height": display[1], "rotation": rotation}
        return c

    def push(self, kind, data):
        for q in list(self.subscribers):
            q.put(message(kind, data))

    def close(self):
        for q in list(self.subscribers):
            q.put(None)
        self.server.shutdown()
        self.server.server_close()
        for c in self.conns:        # 開著的長連線也斷掉
            try:
                c.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


def touched(fake):
    return [t for t in fake.touches if t[1:] != ("release", 0, 0)]      # 不算暖機那一下


def grab(stream, timeout=3000):
    data = stream.frame(timeout)
    if data is None:
        return None
    W, H = stream.geometry()[3:]
    assert len(data) == W * H * 4, (len(data), W, H)
    return np.frombuffer(data, np.uint8).reshape(H, W, 4)


class Scene:
    """一個假伺服器配一條 Stream。show() 送一張、回傳換算出來的圖。"""

    def __init__(self, w, h, display=None, rotation=0):
        self.enc = Encoder(w, h)
        self.fake = Fake(self.enc, display, rotation)
        self.stream = ipad.Stream(self.fake.port, "pw")
        until(lambda: self.fake.subscribers and self.stream.connected)

    def show(self, planes):
        self.fake.push(*self.enc.packet(planes))
        return grab(self.stream)

    def close(self):
        self.stream.close()
        self.fake.close()


# ---------------------------------------------------------------- 1. 幾何
def test_geometry():
    check("layout 1640x2360 → 668x960", ipad.layout(1640, 2360) == (668, 960), ipad.layout(1640, 2360))
    check("layout 2360x1640 → 1382x960", ipad.layout(2360, 1640) == (1382, 960), ipad.layout(2360, 1640))
    check("layout 9:16 → 540x960", ipad.layout(1080, 1920) == (540, 960))
    W, H = ipad.layout(1640, 2360)
    check("虛擬螢幕上的對戰畫面 1:1", phone.View(W, H, W, H).place == (64, 0, 1))

    for rot in (0, 90, 180, 270, -90):
        native = np.zeros((60, 40), np.uint8)
        native[11, 29] = 255            # 面板原生方向上的一個點
        upright = np.rot90(native, -(rot % 360) // 90)        # 順時針轉 rot 度
        y, x = np.argwhere(upright)[0]
        u, v = (x + 0.5) / upright.shape[1], (y + 0.5) / upright.shape[0]
        nu, nv = ipad.native_point(u, v, rot)
        check(f"native_point {rot}：換回原生座標", abs(nu * 40 - 29.5) < 1e-6 and abs(nv * 60 - 11.5) < 1e-6,
              (nu * 40, nv * 60))

    check("content_size：補 16 的倍數", ipad.content_size(1648, 2368, 1640, 2360) == (1640, 2360))
    check("content_size：太寬會縮小", ipad.content_size(1408, 2048, 2816, 4000) == (1408, 2000))


# ---------------------------------------------------------------- 2. 畫面
def test_decode():
    s = Scene(416, 592, (410, 590))
    try:
        got = []
        for i in range(8):
            level = 30 + 25 * i
            t = time.perf_counter()
            img = s.show(padded(np.full((590, 410, 3), level, np.uint8), 416, 592))
            got.append(img is not None and abs(float(img[:, :, :3].mean()) - level) < 3
                       and time.perf_counter() - t < 1.5)
        check("送第 n 張就拿得到第 n 張", all(got), got)
        check("沒有新影像 frame 回 None", s.stream.frame(100) is None)
        check("大小是虛擬螢幕 668x960", s.stream.geometry()[3:] == (668, 960), s.stream.geometry())
        img = s.show(padded(quadrants(410, 590), 416, 592))
        check(f"補 16 倍數的黑邊有切掉、顏色正確（最大差 {quad_errors(img)}）", quad_errors(img) <= 8)
        check("沒縮小的畫面不當成縮小", s.stream.crop is None and not s.stream.stats["crops"])

        # 縮到左上角、其他補純灰
        for cw, ch in ((270, 388), (206, 296)):
            small = quadrants(cw, ch)
            img = s.show(padded(small, 416, 592, (128, 128, 128)))
            crop = s.stream.crop
            check(f"縮到 {cw}x{ch}：邊界準到 2 像素", crop and abs(crop[0] - cw) <= 2 and abs(crop[1] - ch) <= 2, crop)
            check(f"縮到 {cw}x{ch}：拉回滿版（最大差 {quad_errors(img)}）", quad_errors(img) <= 12)
        img = s.show(padded(quadrants(410, 590), 416, 592))
        check("下一張正常的畫面不再裁", s.stream.crop is None and quad_errors(img) <= 8)
        check("整片灰不當成縮小", s.show(padded(np.full((590, 410, 3), 128, np.uint8), 416, 592)) is not None
              and s.stream.crop is None)
    finally:
        s.close()


def test_rotation():
    s = Scene(416, 592, (410, 590), 0)
    try:
        for rot in (90, 180, 270):
            uw, uh = (590, 410) if rot != 180 else (410, 590)
            up = quadrants(uw, uh)
            native = np.ascontiguousarray(np.rot90(up, rot // 90))     # 轉正的反方向
            s.fake.push(4, {"rotation": rot})
            planes = padded(native, 416, 592)
            s.show(planes)
            img = s.show(planes)
            W, H = ipad.layout(uw, uh)
            check(f"旋轉 {rot}：轉正、大小 {W}x{H}（最大差 {quad_errors(img)}）",
                  img.shape == (H, W, 4) and s.stream.geometry()[2:] == (rot, W, H) and quad_errors(img) <= 8,
                  s.stream.geometry())
    finally:
        s.close()

    # 影像已經是橫的（跟面板原生方向不同）：不用再轉
    s = Scene(592, 416, (410, 590), 90)
    try:
        img = s.show(padded(quadrants(590, 410), 592, 416))
        check("iPad 已照橫向畫：不轉", s.stream.geometry()[2:] == (0, 1382, 960) and quad_errors(img) <= 8,
              s.stream.geometry())
    finally:
        s.close()


def test_messages():
    old, ipad.PLI_AFTER = ipad.PLI_AFTER, 0.4
    s = Scene(416, 592, (410, 590))
    try:
        full = padded(quadrants(410, 590), 416, 592)
        s.show(full)
        s.fake.push(4, {"rotation": 180})       # 只轉方向、沒有新影像
        img = grab(s.stream)
        check("種類 4：同一張照新方向再給一次",
              img is not None and np.abs(img[5, 5, :3].astype(int) - COLORS[3]).max() <= 8)
        s.fake.push(4, {"rotation": 0})
        grab(s.stream)

        s.fake.push(5, {"online": False})
        check("種類 5：離線", until(lambda: not s.stream.online))
        s.fake.push(5, {"online": True})
        check("種類 5：回來", until(lambda: s.stream.online))

        enc2 = Encoder(416, 592)           # 伺服器丟過資料：重建解碼器的關鍵影格
        kind, data = enc2.packet(padded(quadrants(410, 590)[::-1].copy(), 416, 592))
        s.fake.push(2, data)
        img = grab(s.stream)
        check("種類 2：重建解碼器後解得出來", img is not None and np.abs(img[5, 5, :3].astype(int) - COLORS[2]).max() <= 8)

        enc3 = Encoder(592, 416)           # 換解碼設定：另一種大小
        s.fake.push(3, Fake.make_config(enc3, (590, 410), 0))
        s.enc = enc3
        img = s.show(padded(quadrants(590, 410), 592, 416))
        check("種類 3：換設定後大小跟著變", img is not None and img.shape == (960, 1382, 4) and quad_errors(img) <= 8)

        good = padded(quadrants(590, 410), 592, 416)
        s.fake.push(1, b"\x00\xff\xff\xff" + b"\x55" * 64)
        check("壞資料：記一次解碼錯誤", until(lambda: s.stream.stats["errors"] == 1), dict(s.stream.stats))
        s.fake.push(*s.enc.packet(good))        # 差分：等關鍵影格，丟掉
        check("壞掉後的差分不給", s.stream.frame(200) is None)
        check("等不到關鍵影格就 POST /pli", until(lambda: s.fake.plis >= 1, 3), s.fake.plis)
        check("解碼壞掉超過 1 秒：手上的圖太舊，不算有畫面", until(lambda: not s.stream.live, 2))
        enc4 = Encoder(592, 416)
        s.fake.push(0, enc4.packet(good)[1])
        img = grab(s.stream)
        check("收到關鍵影格就恢復", img is not None and quad_errors(img) <= 8 and s.stream.live)
        n = s.fake.plis
        time.sleep(0.9)
        check("恢復後不再送 /pli", s.fake.plis == n)

        s.fake.config = Fake.make_config(enc3, (590, 410), 0)       # /codec 給的是現在的設定
        for q in list(s.fake.subscribers):      # 串流斷掉重連：斷線前的舊圖不能再用
            q.put(None)
        check("重連後還沒有新影像：不算有畫面",
              until(lambda: s.stream.connected and s.stream.latest is None) and not s.stream.live)
        s.fake.push(0, Encoder(592, 416).packet(good)[1])
        img = grab(s.stream)
        check("重連後的新影像拿得到", img is not None and quad_errors(img) <= 8 and s.stream.live)
    finally:
        s.close()
        ipad.PLI_AFTER = old
    check("close 之後讀取執行緒結束", not s.stream.thread.is_alive())
    s = Scene(416, 592, (410, 590))         # 畫面不動、卡在讀取中也要馬上關得掉
    t = time.monotonic()
    s.stream.close()
    check(f"卡在讀取時 close 立刻回來（{time.monotonic() - t:.2f} 秒）",
          time.monotonic() - t < 1 and not s.stream.thread.is_alive())
    s.fake.close()


def test_password():
    enc = Encoder(416, 592)
    fake = Fake(enc, (410, 590))
    s = ipad.Stream(fake.port, "wrong")
    try:
        t = time.monotonic()
        check("密碼錯：拿不到畫面、不卡住", s.frame(600) is None and time.monotonic() - t < 2)
        check("密碼錯：有講原因", until(lambda: "密碼" in s.error) and fake.refused >= 1, s.error)
        touch = ipad.Touch(fake.port, "wrong")
        check("密碼錯：觸控回 False", touch.tap((1, 2)) is False and not fake.touches)
    finally:
        s.close()
        fake.close()


# ---------------------------------------------------------------- 3. 觸控
def test_touch():
    fake = Fake(Encoder(64, 64))
    touch = ipad.Touch(fake.port, "pw")
    try:
        ok = touch.tap((100, 200))
        t = fake.touches
        check("tap：contact 再 release、同一點", ok and [x[1:] for x in t] == [("contact", 100, 200), ("release", 100, 200)])
        check(f"tap 按住約 50 毫秒（{(t[1][0] - t[0][0]) * 1000:.0f}）", 0.04 <= t[1][0] - t[0][0] < 0.15)

        t.clear()
        ok = touch.swipe((0, 0), (1000, 500), 160)
        want = [("contact", 0, 0)] + [("contact", 100 * i, 50 * i) for i in range(1, 11)] + [("release", 1000, 500)]
        check("swipe：順序和座標", ok and [x[1:] for x in t] == want, [x[1:] for x in t])
        took = t[-1][0] - t[0][0]
        gaps = np.diff([x[0] for x in t])
        check(f"swipe 160 毫秒：全程 {took * 1000:.0f}、每步中位數 {np.median(gaps) * 1000:.1f}",
              0.165 <= took < 0.3 and 0.012 <= np.median(gaps) <= 0.025)
        t.clear()
        check("swipe 太短也至少兩步", touch.swipe((0, 0), (10, 10), 1) and len(t) == 4)

        t.clear()
        fake.fail_at = 4
        ok = touch.swipe((0, 0), (1000, 500), 160)
        fake.fail_at = 0
        check("拖曳中途失敗：回 False、有補 release",
              ok is False and [x[1] for x in t] == ["contact"] * 4 + ["release"], [x[1] for x in t])

        t.clear()
        touch.tap((1, 1))
        touch.conn.sock.shutdown(socket.SHUT_RDWR)      # 長連線斷了
        check("連線斷了重連一次", touch.tap((5, 5)) is True and t[-1][1:] == ("release", 5, 5))
    finally:
        fake.close()
    touch.close()
    t0 = time.monotonic()
    check("伺服器關掉：tap、swipe 回 False、不卡住",
          touch.tap((1, 1)) is False and touch.swipe((1, 1), (2, 2), 100) is False and time.monotonic() - t0 < 10)


def test_bridge(tmp):
    """座標換算、不在最前面不送。"""
    s = Scene(416, 592, (410, 590), 90)
    bridge = ipad.Bridge.__new__(ipad.Bridge)
    bridge.game, bridge.front, bridge.was_front, bridge.panel = phone.GAME, True, False, 0
    bridge.taps, bridge.stuck_ok = ipad.collections.deque(), 0.0
    bridge.stream, bridge.touch = s.stream, ipad.Touch(s.fake.port, "pw")
    try:
        up = quadrants(590, 410)
        native = np.ascontiguousarray(np.rot90(up, 1))
        s.show(padded(native, 416, 592))
        W, H = bridge.size()[:2]
        check("size／window", (W, H) == (1382, 960) and bridge.window() == (0, 0, 1382, 960), bridge.size())
        bridge.tap(W * 0.25, H * 0.2)       # 轉正畫面左上角那塊（紅）
        _, _, x, y = s.fake.touches[0]
        px = native[int(y / 65535 * 590), int(x / 65535 * 410)]
        check("旋轉 90 的點擊：落在原生畫面的同一塊", tuple(px) == COLORS[0]
              and abs(x - 0.2 * 65535) <= 1 and abs(y - 0.75 * 65535) <= 1, (x, y, px))

        s.fake.touches.clear()
        bridge.panel = 270                  # iPad mini 直拿：影像要轉 90，觸控照直拿的方向、不用轉
        bridge.tap(W * 0.25, H * 0.2)
        _, _, x, y = s.fake.touches[0]
        check("面板橫著裝：觸控不跟著影像轉", abs(x - 0.25 * 65535) <= 1 and abs(y - 0.2 * 65535) <= 1, (x, y))

        s.fake.touches.clear()
        bridge.front = False
        check("不在最前面：不送", bridge.foreground() == "" and not bridge.tap(1, 1)
              and not bridge.swipe(1, 1, 2, 2, 50) and not s.fake.touches)
        bridge.front = True
        check("回到遊戲：畫面沒動也再給一張", bridge.foreground() == phone.GAME and bridge.frame(500) is not None)
        s.fake.push(5, {"online": False})
        until(lambda: not s.stream.online)
        check("畫面離線：當作不在最前面", bridge.foreground() == "" and not bridge.tap(1, 1) and not s.fake.touches)
    finally:
        s.close()


# ---------------------------------------------------------------- 4. ipad_link
def test_front():
    """欄位照 2026-12-24 真的 iPad mini 6（iPadOS 27.3.1）回的。"""
    def app(bundle, front=True, is_app=True):
        return {"bundleIdentifier": bundle, "name": bundle.split(".")[-1], "isApplication": is_app, "foregroundRunning": front}
    g = phone.GAME
    system = [app("com.apple.InputUI"), app("com.apple.springboard", is_app=False),
              {"name": "com.apple.WebKit.GPU", "isApplication": False, "foregroundRunning": True}, {"name": "launchd"}]
    f = ipad_link.in_front
    check("遊戲在最前面", f(system + [app(g)], g) == (True, []))
    check("按了 Home", f(system + [app(g, False), app("com.apple.x.DockFolderViewService")], g)[0] is False)
    check("切換動畫中兩個都在前景：當作不在", f(system + [app(g), app("com.apple.Preferences")], g) == (False, ["com.apple.Preferences"]))
    check("遊戲沒開、清單是空的", f(system, g)[0] is False and f([], g)[0] is False)

    u = lambda now, native: ipad_link.turns({"currentOrientation": now, "nativeOrientation": native})[0]
    check("轉正角度：iPad mini 直拿要轉 90", ipad_link.turns({"currentOrientation": "rot0", "nativeOrientation": "rot270"}) == (90, 270))
    check("轉正角度：面板是直的就照系統說的", [u(f"rot{d}", "rot0") for d in (0, 90, 180, 270)] == [0, 90, 180, 270])
    check("轉正角度：沒寫就不轉", ipad_link.turns({}) == (0, 0) and ipad_link.turns({"currentOrientation": None}) == (0, 0))

    buf = io.StringIO()
    out = ipad_link.Out(buf)
    out.step("甲")
    out.step("甲")
    out.step("乙")
    out.front(True)
    check("同一句 step 不重複送", [json.loads(l) for l in buf.getvalue().splitlines()] ==
          [{"t": "step", "text": "甲"}, {"t": "step", "text": "乙"}, {"t": "front", "on": True}])


def test_link_serve():
    """停止時走畫面伺服器自己的 finally。"""
    from pymobiledevice3.remote.core_device import screen_stream
    seen = []

    class FakeServer:
        def __init__(self, rsd, **kw):
            self.port = kw["http_port"]
            seen.append(kw["password"])

        async def serve(self):
            server = await asyncio.start_server(lambda r, w: w.close(), "127.0.0.1", self.port)
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                pass
            finally:
                server.close()
                seen.append("收尾")

    async def go():
        buf = io.StringIO()
        out, stop = ipad_link.Out(buf), asyncio.Event()
        asyncio.get_running_loop().call_later(3.0, stop.set)
        worker = lambda: ipad_link.serve(out, None, ipad.free_port(), "pw", stop)
        code = await ipad_link.supervise(out, stop, worker)
        return code, buf.getvalue()

    async def fatal():
        buf = io.StringIO()

        async def worker():
            raise ipad_link.Fatal("做不下去")
        code = await ipad_link.supervise(ipad_link.Out(buf), asyncio.Event(), worker)
        return code, json.loads(buf.getvalue())

    real, screen_stream.ScreenStreamServer = screen_stream.ScreenStreamServer, FakeServer
    try:
        code, text = asyncio.run(go(), loop_factory=asyncio.SelectorEventLoop)
        check("畫面伺服器開好送 ready、停止時走它的收尾", code == 0 and '"ready"' in text and seen == ["pw", "收尾"],
              (code, text, seen))
    finally:
        screen_stream.ScreenStreamServer = real
    code, msg = asyncio.run(fatal(), loop_factory=asyncio.SelectorEventLoop)
    check("做不下去：送 error、代碼 1", code == 1 and msg == {"t": "error", "text": "做不下去"})


def test_battery():
    """電量：讀到就送、讀不到照樣繼續；視窗上的字。"""
    from pymobiledevice3.services import diagnostics
    replies = [None, OSError("讀不到"), diagnostics.BatteryInfo(),
               diagnostics.BatteryInfo(level=79, is_charging=True, external_connected=True, fully_charged=False)]

    class Fake:
        def __init__(self, rsd):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            pass

        async def get_battery_info(self):
            r = replies.pop(0)
            if isinstance(r, Exception):
                raise r
            return r

    async def go():
        task = asyncio.ensure_future(ipad_link.watch_battery(ipad_link.Out(buf), None))
        while replies:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.wait({task})
        return task.cancelled()
    buf = io.StringIO()
    old, ipad_link.BATTERY_EVERY = (diagnostics.DiagnosticsService, ipad_link.BATTERY_EVERY), 0.01
    diagnostics.DiagnosticsService, ipad_link.log.disabled = Fake, True
    try:
        # 最後一次之後 replies 空了會 IndexError，也算「讀不到」：一樣要活著，直到被取消
        stopped = asyncio.run(go(), loop_factory=asyncio.SelectorEventLoop)
        got = [json.loads(l) for l in buf.getvalue().splitlines()]
        check("電量：讀不到就跳過、讀到就送、取消就停", stopped
              and got == [{"t": "battery", "level": 79, "plugged": True, "charging": True, "full": False}], got)
    finally:
        (diagnostics.DiagnosticsService, ipad_link.BATTERY_EVERY), ipad_link.log.disabled = old, False
    b = lambda level, plugged=False, charging=False, full=False: ipad.battery_text(
        {"level": level, "plugged": plugged, "charging": charging, "full": full})
    check("電量的字", [ipad.battery_text(None), b(79, True, True), b(42, True), b(100, True, False, True), b(41), b(20)] ==
          [("", 0), ("電量 79% · 充電中", 0), ("電量 42% · 有接電", 0), ("電量 100% · 已充飽", 0),
           ("電量 41% · 沒接電", 1), ("電量 20% · 沒接電", 2)])


def test_download():
    """下載開發者映像時不卡住連線程式；停止不用等它；失敗就繼續。"""
    from pymobiledevice3.services import cryptexd

    def run(fetch, stop_after=None):
        buf = io.StringIO()
        cryptexd.fetch_cryptex_ddi = fetch

        async def go():
            task = asyncio.ensure_future(ipad_link.download_image(ipad_link.Out(buf)))
            await asyncio.wait({task}, timeout=stop_after)
            if not task.done():
                task.cancel()
            return (await asyncio.gather(task, return_exceptions=True))[0]
        t = time.monotonic()
        res = asyncio.run(go(), loop_factory=asyncio.SelectorEventLoop)
        return res, buf.getvalue(), time.monotonic() - t

    def broken():
        raise OSError("沒網路")
    real, ipad_link.log.disabled = cryptexd.fetch_cryptex_ddi, True
    try:
        res, text, _ = run(lambda: "ok")
        check("映像已經在快取：不說下載", res is None and not text, (res, text))
        res, text, took = run(lambda: time.sleep(6), 1.5)
        check("下載很慢：有講、停止馬上停", isinstance(res, asyncio.CancelledError) and "下載" in text and took < 3, (res, text, took))
        check("下載失敗：照樣往下走", run(broken)[0] is None)
    finally:
        cryptexd.fetch_cryptex_ddi = real
        ipad_link.log.disabled = False


def test_wifi(tmp):
    """有線用線；沒有就走 Wi-Fi：先試上次的 IP，不行才用找的，找到就記住。"""
    from pymobiledevice3 import lockdown, usbmux
    from pymobiledevice3.exceptions import NoDeviceConnectedError
    calls, alive, usb = [], set(), []

    class Client:
        udid = "WIFI"

        def __init__(self, hostname):
            self.hostname = hostname

        async def close(self):
            calls.append("關")

    async def connect(hostname=None):
        calls.append(hostname)
        if hostname not in alive:
            raise NoDeviceConnectedError()
        return Client(hostname or "10.0.0.9")

    async def devices():
        return usb

    def find(timeout=0.5):
        calls.clear()
        buf = io.StringIO()

        async def go():
            return await asyncio.wait_for(ipad_link.find_device(ipad_link.Out(buf)), timeout)
        try:
            return asyncio.run(go(), loop_factory=asyncio.SelectorEventLoop), buf.getvalue()
        except asyncio.TimeoutError:
            return None, buf.getvalue()
    hosts, listening = [], set()

    async def port_open(ip):
        return ip in listening
    old = lockdown.create_using_mobdev2, usbmux.list_devices, ipad_link.WIFI_FILE
    old_hot = ipad_link.hotspot_hosts, ipad_link.port_open
    ipad_link.hotspot_hosts, ipad_link.port_open = lambda: list(hosts), port_open
    lockdown.create_using_mobdev2, usbmux.list_devices = connect, devices
    ipad_link.WIFI_FILE = os.path.join(tmp, "wifi.txt")
    try:
        got, text = find()
        check("沒線、Wi-Fi 也沒有：請使用者接線", got is None and ipad_link.NO_DEVICE in text, (got, text))
        alive.add(None)
        got, _ = find()
        check("第一次用 Wi-Fi：找到並記住 IP", got == ("WIFI", True) and open(ipad_link.WIFI_FILE).read() == "10.0.0.9"
              and calls == [None, "關"], (got, calls))
        alive.add("10.0.0.9")
        got, _ = find()
        check("之後直接連上次的 IP", got == ("WIFI", True) and calls == ["10.0.0.9", "關"], (got, calls))
        alive.discard("10.0.0.9")
        got, _ = find()
        check("IP 換了：再用找的", got == ("WIFI", True) and calls == ["10.0.0.9", None, "關"], (got, calls))
        hosts[:] = ["10.0.0.9", "192.168.137.5", "192.168.137.6", "192.168.137.7"]
        listening.update(["192.168.137.6", "192.168.137.7"])        # .6 埠開著但不是配對過的 iPad
        alive.add("192.168.137.7")
        got, _ = find()
        check("熱點：上次的 IP 不通就試 arp 表裡埠開著的、記住連上的",
              got == ("WIFI", True) and calls == ["10.0.0.9", "192.168.137.6", "192.168.137.7", "關"]
              and open(ipad_link.WIFI_FILE).read() == "192.168.137.7", (got, calls))
        hosts.clear()
        usb.append(type("Dev", (), {"serial": "USB", "is_usb": True}))
        got, _ = find()
        check("有接線就用線", got == ("USB", False) and not calls, (got, calls))
    finally:
        lockdown.create_using_mobdev2, usbmux.list_devices, ipad_link.WIFI_FILE = old
        ipad_link.hotspot_hosts, ipad_link.port_open = old_hot


def test_session():
    """一輪連線：映像、叫遊戲、逾時。"""
    sys.modules.pop("psutil", None)     # 函式庫要用；連線程式是另一個行程，本來就沒擋
    try:
        from pymobiledevice3.remote import userspace_tunnel
    finally:
        sys.modules["psutil"] = None
    did, has = [], []

    class Tunnel:
        hang = False

        def __init__(self, serial, provider_factory):
            pass

        async def aopen(self):
            did.append("開")
            if Tunnel.hang:
                await asyncio.sleep(30)

        async def aclose(self):
            did.append("關")

    def rec(name, result=None):
        async def f(*a, **k):
            did.append(name + ("換" if k.get("replace") else ""))
            return result
        return f
    fakes = {"find_device": rec("找", ("U", False)), "check_device": rec("查"), "download_image": rec("下載"), "mount": rec("掛"),
             "clear_old": rec("清"), "is_front": rec("問", False), "launch": rec("叫"), "watch_front": rec("看"), "watch_battery": rec("電"), "serve": rec("播"), "OPEN_LIMIT": 0.3,
             "has_display_service": lambda rsd: has.pop(0) if has else True}
    old = {k: getattr(ipad_link, k) for k in fakes}
    real, userspace_tunnel.UserspaceRsdTunnel = userspace_tunnel.UserspaceRsdTunnel, Tunnel
    for k, v in fakes.items():
        setattr(ipad_link, k, v)
    out = ipad_link.Out(io.StringIO())

    def run(checked=False):
        did.clear()
        out.checked = checked
        try:
            asyncio.run(ipad_link.session(out, 1, "pw", "g", None), loop_factory=asyncio.SelectorEventLoop)
        except (ipad_link.Fatal, asyncio.TimeoutError) as e:
            return type(e).__name__
    try:
        run()
        check("第一次連上：不用檢查映像、把遊戲叫出來",
              [x for x in did if x not in ("看", "電")] == ["找", "查", "下載", "開", "清", "叫", "播", "關"], did)
        run()
        check("重連、使用者在用別的 App：不叫遊戲，先清掉上次殘留的連線",
              [x for x in did if x not in ("看", "電")] == ["找", "查", "下載", "開", "清", "問", "播", "關"], did)
        run(checked=True)
        check("上一輪有連上：不用再查一次 iPad", [x for x in did if x not in ("看", "電")] == ["找", "開", "清", "問", "播", "關"] and out.checked, did)
        ipad_link.is_front = rec("問", True)
        run()
        check("重連、遊戲還在最前面：跟第一次一樣叫一次", [x for x in did if x not in ("看", "電")][4:7] == ["清", "問", "叫"], did)
        has[:] = [False, True]
        run()
        check("剛重新開機：掛映像、重開通道", did[3:7] == ["開", "掛", "關", "開"] and "播" in did, did)
        has[:] = [False, False, True]
        run()
        check("掛的是舊映像：換新的", did[3:9] == ["開", "掛", "關", "開", "掛換", "關"] and "播" in did, did)
        has[:] = [False] * 3
        check("怎麼掛都沒有：說清楚、不要一直試", run() == "Fatal" and "播" not in did, did)
        Tunnel.hang = True
        t = time.monotonic()
        check("開通道卡住：時間到就放棄，外面會重來；下一輪要重查",
              run(checked=True) == "TimeoutError" and time.monotonic() - t < 3 and not out.checked, did)
    finally:
        userspace_tunnel.UserspaceRsdTunnel = real
        for k, v in old.items():
            setattr(ipad_link, k, v)


def test_launch():
    """遊戲打不開時分得出是沒裝還是別的原因，而且都會自己重試。"""
    from pymobiledevice3.remote.core_device import app_service
    from pymobiledevice3.services.dvt.instruments import dvt_provider, process_control

    class Fake:
        def __init__(self, provider):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            pass

        async def launch(self, game, kill_existing):
            assert kill_existing is False       # 不可以把打到一半的遊戲關掉
            raise RuntimeError("打不開")

        async def list_apps(self):
            return apps

    def why():
        try:
            asyncio.run(ipad_link.launch(None, phone.GAME))
        except ipad_link.Retry as e:
            return e.text
        return ""
    places = ((app_service, "AppServiceService"), (dvt_provider, "DvtProvider"), (process_control, "ProcessControl"))
    old = [getattr(m, n) for m, n in places]
    for m, n in places:
        setattr(m, n, Fake)
    ipad_link.log.disabled = True
    try:
        apps = [{"id": "com.other", "n": 1}]
        check("沒裝遊戲：說沒有、會重試", "沒有 Random Dice" in why())
        apps = [{"bundleIdentifier": phone.GAME}]
        check("有裝但打不開：請解鎖", "解鎖" in why())
    finally:
        for (m, n), o in zip(places, old):
            setattr(m, n, o)
        ipad_link.log.disabled = False


FAKE_LINK = r'''
import json, os, sys
folder, mode = sys.argv[1], sys.argv[2]
runs = os.path.join(folder, mode + ".runs")
with open(runs, "a") as f:
    f.write("x")
with open(os.path.join(folder, mode + ".flags"), "a") as f:
    f.write("N" if "--no-launch" in sys.argv else "L")
def send(**m):
    print(json.dumps(m, ensure_ascii=False), flush=True)
assert os.environ["RD_IPAD_PW"] and "--port" in sys.argv and "--game" in sys.argv
print("亂七八糟的一行", flush=True)
send(t="step", text="正在準備")
if mode == "error":
    send(t="error", text="iPad 上沒有這個遊戲")
    sys.exit(1)
send(t="ready")
send(t="front", on=True)
if mode == "die" and os.path.getsize(runs) == 1:
    sys.exit(3)
sys.stdin.read()
open(os.path.join(folder, mode + ".closed"), "w").close()
'''


def fake_link(tmp, mode):
    script = os.path.join(tmp, "fake_link.py")
    with open(script, "w", encoding="utf-8") as f:
        f.write(FAKE_LINK)
    return [sys.executable, "-X", "utf8", "-u", script, tmp, mode]


def test_link(tmp):
    log = os.path.join(tmp, "logs", "link.log")
    got = []
    link = ipad.Link(lambda m, port, pw: got.append(m), log, fake_link(tmp, "ok"))
    check("link：step／ready／front", until(lambda: len(got) >= 3) and [m["t"] for m in got] == ["step", "ready", "front"]
          and got[0]["text"] == "正在準備" and got[2]["on"] is True, got)
    link.close()
    check("link：關 stdin 就收掉", os.path.exists(os.path.join(tmp, "ok.closed")) and link.proc.returncode == 0)

    old, ipad.RESTART_WAIT = ipad.RESTART_WAIT, 0.3
    try:
        got = []
        link = ipad.Link(lambda m, port, pw: got.append(m), log, fake_link(tmp, "die"))
        check("link：死掉重開", until(lambda: [m["t"] for m in got].count("ready") == 2)
              and any(m["t"] == "down" for m in got), got)
        link.close()
        check("link：重開時不把遊戲叫到最前面（使用者可能在用別的 App）", open(os.path.join(tmp, "die.flags")).read() == "LN")
        got = []
        link = ipad.Link(lambda m, port, pw: got.append(m), log, fake_link(tmp, "error"))
        check("link：error 之後不重開", until(lambda: not link.thread.is_alive())
              and [m["t"] for m in got] == ["step", "error", "down"], got)
        link.close()
    finally:
        ipad.RESTART_WAIT = old


# ---------------------------------------------------------------- 5. phone.run 整條路
def make_data(tmp):
    for d in ("decks", "templates_boss", "templates_phone"):
        shutil.copytree(os.path.join(HERE, d), os.path.join(tmp, d))
    os.makedirs(os.path.join(tmp, "templates"))
    for f in glob.glob(os.path.join(HERE, "templates", "*.npy")):
        shutil.copy2(f, os.path.join(tmp, "templates"))


def listing(d):
    return {os.path.join(r, f) for r, _, fs in os.walk(d) for f in fs}


def test_run(tmp):
    make_data(tmp)
    finder = phone.Finder(os.path.join(HERE, "templates_phone", "anchor.npz"))
    battle = np.zeros((960, 540, 3), np.uint8)     # 合成的對戰畫面：背景範本 + SP 圖示的顏色
    battle[690:] = finder.gray.astype(np.uint8)[:, :, None]
    battle[795:812, 75:100] = (133, 201, 204)
    screen = np.zeros((960, 668, 3), np.uint8)
    screen[:, 64:604] = battle
    big = np.asarray(__import__("PIL.Image").Image.fromarray(screen).resize((820, 1180), 2))
    enc = Encoder(832, 1184)
    fake = Fake(enc, (820, 1180), password="secret")
    fake.initial = [message(*enc.packet(padded(big, 832, 1184)))]
    old = ipad.free_port, ipad.secrets.token_urlsafe
    ipad.free_port, ipad.secrets.token_urlsafe = lambda: fake.port, lambda n: "secret"
    before = listing(os.path.join(HERE, "logs"))
    lines = []
    bridge = ipad.Bridge(tmp, fake_link(tmp, "run"), echo=lines.append)
    try:
        check("Bridge 連上", until(lambda: bridge.connected and bridge.front), bridge.step)
        out = sys.stdout
        bridge.start()
        res = ipad.run_script(bridge, "巨扭", True, tmp)
        text = "\n".join(lines)
        check("phone.run --dry：正常結束", res in ("跑完了", "結束（代碼 0）"), f"{res}\n{text}")
        check("phone.run：有認到對戰畫面、沒有 Traceback、沒點擊",
              "對戰畫面位置" in text and "Traceback" not in text and touched(fake) == [], text)
        check("一連上就先開好觸控服務：只送「放開」", [t[1:] for t in fake.touches] == [("release", 0, 0)], fake.touches)
        check("stdout 有還原", sys.stdout is out)

        lines.clear()
        bridge.start()
        threading.Timer(1.0, lambda: setattr(bridge, "why", "按了停止")).start()
        res = ipad.run_script(bridge, "巨扭", False, tmp)
        check("第二次跑、畫面沒動也拿得到圖、按停止會停", res == "已停止：按了停止", f"{res}\n" + "\n".join(lines))
        check("紀錄寫進 logs/ipad_*.log", "已停止" in open(bridge.log_file, encoding="utf-8").read())

        lines.clear()
        bridge.why = ""
        code = ipad.check_link(bridge, 1, tmp)
        text = "\n".join(lines)
        check("--check：存圖、印統計、找得到對戰畫面、不點",
              code == 0 and os.path.exists(os.path.join(tmp, "logs", "ipad_check", "000.png"))
              and all(w in text for w in ("影像 832x1184", "張／秒", "colorspace", "Finder：左")) and touched(fake) == [], text)
    finally:
        bridge.close()
        fake.close()
        ipad.free_port, ipad.secrets.token_urlsafe = old
    check("關掉後連線程式收掉", os.path.exists(os.path.join(tmp, "run.closed")))
    check("專案的 logs/ 沒有新檔", listing(os.path.join(HERE, "logs")) == before)


# ---------------------------------------------------------------- 6. 自動進房（畫面都是照座標和顏色畫的假圖）
def disc(img, x, y, r, color):
    yy, xx = np.ogrid[:img.shape[0], :img.shape[1]]
    img[(xx - x) ** 2 + (yy - y) ** 2 <= r * r] = color


def patch_at(img, x, y, color, r=8):
    img[y - r:y + r + 1, x - r:x + r + 1] = color


ORANGE = (247, 178, 12)
DRAWN = {   # 狀態 → (X 圈中心, [(點, 顏色)])
    "modes": ((527, 103), [((375, 358), (255, 172, 0))]),
    "pvp": ((475, 63), []),
    "coop": ((475, 147), []),
    "host": ((475, 174), []),
    "wait": ((475, 261), [((195, 593), (231, 234, 240)), ((115, 448), (231, 235, 240))]),
    "join": ((475, 272), [((195, 593), ORANGE), ((115, 448), (198, 207, 221))]),
    "friend": ((475, 293), [((85, 575), ORANGE), ((300, 575), ORANGE)]),
    "result": (None, [((205, 866), (247, 175, 18))]),
}


def draw(state):
    """540x960 的假畫面。"""
    img = np.full((960, 540, 3), (30, 25, 60), np.uint8)
    if state in DRAWN:
        x, patches = DRAWN[state]
        if x:
            disc(img, *x, 8, room.X_RING)
        for p, color in patches:
            patch_at(img, *p, color)
    elif state == "lobby":
        img[740:790, 40:250] = (235, 145, 51)
        img[740:790, 300:500] = (91, 147, 198)
    elif state == "battle":
        img[795:812, 75:100] = (133, 201, 204)
    elif state == "black":
        img[:] = 0
    elif state == "gray":
        img[:] = 128
    return img


KEY_X = [25 + 51.3 * i for i in range(12)]
KEY_Y, OK_AT = 745, (570, 655)


def draw_keyboard(img, keys=12, ok=True):
    """照 iPad mini 6 量到的數字畫在 630x960 上：兩排各 12 鍵（第二排是符號）、字和 ⌫ 圖示會切開白鍵。"""
    img = img.copy()
    img[700:] = (200, 203, 212)
    for top in (726, 770):
        for x in KEY_X[:keys]:
            img[top:top + 37, round(x) - 20:round(x) + 21] = 255
    for x in KEY_X[:min(keys, 11)]:
        img[739:753, round(x) - 3:round(x) + 4] = 40
    if keys == 12:
        img[738:754, round(KEY_X[11]) - 4:round(KEY_X[11]) + 21] = 120
    if ok:
        disc(img, *OK_AT, 10, (0, 100, 220))
    return img


def full_screen(state):
    img = np.full((960, 630, 3), (30, 25, 60), np.uint8)
    img[:, 45:585] = draw(state)
    return img


def test_screen():
    want = list(DRAWN) + ["lobby", "battle"]
    got = [room.screen(draw(s)) for s in want]
    check("screen：每種畫面都認對、不會互相認錯", got == want, list(zip(want, got)))
    got = [room.screen(draw(s)) for s in ("black", "gray", "nothing")]
    check("screen：全黑、全灰、什麼都沒有是 ?", got == ["?"] * 3, got)


def test_keyboard():
    base = full_screen("join")
    for width in (630, 668):
        k = width / 630
        wide = lambda a: np.asarray(__import__("PIL.Image").Image.fromarray(a).resize((width, 960), 0))
        got = room.keyboard(wide(draw_keyboard(base)))
        good = got is not None
        if good:
            keys, back, ok = got
            good = (all(abs(keys[d][0] - KEY_X[i] * k) < 2 and abs(keys[d][1] - KEY_Y) <= 3
                        for i, d in enumerate("1234567890"))
                    and abs(back[0] - KEY_X[11] * k) < 3 and abs(ok[0] - OK_AT[0] * k) < 3 and abs(ok[1] - OK_AT[1]) < 3)
        check(f"keyboard {width}x960：鍵、⌫、打勾的位置", good, got)
        check(f"keyboard {width}x960：少一個鍵、沒有打勾、沒有鍵盤 → None",
              room.keyboard(wide(draw_keyboard(base, keys=11))) is None
              and room.keyboard(wide(draw_keyboard(base, ok=False))) is None and room.keyboard(wide(base)) is None)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def sleep(self, s):
        self.now += s


class Pad:
    """假的 iPad：點對位置才換畫面，畫面沒變就不給新影像。"""
    game = phone.GAME

    def __init__(self, state, room_number="0900", old="1234"):
        self.state, self.number, self.text = state, room_number, old
        self.kb, self.front, self.why, self.sent = False, True, "", None
        self.taps, self.stuck, self.no_kb, self.after_confirm = [], False, False, "wait"
        self.on_tap = None

    def stopped(self):
        return self.why

    def foreground(self):
        return self.game if self.front else ""

    def size(self):
        return (630, 960, 630, 960)

    def frame(self, timeout_ms):
        img = full_screen(self.state)
        if self.kb:
            img = draw_keyboard(img)
        data = np.dstack([img, np.full((960, 630), 255, np.uint8)]).tobytes()
        if data == self.sent:
            return None
        self.sent = data
        return data

    def tap(self, x, y):
        self.taps.append((round(x), round(y)))
        if self.on_tap:
            self.on_tap()
        if self.stuck:
            return True

        def at(px, py, full=False):
            return abs(x - px - (0 if full else 45)) < 20 and abs(y - py) < 20
        if self.kb:
            if at(*OK_AT, full=True):
                self.kb = False
            elif at(KEY_X[11], KEY_Y, full=True):
                self.text = self.text[:-1]
            else:
                for i, d in enumerate("1234567890"):
                    if at(KEY_X[i], KEY_Y, full=True):
                        self.text += d
            return True
        nexts = {"lobby": ((395, 765), "modes"), "modes": ((425, 358), "coop"), "coop": ((160, 805), "friend"),
                 "friend": ((380, 560), "join"), "pvp": ((475, 63), "lobby"), "result": ((270, 866), "lobby"), "wait": ((475, 261), "join")}
        if self.state in nexts and at(*nexts[self.state][0]):
            self.state = nexts[self.state][1]
        elif self.state == "join" and at(270, 448):
            self.kb = not self.no_kb
        elif self.state == "join" and at(270, 593) and self.text == self.number:
            self.state = self.after_confirm
        return True


def test_join():
    clock, said = Clock(), []
    real, room.time = room.time, clock

    def run(pad, number="0900"):
        said.clear()
        t = clock.now
        return room.join(pad, number, said.append), clock.now - t
    full = lambda x, y: (x + 45, y)
    key = lambda i: (round(KEY_X[i]), KEY_Y - 2)
    close = lambda a, b: len(a) == len(b) and all(abs(p[0] - q[0]) <= 2 and abs(p[1] - q[1]) <= 3 for p, q in zip(a, b))
    try:
        pad = Pad("lobby")
        res, _ = run(pad)
        want = ([full(395, 765), full(425, 358), full(160, 805), full(380, 560), full(270, 448)]
                + [key(11)] * 8 + [key(9), key(8), key(9), key(9), OK_AT, full(270, 593)])
        check("join：從大廳一路進房", res == "" and pad.state == "wait", (res, pad.state))
        check("join：點的順序和座標", close(pad.taps, want), pad.taps)
        check("join：舊房號刪掉、打出來的字正確", pad.text == "0900", pad.text)
        check("join：只講開始和成功兩句", said == ["正在進房 0900", "進房了，等房主開始"], said)

        pad = Pad("join", room_number="5555")
        res, took = run(pad)
        check("join：房號錯有講清楚", res.startswith("進不去 0900") and pad.state == "join" and took < 30, (res, took))
        pad = Pad("join")
        pad.after_confirm = "battle"
        check("join：確認後房主馬上開打也算進房", run(pad)[0] == "" and pad.state == "battle")
        pad = Pad("join")
        pad.no_kb = True
        res, _ = run(pad)
        check("join：鍵盤沒跳出來", "鍵盤沒有跳出來" in res and len(pad.taps) == 1, (res, pad.taps))

        for state, word in (("battle", "正在對戰"), ("host", "自己開著房間")):
            pad = Pad(state)
            res, _ = run(pad)
            check(f"join：{state} 不點、直接講", word in res and not pad.taps, (res, pad.taps))
        pad = Pad("wait")
        res, _ = run(pad)
        check("join：在別間房裡先退出、再進新的", res == "" and pad.state == "wait" and pad.text == "0900"
              and pad.taps[:2] == [full(475, 261), full(270, 448)], (res, pad.taps[:3]))

        pad = Pad("lobby")
        pad.front = False
        res, took = run(pad)
        check("join：不在最前面不點、15 秒後放棄", res == "遊戲不在最前面" and not pad.taps and 15 <= took < 17, (res, took))

        pad = Pad("lobby")
        pad.on_tap = lambda: setattr(pad, "why", "按了停止")
        res, _ = run(pad)
        check("join：按停止會停", res == "按了停止" and len(pad.taps) == 1, (res, pad.taps))
        pad = Pad("join")
        pad.on_tap = lambda: len(pad.taps) == 4 and setattr(pad, "why", "按了停止")
        res, _ = run(pad)
        check("join：打字打到一半按停止", res == "按了停止" and len(pad.taps) == 4, (res, pad.taps))

        pad = Pad("lobby")
        pad.stuck = True
        res, took = run(pad)
        check("join：點不動會回報、隔 2.5 秒才重點、最多 4 次", res == "卡在大廳，點不動" and len(pad.taps) == 4 and took >= 10,
              (res, took, len(pad.taps)))
        for state in ("result", "pvp"):
            pad = Pad(state)
            res, _ = run(pad)
            first = full(270, 866) if state == "result" else full(475, 63)
            check(f"join：{state} 先回大廳再進房", res == "" and pad.taps[0] == first and pad.taps[1] == full(395, 765),
                  (res, pad.taps[:3]))
        pad = Pad("nothing")
        res, took = run(pad)
        check("join：認不出的畫面不點、20 秒後放棄", "認不出" in res and not pad.taps and 20 <= took < 23, (res, took))
    finally:
        room.time = real


def test_join_and_run():
    did, logs = [], []

    class B:
        why, joining, fatal = "", False, ""

        def start(self):
            did.append("start")
            self.why = ""

        def log(self, text):
            logs.append(text)

    answer = [""]

    def fake_join(bridge, number, say, limit=90):
        did.append(("join", number, bridge.joining))
        return answer[0]
    old = room.join, ipad.run_script, ipad.STOP_WAIT
    room.join, ipad.run_script = fake_join, lambda b, deck, dry, d: did.append(("run", deck, b.joining))
    try:
        b = B()
        ipad.join_and_run(b, "0900", "甲", False)
        check("join_and_run：進房成功才跑腳本", did == ["start", ("join", "0900", True), ("run", "甲", False)], did)
        did.clear()
        answer[0] = "房號不對"
        ipad.join_and_run(b, "0900", "甲", False)
        check("join_and_run：失敗不跑、有寫原因", did == ["start", ("join", "0900", True)] and logs == ["沒有進房：房號不對"]
              and not b.joining, (did, logs))
        answer[0] = ""

        def old_script():
            until(lambda: b.why)
            did.append("舊的停了：" + b.why)
        did.clear()
        t = threading.Thread(target=old_script)
        t.start()
        ipad.join_and_run(b, "1", "甲", False, before=t)
        check("join_and_run：舊的先停才進房", did[:3] == ["舊的停了：換房間", "start", ("join", "1", True)], did)

        did.clear()
        b.why, answer[0] = "", room.IN_BATTLE
        t = threading.Thread(target=old_script)
        t.start()
        ipad.join_and_run(b, "1", "甲", False, before=t)
        check("join_and_run：對戰中誤按，接著打原本那場", did[-1] == ("run", "甲", False), did)
        did.clear()
        ipad.join_and_run(b, "1", "甲", False)
        check("join_and_run：本來沒在跑，對戰中就不進也不跑", did == ["start", ("join", "1", True)], did)
        answer[0] = ""

        did.clear()
        b.why = ""

        def pressed_stop():
            until(lambda: b.why)
            b.why = "按了停止"
        t = threading.Thread(target=pressed_stop)
        t.start()
        ipad.join_and_run(b, "1", "甲", False, before=t)
        check("join_and_run：等舊的停時按停止就不進房", did == [] and not b.joining, did)

        ipad.STOP_WAIT = 0.1
        hold = threading.Event()
        t = threading.Thread(target=hold.wait)
        t.start()
        logs.clear()
        ipad.join_and_run(b, "1", "甲", False, before=t)
        hold.set()
        t.join()
        check("join_and_run：舊的停不下來就不做", did == [] and logs == ["上一支腳本停不下來"] and not b.joining, (did, logs))
    finally:
        room.join, ipad.run_script, ipad.STOP_WAIT = old

    c = ipad.can_join
    check("按鈕：連好、有房號、沒在進房才能按", c(True, "1", False, True) and not any(
        (c(False, "1", False, True), c(True, "", False, True), c(True, "1", True, True), c(True, "1", False, False))))
    check("房號：只收 1～8 個數字", [ipad.valid_room(s) for s in ("0900", "12345678", "123456789", "9a", "９", "")]
          == [True, True, False, False, False, False])


def test_hotspot():
    english = ("\nInterface: 192.168.137.1 --- 0x12\n  Internet Address      Physical Address      Type\n"
               "  192.168.137.23        aa-bb-cc-dd-ee-01     dynamic\n  192.168.137.1         aa-bb-cc-dd-ee-02     static\n"
               "  192.168.137.40        00-00-00-00-00-00     invalid\n  192.168.137.255       ff-ff-ff-ff-ff-ff     static\n"
               "\nInterface: 10.0.0.5 --- 0x3\n  10.0.0.1              aa-bb-cc-dd-ee-03     dynamic\n")
    chinese = ("\n介面: 192.168.137.1 --- 0x12\n  網際網路網址          實體位址               類型\n"
               "  192.168.137.7         AA-BB-CC-DD-EE-04     動態\n  192.168.137.200       aa-bb-cc-dd-ee-05     動態\n"
               "  224.0.0.22            01-00-5e-00-00-16     靜態\n")
    seen = []
    real = subprocess.run
    try:
        for name, text, want in (("英文", english, ["192.168.137.23"]), ("中文", chinese, ["192.168.137.7", "192.168.137.200"])):
            subprocess.run = lambda args, **k: seen.append((args, k)) or subprocess.CompletedProcess(args, 0, text, "")
            got = ipad_link.hotspot_hosts()
            check(f"hotspot_hosts：{name} arp -a", got == want, got)
        check("hotspot_hosts：arp 有時間上限、解不開的字不丟例外",
              seen[0][0] == ["arp", "-a"] and seen[0][1]["timeout"] == 5 and seen[0][1]["errors"] == "replace", seen[0])

        def broken(*a, **k):
            raise subprocess.TimeoutExpired("arp", 5)
        subprocess.run, ipad_link.log.disabled = broken, True
        check("hotspot_hosts：arp 跑不起來回空的", ipad_link.hotspot_hosts() == [])
    finally:
        subprocess.run, ipad_link.log.disabled = real, False


def main():
    if os.name == "nt":         # 電腦上另有實驗在跑
        import ctypes
        k = ctypes.windll.kernel32
        k.GetCurrentProcess.restype = ctypes.c_void_p
        k.SetPriorityClass(ctypes.c_void_p(k.GetCurrentProcess()), 0x40)
    t0 = time.time()
    check("ipad.py 擋掉 psutil：主程式不會去調雷電", NO_PSUTIL)
    tmp = tempfile.mkdtemp(prefix="rdipad_")
    try:
        test_geometry()
        test_decode()
        test_rotation()
        test_messages()
        test_password()
        test_touch()
        test_bridge(tmp)
        test_front()
        test_link_serve()
        test_launch()
        test_download()
        test_battery()
        test_wifi(tmp)
        test_hotspot()
        test_screen()
        test_keyboard()
        test_join()
        test_join_and_run()
        test_session()
        test_link(tmp)
        test_run(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"耗時 {time.time() - t0:.1f} 秒，通過 {N_OK} 項，失敗 {len(FAILS)} 項")
    if FAILS:
        print("失敗項目：" + "、".join(FAILS))
        sys.exit(1)
    print("全部通過")


if __name__ == "__main__":
    main()
