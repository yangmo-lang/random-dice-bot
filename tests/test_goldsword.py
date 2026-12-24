"""倒轉殺遇到聖劍牌組的隊友：認牌組、認金劍（天上聖劍）、什麼時候停手。不碰雷電、不連 adb。

規則（使用者 2026-12-23）：有特性 → 隊友全 7 點、聖劍全部變金劍才停；沒特性 → 全 7 點、2 把以上金劍就停。
跑法：OPENBLAS_NUM_THREADS=1 python -X utf8 tests/test_goldsword.py
"""
import glob
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "tests")]
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import numpy as np

import bot as B
import core as c
import daozhuan as D
import sim_rewind as S
from vision import Classifier, boulder_color

N_OK = [0]


def check(name, cond):
    print(("通過 " if cond else "失敗 ") + name)
    if not cond:
        raise SystemExit(1)
    N_OK[0] += 1


def tpl(name, pip=None):
    return [(int(os.path.basename(f).split("_")[1]), np.load(f)) for f in sorted(glob.glob(os.path.join(ROOT, "templates", f"{name}_{pip or '*'}_*.npy")))]


NAMES, LAYS, ZH = D.sword_decks()
LAY = dict(LAYS)["月劍魂"]
SW = [i for i in range(15) if LAY[i] == "holysword"]
ALL = set(range(15))

print("── 牌組、版面 ──")
check("decks/ 裡有聖劍的三副都找到，骰子六種、有中文名", {n for n, _ in LAYS} == {"月劍魂", "月劍扭（二月三扭）", "月劍扭（三月二扭）"}
      and set(NAMES) == set(D.SWORD_CORE) and set(ZH) == set(D.SWORD_CORE))
check("月劍魂在我們畫面上是上下顛倒的（聖劍在第 1 行第 1、3、5 列，第 2 行第 4 列，第 3 行第 1、4 列），6 把", SW == [0, 2, 4, 8, 10, 13])
full7 = {i: (LAY[i], 7, "blue" if LAY[i] == "holysword" else None) for i in range(15)}
for nm, lay in LAYS:
    bd = {i: (lay[i], 1, None) for i in range(15)}
    check(f"排好的「{nm}」認得出是它", D.pick_layout(bd, LAYS)[0] == nm)
    few = {i: d if i < 4 else ("empty", 0, None) for i, d in bd.items()}
    check(f"「{nm}」只有 4 格：還沒把握，不選", D.pick_layout(few, LAYS) is None)

print("── 認金劍 ──")
gold = [(p, a) for p, a in tpl("holysword") if D.sword_tone(a) > D.GOLD_TONE]
blue = [(p, a) for p, a in tpl("holysword") if D.sword_tone(a) <= D.GOLD_TONE]
check(f"聖劍模板 {len(gold)} 張金、{len(blue)} 張藍，顏色中間沒有模稜兩可的", len(gold) == 9 and len(blue) == 61 and all(D.sword_tone(a) < D.BLUE_TONE for _, a in blue))
check("金劍模板（1、3、4 點）點數全對", all(D.gold_pip(a) == p for p, a in gold))
std = np.load(os.path.join(B.BOSS_DIR, "gold_sword.npy"))
check("1–7 點標準圖各自認成自己", [D.gold_pip(a) for a in std] == [1, 2, 3, 4, 5, 6, 7])
rng = np.random.default_rng(1)
check("標準圖加雜訊、暗一點也都認對", all(D.gold_pip(np.clip(a * 0.93 + rng.normal(0, 12, a.shape), 0, 255).astype(np.uint8)) == k + 1 for k, a in enumerate(std)))
others = [a for n in ("moon", "scope", "snowball", "soul", "warp", "boulder", "joker", "transfer", "sword", "melody") for _, a in tpl(n)]
check(f"別的骰子 {len(others)} 張，沒有一張被當成金劍", not any(D.sword_tone(a) > D.GOLD_TONE and D.gold_pip(a) for a in others))
ball = std[6].copy()
yy, xx = np.mgrid[0:52, 0:52]
for x, y in ((12, 14), (38, 14), (26, 26), (14, 38), (38, 38), (26, 12), (12, 26), (38, 26)):
    ball[np.hypot(xx - x, yy - y) < 9] = (190, 100, 50)
check("7 點金劍被自己射出的橘球蓋滿：回報看不清楚，不亂猜點數", D.gold_pip(ball) in (None, 0))

print("── 讀隊友盤面：自動認牌組 ──")
os.environ["RDBOT_DECK"] = "倒轉殺（第二台）"


def paint(board, rows=D.PARTNER_ROWS):
    """把模板貼成一張合作畫面（只有隊友盤面）。board：{格: (名稱, 點數, 色)}。"""
    img = np.zeros((960, 540, 3), np.uint8)
    for i, (n, p, col) in board.items():
        if n == "empty":
            continue
        a = std[p - 1] if col == "gold" else next(a for q, a in tpl(n, p) if (n != "holysword" or D.sword_tone(a) < 0) and (n != "boulder" or boulder_color(a) == (col or "blue")))
        x, y = c.COLS_X[i % 5], rows[i // 5]
        img[y - 26:y + 26, x - 26:x + 26] = a
    return img


loads = []


def load_sword():
    loads.append(1)
    return Classifier(names=NAMES)


pr = D.PartnerReader(Classifier(names=D.partner_dice("巨扭（旋律）")), load_sword=load_sword)
blay = D.partner_layout("巨扭（旋律）")
img = paint({i: (blay[i], 1 + i % 7, None) for i in range(15)})
for k in range(10):
    pb, fr = pr.read(img, 0.3 * k)
check("巨扭隊友：不換、聖劍的辨識器連載入都沒有", not pr.sword and not loads and [pb[i][:2] for i in range(15)] == [(blay[i], 1 + i % 7) for i in range(15)])
mix = {i: (LAY[i], 1 + i % 7, ("gold" if i in (0, 8) else "blue") if LAY[i] == "holysword" else None) for i in range(15)}
img = paint(mix)
at = None
for k in range(10):
    pb, fr = pr.read(img, 10 + 0.3 * k)
    at = at if at is not None or not pr.sword else 0.3 * k
check(f"聖劍隊友：連續看到 1 秒以上才換（{at:.1f} 秒）、只載入一次", pr.sword and 1.0 <= at <= 1.5 and len(loads) == 1)
check("15 格的種類、點數、金或藍全對", pb == mix and fr == ALL)
reds = [i for i in range(15) if blay[i] == "boulder"][::2]
img = paint({i: (blay[i], 7, "red" if i in reds else None) for i in range(15)})
for k in range(15):
    pb, fr = pr.read(img, 20 + 0.3 * k)
check("換回巨扭隊友（6 紅 6 藍）：也會換回來", not pr.sword and all(pb[i][0] == blay[i] for i in range(15)))
pr.read(paint(mix), 30.0, quick=True)
check("--dry 只讀一張：馬上換", pr.sword)
pr.reset()
check("換一場：從巨扭重新認", not pr.sword and pr.board is None)
p0 = D.PartnerReader(pr.clf)
for k in range(10):
    p0.read(paint(mix), 0.3 * k)
check("沒給聖劍辨識器：永遠不換（舊的用法不變）", not p0.sword)

print("── 停手的條件 ──")
NEVER = [-1e9] * 15


def colored(n_gold, base=full7):
    out = dict(base)
    for k, i in enumerate(SW):
        out[i] = ("holysword", out[i][1], "gold" if k < n_gold else "blue")
    return out


def feed(w, board, t, sec, fresh=ALL):
    end = t + sec
    while t < end:
        w.feed(t, board, fresh, LAY)
        t += 0.3
    return t


def verdict(n_gold, goal, sec=1.0, landed=NEVER):
    w = D.PartnerWatch(D.SWORD_CORE)
    feed(w, colored(n_gold), 0.0, sec)
    return w.gold_verdict(LAY, landed, goal)


check("有特性：0～5 把金 → 繼續打；6 把全金 → 停", [verdict(n, None)[0] for n in range(7)] == ["gold"] * 6 + ["stop"])
check("沒特性：0、1 把金 → 繼續打；2～6 把 → 停", [verdict(n, D.GOLD_ENOUGH)[0] for n in range(7)] == ["gold"] * 2 + ["stop"] * 5)
m, g_, b_, r_ = verdict(2, None)
check("金的 2 把、藍的 4 把，看穩的藍劍都可以打", (g_, b_, r_) == ({0, 2}, {4, 8, 10, 13}, {4, 8, 10, 13}))
check("才看到 1 張：全金也先等、藍的也還不能打", verdict(6, None, 0.1)[0] == "wait" and verdict(2, None, 0.1)[3] == set())
land = list(NEVER)
land[4] = 5.0
check("第 1 行第 5 列有一發還沒落地：那把先不打，別把照打", verdict(2, None, 1.0, land)[3] == {8, 10, 13})
lack = dict(colored(6))
lack[1] = (LAY[1], 6, None)
w = D.PartnerWatch(D.SWORD_CORE)
feed(w, lack, 0.0, 1.0)
check("全金但有一格 6 點：還不能停", w.gold_verdict(LAY, NEVER)[0] == "raise")
w = D.PartnerWatch(D.SWORD_CORE)
t = feed(w, colored(6), 0.0, 1.0)
assert w.gold_verdict(LAY, NEVER)[0] == "stop"
t2 = feed(w, colored(5), t, 2.4)
check("停手後一把變藍不到 3 秒：不理", w.gold_verdict(LAY, NEVER)[0] == "stop")
feed(w, colored(5), t2, 1.2)
check("變藍滿 3 秒：又要打", w.gold_verdict(LAY, NEVER)[0] == "gold")
w = D.PartnerWatch(D.SWORD_CORE)
t = feed(w, colored(3), 0.0, 1.0)
assert w.gold_verdict(LAY, NEVER, 2)[0] == "stop"
t = feed(w, colored(2), t, 5.0)
check("沒特性、停手後 3 金變 2 金：還是夠，不動", w.gold_verdict(LAY, NEVER, 2)[0] == "stop")
feed(w, colored(1), t, 5.0)
check("剩 1 金：又要打", w.gold_verdict(LAY, NEVER, 2)[0] == "gold")

print("── 真錄影（月劍魂滿盤、6 把全金的 5 分鐘）──")
TK = {"H": "holysword", "L": "moon", "P": "scope", "X": "snowball", "S": "soul", "W": "warp"}


def tok(x):
    if x in "?#.":
        return ({"?": "unknown", "#": "blocked", ".": "empty"}[x], 0, None)
    return ("holysword", int(x[1]), "gold" if x[2:] == "g" else "blue") if x[0] == "H" else (TK[x[0]], int(x[1]), None)


with open(os.path.join(ROOT, "tests", "data", "partner_sword7.json"), encoding="utf-8") as f:
    REC = [(t, [tok(x) for x in s.split()]) for t, s in json.load(f)]
own = [w for r in (2, 1, 0) for w in LAY[r * 5:r * 5 + 5]]            # 錄的是自己的盤面，沒有上下顛倒
for goal in (None, D.GOLD_ENOUGH):
    w, v = D.PartnerWatch(D.SWORD_CORE), []
    for t, row in REC:
        # 錄影裡兩格搜魂還沒排好（第 1 行第 3 列 2 點、第 2 行第 2 列在換骰子）；當成已經 7 點，其他 13 格照錄影
        p = {i: ("soul", 7, None) if own[i] == "soul" else d for i, d in enumerate(row)}
        w.feed(t, p, {i for i, d in p.items() if d[0] != "unknown"}, own)
        v.append(w.gold_verdict(own, NEVER, goal)[0])
    k = v.index("stop")
    check(f"目標 {'全金' if goal is None else '2 金'}：第 {REC[k][0]:.1f} 秒停手，之後 {len(v) - k} 張都沒有再說要打（單張讀不完整的有 {sum(any(d[1] == 0 for d in r) for _, r in REC)} 張）",
          REC[k][0] < 15 and set(v[k:]) == {"stop"})

print("── Brain ──")
A = "assassin"


def brain(trait=True, **kw):
    lg = []
    b = D.Brain(D.Cfg(TRAIT=trait, **kw), 0.0, layout=blay, log=lg.append)
    b.set_deck(True, LAYS, blay)
    return b, lg


def run(b, board, partner, sec, t=0.0):
    """自己的盤面不變（每一手都重新出現），跑 sec 秒；partner(時間) → 隊友盤面。回傳 [(時間, 動作)]。"""
    seen, stable, out, end = {}, {}, [], t + sec
    while t < end:
        t += 0.3
        bd, fr = B.merge_board_reads(board, seen, stable, t)
        out += [(t, a) for a in b.step(t, bd, fr, stable, {i for i, d in board.items() if d[0] == "echo"}, partner(t), True, False, charge=(0, 0.1))]
        b.pend.clear()
    return out


pairs = {i: (A, 1 + i // 2 % 6, None) for i in range(15)}
b, lg = brain()
acts = run(b, pairs, lambda t: colored(2), 20.0)
cells = [a[2] for _, a in acts if a[0] == "drag" and a[4]]
check("認出版面和規則會說一聲", any("聖劍全部變金劍" in m for m in lg) and any("像「月劍魂」" in m for m in lg))
soul = {i for i in range(15) if LAY[i] == "soul"}
check(f"有特性、全 7、2 金 4 藍：{len(cells)} 手暗殺，四把藍劍都打到、金劍和 7 點的搜魂一發都沒中", {4, 8, 10, 13} <= set(cells) and not set(cells) & ({0, 2} | soul))
need, g, _ = b._gold_need(50.0, "gold", [0] * 15, [0] * 15, {4, 8, 10}, {8})
check("同一把藍劍等落地、看過顏色才算還要打；飛行中的那格照樣留著值錢", need == [int(i == 8) for i in range(15)] and [i for i in range(15) if g[i]] == [4, 8, 10])
b, lg = brain()
acts = run(b, pairs, lambda t: colored(6), 20.0)
safe = {i for i in range(15) if LAY[i] in D.SAFE7}
check("有特性、全 7、全金：停手，不召喚；清盤面的暗殺只落在月、雪球那幾格", b.said == "stop" and not any(a[0] == "summon" for _, a in acts)
      and {a[2] for _, a in acts if a[0] == "drag" and a[4]} <= safe and any("金劍 6／6：停手" in m for m in lg))
b, lg = brain(False)
run(b, pairs, lambda t: colored(2), 20.0)
check("沒特性、2 金：停手", b.said == "stop" and any("2 把以上金劍" in m for m in lg) and any("金劍 2／6：停手" in m for m in lg))
b, lg = brain(False)
acts = run(b, pairs, lambda t: colored(1), 20.0)
ts = sorted({t for t, a in acts if a[0] == "drag" and a[4]})
check(f"沒特性、1 金：繼續打，一次一手、看過結果再打（{len(ts)} 手，最短隔 {min(y - x for x, y in zip(ts, ts[1:])):.1f} 秒）",
      len(ts) == sum(1 for _, a in acts if a[0] == "drag" and a[4]) >= 3 and min(y - x for x, y in zip(ts, ts[1:])) >= 2.0 and b.said == 1)
b, lg = brain()
six = {i: (d[0], 5, d[2]) for i, d in colored(2).items()}
acts = run(b, pairs, lambda t: {**six, 0: ("holysword", 7, "gold")}, 8.0)
check("還在補點數時，已經 7 點的金劍也不會被打到", 0 not in {a[2] for _, a in acts if a[0] == "drag" and a[4]} and any(a[0] == "drag" and a[4] for _, a in acts))
b, lg = brain()
odd = {i: (NAMES[(i * 2 + i // 5) % 5], 3, "blue" if NAMES[(i * 2 + i // 5) % 5] == "holysword" else None) for i in range(15)}
run(b, pairs, lambda t: odd, 140.0)
n0 = sum(D.partner_need(odd, None, b._layout_now(140.0, odd), core=D.SWORD_CORE))
run(b, pairs, lambda t: odd, 60.0, 140.0)
n1 = sum(D.partner_need(odd, None, b._layout_now(200.0, odd), core=D.SWORD_CORE))
check(f"隊友自己的排法（跟三副都不像）：140 秒還不當目標（要打 {n0} 點），3 分鐘後每格都打（{n1} 點）", n0 == 0 and n1 == 60 and any("每格都打" in m for m in lg))
near = dict(full7)                                     # 只跟月劍魂差兩格：放對的超過一半，比例的退路不會觸發
near[1], near[2] = ("holysword", 3, "blue"), ("scope", 3, None)
b, lg = brain()
run(b, pairs, lambda t: near, 170.0)
n0 = sum(D.partner_need(near, None, b._layout_now(170.0, near), core=D.SWORD_CORE))
run(b, pairs, lambda t: near, 15.0, 170.0)
n1 = sum(D.partner_need(near, None, b._layout_now(185.0, near), core=D.SWORD_CORE))
check(f"只差兩格的自己排法：{D.SETTLE:.0f} 秒沒換過骰子就連那兩格也打（{n0} → {n1} 點）", n0 == 0 and n1 == 8 and any("照隊友自己的排法" in m for m in lg))
b.set_deck(False, layout=blay)
check("換回巨扭隊友：版面、規則都換回來", not b.sword and b.layout == blay and b.watch.core == D.CORE)

print("── 備用 SP（被 boss 打掉骰子時手上要有錢補）──")


def thin(n):
    """前 n 格有骰子（點數岔開，幾乎沒得合），其他空。"""
    kinds = ("assassin", "joker", "metastasis", "timewinder", "echo")
    return {i: (kinds[i % 5], 1 + i % 7, None) if i < n else ("empty", 0, None) for i in range(15)}


def money(n, cost=1000):
    """剛好買得起 n 顆的 SP。"""
    return sum(cost + 10 * k for k in range(n))


def res_run(b, board, partner, sp, cost=1000, sec=4.0, up_ok=None):
    """帶 SP、費用讀數跑 sec 秒（召喚鈕亮），回傳全部動作。"""
    seen, stable, out, t = {}, {}, [], 0.0
    while t < sec:
        t += 0.3
        bd, fr = B.merge_board_reads(board, seen, stable, t)
        out += b.step(t, bd, fr, stable, set(), partner, True, False, up_ok=up_ok, charge=(0, 0.1), sp=sp, cost=cost)
        b.pend.clear()
    return out


def summoned(acts):
    return any(a[0] == "summon" for a in acts)


def res_brain(sword=True, **kw):
    kw = {"SWORD_RESERVE": 3, "SWORD_MIN_DICE": 10, "WAVE": False, **kw}
    if sword:
        return brain(True, **kw)[0]
    return D.Brain(D.Cfg(**kw), 0.0, layout=blay)


P2 = colored(2)
check("盤面夠厚（12 顆 ≥ 10）、只買得起 3 顆：留著不召喚", not summoned(res_run(res_brain(), thin(12), P2, money(3))))
check("召喚一次連點兩下：買得起 4 顆時點完只剩 2 顆的錢，也不召喚", not summoned(res_run(res_brain(), thin(12), P2, money(4))))
check("買得起 5 顆（備用 3 ＋ 兩下）：召喚", summoned(res_run(res_brain(), thin(12), P2, money(5))))
check("只剩 1 個空格、買得起 4 顆：召喚（只會多 1 顆）", summoned(res_run(res_brain(), thin(14), P2, money(4))))
check("被打到剩 9 顆（< 10）：動用備用 SP，只買得起 1 顆也召喚", summoned(res_run(res_brain(), thin(9), P2, money(1))))
bad = []
for n_ in (2, 3, 4, 6):
    for m_ in (8, 10, 12):
        for k in range(m_):
            if not summoned(res_run(res_brain(SWORD_RESERVE=n_, SWORD_MIN_DICE=m_), thin(k), P2, money(1), sec=2.0)):
                bad.append((n_, m_, k))
        if not summoned(res_run(res_brain(SWORD_RESERVE=n_, SWORD_MIN_DICE=m_), thin(m_), P2, money(n_ + 2), sec=2.0)):
            bad.append((n_, m_, "厚"))
check(f"不會卡死：各種備用／下限組合，盤面薄又買得起就一定召喚，錢超過備用也召喚（失敗 {bad[:3]}）", not bad)
b = res_brain()
res_run(b, thin(12), P2, money(3), sec=30.0)
check("為了備用不召喚的時間不算「沒 SP」：補骰秒數沒被拉長", b.refill_sec == b.cfg.REFILL_DEFAULT and b.wave == "" and b.poor == 0.0)
check("巨扭隊友：備用 SP 不作用，買得起 1 顆就召喚", summoned(res_run(res_brain(False), thin(12), {i: (blay[i], 3, None) for i in range(15)}, money(1))))
b = res_brain()
seen, stable, out, t = {}, {}, [], 0.0
while t < 4.0:
    t += 0.3
    bd, fr = B.merge_board_reads(thin(12), seen, stable, t)
    out += b.step(t, bd, fr, stable, set(), P2, True, False, charge=(0, 0.1))
    b.pend.clear()
check("沒有 SP 讀數：照舊打，召喚鈕亮就召喚", summoned(out))
a0 = res_run(res_brain(SWORD_RESERVE=0), thin(12), colored(6), money(20))
a1 = res_run(res_brain(), thin(12), colored(6), money(20))
check("停手（6 把全金）：備用 SP 不影響，0 召喚、清版動作一樣", a0 == a1 and not summoned(a1))
ups = {"timewinder": True, "echo": True}
full15 = thin(15)
check("盤滿：升級會吃掉備用 SP 就不升；錢夠多才升",
      not any(a[0] == "upgrade" for a in res_run(res_brain(), full15, P2, money(3) + 50, up_ok=ups))
      and any(a[0] == "upgrade" for a in res_run(res_brain(), full15, P2, money(3) + 500, up_ok=ups)))
check("存錢一波打只在聖劍隊友時啟動（巨扭隊友一直沒 SP 也不存）", D.Cfg().WAVE_SWORD_ONLY)
b = D.Brain(D.Cfg(WAVE=True), 0.0, layout=blay)
seen, stable, t = {}, {}, 0.0
while t < 60.0:
    t += 0.3
    bd, fr = B.merge_board_reads(thin(6), seen, stable, t)
    b.step(t, bd, fr, stable, set(), {i: (blay[i], 3, None) for i in range(15)}, False, False, charge=(0, 0.1))
    b.pend.clear()
check("巨扭隊友 60 秒沒 SP：不進存錢模式", b.wave == "")

print("── 整局模擬（隊友的聖劍每次被打中 15% 變金）──")
for trait, seed in ((True, 11), (True, 12), (True, 13), (False, 11), (False, 12), (False, 13)):
    nm, lay = LAYS[seed % 3]
    sim = S.SwordSim(seed=seed, trait=trait, layout=lay, start7=True)
    deck = D.load_deck("倒轉殺（有特性）" if trait else "倒轉殺（無特性）")
    b = D.Brain(D.Cfg.from_deck(deck), 0.0, layout=blay)
    b.set_deck(True, LAYS, blay)
    stop = None
    for _ in S.coop_steps(b, sim, 3000.0, True, None, False):
        stop = stop or (sim.t if b.said == "stop" else None)
        if stop and sim.t > stop + 30:
            break
    sw = [i for i in range(15) if lay[i] == "holysword"]
    n = sum(sim.p_gold[i] for i in sw)
    check(f"{'有' if trait else '沒'}特性、{nm}、種子 {seed}：{stop:.0f} 秒停手，金劍 {n}／{len(sw)}，隊友還是全 7", b.said == "stop" and (n == len(sw) if trait else n >= 2) and sim.need() == 0)
print(f"全部通過（{N_OK[0]} 項）")
