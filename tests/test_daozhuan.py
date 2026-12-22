"""倒轉殺（daozhuan.py）離線測試：純決策類別、迷你遊戲模擬器、召回時鐘、落點驗證、mon4 上方盤面辨識與金色動畫偵測。
不碰雷電、不連 adb。

跑法：OPENBLAS_NUM_THREADS=1 python -X utf8 tests/test_daozhuan.py
"""
import glob
import json
import os
import random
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


CFG = D.Cfg()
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
check("Cfg 覆蓋預設", D.Cfg(SAVE_MIN_SHOTS=6, TRAIT=False).SAVE_MIN_SHOTS == 6 and not D.Cfg(TRAIT=False).TRAIT)
check("Cfg 預設值 = 規格", (CFG.SEC_PER_PIP, CFG.CD, CFG.CD_TICK, CFG.CD_PER_PIP, CFG.CHARGE_MAX, CFG.SAVE_MIN_SHOTS,
                          CFG.SAVE_PATIENCE, CFG.SILENCE_SEC, CFG.SHOT_FLY, CFG.KEEP_ASSASSIN, CFG.KEEP_TIME, CFG.DRAG_MS)
      == (3.0, 100.0, 10.0, 1.6, 2, 4, 20.0, 0.3, 1.7, 5, 2, 80) and CFG.UPGRADE == ["timewinder", "echo"])
for nm, trait in (("倒轉殺（有特性）", True), ("倒轉殺（無特性）", False)):
    dk = D.load_deck(nm)
    cf = D.Cfg.from_deck(dk)
    check(f"牌組檔 {nm}：strategy=rewind、五顆骰子順序、TRAIT={trait}",
          dk["strategy"] == "rewind" and dk["dice"] == ["assassin", "echo", "joker", "timewinder", "metastasis"]
          and cf.TRAIT is trait and cf.PARTNER_DECK == "巨扭")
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

# ============================================================ plan_burst ============================================================
print("── plan_burst ──")
need = [0] * 15
need[0] = 5
mv = D.plan_burst(bd("A2 A2 . . . | . . . . . | . . . . ."), set(), need, CFG)
check("有特性：方向選到 need 最大的格（dst=第 1 格）", mv == [(1, 0, 1)])
need = [0] * 15
need[0] = 1
need[1] = 3
mv = D.plan_burst(bd("A2 A2 . . . | . . . . . | . . . . ."), set(), need, CFG)
check("有特性：兩格都有 need 時選 need 大的", mv == [(0, 1, 1)])
mv = D.plan_burst(bd("A2 A2 . . . | . . . . . | . . . . ."), set(), Z15, CFG)
check("沒有任何 need 的格就不打", mv == [])
need = [4] * 15
mv = D.plan_burst(bd("E2 A2 . . . | . . . . . | . . . . ."), {0}, need, CFG)
check("回音(ready)＋暗殺同點 = 2 發", len(mv) == 1 and mv[0][2] == 2 and set(mv[0][:2]) == {0, 1})
check("回音冷卻中不能合", D.plan_burst(bd("E2 A2 . . . | . . . . . | . . . . ."), set(), need, CFG) == [])
check("回音點數不同不能配", D.plan_burst(bd("E3 A2 . . . | . . . . . | . . . . ."), {0}, need, CFG) == [])
check("暗殺＋暗殺 = 1 發", D.plan_burst(bd("A2 A2 . . . | . . . . . | . . . . ."), set(), need, CFG)[0][2] == 1)
need = [1] * 15
mv = D.plan_burst(bd("E2 A2 . . . | . . . . . | . . . . ."), {0}, need, CFG)
check("有特性不超打：目的格只差 1 點不用回音＋暗殺（會白打 1 發）", mv == [])
need = [3] * 15
mv = D.plan_burst(bd("A2 A2 A2 A2 A2 | A3 A3 E3 . . | . . . . ."), {7}, need, CFG)
cells = [x for m in mv for x in m[:2]]
check("不重疊、結果配對最大化（5 顆 A2 → 2 對、A3A3E3 → 回音＋暗殺 2 發＋剩 1 顆）",
      len(cells) == len(set(cells)) and D.eff_shots(mv, need) == 4)
mv = D.plan_burst(bd("A2 A2 A2 A2 . | A3 A3 E3 . . | . . . . ."), {7}, [3] * 15, CFG)
check("A2×4＋A3×2＋E3 → 兩對 A2（2 發）＋ 回音＋暗殺 3（2 發）= 4 發", D.eff_shots(mv, [3] * 15) == 4 and
      len({x for m in mv for x in m[:2]}) == 2 * len(mv))
need = [0] * 15
need[9] = 2
mv = D.plan_burst(bd("A1 A1 . . . | . . . . . | . . . . ."), set(), need, CFG)
check("目的格必須有 need（只有第 2 行第 5 列要，但配對在第 1 行 → 不打）", mv == [])
need = [0] * 15
need[0] = 3
mv = D.plan_burst(bd("J1 . A1 . . | A1 . . . . | . . . . ."), set(), need, CFG)
check("小丑複製暗殺：兩顆暗殺本身打不到 need，但小丑格 need>0 → 複製成暗殺湊對", mv in ([(0, 2, 0)], [(0, 5, 0)]))
mv = D.plan_burst(bd("J1 . . . . | A1 A1 . . . | . . . . ."), set(), [0, 0, 0, 0, 0, 2, 2, 0, 0, 0, 0, 0, 0, 0, 0], CFG)
check("已有有效對時小丑不亂動（沒第三顆可湊）", all(m[2] > 0 for m in mv) and len(mv) == 1)
# 無特性
cfg_nt = D.Cfg(TRAIT=False)
need = [0] * 15
need[0] = 2
b6 = bd("A2 A2 A3 A3 A4 | A4 A5 A5 . . | . . . . .")
mv = D.plan_burst(b6, set(), need, cfg_nt)
check("無特性：總發數不超過總 need（need 總和 2 → 最多 2 發）", sum(m[2] for m in mv) == 2)
mv = D.plan_burst(b6, set(), [9] * 15, cfg_nt)
check("無特性：need 夠就全部打（4 對 4 發）", sum(m[2] for m in mv) == 4)
mv = D.plan_burst(bd("E2 A2 . . . | . . . . . | . . . . ."), {0}, [1] + [0] * 14, cfg_nt)
check("無特性：只剩 1 發額度時不用 2 發的回音對", sum(m[2] for m in mv) <= 1)
mv = D.plan_burst(bd("A7 A7 . . . | . . . . . | . . . . ."), set(), [3] * 15, CFG)
check("7 點的暗殺不能合", mv == [])
# 效能
rng = random.Random(5)
boards = []
for _ in range(200):
    kinds = [rng.choice("AAAEJTM") for _ in range(15)]
    boards.append(bd(" ".join(k + str(rng.choice((1, 1, 2, 2, 3))) for k in kinds)))
needs = [[rng.choice((0, 2, 4, 6)) for _ in range(15)] for _ in range(200)]
t0 = time.perf_counter()
for b_, n_ in zip(boards, needs):
    D.plan_burst(b_, {i for i, d in b_.items() if d[0] == "echo"}, n_, CFG, prio=[1.0] * 15)
ms = (time.perf_counter() - t0) / 200 * 1000
print(f"  plan_burst 平均 {ms:.2f} ms（200 張隨機盤面）")
check("plan_burst < 5 ms", ms < 5)
worst = bd("A2 A2 A2 A2 A2 | A2 A2 A2 A2 A2 | A2 A2 A2 A2 A2")
t0 = time.perf_counter()
mv = D.plan_burst(worst, set(), [6] * 15, CFG)
ms2 = (time.perf_counter() - t0) * 1000
check(f"最壞情況（15 格全 A2）{ms2:.1f} ms < 20 ms、配成 7 對", ms2 < 20 and len(mv) == 7)

# ============================================================ plan_save ============================================================
print("── plan_save ──")
need = [4] * 15
b_ = bd("T2 T2 A2 A2 A3 | A3 A4 A4 . . | . . . . .")
check("沒有召回次數不存", D.plan_save(b_, set(), need, 0, 0, CFG) is None)
check("隊友全滿 7 不存", D.plan_save(b_, set(), Z15, 2, 0, CFG) is None)
sv = D.plan_save(b_, set(), need, 1, 0, CFG, sec_per_pip=3.0)
check("有次數＋時光對＋後續爆發夠多 → 存（V=3 對 3 發 < 4 → 不存）", sv is None)
b_ = bd("T2 T2 A2 A2 A3 | A3 A4 A4 A5 A5 | . . . . .")
sv = D.plan_save(b_, set(), need, 1, 0, CFG, sec_per_pip=3.0)
check("後續爆發 4 發 → 存（V=4、時光 2 點）", sv is not None and sv[2] == 4 and sv[3] == 2 and {sv[0], sv[1]} == {0, 1})
b_ = bd("T2 T2 A2 A2 A3 | A3 A4 A4 . . | . . . . .")
check("門檻 4 湊不到 → 等超過 20 秒降為 2 發就存", D.plan_save(b_, set(), need, 1, 25, CFG, sec_per_pip=3.0) is not None
      and D.plan_save(b_, set(), need, 1, 10, CFG, sec_per_pip=3.0) is None)
b_ = bd("T1 T1 T3 T3 A2 | A2 A3 A3 A4 A4 | A5 A5 . . .")
sv1 = D.plan_save(b_, set(), need, 1, 0, CFG, sec_per_pip=0.8)
check("倒數不夠打完（1 點×0.8 秒 < 手數×0.15+0.4）→ 挑點數高的（3 點）", sv1 is not None and sv1[3] == 3)
sv3 = D.plan_save(b_, set(), need, 1, 0, CFG, sec_per_pip=3.0)
check("倒數夠 → 挑點數最低的（1 點 3 秒 ≥ 手數×0.35+1）", sv3 is not None and sv3[3] == 1)
nd_ = [0] * 15
nd_[0] = 4
nd_[1] = 1
b_ = bd("T2 T2 A2 A2 A3 | A3 A4 A4 A5 A5 | . . . . .")
sv = D.plan_save(b_, set(), [9] + [1] + [4] * 13, 1, 0, CFG, sec_per_pip=3.0)
check("dst 選 need 最低的格", sv is not None and sv[1] == 1 and sv[0] == 0)
nd_ = [0] * 15
nd_[2] = nd_[4] = 1
check("只剩 2 點 need 時門檻自動降到 2（不要求 4 發）",
      D.plan_save(bd("T2 T2 A2 A2 A3 | A3 . . . . | . . . . ."), set(), nd_, 1, 0, CFG, sec_per_pip=3.0) is not None)
check("usable 沒有時光就不存", D.plan_save(b_, set(), need, 1, 0, CFG, usable={2, 3, 4}) is None)

# ============================================================ plan_build ============================================================
print("── plan_build ──")
need = [4] * 15
mv = D.plan_build(bd("T1 . J1 . . | . . . . . | . . . . ."), set(), need, 0, False, True, CFG)
check("(a) 沒有時光對時小丑複製同點時光", mv is not None and mv[0] == 2 and mv[1] == 0)
mv = D.plan_build(bd("T1 T1 J1 . . | . . . . . | . . . . ."), set(), need, 0, False, True, CFG)
check("已有時光對就不複製時光", mv is None or mv[2] != "小丑複製時光")
mv = D.plan_build(bd("M2 M2 A1 A1 A2 | A2 E3 E4 J2 T3 | T4 T5 E5 . ."), set(), need, 0, False, True, CFG)
check("(b) 沒滿且 SP 夠 → 不合轉移", mv is None or "轉移" not in mv[2])
mv = D.plan_build(bd("M2 M2 A1 A1 A2 | A2 E3 E4 J2 T3 | T4 T5 E5 E6 J6"), set(), need, 0, True, True, CFG)
check("(b) 盤滿 → 轉移＋轉移", mv is not None and mv[2].startswith("轉移") and set(mv[:2]) == {0, 1})
mv = D.plan_build(bd("M2 M2 A1 A1 A2 | . E3 E4 J2 T3 | T4 T5 E5 . J6"), set(), need, 0, False, False, CFG)
check("(b) SP 不足 → 轉移＋轉移", mv is not None and mv[2].startswith("轉移"))
nd_ = [0] * 15
nd_[3] = 3
mv = D.plan_build(bd("A1 . . J1 . | . . . . . | . . . . ."), set(), nd_, 0, False, True, CFG)
check("(c) 小丑所在格 need>0 時複製同點暗殺", mv is not None and mv[0] == 3 and mv[1] == 0)
nd_ = [0] * 15
mv = D.plan_build(bd("A1 . . J1 . | . . . . . | . . . . ."), set(), nd_, 0, False, True, CFG)
check("全隊友滿 7（總 need=0）→ 不養盤", mv is None)
b_ = bd("A1 A1 A2 A2 A3 | A3 E1 E2 M6 T3 | T4 T5 E5 E6 J6")
mv = D.plan_build(b_, set(), need, 0, True, True, CFG)
check("盤滿但暗殺只有 6 顆 > KEEP(5) → 合暗殺重擲、方向看 need", mv is not None and "暗殺" in mv[2])
b_ = bd("A1 A1 A2 E1 E2 | T3 E1 E2 J3 T3 | T4 T5 E6 E5 J5")
mv = D.plan_build(b_, {3, 4, 6, 7}, need, 0, True, True, CFG)
check("(d) 多餘回音對（ready 的回音 4 顆 > 2）→ 合回音", mv is not None and mv[2] == "合回音重擲")
b_ = bd("T3 T3 A1 E5 E6 | M3 E1 E2 J2 T4 | T4 T5 E5 A6 J5")
mv = D.plan_build(b_, set(), need, 2, True, True, CFG)
check("時光不在養盤時合（合時光 = 存檔，只由 plan_save 決定）", mv is None or mv[2] != "合時光重擲")
mv = D.plan_build(bd("T1 T1 A1 . . | . . . . . | . . . . ."), set(), need, 0, False, True, CFG)
check("沒滿也沒其他事 → 不動（等召喚）", mv is None)
mv = D.plan_build(bd("A1 A2 A3 A4 A5 | A6 E1 E2 E3 J6 | M1 M2 M3 M4 T5"), set(), [4] * 9 + [0] + [4] * 5, 0, True, True, CFG)
check("盤滿但完全沒有同點對 → None（交給分解）", mv is None)
check("plan_decompose：先分解轉移，其次小丑", D.plan_decompose(bd("A1 A2 A3 A4 A5 | A6 E1 E2 E3 J6 | M1 M2 M3 M4 T5"), set()) in (10, 11, 12, 13))
check("沒有召回的模擬（ENABLE_SAVE=False）時光當一般材料",
      D.plan_build(bd("T1 T1 A2 A3 A4 | A5 A6 E1 E2 E3 | J3 M1 M2 M3 M4"), set(), need, 0, True, True, D.Cfg(ENABLE_SAVE=False)) is not None)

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
clk.charges = 2.0
clk.save(5.0, 2)
check("存檔：進爆發、次數 -1、預期召回 = 存檔 + 每點秒數×點數", clk.state == "burst" and clk.charges == 1.0
      and abs(clk.expect_at - (5.0 + CFG.SEC_PER_PIP_INIT * 2)) < 1e-9)
clk.update(9.0, 0, True)
check("動畫出現 → recall，並依實測 4 秒/2 點更新每點秒數 = 2.0", clk.state == "recall" and abs(clk.sec_per_pip - 2.0) < 1e-6)
clk.update(9.5, 0, True)
clk.update(10.0, 0, False)
check("動畫結束 → silence", clk.state == "silence")
clk.update(10.0 + CFG.SILENCE_SEC / 2, 0, False)
check("沉默中不回 build", clk.state == "silence")
clk.update(12.2, 0, False)
check("沉默 2 秒後回 build", clk.state == "build")
clk = D.RecallClock(CFG, 0.0)
clk.charges = 1.0
clk.save(0.0, 1)
clk.update(0.4, 0, True)
check("動畫提早出現（0.4 秒）也正確進 recall，每點秒數夾在 0.8", clk.state == "recall" and clk.sec_per_pip == 0.8)
clk = D.RecallClock(CFG, 0.0)
logs = []
clk.log = logs.append
clk.charges = 1.0
clk.save(10.0, 2)
t = 10.0
while clk.state == "burst" and t < 40:
    t += 0.1
    clk.update(t, 0, False)
check("沒次數誤存：預設每點秒數還沒實測時，逾時 = 3.0×2+2.5 = 8.5 秒 → 回 build、次數 0、CD 剩 20 秒",
      clk.state == "build" and clk.charges == 0 and abs(clk.cd_left - 20.0) < 0.3 and 8.4 < t - 10.0 < 8.8 and logs)
print("  逾時秒數", round(t - 10.0, 1), "｜log：", logs[-1][:40])
clk = D.RecallClock(CFG, 0.0)
clk.charges = 1.0
clk.measured.append(1.0)
clk.save(0.0, 2)
t = 0.0
while clk.state == "burst" and t < 40:
    t += 0.1
    clk.update(t, 0, False)
check("有實測過：逾時 = 預期 + 2.5 秒", abs(t - (2.0 + 2.5)) < 0.3)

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
led.hits, led.misses = 1, 6
check("樣本不到 8 發不下判斷", led.trait_ok())

# ============================================================ Brain 情境 ============================================================
print("── Brain 情境 ──")
logs = []
fresh = set(range(15))


def apply_acts(board, acts_now):
    """把 Brain 的拖曳套到盤面上（合併 → 來源清空、目的格變成點數 +1 的小丑；小丑複製 → 來源變成目標的樣子）。"""
    for a in acts_now:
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

    def run(self, secs, anim_fn=lambda t: False, can_summon=True, ready=()):
        end = self.t + secs
        while self.t < end:
            self.t += 0.15
            bd2, fr = B.merge_board_reads(self.board, self.seen, self.stable, self.t)
            before = self.b.clock.state
            acts_now = self.b.step(self.t, bd2, fr, self.stable, set(ready), self.partner, can_summon, anim_fn(self.t))
            apply_acts(self.board, acts_now)
            after = self.b.clock.state
            self.log += [(self.t, before if before == after else before + ">" + after, a) for a in acts_now]
        return self.log


GOOD = bd("T2 T2 A2 A2 A3 | A3 A4 A4 A5 A5 | J1 M1 E1 M2 M3")
PART = pb("W1 R1 R1 W1 R1 | R1 R1 R1 R1 R1 | W1 R1 R1 R1 R1")
br = D.Brain(D.Cfg(), 0.0, layout=LAY, log=logs.append)
br.clock.charges = 1.0
rig = Rig(br, GOOD, PART)
rig.run(3.0)
saves = [a for _, _, a in rig.log if a[0] == "drag" and a[3] == "存檔"]
check("好盤面＋有次數 → 存檔一次（拖時光對）", len(saves) == 1 and set(saves[0][1:3]) == {0, 1})
check("存檔後進爆發期、並打出暗殺", br.clock.state == "burst" and any(a[0] == "drag" and a[4] > 0 for _, _, a in rig.log))
_i = next(k for k, (_, _, a) in enumerate(rig.log) if a[0] == "drag" and a[3] == "存檔")
burst_acts = [a for _, st_, a in rig.log[_i + 1:] if st_.endswith("burst") and a[0] != "wait"]
check("爆發中：不召喚、不分解、不再存檔（不合時光）、只有暗殺／小丑複製／轉移",
      burst_acts and all(a[0] == "drag" and a[3] in ("暗殺", "小丑複製暗殺", "轉移合成（換 SP）") for a in burst_acts))
# 沒次數誤存：Brain 以為有次數，但畫面一直沒有召回動畫
br = D.Brain(D.Cfg(), 0.0, layout=LAY, log=logs.append)
br.clock.charges = 1.0
rig = Rig(br, GOOD, PART)
rig.run(14.0)
check("沒次數誤存：之後沒動畫 → Brain 回 build、次數歸 0、log 記下", br.clock.state == "build" and br.clock.charges == 0.0
      and any("沒有召回次數" in m for m in logs))
check("誤存期間（爆發）絕不召喚／分解／再存檔", not any(a[0] in ("summon", "decompose") or (a[0] == "drag" and a[3] == "存檔")
                                             for _, st_, a in rig.log if st_ == "burst")
      and sum(1 for _, _, a in rig.log if a[0] == "drag" and a[3] == "存檔") == 1)
# 動畫提早
br = D.Brain(D.Cfg(), 0.0, layout=LAY, log=logs.append)
br.clock.charges = 1.0
rig = Rig(br, GOOD, PART)
rig.run(1.0)
check("（準備）已存檔進爆發", br.clock.state == "burst")
n0 = len(rig.log)
t_anim = rig.t
rig.run(1.2, anim_fn=lambda t: True)
check("動畫提早 1 秒出現 → 進 recall、動畫中零動作", br.clock.state == "recall" and len(rig.log) == n0
      and abs(br.clock.sec_per_pip - 0.8) < 1e-9)
rig.run(2.0)
check("動畫結束後沉默 2 秒內零動作", len(rig.log) == n0 or br.clock.state == "build")
rig.run(3.0)
check("沉默結束回 build，繼續養盤", br.clock.state == "build")
del t_anim

# 落點不符自動切換（Sim：實際沒特性，Brain 以為有）
sim = S.Sim(seed=11, trait=False, spp=2.0, partner_pips=(1, 2))
br, sim = S.run(lambda sm: D.Brain(D.Cfg(TRAIT=True), 0.0, layout=LAY), sim, 420.0)
check(f"落點不符：實際沒特性 → Brain 自動改用無特性（hits={br.ledger.hits} misses={br.ledger.misses}）", br.trait is False)
sim = S.Sim(seed=11, trait=True, spp=2.0, partner_pips=(1, 2))
br, sim = S.run(lambda sm: D.Brain(D.Cfg(TRAIT=True), 0.0, layout=LAY), sim, 420.0)
check(f"實際有特性 → 維持有特性（hits={br.ledger.hits} misses={br.ledger.misses}）", br.trait is True)
# 合併沒反應 → 封鎖
br = D.Brain(D.Cfg(ENABLE_SAVE=False), 0.0, layout=LAY, log=logs.append)
board3 = bd("A2 A2 . . . | . . . . . | . . . . .")
seen, stable = {}, {}
fired_at = None
fires = []
tt = 0.0
for k in range(80):
    tt += 0.15
    bd2, fr = B.merge_board_reads(board3, seen, stable, tt)
    for a in br.step(tt, bd2, fr, stable, set(), pb("W1 W1 R1 R1 R1 | R1 R1 R1 R1 R1 | R1 R1 R1 R1 R1"), False, False):
        if a[0] == "drag":
            fires.append(tt)
check("拖了兩格都沒變：1 秒後判定沒反應並封鎖數秒（只重試少數次、不是每輪狂拖）", 2 <= len(fires) <= 4 and any("沒反應" in m for m in logs))

# ============================================================ 迷你遊戲模擬 ============================================================
print("── 迷你遊戲模擬（虛擬 10 分鐘）──")
SEEDS = (1, 2, 3)


def run_sim(seed, save=True, trait=True, pp=(3, 5), gap=0.0, secs=600.0, cfg_trait=None):
    sim = S.Sim(seed=seed, trait=trait, spp=2.0, partner_pips=pp, recall=save, summon_gap=gap)
    br_, sm = S.run(lambda s_: D.Brain(D.Cfg(ENABLE_SAVE=save, TRAIT=trait if cfg_trait is None else cfg_trait), 0.0, layout=LAY),
                    sim, secs)
    return br_, sm


t0 = time.time()
rs = [run_sim(sd) for sd in SEEDS]
print(f"  （3 局 × 600 秒 用了 {time.time() - t0:.0f} 秒）")
for sd, (br_, sm) in zip(SEEDS, rs):
    left = sum(7 - p_[1] for p_ in sm.partner.values())
    print(f"  有特性 seed={sd}：有效 {sm.eff} 發／打出 {sm.fired}（浪費 {sm.waste}）｜存檔 {sm.saves}｜召回 {sm.recalls}｜"
          f"對方還差 {left} 點｜誤存 {br_.clock.n_false}")
check("從不在爆發中合時光", all(sm.tw_merge_in_burst == 0 for _, sm in rs))
check("從不在爆發中召喚", all(sm.summon_in_burst == 0 for _, sm in rs))
check("從不在爆發中分解", all(sm.decomp_in_burst == 0 for _, sm in rs))
check("動畫／沉默期間零動作", all(sm.acts_in_silence == 0 for _, sm in rs))
check("沒有無效拖曳", all(sm.bad_moves == 0 for _, sm in rs))
fired = sum(sm.fired for _, sm in rs)
waste = sum(sm.waste for _, sm in rs)
print(f"  有特性浪費率 {waste}/{fired} = {waste / max(1, fired):.1%}")
# 只差最後一兩點、湊不到位置時會故意打在已滿的格換骰子（沒壞處）→ 只檢查「缺口還大時不浪費」
early = []
for sd in SEEDS:
    sm = S.Sim(seed=sd, trait=True, spp=2.0, partner_pips=(1, 1))
    S.run(lambda s_: D.Brain(D.Cfg(), 0.0, layout=LAY), sm, 90.0)
    early.append((sm.eff, sm.waste))
print("  對方全 1 點、前 90 秒（有效, 浪費）：", early)
check("有特性：缺口還大時浪費率 < 10%", all(w <= 0.1 * (e + w) and e > 10 for e, w in early))
check("有存檔、召回與預估一致（存檔次數 = 召回次數）", all(abs(sm.saves - sm.recalls) <= 1 for _, sm in rs))
check("每次存檔都有召回次數（沒有誤存）", all(br_.clock.n_false == 0 for br_, _ in rs))
total_need0 = sum(7 - p for p in [S.Sim(seed=sd, partner_pips=(3, 5)).partner[i][1] for sd in SEEDS for i in range(15)])
left_all = sum(7 - p_[1] for _, sm in rs for p_ in sm.partner.values())
print(f"  10 分鐘後對方盤面總共還差 {left_all} 點（起始總共差 {total_need0} 點）→ 完成 {1 - left_all / total_need0:.0%}")
check("10 分鐘內補完 85% 以上的點數", 1 - left_all / total_need0 >= 0.85)

# 對方最後全 7：拉長到 30 分鐘
done_t = []
for sd in SEEDS:
    sim = S.Sim(seed=sd, trait=True, spp=2.0, partner_pips=(3, 5))
    br_ = D.Brain(D.Cfg(), 0.0, layout=LAY)
    seen, stable = {}, {}
    t_done = None
    while sim.t < 1800.0:
        sim.advance(0.15)
        board, fr = B.merge_board_reads(sim.board(), seen, stable, sim.t)
        for a in br_.step(sim.t, board, fr, stable, sim.ready(), sim.partner_board(), sim.can_summon(), sim.anim(),
                          can_decompose=sim.t >= sim.decomp_ok):
            sim.act(a)
        if sim.done():
            t_done = sim.t
            break
    done_t.append(t_done)
print("  補到全 7 的虛擬時間（30 分鐘內）：", [None if x is None else f"{x:.0f} 秒" for x in done_t])
check("拉長到 30 分鐘，對方盤面最後全 7（至少 2/3 局）", sum(x is not None for x in done_t) >= 2)

# 對方全 7 之後：不存檔、不合暗殺（只維持盤面）
sim = S.Sim(seed=4, trait=True, spp=2.0, partner_pips=(7, 7))
br_, sim = S.run(lambda s_: D.Brain(D.Cfg(), 0.0, layout=LAY), sim, 120.0)
check("對方全 7：不存檔、不合暗殺（0 發、0 次存檔），盤面補滿", sim.fired == 0 and sim.saves == 0 and
      all(d is not None for d in sim.own.values()))

# 有召回 vs 關掉存檔
print("── 隊友只差一顆小丑 ──")
t7 = []
for seed in range(1, 13):
    cell = seed * 7 % 15
    sim = S.Sim(seed=seed, trait=True, spp=3.0, partner_pips=(7, 7), charges0=2)
    sim.partner[cell] = ["joker", 1]
    S.run(lambda sm: D.Brain(D.Cfg(TRAIT=True), 0.0, layout=LAY), sim, 300.0)
    t7.append(sim.partner[cell][1])
check(f"其他 14 格都 7 點、最後一格是 1 點小丑：300 秒內多半打得到 7 點（{t7.count(7)}/12 局）", t7.count(7) >= 9)
print("── 有召回 vs 關掉存檔 ──")
rows = []
for gap in (0.0, 8.0):
    a_ = [run_sim(sd, True, pp=(1, 4), gap=gap)[1].eff for sd in SEEDS]
    b_ = [run_sim(sd, False, pp=(1, 4), gap=gap)[1].eff for sd in SEEDS]
    ratio = statistics.mean(a_) / max(1.0, statistics.mean(b_))
    rows.append((gap, statistics.mean(a_), statistics.mean(b_), ratio))
    label_ = "SP 不限" if gap == 0 else f"每 {gap:.0f} 秒才能召喚 1 顆"
    print(f"  {label_}：有召回有效 {statistics.mean(a_):.1f} 發｜關掉存檔（時光當一般材料、無召回）{statistics.mean(b_):.1f} 發｜倍率 {ratio:.2f}")
check("SP 受限時（每 8 秒召喚 1 顆）有召回 ≥ 1.2 倍", rows[1][3] >= 1.2)
nosave_strict = [run_sim(sd, False, pp=(1, 4))[1] for sd in SEEDS[:1]]
check("關掉存檔時不會開始任何召回", all(sm.saves == 0 for sm in nosave_strict))

# 無特性
print("── 無特性模擬 ──")
sim_nt = []
for sd in SEEDS:
    br_, sm = run_sim(sd, True, trait=False, pp=(2, 4))
    sim_nt.append(sm)
    left = sum(7 - p_[1] for p_ in sm.partner.values())
    print(f"  無特性 seed={sd}：有效 {sm.eff}／打出 {sm.fired}（浪費 {sm.waste}）｜存檔 {sm.saves}｜還差 {left} 點")
check("無特性：爆發中也不召喚／不合時光", all(sm.summon_in_burst == 0 and sm.tw_merge_in_burst == 0 and sm.acts_in_silence == 0 for sm in sim_nt))
check("無特性：打出的發數不超過需求太多（總打出 ≤ 起始總需求 × 4；隨機落點、最後幾點只能碰運氣）", all(sm.fired <= 4 * sum(7 - p_[1] for p_ in S.Sim(seed=sd, partner_pips=(2, 4)).partner.values())
                                                      for sd, sm in zip(SEEDS, sim_nt)))

# 讀數雜訊（有些格 unknown）：不誤動
sim = S.Sim(seed=2, trait=True, spp=2.0, partner_pips=(3, 5))
br_, sim = S.run(lambda s_: D.Brain(D.Cfg(), 0.0, layout=LAY), sim, 300.0, noise=0.08)
check(f"8% 的格每輪讀不到：仍零違規（有效 {sim.eff}）", sim.tw_merge_in_burst == 0 and sim.summon_in_burst == 0
      and sim.acts_in_silence == 0 and sim.bad_moves == 0)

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

print("全部通過")
