"""ADB 操作與畫面座標（雷電模擬器 540x960）。"""
import io
import os
import socket
import struct
import subprocess
import sys
import time

import numpy as np
from PIL import Image


def app_dir():
    """可寫入的工作目錄：打包成 exe 時是 exe 所在資料夾，開發時是專案目錄。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def res_dir(sub=""):
    """唯讀資源目錄（templates / templates_boss / decks）：優先用 exe 旁同名資料夾，否則用打包內建。"""
    base = app_dir()
    if sub:
        ext = os.path.join(base, sub)
        if os.path.isdir(ext):
            return ext
    root = getattr(sys, "_MEIPASS", base)
    return os.path.join(root, sub) if sub else root

ADB = r"C:\LDPlayer\LDPlayer9\adb.exe"
# 背景跑時（pythonw / 啟動器）每次開 adb 不要閃黑色視窗
NOWIN = subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
LD_INDEX = int(os.environ.get("RDBOT_LD_INDEX", "0"))   # 雷電模擬器編號（0=本 5555、1=非本 5557）
DEVICE = os.environ.get("RDBOT_DEVICE", f"127.0.0.1:{5555 + LD_INDEX * 2}")
_CLAIM = None


def claim(keep=True):
    """一台模擬器同時只讓一支腳本操作，第二支說明原因後結束（代碼 3）；程式結束時系統自動放掉。
    2026-12-23 開了兩個啟動器，兩支腳本都在點第一台。keep=False：只檢查，不占著（trial.py 會再開子程式去占）。"""
    global _CLAIM
    if _CLAIM or os.name != "nt" or "--dry" in sys.argv:
        return
    import ctypes
    from ctypes import wintypes as W
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateMutexW.restype, k.CreateMutexW.argtypes = W.HANDLE, (W.LPVOID, W.BOOL, W.LPCWSTR)
    k.CloseHandle.argtypes = (W.HANDLE,)
    h = k.CreateMutexW(None, False, f"RDBOT_LD_{LD_INDEX}")
    taken = ctypes.get_last_error() == 183              # ERROR_ALREADY_EXISTS
    if h and (taken or not keep):
        k.CloseHandle(h)
        h = None
    if taken:
        print(f"第 {LD_INDEX + 1} 台模擬器已經有另一支腳本在操作，先停掉那支再開", flush=True)
        raise SystemExit(3)
    _CLAIM = h

# 棋盤 5 欄 x 3 列，格子中心座標
COLS_X = [146, 209, 271, 334, 396]
ROWS_Y = [561, 621, 682]
ROWS_Y_PRACTICE = [561, 621, 682]   # 練習模式：上方是骰子調色盤，盤面偏下
ROWS_Y_COOP = [513, 573, 633]       # 合作模式：上方是隊友盤面，自己的盤面往上 48px（2026-12-19 實測 4 組合作資料全列 dy=-1 對齊模板）
CELL = 52  # 擷取格子影像的邊長
_layout = {"mode": "practice", "vote": None, "n": 0}


def set_layout(img):
    """依畫面切換盤面座標（就地改 ROWS_Y，其他模組照用 c.ROWS_Y）。
    連續 3 張都判成同一模式才切換，避免王技能特效閃一下就跳。回傳目前模式。"""
    import restart_practice
    mode = "practice" if restart_practice.screen_state(img) == "practice" else "coop"
    if mode == _layout["mode"]:
        _layout["n"] = 0
    elif mode == _layout["vote"]:
        _layout["n"] += 1
    else:
        _layout["vote"], _layout["n"] = mode, 1
    if _layout["n"] >= 3:
        _layout["mode"], _layout["n"] = mode, 0
        ROWS_Y[:] = ROWS_Y_PRACTICE if mode == "practice" else ROWS_Y_COOP
    return _layout["mode"]


def force_layout(mode):
    _layout["mode"], _layout["n"] = mode, 0
    ROWS_Y[:] = ROWS_Y_PRACTICE if mode == "practice" else ROWS_Y_COOP

SUMMON = (270, 785)          # 召喚鈕
DECOMPOSE = (270, 818)       # 召喚鈕下方：把骰子拖到這裡會分解（有冷卻）
SP_BOX = (95, 768, 190, 795)  # 左下 SP 數字區
UPGRADE_X = [86, 178, 270, 362, 455]  # 底部 5 顆骰子升級鈕
UPGRADE_Y = 887

# 練習模式專用
PALETTE_X = [145, 207, 269, 332, 395]
PALETTE_Y = 318
PIP_MINUS = (55, 315)
PIP_PLUS = (485, 315)
TRASH = (446, 193)


def cells():
    """回傳 15 格 (index, x, y)，index = row*5 + col。"""
    return [(r * 5 + c, x, y) for r, y in enumerate(ROWS_Y) for c, x in enumerate(COLS_X)]


def _pick_live_device():
    """從 adb devices 找出對應 LD_INDEX 且狀態為 device（非 offline）的連線名稱：
    雷電 9 開機後常自動以 emulator-5554/5556 上線而讓 127.0.0.1:5555/5557 卡在 offline，兩者皆接受並優先選活著的。"""
    tcp = f"127.0.0.1:{5555 + LD_INDEX * 2}"
    emu = f"emulator-{5554 + LD_INDEX * 2}"
    try:
        out = subprocess.run([ADB, "devices"], capture_output=True, text=True, timeout=8, creationflags=NOWIN).stdout
    except Exception:
        return None
    live = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            live[parts[0]] = True
    if tcp in live:
        return tcp
    if emu in live:
        return emu
    return None


def reconnect():
    """重連 ADB：若對應模擬器已以 tcp 或 emulator-XXXX 在線就直接切過去；否則 disconnect + connect 清除 offline 殭屍連線。"""
    global DEVICE
    live = _pick_live_device()
    if live:
        DEVICE = live
        return
    tcp = f"127.0.0.1:{5555 + LD_INDEX * 2}"
    try:
        subprocess.run([ADB, "disconnect", tcp], capture_output=True, timeout=6, creationflags=NOWIN)
        time.sleep(0.3)
    except Exception:
        pass
    try:
        subprocess.run([ADB, "connect", tcp], capture_output=True, timeout=10, creationflags=NOWIN)
    except Exception:     # adb.exe 開不起來也別讓 bot 當掉，下一輪再試
        pass
    live = _pick_live_device()
    if live:
        DEVICE = live


def adb(*args, binary=False, tries=4):
    """ADB 指令；斷線（長時間跑偶爾會掉）就重新 connect 再試。"""
    for k in range(tries):
        try:
            out = subprocess.run([ADB, "-s", DEVICE, *args], capture_output=True, check=True,
                                 timeout=20, creationflags=NOWIN)
            if binary and not out.stdout:
                raise subprocess.CalledProcessError(0, "adb", b"")
            return out.stdout if binary else out.stdout.decode(errors="replace")
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired):
            if k == tries - 1:
                raise
            time.sleep(1 + k)
            try:
                reconnect()
            except subprocess.TimeoutExpired:
                pass


_BUF = None   # ADB screencap 專用緩衝區：延遲配置（視窗擷取不佔這 2.1 MB）


def _recv_exact(sock, n):
    out = bytearray()
    while len(out) < n:
        chunk = sock.recv(n - len(out))
        if not chunk:
            break
        out += chunk
    return bytes(out)


def _adb_send(sock, msg):
    b = msg.encode()
    sock.sendall(b"%04x" % len(b) + b)
    st = _recv_exact(sock, 4)
    if st != b"OKAY":
        raise OSError(f"adb server 回 {st!r}：{msg}")


def _service_into(service, buf, timeout=15):
    """跟 _service 一樣，但讀進事先配好的 buf，回傳讀到幾個位元組。"""
    mv = memoryview(buf)
    with socket.create_connection(("127.0.0.1", 5037), timeout=timeout) as sock:
        _adb_send(sock, f"host:transport:{DEVICE}")
        _adb_send(sock, service)
        n = 0
        while True:
            if n >= len(buf):
                raise ValueError("截圖比預期大")
            k = sock.recv_into(mv[n:])
            if not k:
                return n
            n += k


def _service(service, timeout=15):
    """直接跟 ADB server（127.0.0.1:5037）講話跑一個服務，不開 adb.exe。
    長時間跑每張截圖都開一個 adb.exe，Windows 最後會拒絕再開（0xC0000142），所以改走 socket。"""
    with socket.create_connection(("127.0.0.1", 5037), timeout=timeout) as sock:
        _adb_send(sock, f"host:transport:{DEVICE}")
        _adb_send(sock, service)
        buf = bytearray()
        while True:
            chunk = sock.recv(1 << 20)
            if not chunk:
                return bytes(buf)
            buf += chunk


def screencap_raw():
    """原始截圖（16 位元組表頭 + RGBA），走 socket。"""
    global _BUF
    if _BUF is None:
        _BUF = bytearray(540 * 960 * 4 + 4096)
    for k in range(3):
        try:
            n = _service_into("exec:screencap", _BUF)
            if n < 16:
                raise ValueError(f"截圖表頭不完整（{n} 位元組）")
            w, h, _ = struct.unpack("<III", bytes(_BUF[:12]))
            need = w * h * 4
            if w < 100 or h < 100 or w > 4096 or h > 4096 or n < need + 12:
                raise ValueError(f"截圖尺寸異常（{w}x{h}，收到 {n} 位元組）")
            data = np.frombuffer(_BUF, dtype=np.uint8, count=need, offset=n - need)
            px = data.reshape(h, w, 4)[:, :, :3]
            return px.copy()
        except (OSError, ValueError, struct.error):
            time.sleep(1 + k)
            reconnect()
    raise OSError("截圖一直失敗，ADB 連不上")


LDCONSOLE = r"C:\LDPlayer\LDPlayer9\ldconsole.exe"
SCALE_METHOD = Image.BILINEAR   # 視窗縮小時放大回 540x960 的方法（vision.py 模板退化版也用同一個）
CAPTURE = "window"        # "window" = 直接擷取雷電視窗（不經過 Android）；"adb" = 舊的 Android screencap


class _WinCap:
    """直接從 Windows 擷取雷電的畫面子視窗（RenderWindow，540x960）。
    2026-12-16 實測：Android `screencap` 每呼叫一次，雷電主機端就漏約 2.3 MB 記憶體（不管 raw／png），
    跑幾小時就吃到 20 GB 以上，只有重開雷電才會放掉。擷取視窗不經過 Android，不會漏，
    而且只要約 14 ms（adb 要 110–220 ms），像素跟 adb 截圖完全一樣。
    視窗不能最小化（擷取到全黑就退回 adb）。"""

    def __init__(self):
        import ctypes
        from ctypes import wintypes as W
        self.ct, self.W = ctypes, W
        self.u, self.g = ctypes.windll.user32, ctypes.windll.gdi32
        # 雷電 9 的 RenderWindow 是 Per-Monitor DPI Aware；若本行程未宣告 DPI 感知，
        # Windows 125%+ 縮放時 GetClientRect 會回傳縮小後的邏輯尺寸，PrintWindow 卻畫出物理尺寸，
        # 導致畫面右下角（含底部 SP／升級列）被截斷、in_battle 永遠判 False。
        try:
            self.u.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))   # PER_MONITOR_AWARE_V2
        except (AttributeError, OSError):
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
            except (AttributeError, OSError):
                pass
        self.hwnd = None
        self.retry_at = 0.0
        self.resize_at = 0.0
        self.resize_left = 3

        class BIH(ctypes.Structure):
            _fields_ = [("biSize", W.DWORD), ("biWidth", W.LONG), ("biHeight", W.LONG), ("biPlanes", W.WORD),
                        ("biBitCount", W.WORD), ("biCompression", W.DWORD), ("biSizeImage", W.DWORD),
                        ("biXPelsPerMeter", W.LONG), ("biYPelsPerMeter", W.LONG), ("biClrUsed", W.DWORD),
                        ("biClrImportant", W.DWORD)]
        self.BIH = BIH
        self.buf = None
        self._gdi = None   # (hwnd, w, h, mdc, bmp, old, bi)：同視窗同尺寸重用 GDI 物件

    def close(self):
        if self._gdi is not None:
            _, _, _, mdc, bmp, old, _ = self._gdi
            self._gdi = None
            try:
                self.g.SelectObject(mdc, old)
                self.g.DeleteObject(bmp)
                self.g.DeleteDC(mdc)
            except Exception:
                pass

    def __del__(self):
        self.close()

    def _find(self):
        """用 ldconsole list2 找 0 號模擬器的畫面視窗（第 4 欄 = bind hwnd）。"""
        out = subprocess.run([LDCONSOLE, "list2"], capture_output=True, timeout=10,
                             creationflags=NOWIN).stdout.decode("utf-8", "replace")
        for line in out.splitlines():
            f = line.split(",")
            if len(f) > 3 and f[0].strip() == str(LD_INDEX) and f[3].strip().isdigit() and int(f[3]):
                return int(f[3])
        return None

    def grab(self):
        ct, W, u, g = self.ct, self.W, self.u, self.g
        if self.hwnd is None or not u.IsWindow(self.hwnd):
            if time.time() < self.retry_at:
                raise OSError("找不到雷電視窗")
            self.hwnd = self._find()
            if not self.hwnd:
                self.retry_at = time.time() + 10
                raise OSError("找不到雷電視窗")
            self.resize_left, self.resize_at = 3, 0.0   # 新視窗（雷電重開過）：調整大小的次數重算
        main = u.GetAncestor(self.hwnd, 2)          # GA_ROOT：雷電主視窗
        if main and u.IsIconic(main):
            # 最小化時擷取不到畫面（會退回 adb、又開始漏記憶體）→ 還原但不搶焦點
            u.ShowWindow(main, 4)                     # SW_SHOWNOACTIVATE
            STATS["restored"] += 1
            time.sleep(0.3)
        r = W.RECT()
        u.GetClientRect(self.hwnd, ct.byref(r))
        w, h = r.right, r.bottom
        if (w, h) != (540, 960) and main and not u.IsZoomed(main) and time.time() >= self.resize_at and self.resize_left > 0:
            # 視窗被縮放時嘗試把雷電主視窗調回畫面剛好 540x960（不移動位置、不搶焦點）；
            # 若使用者把視窗拉寬／半螢幕貼齊（左右留黑邊 dw > 120）則不強拉，直接依 9:16 縮放擷取
            self.resize_at = time.time() + 10
            self.resize_left -= 1     # 最多試 3 次：調不回來（例如螢幕太小、雷電自己限制）就別一直跟使用者搶
            mr = W.RECT()
            u.GetWindowRect(main, ct.byref(mr))
            dw, dh = (mr.right - mr.left) - w, (mr.bottom - mr.top) - h
            if dw <= 120:
                u.SetWindowPos(main, 0, 0, 0, 540 + dw, 960 + dh, 0x0002 | 0x0004 | 0x0010)  # NOMOVE|NOZORDER|NOACTIVATE
                STATS["resized"] += 1
                time.sleep(0.4)
                u.GetClientRect(self.hwnd, ct.byref(r))
                w, h = r.right, r.bottom
        scaled = (w, h) != (540, 960)
        if scaled and not (w > 0 and h > 0 and abs(w / h - 540 / 960) < 0.02 * (540 / 960)):
            raise OSError(f"雷電視窗大小 {w}x{h}，不是 540x960")
        # 比例對但太小（例如螢幕 125% 縮放，視窗最大只到 439x781）：擷取原生大小再放大成 540x960
        if self.buf is None or len(self.buf) != w * h * 4:
            self.buf = (ct.c_ubyte * (w * h * 4))()
        if self._gdi is None or self._gdi[:3] != (self.hwnd, w, h):
            self.close()
            hdc = u.GetDC(self.hwnd)
            if not hdc:
                raise OSError("無法取得雷電視窗 DC")
            try:
                mdc = g.CreateCompatibleDC(hdc)
                bmp = g.CreateCompatibleBitmap(hdc, w, h) if mdc else 0
                if not mdc or not bmp:
                    if bmp:
                        g.DeleteObject(bmp)
                    if mdc:
                        g.DeleteDC(mdc)
                    raise OSError("建立視窗擷取點陣圖失敗")
                old = g.SelectObject(mdc, bmp)
            finally:
                u.ReleaseDC(self.hwnd, hdc)
            bi = self.BIH()
            bi.biSize, bi.biWidth, bi.biHeight, bi.biPlanes, bi.biBitCount = ct.sizeof(self.BIH), w, -h, 1, 32
            self._gdi = (self.hwnd, w, h, mdc, bmp, old, bi)
        _, _, _, mdc, bmp, _, bi = self._gdi
        if not u.PrintWindow(self.hwnd, mdc, 2):  # PW_RENDERFULLCONTENT：被別的視窗蓋住也抓得到
            raise OSError("雷電視窗 PrintWindow 擷取失敗")
        if not g.GetDIBits(mdc, bmp, 0, h, self.buf, ct.byref(bi), 0):
            self.close()
            raise OSError("雷電視窗 GetDIBits 擷取失敗")
        raw = np.frombuffer(self.buf, np.uint8).reshape(h, w, 4)
        if raw[::16, ::16, :3].max() < 8:
            raise OSError("雷電視窗擷取到全黑（最小化？）")
        if scaled:
            im = Image.frombuffer("RGB", (w, h), self.buf, "raw", "BGRX", 0, 1)
            img = np.asarray(im.resize((540, 960), SCALE_METHOD))
            STATS["scaled"] += 1
            return img
        img = np.empty((h, w, 3), np.uint8)   # BGRA → RGB：一次搬一個顏色，比 raw[:, :, 2::-1].copy() 快一倍
        for k in range(3):
            img[:, :, k] = raw[:, :, 2 - k]
        return img


_WIN = None


def screencap_window():
    global _WIN
    if _WIN is None:
        _WIN = _WinCap()
    return _WIN.grab()


def reset_capture():
    """雷電重開後：丟掉舊視窗 hwnd 快取（下次擷取重找視窗並重新調大小）、關掉舊的 monkey 連線。"""
    global _WIN
    if _WIN is not None:
        _WIN.close()
    _WIN = None
    _MONKEY.close()
    _MONKEY.dead_until = 0.0
    try:
        reconnect()
    except Exception:
        pass


STATS = {"window": 0, "adb": 0, "restored": 0, "resized": 0, "scaled": 0, "win_err": ""}


def screencap():
    if CAPTURE == "window":
        try:
            img = screencap_window()
            STATS["window"] += 1
            return img
        except (OSError, ValueError, subprocess.SubprocessError) as e:
            STATS["win_err"] = str(e)   # 退回 adb（會漏記憶體，但至少能跑）
    STATS["adb"] += 1
    try:
        return screencap_raw()
    except OSError:
        pass
    for k in range(3):
        png = adb("exec-out", "screencap", "-p", binary=True)
        try:
            return np.asarray(Image.open(io.BytesIO(png)).convert("RGB"))
        except Exception:      # 斷線時會拿到壞掉的 PNG
            if k == 2:
                raise
            time.sleep(1)
            reconnect()


def shell(cmd):
    """跑一個 shell 指令並等它做完（走 socket，不開 adb.exe）；失敗就退回 adb.exe。"""
    for k in range(3):
        try:
            _service("shell:" + cmd)
            return
        except OSError:
            time.sleep(0.5 + k)
            reconnect()
    adb("shell", cmd)


class _Monkey:
    """快速點擊：手機上常駐 `monkey --port`，用文字指令送觸控（每個動作 1–30 ms）。
    `input tap/swipe` 每次都要開一個 Java 程式，實測一次約 300 ms（2026-12-16）。
    monkey 的啟動腳本會忽略斷線（trap "" HUP）→ bot 結束或連線關掉後，它還留在手機上占著 port，新的開不起來
    （2026-12-22 實測：重開 bot 後第一次觸控卡 3.3 秒，或直接退回 input 30 秒）→ 每次開之前先關掉舊的。失敗就退回 input。"""
    PORT_DEV, PORT_PC = 1080, 11080
    KILL_OLD = "pkill -f 'com[.]android[.]commands[.]monkey'"      # 寫成 [.] 才不會比對到這行指令自己

    def __init__(self):
        self.hold = self.sock = self.f = None
        self.dead_until = 0.0

    def _start(self):
        self.close()
        hold = socket.create_connection(("127.0.0.1", 5037), timeout=10)
        self.hold = hold
        for m in (f"host:transport:{DEVICE}", f"shell:{self.KILL_OLD}; monkey --port {self.PORT_DEV} >/dev/null 2>&1"):
            b = m.encode()
            hold.sendall(b"%04x" % len(b) + b)
            if _recv_exact(hold, 4) != b"OKAY":
                raise OSError("monkey 開不起來")
        port_pc = self.PORT_PC + LD_INDEX
        adb("forward", f"tcp:{port_pc}", f"tcp:{self.PORT_DEV}")
        for _ in range(20):                    # 等 monkey 開好 port
            time.sleep(0.15)
            sock = f = None
            try:
                sock = socket.create_connection(("127.0.0.1", port_pc), timeout=3)
                f = sock.makefile("rw")
                self.sock, self.f = sock, f
                if self._send("wake"):
                    return
            except OSError:
                pass
            self.sock = self.f = None
            for x in (f, sock):
                try:
                    x and x.close()
                except OSError:
                    pass
        raise OSError("monkey 連不上")

    def _send(self, line):
        self.f.write(line + "\n")
        self.f.flush()
        return self.f.readline().startswith("OK")

    def close(self):
        for x in (self.f, self.sock, self.hold):
            try:
                x and x.close()
            except OSError:
                pass
        self.hold = self.sock = self.f = None

    def run(self, lines, gaps=None):
        """送一串指令；成功回 True。gaps[i] = 第 i 個指令之後要等幾秒。
        若在第一條指令（i==0）就斷線（閒置 socket 失效）才重試一次；
        若已送出 touch down（i>0）後才中斷，盡力補送 touch up 並結束，絕不重頭再拖第二次以免誤合成。"""
        if time.time() < self.dead_until:
            return False
        for attempt in range(2):
            sent = 0
            try:
                if self.f is None:
                    self._start()
                for i, ln in enumerate(lines):
                    if not self._send(ln):
                        raise OSError(ln)
                    sent = i + 1
                    if gaps and gaps[i]:
                        time.sleep(gaps[i])
                return True
            except (OSError, ValueError):
                if sent > 0 and lines and lines[-1].startswith("touch up"):
                    try:
                        if self.f is not None:
                            self._send(lines[-1])
                    except (OSError, ValueError):
                        pass
                    self.close()
                    return True   # 拖曳已起手並嘗試放開，不退回 input swipe 重複再拖一次
                self.close()
                if attempt == 0 and sent == 0:
                    try:
                        reconnect()   # 首輪未送觸控就連不上（例如 127.0.0.1:5555 offline 而 emulator-5554 在線）→ 立即切換重試
                    except Exception:
                        pass
        self.dead_until = time.time() + 30    # 一直失敗：30 秒內先用 input
        return False


_MONKEY = _Monkey()
USE_MONKEY = True


def tap(x, y):
    if not (USE_MONKEY and _MONKEY.run([f"tap {x} {y}"], [0.04])):
        shell(f"input tap {x} {y}")


def swipe(x1, y1, x2, y2, ms=250):
    if USE_MONKEY:
        n = max(2, int(ms / 16))               # 每 16 ms 移動一次，遊戲才認得是拖曳
        pts = [(round(x1 + (x2 - x1) * k / n), round(y1 + (y2 - y1) * k / n)) for k in range(1, n + 1)]
        lines = [f"touch down {x1} {y1}"] + [f"touch move {x} {y}" for x, y in pts] + [f"touch up {x2} {y2}"]
        gaps = [0.016] * (len(lines) - 1) + [0.04]   # 放開後等一下，緊接著下一次拖曳遊戲才收得到（0 秒會漏）
        if _MONKEY.run(lines, gaps):
            return
    shell(f"input swipe {x1} {y1} {x2} {y2} {ms}")


def release(x=515, y=700):
    """補送一次「手指放開」（觸控卡在按住時用）；座標在盤面右邊的空白處。monkey 連不上就改點一下那裡，一樣會放開。"""
    if not (USE_MONKEY and _MONKEY.run([f"touch up {x} {y}"], [0.04])):
        shell(f"input tap {x} {y}")


def crop_cell(img, x, y, size=CELL):
    h = size // 2
    return img[y - h:y + h, x - h:x + h]


def drag_cell(a, b, ms=250):
    """把第 a 格的骰子拖到第 b 格。"""
    ax, ay = COLS_X[a % 5], ROWS_Y[a // 5]
    bx, by = COLS_X[b % 5], ROWS_Y[b // 5]
    swipe(ax, ay, bx, by, ms)


def sleep(s):
    time.sleep(s)
