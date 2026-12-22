"""排版收尾的隨機模擬：從「已排好幾格（7 點）＋其餘亂的」開始，看多久 15 格全對。
只模擬規則（召喚、合成、小丑複製、分解 60 秒冷卻、巨石觸發一半機會紅藍換位、隊友倒轉殺每隔幾秒 +1），不碰畫面；
跑的是真正的 bot.LayoutRunner。
魔劍、旋律的特殊能力沒有模擬（關掉），所以比實際慢；拿來比較改前改後，以及找會永遠卡住的盤面。

跑法：OPENBLAS_NUM_THREADS=1 python -X utf8 tests/sim_layout.py --games 300 --right 13 --help-gap 12
      月劍系：加 --deck 月劍魂（沒有小丑，兩行結果會一樣）
"""
import argparse
import contextlib
import multiprocessing as mp
import os
import random
import statistics
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import numpy as np

import bot as B
import core as c

IMG = np.zeros((960, 540, 3), np.uint8)
EMPTY = ("empty", 0, None)


class Clock:
    """假時間：bot.time 換成這個，睡覺直接跳過。"""
    strftime = staticmethod(time.strftime)

    def __init__(self, now=1000.0):
        self.now = now

    def time(self):
        return self.now

    monotonic = time

    def sleep(self, s):
        self.now += s


@contextlib.contextmanager
def patched(**names):
    """暫時換掉 bot／core 的東西：B_xxx → bot.xxx、c_xxx → core.xxx。"""
    mods = {"B": B, "c": c}
    keys = [(mods[k[0]], k[2:], v) for k, v in names.items()]
    old = [(m, k, getattr(m, k)) for m, k, _ in keys]
    for m, k, v in keys:
        setattr(m, k, v)
    try:
        yield
    finally:
        for m, k, v in old:
            setattr(m, k, v)


def game(seed, right=13, help_gap=0.0, cap=1800.0, **settings):
    """用目前的牌組跑一局，回傳 (秒數（到 cap 還沒排好就是 cap）, 最後盤面, 程式以為隊友打高幾次)。
    help_gap：隊友平均每幾秒打一發 +1（0 = 不幫忙）；settings：暫時改 bot 的參數，例如 JOKER_HOLD_AT=99。"""
    rnd, clock = random.Random(seed), Clock()
    want = {i: w.split("_")[0] for i, w in B.WANT.items()}

    def die(pip):
        k = rnd.choice(B.DICE)
        return (k, pip, rnd.choice(("red", "blue")) if k == "boulder" else None)

    cells = list(range(15))
    rnd.shuffle(cells)
    b = {}
    for n, i in enumerate(cells):
        if n < right:
            b[i] = (want[i], 7, B.WANT[i].split("_")[1] if want[i] == "boulder" else None)
        else:
            b[i] = die(rnd.choice((1, 1, 1, 2, 2, 3)))
            while b[i][0] == want[i]:
                b[i] = die(b[i][1])
    ok_at = dict(summon=0.0, decompose=0.0, help=0.0, trigger=0.0)

    def tap(x, y):
        free = [i for i in b if b[i] == EMPTY]
        if (x, y) == tuple(c.SUMMON) and free and clock.now >= ok_at["summon"]:
            b[rnd.choice(free)] = die(1)
            ok_at["summon"] = clock.now + 1.5

    def drag(i, j, *_):
        if i == j or EMPTY in (b[i], b[j]) or b[i][1] != b[j][1]:
            return
        if b[i][0] == "joker" and b[j][0] != "joker":
            b[i] = b[j]
        elif b[i][0] == b[j][0] and b[i][1] < 7:
            b[j] = die(b[i][1] + 1)
            b[i] = EMPTY

    def swipe(x, y, *_):                                # 拖到召喚鈕下方 = 分解
        i = c.COLS_X.index(x) + 5 * c.ROWS_Y.index(y)
        if clock.now >= ok_at["decompose"]:
            b[i] = EMPTY
            ok_at["decompose"] = clock.now + 60.0

    def partner():
        good = [i for i in b if b[i][0] == want[i]]
        todo = [i for i in good if b[i][1] < 7]
        for j in b:                                     # 跟 daozhuan.helpful_jokers 同一套條件
            pips = {b[i][1] for i in good if want[i] == want[j]}
            if len(good) >= 10 and b[j][0] == "joker" and 7 in pips and b[j][1] not in pips:
                todo.append(j)
        if todo:
            i = rnd.choice(todo)
            b[i] = (b[i][0], b[i][1] + 1, b[i][2])
            ok_at["help"] = clock.now + help_gap * rnd.uniform(0.5, 1.5)

    trig = set()                                        # 剛換位的兩格：主迴圈會放進 fired（動過的格子）

    def trigger():                                      # 藍巨石打紅巨石：一半機會兩顆換位
        blue, red = ([i for i in b if b[i][2] == k] for k in ("blue", "red"))
        ok_at["trigger"] = clock.now + 3.0
        if blue and red and rnd.random() < 0.5:
            i, j = rnd.choice(blue), rnd.choice(red)
            b[i], b[j] = b[j], b[i]
            trig.update((i, j))

    fakes = dict(B_time=clock, B_SAVE_DECOMP=False, B_SWORD_CLEAR=False, B_KEEP_MELODY=0, B_USE_SWORD_MASTER=False,
                 B_summon_ready=lambda im: clock.now >= ok_at["summon"], B_upgrade_ok=lambda im, k: False,
                 B_decompose_ready=lambda im: clock.now >= ok_at["decompose"], c_tap=tap, c_drag_cell=drag, c_swipe=swipe)
    with patched(**fakes, **{"B_" + k: v for k, v in settings.items()}):
        lr, seen, stable, t0 = B.LayoutRunner(), {}, {}, clock.now
        lr.helps = B.HELP_MIN if help_gap else 0        # 前面排好的那幾格就是隊友打高的
        while clock.now - t0 < cap:
            clock.now += 0.35
            if help_gap and clock.now >= ok_at["help"]:
                partner()
            if clock.now >= ok_at["trigger"]:
                trigger()
            board, fresh = B.merge_board_reads(dict(b), seen, stable, clock.now)
            lr.expire_banned(clock.now)
            fired = set(trig)
            trig.clear()
            lr.step(IMG, None, board, fresh, seen, stable, fired, [], clock.now, False)
            for i in fired:
                seen.pop(i, None)
                stable.pop(i, None)
            if all(b[i][0] == want[i] for i in b):
                return clock.now - t0, b, lr.helps
    return cap, b, lr.helps


def _job(a):
    B.apply_deck(a[4])
    return game(a[0], a[1], a[2], **a[3])[0]


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--games", type=int, default=300)
    ap.add_argument("--right", type=int, default=13, help="開始時已排好幾格")
    ap.add_argument("--help-gap", type=float, default=0.0, help="隊友平均每幾秒打一發 +1；0 = 不幫忙")
    ap.add_argument("--deck", default="巨扭（旋律）")
    a = ap.parse_args()
    with mp.Pool(min(6, os.cpu_count() or 1)) as pool:
        for name, st in (("小丑不保留", dict(JOKER_HOLD_AT=99)), ("小丑保留（現在的設定）", {})):
            t = sorted(pool.map(_job, [(s, a.right, a.help_gap, st, a.deck) for s in range(a.games)]))
            print(f"{name}：中位 {statistics.median(t):.0f} 秒｜平均 {statistics.mean(t):.0f}｜第 90 百分位 "
                  f"{t[int(len(t) * 0.9)]:.0f}｜超過 30 分鐘 {sum(x >= 1800 for x in t)} 局")


if __name__ == "__main__":
    main()
