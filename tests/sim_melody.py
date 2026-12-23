"""巨扭（旋律）完整規則的排版模擬：比 sim_layout.py 多了旋律交換／冷卻、魔劍鎖定減半、SP 召喚與升級、
藍巨石充能觸發、倒轉殺隊友、讀圖誤讀；跑的是真正的 bot.LayoutRunner.step。
規則來源是實測（2026-12-22 練習模式：旋律冷卻、交換、重抽顏色、小丑複製）；沒量過的地方在程式裡用「假設」標出來。

跑法：OPENBLAS_NUM_THREADS=1 python -X utf8 tests/sim_melody.py --games 300 --start empty --help-gap 8 --jobs 6
      比較舊版：加 --code <放舊 bot.py／core.py 的資料夾>；改參數：--set MELODY_RED_MARGIN=1
      收尾盤：--start late --wrong 2；舊程式看不到旋律冷卻 --see 0，新程式 --see 1；--json out.json 存每局原始數字
"""
import argparse
import ast
import contextlib
import json
import multiprocessing as mp
import os
import random
import statistics
import sys
import time


def _pick_code_dir():
    """要在 import bot 之前決定從哪個資料夾載入；spawn 出來的子行程靠環境變數 SIM_CODE（也讀得到同一份 sys.argv）。"""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = os.environ.get("SIM_CODE")
    argv = sys.argv
    if "--code" in argv and argv.index("--code") + 1 < len(argv):
        code = argv[argv.index("--code") + 1]
    code = os.path.abspath(code) if code else root
    os.environ["SIM_CODE"] = code
    sys.path.insert(0, code)
    if code != root:
        sys.path.append(root)                      # 舊版資料夾少的模組（例如 ld_disk）從 repo 補；bot／core 仍用 code 那份
    return code


CODE_DIR = _pick_code_dir()
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import numpy as np

import bot as B
import core as c

IMG = np.zeros((960, 540, 3), np.uint8)
KINDS = ["boulder", "warp", "melody", "joker", "sword"]
MELODY_CD = 49.7        # 旋律交換後這顆的冷卻（實測）
CHARGE_1 = 15.0         # 1 點藍巨石充滿要幾秒，n 點 = 這個 ÷ n。看巨石階級（--charge）：2026-12-23 四場連線量到階級 12 是 15.1 秒（387 次）、階級 9 是 21.0 秒（262 次）
HOLD_SEC = 20.0         # 騎士前一回合約 20 秒：滿藍留著，只打多出來的
DECOMP_CD = 60.0
SWORD_LOCK = 10.0
UP_COST = [100, 200, 400, 700]
# 開局到現在總共拿到多少 SP（含開局 100）：2026-12-23 四場連線、從畫面上的 SP、召喚費用、升級等級反推，兩邊拿到的一樣多
SP_REAL = [(0, 100), (27, 465), (61, 980), (90, 1730), (118, 2520), (151, 3730), (180, 4900), (208, 5880), (241, 7310),
           (270, 8850), (299, 10250), (332, 12060), (360, 13650), (421, 17600), (479, 21200), (540, 25000), (601, 28700)]
CAP = 1800.0
STAY66 = 5.0            # o["stop66"]：6 紅全 7 要連續幾秒才算達成
DECK = "巨扭（旋律）"
MAX_REDS = 6            # 完成的條件：紅巨石 1～6 顆（使用者：6 紅 6 藍）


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


class Die:
    """一顆骰子。ready：旋律下次可交換的時間；lock：魔劍鎖定到何時（0 = 沒鎖）；charge：藍巨石充滿的時間。"""
    __slots__ = ("k", "p", "col", "ready", "lock", "charge")

    def __init__(self, k, p, col=None, ready=0.0, lock=0.0, charge=0.0):
        self.k, self.p, self.col, self.ready, self.lock, self.charge = k, p, col, ready, lock, charge


def sp_total(t):
    """開局 t 秒時總共拿到多少 SP（SP_REAL 內插，超過表尾用最後一段的速度）。"""
    for (a, x), (z, y) in zip(SP_REAL, SP_REAL[1:]):
        if t <= z:
            break
    return x + (y - x) * (t - a) / (z - a)


def apply_sets(sets):
    """--set KEY=VAL：暫時改 bot 的大寫參數；bot 沒有這個名字就報錯（打錯字不要默默沒作用）。"""
    for s in sets:
        k, _, v = s.partition("=")
        if not k.isupper() or not hasattr(B, k):
            raise SystemExit(f"bot 沒有這個參數：{k}")
        setattr(B, k, ast.literal_eval(v))


def init_worker(sets, charge=CHARGE_1):
    global CHARGE_1
    CHARGE_1 = charge
    B.apply_deck(DECK)
    apply_sets(sets)


def game(seed, o, trace=None, ally=None):
    """跑一局，回傳這局的各種數字（dict）。o = 選項 dict；trace(秒, 盤面, 動作次數, 分解好了沒)：每輪呼叫，拿來看時間花在哪。
    ally(秒, 盤面)：有給就不用內建 partner()，每輪開頭呼叫一次，由它把真的倒轉殺方推進到「開局後秒數」（sim_pair 用）。
    o["full"]：達成 goal 後不停，進入維持期（不再呼叫 lr.step，只剩巨石觸發和隊友），直到 15 格都放對、紅 1～6 顆、全部 7 點（t7）或 CAP；
    full 時多記 t7、power（0～720 秒「放對的骰子點數總和 ÷ 105」的時間平均，提早結束用最後的值補滿）。
    o["knight"]：開局後這一秒，騎士把整盤骰子換成隨機種類、點數不變（第 15 回合約 270 秒；13 場實戰有 6 場被換盤）；
    t14／t15／goal 改從被換盤那一刻起算。
    o["knight_kill"]：騎士出生時滿藍夠多就當場打死、不換盤（14 場實戰：出生 1 秒內 4 發以上 7 場都沒被換，3 發 3 場換 2 場，
    2 發以下 4 場全換）；這時 t14／t15／goal 都從開局算（被換盤的話是「重新排好」的時間），多記 shuf = 有沒有被換盤、
    kblue = 騎士出生時有幾顆滿藍。
    o["miss"]：拖曳有這個機率遊戲沒收到（實戰紀錄 643 次合成有 48 次沒反應）。
    以下是 2026-12-23 四場連線量到、原本沒算進去的：
    o["sp_real"]：SP 收入用 SP_REAL（原本的公式 5 分鐘後多算兩成以上）。
    o["summon_miss"]：按完召喚 0.15 秒內的拖曳，有這個機率遊戲不理（40 次漏 13 次；只拖 102 次漏 0 次）。
    o["knight_need"]：騎士出生時要幾顆滿藍才擋得住。階級 12 是 4，3 顆時三場有兩場被換盤；
    階級 9 是 5，4 顆時三場全換（轉盤時還剩 3700～4700 血）。
    o["leak"]：第 14 回合有這個機率需要 1～3 發才清得掉小怪。怪在騎士前 16～6.5 秒走在扭曲範圍，bot 肯打的就在這時打掉；
    到前 6.5 秒還沒清完就是快漏怪，不管留幾顆都得一發一發打到清完（四場連線：騎士前 5～8 秒打了 0、3、1、2 發）。
    o["lion"]：這一秒獅子王怒吼，每顆骰子三分之一機會少 1 點，1 點的直接不見（第 25 回合）。
    以下是 2026-12-23 連線實測、倒轉殺會把巨石紅藍重抽之後加的（sim_pair 用）：
    o["trig_gap"]：巨石觸發每幾秒一次（預設 3.0；全 7 點時實測約每秒 0.88 次）。
    o["shots_log"]：給一個 list，每次觸發 append (開局後秒數, 藍的格, 紅的格)（互換之前的格號；sim_pair 拿來算讀圖誤讀的時段）。
    o["stop66"]：只在 full 時有意義，數字 = 達成 6 紅全 7 之後再跑幾秒。t7 改成「15 格放對、全 7 點、已經維持期」的第一次（不看紅的顆數，
    之後由倒轉殺湊）；多記 t66 = 第一次全 7 而且剛好 6 紅、連續 STAY66 秒（沒達成 = CAP；回音＋暗殺一次兩發，第一發湊到 6 紅、
    0.2 秒後第二發又重抽掉的不算）、hold66 = t66 之後「全 7 而且 6 紅」占的時間比例（沒達成 = 0）。
    達成 t66 之後不停，跑滿 stop66 秒（或到 CAP）才結束。"""
    rnd, clock = random.Random(seed), Clock()
    want = {i: w.split("_")[0] for i, w in B.WANT.items()}
    late = o["start"] == "late"
    t0 = clock.now
    off = 600.0 if late else 0.0                  # 收入公式用的 t = 開局後秒數（late 從 600 算）
    st = dict(sp=5000.0 if late else 100.0, sp_at=t0, n=o["late_summons"] if late else 0, sword_at=-1e9,
              decomp_at=t0 if late else t0, trig_at=t0, help_at=t0 + 45.0, tap_at=-1e9, shot_at=-1e9)
    lv = [1] * 5
    cnt = dict(merge=0, joker=0, sword=0, decompose=0, summon=0, mel_ok=0, mel_nr=0, drag_nr=0, upgrade=0)
    summon_min = [0, 0]                           # 第 1、2 分鐘召喚幾顆

    def new_die(p=1):
        k = rnd.choice(KINDS)
        col = rnd.choice(("red", "blue")) if k == "boulder" else None
        return Die(k, p, col, charge=clock.now + CHARGE_1 / p)

    # ---- 開局盤面 ----
    b = [None] * 15
    if late:
        K = o["wrong"]
        wrong = set(rnd.sample(range(15), K))
        while True:
            cols = {i: rnd.choice(("red", "blue")) for i in range(15) if want[i] == "boulder"}
            right_b = [cols[i] for i in cols if i not in wrong]
            if right_b.count("red") >= 2 and right_b.count("blue") >= 2:
                break
        for i in range(15):
            if i in wrong:
                d = new_die(rnd.choice((1, 2, 3)))
                while d.k == want[i]:
                    d = new_die(d.p)
                d.charge = 0.0
                b[i] = d
            else:
                b[i] = Die(want[i], 7, cols.get(i), charge=0.0)

    def accrue():
        """SP 累積到現在：收入每秒 4.5 + 13.7*(t/60)，積分。"""
        a, z = st["sp_at"] - t0 + off, clock.now - t0 + off
        if o.get("sp_real"):
            st["sp"] += sp_total(z) - sp_total(a)
        else:
            st["sp"] += 4.5 * (z - a) + 13.7 / 120.0 * (z * z - a * a)
        st["sp_at"] = clock.now

    def settle():
        """魔劍鎖定到期：點數減半，1 點變空格。"""
        for i, d in enumerate(b):
            if d is not None and d.lock and clock.now >= d.lock:
                d.lock = 0.0
                d.p //= 2
                if d.p == 0:
                    b[i] = None

    def bin_summon():
        t = clock.now - t0
        if t < 60:
            summon_min[0] += 1
        elif t < 120:
            summon_min[1] += 1

    def tap(x, y):
        settle()
        if (x, y) == tuple(c.SUMMON):
            accrue()
            free = [i for i in range(15) if b[i] is None]
            cost = 10 * (st["n"] + 1)
            st["tap_at"] = clock.now
            if free and st["sp"] >= cost:
                st["sp"] -= cost
                st["n"] += 1
                b[rnd.choice(free)] = new_die(1)
                cnt["summon"] += 1
                bin_summon()
        elif y == c.UPGRADE_Y and x in c.UPGRADE_X:
            k = c.UPGRADE_X.index(x)
            accrue()
            if lv[k] < 5 and st["sp"] >= UP_COST[lv[k] - 1]:
                st["sp"] -= UP_COST[lv[k] - 1]
                lv[k] += 1
                cnt["upgrade"] += 1

    def drag(i, j, *_):
        """c.drag_cell：合成／小丑複製／旋律換點數。拖一次花 0.12 秒。"""
        quick = clock.now - st["tap_at"] < 0.15
        clock.now += 0.12
        settle()
        a, d = b[i], b[j]
        if (o.get("miss") and rnd.random() < o["miss"]) or (quick and o.get("summon_miss") and rnd.random() < o["summon_miss"]):
            cnt["mel_nr" if a is not None and a.k == "melody" and d is not None and d.k != "melody" else "drag_nr"] += 1
            return
        if i == j or a is None or d is None or a.lock or d.lock:
            cnt["drag_nr"] += 1
            return
        if a.k == d.k and a.p == d.p and a.p < 7:                    # 合成（旋律冷卻中也能合）
            b[j] = new_die(a.p + 1)
            b[i] = None
            cnt["merge"] += 1
        elif a.k == "joker" and a.k != d.k and a.p == d.p:           # 小丑複製（複製出的旋律可馬上用）
            b[i] = Die(d.k, d.p, d.col, 0.0, 0.0, clock.now + CHARGE_1 / d.p if d.k == "boulder" else 0.0)   # 假設：複製的藍巨石重新充能
            cnt["joker"] += 1
        elif a.k == "melody" and a.k != d.k and a.p != d.p and clock.now >= a.ready:
            a.p, d.p = d.p, a.p
            if d.k == "boulder":                                     # 巨石換了點數：顏色重新隨機、充能歸零
                d.col = rnd.choice(("red", "blue"))
                d.charge = clock.now + CHARGE_1 / d.p
            a.ready = clock.now + MELODY_CD
            cnt["mel_ok"] += 1
        else:
            cnt["mel_nr" if a.k == "melody" else "drag_nr"] += 1

    def swipe(x, y, x2=None, y2=None, *_):
        """拖到 c.DECOMPOSE = 分解（60 秒冷卻）。"""
        clock.now += 0.12
        settle()
        if (x2, y2) != tuple(c.DECOMPOSE):
            return
        i = c.COLS_X.index(x) + 5 * c.ROWS_Y.index(y)
        if b[i] is not None and not b[i].lock and clock.now >= st["decomp_at"]:
            n, b[i] = b[i].p, None
            # 分解 N 點的骰子，別的骰子有 N 顆各 +1 點；充滿的藍巨石被加點會重新充能（2026-12-23 連線 127 次，見 巨扭流程.md）
            up = [d for d in b if d is not None and d.p < 7]
            for d in rnd.sample(up, min(n, len(up))):
                d.p += 1
                if d.k == "boulder":
                    d.charge = clock.now + CHARGE_1 / d.p
            st["decomp_at"] = clock.now + DECOMP_CD
            cnt["decompose"] += 1

    def sword_pick(v):
        """B.sword_pick：呼叫一次 0.9 秒；場上有魔劍而且距上次成功 ≥10 秒才開得了選單。"""
        clock.now += 0.9
        settle()
        if clock.now - st["sword_at"] < 10.0 or not any(d is not None and d.k == "sword" for d in b):
            return "not_open"
        st["sword_at"] = clock.now
        d = b[v]
        if d is not None and not d.lock:                              # 假設：點到空格或鎖定中的格子沒作用，但仍算成功用掉
            d.lock = clock.now + SWORD_LOCK
            cnt["sword"] += 1
        return "ok"

    def summon_ready(_):
        accrue()
        return any(d is None for d in b) and st["sp"] >= 10 * (st["n"] + 1)

    def upgrade_ok(_, k):
        accrue()
        return lv[k] < 5 and st["sp"] >= UP_COST[lv[k] - 1]

    def decomp_ready(_):
        return clock.now >= st["decomp_at"]

    # ---- 世界事件 ----
    trig = set()                                  # 剛換位的兩格：主迴圈會放進 fired

    def ready_blues():
        return [i for i, d in enumerate(b)
                if d is not None and d.k == "boulder" and d.col == "blue" and clock.now >= d.charge and not d.lock]

    def shoot(i, reds):
        """藍 i 打點數最高的紅，一半機會兩顆整顆互換位置；藍的重新充能。打過的紅從 reds 拿掉（一輪一顆紅只打一次）。"""
        j = max(reds, key=lambda x: b[x].p)
        reds.remove(j)
        if o.get("shots_log") is not None:
            o["shots_log"].append((clock.now - t0, i, j))
        b[i].charge = clock.now + CHARGE_1 / b[i].p
        if rnd.random() < 0.5:
            b[i], b[j] = b[j], b[i]
            trig.update((i, j))

    def before_knight(left):
        """騎士前一回合（o["leak"]）：每輪照 bot 的留石規則最多打一發，left = 離騎士出生幾秒。
        場上有小怪時，超過要留的、騎士出生前充得回來的，不管需不需要都會打；快漏了（left <= 6.5 還沒清完）才動到要留的。"""
        blues = sorted(ready_blues(), key=lambda x: -b[x].p)
        reds = [i for i, d in enumerate(b) if d is not None and d.k == "boulder" and d.col == "red" and not d.lock]
        if not blues or not reds or left > 16.0 or clock.now - st["shot_at"] < 0.3 or (need[0] <= 0 and left <= 4.5):
            return
        n = sum(d is not None and d.k == "boulder" and d.col == "blue" for d in b)
        free = ([i for i in blues if CHARGE_1 / b[i].p + B.CHARGE_SLACK <= left]       # 主程式自己量得到充電秒數（charge_sec）
                if hasattr(B, "KNIGHT_PRE_SEC") else [])
        if (free or len(blues) > min(B.BOSS_KEEP_KNIGHT, n - getattr(B, "KNIGHT_SPARE", 1))
                or (need[0] > 0 and left <= 6.5 and clock.now - st["shot_at"] >= 0.6)):
            shoot((free or blues)[0], reds)
            need[0] -= 1
            st["shot_at"] = clock.now

    def trigger():
        """每 3 秒：點數最高的滿藍打點數最高的紅（跟 plan_boulders_all 同一套挑法），一半機會兩顆整顆互換位置；藍的重新充能。
        騎士前一回合只打多出來的（跟 WaveBossTracker.trigger_boulders 的 eff_keep 同一套算法）。
        o["leak"]：滿藍一次全放（怪進扭曲範圍就全放，2026-12-23 四場在騎士前 25 秒左右都放掉 3～5 顆），騎士前一回合開始時幾乎都沒充滿。"""
        st["trig_at"] = clock.now + (o.get("trig_gap") or 3.0)
        blues, reds = ready_blues(), [i for i, d in enumerate(b) if d is not None and d.k == "boulder" and d.col == "red" and not d.lock]
        if kn and kn - HOLD_SEC <= clock.now - t0 < kn:
            n = sum(d is not None and d.k == "boulder" and d.col == "blue" for d in b)
            if o.get("leak") or len(blues) <= min(B.BOSS_KEEP_KNIGHT, n - getattr(B, "KNIGHT_SPARE", 1)):
                return
        if not blues or not reds:
            return
        for i in sorted(blues, key=lambda x: -b[x].p)[:len(reds) if o.get("leak") else 1]:
            shoot(i, reds)

    def right(i):
        return b[i] is not None and b[i].k == want[i]

    def partner():
        """隊友（倒轉殺）：能打的 = 放對種類且 <7 點；「值得幫忙的小丑」= 已放對 ≥10 格時，
        那格要的種類場上有 7 點、而且小丑現在的點數場上沒有同點數的那種骰子。"""
        good = [i for i in range(15) if right(i)]
        todo = [i for i in good if b[i].p < 7]
        for k in ("boulder", "warp") if o["keep_source"] else ():       # 跟 daozhuan.held_sources 同一套條件
            ones = [i for i in good if b[i].k == k and b[i].p == 1]
            if len(ones) == 1 and any(want[i] == k and not right(i) for i in range(15)):
                todo.remove(ones[0])
        if len(good) >= 10:
            for j in range(15):
                d = b[j]
                if d is None or d.k != "joker" or d.p >= 7 or right(j):
                    continue
                w = want[j]
                pips = {x.p for x in b if x is not None and x.k == w}   # 假設：「場上」= 整個盤面（sim_layout 只看放對的格子）
                if 7 in pips and d.p not in pips:
                    todo.append(j)
        if not todo:
            return
        if rnd.random() < 0.7:
            score = {i: (2.0 if b[i].k == "warp" else 1.0) + b[i].p / 10 for i in todo}
            top = max(score.values())
            i = rnd.choice([x for x in todo if score[x] == top])
        else:
            i = rnd.choice(todo)
        b[i].p += 1
        st["help_at"] = clock.now + o["help_gap"] * rnd.uniform(0.5, 1.5)

    def view():
        """程式看到的盤面；每格 1% 這張圖讀成 unknown。"""
        out = {}
        for i, d in enumerate(b):
            if rnd.random() < 0.01:
                out[i] = ("unknown", 0, None)
            elif d is None:
                out[i] = ("empty", 0, None)
            elif d.k == "boulder":
                full_blue, p = d.col != "red" and clock.now >= d.charge, d.p
                if full_blue and p == 1 and o.get("misread") and rnd.random() < o["misread"]:
                    p = rnd.choices((7, 3, 5), (52, 8, 1))[0]      # 補模板前，充滿的 1 點有六成讀錯
                out[i] = ("boulder", p, "red" if d.col == "red" else ("charged" if full_blue else "blue"))
            elif d.k == "melody" and d.ready > clock.now:
                prog = 1.0 - (d.ready - clock.now) / MELODY_CD
                if o["see"]:
                    out[i] = ("melody", d.p, "cooling")
                else:
                    out[i] = ("unknown", 0, None) if 0.08 <= prog <= 0.82 else ("melody", d.p, None)
            else:
                out[i] = (d.k, d.p, None)
        return out

    class Clf:
        @staticmethod
        def read_board(_img):
            return view()

    fakes = dict(B_time=clock, B_SAVE_DECOMP=False, B_USE_SWORD_MASTER=False, B_summon_ready=summon_ready,
                 B_upgrade_ok=upgrade_ok, B_decompose_ready=decomp_ready, B_sword_pick=sword_pick,
                 c_tap=tap, c_drag_cell=drag, c_swipe=swipe, c_screencap=lambda: IMG, c_sleep=clock.sleep)
    res = dict(t14=CAP, t15=CAP, goal=CAP)
    kn, k0 = o.get("knight") or 0.0, 0.0               # 還沒發生的騎士換盤時間；k0 = t14／t15／goal 從第幾秒起算
    need = [0]                                         # 騎士前一回合還要幾發才清得掉小怪
    if kn and o.get("leak") and rnd.random() < o["leak"]:
        need[0] = rnd.choice((1, 2, 3))
    lion = o.get("lion") or 0.0
    right_sum, last_t, cap_t = 0.0, t0, 300.0
    full = bool(o.get("full"))
    maint = False                                      # 維持期：goal 之後不再下指令
    stop66 = full and o.get("stop66")
    t66, since66, h_last, hold_sum = None, None, 0.0, 0.0      # 達成的秒數、這一次從什麼時候開始是 6 紅全 7；達成後「6 紅全 7」累計幾秒
    pw_sum, pw_cap = 0.0, 720.0
    if full:
        res["t7"] = CAP
        if stop66:
            res.update(t66=CAP, hold66=0.0)
    cpu0, wall0 = time.process_time(), time.perf_counter()
    with patched(**fakes):
        lr, seen, stable, clf = B.LayoutRunner(), {}, {}, Clf()
        reached = False
        while clock.now - t0 < CAP:
            clock.now += 0.35
            settle()
            if ally is not None:
                ally(clock.now - t0, b)
            elif o["help_gap"] and clock.now - t0 >= 45.0 and clock.now >= st["help_at"]:
                partner()
            if clock.now >= st["trig_at"]:
                trigger()
            if kn and o.get("leak") and 0 < kn - (clock.now - t0) <= HOLD_SEC:
                before_knight(kn - (clock.now - t0))
            if lion and clock.now - t0 >= lion:
                lion = 0.0
                for i, d in enumerate(b):
                    if d is not None and rnd.random() < 1 / 3:
                        d.p -= 1
                        if d.p <= 0:
                            b[i] = None
            board, fresh = B.merge_board_reads(view(), seen, stable, clock.now)
            fired = set(trig)
            trig.clear()
            if not maint:
                lr.expire_banned(clock.now)
                lr.red_cap = (getattr(B, "MAX_REDS_KNIGHT", 0) or None) if kn and o.get("knight_kill") and not late else None
                lr.step(IMG, clf, board, fresh, seen, stable, fired, [], clock.now, False)
                for i in fired:
                    seen.pop(i, None)
                    stable.pop(i, None)
            settle()
            nright = sum(right(i) for i in range(15))
            t = clock.now - t0                                     # 這一輪（含動作）結束時的秒數
            if kn and t >= kn and o.get("knight_kill"):
                n = len(ready_blues()) if any(d is not None and d.k == "boulder" and d.col == "red" for d in b) else 0
                enough = o.get("knight_need") or 4
                res.update(kblue=n, shuf=int(n < enough - 1 or n == enough - 1 and rnd.random() < (2 / 3 if enough <= 4 else 1)))
                if not res["shuf"]:
                    kn = 0.0
                    if reached and not full:
                        break
            if kn and t >= kn:
                for d in b:
                    if d is not None:
                        x = new_die(d.p)
                        d.k, d.col, d.ready, d.charge = x.k, x.col, 0.0, x.charge
                kn, k0, reached, maint = 0.0, (0.0 if o.get("knight_kill") else t), False, False
                res.update(t14=CAP, t15=CAP, goal=CAP)
                nright = sum(right(i) for i in range(15))
            right_sum += nright * (min(t, cap_t) - min(last_t - t0, cap_t))
            if full:
                pw_now = sum(d.p for i, d in enumerate(b) if right(i)) / 105.0
                pw_sum += pw_now * (min(t, pw_cap) - min(last_t - t0, pw_cap))
            last_t = clock.now
            if trace:
                trace(t, b, cnt, clock.now >= st["decomp_at"])
            if nright >= 14 and res["t14"] >= CAP:
                res["t14"] = t - k0
            if nright == 15 and res["t15"] >= CAP:
                res["t15"] = t - k0
            if nright == 15:
                reds = sum(1 for d in b if d.k == "boulder" and d.col == "red")
                if 1 <= reds <= MAX_REDS and not reached:
                    res["goal"] = t - k0
                    reached = True
                    if not full and not kn:
                        break
                    maint = not full
                # 還有骰子被魔劍鎖定：到期會減半、變空格，等它過了、補好了才進維持期
                if full and reached and not maint and 1 <= reds <= MAX_REDS and not any(d.lock for d in b):
                    maint = True
                if stop66:
                    if maint and not kn and res["t7"] >= CAP and all(d.p == 7 for d in b):
                        res["t7"] = t
                elif maint and not kn and all(d.p == 7 for d in b) and 1 <= reds <= MAX_REDS:
                    res["t7"] = t
                    break
            if stop66:
                now66 = nright == 15 and all(d.p == 7 for d in b) and sum(1 for d in b if d.k == "boulder" and d.col == "red") == 6
                if t66 is not None:
                    hold_sum += (t - h_last) * now66
                    h_last = t
                elif not now66 or kn:
                    since66 = None
                elif since66 is None:
                    since66 = t
                elif t - since66 >= STAY66:
                    t66, h_last, hold_sum = since66, t, t - since66
                    res["t66"] = t66
                if t66 is not None and t - t66 >= stop66:
                    break
        if last_t - t0 < cap_t:                                    # 提早結束：最後的放對格數維持到 300 秒
            right_sum += sum(right(i) for i in range(15)) * (cap_t - (last_t - t0))
        if full:
            if last_t - t0 < pw_cap:
                pw_sum += sum(d.p for i, d in enumerate(b) if right(i)) / 105.0 * (pw_cap - (last_t - t0))
            res["power"] = pw_sum / pw_cap
        if stop66 and t66 is not None and h_last > t66:
            res["hold66"] = hold_sum / (h_last - t66)
    res.update(right5=right_sum / cap_t, cpu=time.process_time() - cpu0, wall=time.perf_counter() - wall0, helps=lr.helps, ok=int(reached),
               summon1=summon_min[0], summon2=summon_min[1], **cnt)
    return res


def _job(a):
    seed, o = a
    r = game(seed, o)
    r["seed"] = seed
    return r


def stats(xs):
    xs = sorted(xs)
    n = len(xs)
    se = statistics.stdev(xs) / n ** 0.5 if n > 1 else 0.0
    return statistics.mean(xs), statistics.median(xs), xs[min(n - 1, int(n * 0.9))], se


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--games", type=int, default=300)
    ap.add_argument("--seed0", type=int, default=0, help="第一局的亂數種子")
    ap.add_argument("--start", choices=("empty", "late"), default="empty")
    ap.add_argument("--wrong", type=int, default=0, help="late 開局放錯幾格")
    ap.add_argument("--help-gap", type=float, default=8.0, help="隊友平均每幾秒打一發 +1；0 = 沒有隊友")
    ap.add_argument("--code", default=None, help="bot.py／core.py 所在資料夾（預設 repo 根目錄）")
    ap.add_argument("--set", action="append", default=[], help="暫時改 bot 的大寫參數，例如 --set MELODY_RED_MARGIN=1")
    ap.add_argument("--see", type=int, choices=(0, 1), default=1, help="0 = 舊程式（冷卻中常讀成 unknown）；1 = 新程式（讀得到 cooling）")
    ap.add_argument("--keep-source", type=int, choices=(0, 1), default=1, help="1 = 隊友留最後一顆 1 點巨石、扭曲不打，給小丑複製（daozhuan.held_sources）；0 = 照打")
    ap.add_argument("--late-summons", type=int, default=0, help="late 開局時已召喚幾次（沒量過，預設 0）")
    ap.add_argument("--knight", type=float, default=0, help="開局後第幾秒騎士把整盤換成隨機種類（點數不變）；0 = 沒有。之後的時間從換盤起算")
    ap.add_argument("--knight-kill", type=int, choices=(0, 1), default=0,
                    help="1 = 騎士出生時滿藍夠多（4 顆以上）就不換盤，時間一律從開局算")
    ap.add_argument("--miss", type=float, default=0, help="每次拖曳遊戲沒收到的機率（實戰約 0.07）；0 = 都收得到")
    ap.add_argument("--misread", type=float, default=0, help="充滿的 1 點巨石讀錯點數的機率（2026-12-23 補模板前實測 0.61，補之後約 0.03）")
    ap.add_argument("--sp-real", type=int, choices=(0, 1), default=0, help="1 = SP 收入用 2026-12-23 連線實測的表")
    ap.add_argument("--summon-miss", type=float, default=0, help="按完召喚馬上拖，遊戲不理的機率（實測 0.32）")
    ap.add_argument("--knight-need", type=int, default=4, help="騎士出生時要幾顆滿藍才擋得住：階級 12 是 4、階級 9 是 5")
    ap.add_argument("--leak", type=float, default=0, help="騎士前一回合的小怪要巨石 1～3 發才清得掉的機率（連線實測約 0.9）")
    ap.add_argument("--lion", type=float, default=0, help="開局後第幾秒獅子王怒吼（實測約 385）；0 = 沒有")
    ap.add_argument("--charge", type=float, default=CHARGE_1, help="1 點藍巨石充滿要幾秒：階級 12 是 15、階級 9 是 21")
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("--json", default=None, help="每局原始數字存這個檔")
    a = ap.parse_args()
    o = dict(start=a.start, wrong=a.wrong, help_gap=a.help_gap, see=a.see, keep_source=a.keep_source,
             late_summons=a.late_summons, knight=a.knight, knight_kill=a.knight_kill, miss=a.miss, misread=a.misread,
             sp_real=a.sp_real, summon_miss=a.summon_miss, knight_need=a.knight_need, leak=a.leak, lion=a.lion)
    init_worker(a.set, a.charge)                  # 先在主行程驗一次：打錯名字直接報錯（放進 Pool 初始化會無限重生子行程）
    t_wall = time.time()
    with mp.Pool(max(1, a.jobs), initializer=init_worker, initargs=(a.set, a.charge)) as pool:
        rows = pool.map(_job, [(a.seed0 + s, o) for s in range(a.games)], chunksize=2)
    wall = time.time() - t_wall
    print(f"程式碼：{CODE_DIR}｜start={a.start} wrong={a.wrong} help-gap={a.help_gap} see={a.see} "
          f"keep-source={a.keep_source} knight={a.knight} miss={a.miss} misread={a.misread} sp-real={a.sp_real} "
          f"summon-miss={a.summon_miss} knight-need={a.knight_need} leak={a.leak} lion={a.lion} charge={a.charge} set={a.set or '無'}｜{a.games} 局，牆鐘 {wall:.0f} 秒")
    print(f"{'指標':<12}{'平均':>9}{'中位':>9}{'P90':>9}{'標準誤':>8}  備註")
    names = [("t14", "t14 秒"), ("t15", "t15 秒"), ("goal", "goal 秒"), ("right5", "前300秒放對格"),
             ("summon1", "第1分鐘召喚"), ("summon2", "第2分鐘召喚"), ("merge", "合成"), ("joker", "小丑複製"),
             ("sword", "魔劍"), ("decompose", "分解"), ("summon", "召喚(全局)"), ("upgrade", "升級"),
             ("mel_ok", "旋律交換成功"), ("mel_nr", "旋律沒反應"), ("drag_nr", "其他拖曳沒反應"),
             ("helps", "程式數到隊友"), *([("kblue", "騎士時滿藍"), ("shuf", "被換盤")] if a.knight and a.knight_kill else []), ("cpu", "CPU 秒/局"), ("wall", "單局牆鐘秒")]
    for key, zh in names:
        m, md, p90, se = stats([r[key] for r in rows])
        note = ""
        if key in ("t14", "t15", "goal"):
            note = f"超過{CAP:.0f}秒 {sum(r[key] >= CAP for r in rows)} 局"
        fmt = ".3f" if key in ("cpu", "wall", "shuf") else ".1f"
        print(f"{zh:<{12 - sum(ord(ch) > 255 for ch in zh)}}{m:>9{fmt}}{md:>9{fmt}}{p90:>9{fmt}}{se:>8.2f}  {note}")
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(dict(args=vars(a), games=rows), f, ensure_ascii=False)


if __name__ == "__main__":
    main()
