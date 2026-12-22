"""排版期執行器（bot.LayoutRunner）與「骰子被按住」判斷的測試。純邏輯，不用錄影、不碰雷電。

跑法：OPENBLAS_NUM_THREADS=1 python -X utf8 tests/test_layout.py
"""
import contextlib
import io
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import numpy as np

import bot as B
import core as c

IMG = np.zeros((960, 540, 3), np.uint8)
B.apply_deck("巨扭")
B.SAVE_DECOMP = False


def check(name, cond, detail=""):
    print(("通過 " if cond else "失敗 ") + name + (f"（{detail}）" if detail and not cond else ""))
    if not cond:
        raise SystemExit(1)


class Clock:
    """假時間：bot.time 換成這個，睡覺直接跳過。"""
    strftime = staticmethod(time.strftime)

    def __init__(self):
        self.now = 1000.0

    def time(self):
        return self.now

    monotonic = time

    def sleep(self, s):
        self.now += s


def perfect(**cells):
    """巨扭目標版面、全部 7 點；cells 用 c13=(...) 蓋掉指定格。"""
    b = {}
    for i, w in B.WANT.items():
        b[i] = ("warp", 7, None) if w == "warp" else ("boulder", 7, "red" if w.endswith("red") else "blue")
    b.update({int(k[1:]): v for k, v in cells.items()})
    return b


def play(board_at, secs, every=0.3):
    """每 every 秒跑一輪排版期；board_at(t) 給那一刻的盤面。回傳 [(秒, 訊息)]。"""
    clock = Clock()
    fakes = {(B, "time"): clock, (B, "summon_ready"): lambda im: False, (B, "decompose_ready"): lambda im: True,
             (B, "upgrade_ok"): lambda im, k: False, (c, "drag_cell"): lambda *a: None, (c, "swipe"): lambda *a: None,
             (c, "tap"): lambda *a: None}
    old = {k: getattr(*k) for k in fakes}
    for (m, k), v in fakes.items():
        setattr(m, k, v)
    out = []
    try:
        lr, seen, stable, t0 = B.LayoutRunner(), {}, {}, clock.now
        while clock.now - t0 < secs:
            clock.now += every
            board, fresh = B.merge_board_reads(board_at(clock.now - t0), seen, stable, clock.now)
            lr.expire_banned(clock.now)
            fired, acts = set(), []
            lr.step(IMG, None, board, fresh, seen, stable, fired, acts, clock.now, False)
            for i in fired:
                seen.pop(i, None)
                stable.pop(i, None)
            out += [(round(clock.now - t0, 1), a) for a in acts]
    finally:
        for (m, k), v in old.items():
            setattr(m, k, v)
    return out


def t_joker_waits_for_partner():
    pips = [(0, 1), (8, 2), (20, 3), (50, 5), (80, 7)]          # 隊友每隔一段時間打高一點
    acts = play(lambda t: perfect(c13=("joker", [p for a, p in pips if t >= a][-1], None)), 90)
    cut = [a for a in acts if "分解" in a[1]]
    check("最後一格的小丑一直在升點：不分解", not cut, str(cut[:3]))
    copy = [t for t, a in acts if "小丑（第3行第4列）複製 巨石" in a]
    check("升到 7 點就複製 7 點巨石", copy and 80 < copy[0] < 83, str(acts[:3]))


def t_joker_gives_up():
    cut = [t for t, a in play(lambda t: perfect(c13=("joker", 2, None)), 90) if "分解 小丑2（第3行第4列）" in a]
    check(f"沒人幫忙打高：等 {B.JOKER_HOLD:.0f} 秒後照樣分解", cut and B.JOKER_HOLD < cut[0] < B.JOKER_HOLD + 3, str(cut[:2]))


def t_joker_early_game():
    few = perfect(c13=("joker", 5, None), **{f"c{i}": ("transfer", 1, None) for i in (0, 1, 2, 3, 4, 5, 6)})
    cut = [t for t, a in play(lambda t: few, 10) if "分解 小丑5" in a]
    check("才排好 7 格時不等，照舊分解高點數的雜物", cut and cut[0] < 3, str(cut))


def t_misread_boulder():
    """7 點巨石有 1.3% 的機會被讀成別的點數：閃一下不能拿去當小丑的複製對象。"""
    def flash(t):
        return perfect(c13=("joker", 5, None), c8=("boulder", 5 if 2.0 <= t < 2.7 else 7, "red"))
    acts = [a for a in play(flash, 6) if "複製" in a[1]]
    check("巨石點數閃 0.7 秒：小丑不照著複製", not acts, str(acts))
    acts = [a for a in play(lambda t: perfect(c13=("joker", 5, None), c8=("boulder", 5, "red")), 6) if "複製" in a[1]]
    check("真的有同點巨石：1 秒左右就複製", acts and acts[0][0] <= 1.5, str(acts[:2]))


def t_held_guard():
    g, state, ups = B.HeldGuard(), {"held": False}, []
    old = B.die_held, c.release
    B.die_held, c.release = (lambda img: state["held"]), (lambda *a: ups.append(1))
    try:
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            check_in = [g.holding(IMG, True, 0.0), g.holding(IMG, False, 1.0)]
            state["held"] = True
            hold = [g.holding(IMG, False, 2.0 + k) for k in range(10)]
            back = g.holding(IMG, True, 12.0)
            again = [g.holding(IMG, False, 100.0 + k) for k in range(20)]
        check("在對戰、或真的離開對戰：不算按住", check_in == [False, False])
        check("按住骰子：每輪跳過", all(hold) and not back)
        check("隔很久再按住：重新計時，15 秒後補一次放開、之後照離開對戰處理",
              again == [True] * 17 + [False] * 3 and len(ups) == 1, f"{again} {ups}")
        check("只印一次提示", buf.getvalue().count("先不動作") == 2)
    finally:
        B.die_held, c.release = old


if __name__ == "__main__":
    for t in (t_joker_waits_for_partner, t_joker_gives_up, t_joker_early_game, t_misread_boulder, t_held_guard):
        t()
    print("全部通過")
