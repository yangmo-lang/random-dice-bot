"""巨石觸發沒吃到（被沉默）的偵測：bot.TriggerWatch。純邏輯，不用錄影。

跑法：OPENBLAS_NUM_THREADS=1 python -X utf8 tests/test_trigger.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import bot as B

FRESH = set(range(15))


def board(cell1):
    b = {i: ("boulder", 3, "red") for i in range(15)}
    b[1] = ("boulder", 3, cell1)
    return b


def check(name, cond):
    print(("通過 " if cond else "失敗 ") + name)
    if not cond:
        raise SystemExit(1)


def t_two_fails_ban():
    tw = B.TriggerWatch()
    tw.record(1, 2, 0.0)
    check("第 1 次沒吃到：還不暫停", tw.check(board("charged"), FRESH, 0.5) == [] and not tw.banned())
    tw.record(1, 2, 1.0)
    check("連 2 次沒吃到：暫停那對藍／紅", tw.check(board("charged"), FRESH, 1.5) == [(1, 2)] and tw.banned() == {1, 2})
    tw.check(board("blue"), FRESH, 1.5 + B.TRIG_BAN + 0.1)
    check(f"{B.TRIG_BAN:.0f} 秒後解除", not tw.banned())


def t_success_resets():
    tw = B.TriggerWatch()
    tw.record(1, 2, 0.0)
    tw.check(board("charged"), FRESH, 0.5)
    tw.record(1, 2, 1.0)
    tw.check(board("blue"), FRESH, 1.5)           # 這次吃到了（變回沒充滿）
    tw.record(1, 2, 2.0)
    check("中間吃到一次就重算：不暫停", tw.check(board("charged"), FRESH, 2.5) == [])


def t_swap_is_success():
    tw = B.TriggerWatch()
    tw.record(1, 2, 0.0)
    tw.check(board("red"), FRESH, 0.5)            # 紅藍換位：藍格變紅
    tw.record(1, 2, 1.0)
    check("紅藍換位算吃到", tw.check(board("red"), FRESH, 1.5) == [] and tw.fails.get(1) == 0)


def t_stale_ignored():
    tw = B.TriggerWatch()
    tw.record(1, 2, 0.0)
    tw.check(board("charged"), FRESH, 10.0)       # 隔很久才看到：可能已重新充滿
    check("隔太久才看到不算沒吃到", not tw.fails.get(1) and not tw.pending)


def t_not_seen_waits():
    tw = B.TriggerWatch()
    tw.record(1, 2, 0.0)
    tw.check(board("charged"), FRESH - {1}, 0.5)  # 這張那格認不出來
    check("那格沒讀到就先不判", 1 in tw.pending and not tw.fails.get(1))


def t_expired_banned_dict_ignored():
    """維持期等情境下，banned 字典裡已過期的封鎖格不應擋住巨石觸發。"""
    import numpy as np
    wb = B.WaveBossTracker()
    img = np.zeros((960, 540, 3), np.uint8)
    old_field, old_drag = B.field, B.c.drag_cell
    drags = []
    B.field = lambda im, **k: (True, True, False)
    B.c.drag_cell = lambda a, b, ms=250: drags.append((a, b))
    old_kh = B.KNIGHT_HOLD
    B.KNIGHT_HOLD = False
    try:
        wb.step(img, board("charged"), FRESH, {1: 5.0}, now=10.0)   # 格 1 封鎖已於 t=5 過期
        check("banned 過期後不再擋巨石觸發", len(drags) == 1 and drags[0][0] == 1)
    finally:
        B.field, B.c.drag_cell, B.KNIGHT_HOLD = old_field, old_drag, old_kh


def t_high_pip_blue_first():
    """多顆充滿藍巨石時優先放點數最高的藍（充電快、不浪費高點藍滿電閒置時間）。"""
    b = {i: ("boulder", 4, "red") for i in range(15)}
    b[1] = ("boulder", 2, "charged")
    b[11] = ("boulder", 7, "charged")
    moves = B.plan_boulders_all(b)
    check("高點藍巨石優先觸發", len(moves) == 2 and moves[0][0] == 11 and moves[1][0] == 1)


def t_boss_instant_burst():
    """Boss 未出場前絕不空放（即使扭曲區有光圈雜訊）；一露頭立刻把所有充滿藍巨石全灌出去。"""
    import numpy as np
    wb = B.WaveBossTracker()
    wb.wave_state, wb.boss_out, wb.boss_since = "boss", False, 9.0
    b = {i: ("boulder", 5, "red") for i in range(15)}
    b[1] = ("boulder", 7, "charged")
    b[2] = ("boulder", 6, "charged")
    b[3] = ("boulder", 5, "charged")
    img = np.zeros((960, 540, 3), np.uint8)
    old_field, old_drag = B.field, B.c.drag_cell
    old_pz, old_cb, old_bi, old_wb = B.path_zones, B.card_bonus, B.boss_info, B.wave_banner
    drags = []
    B.field = lambda im, **k: (True, False, False)
    B.c.drag_cell = lambda x, y, ms=250: drags.append((x, y))
    B.card_bonus = lambda im: 6
    B.boss_info = lambda im, **k: (1, False, False)
    B.wave_banner = lambda im: False
    try:
        # 1. 王還沒出來（top/bottom 很低，只有 warp 光圈雜訊）→ 即使過了 1 秒也不空放
        B.path_zones = lambda im: {"top": 150, "bottom": 100, "warp": 1800, "left": 800, "band": 400, "exit": 200}
        wb.step(img, b, FRESH, {}, now=10.2)
        check("王未出場前不因扭曲區光圈空放", len(drags) == 0 and not wb.boss_out)
        # 2. 王剛在左下出生點露頭（bottom >= BOSS_SPAWN_PX），不等進扭曲立刻全灌 3 顆
        B.path_zones = lambda im: {"top": 180, "bottom": 1300, "warp": 200, "left": 1500, "band": 400, "exit": 200}
        wb.step(img, b, FRESH, {}, now=10.3)
        check("王剛露頭立刻全灌所有充滿巨石", wb.boss_out and [d[0] for d in drags] == [1, 2, 3])
    finally:
        B.field, B.c.drag_cell = old_field, old_drag
        B.path_zones, B.card_bonus, B.boss_info, B.wave_banner = old_pz, old_cb, old_bi, old_wb


def t_layout_logic_fixes():
    """驗證 plan_unstuck 不複製 7 點與保留魔劍、plan_joker 優先格 10。"""
    B.apply_deck("巨扭")
    # 1. plan_unstuck：不複製 7 點小丑、不複製唯一保留的 1 點魔劍
    b = {i: ("boulder", 5, "red") if B.WANT[i].startswith("boulder") else ("warp", 5, None) for i in range(15)}
    b[1] = ("joker", 7, None)
    b[2] = ("transfer", 7, None)
    b[4] = ("joker", 1, None)
    b[5] = ("sword", 1, None)   # 唯一 1 點魔劍，會被 kept_swords 保留
    keepers, fodder, _ = B.split_board(b)
    check("plan_unstuck 不複製 7 點也不複製保留魔劍", B.plan_unstuck(b, keepers, fodder, fodder) is None)
    # 2. plan_joker：優先格 10（左下扭曲）優先於一般格
    b2 = {i: ("boulder", 3, "red") for i in range(15)}
    b2[0] = ("warp", 3, None)
    b2[1] = ("joker", 3, None)   # 一般格要巨石
    b2[10] = ("joker", 3, None)  # 優先格要扭曲
    keepers2, fodder2, need2 = B.split_board(b2)
    mv = B.plan_joker(b2, fodder2, need2)
    check("plan_joker 優先複製格 10（PRIORITY_CELLS）", mv is not None and mv[0] == 10 and mv[1] == 0)


if __name__ == "__main__":
    for f in (t_two_fails_ban, t_success_resets, t_swap_is_success, t_stale_ignored, t_not_seen_waits,
              t_expired_banned_dict_ignored, t_high_pip_blue_first,
              t_boss_instant_burst, t_layout_logic_fixes):
        f()
    print("全部通過")
