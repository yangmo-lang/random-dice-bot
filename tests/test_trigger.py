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


def t_blue_only_maintenance():
    """維持期藍對藍觸發：完全不動紅巨石、優先配未充滿藍、避開同點 < 7 防誤合成，且滿藍對滿藍換位不誤判沉默。"""
    # 1. 有紅也有藍時，blue_only=True 絕不碰紅，優先配未充滿藍，剩餘滿藍互配
    b = {i: ("warp", 7, None) for i in range(15)}
    b[1] = ("boulder", 7, "red")
    b[2] = ("boulder", 7, "blue")       # 未充滿藍
    b[4] = ("boulder", 7, "charged")
    b[5] = ("boulder", 7, "charged")
    b[6] = ("boulder", 7, "charged")
    moves = B.plan_boulders_all(b, blue_only=True)
    used_targets = {m[1] for m in moves}
    check("維持期 blue_only 完全不碰紅巨石", 1 not in used_targets and all(m[0] != 1 for m in moves))
    check("優先配未充滿藍，剩餘 7 點滿藍互配", len(moves) == 2 and moves[0][1] == 2 and {moves[1][0], moves[1][1]} == {5, 6})
    # 2. 同點 < 7 不可互拖（避免誤合成）
    b2 = {i: ("warp", 7, None) for i in range(15)}
    b2[1] = ("boulder", 5, "red")
    b2[2] = ("boulder", 5, "charged")
    b2[3] = ("boulder", 5, "blue")
    check("同點 < 7 的藍對藍不觸發以防誤合成", B.plan_boulders_all(b2, blue_only=True) == [])
    b2[4] = ("boulder", 6, "blue")
    m2 = B.plan_boulders_all(b2, blue_only=True)
    check("不同點 < 7 的藍對藍可安全觸發", len(m2) == 1 and m2[0][0] == 2 and m2[0][1] == 4)
    # 3. 滿藍對滿藍換位成功（b 仍滿、r 變藍）→ TriggerWatch 算成功不暫停
    tw = B.TriggerWatch()
    tw.record(4, 5, 0.0, both_charged=True)
    b3 = {i: ("warp", 7, None) for i in range(15)}
    b3[4] = ("boulder", 7, "charged")   # 50% 換位後 4 仍是滿藍
    b3[5] = ("boulder", 7, "blue")      # 5 已放電
    out1 = tw.check(b3, FRESH, 0.5)
    check("滿藍對滿藍換位放電不算沒反應", out1 == [] and tw.fails.get(4, 0) == 0)
    # 兩顆都仍滿藍才算沒反應
    b4 = dict(b3)
    b4[5] = ("boulder", 7, "charged")
    tw.record(4, 5, 1.0, both_charged=True)
    tw.check(b4, FRESH, 1.5)
    tw.record(4, 5, 2.0, both_charged=True)
    out2 = tw.check(b4, FRESH, 2.5)
    check("兩顆滿藍都沒放電才算沉默暫停", out2 == [(4, 5)] and {4, 5} <= tw.banned())


    # 4. 剛放電的藍（在 trig_at 裡）仍可作為下一輪其他滿藍的目標，且 Boss 期間來源冷卻縮為 BOSS_TRIGGER_COOLDOWN
    import numpy as np
    wb = B.WaveBossTracker()
    wb.wave_state, wb.boss_out, wb.boss_seen = "boss", True, 10.0
    img = np.zeros((960, 540, 3), np.uint8)
    old_field, old_drag = B.field, B.c.drag_cell
    drags = []
    B.field = lambda im, **k: (True, False, False)
    B.c.drag_cell = lambda a, c_, ms=250: drags.append((a, c_))
    try:
        # Tick 1：格 4 (滿7) → 格 5 (滿7)
        b5 = {i: ("warp", 7, None) for i in range(15)}
        b5[4] = ("boulder", 7, "charged")
        b5[5] = ("boulder", 7, "charged")
        b5[6] = ("boulder", 7, "charged")
        wb.trigger_boulders(img, b5, FRESH, {}, 10.0, hold=False, boss_wave=True, keep=5, blue_only=True)
        check("Tick 1 放 1 對 (4→5)", drags == [(4, 5)])
        # Tick 2（0.1s 後）：格 4 已放電成未充滿藍，格 6 仍滿電 → 格 6 立刻拖到剛放電的格 4（不被 trig_at 擋掉）
        b5[4] = ("boulder", 7, "blue")
        wb.trigger_boulders(img, b5, FRESH, {}, 10.1, hold=False, boss_wave=True, keep=5, blue_only=True)
        check("剛放電格不被 trig_at 擋目標，剩餘滿藍立刻連發", len(drags) == 2 and drags[1] == (5, 4) or len(drags) == 3)
        # 滿藍對滿藍換位留在格 4：過 BOSS_TRIGGER_COOLDOWN (0.35s) 後即可再發，不必等 1.0s
        drags.clear()
        b5[4] = ("boulder", 7, "charged")
        b5[5] = ("boulder", 7, "blue")
        b5[6] = ("boulder", 7, "blue")
        wb.trigger_boulders(img, b5, FRESH, {}, 10.4, hold=False, boss_wave=True, keep=5, blue_only=True)
        check("Boss 期間過 0.35s 冷卻即可再放（不必等 1 秒）", len(drags) == 1 and drags[0][0] == 4)
    finally:
        B.field, B.c.drag_cell = old_field, old_drag


if __name__ == "__main__":
    for f in (t_two_fails_ban, t_success_resets, t_swap_is_success, t_stale_ignored, t_not_seen_waits,
              t_expired_banned_dict_ignored, t_high_pip_blue_first,
              t_boss_instant_burst, t_layout_logic_fixes, t_blue_only_maintenance):
        f()
    print("全部通過")
