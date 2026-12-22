"""巨扭（旋律）新規則的測試：旋律一律是放錯位置的雜物、最後要清掉；小丑不複製旋律；
旋律可用時跟「不同點數」的骰子換點數（刷紅藍、幫小丑湊點數）；冷卻中的旋律從畫面看得出來。
純邏輯，不用錄影、不碰雷電。

跑法：OPENBLAS_NUM_THREADS=1 python -X utf8 tests/test_melody.py
"""
import glob
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import numpy as np

import bot as B
import core as c
import sim_layout as S
import sim_melody as M
import vision
from sim_layout import IMG, Clock
from test_layout import check          # test_layout 匯入時會先載入巨扭，下面再切成旋律牌組

B.apply_deck("巨扭（旋律）")
B.SAVE_DECOMP = False

WARPS = (0, 3, 10)                      # 第 1 行第 1 列、第 1 行第 4 列、第 3 行第 1 列
BOULDER_CELLS = [i for i in range(15) if i not in WARPS]
EMPTY = ("empty", 0, None)


def board_of(reds=(), pips=None, **cells):
    """目標版面：3 扭曲 12 巨石、全部 7 點、reds 指定的格是紅巨石（其餘藍）；
    pips = {格: 點數} 改點數；cells 用 c5=(...) 蓋掉指定格（種類, 點數, 顏色）。"""
    b = {}
    for i in range(15):
        if i in WARPS:
            b[i] = ("warp", 7, None)
        else:
            b[i] = ("boulder", 7, "red" if i in reds else "blue")
    for i, p in (pips or {}).items():
        b[i] = (b[i][0], p, b[i][2])
    b.update({int(k[1:]): v for k, v in cells.items()})
    return b


def plan_inputs(b):
    """split_board 的 (keepers, fodder, need)。"""
    return B.split_board(b)


# ============================================================ A. 牌組載入 ============================================================
def t_deck_loading():
    check("巨扭（旋律）：紅巨石最多 6 顆，第 15 回合結束以前最多 3 顆", B.MAX_REDS == 6 and B.MAX_REDS_KNIGHT == 3)
    check("巨扭（旋律）：升級順序是巨石、扭曲，鈕亮滿 6 秒才升", B.UPGRADE_ORDER == [0, 1] and B.UPGRADE_WAIT == 6.0)
    check("巨扭（旋律）：五種骰子是 巨石、扭曲、旋律、小丑、魔劍", B.DICE == ["boulder", "warp", "melody", "joker", "sword"])
    warps = sorted(i for i, w in B.WANT.items() if w == "warp")
    check("版面：扭曲在第 1 行第 1 列、第 1 行第 4 列、第 3 行第 1 列", warps == list(WARPS), str(warps))
    check("版面：其餘 12 格都是巨石（不分紅藍）", sum(w.startswith("boulder") for w in B.WANT.values()) == 12)
    B.apply_deck("巨扭")
    try:
        check("切回巨扭：紅巨石不限（MAX_REDS = 0）、升級不等", B.MAX_REDS == B.MAX_REDS_KNIGHT == 0 and B.UPGRADE_WAIT == 0)
        check("切回巨扭：骰子是 巨石、扭曲、轉換、小丑、魔劍", B.DICE == ["boulder", "warp", "transfer", "joker", "sword"])
    finally:
        B.apply_deck("巨扭（旋律）")
    check("再切回旋律牌組：MAX_REDS 又是 6", B.MAX_REDS == 6)


def t_upgrade_wait():
    """升一級的 SP 夠召喚一兩次：升級鈕亮滿 UPGRADE_WAIT 秒才按，中間暗掉（SP 被召喚用掉）就重算。"""
    clock, lit, taps = Clock(), {0, 1}, []
    with S.patched(B_time=clock, B_upgrade_ok=lambda im, k: k in lit, c_tap=lambda x, y: taps.append(c.UPGRADE_X.index(x))):
        lr = B.LayoutRunner()

        def run(secs, wait):
            taps.clear()
            for _ in range(int(secs / 0.5)):
                lr.try_upgrade(IMG, [], wait)
                clock.now += 0.5
            return list(taps)

        check("升級鈕剛亮 5.5 秒：還不升", run(5.5, 6.0) == [])
        check("亮滿 6 秒：升一次，下一次再等 6 秒", len(run(6.0, 6.0)) == 1 and len(run(6.0, 6.0)) == 1)
        lit.clear()
        run(0.5, 6.0)
        lit.update({0, 1})
        check("中間暗掉：重新等 6 秒", run(5.5, 6.0) == [] and len(run(1.0, 6.0)) == 1)
        lr.up_lit.clear()
        check("不等（維持期、其他牌組）：亮著就升，巨石、扭曲輪流", run(2.0, 0.0) in ([0, 1, 0, 1], [1, 0, 1, 0]))


# ============================================================ B. 旋律不留 ============================================================
def t_melody_never_kept():
    for cell, where in ((5, "巨石格（第 2 行第 1 列）"), (0, "扭曲格（第 1 行第 1 列）")):
        for color, state in ((None, "可用"), ("cooling", "冷卻中")):
            b = board_of(**{f"c{cell}": ("melody", 7, color)})
            keepers, fodder, need = plan_inputs(b)
            check(f"旋律在{where}、{state}：是放錯的雜物（進 fodder、不進 keepers）", cell in fodder and cell not in keepers)
            check(f"旋律在{where}、{state}：那格還缺 {B.WANT[cell]}", need.get(cell) == B.WANT[cell])
            check(f"旋律在{where}、{state}：其他 14 格都排好", len(keepers) == 14)


# ============================================================ C. 小丑不複製旋律 ============================================================
def t_joker_skips_melody():
    # 第 2 行第 1 列（格 5）是 3 點小丑；第 3 行第 4 列（格 13）是 3 點旋律、第 2 行第 4 列（格 8）是 3 點巨石
    b = board_of(c5=("joker", 3, None), c13=("melody", 3, None), c8=("boulder", 3, "blue"))
    keepers, fodder, need = plan_inputs(b)
    mv = B.plan_joker(b, {5}, need)
    check("同點數的旋律和巨石都在：小丑複製巨石（第 2 行第 4 列）", mv is not None and mv[:2] == (5, 8), str(mv))
    b2 = board_of(c5=("joker", 3, None), c13=("melody", 3, None))
    keepers, fodder, need = plan_inputs(b2)
    check("只有旋律同點數：小丑不複製（回 None）", B.plan_joker(b2, {5}, need) is None)
    b3 = board_of(c5=("joker", 3, None), c13=("melody", 3, "cooling"), c8=("boulder", 3, "blue"))
    keepers, fodder, need = plan_inputs(b3)
    mv = B.plan_joker(b3, {5}, need)
    check("旋律冷卻中也一樣：只複製巨石", mv is not None and mv[1] == 8, str(mv))
    # 盤面滿、沒得合時「卡住湊對」：第 2 行第 1 列 2 點小丑、第 3 行第 5 列 2 點旋律
    b4 = board_of(c5=("joker", 2, None), c14=("melody", 2, None))
    keepers, fodder, _ = plan_inputs(b4)
    check("卡住湊對也不複製旋律", B.plan_unstuck(b4, keepers, fodder, fodder) is None)
    b5 = board_of(c0=("boulder", 2, "red"), c5=("joker", 2, None), c14=("melody", 2, None))
    keepers, fodder, _ = plan_inputs(b5)
    mv = B.plan_unstuck(b5, keepers, fodder, fodder)
    check("卡住湊對：有別種同點數的雜物（扭曲格上的巨石）就複製那顆", mv is not None and mv[:2] == (5, 0), str(mv))


# ============================================================ D. release_reds ============================================================
def t_release_reds():
    def released(b, sure=None):
        keepers, fodder, _ = plan_inputs(b)
        B.release_reds(b, keepers, fodder, sure)
        return keepers, fodder

    seven = (1, 2, 4, 6, 7, 8, 9)
    b7 = board_of(reds=seven, pips={1: 5, 2: 3, 4: 6, 6: 7, 7: 7, 8: 4, 9: 7})
    k, f = released(b7)
    check("7 紅：點數最低的那顆（第 1 行第 3 列，3 點）放進 fodder", f == {2} and 2 not in k and len(k) == 14, str(f))
    eight = seven + (11,)
    b8 = board_of(reds=eight, pips={1: 5, 2: 3, 4: 6, 6: 7, 7: 7, 8: 4, 9: 7, 11: 7})
    k, f = released(b8)
    check("8 紅：最低的兩顆（3 點、4 點）都放掉", f == {2, 8} and len(k) == 13, str(f))
    b6 = board_of(reds=seven[:6], pips={1: 2})
    k, f = released(b6)
    check("6 紅：不動", not f and len(k) == 15)
    bw = board_of(reds=seven[:6] + (0,), c0=("boulder", 1, "red"))     # 第 7 顆紅巨石放在扭曲格
    k, f = released(bw)
    check("放錯在扭曲格的紅巨石不算進紅數：6 紅 + 扭曲格 1 紅 → 不放掉別的紅", f == {0} and len(k) == 14, str(f))
    k, f = released(b7, sure={i for i in range(15)} - {2})
    check("給 sure 時只看讀穩的格：最低那顆沒讀穩 → 剩 6 顆讀穩的紅，不動", not f)
    k, f = released(b7, sure={i for i in range(15)})
    check("sure 全部讀穩：照樣放掉最低那顆", f == {2})
    with S.patched(B_MAX_REDS=0):
        k, f = released(b8)
        check("MAX_REDS = 0（別的牌組）：不動", not f and len(k) == 15)
    check("patched 還原：MAX_REDS 回到 6", B.MAX_REDS == 6)


# ============================================================ E. plan_melody_red ============================================================
def t_plan_melody_red():
    def plan(b, src=None, ok=None):
        keepers, fodder, need = plan_inputs(b)
        if src is None:
            src = {i for i in b if B.melody_ready(b[i])}
        return B.plan_melody_red(b, need, src, set(b) if ok is None else ok)

    # 7 紅＋第 3 行第 5 列（格 14）可用旋律 5 點
    reds7 = (1, 2, 4, 7, 8, 11, 12)
    b = board_of(reds=reds7, pips={4: 6, 7: 5, 8: 2}, c14=("melody", 5, None))
    mv = plan(b)
    check("7 紅＋可用旋律：選點數最接近的紅（第 1 行第 5 列，6 點）", mv is not None and mv[:2] == (14, 4), str(mv))
    check("訊息以「旋律刷藍」開頭", mv is not None and mv[2].startswith("旋律刷藍"), str(mv))
    check("同點數的紅（第 2 行第 3 列，5 點）不選", mv is not None and mv[1] != 7)
    b_same = board_of(reds=reds7, pips={i: 5 for i in reds7}, c14=("melody", 5, None))
    check("全部紅都跟旋律同點數：不換（回 None）", plan(b_same) is None)

    # 照還缺的巨石估算
    b5 = board_of(reds=(1, 2, 4, 7, 8), c14=("melody", 5, None), c13=("joker", 2, None))
    check("5 紅還缺 2 顆巨石（5 + 0.5×2 = 6）：不換", plan(b5) is None)
    b6 = board_of(reds=(1, 2, 4, 7, 8, 11), c14=("melody", 5, None))
    mv = plan(b6)
    check("6 紅還缺 1 顆巨石（6 + 0.5 = 6.5 > 6）：要換", mv is not None and mv[2].startswith("旋律刷藍"), str(mv))
    b6_full = board_of(reds=(1, 2, 4, 7, 8, 11), c10=("melody", 5, None))     # 旋律壓在扭曲格上，12 個巨石格都是巨石
    check("6 紅不缺巨石：不換", plan(b6_full) is None)

    # 0 紅：拿點數最接近的藍去換
    b0 = board_of(pips={5: 5}, c14=("melody", 4, None))
    mv = plan(b0)
    check("0 紅：拿點數最接近的藍（第 2 行第 1 列，5 點）去換", mv is not None and mv[:2] == (14, 5), str(mv))
    check("0 紅訊息以「旋律補紅」開頭", mv is not None and mv[2].startswith("旋律補紅"), str(mv))
    b0u = board_of(pips={5: 5}, c14=("melody", 4, None), c9=("unknown", 0, None))
    check("0 紅但盤面有 unknown：不換（紅的說不定就在那格）", plan(b0u) is None)
    b01 = {i: EMPTY for i in range(15)}
    b01[5] = ("boulder", 5, "blue")
    b01[14] = ("melody", 4, None)
    check("0 紅而且巨石只有 1 顆：不換", plan(b01) is None)

    check("旋律都在冷卻（src 空）：不換", plan(b, src=set()) is None)
    bc = board_of(reds=reds7, pips={4: 6, 7: 5, 8: 2}, c14=("melody", 5, "cooling"))
    check("盤面上只有冷卻中的旋律：不換", plan(bc) is None)
    with S.patched(B_MAX_REDS=0):
        check("MAX_REDS = 0（別的牌組）：不換", plan(b) is None)


# ============================================================ F. plan_melody_joker ============================================================
def t_plan_melody_joker():
    def plan(b, touch=True):
        keepers, fodder, need = plan_inputs(b)
        src = {i for i in b if B.melody_ready(b[i])}
        return B.plan_melody_joker(b, need, src, set(b), touch=touch)

    # 小丑在第 2 行第 1 列（格 5）2 點；場上沒有 2 點巨石；旋律 4 點、場上有 4 點巨石
    b = board_of(pips={8: 4}, c5=("joker", 2, None), c14=("melody", 4, None))
    mv = plan(b)
    check("旋律的點數場上有巨石：旋律跟小丑換（小丑馬上能複製）", mv is not None and mv[:2] == (14, 5), str(mv))
    check("訊息以「旋律幫小丑」開頭", mv is not None and mv[2].startswith("旋律幫小丑"), str(mv))

    # 旋律跟小丑同點數 2、場上沒有 2 點巨石：旋律改跟一顆巨石換
    bs = board_of(reds=(1, 2, 4), pips={1: 7, 2: 6, 4: 5, 8: 3}, c5=("joker", 2, None), c14=("melody", 2, None))
    mv = plan(bs)
    check("旋律跟小丑同點數：旋律改跟一顆巨石換（紅多於 2 顆時優先紅的、點數低的：第 1 行第 5 列 5 點紅）",
          mv is not None and mv[:2] == (14, 4), str(mv))
    check("touch=False（不准動排好的）：不換", plan(bs, touch=False) is None)
    bs_blue = board_of(reds=(1,), pips={8: 3}, c5=("joker", 2, None), c14=("melody", 2, None))
    mv = plan(bs_blue)
    check("紅只有 1 顆（不多於 2）：不特別拿紅的，拿點數最低的巨石（第 2 行第 4 列，3 點）",
          mv is not None and mv[:2] == (14, 8), str(mv))

    # 小丑本來就有同點巨石可以複製
    bc = board_of(pips={8: 2}, c5=("joker", 2, None), c14=("melody", 4, None))
    check("小丑本來就能複製同點巨石：旋律不插手", plan(bc) is None)
    bcd = board_of(pips={8: 4}, c5=("joker", 2, None), c14=("melody", 4, "cooling"))
    check("旋律冷卻中：不換", plan(bcd) is None)


# ============================================================ G / H. 主步驟 ============================================================
def run_steps(board_at, secs, every=0.3, red_cap=None):
    """跑 LayoutRunner.step 幾輪（跟 test_layout.play 同寫法）；魔劍用假的（記錄砍哪格、回 "ok"），分解一直冷卻中。
    回傳 (動作 [(秒, 訊息)], 魔劍砍的 [(秒, 格)], 拖曳 [(秒, 來源, 目標)], LayoutRunner)。"""
    clock = Clock()
    t0 = clock.now
    acts_all, swords, drags = [], [], []

    class Clf:
        @staticmethod
        def read_board(_img):
            return board_at(clock.now - t0)

    def sword_pick(v):
        swords.append((round(clock.now - t0, 1), v))
        return "ok"

    def drag(a, b_, *_):
        drags.append((round(clock.now - t0, 1), a, b_))

    nop = lambda *a: None
    with S.patched(B_time=clock, B_summon_ready=lambda im: False, B_decompose_ready=lambda im: False,
                   B_upgrade_ok=lambda im, k: False, B_sword_pick=sword_pick,
                   c_drag_cell=drag, c_swipe=nop, c_tap=nop, c_screencap=lambda: IMG, c_sleep=clock.sleep):
        lr, seen, stable = B.LayoutRunner(), {}, {}
        lr.red_cap = red_cap
        while clock.now - t0 < secs:
            clock.now += every
            board, fresh = B.merge_board_reads(board_at(clock.now - t0), seen, stable, clock.now)
            lr.expire_banned(clock.now)
            fired, acts = set(), []
            lr.step(IMG, Clf(), board, fresh, seen, stable, fired, acts, clock.now, False)
            for i in fired:
                seen.pop(i, None)
                stable.pop(i, None)
            acts_all += [(round(clock.now - t0, 1), a) for a in acts]
    return acts_all, swords, drags, lr


def t_fewer_reds_before_knight():
    """第 15 回合結束以前紅最多 3 顆：藍多，騎士出生那一刻滿藍才夠，不會整盤被換掉（2026-12-23）。"""
    wb = B.WaveBossTracker()

    def cap(wave, late=False):
        wb.max_wave, wb.is_late = wave, late
        return wb.red_cap()

    check("紅上限：第 1～15 回合 3 顆，第 16 回合起 6 顆", [cap(w) for w in (1, 9, 15, 16, 40)] == [3, 3, 3, 6, 6])
    check("讀不到回合數（練習模式）、45 回合後：6 顆", cap(0) == 6 and cap(0, True) == 6 and cap(51, True) == 6)
    with S.patched(B_MAX_REDS_KNIGHT=0):
        check("牌組沒設 MAX_REDS_KNIGHT：照 MAX_REDS", cap(3) == 6)

    # 5 紅、第 3 行第 4 列是錯位的 2 點小丑、第 3 行第 5 列是可用的 5 點旋律
    b = board_of(reds=(1, 2, 4, 7, 8), pips={1: 3, 2: 6}, c13=("joker", 2, None), c14=("melody", 5, None))
    _, _, drags, _ = run_steps(lambda t: b, 3)
    check("5 紅、上限 6：旋律不拿紅去換", not any(d[1:] == (14, 2) for d in drags), str(drags))
    _, _, drags, _ = run_steps(lambda t: b, 3, red_cap=4)
    check("同一盤面、上限 4：旋律拿點數最接近的紅（第 1 行第 3 列）去換", drags and drags[0][1:] == (14, 2), str(drags))
    keepers, fodder, _ = plan_inputs(b)
    B.release_reds(b, keepers, fodder, cap=4)
    check("上限 4：點數最低的紅（第 1 行第 2 列）當成放錯", fodder == {1, 13, 14}, str(fodder))

    caps = []
    with S.patched(B_release_reds=lambda *a: caps.append(a[4])):
        run_steps(lambda t: b, 0.3, red_cap=4)
        run_steps(lambda t: board_of(reds=(1, 2, 4, 7, 8)), 0.3, red_cap=4)
    check("15 格都放對了：不為了騎士再拆紅", caps[0] == 4 and caps[-1] is None, str(caps))


def sword_board(melody_color):
    """7 紅（第 2 行第 5 列那顆只有 2 點、是最低的紅）、第 3 行第 4 列是 1 點魔劍、第 3 行第 5 列是 6 點旋律。"""
    return board_of(reds=(1, 2, 4, 6, 7, 8, 9), pips={9: 2}, c13=("sword", 1, None), c14=("melody", 6, melody_color))


def t_swap_before_sword():
    acts, swords, drags, _ = run_steps(lambda t: sword_board(None), 6)
    swaps = [a for t, a in acts if a.startswith("旋律刷藍")]
    check("7 紅＋可用旋律：有做旋律刷藍", len(swaps) >= 1 and drags and drags[0][1] == 14, str(acts[:4]))
    check("旋律可用：魔劍不砍它（第 3 行第 5 列）", swords and all(v != 14 for _, v in swords), str(swords))
    check("魔劍改砍別的雜物（放掉的最低紅，第 2 行第 5 列）", swords and swords[0][1] == 9, str(swords))
    acts, swords, drags, _ = run_steps(lambda t: sword_board("cooling"), 6)
    check("同一盤面旋律冷卻中：魔劍砍它（它是點數最高的雜物）", swords and swords[0][1] == 14, str(swords))
    check("旋律冷卻中：沒有旋律刷藍", not [a for t, a in acts if a.startswith("旋律")], str(acts[:4]))
    sb = sword_board("cooling")
    keepers, fodder, _ = plan_inputs(sb)
    v = B.pick_sword_victim(sb, fodder, keepers, fodder)
    check("（對照）pick_sword_victim 本來就會選冷卻中的旋律", v == 14, str(v))


# ============================================================ H. 換了沒反應 ============================================================
def t_swap_no_response():
    acts, swords, drags, lr = run_steps(lambda t: sword_board(None), 75)
    swaps = [t for t, a in acts if a.startswith("旋律刷藍")]
    noresp = [t for t, a in acts if "旋律交換沒反應" in a]
    check("盤面不變（遊戲沒理）：印出「旋律交換沒反應」", len(noresp) >= 1 and noresp[0] < 3, str(noresp))
    check(f"第一次沒反應：等 MELODY_AGAIN（{B.MELODY_AGAIN:.0f} 秒）就再試一次",
          len(swaps) >= 2 and B.MELODY_AGAIN <= swaps[1] - noresp[0] <= B.MELODY_AGAIN + 1, str(swaps))
    second = swaps[1]
    check("連兩次沒反應：45 秒內不再換旋律", [t for t in swaps if second < t < second + 45] == [], str(swaps))
    check(f"超過 MELODY_RETRY（{B.MELODY_RETRY:.0f} 秒）會再試",
          len(swaps) >= 3 and B.MELODY_RETRY <= swaps[2] - second <= B.MELODY_RETRY + 5, str(swaps))
    check("每次沒反應只印一行", len([t for t in noresp if t < second + 45]) == 2, str(noresp))
    dst = {d for _, a, d in drags}
    check("旋律和目標巨石都沒被放進 lr.banned", 14 not in lr.banned and not (dst & set(lr.banned)), str(lr.banned))
    mid = [(t, v) for t, v in swords if 12 < t < second + 45]
    check("換不動的這段時間魔劍可以砍這顆旋律（保護不再適用）", any(v == 14 for _, v in mid), str(swords))
    early = [v for t, v in swords if t < 3]
    check("一開始（還沒換過）魔劍仍不砍旋律", early and 14 not in early, str(swords))
    acts, _, _, _ = run_steps(lambda t: sword_board(None if t < 3 or t > 45 else "cooling"), 49)
    waits = [a for t, a in acts if "旋律交換沒反應" in a]
    check("隔一輪冷卻才又沒反應：不算連兩次，還是先等 3 秒", len(waits) == 2 and all("3 秒後" in a for a in waits), str(waits))


def t_sword_lock_survives_pause():
    """畫面閃一下（魔劍選單、王的特效）被當成離開對戰，回來時魔劍鎖住的那格還鎖著：2026-12-23 實機小丑拖去複製它，沒反應。"""
    lr = B.LayoutRunner()
    lr.sword_victim, lr.last_move = (14, ("melody", 2, "cooling"), 110.0), (5, 9, None, None, 100.0)
    lr.reset_transient()
    check("短暫離開對戰畫面：魔劍鎖住的格記得，沒確認的拖曳作廢", lr.sword_victim is not None and lr.last_move is None)
    check("魔劍鎖住的格子：巨石觸發要避開它，到鎖定結束", lr.no_trigger() == {14: 110.0})
    lr.banned[3] = 105.0
    check("暫停中的格子也一起避開", lr.no_trigger() == {3: 105.0, 14: 110.0} and lr.banned == {3: 105.0})
    b = board_of(reds=(1, 2))
    b[4], b[5] = ("boulder", 7, "charged"), ("boulder", 7, "charged")
    ban = {i for i, t in {4: 110.0}.items() if 100.0 <= t}
    mv = B.plan_boulders_all(b, ban)
    check("鎖住的滿藍不拿去觸發，別顆照常", [m[0] for m in mv] == [5], str(mv))
    lr.reset_match()
    check("換一場：清掉", lr.sword_victim is None and lr.no_trigger() == {})


def t_sword_lock_on_released_red():
    """紅太多，砍一顆本來就在巨石格的紅：鎖住那 10 秒整格看不清楚，程式記得的還是「放對的紅巨石」，不能因此解除鎖定。
    2026-12-23 連線：解除之後巨石打它兩發、合成拉它一次，全都沒反應。"""
    b = board_of(reds=(1, 2, 4, 7, 8), c13=("sword", 1, None))
    _, swords, _, _ = run_steps(lambda t: b, 2, red_cap=3)
    t0, v = swords[0]
    check("5 紅、上限 3：魔劍砍站在巨石格的紅（第 1 行第 2 或 3 列）", v in (1, 2), str(swords))
    _, swords, _, lr = run_steps(lambda t: {**b, v: ("unknown", 0, None)} if t > t0 else b, t0 + 8, red_cap=3)
    check("砍下去 8 秒、整格看不清楚：還鎖著，巨石不打它", len(swords) == 1 and v in lr.no_trigger(), str((swords, lr.sword_victim)))
    _, swords, _, lr = run_steps(lambda t: {**b, v: ("boulder", 7, "blue")} if t > t0 else b, t0 + 8, red_cap=3)
    check("砍下去後讀成別的顏色的巨石：一樣還鎖著", v in lr.no_trigger(), str(lr.sword_victim))
    _, swords, _, lr = run_steps(lambda t: {**b, v: ("empty", 0, None)} if t > t0 + 5 else b, t0 + 8, red_cap=3)
    check("那格變空了：解鎖", v not in lr.no_trigger(), str(lr.sword_victim))


# ============================================================ I. 只剩魔劍和小丑放錯 ============================================================
def t_sword_picks_itself():
    b = board_of(c12=("joker", 3, None), c13=("sword", 1, None))
    keepers, fodder, _ = plan_inputs(b)
    v = B.pick_sword_victim(b, fodder, keepers, fodder)
    check("錯位的只剩魔劍和小丑：魔劍砍自己（第 3 行第 4 列）", v == 13, str(v))
    b2 = board_of(c12=("joker", 3, None), c13=("sword", 1, None), c14=("melody", 3, None))
    keepers, fodder, _ = plan_inputs(b2)
    v = B.pick_sword_victim(b2, fodder, keepers, fodder)
    check("多了一顆旋律放錯：先砍旋律，不砍魔劍自己", v == 14, str(v))


# ============================================================ J. 冷卻中的旋律看得出來 ============================================================
def t_cooling_vision():
    c.force_layout("coop")
    clf = vision.Classifier(names=B.DICE)
    degs = (20, 60, 100, 140, 180, 220, 260, 300)

    def read(files, deg):
        """把一批模板貼到盤面的 15 格；deg 不是 None 就把 _CLOCK >= deg 的像素乘 COOL_DIM。回傳每格的讀數。"""
        img = np.zeros((960, 540, 3), np.uint8)
        for i, f in enumerate(files):
            x = np.load(f)[:, :, :3].astype(np.float32)
            if deg is not None:
                x = np.where((vision._CLOCK >= deg)[:, :, None], x * 0.44, x)
            cx, cy = c.COLS_X[i % 5], c.ROWS_Y[i // 5]
            img[cy - c.CELL // 2:cy - c.CELL // 2 + c.CELL, cx - c.CELL // 2:cx - c.CELL // 2 + c.CELL] = x.astype(np.uint8)
        clf.__dict__.pop("_cache", None)
        return clf.read_board(img)

    def tpl(kind):
        return sorted(glob.glob(os.path.join(vision.TPL_DIR, f"{kind}_*.npy")))

    def pip(f):
        return int(os.path.basename(f).split("_")[1])

    mel = tpl("melody")
    check("有旋律模板", len(mel) >= 70, str(len(mel)))
    n = ok = 0
    for deg in degs:
        for k in range(0, len(mel), 15):
            grp = mel[k:k + 15]
            bd = read(grp, deg)
            for i, f in enumerate(grp):
                n += 1
                ok += bd[i] == ("melody", pip(f), "cooling")
    check(f"旋律模板變暗（轉到 {len(degs)} 種角度）全部讀成「冷卻中」且點數正確：{ok}/{n}", ok == n, f"{ok}/{n}")
    n = ok = 0
    for k in range(0, len(mel), 15):
        grp = mel[k:k + 15]
        bd = read(grp, None)
        for i, f in enumerate(grp):
            n += 1
            ok += bd[i] == ("melody", pip(f), None)
    check(f"沒變暗的旋律讀成顏色 None（可以用）：{ok}/{n}", ok == n, f"{ok}/{n}")
    for kind in ("boulder", "warp", "joker", "sword"):
        fs = tpl(kind)
        cooled = 0
        for deg in (None,) + degs:
            for k in range(0, len(fs), 15):
                grp = fs[k:k + 15]
                bd = read(grp, deg)
                cooled += sum(bd[i][2] == "cooling" for i in range(len(grp)))
        check(f"{kind} 的 {len(fs)} 張模板（原樣和變暗各角度）沒有一張被讀成 cooling", cooled == 0, f"{cooled} 張")


# ============================================================ K. 整局模擬小回歸 ============================================================
def t_game_regression():
    def games(opts, seeds=range(60)):
        return [M.game(s, dict(opts))["goal"] for s in seeds]

    base = dict(start="empty", wrong=0, help_gap=8.0, see=1, keep_source=1, late_summons=0, knight=0)
    g = games(base)
    avg = sum(g) / len(g)
    print(f"  從空盤開始 60 局：goal 平均 {avg:.0f} 秒、最久 {max(g):.0f} 秒")
    check("空盤開始：平均 < 340 秒", avg < 340, f"{avg:.0f}")
    check("空盤開始：沒有一局 ≥ 1800 秒", max(g) < 1800, f"{max(g):.0f}")
    g = games(dict(base, start="late", wrong=4))
    avg = sum(g) / len(g)
    print(f"  收尾盤（放錯 4 格）60 局：goal 平均 {avg:.0f} 秒、最久 {max(g):.0f} 秒")
    check("收尾盤放錯 4 格：平均 < 290 秒", avg < 290, f"{avg:.0f}")
    g = games(dict(base, knight=275))
    avg = sum(g) / len(g)
    print(f"  第 275 秒騎士換盤 60 局：goal 平均 {avg:.0f} 秒、最久 {max(g):.0f} 秒")
    check("騎士換盤：平均 < 340 秒", avg < 340, f"{avg:.0f}")
    check("騎士換盤：沒有卡住（全部 < 1800 秒）", max(g) < 1800, f"{max(g):.0f}")


if __name__ == "__main__":
    try:
        for t in (t_deck_loading, t_upgrade_wait, t_melody_never_kept, t_joker_skips_melody, t_release_reds, t_plan_melody_red,
                  t_plan_melody_joker, t_fewer_reds_before_knight, t_swap_before_sword, t_swap_no_response, t_sword_lock_survives_pause, t_sword_lock_on_released_red,
                  t_sword_picks_itself,
                  t_cooling_vision, t_game_regression):
            t()
    finally:
        B.apply_deck("巨扭")
    print("全部通過")
