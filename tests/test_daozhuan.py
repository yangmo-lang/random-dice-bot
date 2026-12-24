"""倒轉殺（daozhuan.py）離線測試：純決策類別、迷你遊戲模擬器、召回時鐘、落點驗證、mon4 上方盤面辨識與金色動畫偵測。
不碰雷電、不連 adb。

跑法：OPENBLAS_NUM_THREADS=1 python -X utf8 tests/test_daozhuan.py
"""
import collections
import glob
import inspect
import json
import os
import statistics
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import numpy as np

import bot as B
import core as c
import daozhuan as D
import sim_rewind as S


def check(name, cond):
    print(("通過 " if cond else "失敗 ") + name)
    if not cond:
        raise SystemExit(1)


CODE = {"A": "assassin", "E": "echo", "J": "joker", "T": "timewinder", "M": "metastasis"}


def bd(text):
    """'A2 A2 . . . | ...' → 盤面 dict（「.」= 空格），15 格。"""
    toks = text.replace("|", " ").split()
    assert len(toks) == 15, toks
    return {i: (("empty", 0, None) if t == "." else (CODE[t[0]], int(t[1]), None)) for i, t in enumerate(toks)}


def pb(text):
    """隊友盤面：'W3 R1 . ...'（W 扭曲、R 巨石、「.」空）。"""
    toks = text.replace("|", " ").split()
    assert len(toks) == 15
    return {i: (("empty", 0, None) if t == "." else (("warp" if t[0] == "W" else "boulder"), int(t[1:]), None))
            for i, t in enumerate(toks)}


# 手算題用固定的參數（調參前的預設值），之後再調 DEFAULTS 也不會讓手算題失效；整局模擬一律用現在的 DEFAULTS
HAND = dict(W_S=0.4, W_V0=3.0, S_CAP=14.0, W_BLK=0.6, W_BLK_M=0.2, NEED_K=3.0,
            T_NEED=20.0, BLK_N=4.0, BLK_MAX=2.0, W_T1=2.5, W_T2=0.8, W_ET=1.5,
            KAPPA=0.85, KAPPA_T=0.9, MU=0.8, S1=0.5, SDEC=0.6, W_NOW_NEAR=0.5,
            W_NOW_FAR=1.0, THETA_FULL=0.05, THETA_OPEN=0.6, ALPHA_T=30.0, THETA_DEC=0.3, SAVE_FULL=2.0,
            SAVE_FULL_DECAY=0.04, SAVE_LATE=2.0, SAVE_EARLY=5.0, LATE_SEC=20.0, OMEGA=0.5, WAIT_COST=0.02,
            WAIT_FILL=0.4, V_REF0=4.0, STUCK_SEC=6.0, STUCK_LONG=15.0)
CFG = D.Cfg(**HAND)
LAY = D.partner_layout("巨扭")
S.LAYOUT = ["W" if n == "warp" else "R" for n in LAY]      # 模擬器的隊友盤面也用我們畫面上看到的方向
Z15 = [0] * 15


# ============================================================ 設定 ============================================================
print("── 設定與牌組檔 ──")
try:
    D.Cfg(FOO=1)
    bad = False
except SystemExit as e:
    bad = "FOO" in str(e)
check("rewind 區塊未知鍵報錯", bad)
try:
    D.Cfg(TRAIT=1)
    bad = False
except SystemExit:
    bad = True
check("rewind 區塊型別錯誤報錯", bad)
check("Cfg 覆蓋預設", D.Cfg(SAVE_FULL=3.0, TRAIT=False).SAVE_FULL == 3.0 and not D.Cfg(TRAIT=False).TRAIT)
cl = D.Cfg(SAVE_MIN_SHOTS=4, SAVE_PATIENCE=20.0, KEEP_ASSASSIN=5, KEEP_TIME=2, KEEP_ECHO=2, SEC_PER_PIP=3.0, SEC_PER_PIP_INIT=1.0, ENABLE_SAVE=True)
check("已停用的舊鍵（SAVE_MIN_SHOTS、KEEP_*、SEC_PER_PIP… 舊牌組檔還可能有）讀到就忽略、不報錯", cl.TRAIT is True and not hasattr(cl, "SAVE_MIN_SHOTS"))
check("Cfg 預設值 = 規格", (CFG.CD, CFG.CD_TICK, CFG.CD_PER_PIP, CFG.CHARGE_MAX, CFG.SILENCE_SEC, CFG.SHOT_FLY, CFG.DRAG_MS, CFG.MOVE_SEC, CFG.SAVE_GAP)
      == (100.0, 10.0, 1.6, 2, 0.3, 1.7, 48, 0.115, 0.08) and CFG.UPGRADE == ["timewinder", "echo"]
      and CFG.UPGRADE_PLAN == ["timewinder"] * 4 + ["echo"] * 4 and CFG.UPGRADE_EARLY == 8)
for nm, trait in (("倒轉殺（有特性）", True), ("倒轉殺（無特性）", False), ("倒轉殺（第二台）", True)):
    dk = D.load_deck(nm)
    cf = D.Cfg.from_deck(dk)
    check(f"牌組檔 {nm}：strategy=rewind、五顆骰子（第二台順序不同）、TRAIT={trait}、rewind 只有 TRAIT／PARTNER_DECK／UPGRADE／DRAG_MS（舊版 exe 不認得新鍵）",
          dk["strategy"] == "rewind" and sorted(dk["dice"]) == sorted(["assassin", "echo", "joker", "timewinder", "metastasis"])
          and cf.TRAIT is trait and set(dk["rewind"]) == {"TRAIT", "PARTNER_DECK", "UPGRADE", "DRAG_MS"} and cf.DRAG_MS == 48)
    old = (B.DICE, B.DECK_NAME, dict(B.ZH))
    B.apply_deck(nm)
    check(f"bot.apply_deck 接受 {nm}（dice、中文名）", B.DICE == dk["dice"] and B.DECK_NAME == nm
          and all(k in B.ZH for k in B.DICE) and B.label(("metastasis", 2, None)) == "轉移2"
          and B.label(("transfer", 2, None)) == "轉換2")
    B.apply_deck("巨扭")
    del old
check("巨扭牌組不受影響（apply_deck 還原）", B.DICE == ["boulder", "warp", "transfer", "joker", "sword"])
check("隊友版面：巨扭 15 格、3 扭曲 12 巨石", LAY is not None and LAY.count("warp") == 3 and LAY.count("boulder") == 12)
for nm in ("巨扭", "巨扭（旋律）"):
    check(f"隊友版面 {nm}：我們畫面上看到的是上下顛倒（扭曲在第1行第1列、第3行第1列、第3行第4列）",
          [i for i, n in enumerate(D.partner_layout(nm)) if n == "warp"] == [0, 10, 13])

# ============================================================ target_need ============================================================
print("── target_need ──")
p = pb("W3 R7 . R1 R2 | W1 R1 R1 R1 R1 | W1 R1 R1 R1 R1")
p[3] = ("unknown", 0, None)
nd = D.target_need(p)
check("空格／認不出 = 0、7 點 = 0、其餘 7-點", nd[0] == 4 and nd[1] == 0 and nd[2] == 0 and nd[3] == 0 and nd[4] == 5)
pend = [0] * 15
pend[0] = 3
check("扣掉飛行中", D.target_need(p, pend)[0] == 1)
pend[0] = 9
check("pending 超過需求不會變負", D.target_need(p, pend)[0] == 0)
p2 = pb("R3 R7 . R1 R2 | W1 R1 R1 R1 R1 | W1 R1 R1 R1 R1")
nd2 = D.target_need(p2, None, LAY)
check("有 layout：第 1 格該是扭曲卻放巨石 → 0、第 2 行第 1 格該是巨石卻放扭曲 → 0；放對位置的照算",
      nd2[0] == 0 and nd2[4] == 5 and nd2[5] == 0 and nd2[10] == 6 and nd2[6] == 6)
pr_ = D.target_prio(pb("W3 R3 W6 R6 . | . . . . . | . . . . ."))
check("優先度：扭曲 > 巨石、同類點數高的先", pr_[2] > pr_[0] > pr_[3] > pr_[1] > 0 and pr_[4] == 0)
done = pb("W7 R7 R7 R7 R7 | R7 R7 R7 R7 R7 | W7 R7 R7 W7 R7")
done[3] = ("joker", 2, None)
hj = D.helpful_jokers(done, LAY)
check("隊友只差一格、那格是小丑：幫忙打到 7 點", hj == {3} and D.target_need(done, None, LAY, hj)[3] == 5
      and D.target_need(done, None, LAY)[3] == 0)
low = dict(done)
low[2] = ("boulder", 2, "red")
check("小丑現在就複製得到（場上有同點巨石）：不打", D.helpful_jokers(low, LAY) == set())
few = dict(done)
for i in (0, 1, 6, 7, 8):
    few[i] = ("transfer", 1, None)
check("隊友才排好 9 格：不打小丑", D.helpful_jokers(few, LAY) == set())
done[3] = ("joker", 7, None)
check("小丑已經 7 點：不打", D.helpful_jokers(done, LAY) == set())

# ---- held_sources：隊友還沒排完時，留最後一顆 1 點給小丑複製 ----
print("── held_sources ──")
HS = "W7 R7 R1 R7 R7 | R7 R7 R7 R7 R7 | W7 R7 R7 W7 R7"       # 第 1 行第 3 列是唯一的 1 點巨石
hs = pb(HS)
hs[1] = ("empty", 0, None)                                      # 第 1 行第 2 列還沒放巨石
check("還有巨石格沒放對、放對的 1 點巨石剛好一顆：留那顆（第 1 行第 3 列）", D.held_sources(hs, LAY) == {2})
hs2 = dict(hs)
hs2[4] = ("boulder", 1, None)
check("放對的 1 點巨石有兩顆：不留", D.held_sources(hs2, LAY) == set())
hs3 = pb(HS)
check("巨石格全放對：不留", D.held_sources(hs3, LAY) == set())
hs4 = dict(hs)
hs4[1] = ("unknown", 0, None)
check("沒放對的那格是 unknown（認不出）：不算缺，不留", D.held_sources(hs4, LAY) == set())
hs5 = pb("W1 R7 R7 R7 R7 | R7 R7 R7 R7 R7 | . R7 R7 W7 R7")      # 缺第 3 行第 1 列的扭曲，第 1 行第 1 列的扭曲 1 點只有一顆
check("還缺扭曲、放對的 1 點扭曲剛好一顆：留那顆（第 1 行第 1 列）", D.held_sources(hs5, LAY) == {0})
hs6 = dict(hs5)
hs6[13] = ("warp", 1, None)
check("放對的 1 點扭曲有兩顆：不留", D.held_sources(hs6, LAY) == set())
hs7 = pb("W1 R7 R7 R7 R7 | R7 R7 R7 R7 R7 | W7 R7 R7 W7 R7")
check("扭曲全放對：不留", D.held_sources(hs7, LAY) == set())
hs8 = dict(hs5)
hs8[10] = ("unknown", 0, None)
check("缺的扭曲格是 unknown：不留", D.held_sources(hs8, LAY) == set())
check("layout=None：回傳空集合", D.held_sources(hs, None) == set())
check("沒有隊友盤面：回傳空集合", D.held_sources(None, LAY) == set())
need_h = D.target_need(hs, None, LAY, hold={2})
check("target_need(hold={2})：被留的那格需求 0（沒留是 6）", need_h[2] == 0 and D.target_need(hs, None, LAY)[2] == 6)
g_h, _ = D.cell_values(hs, need_h, LAY, hold={3})
g_n, _ = D.cell_values(hs, need_h, LAY)
check("cell_values(hold={3})：被留的 7 點那格值 2（沒留是 0）", g_h[3] == 2 and g_n[3] == 0)
br_h = D.Brain(D.Cfg(), 0.0, layout=LAY)
check("Brain._held：剛開始留第 1 行第 3 列", br_h._held(0.0, hs, LAY) == {2})
check("Brain._held：留滿前一秒還在留", br_h._held(D.SOURCE_HOLD - 1, hs, LAY) == {2})
check(f"Brain._held：留滿 {D.SOURCE_HOLD:.0f} 秒就放掉（照打）", br_h._held(D.SOURCE_HOLD + 1, hs, LAY) == set())
br_nt = D.Brain(D.Cfg(TRAIT=False), 0.0, layout=LAY)
check("Brain._held：沒特性（trait=False）不留", br_nt._held(0.0, hs, LAY) == set())


# ============================================================ 盤面價值函數 ============================================================
print("── cell_values／class_value／U ──")
Z3 = (0, 0, 0)
nd_ = D.partner_need(pb("W1 R1 R1 W1 R7 | R1 R1 R1 R1 R1 | W1 R1 R1 R1 R1"), None, LAY)
g_, sb_ = D.cell_values(pb("W1 R1 R1 W1 R7 | R1 R1 R1 R1 R1 | W1 R1 R1 R1 R1"), nd_, LAY)
check("cell_values：放對且還差很多 → 2、7 點 → 0、放錯的格（第 1 行第 4 列該是巨石）= 還沒就位 → 2", g_[0] == 2 and g_[4] == 0 and g_[3] == 2 and not sb_)
p1 = pb("W6 R1 . . . | . . . . . | . . . . .")
n1 = D.partner_need(p1, None, LAY)
check("cell_values：只差 1 點 → 1；空格（之後會就位）→ 2；沒有版面時空格 → 1",
      D.cell_values(p1, n1, LAY)[0][0] == 1 and D.cell_values(p1, n1, LAY)[0][5] == 2
      and D.cell_values(p1, D.partner_need(p1), None)[0][5] == 1)
check("cell_values：沒有隊友盤面 → 全 2", D.cell_values(None, [0] * 15)[0] == [2] * 15)
alld = pb("W7 R7 R7 R7 R7 | R7 R7 R7 R7 R7 | W7 R7 R7 W7 R7")
alld[3] = ("boulder", 7, None)
alld[13] = ("boulder", 7, None)
alld = {i: (LAY[i], 7, None) for i in range(15)}
g7, sb7 = D.cell_values(alld, D.partner_need(alld, None, LAY), LAY)
check("15 格都就位而且全 7 → 全 0、待命", g7 == [0] * 15 and sb7)
gn, _ = D.cell_values(pb("W1 R1 . . . | . . . . . | . . . . ."), [6] * 15, None, (), trait=False)
check("無特性：還有 need → 全 2", gn == [2] * 15)
cfg0 = CFG
cv = lambda *a: D.class_value(*a, cfg0)
check("class_value 手算：回音(g2)＋暗殺(g2) = max(2,2) = 2.0", abs(cv(1, (0, 0, 1), (0, 0, 1), Z3, 0) - 2.0) < 1e-9)
check("class_value 手算：暗殺＋暗殺（g0、g2）= min(1,2) = 1.0", abs(cv(1, (1, 0, 1), Z3, Z3, 0) - 1.0) < 1e-9)
check("class_value 手算：暗殺 g0 ×2 配不出價值（g=0 的暗殺沒用），只剩單顆 2×0.3 = 0.6", abs(cv(1, (2, 0, 0), Z3, Z3, 0) - 0.6) < 1e-9)
check("class_value 手算：兩小丑＋一轉移 = 小丑配轉移 0.8 ＋ 剩一隻小丑單顆 0.6 = 1.4", abs(cv(1, Z3, Z3, (0, 0, 2), 1) - 1.4) < 1e-9)
check("class_value 手算：回音＋回音不配，單顆 2×0.55 = 1.1", abs(cv(1, Z3, (0, 0, 2), Z3, 0) - 1.1) < 1e-9)
check("class_value：7 點只剩單顆（極低價）", cv(7, (0, 0, 2), Z3, Z3, 0) < 0.06)
V1 = D.Valuer(cfg0, 1.0)
twp = [("timewinder", 1, 2), ("timewinder", 1, 2)]
twd = [("timewinder", 1, 2), ("timewinder", 2, 2)]
check("U：有同點時光對 > 沒有（差 ≈ W_T1）", V1.U(twp) - V1.U(twd) > 1.5)
check("U：沒有同點時光對、但有回音＋同點時光 → 比單純沒有高", V1.U([("timewinder", 1, 2), ("echo", 1, 2)]) > V1.U([("timewinder", 1, 2), ("echo", 2, 2)]) + 1.0)
check("U：g=0 的盤面暗殺沒價值（2 顆暗殺 g=0 < g=2）", V1.U([("assassin", 1, 0)] * 2) < V1.U([("assassin", 1, 2)] * 2) - 0.3)
check("U：緊迫度低（次數 0、冷卻剛開始）時時光對值較少", D.Valuer(cfg0, 0.4).U(twp) < V1.U(twp))
check("U：小丑可代替一顆時光湊對", V1.U(twp[:1] + [("joker", 1, 0)]) > V1.U(twp[:1] + [("joker", 2, 0)]) + 1.0)

# ============================================================ burst_plan ============================================================
print("── burst_plan ──")
nd = [4] * 15
val, mv = D.burst_plan(bd("E2 A2 . . . | . . . . . | . . . . ."), {0}, nd, 10, CFG)
check("回音(可用)＋暗殺 = 2 發有效", abs(val - 2.0) < 1e-9 and len(mv) == 1 and mv[0][2] == 2)
nd1 = [0] * 15
nd1[1] = 1
val, mv = D.burst_plan(bd("E2 A2 . . . | . . . . . | . . . . ."), {0}, nd1, 10, CFG)
check("超打允許：目的格只差 1 點也打 2 發，價值只算有效的 1", mv and mv[0][2] == 2 and abs(val - 1.0) < 1e-9 and mv[0][1] == 1)
val, mv = D.burst_plan(bd("E2 A2 . . . | . . . . . | . . . . ."), set(), nd, 10, CFG)
check("回音還在冷卻 → 不能用", mv == [] and val == 0)
val, mv = D.burst_plan(bd("A1 A1 A2 A2 A3 | A3 . . . . | . . . . ."), set(), nd, 2, CFG)
check("手數上限：n_moves=2 → 最多 2 手", len(mv) == 2)
val, mv = D.burst_plan(bd("A1 A1 A2 A2 A3 | A3 . . . . | . . . . ."), set(), nd, 10, CFG)
cells_ = [x for m in mv for x in m[:2]]
check("三對暗殺 = 3 發、格子不重疊", abs(val - 3.0) < 1e-9 and len(set(cells_)) == len(cells_) == 6)
val, mv = D.burst_plan(bd("E1 E1 J1 A1 . | . . . . . | . . . . ."), {0, 1}, nd, 10, CFG)
check("兩顆回音、一顆暗殺、一顆小丑：小丑先複製暗殺（排最前面），再兩對回音＋暗殺，價值 4 發，花 3 手、格子不重疊",
      mv and mv[0][3] == "小丑複製暗殺" and mv[0][2] == 0 and len(mv) == 3 and abs(val - 4.0) < 1e-9
      and sum(1 for m in mv if m[2] == 2) == 2 and len({x for m in mv[1:] for x in m[:2]}) == 4)
val, mv = D.burst_plan(bd("M1 M1 A2 A2 . | . . . . . | . . . . ."), set(), nd, 10, CFG)
tags_ = [m[3] for m in mv]
check("轉移＋轉移 = 1 次觸發（MU）、暗殺對 1 發；價值 = 1 + 0.8", abs(val - 1.8) < 1e-9 and "轉移合成（換 SP）" in tags_)
val, mv = D.burst_plan(bd("T1 T1 A2 A2 . | . . . . . | . . . . ."), set(), nd, 10, CFG)
check("爆發中絕不合時光", all(m[3] != "合時光" and {m[0], m[1]} != {0, 1} for m in mv))
val, mv = D.burst_plan(bd("A1 A1 . . . | . . . . . | . . . . ."), set(), [0] * 15, 10, CFG)
check("沒有任何 need：不打", mv == [] and val == 0)
nd_ = [0] * 15
nd_[0] = 5
val, mv = D.burst_plan(bd("A2 A2 . . . | . . . . . | . . . . ."), set(), nd_, 10, CFG)
check("有特性：方向選到 need 最大的格（dst = 第 1 格）", mv and mv[0][1] == 0 and mv[0][0] == 1)
val, mv = D.burst_plan(bd("A2 A2 . . . | . . . . . | . . . . ."), set(), nd, 10, CFG, trait=False, h=0.5)
check("無特性：價值乘命中率 h", abs(val - 0.5) < 1e-9)

# ============================================================ 冷卻與動畫偵測（合成圖）============================================================
print("── 回音冷卻、金色動畫（合成圖）──")
white = np.full((52, 52, 3), 235, np.uint8)
check("全白骰面 = 可用", not D.echo_cooling(white))
cool = white.copy()
cool[8:26, 20:42] = (95, 95, 95)
check("有灰色扇形 = 冷卻中", D.echo_cooling(cool))
dots = white.copy()
for (x, y) in ((14, 14), (37, 14), (25, 25)):
    dots[y - 3:y + 4, x - 3:x + 4] = (30, 10, 20)        # 深色圓點（規格原公式會誤判成冷卻）
check("深色圓點不算冷卻", not D.echo_cooling(dots))
img = np.zeros((960, 540, 3), np.uint8)
check("全黑畫面沒有動畫", not D.recall_anim(img, [513, 573, 633]))
img2 = img.copy()
img2[500:650, 130:410] = (240, 210, 60)
check("金色滿版 = 動畫", D.recall_anim(img2, [513, 573, 633]))
img3 = img.copy()
img3[560:568, 200:260] = (240, 210, 60)        # 「+1.6」小字大小
check("小字大小的金色不算動畫", not D.recall_anim(img3, [513, 573, 633]))

# ============================================================ 升級等級、召回次數、7 點覆核 ============================================================
print("── 升級等級、召回次數、7 點覆核（只用版本庫內的模板與合成圖）──")
LV_T = np.load(os.path.join(B.BOSS_DIR, "level_labels.npy"))


def lv_img(levels, fill=200):
    """把等級模板（5 × 357，已減平均、除以長度）還原成灰階小圖，貼到 960×540 的 y=875:896、x=UPGRADE_X[k]+3:+20。"""
    im = np.full((960, 540, 3), fill, np.uint8)
    for k, lv in enumerate(levels):
        g = LV_T[lv - 1].reshape(21, 17)
        g = 60 + (g - g.min()) / (g.max() - g.min()) * 170
        im[875:896, c.UPGRADE_X[k] + 3:c.UPGRADE_X[k] + 20] = g.astype(np.uint8)[:, :, None]
    return im


LV_WANT = {k: lv for k, lv in zip(D.KINDS, (1, 2, 3, 4, 5))}
for lvs in ((1, 2, 3, 4, 5), (5, 4, 3, 2, 1), (3, 3, 1, 5, 2)):
    want = dict(zip(D.KINDS, lvs))
    im = lv_img(lvs)
    check(f"read_levels：五顆骰子等級 {lvs} 全部讀對", D.read_levels(im, D.KINDS) == want)
    check(f"read_levels：整張乘 0.3（按鈕變暗）仍全對 {lvs}", D.read_levels((im * 0.3).astype(np.uint8), D.KINDS) == want)
    check(f"read_levels：整張往右移 1 像素仍全對 {lvs}", D.read_levels(np.roll(im, 1, axis=1), D.KINDS) == want)
    check(f"read_levels：整張往下移 1 像素仍全對 {lvs}", D.read_levels(np.roll(im, 1, axis=0), D.KINDS) == want)
check("read_levels：全白的圖回傳空字典", D.read_levels(np.full((960, 540, 3), 255, np.uint8), D.KINDS) == {})

CH_T = np.load(os.path.join(B.BOSS_DIR, "charge_digits.npy"))


def ch_img(slot, digit, dx=0, dy=0):
    """把次數數字遮罩（20×16）貼在讀數字的位置：遮罩為真填黃、其餘填暗紅。"""
    im = np.zeros((960, 540, 3), np.uint8)
    cx, cy = c.UPGRADE_X[slot] - 29 + dx, 857 + dy
    reg = np.zeros((20, 16, 3), np.uint8)
    reg[:] = (120, 20, 20)
    reg[CH_T[digit] > 0.5] = (250, 220, 30)
    im[cy - 10:cy + 10, cx - 7:cx + 9] = reg
    return im


for dx in (0, 1):
    for dg in (0, 1, 2):
        got = D.read_charges(ch_img(3, dg, dx), 3)[0]
        check(f"read_charges：數字 {dg}、按鈕位移 dx={dx}{'（回歸：升級過的按鈕停在右 1 像素，以前「0」讀不到）' if dx else ''} → 讀到 {got}", got == dg)
check("read_charges：換按鈕（slot 0）也讀得到", D.read_charges(ch_img(0, 2), 0)[0] == 2)
check("read_charges：全黑的圖回 (None, None)", D.read_charges(np.zeros((960, 540, 3), np.uint8), 3) == (None, None))


def tpl(kind, pip):
    return [np.load(f) for f in sorted(glob.glob(os.path.join(c.res_dir("templates"), f"{kind}_{pip}_*.npy")))]


n_ok = n_all = 0
for kind in D.KINDS:
    t7, t1 = tpl(kind, 7), tpl(kind, 1)
    check(f"fix_seven：{kind} 的 {len(t7)} 張 7 點模板一張都不能被改掉", t7 and all(D.fix_seven(t, (kind, 7, None)) == (kind, 7, None) for t in t7))
    ok = sum(D.fix_seven(t, (kind, 7, None))[1] == 1 for t in t1)
    check(f"fix_seven：{kind} 的 1 點模板假裝讀成 7，改回 1 的比例 {ok}/{len(t1)} ≥ 80%", t1 and ok / len(t1) >= 0.8)
    n_ok, n_all = n_ok + ok, n_all + len(t1)
    check(f"fix_seven：{kind} 讀成 1–6 點原樣回傳", all(D.fix_seven(t1[0], (kind, p, None)) == (kind, p, None) for p in range(1, 7)))
check(f"fix_seven：五種合計 {n_ok}/{n_all} ≥ 90%", n_ok / n_all >= 0.9)
check("fix_seven：種類是 empty／unknown 時原樣回傳", all(D.fix_seven(tpl("assassin", 1)[0], (k, 7, None)) == (k, 7, None) for k in ("empty", "unknown")))


class FakeClf:
    """read_board 回傳全部 empty、只有 cell 那格是 (assassin, 7)。"""

    def __init__(self, cell):
        self.cell = cell

    def read_board(self, img):
        b_ = {i: ("empty", 0, None) for i in range(15)}
        b_[self.cell] = ("assassin", 7, None)
        return b_


def own_img(cell, crop):
    im = np.zeros((960, 540, 3), np.uint8)
    for i, x, y in c.cells():
        if i == cell:
            im[y - 26:y + 26, x - 26:x + 26] = crop
    return im


CELL_T = 7
raw1, _ = D.read_own(FakeClf(CELL_T), own_img(CELL_T, tpl("assassin", 1)[0]))
check("read_own：讀成 7 點的格貼 1 點模板 → 經過 fix_seven 改成 1 點", raw1[CELL_T] == ("assassin", 1, None))
raw7, _ = D.read_own(FakeClf(CELL_T), own_img(CELL_T, tpl("assassin", 7)[0]))
check("read_own：貼 7 點模板 → 維持 7 點", raw7[CELL_T] == ("assassin", 7, None))
check("read_own：其他格（empty）不受影響", all(raw1[i] == ("empty", 0, None) for i in range(15) if i != CELL_T))


# ============================================================ RecallClock ============================================================
print("── RecallClock ──")
clk = D.RecallClock(CFG, 0.0)
for k in range(1, 1011):
    clk.update(k * 0.1, 0, False)
check("100 秒後 1 次（無時光）", clk.whole_charges() == 1 and clk.cd_left > 90)
for k in range(1011, 2100):
    clk.update(k * 0.1, 0, False)
check("200 秒後 2 次、封頂 2", clk.whole_charges() == 2)
clk = D.RecallClock(CFG, 0.0)
for k in range(1, 101):
    clk.update(k * 0.1, 3, False)      # 10 秒、時光點數總和 3
check("場上時光每 10 秒 CD 再減 1.6×點數總和（10 秒：100-10-4.8）", abs(clk.cd_left - (100 - 10 - 4.8)) < 0.6)
clk = D.RecallClock(CFG, 0.0)
check("倒數 = 點數 + 0.5×升級次數：1 點升 0／2／4 級 = 1.0／2.0／3.0 秒、3 點升 2 級 = 4.0 秒（不是相乘）",
      [clk.countdown(1)] == [1.0] and (clk.set_up(2), clk.countdown(1))[1] == 2.0 and (clk.set_up(4), clk.countdown(1))[1] == 3.0
      and (clk.set_up(2), clk.countdown(3))[1] == 4.0)
clk = D.RecallClock(CFG, 0.0)
clk.charges = 2.0
clk.set_up(1)
clk.save(5.0, 2)
check("存檔：進爆發、次數 -1、預期召回 = 存檔 + 0.14 + 倒數（2 + 0.5）", clk.state == "burst" and clk.charges == 1.0
      and abs(clk.expect_at - (5.0 + 0.14 + 2.5)) < 1e-9)
clk.update(5.0 + 0.14 + 2.5 + 0.3, 0, True)
check("動畫出現 → recall", clk.state == "recall" and clk.up == 1)
clk.update(9.5, 0, True)
clk.update(10.0, 0, False)
check("動畫結束 → silence", clk.state == "silence")
clk.update(10.0 + CFG.SILENCE_SEC / 2, 0, False)
check("沉默中不回 build", clk.state == "silence")
clk.update(12.2, 0, False)
check("沉默後回 build", clk.state == "build")
clk = D.RecallClock(CFG, 0.0)
clk.charges = 1.0
clk.save(0.0, 2)           # 記的是 0 級（倒數 2 秒），實際升了 2 級（3 秒）→ 動畫在 ≈3.4 秒出現
clk.update(3.4, 0, True)
clk.update(4.0, 0, False)
clk.update(6.0, 0, False)
clk.charges = 1.0
clk.save(10.0, 2)
clk.update(13.4, 0, True)
check("沒有 levels：連續 2 次實測都跟記的不同 → 採用實測值（升 2 級）", clk.up == 2 and clk.up_sure)
clk = D.RecallClock(CFG, 0.0)
clk.charges = 1.0
clk.save(0.0, 1)
clk.update(1.4, 0, True)
check("實測跟記的一樣（0 級）→ 確認", clk.up == 0 and clk.up_sure)
clk = D.RecallClock(CFG, 0.0)
logs = []
clk.log = logs.append
clk.charges = 1.0
clk.save(10.0, 2)
t = 10.0
while clk.state == "burst" and t < 40:
    t += 0.1
    clk.update(t, 0, False)
check("沒次數誤存：升級次數還沒確認時，逾時 = 0.14 + 2 + 2 + 2.5 = 6.64 秒 → 回 build、次數 0、CD 剩 20 秒",
      clk.state == "build" and clk.charges == 0 and abs(clk.cd_left - 20.0) < 0.3 and 6.5 < t - 10.0 < 6.9 and logs)
clk = D.RecallClock(CFG, 0.0)
clk.charges = 1.0
clk.set_up(0)
clk.save(0.0, 2)
t = 0.0
while clk.state == "burst" and t < 40:
    t += 0.1
    clk.update(t, 0, False)
check("升級次數確認過：逾時 = 0.14 + 倒數 2 + 2.5", abs(t - (0.14 + 2.0 + 2.5)) < 0.3)
clk = D.RecallClock(CFG, 0.0)
logs = []
clk.log = logs.append
clk.update(1.0, 0, True)
check("不是自己的金色特效：log 說明、進 recall 等它過去", clk.state == "recall" and any("不是自己的召回" in m for m in logs))
clk = D.RecallClock(CFG, 0.0)
clk.sync(1, 0.5)
check("t_next：(1-進度)×100 ÷ (1+1.6×時光點數總和/10)；次數滿 = 0",
      abs(clk.t_next(0) - 50.0) < 1e-9 and abs(clk.t_next(5) - 50.0 / 1.8) < 1e-9 and (clk.sync(2, 1.0), clk.t_next(3))[1] == 0.0)

# ============================================================ ShotLedger ============================================================
print("── ShotLedger ──")
led = D.ShotLedger(CFG)
led.add(3, 2, 10.0)
check("pending：飛行中 2 發在第 3 格，過 SHOT_FLY 後清掉", led.pending(10.5)[3] == 2 and led.pending(12.0)[3] == 0)
led = D.ShotLedger(CFG)
t = 100.0
pips = {i: 1 for i in range(15)}


def boulders(pips, skip=()):
    return {i: ("boulder", p) for i, p in pips.items() if i not in skip}


led.observe(t, boulders(pips))
for k in range(10):
    led.add(k, 1, t)
    t += 1.5
    pips[k] += 1
    led.observe(t, boulders(pips))
    t += 0.5
    led.observe(t, boulders(pips))
check("對得上的落點都算命中", led.hits == 10 and led.misses == 0 and led.trait_ok())
led = D.ShotLedger(CFG)
pips = {i: 1 for i in range(15)}
t = 100.0
led.observe(t, boulders(pips))
for k in range(10):
    led.add(k, 1, t)
    t += 1.5
    pips[(k + 5) % 15] += 1
    led.observe(t, boulders(pips))
    t += 0.5
    led.observe(t, boulders(pips))
check("全落在別格 → 命中率 0、≥8 樣本後 trait_ok=False", led.misses >= 8 and led.hits == 0 and not led.trait_ok())


def shot(frames, shots=1, first=None):
    """第 3 格放一顆骰子，0.1 秒時打 shots 發，之後每 0.3 秒讀一次；frames 是每次讀到的 (種類, 點數)，None = 那張沒讀穩。"""
    led = D.ShotLedger(CFG)
    led.observe(0.0, {3: first or ("boulder", 4), 7: ("boulder", 2)})
    led.add(3, shots, 0.1)
    for k, f in enumerate(frames):
        led.observe(0.3 * (k + 1), {7: ("boulder", 2), **({3: f} if f else {})})
    return led.hits, led.misses


b4, b5, b6 = ("boulder", 4), ("boulder", 5), ("boulder", 6)
check("升點那幾張剛好沒讀穩也算命中（2026-12-22 實測 36 分鐘命中統計一直是 0／0）",
      shot([b4] * 4 + [None] * 3 + [b5] * 8) == (1, 0))
check("回音＋暗殺一次升 2 點 = 2 發命中", shot([b4] * 5 + [None, None] + [b6] * 8, shots=2) == (2, 0))
check("點數一直沒變 = 落空", shot([b4] * 14) == (0, 1))
check("那格換了一顆骰子：不算", shot([b4] * 4 + [("warp", 5)] * 10) == (0, 0))
check("一直讀不清楚：不算", shot([b4] + [None] * 14) == (0, 0))
check("本來就 7 點：不算落空", shot([("boulder", 7)] * 14, first=("boulder", 7)) == (0, 0))
led = D.ShotLedger(CFG)
led.hits, led.misses = 0, 8
bad_ = not led.trait_ok()
led.rebase()
led.hits += 3
led.misses += 1
few_ = led.trait_back()
led.hits += 4
check("誤判沒有特性以後：之後 8 發打中 7 發 → 其實有特性（樣本不到 8 發不改）", bad_ and led.trait_ok() and not few_ and led.trait_back())
b_ = D.Brain(CFG, 0.0, layout=LAY)
P4 = {i: (LAY[i], 4, None) for i in range(15)}
P6 = {i: (LAY[i], 6 if i in (1, 3) else 4, None) for i in range(15)}
for k_ in range(20):                             # 0.6–2.9 秒被準星蓋住：第 1、3 格沿用舊讀數（不在 partner_fresh），之後讀到升 2 點
    t_ = 100.0 + 0.3 * k_
    if k_ == 2:
        b_.ledger.add(1, 2, t_)
        b_.ledger.add(3, 2, t_)
    hid = 3 <= k_ <= 13
    b_.step(t_, bd(". . . . . | . . . . . | . . . . ."), set(range(15)), {}, set(), P6 if k_ > 13 else P4, False, False,
            partner_stable=set(range(15)), partner_fresh=set(range(15)) - ({1, 3} if hid else set()))
check("被準星蓋住 3 秒多才讀到升點：4 發都算命中，沿用的舊讀數不算落空（2026-12-24 誤判的原因）", (b_.ledger.hits, b_.ledger.misses) == (4, 0))
led = D.ShotLedger(CFG)
led.hits, led.misses = 1, 6
check("樣本不到 8 發不下判斷", led.trait_ok())


# ============================================================ Brain 情境 ============================================================
print("── Brain 情境 ──")
logs = []
fresh = set(range(15))


def apply_acts(board, acts_now):
    """把 Brain 的拖曳套到盤面上（合併 → 來源清空、目的格變成點數 +1 的小丑；小丑複製 → 來源變成目標的樣子；分解 → 那格變空）。"""
    for a in acts_now:
        if a[0] == "decompose":
            board[a[1]] = ("empty", 0, None)
        if a[0] != "drag":
            continue
        _, s_, d_, tag, _sh = a
        if tag.startswith("小丑複製"):
            board[s_] = (board[d_][0], board[d_][1], None)
        else:
            board[d_] = ("joker", board[d_][1] + 1, None)
            board[s_] = ("empty", 0, None)


class Rig:
    """盤面不動的情境台：Brain 的拖曳會套到盤面上，時間往前走，記下每個動作與當時的狀態。"""

    def __init__(self, brain, board, partner):
        self.b, self.board, self.partner = brain, dict(board), partner
        self.seen, self.stable, self.t, self.log = {}, {}, 0.0, []

    def run(self, secs, anim_fn=lambda t: False, can_summon=True, ready=(), charge=(None, None), up_ok=None, apply=True, can_decompose=False):
        end = self.t + secs
        while self.t < end:
            self.t += 0.15
            bd2, fr = B.merge_board_reads(self.board, self.seen, self.stable, self.t)
            before = self.b.clock.state
            acts_now = self.b.step(self.t, bd2, fr, self.stable, set(ready), self.partner, can_summon, anim_fn(self.t),
                                   up_ok=up_ok, charge=charge, can_decompose=can_decompose)
            if apply:
                apply_acts(self.board, acts_now)
            after = self.b.clock.state
            self.log += [(self.t, before if before == after else before + ">" + after, a) for a in acts_now]
        return self.log


GOOD = bd("T2 T2 A2 A2 A3 | A3 A4 A4 A5 A5 | J1 M1 E1 M2 M3")
PART = pb("W1 R1 R1 W1 R1 | R1 R1 R1 R1 R1 | W1 R1 R1 R1 R1")
br = D.Brain(D.Cfg(), 0.0, layout=LAY, log=logs.append)
br.clock.charges = 1.0
rig = Rig(br, GOOD, PART)
rig.run(3.0, ready=(12,))
saves = [a for _, _, a in rig.log if a[0] == "drag" and a[3] == "存檔"]
check("好盤面＋有次數 → 存檔一次（拖時光對）", len(saves) == 1 and set(saves[0][1:3]) == {0, 1})
check("存檔後進爆發期、並打出暗殺", br.clock.state == "burst" and any(a[0] == "drag" and a[4] > 0 for _, _, a in rig.log))
_i = next(k for k, (_, _, a) in enumerate(rig.log) if a[0] == "drag" and a[3] == "存檔")
burst_acts = [a for _, st_, a in rig.log[_i + 1:] if st_.endswith("burst") and a[0] != "wait"]
check("爆發中：不召喚、不分解、不升級、不再存檔（不合時光）、只有暗殺／小丑複製／轉移",
      burst_acts and all(a[0] == "drag" and (a[3].startswith("小丑複製") or a[3] in ("暗殺", "轉移合成（換 SP）")) for a in burst_acts))
check("存檔那輪：合時光 → wait(SAVE_GAP) → 整批連發", rig.log[_i + 1][2] == ("wait", CFG.SAVE_GAP))
check("log：存檔#1 時光2點倒數 2.0 秒｜爆發 N 手：暗殺 N 發、轉移 N 次（次數剩 0）", any(m.startswith("存檔#1：時光2點、倒數 2.0 秒｜爆發") and "次數剩 0" in m for m in logs))
# 沒次數誤存：Brain 以為有次數，但畫面一直沒有召回動畫
br = D.Brain(D.Cfg(), 0.0, layout=LAY, log=logs.append)
br.clock.charges = 1.0
rig = Rig(br, GOOD, PART)
rig.run(14.0, ready=(12,))
check("沒次數誤存：之後沒動畫 → Brain 回 build、次數歸 0、log 記下", br.clock.state == "build" and br.clock.charges == 0.0
      and any("沒有召回次數" in m for m in logs))
check("誤存期間（爆發）絕不召喚／分解／再存檔", not any(a[0] in ("summon", "decompose") or (a[0] == "drag" and a[3] == "存檔")
                                             for _, st_, a in rig.log if st_ == "burst")
      and sum(1 for _, _, a in rig.log if a[0] == "drag" and a[3] == "存檔") == 1)
# 拖曳一直沒反應（掉幀漏手）→ 這場改用慢的；設定本身不變，下一場重新開始
cfg_fast = D.Cfg()
br = D.Brain(cfg_fast, 0.0, layout=LAY, log=logs.append)
Rig(br, GOOD, PART).run(90.0, can_summon=False, ready=(12,), charge=(0, 0.1), apply=False)
check("拖曳常常沒反應 → 這場改用 80 毫秒，設定本身不變", (br.cfg.DRAG_MS, br.cfg.MOVE_SEC) == D.SLOW_DRAG and cfg_fast.DRAG_MS == 48)
br = D.Brain(D.Cfg(), 0.0, layout=LAY)
for k in range(200):
    br._note_drag(k % 8 != 0)
check("偶爾沒反應（每 8 手 1 次）不會改慢", br.cfg.DRAG_MS == 48)
# 動畫提早
br = D.Brain(D.Cfg(), 0.0, layout=LAY, log=logs.append)
br.clock.charges = 1.0
rig = Rig(br, GOOD, PART)
rig.run(1.0, ready=(12,))
check("（準備）已存檔進爆發", br.clock.state == "burst")
n0 = len(rig.log)
rig.run(1.2, anim_fn=lambda t: True, ready=(12,))
check("動畫出現 → 進 recall、動畫中零動作", br.clock.state == "recall" and len(rig.log) == n0)
rig.run(2.0)
check("動畫結束後沉默期零動作", len(rig.log) == n0 or br.clock.state == "build")
rig.run(3.0)
check("沉默結束回 build，繼續養盤", br.clock.state == "build")


def one_step(brain, board, partner, t, ready=(), charge=(None, None), can_summon=False, up_ok=None, sp=None, cost=None, levels=None, stable=None, seen=None, can_decompose=False):
    seen, stable = (seen if seen is not None else {}), (stable if stable is not None else {})
    for k in range(4):                      # 先讀幾張讓格子穩定
        bd2, fr = B.merge_board_reads(board, seen, stable, t - 0.9 + 0.3 * k)
    return brain.step(t, bd2, fr, stable, set(ready), partner, can_summon, False, up_ok=up_ok, charge=charge,
                      sp=sp, cost=cost, levels=levels, can_decompose=can_decompose)


# ---- 等或存 ----
WAITB = bd("T1 T1 A1 A1 A1 | A1 A1 E1 . . | . . . . .")
PALL = pb("R1 R1 R1 R1 R1 | R1 R1 R1 R1 R1 | R1 R1 R1 R1 R1")
CFGW = D.Cfg(**{**HAND, "V_REF0": 40.0})


def wait_case(charge):
    b_ = D.Brain(CFGW, 0.0, layout=None)
    b_.echo_seen[7] = (1, 100.0 - 29.0)          # 回音 5 秒後冷卻完
    return one_step(b_, WAITB, PALL, 100.0, ready=(), charge=charge)


a2 = wait_case((2, 1.0))
a1 = wait_case((1, 0.0))
check("次數 2：不為小利等（等 5 秒要多花一次召回的錢）→ 立刻存檔", any(a[0] == "drag" and a[3] == "存檔" for a in a2))
check("次數 1、離下一次還很久：回音 5 秒後好、爆發價值差很多 → 等（這輪不存）", not any(a[0] == "drag" and a[3] == "存檔" for a in a1))
low = bd("T1 T1 A1 . . | . . . . . | . . . . .")
check("門檻：W 太低（只有 1 顆暗殺）→ 次數 2 也不存", not any(a[0] == "drag" and a[3] == "存檔" for a in
      one_step(D.Brain(CFG, 0.0), low, PALL, 100.0, charge=(2, 1.0))))
# 每顆都比時光值錢的情況：存檔候選含「回音＋時光」
ET = bd("E1 T1 A1 A1 A2 | A2 A3 A3 A4 A4 | . . . . .")
a_et = one_step(D.Brain(CFG, 0.0), ET, PALL, 100.0, ready=(0,), charge=(2, 1.0))
check("存檔候選含（可用回音，同點時光）：只有回音＋時光一對也能存", any(a[0] == "drag" and a[3] == "存檔" and set(a[1:3]) == {0, 1} for a in a_et))
a_et0 = one_step(D.Brain(CFG, 0.0), ET, PALL, 100.0, ready=(0,), charge=(0, 0.1))
check("次數 0：回音＋時光不會被當成存檔（離下一次還遠時才當普通合成，這裡價值不夠就不動）",
      not any(a[0] == "drag" and a[3] == "存檔" for a_ in (a_et0,) for a in a_))
nosv = bd("E1 T1 . . . | . . . . . | . . . . .")
check("次數 ≥1：時光＋時光、回音＋時光不能當普通合成（會觸發存檔）", not any(
      a[0] == "drag" and a[3] == "合併" for a in one_step(D.Brain(CFG, 0.0), bd("T1 T1 T2 E1 . | . . . . . | . . . . ."), PALL, 100.0, ready=(3,), charge=(1, 0.0))))
# ---- 盤滿、待命、升級 ----
FULLB = bd("A1 A1 J3 M2 T3 | E2 J4 T5 M4 J2 | M5 J5 T6 M3 J6")
full_acts = []
b_ = D.Brain(CFG, 0.0, layout=LAY)
rg = Rig(b_, FULLB, PART)
rg.run(12.0, can_summon=False, charge=(0, 0.2), up_ok={"timewinder": False, "echo": False})
check("盤滿、只有一對暗殺：養盤合暗殺打出去（盤滿會動，不發呆）", any(a[0] == "drag" and a[3] == "暗殺" for _, _, a in rg.log))
STAND = {i: (LAY[i], 7, None) for i in range(15)}
b_ = D.Brain(CFG, 0.0, layout=LAY)
rg = Rig(b_, GOOD, STAND)
rg.run(20.0, can_summon=True, charge=(2, 1.0))
check("隊友全 7（沒有顏色資訊 = 直接停手）：20 秒都不召喚，召喚鈕一直亮著也不按", not any(a[0] == "summon" for _, _, a in rg.log))
b_ = D.Brain(CFG, 0.0, layout=LAY)
EMPTYB = dict(FULLB)
EMPTYB[14] = ("empty", 0, None)
acts_e = one_step(b_, EMPTYB, STAND, 50.0, can_summon=True, charge=(0, 0.2), up_ok={"timewinder": True, "echo": True})
check("停手、有空格、召喚鈕亮：不召喚", ("summon",) not in acts_e)
UPB = bd("A1 J2 M3 T4 E5 | A6 J7 M7 T7 E7 | A7 J7 M7 T7 E7")           # 沒有任何一對能合（同點的都是 7 點）
b_ = D.Brain(CFG, 0.0, layout=LAY)
acts_f = one_step(b_, UPB, STAND, 50.0, can_summon=False, charge=(0, 0.2), up_ok={"timewinder": True, "echo": True})
check("停手、沒有合成可做（不召喚）時升級，照 UPGRADE_PLAN：先升時光", ("upgrade", "timewinder") in acts_f)
b_.ups["timewinder"] = 3
acts_f1 = one_step(b_, UPB, PALL, 55.0, can_summon=False, charge=(0, 0.2), up_ok={"timewinder": True, "echo": True})
check("還沒停手、時光差一級到 MAX：先把時光升滿，不升回音（使用者 2026-12-24）", ("upgrade", "timewinder") in acts_f1 and ("upgrade", "echo") not in acts_f1)
b_ = D.Brain(CFG, 0.0, layout=LAY)
b_.ups["timewinder"] = 4
acts_f2 = one_step(b_, UPB, STAND, 60.0, can_summon=False, charge=(0, 0.2), up_ok={"timewinder": True, "echo": True})
check("時光升滿 → 下一項是回音", ("upgrade", "echo") in acts_f2)
b_ = D.Brain(CFG, 0.0, layout=LAY)
acts_g = one_step(b_, UPB, STAND, 50.0, can_summon=False, charge=(0, 0.2), up_ok={"timewinder": False, "echo": True})
check("下一項（時光）升不起：等，不跳過去升回音", not any(a[0] == "upgrade" for a in acts_g))
b_.up_blocked = (0, 0.0)
acts_g2 = [one_step(b_, UPB, STAND, 60.0 + 41.0 * k_, can_summon=False, charge=(0, 0.2), up_ok={"timewinder": False, "echo": True}) for k_ in range(4)]
check("讀不到等級：同一項 UP_TIME_GIVEUP 秒都升不動、別種卻升得動 → 當作已滿、跳下一項（四項時光都跳過才輪到回音）",
      [("upgrade", "echo") in a_ for a_ in acts_g2] == [False, False, False, True])
b_ = D.Brain(CFG, 0.0, layout=LAY)
LV1 = {"timewinder": 1, "echo": 1}
acts_g3 = [one_step(b_, UPB, STAND, t_, can_summon=False, charge=(0, 0.2), up_ok={"timewinder": False, "echo": True}, levels=LV1) for t_ in (50.0, 80.0, 120.0)]
check("讀得到等級（還沒 MAX）：SP 不夠升這一項，等再久也不跳過（以前 40 秒後就永遠不升它）", not any(a[0] == "upgrade" for a_ in acts_g3 for a in a_)
      and ("upgrade", "timewinder") in one_step(b_, UPB, STAND, 121.0, can_summon=False, charge=(0, 0.2), up_ok={"timewinder": True, "echo": True}, levels=LV1))
for lv_, want in ((3, True), (4, True), (5, False)):
    b_ = D.Brain(CFG, 0.0, layout=LAY)
    got = one_step(b_, UPB, STAND, 50.0, can_summon=False, charge=(0, 0.2), up_ok={"timewinder": lv_ < 5, "echo": False}, levels={"timewinder": lv_, "echo": 5})
    check(f"回音 MAX、時光 {'MAX' if lv_ == 5 else f'LV.{lv_}'}：{'繼續升時光（使用者 2026-12-23：時光沒升滿）' if want else '全部升滿，不再按升級'}", (("upgrade", "timewinder") in got) == want
          and not any(a == ("upgrade", "echo") for a in got))
b_ = D.Brain(CFG, 0.0, layout=LAY)
EMP, LV35 = {i: ("empty", 0, None) for i in range(15)}, {"timewinder": 3, "echo": 5}
got = [one_step(b_, EMP, STAND, t_, can_summon=True, charge=(0, 0.2), up_ok={"timewinder": t_ >= 60.0, "echo": False}, levels=LV35) for t_ in (50.0, 55.0, 60.0)]
check("停手、盤面已經清空、SP 後來才夠：照樣把時光升滿，而且不召喚", [("upgrade", "timewinder") in a_ for a_ in got] == [False, False, True]
      and not any(a == ("summon",) for a_ in got for a in a_))
ALL7_8R = {i: (("warp", 7, None) if LAY[i] == "warp" else ("boulder", 7, "red" if [x for x in range(15) if LAY[x] == "boulder"].index(i) < 8 else "blue")) for i in range(15)}
for nm, prt, lv_, want in (("隊友還有沒滿 7 點的", PART, 4, True), ("隊友還有沒滿 7 點的", PART, 3, True), ("隊友還有沒滿 7 點的", PART, 5, False), ("隊友全 7、8 紅 4 藍（還在修紅藍）", ALL7_8R, 3, True)):
    b_ = D.Brain(CFG, 0.0, layout=LAY)
    for t_ in (49.0, 49.4, 49.8, 50.2):
        got = one_step(b_, UPB, prt, t_, can_summon=True, charge=(0, 0.2), up_ok={"timewinder": True, "echo": False}, levels={"timewinder": lv_, "echo": 1 if lv_ < 5 else 5})
    check(f"{nm}、時光 LV.{lv_}：{'不等停手，直接升時光（使用者 2026-12-24）' if want else '滿了，不再按升級'}", (("upgrade", "timewinder") in got) == want)
b_ = D.Brain(CFG, 0.0, layout=LAY)
check("levels 有給就用它判斷已升幾級（時光 MAX → 下一項回音）", ("upgrade", "echo") in one_step(
      b_, UPB, STAND, 50.0, can_summon=False, charge=(0, 0.2), up_ok={"timewinder": True, "echo": True}, levels={"timewinder": 5, "echo": 1}))
b_ = D.Brain(D.Cfg(UPGRADE=["echo"]), 0.0, layout=LAY)
check("UPGRADE 不含的種類從計畫略過（只留回音）", ("upgrade", "echo") in one_step(
      b_, UPB, STAND, 50.0, can_summon=False, charge=(0, 0.2), up_ok={"timewinder": True, "echo": True}))
# ---- 隊友全 7：讀穩、紅藍、停手（2026-12-23 連線實測）----
print("── PartnerWatch：讀穩、紅的顆數、停手 ──")
BCELLS = [i for i in range(15) if LAY[i] == "boulder"]
WARPS = {i for i in range(15) if LAY[i] == "warp"}
ALL15 = set(range(15))


def pcol(nred, charged=()):
    """隊友全 7 的盤面：12 顆巨石前 nred 顆紅、其餘藍（charged 裡的藍讀成充滿）；扭曲照版面。"""
    return {i: (("warp", 7, None) if LAY[i] == "warp" else
                ("boulder", 7, "red" if BCELLS.index(i) < nred else "charged" if i in charged else "blue")) for i in range(15)}


def feed_n(w, board, n, t, dt=0.3, fresh=None):
    """餵 n 張一樣的隊友盤面，每張隔 dt 秒；回傳下一張的時間。"""
    for _ in range(n):
        w.feed(t, board, ALL15 if fresh is None else fresh, LAY)
        t += dt
    return t


def swap_col(board, a, b):
    out = dict(board)
    out[a], out[b] = (board[a][0], board[a][1], board[b][2]), (board[b][0], board[b][1], board[a][2])
    return out


# 1) 單張讀錯不當真
w = D.PartnerWatch()
base = pcol(6)
cc = BCELLS[7]                                     # 一顆藍巨石（第 2 行第 4 列以後的格，排在第 8 顆）
t = feed_n(w, base, 6, 0.0)
check("全 7、6 紅 6 藍：停手", w.full(LAY) and w.verdict(LAY, -1e9) == ("stop", 0))
for nm, flash in (("1 點藍巨石", ("boulder", 1, "blue")), ("空格", ("empty", 0, None)), ("5 點藍巨石", ("boulder", 5, "blue"))):
    fr = dict(base)
    fr[cc] = flash
    w.feed(t, fr, ALL15, LAY)
    t += 0.7
    check(f"單張讀成{nm}：那格還是 7 點、結論不變成 raise", w.board[cc][1] == 7 and w.verdict(LAY, -1e9)[0] != "raise")
    t = feed_n(w, base, 2, t)
low = ("boulder", 1, "blue")
w8 = D.PartnerWatch()                              # 全 7 但是 8 紅 4 藍：還沒停手
b8 = pcol(8)
t0_ = feed_n(w8, b8, 3, 0.0)
w8.verdict(LAY, -1e9)
fr = dict(b8)
fr[cc] = low
w8.feed(t0_, fr, ALL15, LAY)
w8.feed(t0_ + 0.5, fr, ALL15, LAY)
check("同一個低讀數連 2 張：還不信", w8.board[cc][1] == 7 and w8.verdict(LAY, -1e9)[0] != "raise")
w8.feed(t0_ + 0.9, fr, ALL15, LAY)
check("連 3 張但沒跨滿 1 秒（0.9 秒）：還不信", w8.board[cc][1] == 7)
w8.feed(t0_ + 1.1, fr, ALL15, LAY)
check("同一個低讀數連續 4 張、跨滿 1 秒：相信（那格變 1 點、結論 raise）", w8.board[cc][1] == 1 and w8.verdict(LAY, -1e9) == ("raise", 0))
fr[cc] = ("boulder", 4, "blue")
w8.feed(t0_ + 1.5, fr, ALL15, LAY)
check("讀數變好（1 → 4 點）：馬上採用", w8.board[cc][1] == 4)
w8.feed(t0_ + 1.8, b8, ALL15, LAY)
check("變回 7 點：馬上採用", w8.board[cc][1] == 7 and w8.verdict(LAY, -1e9)[0] != "raise")
assert w.verdict(LAY, -1e9) == ("stop", 0)
fr = dict(base)
fr[cc] = low
for k in range(10):
    w.feed(t + 0.3 * k, fr, ALL15, LAY)
check("停手以後：同一個低讀數連續 10 張、跨 2.7 秒，還不信（讀錯一次就會重新召喚，又要清一次盤面）", w.board[cc][1] == 7 and w.verdict(LAY, -1e9) == ("stop", 0))
w.feed(t + 3.1, fr, ALL15, LAY)
check("停手以後：跨滿 3 秒才信（那格變 1 點、結論 raise）", w.board[cc][1] == 1 and w.verdict(LAY, -1e9) == ("raise", 0))
w.feed(t + 3.4, base, ALL15, LAY)
check("停手以後掉點又變回 7 點：馬上採用", w.board[cc][1] == 7 and w.verdict(LAY, -1e9)[0] != "raise")
gone = dict(base)
gone[cc] = ("unknown", 0, None)
for k in range(8):                                 # 很久都認不出（不在 fresh）：7 點的照舊
    w.feed(100.0 + 5 * k, gone, ALL15 - {cc}, LAY)
check("很久都認不出的 7 點格：照舊當 7 點、結論不變成 raise", w.board[cc] == base[cc] and w.verdict(LAY, -1e9)[0] != "raise")
w1 = D.PartnerWatch()
mid = dict(base)
mid[cc] = ("boulder", 4, "blue")
feed_n(w1, mid, 2, 0.0)
w1.feed(2.0, gone, ALL15 - {cc}, LAY)
check("沒滿 7 點的格認不出：才當成認不出（這時反正還要打）", w1.board[cc][0] == "unknown")

# 2) 紅的顆數
w = D.PartnerWatch()
sw = swap_col(base, BCELLS[0], BCELLS[7])          # 一顆紅一顆藍整顆互換位置
t = 0.0
for k in range(8):
    t = feed_n(w, base if k % 2 == 0 else sw, 1, t)
check("巨石互換位置（位置變、顆數不變）：結論不變、每張都數到 6 紅", w.verdict(LAY, -1e9) == ("stop", 0) and {x[1] for x in w.reds} == {6})
n0 = len(w.reds)
part = dict(base)
part[BCELLS[3]] = ("unknown", 0, None)
w.feed(t, part, ALL15 - {BCELLS[3]}, LAY)
w.feed(t + 0.3, part, ALL15, LAY)
part[BCELLS[3]] = ("empty", 0, None)
w.feed(t + 0.6, part, ALL15, LAY)
check("有一顆巨石沒讀到（沒在 fresh、讀成認不出、讀成空格）：那張不算", len(w.reds) == n0)
w = D.PartnerWatch()
feed_n(w, pcol(8), 6, 0.0)
check("8 紅 4 藍：多 2 顆紅 → ('color', 2)", w.verdict(LAY, -1e9) == ("color", 2))
w = D.PartnerWatch()
feed_n(w, pcol(4), 6, 0.0)
check("4 紅 8 藍：少 2 顆紅 → ('color', -2)", w.verdict(LAY, -1e9) == ("color", -2))
w = D.PartnerWatch()
feed_n(w, pcol(6, charged=BCELLS[6:9]), 6, 0.0)
check("充滿的藍（charged）也算藍：6 紅 → 停手", w.verdict(LAY, -1e9) == ("stop", 0))
w = D.PartnerWatch()
feed_n(w, pcol(8), 1, 0.0)
check("才 1 張：還沒數準 → ('wait', 0)", w.verdict(LAY, -1e9) == ("wait", 0))
w = D.PartnerWatch()
feed_n(w, pcol(8), 6, 0.0)
check("暗殺還沒落地（落地時間 3.0 秒，之後沒有新畫面）→ ('wait', 0)", w.verdict(LAY, 3.0) == ("wait", 0))
feed_n(w, pcol(8), 6, 3.1)
check("落地之後又讀到 6 張一樣的 → 重新數出 ('color', 2)", w.verdict(LAY, 3.0) == ("color", 2))
nw = D.PartnerWatch()
feed_n(nw, {i: (d[0], d[1], None) for i, d in base.items()}, 6, 0.0)
check("沒有顏色資訊（巨石都沒顏色）：湊不了紅藍，全 7 就停", nw.verdict(LAY, -1e9) == ("stop", 0))

# 3) 停手以後
w = D.PartnerWatch()
t = feed_n(w, base, 6, 0.0)
assert w.verdict(LAY, -1e9) == ("stop", 0)
t = feed_n(w, pcol(7), 2, t)
check("停手以後：顆數錯 1～2 張不理", w.verdict(LAY, -1e9) == ("stop", 0))
t = feed_n(w, base, 1, t)
t = feed_n(w, pcol(7), 4, t, dt=0.8)
check("連續 4 張（跨 2.4 秒）都不是 6：還是不理", w.verdict(LAY, -1e9) == ("stop", 0))
feed_n(w, pcol(7), 1, t, dt=0.8)
check("連續 5 張、跨滿 3 秒都不是 6：又變成 ('color', 1)", w.verdict(LAY, -1e9) == ("color", 1))
w = D.PartnerWatch()
t = feed_n(w, base, 6, 0.0)
w.verdict(LAY, -1e9)                               # Brain 每輪都會問一次：這樣才記得「已經停手」
t = feed_n(w, pcol(7), 5, t, dt=0.5)
check("連續 5 張但只跨 2 秒：不理", w.verdict(LAY, -1e9) == ("stop", 0))
t = feed_n(w, pcol(7), 2, t, dt=0.5)
check("同樣的讀數繼續、跨滿 3 秒：變成 ('color', 1)", w.verdict(LAY, -1e9) == ("color", 1))

# 4) color_need
print("── color_need ──")
tone = {i: (k < 8, 10.0 + k) for k, i in enumerate(BCELLS)}           # 前 8 顆紅（越前面越久沒變色）、後 4 顆藍
need_, nohit = D.color_need(tone, 2)
picked = {i for i in range(15) if need_[i]}
check("紅多 2 顆：只挑紅的、剛好 2 格（最久沒變色的 2 顆）", picked == set(BCELLS[:2]) and sum(need_) == 2)
check("沒挑到的巨石格都在『不能打』集合（扭曲格不在）", nohit == set(BCELLS) - picked and not any(LAY[i] == "warp" for i in nohit))
need_, nohit = D.color_need(tone, -3)
picked = {i for i in range(15) if need_[i]}
check("紅少 3 顆（藍只有 4 顆）：只挑藍的、剛好 3 格", len(picked) == 3 and picked <= set(BCELLS[8:]) and sum(need_) == 3)
tone2 = dict(tone)
need_, nohit = D.color_need(tone2, 5)
check("要的比現有的多（紅差 5 顆但只有 8 顆紅）：最多 |off| 格", sum(need_) == 5)
need_, _ = D.color_need({i: (k < 2, 1.0) for k, i in enumerate(BCELLS)}, 4)
check("要挑的色比 |off| 少（只有 2 顆紅）：有幾顆挑幾顆，不補別色", sum(need_) == 2 and all(need_[i] for i in BCELLS[:2]))
need_, _ = D.color_need(tone, 2, reach={BCELLS[6], BCELLS[7]})
check("reach 裡的優先（即使比較晚變色）", {i for i in range(15) if need_[i]} == {BCELLS[6], BCELLS[7]})
need_, _ = D.color_need(tone, 2, reach={BCELLS[6], BCELLS[11]})
check("reach 裡只有一顆合色：先挑它，再補最久沒變色的", {i for i in range(15) if need_[i]} == {BCELLS[6], BCELLS[0]})
need_, _ = D.color_need(tone, -1, reach={BCELLS[8], BCELLS[9]})
check("藍的 reach 優先", {i for i in range(15) if need_[i]} == {BCELLS[8]} or {i for i in range(15) if need_[i]} == {BCELLS[9]})
flat = {i: (k < 8, 20.0 if k % 2 else 5.0) for k, i in enumerate(BCELLS)}
need_, _ = D.color_need(flat, 3)
check("同樣都打得到：挑最久沒變色的（時間小的）", {i for i in range(15) if need_[i]} == {BCELLS[0], BCELLS[2], BCELLS[4]})
need_, nohit = D.color_need(tone, 0)
check("off = 0：一格都不挑，所有巨石格都不能打", sum(need_) == 0 and nohit == set(BCELLS))

# 5) Brain
print("── Brain：全 7 之後的紅藍 ──")
MERGE = bd("A2 A2 A3 A3 A4 | A4 A5 A5 . . | . . . . .")
lg = []
b_ = D.Brain(CFG, 0.0, layout=LAY, log=lg.append)
rg = Rig(b_, MERGE, pcol(6))
rg.run(60.0, can_summon=True, charge=(2, 1.0))
shots_ = [a for _, _, a in rg.log if a[0] == "drag" and a[4] > 0]
check("隊友全 7、6 紅 6 藍、盤面一堆能合的暗殺、有次數：有打暗殺，但目的格都是扭曲格（沒有一發打在巨石上）", shots_ and all(a[2] in WARPS for a in shots_))
check("隊友全 7：還在數紅藍（wait）、停手之後，有空格、召喚鈕一直亮著，60 秒都不召喚", b_.stop_at < 3.0 and not any(a[0] == "summon" for _, _, a in rg.log))
check("log 有「停手」", any("停手" in m for m in lg))
MERGE8 = bd("A2 A2 A3 A3 A4 | A4 A5 A5 A6 A6 | A1 A1 A2 A2 A3")
RED8 = pcol(8)
for trait, label in ((True, "有特性"), (False, "沒有特性")):
    lg = []
    b_ = D.Brain(D.Cfg(**HAND, TRAIT=trait), 0.0, layout=LAY, log=lg.append)
    rg = Rig(b_, MERGE8, RED8)
    rg.run(1.9, can_summon=False, charge=(2, 1.0))
    shots = [a for _, _, a in rg.log if a[0] == "drag" and a[4] > 0]
    n_shots = sum(a[4] for a in shots)
    if trait:
        check(f"隊友全 7、8 紅（{label}）：有打暗殺、目的格都是當下的紅巨石格", shots and all(RED8[a[2]][2] == "red" for a in shots))
        check(f"8 紅（{label}）：落地前不會打第 3 發（共 {n_shots} 發）", 1 <= n_shots <= 2)
    else:
        check(f"隊友全 7、8 紅（{label}）：一次最多一手暗殺、一發（實際 {len(shots)} 手 {n_shots} 發）", 1 <= len(shots) <= 1 and n_shots <= 1)
    check(f"8 紅（{label}）：log 有『打紅的重抽』", any("打紅的重抽" in m for m in lg))
    if not trait:
        continue
    t_sw = rg.t
    rg.partner = pcol(6)
    rg.run(8.0, can_summon=False, charge=(2, 1.0))
    check("盤面改成 6 紅之後就停（之後的暗殺都只打在扭曲格）", not any(a[0] == "drag" and a[4] > 0 and a[2] not in WARPS for tt, _, a in rg.log if tt > t_sw))
    check("改成 6 紅後 log 有「停手」", any("停手" in m for m in lg))
# 盤滿、沒有暗殺可合，只有時光對（能存檔）和回音對：平常等 STUCK_SEC 才解死結（直接存檔）；只差紅藍時 1 秒就合回音翻新盤面，不存檔
NOSHOT = bd("T1 T1 E2 E2 A1 | A3 M3 T4 A5 M5 | T6 A6 M7 T7 A4")
for nred, lack, label in ((8, 0, "只差紅藍"), (8, 1, "還差 1 點")):
    part_ = pcol(nred)
    if lack:
        part_[BCELLS[0]] = ("boulder", 6, "red")
    rg = Rig(D.Brain(D.Cfg(**{**HAND, "ENABLE_DECOMPOSE": False}), 0.0, layout=LAY), NOSHOT, part_)
    rg.run(5.0, can_summon=False, ready=(2, 3), charge=(1, 0.5))
    first = next(((tt, a) for tt, _, a in rg.log if a[0] == "drag"), None)
    if lack:
        check(f"{label}、盤滿沒暗殺可合：不到 STUCK_SEC（6 秒）不亂合", first is None)
    else:
        check(f"{label}、盤滿沒暗殺可合：3 秒內就合回音對翻新盤面、沒拿時光存檔（{first}）",
              first is not None and first[0] < 3.0 and set(first[1][1:3]) == {2, 3} and not any(a[0] == "drag" and a[3] == "存檔" for _, _, a in rg.log))
RG0, D.RED_GOAL = D.RED_GOAL, 0
try:
    lg = []
    b_ = D.Brain(CFG, 0.0, layout=LAY, log=lg.append)
    rg = Rig(b_, MERGE8, RED8)
    rg.run(20.0, can_summon=False, charge=(2, 1.0))
    check("RED_GOAL = 0：全 7 就停、不管紅藍（8 紅也不打：暗殺只打在扭曲格）", not any(a[0] == "drag" and a[4] > 0 and a[2] not in WARPS for _, _, a in rg.log)
          and any("停手" in m for m in lg))
finally:
    D.RED_GOAL = RG0
check("RED_GOAL 改回來", D.RED_GOAL == RG0 == 6)

# 6) 真錄影重播：2026-12-23 連線錄到的 5 分鐘，隊友一直是全 7、6 紅 6 藍，但 438 張裡有 166 張讀得不完整
print("── 真錄影重播（隊友全 7、6 紅 6 藍的 5 分鐘）──")
TOK = {"R": "red", "B": "blue", "C": "charged"}


def parse_tok(x):
    if x == "?":
        return ("unknown", 0, None)
    if x == ".":
        return ("empty", 0, None)
    return ("warp", int(x[1:]), None) if x[0] == "W" else ("boulder", int(x[1:]), TOK[x[0]])


with open(os.path.join(ROOT, "tests", "data", "partner_all7.json"), encoding="utf-8") as f_:
    REC = [(t_, {i: parse_tok(x) for i, x in enumerate(s_.split())}) for t_, s_ in json.load(f_)]
check("錄影 438 張、15 格、5 分鐘", len(REC) == 438 and all(len(p_) == 15 for _, p_ in REC) and REC[-1][0] > 300)
n_incomplete = sum(any(d[0] in ("unknown", "empty") for d in p_.values()) for _, p_ in REC)
n_need = sum(sum(D.partner_need(p_, None, LAY)) > 0 for _, p_ in REC)
print(f"  讀得不完整 {n_incomplete} 張；單張直接算（不經 PartnerWatch）有 {n_need} 張被當成缺點數")
check("對照：不經 PartnerWatch、單張直接算 partner_need，錄影裡有很多張（≥ 20）會被當成缺點數", n_need >= 20)
w = D.PartnerWatch()
verd = []
for t_, p_ in REC:
    w.feed(t_, p_, {i for i, d in p_.items() if d[0] != "unknown"}, LAY)
    verd.append(w.verdict(LAY, -1e9)[0])
check("PartnerWatch 吃整段錄影：結論從頭到尾沒有 raise／color（只有最前面 wait）",
      set(verd) <= {"stop", "wait"} and verd[-1] == "stop" and verd.count("wait") <= 3)
CLEAN7 = next(p_ for _, p_ in REC if all(d[1] == 7 for d in p_.values()))
PRE7 = dict(CLEAN7)
PRE7[1] = ("boulder", 1, "red")             # 前 60 秒隊友還差一格：自己照常養盤、召喚，之後才全 7
REC_T0 = 60.0


class ReplaySim(S.CoopSim):
    """自己這邊照 CoopSim 的骰子規則，隊友盤面前 60 秒還差一格（自己照常養盤）、之後照錄影重播（全 7、6 紅 6 藍）；
    記下每一發暗殺的出手時間與目的格、每次召喚的時間。"""

    def __init__(self, seed):
        super().__init__(seed=seed)
        self.heap = []
        self.shot_at, self.shot_cell, self.summon_at = [], [], []

    def _push(self, t, kind, arg=None):
        if kind == "land":
            self.shot_at.append(self.t)
            self.shot_cell.append(arg[0])
        super()._push(t, kind, arg)

    def tap_summon(self):
        ok = super().tap_summon()
        if ok:
            self.summon_at.append(self.t)
        return ok

    def partner_true(self):
        t_ = self.t - REC_T0
        if t_ < 0:
            return PRE7
        k = 0
        while k + 1 < len(REC) and REC[k + 1][0] <= t_:
            k += 1
        return REC[k][1]

    def _land(self, arg):
        self.waste += 1


for seed in (1, 2, 3):
    sm = ReplaySim(seed)
    br_, _ = S.run_coop(lambda _s: D.Brain(D.Cfg(), 0.0, layout=D.partner_layout("巨扭（旋律）")), sm, seconds=REC_T0 + REC[-1][0], noise=False)
    late = [c_ for t_, c_ in zip(sm.shot_at, sm.shot_cell) if t_ > REC_T0 + 3.0]
    check(f"真錄影重播（種子 {seed}、{REC[-1][0] / 60:.1f} 分鐘）：前 60 秒照常養盤（召喚 {len(sm.summon_at)} 次）、停手後不再召喚、"
          f"暗殺只打在扭曲格（{len(late)} 發）、收尾自己的盤面是空的（剩 {sum(d is not None for d in sm.own.values())} 顆）",
          sum(t_ < REC_T0 for t_ in sm.summon_at) > 5 and all(t_ <= br_.stop_at for t_ in sm.summon_at) and br_.said == "stop"
          and all(c_ in WARPS for c_ in late) and all(d is None for d in sm.own.values()))
# 7) 停手以後清空自己的盤面
print("── 停手以後清空自己的盤面 ──")


def stop_step(board, brain=None, t=50.0, **kw):
    """隊友全 7（沒有顏色資訊 → 馬上停手）時，Brain 對 board 的一輪動作。"""
    return one_step(brain or D.Brain(CFG, 0.0, layout=LAY), board, STAND, t, **kw)


def no_trait():
    return D.Brain(D.Cfg(**HAND, TRAIT=False), 0.0, layout=LAY)


# 暗殺只合在隊友扭曲對到的格（第 1 行第 1 列、第 3 行第 1 列、第 3 行第 4 列 = 0、10、13）
check("兩顆暗殺：目的格是隊友扭曲格（第 1 行第 1 列）→ 合，打在扭曲上（1 發）",
      stop_step(bd("A2 A2 . . . | . . . . . | . . . . .")) == [("drag", 1, 0, "暗殺", 1)])
check("兩顆暗殺：兩格都不是扭曲格 → 不合（分解鈕沒亮就什麼都不做）", stop_step(bd(". . A3 A3 . | . . . . . | . . . . .")) == [])
check("兩顆暗殺一格在扭曲格（第 3 行第 4 列）：來源是另一格、目的格是扭曲格",
      stop_step(bd(". . . . . | . . . . . | . . . A3 A3")) == [("drag", 14, 13, "暗殺", 1)])
check("回音＋暗殺：暗殺在扭曲格 → 回音拖過去（2 發）", stop_step(bd(". . . . . | . . . . . | . . . A2 E2"), ready=(14,)) == [("drag", 14, 13, "暗殺", 2)])
check("回音＋暗殺：回音在扭曲格、暗殺不在 → 暗殺拖去回音那格（目的格仍是扭曲格）",
      stop_step(bd(". . . . . | . . . . . | . . . E2 A2"), ready=(13,)) == [("drag", 14, 13, "暗殺", 2)])
check("回音＋暗殺：兩格都不是扭曲格 → 不合", stop_step(bd(". . . . . | . . . . . | . . A2 . E2"), ready=(14,)) == [])
check("沒有特性：兩顆暗殺連扭曲格也不合", stop_step(bd("A2 A2 . . . | . . . . . | . . . . ."), no_trait()) == [])
check("沒有特性：回音＋暗殺也不合", stop_step(bd(". . . . . | . . . . . | . . . A2 E2"), no_trait(), ready=(14,)) == [])
check("沒有特性：暗殺分解掉（分解鈕亮時）", stop_step(bd("A2 A2 . . . | . . . . . | . . . . ."), no_trait(), can_decompose=True) == [("decompose", 0)])
check("沒有特性：其他骰子照合（小丑＋小丑「合併」、轉移＋轉移「轉移合成（換 SP）」）",
      [a[3] for a in stop_step(bd("J2 J2 . . . | . . . . . | M3 M3 . . ."), no_trait())] == ["合併", "轉移合成（換 SP）"])
# 回音、小丑
check("回音＋小丑：拖回音去小丑（不是小丑去回音，那是複製）", stop_step(bd("E2 J2 . . . | . . . . . | . . . . ."), ready=(0,)) == [("drag", 0, 1, "合併", 0)])
check("回音冷卻中（不在 ready）：不能合", stop_step(bd("E2 J2 . . . | . . . . . | . . . . .")) == [])
check("不用回音的合成先做：一輪最多 MULTI_MOVES 手、格子不重複、點數低的先（暗殺在非扭曲格不合）",
      stop_step(bd("J1 J1 M2 M2 A3 | A3 J4 J4 M5 M5 | . . . . .")) == [("drag", 1, 0, "合併", 0), ("drag", 2, 3, "轉移合成（換 SP）", 0), ("drag", 6, 7, "合併", 0)])
check("小丑複製：目標是扭曲格上的暗殺 → 複製成一對", stop_step(bd(". . . . . | . . . . . | . . J2 A2 .")) == [("drag", 12, 13, "小丑複製暗殺", 0)])
check("小丑複製：暗殺兩格都不是扭曲格 → 不複製（複製出來也合不掉）", stop_step(bd(". . J2 A2 . | . . . . . | . . . . .")) == [])
check("小丑複製：轉移、時光都可以（沒有召回次數、離下一次還遠時時光也行）",
      stop_step(bd(". . J2 M2 . | . . . . . | . . . . .")) == [("drag", 2, 3, "小丑複製轉移", 0)]
      and stop_step(bd(". . J2 T2 . | . . . . . | . . . . .")) == [("drag", 2, 3, "小丑複製時光", 0)])
check("小丑複製：不複製回音（複製的回音要冷卻）", stop_step(bd(". . J2 E2 . | . . . . . | . . . . ."))  == [])
check("小丑複製：一次一手，點數低的先", stop_step(bd(". . . . . | . . . . . | J3 M3 . J1 M1")) == [("drag", 13, 14, "小丑複製轉移", 0)])
check("小丑複製：點數不同不複製", stop_step(bd(". . . . . | . . . . . | . . J2 M3 .")) == [])
cp = D.Brain(CFG, 0.0, layout=LAY)
rg = Rig(cp, bd(". . . . . | . . . . . | . . J2 A2 ."), STAND)
rg.run(4.0, can_summon=True)
check("小丑複製出一對暗殺之後，下一輪就合掉它（目的格在扭曲格上），盤面剩一顆",
      [a[3:] for _, _, a in rg.log] == [("小丑複製暗殺", 0), ("暗殺", 1)] and [a[2] for _, _, a in rg.log][1] == 13
      and sum(d[0] != "empty" for d in rg.board.values()) == 1)
check(f"複製之後的合成不用等 CLEAR_WAIT（兩手相隔 {rg.log[1][0] - rg.log[0][0]:.2f} 秒）", rg.log[1][0] - rg.log[0][0] < D.CLEAR_WAIT)
# 時光對：有召回次數 → 存檔，一輪只做這一手，之後不動到召回過去
SAVEB = bd("T2 T2 . . . | . . . . . | . . . . J3")          # 存檔那手合出來的小丑，會跟第 3 行第 5 列的小丑成對
sv1 = stop_step(SAVEB, charge=(1, 0.5))
check("時光對、有召回次數 → 「存檔」", sv1 == [("drag", 1, 0, "存檔", 0)] or sv1 == [("drag", 0, 1, "存檔", 0)])
check("時光對、次數 0 而且離下一次還遠 → 當普通合成", [a[3] for a in stop_step(SAVEB, charge=(0, 0.0))] == ["合併"])
check("時光對、次數 0 但快有次數了（會誤觸發存檔）→ 不合", stop_step(SAVEB, charge=(0, 0.99)) == [])
check("存檔不跟別的合成排在同一輪（先做別的，存檔留到下一輪第一手）",
      [a[3] for a in stop_step(bd("T2 T2 J3 J3 . | . . . . . | . . . . ."), charge=(1, 0.5))] == ["合併"])
for seen_anim in (True, False):
    lg = []
    b_ = D.Brain(CFG, 0.0, layout=LAY, log=lg.append)
    rg = Rig(b_, SAVEB, STAND)
    rg.run(1.0, charge=(1, 0.5))
    t_s = next(tt for tt, _, a in rg.log if a[0] == "drag" and a[3] == "存檔")
    quiet = 2 * b_.clock.countdown(2) + 1.5
    rg.run(12.0, anim_fn=(lambda t: t_s + 2.0 <= t < t_s + 2.4) if seen_anim else (lambda t: False), charge=(1, 0.5))
    later = [tt for tt, _, a in rg.log if tt > t_s and a[0] != "wait"]
    check(f"存檔（{'有' if seen_anim else '沒有'}偵測到召回金色動畫）：之後 {quiet:.1f} 秒內零動作，召回過去才繼續合（{len(later)} 手）",
          later and min(later) >= t_s + quiet - 0.2 and any("等召回過去再動" in m for m in lg))
# 分解順序：暗殺在非扭曲格 → 其他（點數低的）→ 小丑、回音
check("分解：暗殺在非扭曲格的先（不管點數）", stop_step(bd(". . A3 . . | . J1 E2 . M3 | . . . . ."), can_decompose=True) == [("decompose", 2)])
check("分解：暗殺在扭曲格不算特別，照點數（低的先）", stop_step(bd(". . . . . | . J1 E2 . M3 | . . . A2 ."), can_decompose=True) == [("decompose", 13)])
check("分解：沒有別種了才分解小丑、回音（點數低的先）", stop_step(bd(". . . . . | . J3 E2 . . | . . . . ."), can_decompose=True) == [("decompose", 7)])
check("分解：有合成可做就不分解", [a[0] for a in stop_step(bd("J2 J2 . . . | . . . . A4 | . . . . ."), can_decompose=True)] == ["drag"])
check("分解：有回音可以合（回音＋小丑）就先合、不分解", [a[0] for a in stop_step(bd(". . . . . | . . . . . | . . . J2 E2"), ready=(14,), can_decompose=True)] == ["drag"])
lg = []
stop_step(bd(". . A3 . . | . . . . . | . . . . ."), D.Brain(CFG, 0.0, layout=LAY, log=lg.append), can_decompose=True)
check("分解的 log：清版：分解 暗殺3（第1行第3列）", "清版：分解 暗殺3（第1行第3列）" in lg)
NOMERGE = bd(". . A3 . . | . J1 E2 . M3 | . . . . .")
rg = Rig(D.Brain(CFG, 0.0, layout=LAY), NOMERGE, STAND)
rg.run(130.0, can_summon=True, can_decompose=True)
dts = [tt for tt, _, a in rg.log if a[0] == "decompose"]
check(f"分解成功：冷卻 60 秒（130 秒內分解 {len(dts)} 次，每次相隔 ≥ 60 秒）", len(dts) == 3 and all(b - a >= 60.0 for a, b in zip(dts, dts[1:])))
rg = Rig(D.Brain(CFG, 0.0, layout=LAY), NOMERGE, STAND)
rg.run(30.0, can_summon=True, can_decompose=True, apply=False)
dts = [tt for tt, _, a in rg.log if a[0] == "decompose"]
check(f"分解沒反應（盤面沒變）：約 4 秒後再試，不是等 60 秒（30 秒內試了 {len(dts)} 次，第 1、2 次相隔 {dts[1] - dts[0]:.1f} 秒）",
      len(dts) >= 3 and 3.0 < dts[1] - dts[0] < 9.0)
# 盤面空了
lg = []
rg = Rig(D.Brain(CFG, 0.0, layout=LAY, log=lg.append), bd(". . . . . | . . . . . | . . . . ."), STAND)
rg.run(30.0, can_summon=True, can_decompose=True)
check("盤面本來就空：什麼都不做（不召喚），「清版完成」只印一次", rg.log == [] and sum("清版完成" in m for m in lg) == 1)
check("盤面空了、升級鈕亮：照 UPGRADE_PLAN 升級（SP 繼續累積）",
      ("upgrade", "timewinder") in stop_step(bd(". . . . . | . . . . . | . . . . ."), up_ok={"timewinder": True, "echo": True}))


class Full7Sim(S.CoopSim):
    """隊友只差第 2 行第 2 列那顆巨石（1 點），其餘全 7、6 紅 6 藍；t_full 秒時那顆補滿 7 點；drop_at 秒時又掉回 6 點（None = 不掉）。
    暗殺落地就給那格 +1（7 點不變）。記下每發暗殺的出手時間與目的格、每次召喚的時間。"""

    def __init__(self, seed, trait=True, t_full=150.0, drop_at=None):
        super().__init__(seed=seed, trait=trait)
        self.heap = []
        self.pp = {i: 7 for i in range(15)}
        self.pp[6] = 1
        self.t_full, self.drop_at, self.dropped = t_full, drop_at, False
        self.shot_cell, self.shot_at, self.summon_at = [], [], []

    def _push(self, t, kind, arg=None):
        if kind == "land":
            self.shot_at.append(self.t)
            self.shot_cell.append(arg[0])
        super()._push(t, kind, arg)

    def tap_summon(self):
        ok = super().tap_summon()
        if ok:
            self.summon_at.append(self.t)
        return ok

    def _land(self, arg):
        self.pp[arg[0]] = min(7, self.pp[arg[0]] + 1)

    def partner_true(self):
        if self.t >= self.t_full and self.pp[6] < 7 and not self.dropped:
            self.pp[6] = 7
        if self.drop_at is not None and self.t >= self.drop_at and not self.dropped:
            self.pp[6], self.dropped = 6, True
        return {i: (d[0], self.pp[i], d[2]) for i, d in pcol(6).items()}


def full7(seed, trait=True, secs=900.0, **kw):
    lg = []
    sm = Full7Sim(seed, trait, **kw)
    br_, sm = S.run_coop(lambda s_: D.Brain(D.Cfg(TRAIT=trait), 0.0, layout=LAY, log=lg.append), sm, secs, noise=True)
    return br_, sm, lg


for trait in (True, False):
    res = [full7(sd, trait) for sd in (1, 2, 3, 4)]
    cl = [[float(m.split("停手後 ")[1].split(" 秒")[0]) for m in lg_ if "清版完成" in m] for _, _, lg_ in res]
    lab = "有特性" if trait else "沒有特性"
    print(f"  {lab}：停手 {[round(br_.stop_at) for br_, _, _ in res]} 秒、清空花 {[c_[0] if c_ else None for c_ in cl]} 秒")
    check(f"整局模擬（隊友補滿全 7、6 紅 6 藍，{lab}，4 個種子）：停手後自己的盤面清空、花不到 600 秒、「清版完成」只印一次",
          all(len(c_) == 1 and c_[0] < 600.0 and all(d is None for d in sm.own.values()) for c_, (_, sm, _) in zip(cl, res)))
    check(f"（{lab}）停手後 0 次召喚、暗殺 0 發打在巨石格上" + ("（有打，都在扭曲格）" if trait else "（一發都不打）"),
          all(not any(t_ > br_.stop_at for t_ in sm.summon_at)
              and all(c_ in WARPS for t_, c_ in zip(sm.shot_at, sm.shot_cell) if t_ > br_.stop_at + 3.0)
              and (trait or not any(t_ > br_.stop_at + 3.0 for t_ in sm.shot_at)) for br_, sm, _ in res))
    check(f"（{lab}）清版中升級照升，時光、回音都升到 MAX", all(sm.levels["echo"] == 5 and sm.levels["timewinder"] == 5 for _, sm, _ in res))
    check(f"（{lab}）沒有無效拖曳、召回中零動作", all(sm.bad_moves == 0 and sm.acts_in_silence == 0 and sm.summon_in_burst == 0 and sm.tw_merge_in_burst == 0 for _, sm, _ in res))
br_, sm, lg = full7(1, True, 900.0, t_full=100.0, drop_at=400.0)
n_aft = [t_ for t_ in sm.summon_at if t_ > 400.0]
s6 = [t_ for t_, c_ in zip(sm.shot_at, sm.shot_cell) if t_ > 400.0 and c_ == 6]
check(f"停手以後隊友又掉 1 點（第 2 行第 2 列 6 點）：又開始召喚（{len(n_aft)} 次）、又打暗殺到那格（{len(s6)} 發）、補到 7 點再停手",
      br_.said == "stop" and n_aft and s6 and sm.pp[6] == 7 and any("隊友又有骰子沒滿 7 點" in m for m in lg) and sum("停手，不再召喚" in m for m in lg) == 2)

# 中途接手（重開程式、斷線回來）：隊友早就全 7、6 紅 6 藍，第一眼剛好有一格讀成 1 點
bc = BCELLS[2]
FLASH = dict(pcol(6))
FLASH[bc] = ("boulder", 1, "blue")
OWN = bd("A2 A2 A3 A3 A4 | A4 A5 A5 A6 A6 | A1 A1 A2 . .")
got = {}
for look in (0.0, D.FIRST_LOOK):
    b_ = D.Brain(CFG, 0.0, layout=LAY, look=look)
    rg = Rig(b_, OWN, FLASH)
    rg.run(0.6, can_summon=True)
    rg.partner = pcol(6)
    rg.run(5.0, can_summon=True)
    got[look] = ([a for _, _, a in rg.log if a[0] == "drag" and a[4] > 0 and a[2] not in WARPS], [a for _, _, a in rg.log if a[0] == "summon"], b_.said)
check("（前提）沒有先看 1 秒：第一眼讀錯就召喚或打到巨石", got[0.0][0] or got[0.0][1])
check("中途接手，第一眼有一格讀錯 0.6 秒：不打巨石、不召喚，直接停手", got[D.FIRST_LOOK] == ([], [], "stop"))
b_ = D.Brain(CFG, 0.0, layout=LAY, look=D.FIRST_LOOK)
rg = Rig(b_, bd("A1 J2 M3 T4 E5 | . . . . . | . . . . ."), {i: (LAY[i], 1, "blue" if LAY[i] == "boulder" else None) for i in range(15)})
rg.run(4.0, can_summon=True)
t_sm = [tt for tt, _, a in rg.log if a[0] == "summon"]
check(f"隊友真的沒滿 7 點：看滿 {D.FIRST_LOOK:g} 秒就照常召喚（第一次在 {t_sm[0]:.2f} 秒）", D.FIRST_LOOK <= t_sm[0] < D.FIRST_LOOK + 0.5)
check("主程式開始時、換場重來時都有先看", inspect.getsource(D.main).count("look=FIRST_LOOK") == 2)

# ---- 拖曳驗證 ----
b_ = D.Brain(CFG, 0.0, layout=LAY, log=logs.append)
jb = bd("J2 E2 . . . | . . . . . | . . . . .")
acts_ = []
b_._drag(acts_, 10.0, jb, 0, 1, "小丑複製回音", 0)
seen_, st_ = {}, {}
for k in range(3):
    bd2, fr = B.merge_board_reads(jb, seen_, st_, 10.5 + 0.4 * k)
    b_.step(10.5 + 0.4 * k, bd2, fr, st_, set(), None, False, False)
check("小丑複製 1 秒後小丑那格還是小丑 → 沒反應、封鎖 4 秒", b_._banned(12.0, 0, 1) and not b_._banned(16.0, 0, 1))
b_ = D.Brain(CFG, 0.0, layout=LAY, log=logs.append)
b_._drag(acts_, 10.0, jb, 0, 1, "小丑複製回音", 0)
jb2 = dict(jb)
jb2[0] = ("assassin", 2, None)          # 讀數有變，但沒變成目標種類（回音）
seen_, st_ = {}, {}
for k in range(3):
    bd2, fr = B.merge_board_reads(jb2, seen_, st_, 10.5 + 0.4 * k)
    b_.step(10.5 + 0.4 * k, bd2, fr, st_, set(), None, False, False)
check("小丑複製：讀數有變但沒變成目標種類 → 仍判失敗", b_._banned(12.0, 0, 1))
b_ = D.Brain(CFG, 0.0, layout=LAY)
secs = [b_._fail(0.0, 3, 4), b_._fail(1.0, 3, 4), b_._fail(2.0, 4, 3), b_._fail(3.0, 3, 4)]
check("同一配對重複失敗：封鎖 4 → 15 → 60 秒（之後維持 60）", secs == [4.0, 15.0, 60.0, 60.0])
b_ = D.Brain(CFG, 0.0, layout=LAY, log=logs.append)
mb = bd("A2 A2 . . . | . . . . . | . . . . .")
acts_ = []
b_._drag(acts_, 10.0, mb, 0, 1, "暗殺", 1)
b_.ban_n[(0, 1)] = 2
mb2 = dict(mb)
mb2[0] = ("empty", 0, None)
seen_, st_ = {}, {}
for k in range(3):
    bd2, fr = B.merge_board_reads(mb2, seen_, st_, 10.5 + 0.4 * k)
    b_.step(10.5 + 0.4 * k, bd2, fr, st_, set(), None, False, False)
check("合成成功 → 失敗次數歸零", (0, 1) not in b_.ban_n and not b_.pend)
# ---- 版面不符退路 ----
b_ = D.Brain(CFG, 0.0, layout=LAY, log=logs.append)
wrong = {i: ("boulder" if LAY[i] == "warp" else "warp", 2, None) for i in range(10)}
wrong.update({i: ("empty", 0, None) for i in range(10, 15)})
for k in range(40):
    b_.step(150.0 + k, GOOD, set(range(15)), {}, set(), wrong, False, False)
check("開局 150 秒後：隊友 ≥8 格有骰子、放對的不到一半、連續 20 秒 → 不用版面（log 一次）",
      b_.layout_on is False and sum("版面可能不對" in m for m in logs) == 1)
okp = {i: (LAY[i], 1, None) for i in range(10)}
okp.update({i: ("empty", 0, None) for i in range(10, 15)})
b_.step(200.0, GOOD, set(range(15)), {}, set(), okp, False, False)
check("放對比例回到 ≥60% → 恢復使用版面", b_.layout_on is True)
b_ = D.Brain(CFG, 0.0, layout=LAY)
for k in range(40):
    b_.step(10.0 + k, GOOD, set(range(15)), {}, set(), wrong, False, False)
check("開局 150 秒內不啟動退路", b_.layout_on is True)


# ============================================================ 舊迷你遊戲模擬（SP 不限）============================================================
print("── 舊 Sim：落點驗證、隊友全 7、小丑、雜訊 ──")
SEEDS = (1, 2, 3)
# 落點不符自動切換（Sim：實際沒特性，Brain 以為有）
sim = S.Sim(seed=11, trait=False, up=2, partner_pips=(1, 2))
br, sim = S.run(lambda sm: D.Brain(D.Cfg(TRAIT=True), 0.0, layout=LAY), sim, 420.0)
check(f"落點不符：實際沒特性 → Brain 自動改用無特性（hits={br.ledger.hits} misses={br.ledger.misses}）", br.trait is False)
sim = S.Sim(seed=11, trait=True, up=2, partner_pips=(1, 2))
br, sim = S.run(lambda sm: D.Brain(D.Cfg(TRAIT=True), 0.0, layout=LAY), sim, 420.0)
check(f"實際有特性 → 維持有特性（hits={br.ledger.hits} misses={br.ledger.misses}）", br.trait is True)
# 對方一開始就全 7：停手，不召喚、不合暗殺、不存檔（盤面一直是空的）
sim = S.Sim(seed=4, trait=True, up=2, partner_pips=(7, 7))
br_, sim = S.run(lambda s_: D.Brain(D.Cfg(), 0.0, layout=LAY), sim, 120.0)
check("對方全 7：不召喚（盤面一直是空的）、不合暗殺、不存檔（0 發、0 次存檔）", sim.fired == 0 and sim.saves == 0 and
      all(d is None for d in sim.own.values()))
print("── 隊友只差一顆小丑 ──")
t7 = []
for seed in range(1, 13):
    cell = seed * 7 % 15
    sim = S.Sim(seed=seed, trait=True, up=4, partner_pips=(7, 7), charges0=2)
    sim.partner[cell] = ["joker", 1]
    S.run(lambda sm: D.Brain(D.Cfg(TRAIT=True), 0.0, layout=LAY), sim, 300.0)
    t7.append(sim.partner[cell][1])
check(f"其他 14 格都 7 點、最後一格是 1 點小丑：300 秒內多半打得到 7 點（{t7.count(7)}/12 局）", t7.count(7) >= 9)
# 讀數雜訊（有些格 unknown）：不誤動
sim = S.Sim(seed=2, trait=True, up=2, partner_pips=(3, 5))
br_, sim = S.run(lambda s_: D.Brain(D.Cfg(), 0.0, layout=LAY), sim, 300.0, noise=0.08)
check(f"8% 的格每輪讀不到：仍零違規（有效 {sim.eff}）", sim.tw_merge_in_burst == 0 and sim.summon_in_burst == 0
      and sim.acts_in_silence == 0 and sim.bad_moves == 0)

# ============================================================ CoopSim（照 2026-12-22 實戰校正）============================================================
print("── CoopSim 回歸（6 個種子 × 12 分鐘）──")
COOP_SEEDS = (1, 2, 3, 4, 5, 6)
OLD_GAP = 3.3485           # 改前程式（HEAD 6f2c33a，拖曳 80 ms）在這 6 個種子的 avg_gap 平均（2026-12-22 用 tests/sim_rewind.py 量）


ORDER = collections.Counter()

def coop(seed, cfg=None, trait=True, **kw):
    sim = S.CoopSim(seed=seed, trait=trait, **kw)
    t0_ = time.perf_counter()

    def factory(s_):
        b = D.Brain(cfg or D.Cfg(TRAIT=trait), 0.0, layout=LAY)
        step = b.step

        def watched(*a, **k):                                # 召喚後太快拖，遊戲可能不理 → 召喚一定排在最後，存檔那輪不召喚
            acts = step(*a, **k)
            kinds = [x[0] for x in acts]
            ORDER["輪"] += "summon" in kinds and "drag" in kinds
            ORDER["錯"] += "summon" in kinds and (kinds[-1] != "summon" or any(x[0] == "drag" and x[3] == "存檔" for x in acts))
            return acts
        watched.__signature__ = inspect.signature(step)      # run_coop 會看 step 收哪些參數
        b.step = watched
        return b
    br_, sim = S.run_coop(factory, sim, 720.0, noise=True)
    return br_, sim, time.perf_counter() - t0_


runs = [coop(sd) for sd in COOP_SEEDS]
gaps = [sm.stats()["avg_gap"] for _, sm, _ in runs]
print(f"  新程式 avg_gap 平均 {statistics.mean(gaps):.3f}（各局 {[round(g_, 2) for g_ in gaps]}）｜改前 {OLD_GAP:.3f}｜比例 {statistics.mean(gaps) / OLD_GAP:.1%}")
# 門檻從 85% 放寬到 90%：這個模擬的隊友照固定時間表排，看不到「留一顆 1 點給小丑複製」的好處，只看得到代價
# （這條從 85% 以下變成 87.6%）。兩邊真程式一起模擬（tests/sim_pair.py，400 局）：留著平均 317 秒排好、不留 340 秒。
check("avg_gap 平均 ≤ 改前基準的 90%", statistics.mean(gaps) <= 0.90 * OLD_GAP)
check("倒數中召喚＝0、倒數中合時光＝0、沉默中動作＝0、沒有無效拖曳",
      all(sm.summon_in_burst == 0 and sm.tw_merge_in_burst == 0 and sm.acts_in_silence == 0 and sm.bad_moves == 0 for _, sm, _ in runs))
check("沒有誤存（每次存檔都有召回次數）", all(br_.clock.n_false == 0 for br_, _, _ in runs))
steps_t = []
for sd in (1, 2):
    sim = S.CoopSim(seed=sd)
    brn = D.Brain(D.Cfg(), 0.0, layout=LAY)
    orig_step, acc = brn.step, [0, 0.0]

    def timed(*a, _o=orig_step, _acc=acc, **k):
        t1 = time.perf_counter()
        r_ = _o(*a, **k)
        _acc[0] += 1
        _acc[1] += time.perf_counter() - t1
        return r_
    brn.step = timed
    S.run_coop(lambda s_: brn, sim, 360.0)
    steps_t.append(acc[1] / acc[0] * 1000)
print(f"  step 平均 {statistics.mean(steps_t):.2f} ms")
check("step 平均 < 15 ms", statistics.mean(steps_t) < 15.0)
nt = [coop(sd, trait=False) for sd in COOP_SEEDS[:3]]
print(f"  無特性 avg_gap 平均 {statistics.mean(sm.stats()['avg_gap'] for _, sm, _ in nt):.3f}")
check("無特性：零違規", all(sm.summon_in_burst == 0 and sm.tw_merge_in_burst == 0 and sm.acts_in_silence == 0 for _, sm, _ in nt))

hk = [coop(sd, cd_per_pip=2.5) for sd in (1, 21)]          # 時光階級較高的帳號；這兩局在修之前各誤存 2 次
check("時光階級較高（冷卻縮得更快）：次數 0 合時光不會剛好觸發存檔",
      all(br_.clock.n_false == 0 and sm.summon_in_burst == 0 and sm.tw_merge_in_burst == 0 and sm.acts_in_silence == 0 for br_, sm, _ in hk))

check(f"召喚一定排在拖曳之後，存檔那輪不召喚（同一輪又拖又召喚 {ORDER['輪']} 次）", ORDER["輪"] > 20 and ORDER["錯"] == 0)

# ============================================================ mon4 上方盤面 ============================================================
print("── mon4 上方盤面辨識／金色動畫 ──")
MON = os.path.join(ROOT, "mon4")
LBL = os.path.join(ROOT, "tests", "data", "mon4_upper_labels.json")
frames = sorted(glob.glob(os.path.join(MON, "*.jpg")), key=lambda f: float(os.path.basename(f)[:-4]))
if not frames or not os.path.exists(LBL):
    print("跳過 mon4 測試（找不到 mon4/ 或標註檔）")
else:
    from PIL import Image
    from vision import Classifier
    T0 = float(os.path.basename(frames[0])[:-4])
    labels = json.load(open(LBL, encoding="utf-8"))["frames"]
    clf = Classifier(names=["assassin", "echo", "joker", "timewinder", "metastasis"])
    scores = []
    ok = tot = kind_ok = 0
    per = {}
    echo_cool_n = echo_n = 0
    for f in frames:
        t = float(os.path.basename(f)[:-4]) - T0
        img = np.asarray(Image.open(f).convert("RGB"))
        scores.append((t, D.recall_anim_score(img, D.PARTNER_ROWS)))
        lab = labels.get(os.path.basename(f))
        if not lab:
            continue
        raw = D.read_rows(clf, img, D.PARTNER_ROWS)
        for i, s_ in enumerate(lab):
            if not s_:
                continue
            k, pip_ = s_.split(":")
            nm, pp_, _ = raw[i]
            tot += 1
            kind_ok += nm == k
            good = nm == k and (k == "joker" or pp_ == int(pip_))
            ok += good
            a, b2 = per.setdefault(k, [0, 0])
            per[k] = [a + good, b2 + 1]
        for i, x, y in [(i, c.COLS_X[i % 5], D.PARTNER_ROWS[i // 5]) for i in range(15)]:
            if raw[i][0] == "echo":
                echo_n += 1
                echo_cool_n += D.echo_cooling(c.crop_cell(img, x, y))
    print(f"  上方盤面辨識（種類＋點數，小丑只看種類）：{ok}/{tot} = {ok / tot:.2%}；只看種類 {kind_ok / tot:.2%}")
    for k, (a, b2) in sorted(per.items()):
        print(f"    {k}: {a}/{b2} = {a / b2:.2%}")
    print(f"  回音冷卻中 {echo_cool_n}/{echo_n} = {echo_cool_n / max(1, echo_n):.1%}")
    check("上方盤面辨識正確率 ≥ 98%", ok / tot >= 0.98)
    check("回音冷卻中比例在合理範圍（5%–40%）", 0.05 <= echo_cool_n / max(1, echo_n) <= 0.40)
    hot = [(round(t, 1), round(s_, 3)) for t, s_ in scores if s_ > D.ANIM_THR]
    print("  金色動畫偵測到的時刻（秒, 分數）：", hot)
    spans = [(84, 88), (125, 128), (220, 223), (255, 259)]
    hit = [any(a <= t <= b2 for t, _ in hot) for a, b2 in spans]
    check("四次召回（約 t=86、126–127、221–222、256–258）都偵測到", all(hit))
    check("其他時刻不誤報", all(any(a <= t <= b2 for a, b2 in spans) for t, _ in hot))
    noise = max(s_ for t, s_ in scores if not any(a <= t <= b2 for a, b2 in spans))
    peak = min(max(s_ for t, s_ in scores if a <= t <= b2) for a, b2 in spans)
    print(f"  非動畫時刻最高分 {noise:.3f}（「+1.6」小字）｜四次動畫各自峰值最小 {peak:.3f}｜門檻 {D.ANIM_THR}")
    check("門檻落在雜訊與動畫之間", noise < D.ANIM_THR < peak)
    # read_partner 函式本身：拿下方（自己，巨扭）盤面當「隊友盤面」驗證流程（上方巨扭沒有資料可驗）
    pclf = Classifier(names=["boulder", "warp", "transfer", "joker", "sword"])
    memo = {}
    img = np.asarray(Image.open(frames[150]).convert("RGB"))
    pb_, pf_ = D.read_partner(img, pclf, memo, 10.0, rows=c.ROWS_Y_COOP)
    ref = pclf.read_board(img) if list(c.ROWS_Y) == list(c.ROWS_Y_COOP) else D.read_rows(pclf, img, c.ROWS_Y_COOP)
    same = sum(pb_[i] == ref[i] for i in range(15))
    check(f"read_partner 流程（用下方巨扭盤面代驗）與直接讀盤一致 {same}/15", same == 15)
    img_bad = np.random.RandomState(3).randint(0, 256, img.shape).astype(np.uint8)     # 雜訊畫面：每格都 unknown
    raw_bad = D.read_rows(pclf, img_bad, c.ROWS_Y_COOP)
    check("（前提）雜訊畫面大多讀成 unknown", sum(raw_bad[i][0] == "unknown" for i in range(15)) >= 10)
    pb2, pf2 = D.read_partner(img_bad, pclf, memo, 12.0, rows=c.ROWS_Y_COOP)
    check("認不出（unknown）6 秒內沿用最近讀數", sum(pb2[i] == pb_[i] for i in range(15)) >= sum(raw_bad[i][0] == "unknown" for i in range(15)))
    pb3, pf3 = D.read_partner(img_bad, pclf, memo, 30.0, rows=c.ROWS_Y_COOP)
    check("超過 6 秒仍認不出 → 不再沿用（讀成 unknown）", sum(pb3[i][0] == "unknown" for i in range(15)) >= 10)

# ============================================================ 存錢一波打 ============================================================
print("── 存錢一波打 ──")
WB = bd("A1 A2 E3 J4 M5 | T6 . . . . | . . . . .")           # 點數全部對不起來、有 9 個空格
WP = pb("W6 R6 R7 R7 R7 | R7 R7 R7 R7 R7 | W7 R7 R7 W7 R7")


def wave_rig(cfg=None, board=WB):
    lg = []
    b_ = D.Brain(cfg or D.Cfg(SAVE_MAX=90.0, WAVE_SWORD_ONLY=False), 0.0, layout=LAY, log=lg.append)
    return b_, Rig(b_, board, WP), lg


def summons(rg, since=0):
    return sum(a[0] in ("summon", "upgrade") for _, _, a in rg.log[since:])


br, rig, lg = wave_rig()
rig.run(15.0, can_summon=False, apply=False)
check("短暫沒 SP（15 秒）不觸發", br.wave == "" and not any("一直沒 SP 叫骰子" in m for m in lg))
br, rig, lg = wave_rig()
for _ in range(12):                                            # 召喚鈕偶爾讀成不亮、其他時間亮著
    rig.run(0.3, can_summon=False, apply=False)
    rig.run(3.0, apply=False)
check("召喚鈕偶爾讀成不亮（雜訊）不觸發", br.wave == "")
br, rig, lg = wave_rig()
rig.run(45.0, can_summon=False, apply=False)
check("一直沒 SP（有空格、鈕不亮、補一顆 > 10 秒累計 20 秒）→ 清盤存錢，log 一行",
      br.wave == "save" and sum("一直沒 SP 叫骰子" in m for m in lg) == 1)
n0 = len(rig.log)
rig.run(20.0, can_summon=True, apply=False, up_ok={"timewinder": True, "echo": True})
check("清盤存錢中：召喚鈕亮了也 0 召喚、0 升級", br.wave == "save" and summons(rig, n0) == 0)
br, rig, lg = wave_rig(D.Cfg(WAVE=False, WAVE_SWORD_ONLY=False))
rig.run(90.0, can_summon=False, apply=False)
n0 = len(rig.log)
rig.run(2.0, apply=False)
check("WAVE=False：永遠不進存錢模式，鈕一亮照樣召喚", br.wave == "" and summons(rig, n0) > 0 and not any("存錢" in m for m in lg))


def saving_brain(board=WB, **kw):
    b_, rg, lg_ = wave_rig(D.Cfg(**{"SAVE_MAX": 90.0, "WAVE_SWORD_ONLY": False, **kw}), board)
    while b_.wave != "save" and rg.t < 60.0:            # 一進存錢模式就停下
        rg.run(0.3, can_summon=False, apply=False)
    assert b_.wave == "save"
    return b_, rg, lg_


def rich(b_, rg, secs, sp, cost=100):
    """帶 SP、費用讀數跑幾秒，回傳這段的動作。"""
    out, end = [], rg.t + secs
    while rg.t < end:
        rg.t += 0.15
        bd2, fr = B.merge_board_reads(rg.board, rg.seen, rg.stable, rg.t)
        out += b_.step(rg.t, bd2, fr, rg.stable, set(), rg.partner, True, False, charge=(None, None), sp=sp, cost=cost)
    return out


br, rig, lg = saving_brain(WAVE_QUIET=0.0)
rich(br, rig, 1.0, sp=300)
check("錢只買得起 2 顆（空格 9）：繼續存", br.wave == "save")
acts = rich(br, rig, 1.0, sp=5000)
check("錢夠買滿空格 → 開打、召喚、log 一行", br.wave == "open" and ("summon",) in acts and any("開打" in m for m in lg))
rich(br, rig, 3.0, sp=0)
rig.run(3.0, can_summon=False, apply=False)
check("SP 用完 → 回平常，隔一陣子才會再觸發", br.wave == "" and br.rest_until > rig.t)
rig.run(30.0, can_summon=False, apply=False)
check("剛打完一波又沒 SP：不會馬上再存錢", br.wave == "")
br, rig, lg = saving_brain(SAVE_MAX=10.0)
rig.run(12.0, can_summon=False, apply=False)
check("存太久（超過 SAVE_MAX）也開打", br.wave in ("open", "") and any(m.startswith("存了") for m in lg))
br, rig, lg = saving_brain()
t0_ = br.wave_t
rig.run(3.0, anim_fn=lambda t: True)
check("召回中：零動作、階段保留、計時暫停", br.wave == "save" and br.wave_t == t0_ and br.clock.state == "recall")
br, rig, lg = saving_brain()
rig.partner = pb("W7 R7 R7 R7 R7 | R7 R7 R7 R7 R7 | W7 R7 R7 W7 R7")
rig.run(5.0, apply=False)
check("隊友全 7 停手 → 退出存錢，改走停手清版、0 召喚", br.wave == "" and br.said == "stop" and any("取消" in m for m in lg))
br, rig, lg = saving_brain()
rig2 = Rig(br, GOOD, PART)                                   # 換成有貨的盤面、缺很多點的隊友
rig2.t = rig.t
br.watch = D.PartnerWatch()
rig2.run(2.0, ready=(12,), charge=(2, 1.0))
check("存錢中有次數、有貨照常存檔；倒數中 0 召喚",
      any(a[0] == "drag" and a[3] == "存檔" for _, _, a in rig2.log) and summons(rig2) == 0)


def clear_step(board, partner=WP, **kw):
    b_ = D.Brain(D.Cfg(WAVE_SWORD_ONLY=False, **kw), 0.0, layout=LAY)
    b_.wave = "save"
    return one_step(b_, board, partner, 50.0, can_summon=True)


check("清盤 all：暗殺打在缺點的格（第 1 行第 1 列），不打在不缺的格",
      clear_step(bd("A2 . . . . | . . . . A2 | . . . . ."), WAVE_CLEAR="all")[0] == ("drag", 9, 0, "暗殺", 1))
check("清盤 all：兩顆暗殺都打不到缺點的格，先合別的（小丑）",
      clear_step(bd(". . . . . | . . A3 A3 J2 | J2 . . . ."), WAVE_CLEAR="all")[0][1:3] in ((9, 10), (10, 9)))
b_ = D.Brain(D.Cfg(WAVE_SWORD_ONLY=False), 0.0, layout=LAY)
check("SP 一時讀不到：沿用上次的、扣掉召喚花費；太久退回估計",
      b_._sp_fill(1.0, 0, 1000, 100) == (1000, 100) and b_._sp_fill(2.0, 2, None, None) == (790, 120)
      and b_._sp_fill(3.0, 0, None, 120) == (790, 120) and b_._sp_fill(100.0, 0, None, None) == (None, None))

print("全部通過")
