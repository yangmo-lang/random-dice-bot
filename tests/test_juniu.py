"""juniu.py 的離線測試：假的辨識結果（腳本盤面）＋虛擬時鐘，不碰雷電、不連 adb。
測：維持期進出、維持期做的事（升級 10 秒／讀盤方式）、45 回合後錄影、read_cells 跟 read_board 一致。
執行：OPENBLAS_NUM_THREADS=1 python -X utf8 tests/test_juniu.py"""
import glob
import io
import os
import re
import shutil
import sys
import tempfile
import time

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
sys.path.insert(0, ROOT)
os.environ.setdefault("RDBOT_DECK", "巨扭")

import bot as B
import core as c
import juniu as J
import sim

ORIG_PRUNE = B._prune_files      # sim.install 會把它換成空函式，先存起來
BASE = time.mktime((2026, 12, 18, 12, 0, 0, 0, 0, -1))
BOULDERS = [i for i in range(15) if B.WANT[i].startswith("boulder")]


def good(i):
    w = B.WANT[i]
    return ("warp", 5, None) if w == "warp" else ("boulder", 5, "red" if w == "boulder_red" else "blue")


def perfect():
    return {i: good(i) for i in range(15)}


def first_frame():
    """mon4 的一張合作畫面（對戰中、沒有充滿的藍巨石要觸發）；沒有錄影就跳過整個測試。"""
    fs = sorted(glob.glob(os.path.join(ROOT, "mon4", "*.jpg")))
    if not fs:
        return None
    return np.array(Image.open(fs[len(fs) // 3]).convert("RGB"))


class ConstFrames:
    ts = [BASE]
    gap = 1.0

    def __init__(self, img):
        self.img = img

    def at(self, t):
        return self.img


class Script:
    """腳本盤面：fn(n, board) 可以改第 n 次讀盤（全盤或巨石格）的結果。"""

    def __init__(self, fn=None):
        self.fn = fn
        self.n = 0
        self.full = 0
        self.full_t = []
        self.partial = []

    def board(self):
        b = perfect()
        if self.fn:
            self.fn(self.n, b)
        self.n += 1
        return b


def run(script, seconds=40, upgrade=True):
    img = first_frame()
    frames = ConstFrames(img)
    clock, log = sim.install(frames, 0.03, None, [B, J])
    clock.now = BASE
    buf = io.StringIO()
    old = sys.stdout
    old_fns = (J.Classifier, J.read_cells, B.upgrade_ok)

    class FakeClf:
        def __init__(self, *a, **k):
            pass

        def read_board(self, im):
            script.full += 1
            script.full_t.append(time.time() - BASE)
            return script.board()

    def fake_cells(clf, im, idxs):
        b = script.board()
        script.partial.append(sorted(idxs))
        return {i: b[i] for i in idxs}

    J.Classifier, J.read_cells = FakeClf, fake_cells
    B.upgrade_ok = (lambda im, k: True) if upgrade else (lambda im, k: False)
    J._WD = None
    sys.stdout = buf
    try:
        J.main(["--seconds", str(seconds)])
    finally:
        sys.stdout = old
        J.Classifier, J.read_cells, B.upgrade_ok = old_fns
        sim.restore_time()
    lines = []
    for ln in buf.getvalue().splitlines():
        m = re.match(r"(\d\d):(\d\d):(\d\d) (.*)", ln)
        if m:
            t = int(m[1]) * 3600 + int(m[2]) * 60 + int(m[3]) - 12 * 3600
            lines.append((t, m[4]))
    return lines, log


def find(lines, key):
    return [t for t, m in lines if key in m]


def test_helpers():
    assert B.cell_zh(10) == "第3行第1列"
    assert B.cell_zh(0) == "第1行第1列" and B.cell_zh(14) == "第3行第5列"
    board = {i: ("empty", 0, None) for i in range(15)}
    board[6], board[7] = ("joker", 3, None), ("boulder", 3, "red")
    assert B.plan_joker(board, {6}, {6: "boulder_red"})[2] == "小丑（第2行第2列）複製 巨石紅3"
    assert len(BOULDERS) == 12


def test_enter_maintenance():
    s = Script()
    lines, log = run(s)
    enter = find(lines, "版面排好，進入維持期")
    assert len(enter) == 1 and 3 <= enter[0] <= 6, enter
    # 維持期不召喚、不分解、不合成
    assert not [1 for t, m in lines if t > enter[0] and any(k in m for k in ("召喚", "合成", "分解", "魔劍", "小丑", "卡住"))]
    assert not [1 for k, a, t in log if k == "tap" and a == c.SUMMON]
    assert not [1 for k, a, t in log if k == "swipe" and (a[2], a[3]) == c.DECOMPOSE]
    # 維持期讀盤：每輪只讀 12 顆巨石格，全盤 5 秒一次
    assert s.partial and all(p == BOULDERS for p in s.partial), s.partial[:2]
    ft = [t for t in s.full_t if t > enter[0] + 0.5]
    assert 5 <= len(ft) <= 8, ft                       # 進維持期後約 36 秒 → 全盤約 7 次
    assert all(b - a >= 4.9 for a, b in zip(ft, ft[1:])), ft
    # 升級 10 秒檢查一次
    ups = [t - BASE for k, a, t in log if k == "tap" and a[1] == c.UPGRADE_Y and t - BASE > enter[0] + 0.5]
    assert 2 <= len(ups) <= 5, ups
    assert all(b - a >= 9.9 for a, b in zip(ups, ups[1:])), ups


def test_not_enter_when_unknown_or_wrong():
    def f(n, b):
        if n < 10:
            b[5] = ("unknown", 0, None)
    lines, _ = run(Script(f), 30)
    enter = find(lines, "進入維持期")
    assert enter and enter[0] >= 5 + 3, enter       # unknown 不算「這張圖真的讀到」

    def g(n, b):
        b[2] = ("sword", 1, None)                    # 一直放錯
    lines, _ = run(Script(g), 30, upgrade=False)
    assert not find(lines, "進入維持期")


def test_timer_resets():
    def f(n, b):
        if n == 4:
            b[7] = ("sword", 1, None)                # 差一點就 3 秒，來一張放錯
    s = Script(f)
    lines, log = run(s, 30)
    enter = find(lines, "進入維持期")
    assert enter and enter[0] >= 4, enter           # 第 4 次讀盤約 2 秒後才重新開始算 3 秒
    # 前 4 輪（0–3 次讀）不可能進維持期
    assert enter[0] >= 3 + 1


def test_exit_after_3_wrong_reads():
    def f(n, b):
        if n >= 20:
            b[5] = ("sword", 1, None)                # 第 2 行第 1 列（藍巨石格）持續放錯
    s = Script(f)
    lines, _ = run(s, 40)
    assert find(lines, "進入維持期"), lines
    out = [m for t, m in lines if "版面跑掉" in m]
    assert len(out) == 1 and "第2行第1列" in out[0] and "回到排版" in out[0], out
    # 放錯 3 張才離開：離開時剛好讀了第 3 次（n = 22 的那輪）
    assert s.n >= 23


def test_two_wrong_reads_no_exit():
    def f(n, b):
        if n in (20, 21):
            b[5] = ("sword", 1, None)
    lines, _ = run(Script(f), 40)
    assert not find(lines, "版面跑掉")
    assert len(find(lines, "進入維持期")) == 1


def test_wrong_reads_must_be_consecutive():
    def f(n, b):
        if n in (20, 21, 23, 24):
            b[5] = ("sword", 1, None)               # 中間有一張讀對 → 歸零
    lines, _ = run(Script(f), 40)
    assert not find(lines, "版面跑掉")


def test_blocked_and_unknown_not_wrong():
    def f(n, b):
        if 20 <= n < 40:
            b[5] = ("blocked", 0, None) if n % 2 else ("unknown", 0, None)
    lines, _ = run(Script(f), 50)
    assert not find(lines, "版面跑掉")


def test_exit_by_warp_cell_needs_full_reads():
    """扭曲格平時每 5 秒全盤掃到一次；一旦掃到第 1 次放錯，接下來兩輪立刻全盤確認，不拖滿 15 秒。"""
    t_bad = {}

    def f(n, b):
        if n >= 20:
            b[0] = ("sword", 1, None)               # 第 1 行第 1 列（扭曲格）
            t_bad.setdefault("t", time.time() - BASE)
    s = Script(f)
    lines, _ = run(s, 60)
    out = find(lines, "版面跑掉")
    assert len(out) == 1, lines
    assert out[0] - t_bad["t"] <= 8.5, (out, t_bad)
    assert [m for t, m in lines if "版面跑掉" in m][0].startswith("版面跑掉：第1行第1列")


def test_not_enter_maint_when_monocolor():
    """全盤 12 顆巨石全是紅（0 藍）時絕不進維持期，避免永遠放不出巨石技能而鎖死。"""
    def f(n, b):
        for i in BOULDERS:
            b[i] = ("boulder", 5, "red")
    lines, _ = run(Script(f), 25, upgrade=False)
    assert not find(lines, "進入維持期"), lines


def test_empty_cell_exits_and_summons():
    """維持期有格子變空（被炸掉）連 3 張 → 回排版期，之後會召喚補。"""
    def f(n, b):
        if n >= 20:
            b[7] = ("empty", 0, None)
    lines, log = run(Script(f), 40)
    assert find(lines, "版面跑掉")
    assert find(lines, "召喚"), lines            # 回排版期後有空格 + 召喚鈕亮才會召喚（這張畫面的召喚鈕亮不亮看運氣）


def test_record_late():
    src = sorted(glob.glob(os.path.join(ROOT, "mon3", "m10?.png")))
    if not src:
        print("  略過（沒有 mon3 錄影）")
        return
    img = np.asarray(Image.open(src[0]).convert("RGB"))
    assert B.late_mode(img)
    d = tempfile.mkdtemp()
    old = (J.RECORD_LATE, J.LATE_MAX)
    try:
        J.RECORD_LATE, J.LATE_MAX = True, 5
        J._late_state.update({"last": 0.0, "files": None, "dir": None})
        base = 1_800_000_000.0
        n = 0
        for k in range(40):                                   # 每 0.5 秒一輪，40 輪 = 20 秒
            if J.record_late(img, base + k * 0.5, "boss", d):
                n += 1
        assert n == 20, n                                     # 每秒 1 張
        assert len(glob.glob(os.path.join(d, "*.jpg"))) == 5   # 上限 5 張，留最新的
        newest = sorted(os.listdir(d))[-1]
        assert Image.open(os.path.join(d, newest)).size == (540, 960)
        # 小怪回合／不是 45 回合後 → 不存
        assert J.record_late(img, base + 100, "minion", d) is None
        mid = np.asarray(Image.open(os.path.join(ROOT, "mon4", sorted(os.listdir(os.path.join(ROOT, "mon4")))[0])).convert("RGB"))
        assert not B.late_mode(mid)
        assert J.record_late(mid, base + 200, "boss", d) is None
        J.RECORD_LATE = False
        assert J.record_late(img, base + 300, "boss", d) is None
        # 資料夾裡原有的檔案也算進上限（重開 juniu 之後）
        J.RECORD_LATE = True
        J._late_state.update({"last": 0.0, "files": None, "dir": None})
        assert J.record_late(img, base + 400, "pre", d)
        assert len(glob.glob(os.path.join(d, "*.jpg"))) == 5
    finally:
        J.RECORD_LATE, J.LATE_MAX = old
        J._late_state.update({"last": 0.0, "files": None, "dir": None})
        shutil.rmtree(d, ignore_errors=True)


def test_prune_files_keeps_late():
    """bot._prune_files 啟動時清的檔案樣式不包含 logs/late/。"""
    import glob as g
    seen = []
    real = g.glob
    g.glob = lambda pat, *a, **k: (seen.append(pat), [])[1]
    try:
        ORIG_PRUNE()
    finally:
        g.glob = real
    assert seen and not [p for p in seen if "late" in p.replace("\\", "/")], seen


def test_read_cells_same_as_read_board():
    img = first_frame()
    if img is None:
        print("  略過（沒有 mon4 錄影）")
        return
    c.force_layout("coop")
    from vision import Classifier
    a, b = Classifier(names=B.DICE), Classifier(names=B.DICE)
    full = a.read_board(img)
    part = J.read_cells(b, img, BOULDERS)
    assert sorted(part) == BOULDERS
    assert all(part[i] == full[i] for i in BOULDERS)
    # 再讀一次（走快取）結果一樣
    assert J.read_cells(b, img, BOULDERS) == part


def test_enter_maint_despite_transient_unknown():
    """排版全對後，若激戰中每 2 幀就有不同巨石格短暫閃 1 幀 unknown（換位／雷射動畫），仍應順利進入維持期。"""
    def f(n, b):
        if n >= 2 and n % 2 == 0:
            b[BOULDERS[(n // 2) % len(BOULDERS)]] = ("unknown", 0, None)
    lines, _ = run(Script(f), 25)
    enter = find(lines, "版面排好，進入維持期")
    assert len(enter) == 1 and enter[0] <= 10, lines


def test_one_misread_under_missile_no_enter():
    """第2行第3列其實是旋律，隊友的飛彈蓋住時幾乎都認不出來、只有一張誤讀成巨石：不能當成排好（2026-12-23 第 51 回合）。"""
    def f(n, b):
        if n < 10:
            b[7] = ("melody", 2, None)
        elif n < 30 and n != 11:
            b[7] = ("unknown", 0, None)
    lines, _ = run(Script(f), 40)
    enter = find(lines, "版面排好，進入維持期")
    assert enter and enter[0] >= 15, lines              # 飛彈過去、真的讀到好幾張放對之後才進


def test_sword_menu_false_positive_no_infinite_loop():
    """非對戰紫色畫面誤判成魔劍選單時，快速關閉最多試 2 次後應正常進入暫停，不會卡死在無限迴圈。"""
    img = np.zeros((960, 540, 3), np.uint8)
    img[470:730, 80:87] = (214, 121, 255)   # 假造亮紫框（in_battle 為 False、sword_menu_open 為 True）
    frames = ConstFrames(img)
    clock, log = sim.install(frames, 0.03, None, [B, J])
    clock.now = BASE
    buf = io.StringIO()
    old_out = sys.stdout
    old_clf = J.Classifier

    class DummyClf:
        def __init__(self, *a, **k):
            pass

    J.Classifier = DummyClf
    J._WD = None
    sys.stdout = buf
    try:
        J.main(["--seconds", "6"])
    finally:
        sys.stdout = old_out
        J.Classifier = old_clf
        sim.restore_time()
    out = buf.getvalue()
    assert out.count("立刻按魔劍鈕關掉") == 2, out
    assert "不在對戰畫面，暫停動作" in out, out


def test_melody_maint_entry():
    """巨扭（旋律）牌組：旋律一律是放錯位置的雜物，最後要清掉。
    1. 3 扭＋1 旋律＋11 巨石（6 紅 5 藍）：旋律還在，不進維持期；
    2. 7 紅 5 藍、沒有旋律：紅太多，不進維持期；
    3. 6 紅 6 藍、沒有旋律：進維持期，進去之後不再動旋律。"""
    B.apply_deck("巨扭（旋律）")
    old_det = B.detect_juniu_deck
    B.detect_juniu_deck = lambda img: None   # 測試畫面借用 mon4（轉換圖示），停用自動切換以免切回巨扭
    try:
        def f_mel(n, b):
            # 第 2 行第 1 列（格 5）放 7 點旋律，其餘巨石格 6 紅（格 1、2、4、7、8、12）5 藍
            b[5] = ("melody", 7, None)
            for i in BOULDERS:
                if i != 5:
                    b[i] = ("boulder", 7, "red" if i in (1, 2, 4, 7, 8, 12) else "blue")
        lines, _ = run(Script(f_mel), 15)
        assert not find(lines, "進入維持期"), lines    # 主迴圈會嘗試清旋律，正常

        def f_7r(n, b):
            for i in BOULDERS:
                b[i] = ("boulder", 7, "red" if i in (1, 2, 4, 7, 8, 12, 13) else "blue")
        lines7, _ = run(Script(f_7r), 10)
        assert not find(lines7, "進入維持期"), lines7

        def f_66(n, b):
            for i in BOULDERS:
                b[i] = ("boulder", 7, "red" if i in (1, 2, 4, 7, 8, 12) else "blue")
        lines66, _ = run(Script(f_66), 10)
        assert find(lines66, "版面排好，進入維持期"), lines66
        assert not find(lines66, "旋律"), lines66
    finally:
        B.detect_juniu_deck = old_det
        B.apply_deck("巨扭")


def test_knight_replay():
    """第 15 回合騎士出生 3 秒後存一份回放；別隻王、45 回合後、還沒出生都不存。"""
    class Box:
        def __init__(self):
            self.got = []

        def dump(self, reason, img, info=""):
            self.got.append(reason)         # 真的黑盒子同原因 20 秒內只存一次，這裡每次都記

    def saved(secs, **kw):
        wb, box = B.WaveBossTracker(), Box()
        wb.wave_state, wb.knight_next, wb.is_late, wb.boss_seen = "boss", True, False, 100.0
        for k, v in kw.items():
            setattr(wb, k, v)
        J._bb_knight(box, wb, None, 100.0 + secs, False)
        return box.got

    assert saved(3.1) == ["knight"]
    assert saved(2.0) == [] and saved(7.0) == []
    assert saved(3.1, knight_next=False) == [] and saved(3.1, is_late=True) == []
    assert saved(3.1, boss_seen=None) == [] and saved(3.1, wave_state="pre") == []
    J._bb_knight(None, None, None, 0.0, False)      # 黑盒子關掉：什麼都不做


def test_popup_join_room():
    """「通知」對話框自動按確認；合作「加入」視窗（要輸入房間編號）確認鈕在同一個位置，不能按。顏色照實際畫面。"""
    img = np.full((960, 540, 3), (20, 22, 45), np.uint8)
    assert not B.popup_ok(img)
    img[237:662, 26:514] = (231, 235, 239)      # 面板
    img[559:629, 178:362] = (253, 167, 20)      # 確認鈕
    assert B.popup_ok(img)
    notice = img.copy()
    notice[388:537, 45:495] = (211, 215, 223)   # 「網路連線不穩定」：字寫在一塊灰框裡，不是輸入框
    assert B.popup_ok(notice)
    img[425:471, 98:442] = (199, 207, 223)      # 編號輸入框
    assert not B.popup_ok(img)


def main():
    if first_frame() is None:
        print("沒有 mon4 錄影，略過需要畫面的測試")
        tests = [test_helpers, test_record_late, test_prune_files_keeps_late, test_knight_replay, test_popup_join_room]
    else:
        tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    for t in tests:
        t0 = time.perf_counter()
        t()
        print(f"通過 {t.__name__}（{time.perf_counter() - t0:.1f} 秒）")
    print("全部通過")


if __name__ == "__main__":
    main()
