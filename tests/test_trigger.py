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
    B.card_bonus = lambda im: 3      # 前期（<45 回合）Boss：露頭直接全灌，不需等扭曲圈
    B.boss_info = lambda im, **k: (1, False, False)
    B.wave_banner = lambda im: False
    try:
        # 1. 王還沒出來（top/bottom 很低，只有 warp 光圈雜訊）→ 即使過了 1 秒也不空放
        B.path_zones = lambda im: {"top": 150, "bottom": 100, "warp": 1800, "left": 800, "band": 400, "exit": 200}
        wb.step(img, b, FRESH, {}, now=10.2)
        check("王未出場前不因扭曲區光圈空放", len(drags) == 0 and not wb.boss_out)
        # 1b. 左下傳送門剛冒頭無敵／空轉特效（bottom=552 < BOSS_SPAWN_PX=800）→ 不提前把前幾發打空（修 91 回合被獅子吼）
        B.path_zones = lambda im: {"top": 295, "bottom": 552, "warp": 617, "own_left": 906, "left": 1200, "band": 412, "exit": 176}
        wb.step(img, b, FRESH, {}, now=10.25)
        check("傳送門剛冒頭無敵幀（bot=552）不提前把子彈打空", len(drags) == 0 and not wb.boss_out)
        # 2. 王剛在左下出生點現身（bottom >= BOSS_SPAWN_PX），不等進扭曲立刻全灌 3 顆
        B.path_zones = lambda im: {"top": 180, "bottom": 1300, "warp": 200, "left": 1500, "band": 400, "exit": 200}
        wb.step(img, b, FRESH, {}, now=10.3)
        check("王剛露頭立刻全灌所有充滿巨石", wb.boss_out and [d[0] for d in drags] == [1, 2, 3])
        # 3. plan_boulders_all 同星紅優先打 fresh（確認未換位跳走）的紅格，非 fresh 閃光紅作為次選
        b_fr = {0: ("boulder", 7, "red"), 2: ("boulder", 7, "red"), 5: ("boulder", 7, "charged")}
        m_fr = B.plan_boulders_all(b_fr, fresh_dst={2, 5})
        check("同星紅巨石優先打當幀清晰（fresh）紅格，避開剛換位格", m_fr and m_fr[0][1] == 2)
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
        # 滿藍對滿藍換位留在格 4：過 BOSS_TRIGGER_COOLDOWN (0.45s > TRIG_CHECK 0.40s) 後即可再發，不必等 1.0s
        drags.clear()
        b5[4] = ("boulder", 7, "charged")
        b5[5] = ("boulder", 7, "blue")
        b5[6] = ("boulder", 7, "blue")
        wb.trigger_boulders(img, b5, FRESH, {}, 10.0 + B.BOSS_TRIGGER_COOLDOWN + 0.05,
                            hold=False, boss_wave=True, keep=5, blue_only=True)
        check("Boss 期間冷卻大於 TRIG_CHECK 且 0.45s 即可再放",
              B.BOSS_TRIGGER_COOLDOWN > B.TRIG_CHECK and len(drags) == 1 and drags[0][0] == 4)
    finally:
        B.field, B.c.drag_cell = old_field, old_drag


def t_stable_anti_leak_and_red_protection():
    """驗證持久穩定機制：動態留藍不鎖死、快漏怪解除保留、紅巨石閃光仍可連發、配對封鎖不鎖唯一紅、保護最後紅巨石。"""
    import numpy as np
    wb = B.WaveBossTracker()
    img = np.zeros((960, 540, 3), np.uint8)
    old_field, old_drag = B.field, B.c.drag_cell
    drags = []
    B.c.drag_cell = lambda a, c_, ms=250: drags.append((a, c_))
    try:
        # 1. 盤面只有 5 藍 7 紅，pre 回合 keep=4 → 動態留 4 顆、仍放 1 顆清怪不鎖死（多留 1 顆滿藍給王）
        b = {i: ("warp", 7, None) for i in range(15)}
        for i in (1, 2, 5, 6, 9, 12, 14):
            b[i] = ("boulder", 7, "red")
        for i in (4, 7, 8, 11, 13):
            b[i] = ("boulder", 7, "charged")
        B.field = lambda im, **k: (True, True, False)
        wb.trigger_boulders(img, b, FRESH, {}, 10.0, hold=True, boss_wave=False, keep=4)
        check("5 藍留 4 時動態保留 4 顆、仍放 1 顆清怪", len(drags) == 1)

        # 2. pre 回合真快漏怪（leaking=True）時單輪放 1 顆破保留清場（7 星紅一發秒 7 隻），絕不把留給王的 5 顆全放光
        drags.clear()
        wb.trig_at.clear()
        B.field = lambda im, **k: (True, True, True)
        wb.trigger_boulders(img, b, FRESH, {}, 20.0, hold=True, boss_wave=False, keep=4)
        check("pre 回合快漏怪破保留放 1 顆清場而不放光王波彈藥", len(drags) == 1)
        # 2b. 拖完約 0.4 秒畫面才看得到結果：0.6 秒內不補第二發（第 15 回合騎士前瞎打兩發，會害騎士出生時滿藍不夠）
        t_shot = wb.last_trig
        wb.trigger_boulders(img, b, FRESH, {}, t_shot + 0.3, hold=True, boss_wave=False, keep=4)
        check("漏怪急救：0.3 秒後還看不到結果，不瞎打第二發", len(drags) == 1)
        wb.trigger_boulders(img, b, FRESH, {}, t_shot + 0.65, hold=True, boss_wave=False, keep=4)
        check("漏怪急救：0.65 秒後怪還在，立刻補一發", len(drags) == 2)
        wb.is_late = True
        wb.trigger_boulders(img, b, FRESH, {}, wb.last_trig + 0.15, hold=True, boss_wave=False, keep=4)
        check("45 回合後怪又多又快：漏怪急救維持每輪補一發", len(drags) == 3)
        wb.is_late = False

        # 3. 唯一紅巨石（格 6）開火粉紅閃光暫時不在 fresh，仍可透過 seen 記憶被其他滿藍連續觸發
        drags.clear()
        wb.trig_at.clear()
        b_one_red = {i: ("boulder", 7, "charged") for i in range(15)}
        b_one_red[6] = ("boulder", 7, "red")
        wb.trigger_boulders(img, b_one_red, FRESH - {6}, {}, 30.0, hold=False, boss_wave=True, keep=4)
        check("紅巨石開火閃光（非 fresh）仍可作為目標連發", len(drags) == 1 and drags[0][1] == 6)

        # 4. TriggerWatch 配對封鎖 (0, 6) 後，格 1 仍可打到唯一紅巨石格 6（不封死整顆紅）
        drags.clear()
        wb.trig_at.clear()
        wb.tw.ban[(0, 6)] = 40.0
        wb.trigger_boulders(img, b_one_red, FRESH, {}, 35.0, hold=False, boss_wave=True, keep=4)
        check("配對封鎖 (0,6) 不會封死唯一紅巨石格 6", len(drags) == 1 and drags[0][0] != 0 and drags[0][1] == 6)
    finally:
        B.field, B.c.drag_cell = old_field, old_drag

    # 5. 排版期場上紅巨石 ≤ 2 顆時，魔劍／分解／合成都保護紅巨石不清除
    B.apply_deck("巨扭")
    b_p = {i: ("boulder", 5, "blue") if B.WANT[i].startswith("boulder") else ("warp", 5, None) for i in range(15)}
    b_p[0] = ("boulder", 5, "red")   # 落在扭曲格 0 的唯一紅巨石
    b_p[3] = ("boulder", 5, "red")   # 落在扭曲格 3 的第 2 顆紅巨石
    keepers, fodder, _ = B.split_board(b_p)
    check("場上 ≤ 2 顆紅巨石時不魔劍清除", B.pick_sword_victim(b_p, fodder, keepers, fodder) is None)
    check("場上 ≤ 2 顆紅巨石時不分解", B.pick_decompose(b_p, fodder, keepers, fodder) is None)
    check("場上 ≤ 2 顆紅巨石時不合成", B.plan_merge(b_p, fodder) is None)

    # 6. 快速開新局（wave <= 3）自動清除上場殘留的 is_late 與 boss_count
    wb2 = B.WaveBossTracker()
    wb2.is_late, wb2.boss_count = True, 20
    old_cb, old_bi, old_wn, old_lm = B.card_bonus, B.boss_info, B.wave_number, B.late_mode
    B.card_bonus = lambda im: 1
    B.boss_info = lambda im, **k: (0, False, False)
    B.wave_number = lambda im: 1
    B.late_mode = lambda im: False
    try:
        wb2.update_wave(img, 50.0)
        check("快速開新局（回合 1）自動重置 is_late 與 boss_count", not wb2.is_late and wb2.boss_count == 0)
    finally:
        B.card_bonus, B.boss_info, B.wave_number, B.late_mode = old_cb, old_bi, old_wn, old_lm


def t_no_shot_at_just_swapped_red():
    """剛打過的紅巨石可能已經換成同點數的藍，畫面還沒換過來時不拿同點數的滿藍再打（會變成合成，2026-12-23 實戰）。"""
    import numpy as np
    img = np.zeros((960, 540, 3), np.uint8)
    old_field, old_drag = B.field, B.c.drag_cell
    drags = []
    B.c.drag_cell = lambda a, c_, ms=250: drags.append((a, c_))
    B.field = lambda im, **k: (True, True, False)

    def second(dt, src, other, fresh=FRESH, single_red=False):
        """第 0 格（2 點滿藍）打第 14 格（唯一的紅），dt 秒後第 0 格讀成 src、另一顆藍（第 1 格）讀成 other：回傳有沒有再打。"""
        wb = B.WaveBossTracker()
        b = {i: ("warp", 1, None) for i in range(15)}
        b[0], b[1], b[14] = ("boulder", 2, "charged"), ("boulder", other[1], "blue"), ("boulder", 1, "red")
        drags.clear()
        wb.trigger_boulders(img, b, FRESH, {}, 10.0, hold=False, boss_wave=False, keep=2, single_red=single_red)
        assert drags == [(0, 14)], drags
        t = wb.last_trig
        b[0], b[1] = src, other
        drags.clear()
        wb.trigger_boulders(img, b, fresh, {}, t + dt, hold=False, boss_wave=False, keep=2, single_red=single_red)
        return drags == [(1, 14)]

    full, used, two, three = ("boulder", 2, "charged"), ("boulder", 2, "blue"), ("boulder", 2, "charged"), ("boulder", 3, "charged")
    try:
        check("剛打過的紅、來源還看不出結果：同點數的滿藍先不打（可能已換位，會合掉）", not second(0.25, full, two))
        check("來源變空格／看不懂（正在換位）也先不打", not second(0.25, ("empty", 0, None), two) and not second(0.25, used, two, FRESH - {0}))
        check("看到來源已經放電（沒換位）：立刻接著打", second(0.25, used, two))
        check("點數不同不會合成：立刻接著打", second(0.25, full, three))
        check("過了 0.6 秒還看不出來就照打，不卡住", second(0.65, full, two))

        # 剛被打的紅格讀成「充滿的藍」：來源那顆飛過去的動畫，不能拿它去打別顆紅（會合掉）
        def from_hit_cell(dt, boss):
            wb = B.WaveBossTracker()
            b = {i: ("warp", 1, None) for i in range(15)}
            b[0], b[13] = ("boulder", 1, "charged"), ("boulder", 1, "red")
            drags.clear()
            wb.trigger_boulders(img, b, FRESH, {}, 10.0, hold=False, boss_wave=False, keep=2)
            assert drags == [(0, 13)], drags
            t = wb.last_trig
            b[0], b[13], b[2] = ("empty", 0, None), ("boulder", 1, "charged"), ("boulder", 1, "red")
            wb.boss_out = True
            drags.clear()
            wb.trigger_boulders(img, b, FRESH, {}, t + dt, hold=False, boss_wave=boss, keep=2)
            return drags == [(13, 2)]

        check("剛被打的紅格讀成充滿的藍（飛行動畫）：不拿它去打別顆紅", not from_hit_cell(0.2, True) and not from_hit_cell(0.5, False))
        check("過了 0.6 秒還是充滿的藍：真的是一顆滿藍，照打", from_hit_cell(0.65, True))
    finally:
        B.field, B.c.drag_cell = old_field, old_drag


def t_knight_keeps_five():
    """第 14 回合：6 顆滿藍只放 1 顆清小怪、留 5 顆等騎士；不到 5 顆就全留，怪快漏了才放。其他 boss 前、45 回合後照舊。
    以前 5 顆只留 4 顆：2026-12-23 連線五顆剛一起充滿就放掉一顆，5 秒後騎士出生差 3930 血沒打死，整盤被換掉。"""
    import numpy as np
    img = np.zeros((960, 540, 3), np.uint8)
    old_field, old_drag = B.field, B.c.drag_cell
    drags = []
    B.c.drag_cell = lambda a, c_, ms=250: drags.append((a, c_))
    B.field = lambda im, **k: (True, True, False)

    def shots(blues, keep, **state):
        wb = B.WaveBossTracker()
        for k, v in state.items():
            setattr(wb, k, v)
        b = {i: ("warp", 1, None) for i in range(15)}
        b.update({i: ("boulder", 1, "red") for i in range(5)})
        b.update({i: ("boulder", 3, "charged") for i in range(5, 5 + blues)})
        drags.clear()
        wb.trigger_boulders(img, b, FRESH, {}, 10.0, hold=True, boss_wave=False, keep=keep)
        return len(drags)

    try:
        check("騎士前 6 顆滿藍：留 5 放 1", shots(6, B.BOSS_KEEP_KNIGHT, knight_next=True) == 1)
        check("騎士前 5 顆滿藍：全留", shots(5, B.BOSS_KEEP_KNIGHT, knight_next=True) == 0)
        check("騎士前只有 3 顆滿藍：也全留", shots(3, B.BOSS_KEEP_KNIGHT, knight_next=True) == 0)
        B.field = lambda im, **k: (True, True, True)
        check("騎士前 5 顆滿藍、怪快漏了：放 1 顆救", shots(5, B.BOSS_KEEP_KNIGHT, knight_next=True) == 1)
        B.field = lambda im, **k: (True, True, False)
        check("一般 boss 前 2 顆滿藍：留 1 放 1（照舊）", shots(2, B.BOSS_KEEP_CHARGED) == 1)
        check("騎士前 8 顆滿藍：留 5 放 3", shots(8, B.BOSS_KEEP_KNIGHT, knight_next=True) == 3)
        check("一般 boss 前 6 顆滿藍：留 2 放 4（照舊）", shots(6, B.BOSS_KEEP_CHARGED) == 4)
        check("45 回合後 6 顆滿藍：至少放 2 顆清小怪（照舊）", shots(6, B.BOSS_KEEP_LATE, knight_next=True, is_late=True) == 2)
    finally:
        B.field, B.c.drag_cell = old_field, old_drag


def t_knight_shots_that_recharge():
    """第 14 回合：騎士出生前充得回來的滿藍先打怪，不算在留的裡面；快出生時照舊只放多出來的。
    剛充滿那一兩張 1 點會讀成 7 點，要照充電中讀到的點數算（2026-12-23 連線）。"""
    import numpy as np
    img = np.zeros((960, 540, 3), np.uint8)
    old_field, old_drag = B.field, B.c.drag_cell
    old_rd = B.card_bonus, B.boss_info, B.wave_number, B.late_mode
    drags = []
    B.c.drag_cell = lambda a, c_, ms=250: drags.append((a, c_))
    B.field = lambda im, **k: (True, True, False)

    def shots(pips, since, before=None, keep=B.BOSS_KEEP_KNIGHT, charge=15.0, **state):
        """第 5 格起依序是這些點數的滿藍，第 14 回合已經過了 since 秒：回傳打了哪幾格。
        before = 充電時讀到的點數；charge = 這個帳號量到 1 點充滿要幾秒（None = 還沒量到）。"""
        wb = B.WaveBossTracker()
        wb.knight_next = True
        wb.charge_log.extend([charge] * 5 if charge else [])
        for k, v in state.items():
            setattr(wb, k, v)
        b = {i: ("warp", 1, None) for i in range(15)}
        b.update({i: ("boulder", 7, "red") for i in range(5)})
        if before:
            wb.trigger_boulders(img, {**b, **{5 + k: ("boulder", p, "blue") for k, p in enumerate(before)}}, FRESH, {},
                                5.0, hold=False, boss_wave=False, keep=2)
        b.update({5 + k: ("boulder", p, "charged") for k, p in enumerate(pips)})
        wb.pre_at = state.get("pre_at", 10.0)
        drags.clear()
        wb.trigger_boulders(img, b, FRESH, {}, 10.0 + since, hold=True, boss_wave=False, keep=keep)
        return sorted(a for a, _ in drags)

    try:
        check("過了 8 秒：2 點要 7.5 秒，充得回來，三顆都先打；1 點要 15 秒，留著", shots((2, 2, 2, 1, 1), 8.0) == [5, 6, 7])
        check("過了 13 秒：2 點充不回來了，全留", shots((2, 2, 2, 1, 1), 13.0) == [])
        check("過了 13 秒、有 6 顆：只放多出來的 1 顆", len(shots((2, 2, 2, 1, 1, 1), 13.0)) == 1)
        check("過了 13 秒：7 點只要 2 秒，照打；其他留著", shots((7, 7, 2, 1, 1), 13.0) == [5, 6])
        check("過了 18 秒：7 點也不打了，全留", shots((7, 7, 7, 7, 7), 18.0) == [])
        check("剛充滿讀成 7 點，充電時讀到的是 1 點：不當成充得回來", shots((7, 7, 2, 1, 1), 8.0, before=(1, 7, 2, 1, 1)) == [6, 7])
        check("沒看到第 14 回合開頭（半路才開跑）：只放多出來的", len(shots((2, 2, 2, 1, 1, 1), 8.0, pre_at=None)) == 1)
        check("騎士前剛開始：1 點也充得回來，五顆都先打", len(shots((1,) * 5, 2.0)) == 5)
        check("一般 boss 前剛開始：照舊留 2 放 3", len(shots((1,) * 5, 2.0, keep=B.BOSS_KEEP_CHARGED, knight_next=False)) == 3)
        check("充得慢的帳號（1 點 21 秒）：騎士前剛開始，1 點就充不回來，全留", shots((1,) * 5, 2.0, charge=21.0) == [])
        check("充得慢的帳號：過了 6 秒，2 點要 10.5 秒，充得回來", shots((2, 2, 2, 1, 1), 6.0, charge=21.0) == [5, 6, 7])
        check("充得慢的帳號：過了 10 秒，2 點就來不及了", shots((2, 2, 2, 1, 1), 10.0, charge=21.0) == [])
        check("還沒量到：當成充得慢的", shots((1,) * 5, 2.0, charge=None) == [])

        B.card_bonus, B.boss_info, B.late_mode = lambda im: 1, lambda im, **k: (0, False, False), lambda im: False
        for first, want in ((13, 101.0), (14, None)):
            wb, t = B.WaveBossTracker(), 100.0
            for w in (first, first, 14, 14):
                B.wave_number = lambda im, w=w: w
                wb.update_wave(img, t)
                t += 0.5 if w == 13 else 0.25
            check(f"從第 {first} 回合開始看：第 14 回合的開頭{'記得到' if want else '不亂猜'}",
                  wb.wave_state == "pre" and (abs((wb.pre_at or 0.0) - want) < 0.5 if want else wb.pre_at is None))
    finally:
        B.field, B.c.drag_cell = old_field, old_drag
        B.card_bonus, B.boss_info, B.wave_number, B.late_mode = old_rd


def t_learns_charge_time():
    """藍巨石充多快看階級（實測階級 9：1 點 21 秒、階級 12：15 秒）：自己從盤面量，量到 5 次才用。"""
    def run(charge, secs, tick=0.35, hit=None, flicker=()):
        """15 格藍巨石（1、2、7 點各 5 格）一充滿就放電，跑 secs 秒；hit = 這一秒隊友把每格都打高 1 點；
        flicker = 這幾秒整盤閃成充滿（特效）。"""
        wb, t, pip = B.WaveBossTracker(), 0.0, {i: (1, 2, 7)[i % 3] for i in range(15)}
        since = {i: 0.0 for i in range(15)}
        while t < secs:
            if hit is not None and t >= hit:
                pip, hit = {i: min(7, p + 1) for i, p in pip.items()}, None
            full = {i for i, p in pip.items() if t - since[i] >= charge / p}
            seen = full | (set(range(15)) if any(abs(t - f) < tick / 2 for f in flicker) else set())
            wb._true_pips({i: ("boulder", p, "charged" if i in seen else "blue") for i, p in pip.items()}, set(range(15)), t)
            since.update({i: t for i in full})
            t += tick
        return wb

    for charge in (15.0, 21.0):
        wb = run(charge, 60)
        check(f"1 點充滿 {charge:.0f} 秒的帳號：量到 {wb.charge_sec():.1f} 秒", abs(wb.charge_sec() - charge) <= 1.5)
        wb = run(charge, 90, hit=10.0, flicker=(5.0, 33.0))
        check(f"中間被隊友打高、閃兩次特效：還是量到 {wb.charge_sec():.1f} 秒", abs(wb.charge_sec() - charge) <= 1.5)
    wb = run(15.0, 6)
    check("還沒充滿過幾次：先當成充得慢的", len(wb.charge_log) < 5 and wb.charge_sec() == B.CHARGE_SEC)
    wb = run(15.0, 60)
    wb.reset_match()
    check("換下一場：量到的留著（同一個帳號不會變），每格的計時清掉", abs(wb.charge_sec() - 15.0) <= 1.5 and not wb.blue_at)


def t_single_red_anchor_tracking():
    """驗證維持期單紅固定目標：
    1. 多紅多藍時每輪只打同一顆紅，其餘紅巨石完全不動；
    2. 50% 換位時自動追蹤該紅巨石到原藍格，絕不改打其他紅；
    3. 畫面還沒反映換位／閃光 unknown 時短等不亂換目標；
    4. 單紅被轉掉（變藍）或被沉默封鎖時自動切到下一顆紅不卡死；
    5. 小怪扭曲波節流 MINION_WARP_GAP，但快漏怪與 Boss 波不節流。"""
    import numpy as np
    wb = B.WaveBossTracker()
    img = np.zeros((960, 540, 3), np.uint8)
    old_field, old_drag = B.field, B.c.drag_cell
    drags = []
    B.c.drag_cell = lambda a, c_, ms=250: drags.append((a, c_))
    try:
        # 盤面：4 顆 7 星紅（6, 8, 9, 12）＋ 4 顆 7 星滿藍（1, 2, 13, 14）
        b = {i: ("warp", 7, None) for i in range(15)}
        for i in (6, 8, 9, 12):
            b[i] = ("boulder", 7, "red")
        for i in (1, 2, 13, 14):
            b[i] = ("boulder", 7, "charged")
        B.field = lambda im, **k: (True, True, False)

        # 1. Boss 波第 1 發：只打 1 顆紅（格 6），絕不同時打 8, 9, 12
        wb.wave_state, wb.boss_out, wb.boss_seen = "boss", True, 10.0
        wb.trigger_boulders(img, b, FRESH, {}, 10.0, hold=False, boss_wave=True, keep=4, single_red=True)
        check("單紅模式每輪只打 1 顆紅巨石（格 6）", drags == [(1, 6)] and wb.anchor_red == 6 and wb.anchor_pending)

        # 2. 0.08s 後畫面還沒反映換位（格 1 還是滿藍、格 6 還是紅）→ 短等不亂碰其他紅
        wb.trigger_boulders(img, b, FRESH, {}, 10.08, hold=False, boss_wave=True, keep=4, single_red=True)
        check("換位還沒反映前短等，不亂動其他紅巨石", len(drags) == 1 and wb.anchor_pending)

        # 3. 0.14s 後 50% 換位完成（格 1 變紅、格 6 變藍）→ 立刻追蹤到格 1 連發第 2 發，8/9/12 仍不動
        b[1] = ("boulder", 7, "red")
        b[6] = ("boulder", 7, "blue")
        wb.trigger_boulders(img, b, FRESH, {}, 10.14, hold=False, boss_wave=True, keep=4, single_red=True)
        check("50% 換位後追蹤到原藍格（格 1）連發，不動 8/9/12",
              len(drags) == 2 and drags[1] == (2, 1) and wb.anchor_red == 1)

        # 4. 換位往大格號跑（格 14 換到格 1）：格 1 變藍、格 14 變紅 → 仍追蹤格 14，不會回頭去碰格 8
        b[2] = ("boulder", 7, "blue")
        wb.trigger_boulders(img, b, FRESH, {}, 10.28, hold=False, boss_wave=True, keep=4, single_red=True)
        check("未換位且藍已放電：繼續打格 1", len(drags) == 3 and drags[2] == (13, 1))
        b[13] = ("boulder", 7, "red")
        b[1] = ("boulder", 7, "blue")
        wb.trigger_boulders(img, b, FRESH, {}, 10.42, hold=False, boss_wave=True, keep=4, single_red=True)
        check("換位到大格號（格 13）仍繼續追蹤格 13，不碰 8/9/12",
              len(drags) == 4 and drags[3] == (14, 13) and all(r not in (8, 9, 12) for _, r in drags))

        # 5. 鎖定紅（格 13）被暗殺轉成藍巨石 → 自動改選下一顆紅（格 8），仍不動 9/12
        b[13] = ("boulder", 7, "blue")
        b[14] = ("boulder", 7, "blue")
        b[1] = ("boulder", 7, "charged")
        wb.trig_at.clear()
        wb.trigger_boulders(img, b, FRESH, {}, 12.0, hold=False, boss_wave=True, keep=4, single_red=True)
        check("鎖定紅消失後自動切到下一顆紅（格 8）", len(drags) == 5 and drags[4] == (1, 8) and wb.anchor_red == 8)

        # 6. 小怪扭曲波：MINION_WARP_GAP 內節流不連發，快漏怪（leaking=True）立刻解除節流
        drags.clear()
        wb.wave_state, wb.boss_out = "minion", False
        wb.anchor_pair = None
        wb.anchor_red = 8
        wb.last_trig = 20.0
        wb.trig_at.clear()
        b[1] = ("boulder", 7, "charged")
        B.field = lambda im, **k: (True, True, False)
        wb.trigger_boulders(img, b, FRESH, {}, 20.2, hold=False, boss_wave=False, keep=4, single_red=True)
        check("小怪扭曲波未滿 MINION_WARP_GAP 時節流不發", len(drags) == 0)
        B.field = lambda im, **k: (True, True, True)
        wb.trigger_boulders(img, b, FRESH, {}, 20.25, hold=False, boss_wave=False, keep=4, single_red=True)
        check("小怪快漏怪（leaking=True）立刻突破節流保命", len(drags) == 1 and drags[0] == (1, 8))
    finally:
        B.field, B.c.drag_cell = old_field, old_drag


def t_wave111_and_boss_warp_reserve():
    """驗證 111+ 回合（+4/+12 與單雙回合備援）及 45+ 雙王扭曲留砲：
    1. card_bonus 回傳 4 / 12 時正確切換 pre / boss；
    2. card_bonus 回傳 None（例如未來超高回合出現新數字）時，45+ 依回合數奇偶切換 boss / pre 不卡死；
    3. 45+ 雙王剛出生在傳送門（in_warp=False、< BOSS_WARP_WAIT）保留 BOSS_WARP_RESERVE 顆滿藍，
       一進扭曲圈（in_warp=True）立刻全放秒王。"""
    import numpy as np
    img = np.zeros((960, 540, 3), np.uint8)
    wb = B.WaveBossTracker()
    old_cb, old_bi, old_wn, old_lm = B.card_bonus, B.boss_info, B.wave_number, B.late_mode
    old_pz, old_field, old_drag = B.path_zones, B.field, B.c.drag_cell
    drags = []
    B.c.drag_cell = lambda a, c_, ms=250: drags.append((a, c_))
    B.boss_info = lambda im, **k: (3, False, False)
    B.late_mode = lambda im: True
    B.path_zones = lambda im: {"top": 100, "bottom": 100, "warp": 100, "left": 100, "band": 100, "exit": 100}
    try:
        # 1. Wave 144 (+4) → pre；Wave 145 (+12) → boss
        B.card_bonus = lambda im: 4
        B.wave_number = lambda im: 144
        wb.update_wave(img, 10.0)
        wb.update_wave(img, 10.2)
        check("111+ 回合 +4 正確進入 pre 留藍", wb.wave_state == "pre" and wb.is_late)
        B.card_bonus = lambda im: 12
        B.wave_number = lambda im: 145
        wb.update_wave(img, 11.0)
        check("111+ 回合 +12 立刻切換 boss 等王出場", wb.wave_state == "boss" and not wb.boss_out)

        # 2. card_bonus=None 時（例如未來 +24）仍靠 45+ 回合單雙數正確切換 pre / boss
        B.card_bonus = lambda im: None
        B.wave_number = lambda im: 146
        wb.update_wave(img, 20.0)
        wb.update_wave(img, 20.2)
        check("cb=None 時 45+ 偶數回合（146）備援切換回 pre", wb.wave_state == "pre")
        B.wave_number = lambda im: 147
        wb.update_wave(img, 21.0)
        check("cb=None 時 45+ 奇數回合（147）備援切換回 boss", wb.wave_state == "boss" and not wb.boss_out)

        # 3. 500+ / 4500+ 回合卡片倍率變化（502=+6 偶數波、503=+18 奇數波、4501=+30、4502=+10）：
        #    45+ 一律以回合單雙數判定，絕不把 502 回合的 +6 誤判成 boss 波！
        B.card_bonus = lambda im: 6
        B.wave_number = lambda im: 502
        wb.update_wave(img, 24.0)
        wb.update_wave(img, 24.2)
        check("502 回合（x3 倍率偶數波 +6）正確判成 pre 而非 boss", wb.wave_state == "pre")
        # 502 回合單幀遮住回合數（wave_number=None）而卡片仍讀到 +6：max_wave>500 鎖定不誤切 boss
        B.wave_number = lambda im: None
        wb.update_wave(img, 24.4)
        check("502 回合單幀遮字（wave=None、cb=6）仍穩留 pre 不誤切 boss", wb.wave_state == "pre")
        B.card_bonus = lambda im: None   # +18
        B.wave_number = lambda im: 503
        wb.update_wave(img, 25.0)
        check("503 回合（x3 倍率奇數波 +18）立刻切換 boss", wb.wave_state == "boss" and not wb.boss_out)
        B.wave_number = lambda im: 4502  # +10
        wb.update_wave(img, 26.0)
        wb.update_wave(img, 26.2)
        check("4502 回合（x5 倍率偶數波 +10）正確判成 pre", wb.wave_state == "pre")
        B.wave_number = lambda im: 4501  # +30
        wb.update_wave(img, 27.0)
        check("4501 回合（x5 倍率奇數波 +30）立刻切換 boss", wb.wave_state == "boss" and not wb.boss_out)

        # 4. 45+ 雙王永續定頻連射：每 BOSS_SHOT_SETTLE (0.35s) 射 1 發，6 顆藍 × 0.35s = 2.10s > 2.0s 充能，永遠不斷火
        old_rows = list(B.c.ROWS_Y)
        B.c.force_layout("coop")
        try:
            wb.boss_out, wb.boss_seen, wb.boss_fired_at = True, 30.0, 0.0
            b = {i: ("boulder", 7, "red") for i in range(15)}
            for i in (1, 2, 4, 5):
                b[i] = ("boulder", 7, "charged")
            B.path_zones = lambda im: {"top": 100, "bottom": 2500, "warp": 650, "left": 2600, "band": 100, "exit": 100}
            B.field = lambda im, **k: (True, False, False)
            wb.trigger_boulders(img, b, FRESH, {}, 30.05, hold=False, boss_wave=True, keep=4)
            check("45+ 王剛露頭第 1 輪先射 1 發（永續定頻不斷火）",
                  B.BOSS_LATE_BURST_CAP == 1 and len(drags) == 1)
            # 0.15s 後仍在 BOSS_SHOT_SETTLE 內：暫停出招留彈
            wb.trigger_boulders(img, b, FRESH, {}, 30.20, hold=False, boss_wave=True, keep=4)
            check("連射間隔內（0.15s < BOSS_SHOT_SETTLE）暫時保留剩餘滿藍", len(drags) == 1)
            # 0.35s 後達 BOSS_SHOT_SETTLE：立刻補射下 1 發（進扭曲圈秒王）
            wb.trigger_boulders(img, b, FRESH, {}, 30.41, hold=False, boss_wave=True, keep=4)
            check("滿 BOSS_SHOT_SETTLE 後立刻補射第 2 輪 1 發（進圈零斷火）", len(drags) == 2)
        finally:
            B.c.ROWS_Y[:] = old_rows
    finally:
        B.card_bonus, B.boss_info, B.wave_number, B.late_mode = old_cb, old_bi, old_wn, old_lm
        B.path_zones, B.field, B.c.drag_cell = old_pz, old_field, old_drag


def t_five_digit_wave_support():
    """驗證五位數回合（10000–99999）：
    1. wave_number 能正確讀出往左延伸到 x=173 的 5 位數（如 12345）且不受右側圓點干擾；
    2. 5 位數回合圓點位移（boss_info 回 white=0、late_mode=False）時，+4 仍能正確進入 pre 留藍；
    3. 5 位數回合單幀 OCR 誤讀 <= 3 不會誤觸發 reset_match()。"""
    import os
    import numpy as np
    from PIL import Image
    img = np.zeros((960, 540, 3), np.uint8)
    T = np.load(os.path.join(B.BOSS_DIR, "wave_digits.npy"))
    # 把 5 位數 "12345" 畫在 x=173..238（比原本 185 還左邊），並在 x=258 放一顆白色進度圓點
    digits = [1, 2, 3, 4, 5]
    x = 173
    for d in digits:
        patch = (np.asarray(Image.fromarray((T[d] * 255).astype(np.uint8)).resize((10, 16), Image.BILINEAR)) > 127)
        img[25:41, x:x + 10][patch] = 255
        x += 13
    # 右側相距 20+ px 放一顆 13x14 白色圓點（模擬進度圓點）
    img[24:38, 260:273] = 255
    B._WAVE_LAST[:] = [None, None, None]
    check("wave_number 正確讀取往左延伸的五位數 12345 且忽略右側圓點", B.wave_number(img) == 12345)

    # 2. 五位數回合即使 late_mode=False 且 boss_info white=0，靠 cb=4 / wave_no=10000 仍進 pre 留藍
    wb = B.WaveBossTracker()
    old_cb, old_bi, old_wn, old_lm = B.card_bonus, B.boss_info, B.wave_number, B.late_mode
    old_pz = B.path_zones
    B.boss_info = lambda im, **k: (0, False, False)
    B.late_mode = lambda im: False
    B.path_zones = lambda im: {"top": 100, "bottom": 100, "warp": 100, "left": 100, "band": 100, "exit": 100}
    try:
        B.card_bonus = lambda im: 4
        B.wave_number = lambda im: 10000
        wb.update_wave(img, 10.0)
        wb.update_wave(img, 10.2)
        check("五位數回合（10000）圓點失效時仍正確鎖定 is_late 並進 pre 留藍", wb.is_late and wb.wave_state == "pre")

        # 3. 五位數回合中單幀 OCR 誤讀成 1（且 cb=12）絕不誤重置
        B.card_bonus = lambda im: 12
        B.wave_number = lambda im: 1
        wb.update_wave(img, 11.0)
        check("五位數回合（cb=12）單幀誤讀 wave=1 不會誤觸發 reset_match", wb.is_late and wb.wave_state == "boss")

        # 就算 cb=None，20 FPS 下短暫連 3 幀（0.15 秒）誤讀 wave=1 也不會誤重置（須持續 ≥1.5 秒且非 late_mode）
        B.card_bonus = lambda im: None
        wb.update_wave(img, 12.0)
        wb.update_wave(img, 12.05)
        wb.update_wave(img, 12.10)
        check("五位數回合（cb=None）20 FPS 短暫連 3 幀遮字誤讀 wave=1 不會誤重置", wb.is_late)
        # 持續超過 1.5 秒且連 ≥3 幀讀到 wave=1（非 late_mode）才真正重置新局
        wb.update_wave(img, 13.60)
        check("真正開新局持續 ≥1.5 秒讀到 wave=1（非 late_mode）正確重置", not wb.is_late and wb.max_wave == 0)
    finally:
        B.card_bonus, B.boss_info, B.wave_number, B.late_mode, B.path_zones = old_cb, old_bi, old_wn, old_lm, old_pz


def t_sword_merge_decompose_rules():
    """驗證魔劍／合成／分解三大邏輯修正：
    1. 有魔劍在場時 plan_merge 與 plan_unstuck 絕不合成/湊對 >=3 點材料（防合成 4–6 星雜物或高星轉換）；
    2. 魔劍 pick_sword_victim 中後期永遠優先砍高星雜物（如 扭曲6）與 ≥2 點轉換，絕不放著 扭曲6 跑去砍 扭曲1；
    3. 分解 pick_decompose 絕不把 60 秒冷卻浪費在無法換位的 轉換1，優先清高星雜物與 ≥2 點轉換；
    4. 騎士前一回合（第 14 回合）自動拉高留藍數至 BOSS_KEEP_LATE (4)。"""
    import numpy as np
    B.apply_deck("巨扭")

    # 1. 有魔劍在場：不合 3 點材料、小丑不複製 3 點材料湊對，但允許合 1–2 點材料
    b = {i: ("boulder", 5, "red") if B.WANT[i].startswith("boulder") else ("warp", 5, None) for i in range(15)}
    b[1] = ("sword", 1, None)       # 保留的 1 點魔劍
    b[2] = ("transfer", 3, None)
    b[4] = ("transfer", 3, None)
    b[5] = ("joker", 3, None)
    keepers, fodder, _ = B.split_board(b)
    check("有魔劍時 plan_merge 不合 3 點以上材料", B.plan_merge(b, fodder) is None)
    check("有魔劍時 plan_unstuck 小丑不複製 3 點材料湊對", B.plan_unstuck(b, keepers, fodder, fodder) is None)
    b[6] = ("warp", 2, None)
    b[7] = ("warp", 2, None)
    keepers, fodder, _ = B.split_board(b)
    mv = B.plan_merge(b, fodder)
    check("有魔劍時 plan_merge 仍正常合成 2 點以下材料", mv is not None and {mv[0], mv[1]} == {6, 7})

    # 2. 中後期（len(keepers) >= 8）場上同時有 扭曲6、轉換2、扭曲1 → 魔劍優先砍 轉換2 / 扭曲6，絕不砍 扭曲1
    b2 = {i: ("boulder", 5, "red") if B.WANT[i].startswith("boulder") else ("warp", 5, None) for i in range(15)}
    b2[1] = ("sword", 1, None)      # 保留魔劍
    b2[2] = ("warp", 6, None)       # 6 星錯位扭曲
    b2[4] = ("warp", 1, None)       # 1 星錯位扭曲
    keepers2, fodder2, _ = B.split_board(b2)
    check("魔劍中後期優先砍高星扭曲6，不跑去砍扭曲1", B.pick_sword_victim(b2, fodder2, keepers2, fodder2) == 2)
    b2[5] = ("transfer", 3, None)   # 3 星會亂換位的轉換
    keepers2, fodder2, _ = B.split_board(b2)
    check("魔劍優先砍會亂換位的高星轉換3", B.pick_sword_victim(b2, fodder2, keepers2, fodder2) == 5)

    # 3. 分解：絕不浪費在 轉換1（1 點不會換位）；有 轉換1 與 扭曲3 時分解 扭曲3；只有 轉換1（<12 keepers）時不分解
    b3 = {i: ("boulder", 5, "red") if B.WANT[i].startswith("boulder") else ("warp", 5, None) for i in range(15)}
    for i in (1, 2, 4, 5, 6):
        b3[i] = ("sword", 1, None)
    b3[2] = ("transfer", 1, None)   # 1 點轉換（無法換位）
    keepers3, fodder3, _ = B.split_board(b3)
    check("非收尾期不拿 60 秒分解去清 1 點轉換", B.pick_decompose(b3, fodder3, keepers3, fodder3) is None)
    b3[4] = ("warp", 3, None)       # 3 點錯位扭曲
    keepers3, fodder3, _ = B.split_board(b3)
    check("同時有 轉換1 與 扭曲3 時，分解挑 扭曲3 而非 轉換1", B.pick_decompose(b3, fodder3, keepers3, fodder3) == 4)
    b3[5] = ("transfer", 2, None)   # 2 點會亂換位的轉換（2+2=4 > 扭曲3 的 3）
    keepers3, fodder3, _ = B.split_board(b3)
    check("同時有 轉換2 與 扭曲3 時，分解優先清會亂換位的 轉換2", B.pick_decompose(b3, fodder3, keepers3, fodder3) == 5)

    # 4. 騎士前一回合（回合 14）留藍拉高至 BOSS_KEEP_KNIGHT (5)：2026-12-23 階級低的帳號打 4 發騎士還剩 9% 血，照樣被轉盤
    wb = B.WaveBossTracker()
    img = np.zeros((960, 540, 3), np.uint8)
    old_cb, old_bi, old_wn, old_lm = B.card_bonus, B.boss_info, B.wave_number, B.late_mode
    B.card_bonus = lambda im: 2
    B.boss_info = lambda im, **k: (3, True, False)
    B.wave_number = lambda im: 14
    B.late_mode = lambda im: False
    try:
        wb.update_wave(img, 10.0)
        _, hold, _, keep = wb.update_wave(img, 10.2)
        check("第 14 回合（騎士前）留藍自動提高至 BOSS_KEEP_KNIGHT (5)", hold and wb.knight_next and keep == B.BOSS_KEEP_KNIGHT == 5)
    finally:
        B.card_bonus, B.boss_info, B.wave_number, B.late_mode = old_cb, old_bi, old_wn, old_lm


def t_similar_layout_and_trigger_safeguards():
    """驗證同類型邊界防護：
    1. plan_joker 紅藍平衡：紅 <2 先補紅，紅 ≥2 優先複製藍巨石；
    2. kept_blue_boulders 保護最後 ≤2 顆藍巨石不被魔劍／分解／合成清光；
    3. kept_swords 沒有 1 點魔劍時保底留 1 顆 2 點魔劍，不把最後一把魔劍合光。"""
    B.apply_deck("巨扭")

    # 1. plan_joker 紅藍平衡
    b = {i: ("empty", 0, None) for i in range(15)}
    b[1] = ("boulder", 2, "red")    # 紅巨石 1 顆
    b[2] = ("boulder", 2, "blue")   # 藍巨石 1 顆
    b[5] = ("joker", 2, None)       # 格 5 原本 WANT=boulder_blue，但場上只有 1 紅 → 先補第 2 顆紅
    keepers, fodder, need = B.split_board(b)
    mv1 = B.plan_joker(b, fodder, need)
    check("場上紅巨石 <2 顆時，小丑優先複製紅巨石補齊觸發目標", mv1 is not None and mv1[1] == 1)
    b[4] = ("boulder", 2, "red")    # 現在有 2 顆紅巨石
    b[5] = ("empty", 0, None)
    b[8] = ("joker", 2, None)       # 格 8 原本 WANT=boulder_red，但已有 2 紅 → 優先複製藍巨石
    keepers, fodder, need = B.split_board(b)
    mv2 = B.plan_joker(b, fodder, need)
    check("場上已有 ≥2 顆紅巨石時，小丑優先複製藍巨石加速充能", mv2 is not None and mv2[1] == 2)

    # 2. kept_blue_boulders 保護最後 ≤2 顆藍巨石（落在扭曲格 0/3）不被魔劍／分解／合成清光
    b2 = {i: ("boulder", 5, "red") if B.WANT[i].startswith("boulder") else ("warp", 5, None) for i in range(15)}
    b2[0] = ("boulder", 2, "blue")
    b2[3] = ("boulder", 2, "blue")
    keepers2, fodder2, _ = B.split_board(b2)
    check("場上 ≤2 顆藍巨石時不魔劍清除", B.pick_sword_victim(b2, fodder2, keepers2, fodder2) is None)
    check("場上 ≤2 顆藍巨石時不分解", B.pick_decompose(b2, fodder2, keepers2, fodder2) is None)
    check("場上 ≤2 顆藍巨石時不合成", B.plan_merge(b2, fodder2) is None)

    # 2b. 只剩 2 顆紅、其中一顆放在扭曲格：放錯的那顆要清得掉，不然 15 格只差它一格就永遠卡住
    b2 = {i: ("boulder", 7, "blue") if B.WANT[i].startswith("boulder") else ("warp", 7, None) for i in range(15)}
    b2[2] = ("boulder", 7, "red")
    b2[3] = ("boulder", 4, "red")          # 第1行第4列要扭曲
    b2[0] = ("sword", 1, None)             # 魔劍留著當工具
    keepers2, fodder2, _ = B.split_board(b2)
    check("最後 2 顆紅：放錯格子的那顆魔劍照砍", B.pick_sword_victim(b2, fodder2, keepers2, fodder2) == 3)
    check("最後 2 顆紅：放錯格子的那顆照樣分解", B.pick_decompose(b2, fodder2, keepers2, fodder2) == 3)
    check("最後 2 顆紅：放對的那顆留著", B.kept_red_boulders(b2) == {2})
    b2[2] = ("boulder", 7, "blue")
    keepers2, fodder2, _ = B.split_board(b2)
    check("唯一一顆紅：放錯格子也留著，不然沒東西可打", B.kept_red_boulders(b2) == {3}
          and B.pick_sword_victim(b2, fodder2, keepers2, fodder2) != 3)

    # 3. 場上沒有 1 點魔劍、只有 2 顆 2 點魔劍時，kept_swords 保底留 1 顆，不把魔劍全部合掉
    b3 = {i: ("boulder", 5, "red") if B.WANT[i].startswith("boulder") else ("warp", 5, None) for i in range(15)}
    b3[1] = ("sword", 2, None)
    b3[2] = ("sword", 2, None)
    b3[4] = ("warp", 4, None)       # 還有其他錯位骰（非 only_swords_left）
    keepers3, fodder3, _ = B.split_board(b3)
    ks = B.kept_swords(b3, keepers3, fodder3)
    check("沒有 1 點魔劍時 kept_swords 保底留 1 顆 2 點魔劍", ks == {1})
    check("保底後不把最後兩把 2 點魔劍合成消失", B.plan_merge(b3, fodder3 - ks) is None)


def t_coop_flow_fixes():
    """驗證整體合作流程修正：
    1. 不因隊友上方私人直路（y<365）空放巨石或過早判出王；
    2. 維持期單紅被沉默時，不同藍巨石連撞同一紅 2 次即快速換紅（但唯一紅永不封死）；
    3. 全單色 15/15（0 藍或 0 紅）時 unstick_monocolor 釋放 1 格解鎖；
    4. 第 14 回合（騎士前）切換瞬間日誌即正確印出留 BOSS_KEEP_KNIGHT 顆。"""
    import numpy as np
    B.apply_deck("巨扭")
    img = np.zeros((960, 540, 3), np.uint8)
    old_rows = list(B.c.ROWS_Y)
    B.c.force_layout("coop")
    old_pz, old_wz, old_cb, old_bi, old_wn, old_lm, old_wb = (
        B.path_zones, B.white_zones, B.card_bonus, B.boss_info, B.wave_number, B.late_mode, B.wave_banner
    )
    try:
        # 1a. 只有隊友上方私人直路有怪（left 很大但 own_left / bottom / band / exit 都低）→ field() 判無怪
        B.white_zones = lambda im: {"left": 250, "own_left": 0, "warp": 0, "band": 0, "exit": 0}
        B.path_zones = lambda im: {"top": 4000, "bottom": 100, "warp": 650, "own_left": 700, "left": 5500, "band": 200, "exit": 100}
        check("只有隊友上方路線有怪時 field 不判場上有怪", B.field(img)[0] is False)
        # 1a-2. 格 0＋格 3 皆為 7 星扭曲時空路光圈底噪（band=423）與雷射／浮字殘影（band=590, warp=943）→ 仍判無怪（修 45 回合對空亂丟）
        B.white_zones = lambda im: {"left": 7, "own_left": 7, "warp": 0, "band": 0, "exit": 2}
        B.path_zones = lambda im: {"top": 8007, "bottom": 85, "warp": 628, "own_left": 471, "left": 8500, "band": 423, "exit": 214}
        check("3 顆 7 星扭曲光圈 band 底噪（423）不誤判場上有怪", B.field(img) == (False, False, False))
        B.path_zones = lambda im: {"top": 476, "bottom": 313, "warp": 943, "own_left": 679, "left": 1400, "band": 590, "exit": 173}
        check("王死亡雷射／傷害浮字殘影（band=590, warp=943）不誤判場上有怪", B.field(img) == (False, False, False))
        # 1a-3. 隊友王剛踏進共用轉角（y=410–434：warp>950，但 own_left 與 band 還沒破門檻）→ 立刻判有怪且在扭曲內
        B.path_zones = lambda im: {"top": 128, "bottom": 91, "warp": 2287, "own_left": 665, "left": 2400, "band": 442, "exit": 171}
        check("隊友王剛進共用轉角（warp>MINION_WARP_PX）立刻判有怪不漏秒", B.field(img) == (True, True, False))
        # 1a-4. 怪真正進入共用橫路（band>BAND_ON_PX 或 band 白字>30）→ 立刻判有怪
        B.path_zones = lambda im: {"top": 167, "bottom": 57, "warp": 620, "own_left": 450, "left": 600, "band": 1056, "exit": 192}
        check("怪進入共用橫路（band>BAND_ON_PX）立刻判有怪", B.field(img)[0] is True)
        # 一進共用轉角／下路（own_left > 1200 或 own_left 白字 > 30）→ 立刻判有怪
        B.path_zones = lambda im: {"top": 4000, "bottom": 100, "warp": 650, "own_left": 700, "left": 5500, "band": 200, "exit": 100}
        B.white_zones = lambda im: {"left": 120, "own_left": 110, "warp": 0, "band": 0, "exit": 0}
        check("怪進共用轉角／我方路線時 field 立刻判有怪", B.field(img)[0] is True)

        # 1b. 等王時只有隊友上路出生（top=4000, bottom=100, own_left=700）→ 不過早開槍；進轉角（own_left>=2200）才開槍
        wb = B.WaveBossTracker()
        wb.wave_state, wb.boss_out, wb.boss_since = "boss", False, 10.0
        B.card_bonus = lambda im: 3
        B.boss_info = lambda im, **k: (4, False, False)
        B.wave_number = lambda im: 5
        B.late_mode = lambda im: False
        B.wave_banner = lambda im: False
        B.path_zones = lambda im: {"top": 4000, "bottom": 100, "warp": 650, "own_left": 700, "left": 5500, "band": 200, "exit": 100}
        wb.update_wave(img, 12.0)
        check("只有隊友上路出王（我方打不到）時不提前判 boss_out", not wb.boss_out)
        B.path_zones = lambda im: {"top": 100, "bottom": 100, "warp": 1800, "own_left": 2600, "left": 2800, "band": 200, "exit": 100}
        wb.update_wave(img, 12.2)
        check("隊友上路王走到共用轉角（own_left>=2200）時立刻判 boss_out", wb.boss_out)

        # 4. 第 14 回合進 pre 瞬間日誌即正確印出留 BOSS_KEEP_KNIGHT 顆
        wb14 = B.WaveBossTracker()
        B.card_bonus = lambda im: 1
        B.boss_info = lambda im, **k: (3, True, False)
        B.wave_number = lambda im: 14
        wb14.update_wave(img, 10.0)
        acts14, hold14, _, keep14 = wb14.update_wave(img, 10.2)
        check("第 14 回合切換瞬間日誌與實際都留 5 顆藍",
              hold14 and keep14 == B.BOSS_KEEP_KNIGHT and any(f"留 {B.BOSS_KEEP_KNIGHT} 顆" in a for a in acts14))
    finally:
        B.c.ROWS_Y[:] = old_rows
        B.path_zones, B.white_zones, B.card_bonus, B.boss_info, B.wave_number, B.late_mode, B.wave_banner = (
            old_pz, old_wz, old_cb, old_bi, old_wn, old_lm, old_wb
        )

    # 2. 維持期單紅被沉默：兩顆不同滿藍連撞同一紅（格 6）失敗後，立刻換打其他未沉默紅（格 8）
    wb_s = B.WaveBossTracker()
    old_field, old_drag = B.field, B.c.drag_cell
    drags = []
    B.field = lambda im, **k: (True, True, False)
    B.c.drag_cell = lambda a, b_, ms=250: drags.append((a, b_))
    try:
        b = {i: ("warp", 7, None) for i in range(15)}
        for i in (6, 8, 9, 12):
            b[i] = ("boulder", 7, "red")
        for i in (1, 2, 13, 14):
            b[i] = ("boulder", 7, "charged")
        wb_s.wave_state, wb_s.boss_out, wb_s.boss_seen = "boss", True, 10.0
        # 第 1 發（1 → 6）被沉默沒放電
        wb_s.trigger_boulders(img, b, FRESH, {}, 10.0, hold=False, boss_wave=True, keep=4, single_red=True)
        # 0.50s 後：tw.check 記格 6 失敗第 1 次，anchor_pair 逾時，改拿藍 2 再撞格 6
        wb_s.trigger_boulders(img, b, FRESH, {}, 10.50, hold=False, boss_wave=True, keep=4, single_red=True)
        # 再 0.50s 後：tw.check 記格 6 連 2 次失敗 → red_ban[6] 生效 → 立刻改打未沉默紅格 8
        wb_s.trigger_boulders(img, b, FRESH, {}, 11.00, hold=False, boss_wave=True, keep=4, single_red=True)
        check("單紅被沉默連 2 次失敗（不同藍撞同一紅）立刻切到未沉默紅格 8",
              len(drags) == 3 and drags[0][1] == 6 and drags[1][1] == 6 and drags[2][1] == 8 and wb_s.anchor_red == 8)

        # 若場上只剩唯一 1 顆紅（格 6），即使 red_ban[6] 也不封死
        drags.clear()
        wb_one = B.WaveBossTracker()
        wb_one.wave_state, wb_one.boss_out, wb_one.boss_seen = "boss", True, 20.0
        wb_one.tw.red_ban[6] = 30.0
        b_one = {i: ("boulder", 7, "charged") for i in range(15)}
        b_one[6] = ("boulder", 7, "red")
        wb_one.trigger_boulders(img, b_one, FRESH, {}, 20.5, hold=False, boss_wave=True, keep=4, single_red=True)
        check("場上只剩唯一紅巨石時即使在 red_ban 也不封死", len(drags) == 1 and drags[0][1] == 6)
    finally:
        B.field, B.c.drag_cell = old_field, old_drag

    # 3. 全單色（12 紅 0 藍）15/15 時 unstick_monocolor 釋放 1 顆最低點數巨石當材料，分解可立刻解鎖
    b_mono = {i: ("boulder", 5, "red") if B.WANT[i].startswith("boulder") else ("warp", 5, None) for i in range(15)}
    b_mono[5] = ("boulder", 1, "red")   # 格 5 原本 WANT=boulder_blue 且點數最低
    k_m, f_m, _ = B.split_board(b_mono)
    released = B.unstick_monocolor(b_mono, k_m, f_m)
    check("全紅 0 藍 15/15 時釋放 1 顆最低點數巨石解鎖", released and f_m == {5} and len(k_m) == 14)
    check("釋放後 pick_decompose 會立刻分解該格打破鎖死", B.pick_decompose(b_mono, f_m, k_m, f_m) == 5)
    b_mono[2] = ("boulder", 5, "blue")
    k_ok, f_ok, _ = B.split_board(b_mono)
    check("紅藍俱全時 unstick_monocolor 不動盤面", not B.unstick_monocolor(b_mono, k_ok, f_ok) and not f_ok)


def t_seven_star_not_misread_as_one():
    """驗證 7 星不被誤判成 1 星：
    1. 合作座標 ROWS_Y_COOP 已對齊 [513, 573, 633]（避免 dy=+1 造成 7 星邊緣相似度腰斬）；
    2. 藍巨石 7 星即使在 y=16..18 疊上強烈青色充電水位線干擾 24×24，仍透過 14×14 覆核準確判成 7 星；
    3. 真實 1 星巨石絕不被 14×14 覆核誤判成 7 星。"""
    import numpy as np
    import vision
    check("合作盤面 ROWS_Y_COOP 對齊 [513, 573, 633]", B.c.ROWS_Y_COOP == [513, 573, 633])
    clf = vision.Classifier(names=["boulder", "warp", "transfer", "joker", "sword"])
    tpl7 = os.path.join(vision.TPL_DIR, "boulder_7_9_c4.npy")
    tpl1 = os.path.join(vision.TPL_DIR, "boulder_1_9_c0.npy")
    if os.path.exists(tpl7) and os.path.exists(tpl1):
        cr7 = np.load(tpl7).copy()
        # 模擬充電水位線壓在 y=16..18（落入 24x24 但未覆蓋 14x14 星星中心）
        cr7[17:44, 6:46] = (cr7[17:44, 6:46].astype(np.float32) * 0.4 + np.array([40, 175, 195]) * 0.6).astype(np.uint8)
        cr7[16:18, 6:46] = [190, 245, 250]
        check("7 星巨石疊加充電水位線仍判成 7 星（不誤判成 1 星）", clf.predict(cr7) == ("boulder", 7))
        cr1 = np.load(tpl1).copy()
        check("真實 1 星巨石不被誤判成 7 星", clf.predict(cr1) == ("boulder", 1))


def t_boss_parallel_burst_and_double_boss_reset():
    """驗證王波多紅並行爆發與 45+ 雙王定頻連射／清場重置：
    1. 45+ 雙王出場（BOSS_LATE_BURST_CAP=2 + BOSS_SHOT_SETTLE=0.38s）：單輪先射 2 發（不同紅巨石），
       0.38s 後續射下 2 發，確保王進格 10 扭曲圈時必有彈藥秒殺，不再 0.3s 打光全盤導致 103 回合被沉默＋騎士翻盤；
    2. 第 1 隻清完（on_field=False）後自動重置 boss_seen 與 boss_fired_at，第 2 隻／隊友王露頭時立刻零延遲開火；
    3. 45+ 王波「回合 N」橫幅仍在畫面上時，忽略上一波左下殘留小怪（修 101 回合提早 2 秒浪費 3 顆藍）；
    4. 快漏怪（leaking=True）或前期（<45 回合，如第 15 回合騎士）單王不受限制，所有滿藍單輪並行一次全灌。"""
    import numpy as np
    img = np.zeros((960, 540, 3), np.uint8)
    old_rows = list(B.c.ROWS_Y)
    B.c.force_layout("coop")
    old_field, old_pz, old_drag = B.field, B.path_zones, B.c.drag_cell
    drags = []
    B.c.drag_cell = lambda a, b_, ms=250: drags.append((a, b_))
    try:
        # 6 顆 7 星滿藍（0..5）＋ 6 顆 7 星紅（6..11）
        b = {i: ("warp", 7, None) for i in range(15)}
        for i in range(6):
            b[i] = ("boulder", 7, "charged")
        for i in range(6, 12):
            b[i] = ("boulder", 7, "red")

        # 1. 45+ 雙王：永續定頻連射每 0.35s 射 1 發，6 顆藍可無縫銜接 2.0s 充能不斷火
        wb = B.WaveBossTracker()
        wb.is_late, wb.wave_state, wb.boss_out, wb.boss_seen = True, "boss", True, 10.0
        B.field = lambda im, **k: (True, True, False)
        B.path_zones = lambda im: {"top": 100, "bottom": 1800, "warp": 1000, "own_left": 2500, "left": 2600, "band": 100, "exit": 100}
        wb.trigger_boulders(img, b, FRESH, {}, 10.4, hold=False, boss_wave=True, keep=4, single_red=False)
        check("45+ 雙王永續定頻第 1 輪射 1 發（6 藍可連續打滿 2.1s 不斷火）", B.BOSS_LATE_BURST_CAP == 1 and len(drags) == 1)
        # 0.2s 後未滿 BOSS_SHOT_SETTLE → 暫留彈；0.36s 後滿 BOSS_SHOT_SETTLE → 續射下 1 發
        wb.trigger_boulders(img, b, FRESH, {}, 10.6, hold=False, boss_wave=True, keep=4, single_red=False)
        check("未滿 BOSS_SHOT_SETTLE 不續射（留彈等王進扭曲圈）", len(drags) == 1)
        wb.trigger_boulders(img, b, FRESH, {}, 10.76, hold=False, boss_wave=True, keep=4, single_red=False)
        check("滿 BOSS_SHOT_SETTLE 立刻續射下 1 發", len(drags) == 2)

        # 2. 第 1 隻死掉（on_field=False）→ boss_seen 與 boss_fired_at 皆重置
        B.field = lambda im, **k: (False, False, False)
        wb.trigger_boulders(img, b, FRESH, {}, 10.9, hold=False, boss_wave=True, keep=4, single_red=False)
        check("雙王清場後重置 boss_seen 與 boss_fired_at", wb.boss_seen is None and wb.boss_fired_at == 0.0)

        # 第 2 隻／隊友王一露頭（即使距上次開火僅 0.24s），因清場已重置 boss_fired_at → 零延遲立刻開火
        drags.clear()
        for i in range(3):
            b[i] = ("boulder", 7, "blue")
        B.field = lambda im, **k: (True, False, False)
        B.path_zones = lambda im: {"top": 100, "bottom": 1200, "warp": 650, "own_left": 1400, "left": 1500, "band": 100, "exit": 100}
        wb.trigger_boulders(img, b, FRESH, {}, 11.0, hold=False, boss_wave=True, keep=4, single_red=False)
        check("清場後第 2 隻／隊友王一露頭立刻零延遲射 1 發",
              wb.boss_seen == 11.0 and len(drags) == 1 and drags[0][0] in {3, 4, 5})

        # 2b. 快漏怪（leaking=True）時突破 2 發上限與 0.38s 間隔，立刻全灌保命
        drags.clear()
        wb.trig_at.clear()
        for i in range(6):
            b[i] = ("boulder", 7, "charged")
        B.field = lambda im, **k: (True, True, True)
        wb.trigger_boulders(img, b, FRESH, {}, 11.1, hold=False, boss_wave=True, keep=4, single_red=False)
        check("45+ 王波快漏怪（leaking=True）突破節流立刻全灌 6 發保命", len(drags) == 6)

        # 3. 45+ 王波橫幅仍在畫面上時，左下上一波殘留小怪（bottom=1600）不誤判 boss_out（修 101 回合提早浪費 3 顆藍）
        old_cb, old_bi, old_wn, old_lm, old_wb = B.card_bonus, B.boss_info, B.wave_number, B.late_mode, B.wave_banner
        try:
            wb101 = B.WaveBossTracker()
            wb101.is_late, wb101.wave_state, wb101.boss_out, wb101.boss_since = True, "boss", False, 20.0
            B.card_bonus = lambda im: 6
            B.boss_info = lambda im, **k: (0, False, False)
            B.wave_number = lambda im: 101
            B.late_mode = lambda im: True
            B.wave_banner = lambda im: True
            B.path_zones = lambda im: {"top": 1500, "bottom": 1600, "warp": 1500, "own_left": 2100, "left": 3600, "band": 250, "exit": 180}
            wb101.update_wave(img, 20.1)
            check("45+ 王波橫幅期間上一波殘留小怪不提前觸發 boss_out", not wb101.boss_out)
            B.wave_banner = lambda im: False
            wb101.update_wave(img, 21.5)
            check("45+ 橫幅結束後王現身立刻觸發 boss_out", wb101.boss_out)
        finally:
            B.card_bonus, B.boss_info, B.wave_number, B.late_mode, B.wave_banner = old_cb, old_bi, old_wn, old_lm, old_wb

        # 3. 前期單王（如第 15 回合騎士，is_late=False）→ 5 顆滿藍單輪並行一次全灌不限發數
        drags.clear()
        for i in range(5):
            b[i] = ("boulder", 5, "charged")
        b[5] = ("boulder", 5, "blue")
        wb_early = B.WaveBossTracker()
        wb_early.is_late, wb_early.wave_state, wb_early.boss_out, wb_early.boss_seen = False, "boss", True, 20.0
        wb_early.trigger_boulders(img, b, FRESH, {}, 20.1, hold=False, boss_wave=True, keep=4, single_red=False)
        check("前期單王（如騎士）所有 5 顆滿藍單輪並行全灌", len(drags) == 5)
    finally:
        B.c.ROWS_Y[:] = old_rows
        B.field, B.path_zones, B.c.drag_cell = old_field, old_pz, old_drag


def t_anti_keeper_corruption():
    """驗證避免排好的骰子被誤判／誤合成變成別種骰子：
    1. 扭曲格被隊友暗殺粉紅準星／箭頭蓋住時回傳 unknown（絕不誤救成 巨石紅1 導致被合掉）；
    2. 0% 水位純白底 6 星藍巨石（帶青綠框、無紫）絕不誤判成 魔劍6 遭分解；
    3. 非 7 星滿藍觸發優先打不同點數紅巨石，避免延遲／剛放電時同點誤合成。"""
    import numpy as np
    from PIL import Image
    import vision
    clf = vision.Classifier(names=["boulder", "warp", "transfer", "joker", "sword"])

    # 1. 扭曲格疊上強烈粉紅暗殺光暈 → 必須判 unknown，絕不誤判成 boulder
    warp7 = os.path.join(vision.TPL_DIR, "warp_7_0_0.npy")
    if os.path.exists(warp7):
        cr_w = np.load(warp7).copy().astype(np.float32)
        cr_w[6:-6, 6:-6] = cr_w[6:-6, 6:-6] * 0.35 + np.array([235.0, 50.0, 210.0]) * 0.65
        pred_w = clf.predict(cr_w.astype(np.uint8))
        check("扭曲被粉紅暗殺特效蓋住時不誤判成紅巨石", pred_w[0] != "boulder")

    # 2. 若本機有 decomp_104215_8.png（實戰 0% 水位 6 星藍巨石），驗證改判成 boulder 6 而非 sword 6
    d1042 = os.path.join(ROOT, "logs", "decomp_104215_8.png")
    if os.path.exists(d1042):
        im80 = np.asarray(Image.open(d1042).convert("RGB").resize((80, 80), Image.BILINEAR))
        pred_b6 = clf.predict(im80[14:66, 14:66])
        check("0% 水位 6 星藍巨石（decomp_104215_8）正確判成 boulder 6 而非 魔劍6", pred_b6 == ("boulder", 6))

    # 3. 非 7 星滿藍（如 5 點滿藍）同時有紅5與紅4可打時，優先打不同點的紅4防誤合成
    b = {i: ("warp", 7, None) for i in range(15)}
    b[1] = ("boulder", 5, "charged")
    b[2] = ("boulder", 5, "red")   # 同點紅5（雖點數較高，但非7星同點有誤合成風險）
    b[3] = ("boulder", 4, "red")   # 不同點紅4（100% 不可能合成）
    mvs = B.plan_boulders_all(b)
    check("非 7 星滿藍優先打不同點數紅巨石防誤合成", len(mvs) == 1 and mvs[0][1] == 3)

    # 4. plan_joker 只從傳入的 fodder（已通過連續 2 幀＋fresh 確認）挑小丑，絕不拖未確認格或非 fresh 目標
    bj = {i: ("empty", 0, None) for i in range(15)}
    bj[0] = ("warp", 2, None)
    bj[10] = ("joker", 2, None)
    _, _, need_j = B.split_board(bj)
    check("plan_joker 不在 sure_usable（未連 2 幀確認）的小丑不動作", B.plan_joker(bj, set(), need_j) is None)
    check("plan_joker 目標不在 fresh（ban 排除）時不複製", B.plan_joker(bj, {10}, need_j, ban={0}) is None)
    check("plan_joker 雙方都已確認且在 fresh 時正常複製", B.plan_joker(bj, {10}, need_j, ban=set()) is not None)

    # 5. is_stable 時間＋幀數＋fresh 三重防抖：20 FPS 下 0.15 秒連 3 幀不通過，滿時間且當幀可見才通過
    seen_s, stab_s = {}, {}
    raw_sw = {i: ("boulder", 5, "red") for i in range(15)}
    raw_sw[8] = ("sword", 1, None)
    b_s, f_s = B.merge_board_reads(raw_sw, seen_s, stab_s, 10.00)
    b_s, f_s = B.merge_board_reads(raw_sw, seen_s, stab_s, 10.05)
    b_s, f_s = B.merge_board_reads(raw_sw, seen_s, stab_s, 10.10)
    check("20 FPS 連 3 幀僅 0.10 秒不通過 is_stable（防短暫特效）", not B.is_stable(stab_s, b_s, f_s, 8, 10.10, 2, 0.4))
    b_s, f_s = B.merge_board_reads(raw_sw, seen_s, stab_s, 10.50)
    check("連續 ≥2 幀且持續 ≥0.4 秒＋當幀可見通過 is_stable", B.is_stable(stab_s, b_s, f_s, 8, 10.50, 2, 0.4))
    raw_unk = dict(raw_sw)
    raw_unk[8] = ("unknown", 0, None)
    b_u, f_u = B.merge_board_reads(raw_unk, seen_s, stab_s, 11.00)
    check("當幀變 unknown（不在 fresh）即使舊記憶滿秒也不通過 is_stable", not B.is_stable(stab_s, b_u, f_u, 8, 11.00, 2, 0.4))

    # 6. 低星（1 星）滿電藍巨石不漏判且正確辨識為 1 點；疊加粉紅特效不誤判滿電
    chg1 = os.path.join(vision.TPL_DIR, "boulder_1_chg0.npy")
    if os.path.exists(chg1):
        cr_c1 = np.load(chg1)
        check("1 星滿電藍巨石 is_charged 不漏判", vision.is_charged(cr_c1))
        check("1 星滿電藍巨石正確判成 boulder 1（不誤判成 3/7 星）", clf.predict(cr_c1) == ("boulder", 1))
        cr_pink = cr_c1.copy()
        cr_pink[12:24, 12:24] = [230, 50, 180]
        check("疊加粉紅特效（warm>=80）不誤判成滿電", not vision.is_charged(cr_pink))

    # 7. wave_banner 須左右兩側同時變暗：只有右側出口變暗（暗色 Boss 走到出口）不誤判成橫幅
    im_ban = np.full((960, 540, 3), 120, np.uint8)
    im_ban[385:415, 440:540] = 40    # 只有右側出口被暗色 Boss 遮暗
    check("只有右側出口變暗時 wave_banner 不誤判（不遮掉 exit）", not B.wave_banner(im_ban))
    im_ban[385:415, 0:95] = 40       # 真正橫幅：左右全寬變暗
    check("全寬回合橫幅左右皆暗時 wave_banner 正確判 True", B.wave_banner(im_ban))

    # 8. plan_transfer_layout 來源轉換不在 fodder（例如被封鎖或未連 2 幀穩定）時不拖曳；pick_master 排除 unknown
    old_kt = B.KEEP_TRANSFERS
    try:
        B.KEEP_TRANSFERS = 1
        bt = {i: ("empty", 0, None) for i in range(15)}
        bt[0] = ("transfer", 4, None)   # 格 0 要 warp
        bt[1] = ("warp", 2, None)       # 格 1 放錯的 warp 2
        check("plan_transfer_layout 來源轉換不在 sure_usable 時不拖曳",
              B.plan_transfer_layout(bt, {1}, set()) is None)
        check("plan_transfer_layout 來源與目標都在 sure_usable 時正常調位",
              B.plan_transfer_layout(bt, {0, 1}, set()) is not None)
        bm = {i: ("unknown", 0, None) for i in range(15)}
        check("pick_master 全為 unknown 時回傳 None", B.pick_master(bm) is None)
    finally:
        B.KEEP_TRANSFERS = old_kt

    # 9. 單顆被沉默藍連撞 2 次健康紅只封 (藍,紅) 配對、不誤封健康紅（避免單紅錨點白白換掉）
    tw_s = B.TriggerWatch()
    bs = {i: ("warp", 7, None) for i in range(15)}
    bs[0] = ("boulder", 7, "charged")
    bs[1] = ("boulder", 7, "charged")
    bs[6] = ("boulder", 7, "red")
    bs[8] = ("boulder", 7, "red")
    tw_s.record(0, 6, 10.0)
    tw_s.check(bs, set(bs), 10.5)
    tw_s.record(0, 6, 11.0)
    tw_s.check(bs, set(bs), 11.5)
    check("單顆沉默藍連失敗 2 次只封 (0,6) 配對、不誤封健康紅格 6",
          (0, 6) in tw_s.banned_pairs() and 6 not in tw_s.banned_reds())

    # 10. in_battle 遇到橫向／小尺寸截圖不崩潰且安全回傳 False
    check("in_battle 橫向小圖安全回傳 False", not B.in_battle(np.zeros((540, 960, 3), np.uint8)))

    # 11. 單紅維持期／Boss 波即使白字只在扭曲區（出口無白字），仍會檢查 path_zones exit 防漏怪
    old_rows = list(B.c.ROWS_Y)
    old_wz, old_pz, old_drag = B.white_zones, B.path_zones, B.c.drag_cell
    try:
        B.c.force_layout("coop")
        B.white_zones = lambda im: {"left": 80, "own_left": 80, "warp": 80, "band": 0, "exit": 0}
        B.path_zones = lambda im: {"top": 0, "bottom": 0, "warp": 1200, "own_left": 1200, "left": 1200, "band": 300, "exit": 900}
        on, inw, leak = B.field(np.zeros((960, 540, 3), np.uint8), need_leaking=True)
        check("出口僅靠背景相減（無白字）在 need_leaking=True 時仍判 leaking=True", on and inw and leak)
        drags_lk = []
        B.c.drag_cell = lambda a, b_, ms=250: drags_lk.append((a, b_))
        wb_lk = B.WaveBossTracker()
        wb_lk.last_trig = 100.0   # 剛開過一槍（< MINION_WARP_GAP 0.5s），正常單紅會節流；但出口漏怪必須立刻破節流
        wb_lk.anchor_red = 6
        wb_lk.trigger_boulders(np.zeros((960, 540, 3), np.uint8), bs, set(bs), {}, 100.2,
                               hold=False, boss_wave=False, keep=2, single_red=True)
        check("單紅維持期出口漏怪（僅背景偵測）立刻突破 0.5s 節流並解除單紅並行保命", len(drags_lk) == 2)
    finally:
        B.c.ROWS_Y[:] = old_rows
        B.white_zones, B.path_zones, B.c.drag_cell = old_wz, old_pz, old_drag


def t_juniu_deck_detect_and_late_waves():
    """驗證巨扭系牌組的自動辨識（下方第 3 格圖示：旋律／轉換）、以及後面各波次與維持期的保護規則（9–20）。旋律本身的規則在 tests/test_melody.py。"""
    try:
        B.apply_deck("巨扭（旋律）")
        # 2b. detect_juniu_deck 自動辨識下方第 3 格圖示：黑圖 None、銀白旋律、桃紅轉換
        import numpy as np
        im_blk = np.zeros((960, 540, 3), np.uint8)
        check("detect_juniu_deck 全黑畫面安全回傳 None", B.detect_juniu_deck(im_blk) is None)
        im_mel = np.zeros((960, 540, 3), np.uint8)
        im_mel[840:915, 238:302] = [185, 193, 198]
        check("detect_juniu_deck 銀白旋律按鈕正確判成「巨扭（旋律）」", B.detect_juniu_deck(im_mel) == "巨扭（旋律）")
        im_trf = np.zeros((960, 540, 3), np.uint8)
        im_trf[840:915, 238:302] = [200, 120, 195]
        check("detect_juniu_deck 桃紅轉換按鈕正確判成「巨扭」", B.detect_juniu_deck(im_trf) == "巨扭")

        # 9. 45+ 回合偶數 pre 波時 boss_critical() 為 False（不鎖死旋律刷藍／魔劍／分解／Watchdog）；
        #    45+ 雙王波全程（含第 1／2 隻王間隔）保持 True；前期單王波清完後恢復 False
        wb_c = B.WaveBossTracker()
        wb_c.is_late, wb_c.wave_state, wb_c.boss_out, wb_c.boss_active = True, "pre", True, False
        check("45+ 偶數 pre 波 boss_critical() 為 False（不鎖死旋律與監控）", not wb_c.boss_critical())
        wb_c.wave_state, wb_c.boss_out = "boss", False
        check("王波等王出場時 boss_critical() 為 True", wb_c.boss_critical())
        wb_c.boss_out, wb_c.boss_active = True, True
        check("王在場上激戰時 boss_critical() 為 True", wb_c.boss_critical())
        wb_c.boss_active = False
        check("45+ 雙王第 1 隻清完等第 2 隻空檔 boss_critical() 維持 True", wb_c.boss_critical())
        wb_c.is_late = False
        check("前期單王已清完後 boss_critical() 恢復 False", not wb_c.boss_critical())

        # 10. TriggerWatch 單次失敗超過 TRIG_BAN*2（10 秒）自動過期，不再整場卡 soft_banned
        tw_e = B.TriggerWatch()
        be = {0: ("boulder", 7, "charged"), 6: ("boulder", 7, "red")}
        tw_e.record(0, 6, 10.0)
        tw_e.check(be, {0, 6}, 10.5)
        check("單次失敗後立即進入 soft_banned", 0 in tw_e.soft_banned(10.5))
        check("超過 10 秒無新失敗後自動解除 soft_banned", 0 not in tw_e.soft_banned(21.0))
        tw_e.check(be, {0, 6}, 21.0)
        check("過期後 fails 與 red_fail_srcs 自動清空", not tw_e.fails and not tw_e.red_fail_srcs)

        # 11. 單紅維持期剛開火（anchor_pair 等待中）若遇出口漏怪 leaking=True，立刻破等待＋多紅並行全灌保命
        import numpy as np
        img_z = np.zeros((960, 540, 3), np.uint8)
        old_rows = list(B.c.ROWS_Y)
        old_f, old_pz, old_d = B.field, B.path_zones, B.c.drag_cell
        old_cb, old_bi, old_wn, old_lm = B.card_bonus, B.boss_info, B.wave_number, B.late_mode
        try:
            B.c.force_layout("coop")
            drags_em = []
            B.c.drag_cell = lambda a, b_, ms=250: drags_em.append((a, b_))
            B.field = lambda im, **k: (True, True, True)   # leaking=True 緊急漏怪
            wb_em = B.WaveBossTracker()
            wb_em.anchor_red = 6
            wb_em.anchor_pair = (1, 6)
            wb_em.anchor_fired_at = 100.0   # 才剛過 0.05s（原本會卡 anchor_pending 0.45s 不放）
            b_em = {i: ("warp", 7, None) for i in range(15)}
            for i in (2, 3, 4):
                b_em[i] = ("boulder", 7, "charged")
            for i in (6, 8, 9):
                b_em[i] = ("boulder", 7, "red")
            wb_em.trigger_boulders(img_z, b_em, FRESH, {}, 100.05, hold=False, boss_wave=False, keep=2, single_red=True)
            check("單紅維持期出口漏怪立刻破 anchor 等待並多紅並行全灌保命（3 發）", len(drags_em) == 3)

            # 12. 45+ 雙王改採永續定頻 1 發連射（每 0.35s 1 發）：
            # 103 回合 5 紅 6 藍從 0.05s→1.85s 連續 6 發不斷火，2.10s 時第 1 顆藍已充完電無縫接續
            drags_em.clear()
            B.field = lambda im, **k: (True, False, False)
            B.path_zones = lambda im: {"top": 3000, "bottom": 3150, "warp": 373, "own_left": 3260, "left": 7000, "band": 400, "exit": 200}
            wb_l7 = B.WaveBossTracker()
            wb_l7.is_late, wb_l7.wave_state, wb_l7.boss_out, wb_l7.boss_seen = True, "boss", True, 200.0
            b_l7 = {i: ("warp", 7, None) for i in range(15)}
            for i in (1, 2, 4, 5, 6, 8, 9):
                b_l7[i] = ("boulder", 7, "charged")
            for i in (7, 12, 14):
                b_l7[i] = ("boulder", 7, "red")
            wb_l7.trigger_boulders(img_z, b_l7, FRESH, {}, 200.05, hold=False, boss_wave=True, keep=4, single_red=False)
            check("45+ 雙王傳送門露頭當幀先射 1 發（永續定頻不斷火）", len(drags_em) == 1)
            # 模擬 103 回合 5 紅 6 滿藍場景：每 0.36s 射 1 發，連續覆蓋 0.05–1.85s（接上 2.0s 充能零斷火）
            drags_w103 = []
            B.c.drag_cell = lambda a, b_, ms=250: drags_w103.append((a, b_))
            wb_w103 = B.WaveBossTracker()
            wb_w103.is_late, wb_w103.wave_state, wb_w103.boss_out, wb_w103.boss_seen = True, "boss", True, 210.0
            b_w103 = {i: ("warp", 7, None) for i in range(15)}
            for i in (1, 2, 6, 7, 9, 13):
                b_w103[i] = ("boulder", 7, "charged")
            for i in (4, 5, 8, 11, 12):
                b_w103[i] = ("boulder", 7, "red")
            for k in range(6):
                t_k = 210.05 + k * 0.36
                prev_n = len(drags_w103)
                wb_w103.trigger_boulders(img_z, b_w103, FRESH, {}, t_k, hold=False, boss_wave=True, keep=6, single_red=False)
                for s, _ in drags_w103[prev_n:]:
                    b_w103[s] = ("boulder", 7, "blue")
            check("103 回合 5 紅 6 滿藍每 0.36s 射 1 發連續覆蓋 1.85s（銜接 2.0s 充能零斷火）", len(drags_w103) == 6)
            B.c.drag_cell = lambda a, b_, ms=250: drags_em.append((a, b_))
            # 第 1 隻在 0.33s 秒殺完畢，0.38s (<0.5s) 場上已空：絕不再對空場多灌 3 發浪費第 2 隻彈藥！
            drags_em.clear()
            B.field = lambda im, **k: (False, False, False)
            wb_l7.trigger_boulders(img_z, b_l7, FRESH, {}, 200.38, hold=False, boss_wave=True, keep=4, single_red=False)
            check("雙王第 1 隻秒殺後（<0.5s 場上已空）不對空場續灌並重置 boss_seen 留彈給第 2 隻",
                  len(drags_em) == 0 and wb_l7.boss_seen is None and wb_l7.boss_critical())
            # 即使第 1 隻秒掉後場上已空（on_field=False），滿 0.45s 仍照常核對 TriggerWatch，立刻抓出被沉默的藍巨石進 soft_banned
            wb_l7.trigger_boulders(img_z, b_l7, FRESH, {}, 200.60, hold=False, boss_wave=True, keep=4, single_red=False)
            check("雙王空檔 on_field=False 時 TriggerWatch 仍即時核對並標記未放電藍巨石進 soft_banned",
                  bool(wb_l7.tw.soft_banned(200.60)))

            # 13. 前期第 4/14 回合就算圓點閃爍（white=2 < 3），依 wave_no % 5 == 4 仍穩判 pre 不亂跳
            wb_w4 = B.WaveBossTracker()
            B.card_bonus = lambda im: 1
            B.boss_info = lambda im, **k: (2, False, False)   # 圓點閃爍變 2
            B.wave_number = lambda im: 14
            B.late_mode = lambda im: False
            wb_w4.update_wave(img_z, 300.0)
            _, hold14, _, keep14 = wb_w4.update_wave(img_z, 300.2)
            check("第 14 回合圓點閃爍變 2 時仍穩判 pre 並留 5 藍", hold14 and keep14 == B.BOSS_KEEP_KNIGHT)

            # 14. 46–110 回合（cb=2）單幀 OCR 誤讀成 wave=5 時，is_late 不退回 False
            wb_50 = B.WaveBossTracker()
            wb_50.is_late = True
            wb_50.wave_state = "pre"
            B.card_bonus = lambda im: 2
            B.wave_number = lambda im: 5
            wb_50.update_wave(img_z, 400.0)
            check("46–110 回合 cb=2 單幀誤讀 wave=5 時 is_late 鎖定不退回 False", wb_50.is_late)

            # 15. only_swords_left 遇空格或特效 unknown 時絕不解除唯一魔劍保護（防誤殺／誤分解魔劍）
            bs_unk = {i: ("warp", 7, None) if B.WANT[i] == "warp" else ("boulder", 7, "red") for i in range(15)}
            bs_unk[12] = ("unknown", 0, None)    # 特效蓋住一格
            bs_unk[14] = ("sword", 1, None)      # 場上唯一魔劍
            ks_u, fs_u, _ = B.split_board(bs_unk)
            check("盤面有 unknown 時 only_swords_left 為 False 且保留唯一魔劍",
                  not B.only_swords_left(bs_unk, fs_u, ks_u) and 14 in B.kept_swords(bs_unk, ks_u, fs_u))
            check("盤面有 unknown 時 pick_sword_victim 不會讓唯一魔劍自殺",
                  B.pick_sword_victim(bs_unk, fs_u, ks_u, fs_u) is None)
            bs_unk[12] = ("boulder", 7, "blue")  # 15 格全明朗只剩魔劍：才允許收尾自砍
            ks_f, fs_f, _ = B.split_board(bs_unk)
            check("15 格全明朗僅剩魔劍時 only_swords_left 為 True 並自砍收尾",
                  B.only_swords_left(bs_unk, fs_f, ks_f) and B.pick_sword_victim(bs_unk, fs_f, ks_f, fs_f) == 14)

            # 16. 第 44 回合（第 1 波雙王 45 回合前）自動留 BOSS_KEEP_LATE (6)，動態封頂 7 藍留 5／8 藍留 6；高速王出口備援
            wb_44 = B.WaveBossTracker()
            B.card_bonus = lambda im: 1
            B.boss_info = lambda im, **k: (3, False, False)
            B.wave_number = lambda im: 44
            B.late_mode = lambda im: False
            wb_44.update_wave(img_z, 500.0)
            _, hold44, _, keep44 = wb_44.update_wave(img_z, 500.2)
            check("第 44 回合（雙王 45 前）自動留 BOSS_KEEP_LATE (6) 顆滿藍", hold44 and keep44 == B.BOSS_KEEP_LATE == 6)
            # 驗證 7 藍（巨扭（旋律））動態留 5 放 2、8 藍（巨扭）動態留 6 放 2
            drags_em.clear()
            B.field = lambda im, **k: (True, True, False)
            b7 = {i: ("warp", 7, None) if B.WANT[i] == "warp" else ("boulder", 7, "red") for i in range(15)}
            b7[5] = ("melody", 7, None)
            for idx in (1, 2, 4, 6, 8, 9, 11):   # 7 顆滿藍＋4 顆紅
                b7[idx] = ("boulder", 7, "charged")
            wb_44.trigger_boulders(img_z, b7, FRESH, {}, 501.0, hold=True, boss_wave=False, keep=keep44, single_red=False)
            check("45+ 7 藍滿版（巨扭（旋律））pre 波動態留 5 顆滿藍、放 2 顆清怪", len(drags_em) == 2)
            drags_em.clear()
            b8 = dict(b7)
            b8[5] = ("boulder", 7, "charged")    # 8 顆滿藍＋4 顆紅
            wb_44.trigger_boulders(img_z, b8, FRESH, {}, 502.5, hold=True, boss_wave=False, keep=keep44, single_red=False)
            check("45+ 8 藍滿版（巨扭）pre 波動態留 6 顆滿藍、放 2 顆清怪", len(drags_em) == 2)
            # 17. 5 藍過渡期 pre 波動態留 4 放 1；且 pre 波即使出口 leaking 也單輪只放 1 顆清場，不放光留給王的滿藍
            drags_em.clear()
            b5 = {i: ("warp", 7, None) if B.WANT[i] == "warp" else ("boulder", 7, "red") for i in range(15)}
            b5[4] = ("melody", 7, None)
            for idx in (2, 5, 7, 8, 9):          # 5 顆滿藍＋6 顆紅
                b5[idx] = ("boulder", 7, "charged")
            wb_44.trigger_boulders(img_z, b5, FRESH, {}, 504.0, hold=True, boss_wave=False, keep=keep44, single_red=False)
            check("45+ 5 藍過渡期 pre 波動態留 4 顆滿藍、放 1 顆清怪", len(drags_em) == 1)
            drags_em.clear()
            B.field = lambda im, **k: (True, True, True)   # pre 波真漏怪
            wb_44.trigger_boulders(img_z, b5, FRESH, {}, 505.5, hold=True, boss_wave=False, keep=keep44, single_red=True)
            check("pre 波遇出口漏怪單輪只放 1 顆清場（7 星紅一發秒 7 隻），不放光留給王的滿藍", len(drags_em) == 1)
            # 18. white_zones exit 對齊 x=380..540：x=300（格 3 扭曲圈內）不誤判 exit，x=420 才判 exit；
            #     且合作模式 own_left 改從 y=435 起算，隊友上路 y=370..430 血量白字不誤判我方左路有怪
            im_wz = np.full((960, 540, 3), 120, np.uint8)
            im_wz[385:405, 25:70] = 250          # 隊友上路轉角前 y=385..405 血量字（我方打不到）
            wz_up = B.white_zones(im_wz)
            check("white_zones 隊友上路 y=385..405 血量字不誤判我方 own_left／warp", wz_up["own_left"] == 0 and wz_up["warp"] == 0)
            im_wz[400:412, 295:325] = 250        # x=295..325 在橫路中段扭曲圈內
            wz_mid = B.white_zones(im_wz)
            check("white_zones 橫路中段 x=300（扭曲圈內）不誤判 exit", wz_mid["exit"] == 0 and wz_mid["band"] > 30)
            im_wz[400:412, 410:440] = 250        # x=410..440 真出口段
            wz_ex = B.white_zones(im_wz)
            check("white_zones 真出口段 x=420 正確判 exit", wz_ex["exit"] > 30)
            img_noban = np.full((960, 540, 3), 120, np.uint8)
            wb_44.wave_state, wb_44.boss_out, wb_44.boss_since = "boss", False, 510.0
            B.path_zones = lambda im: {"top": 0, "bottom": 0, "warp": 0, "own_left": 0, "left": 0, "band": 100, "exit": 900}
            B.wave_number = lambda im: 45
            wb_44.update_wave(img_noban, 510.8)   # 0.8s 內淡出橫幅不誤觸發
            check("0.8s 內淡出橫幅造成 exit 背景差不誤切 boss_out", not wb_44.boss_out)
            # 就算白字出口在 0.8s 內有上波殘留小怪（white_zones exit > 30），2 秒前也絕不誤切 boss 現身出口
            wb_44.update_wave(im_wz, 510.9)
            check("開波 2 秒內白字 exit（上波殘留小怪）不誤切 boss 現身出口", not wb_44.boss_out)
            wb_44.update_wave(img_noban, 512.1)   # 滿 2.0s 橫幅全消仍為 exit > 600：立刻觸發
            check("高速王／中途開跑王現身出口（≥2.0s）立刻切 boss_out=True 不空等 15 秒", wb_44.boss_out)

            # 19. IX10 嚴重綠色故障條紋（>=120）把扭曲判成 unknown 防誤合；輕度駭入（<120）仍維持可辨識讓魔劍／分解清掉
            import vision
            w3_tpl = os.path.join(vision.TPL_DIR, "warp_3_0_0.npy")
            if os.path.exists(w3_tpl):
                clf_ix = vision.Classifier(names=["boulder", "warp", "melody", "joker", "sword"])
                cr_ix = np.load(w3_tpl).copy()
                cr_ix[18:22, 6:46] = [40, 230, 60]   # 4*40 = 160 px 嚴重純綠故障條紋
                check("IX10 嚴重綠條紋（>=120）使扭曲判成 unknown 防誤判點數亂合成", clf_ix.predict(cr_ix) == ("unknown", 0))

            # 20. 合成失敗但目標格閃爍跳點數（如 IX10 扭曲2↔3）時，因來源格 la 仍未變，last_move 滿 0.8s 正確封鎖目標格不重複空拖
            lr_m = B.LayoutRunner()
            lr_m.last_move = (7, 8, ("warp", 2, None), ("warp", 2, None), 600.0)
            b_m = {i: ("boulder", 7, "red") if B.WANT[i].startswith("boulder") else ("warp", 7, None) for i in range(15)}
            b_m[7] = ("warp", 2, None)     # 來源格沒變（合成失敗）
            b_m[8] = ("warp", 3, None)     # 目標格從 2 閃回 3
            acts_m = []
            lr_m.step(img_z, None, b_m, set(range(15)), {}, {}, set(), acts_m, 600.9, boss_crit=True,
                      allow_transfer=False, allow_sword_master=False)
            check("合成失敗且目標格跳點數時 last_move 不誤判成功，滿 0.8s 正確封鎖目標格 8",
                  8 in lr_m.banned and lr_m.last_move is None)
        finally:
            B.c.ROWS_Y[:] = old_rows
            B.field, B.path_zones, B.c.drag_cell = old_f, old_pz, old_d
            B.card_bonus, B.boss_info, B.wave_number, B.late_mode = old_cb, old_bi, old_wn, old_lm
    finally:
        B.apply_deck("巨扭")
    check("切回巨扭牌組時 MAX_REDS 自動歸零", B.MAX_REDS == 0)


def t_wave843_ocr_and_card18():
    import numpy as np
    from PIL import Image

    img_z = np.zeros((960, 540, 3), np.uint8)
    # 1. card_18 模板能直接被 card_bonus 辨識為 18
    p18 = os.path.join(B.BOSS_DIR, "card_18.npy")
    check("templates_boss/card_18.npy 存在", os.path.exists(p18))
    im18 = img_z.copy()
    im18[21:34, 457:470] = np.load(p18)[:, :, None].astype(np.uint8) * 255
    check("card_bonus 正確辨識 +18", B.card_bonus(im18) == 18)

    # 2. 501–1000 回合即使 wave_number=None（被特效遮住），靠 cb=18 仍單幀從 pre 切進 boss 且不誤重置
    old_cb, old_bi, old_wn, old_lm = B.card_bonus, B.boss_info, B.wave_number, B.late_mode
    old_pz = B.path_zones
    try:
        B.boss_info = lambda im, **k: (1, False, False)
        B.late_mode = lambda im: True
        B.path_zones = lambda im: {"top": 0, "bottom": 0, "warp": 0, "own_left": 0, "left": 0, "band": 0, "exit": 0}
        wb = B.WaveBossTracker()
        wb.is_late, wb.max_wave, wb.wave_state, wb.wave_raw = True, 842, "pre", "pre"
        B.wave_number = lambda im: None
        B.card_bonus = lambda im: 18
        acts, hold, boss_wave, _ = wb.update_wave(img_z, 100.0)
        check("501–1000 回合 wave_number=None 時 cb=18 單幀從 pre 切進 boss",
              boss_wave and not hold and wb.wave_state == "boss")
        # cb=18 且單幀誤讀 wave=1 時絕不誤重置
        B.wave_number = lambda im: 1
        wb.update_wave(img_z, 100.5)
        check("cb=18 時單幀誤讀 wave=1 絕不觸發 reset_match", wb.is_late and wb.max_wave == 842)
    finally:
        B.card_bonus, B.boss_info, B.wave_number, B.late_mode = old_cb, old_bi, old_wn, old_lm
        B.path_zones = old_pz

    # 3. 緊鄰同群數字有讀不懂的字元框時，wave_number 拒絕回傳殘缺數字（防 843→43）
    T = np.load(os.path.join(B.BOSS_DIR, "wave_digits.npy"))
    im_trunc = img_z.copy()
    # 在 x=201..213 放一個實心雜訊方塊（會因距離過高被判讀不懂），右邊緊鄰清晰的「4」「3」
    im_trunc[25:41, 201:213] = 255
    for idx, x0 in ((4, 216), (3, 231)):
        arr = np.asarray(Image.fromarray((T[idx] * 255).astype(np.uint8)).resize((11, 16), Image.BILINEAR))
        im_trunc[25:41, x0:x0 + 11] = (arr > 128)[:, :, None].astype(np.uint8) * 255
    check("緊鄰不可辨識數字框時 wave_number 回 None（不回傳殘缺 43）", B.wave_number(im_trunc) is None)

    # 4. 若本機有今天實戰 843 回合截圖，驗證直接讀成 843 且 card_bonus == 18
    p843 = os.path.join(ROOT, "dist", "logs", "late", "late_20261221_161036_48_pre.jpg")
    if os.path.exists(p843):
        im843 = np.asarray(Image.open(p843))
        check("實戰第 843 回合截圖正確讀成 843 且 +18",
              B.wave_number(im843) == 843 and B.card_bonus(im843) == 18)

    # 5. 全黑／載入畫面絕不誤判成 card_bonus == 1（防誤觸 reset_match）
    check("全黑畫面 card_bonus 回 None（不誤配 10 像素的 card_1_deg0）", B.card_bonus(img_z) is None)

    # 6. 5 位數回合（10000）時「回」字左移到 x=124..144 不被 x=140 切半冒出假「1」，能正確讀成 10000
    im_10k = img_z.copy()
    # 畫一個完整「回」字框在 x=124..144, y=22..43（舊版 x=140 起切會把它切出 w=4, h=19 假 1）
    im_10k[22:43, 124:144] = 255
    im_10k[25:40, 128:140] = 0
    im_10k[28:37, 131:137] = 255
    x = 177
    for d in (1, 0, 0, 0, 0):
        patch = (np.asarray(Image.fromarray((T[d] * 255).astype(np.uint8)).resize((10, 16), Image.BILINEAR)) > 127)
        im_10k[25:41, x:x + 10][patch] = 255
        x += 13
    B._WAVE_LAST[:] = [None, None, None]
    check("5 位數回合 10000 不因「回」字左移到 x=124..144 被切半誤判成 1", B.wave_number(im_10k) == 10000)

    # 7. 合作模式魔劍選單（亮紫框 B≈205）正確偵測為 sword_menu_open=True；載入畫面為 False
    pm008 = os.path.join(ROOT, "mon3", "m008.png")
    pm121 = os.path.join(ROOT, "mon3", "m121.png")
    if os.path.exists(pm008) and os.path.exists(pm121):
        check("合作模式魔劍選單（mon3/m008）正確判為 sword_menu_open=True",
              B.sword_menu_open(np.asarray(Image.open(pm008))))
        check("載入畫面（mon3/m121）不誤判魔劍選單且 card_bonus=None",
              not B.sword_menu_open(np.asarray(Image.open(pm121)))
              and B.card_bonus(np.asarray(Image.open(pm121))) is None)


if __name__ == "__main__":
    for f in (t_two_fails_ban, t_success_resets, t_swap_is_success, t_stale_ignored, t_not_seen_waits,
              t_expired_banned_dict_ignored, t_high_pip_blue_first,
              t_boss_instant_burst, t_layout_logic_fixes, t_blue_only_maintenance,
              t_stable_anti_leak_and_red_protection, t_no_shot_at_just_swapped_red, t_knight_keeps_five,
              t_knight_shots_that_recharge, t_learns_charge_time,
              t_single_red_anchor_tracking,
              t_wave111_and_boss_warp_reserve, t_five_digit_wave_support,
              t_sword_merge_decompose_rules, t_similar_layout_and_trigger_safeguards,
              t_coop_flow_fixes, t_seven_star_not_misread_as_one,
              t_boss_parallel_burst_and_double_boss_reset,
              t_anti_keeper_corruption,
              t_juniu_deck_detect_and_late_waves,
              t_wave843_ocr_and_card18):
        f()
    print("全部通過")
