"""讀目前 SP 和召喚費用（spread.py）。不碰雷電、不連 adb。

合成畫面用模板貼出數字，不需要私人錄影；有 ../RD_private 的錄影時再多核對幾張真的畫面（沒有就跳過）。
跑法：OPENBLAS_NUM_THREADS=1 python -X utf8 tests/test_spread.py
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT]
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import numpy as np
from PIL import Image

import spread as S

N_OK = [0]


def check(name, cond):
    print(("通過 " if cond else "失敗 ") + name)
    if not cond:
        raise SystemExit(1)
    N_OK[0] += 1


T, LAB = S.templates()[:2]
RAW = np.load(os.path.join(ROOT, "templates_boss", "sp_digits.npy"))


def cost_glyph(d):
    r = next(r for r in RAW if r[0, 13] == 1 and r[1, 13] == d)
    return r[:, :S.COST_ADV[d] + 1].astype(np.float32) / 255


def screen(sp=None, cost=None, lit=False):
    a = np.full((960, 540, 3), 60, np.uint8)
    a[790:830, 235:312] = 255 if lit else 127
    if sp is not None:
        glyphs = []
        for ch in str(sp):
            g = T[np.flatnonzero(LAB == int(ch))[0]].reshape(17, 13) > 0.5
            glyphs.append(g[:, :np.flatnonzero(g.any(axis=0))[-1] + 1])
        x = int(round(S.SP_CENTER - (sum(g.shape[1] + 2 for g in glyphs) - 2) / 2))
        for g in glyphs:
            a[S.SP_Y:S.SP_Y + 17, x:x + g.shape[1]][g] = 255
            x += g.shape[1] + 2
    if cost is not None:
        digits = [int(ch) for ch in str(cost)]
        x = int(round(S.COST_CENTER - (sum(S.COST_ADV[d] for d in digits) + 1) / 2))
        ink = np.zeros((17, 540), np.float32)
        for d in digits:
            g = cost_glyph(d)
            ink[:, x:x + g.shape[1]] = np.maximum(ink[:, x:x + g.shape[1]], g)
            x += S.COST_ADV[d]
        area = a[S.COST_Y:S.COST_Y + 17]
        area[:] = np.round(area * (1 - ink[:, :, None])).astype(np.uint8)
    return a


print("── 合成畫面 ──")
for v in (0, 10, 70, 100, 520, 1234, 5678, 90210, 559425, 2178250):
    check(f"SP {v}", S.read_sp(screen(sp=v)) == v)
for v in (10, 50, 80, 120, 340, 670, 890, 1290, 1640, 2350, 10000):
    got = S.read_cost(screen(cost=v)), S.read_cost(screen(cost=v, lit=True))
    check(f"費用 {v}（灰鈕、亮鈕）→ {got}", got == (v, v))

print("── 讀不準要回 None ──")
blank = screen()
check("空畫面", S.read_sp(blank) is None and S.read_cost(blank) is None)
black, white = np.zeros((960, 540, 3), np.uint8), np.full((960, 540, 3), 255, np.uint8)
check("全黑、全白", all(f(a) is None for f in (S.read_sp, S.read_cost) for a in (black, white)))
a = screen(sp=52340)
a[796:819, 120:134] = (255, 60, 120)        # 蓋住第一位
check("SP 第一位被蓋住", S.read_sp(a) is None)
a = screen(sp=52340)
a[796:819, 140:152] = (255, 60, 120)        # 蓋住中間
check("SP 中間被蓋住", S.read_sp(a) is None)
a = screen(cost=1290)
a[801:822, 268:280] = (255, 160, 30)
check("費用中間被蓋住", S.read_cost(a) is None)
check("費用個位不是 0", S.read_cost(screen(cost=345)) is None)

t = time.perf_counter()
a = screen(sp=2178250, cost=1290)
for _ in range(200):
    S.read_sp(a), S.read_cost(a)
ms = (time.perf_counter() - t) * 5
check(f"兩個合計平均 {ms:.2f} ms（上限放寬到 5，免得機器忙就失敗）", ms < 5)

print("── 真的錄影畫面 ──")
REC = os.path.join(ROOT, "..", "RD_private", "連線實戰_20261223")
CASES = (("c1", "fei", 1798011983, 160, 310), ("c1", "ben", 1798012602, 72540, 330), ("r1", "ben", 1798004336, 2036975, 340),
         ("r1", "ben", 1798008846, 2506700, 340), ("ab4", "fei", 1797972573, 10, 50), ("ab2", "fei", 1797970346, 160, 170),
         ("ab8", "ben", 1797981432, 22260, 950))
for game, who, stamp, sp, cost in CASES:
    f = os.path.join(REC, game, who, f"{stamp}.jpg")
    if not os.path.exists(f):
        print(f"跳過 {game}/{who}/{stamp}（沒有錄影）")
        continue
    img = np.array(Image.open(f).convert("RGB"))
    got = S.read_sp(img), S.read_cost(img)
    check(f"{game}/{who}/{stamp}：{got}", got == (sp, cost))
print(f"全部通過（{N_OK[0]} 項）")
