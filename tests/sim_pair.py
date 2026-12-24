"""雙邊合作模擬：巨扭（旋律）方跑真的 bot.LayoutRunner（規則見 sim_melody.game），倒轉殺方跑真的 daozhuan.Brain（規則見 sim_rewind.CoopSim），
兩邊共用時間、互相用對方真正的盤面：倒轉殺的飛彈落在巨扭的真骰子上 +1，倒轉殺讀到的隊友盤面就是巨扭現在的盤面。
隊友盤面在倒轉殺畫面上上下顛倒：畫面第 r 行第 c 列 = 巨扭自己的第 (2-r) 行第 c 列（daozhuan.partner_layout 同一個規則）。
一場跑到「15 格全放對、全 7 點」（t7）或 1800 秒；goal 之後巨扭方不再動（維持期），只剩巨石觸發和倒轉殺繼續打。
--after 秒數 > 0（預設 600）：t7 不看紅的顆數（之後由倒轉殺湊），改記 t66 = 第一次「全 7 而且剛好 6 紅」而且連續 5 秒，t66 之後再跑 --after 秒才結束；
hold66 = t66 之後「全 7 而且 6 紅」占的時間比例。--after 0 = 照舊，達成 t7（全 7、紅 1～6 顆）就結束。

跑法：OPENBLAS_NUM_THREADS=1 python -X utf8 tests/sim_pair.py --games 60 --jobs 6
      比較舊版：--code <放舊 bot.py／daozhuan.py 的資料夾>；--hold 0 = 倒轉殺不留 1 點來源（daozhuan.SOURCE_HOLD=0）；--see 0/1 同 sim_melody
      新選項：--recolor 0/1 暗殺打中巨石（含已 7 點的）紅藍重抽（預設 1，2026-12-23 連線實測）；--anim 0/1 每次觸發後 0.6 秒，那兩格讀不準
      （81% 認不出、9% 空格、10% 讀成 1 點藍巨石；預設 1），藍的充滿讀成 "charged"；--trig 秒 巨石觸發間隔（預設 1.1，全 7 時實測每秒 0.88 次）；
      --after 秒 見上
      f7／f66／after = 倒轉殺在 t7 之前、t7～t66 之間、t66 + 5 秒之後各打幾發；hit7 = 打中已經 7 點骰子的發數
      停手以後清空自己的盤面（倒轉殺 Brain.said == "stop" 就算停手；舊版程式沒有 said，這幾項就是 None，bad、left 照算）：
      clear = 最後一次停手到自己的盤面第一次全空的秒數（沒清空 = None）；n_stop = 停手那一刻自己有幾顆；left = 一局結束時自己還剩幾顆；
      bad = t66 + 5 秒之後暗殺打中巨石的發數（會重抽紅藍，要是 0）；sum_after = 停手之後又召喚幾次。中途離開停手（隊友又缺點）就重算
      看單局：--log 種子（印倒轉殺的決策、飛彈落地、最後的巨扭盤面）；--json out.json 存每局原始數字
"""
import argparse
import heapq
import json
import multiprocessing as mp
import random
import time

import sim_melody as M                 # 要先 import：它在 import bot 之前依 --code 決定程式碼資料夾
import sim_rewind as R
import daozhuan as D

B = M.B
HOLD0 = D.SOURCE_HOLD
FLIP = [5 * (2 - i // 5) + i % 5 for i in range(15)]      # 畫面格 ↔ 巨扭格（上下翻轉，自己的逆運算也是它）
SEC = M.CAP + 30.0                                         # 倒轉殺方多跑一點，不會比巨扭方先停
ANIM_SEC = 0.6                                             # 觸發之後，那兩格幾秒讀不準
ANIM_UNKNOWN, ANIM_EMPTY = 0.81, 0.09                      # 實測：認不出 81%、空格 9%、其餘 10% 讀成低點數（多半是 1 點藍巨石）


class PairSim(R.CoopSim):
    """隊友盤面一律讀真的巨扭盤面 self.b（每輪由 ally 更新參照）；不用固定就位時間表、不用隨機重置。"""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.heap = [e for e in self.heap if e[2] not in ("place", "reset")]
        heapq.heapify(self.heap)
        self.b = [None] * 15
        self.want = {i: w.split("_")[0] for i, w in B.WANT.items()}      # 巨扭格 → 該放的種類
        self.verbose = False
        self.recolor, self.anim_on = True, True
        self.shots = []                          # 巨石觸發紀錄 (秒, 藍的巨扭格, 紅的巨扭格)，play 填進同一個 list（sim_melody o["shots_log"]）
        self.shot_ts = []                        # 倒轉殺每一發暗殺出手的時間
        self.hit7 = 0                            # 打中已經 7 點的骰子幾發
        self.boulder_hits = []                   # 暗殺打中巨石（不管幾點）的時間
        self.brain = None
        self.stop_t = self.n_stop = self.clear_t = self.summon0 = None      # 停手：開始時間、當時自己幾顆、清空花幾秒、當時的召喚數
        self.arng = random.Random(kw.get("seed", a[0] if a else 1) * 7919 + 13)   # 重抽顏色、讀圖誤讀用自己的亂數，不動 self.rng 的順序

    def _push(self, t, kind, arg=None):
        if kind == "land":
            self.shot_ts.append(self.t)
        super()._push(t, kind, arg)

    def watch_stop(self):
        """倒轉殺每走完一輪看一次：Brain 停手了嗎、自己的盤面空了沒。離開停手就重算。"""
        if getattr(self.brain, "said", None) != "stop":
            self.stop_t = self.n_stop = self.clear_t = self.summon0 = None
            return
        if self.stop_t is None:
            self.stop_t, self.n_stop, self.summon0 = self.t, sum(d is not None for d in self.own.values()), self.n_summon
        if self.clear_t is None and all(d is None for d in self.own.values()):
            self.clear_t = self.t - self.stop_t

    def _cells(self):
        """(畫面格, 骰子或 None, 種類放對了嗎)。"""
        for i in range(15):
            j = FLIP[i]
            d = self.b[j]
            yield i, d, d is not None and d.k == self.want[j]

    def partner_true(self):
        out = {}
        for i, d, _ in self._cells():
            if d is None:
                out[i] = ("empty", 0, None)
            elif d.k != "boulder":
                out[i] = (d.k, d.p, None)
            else:                                                              # 巨石顏色 "red"／"blue"，藍的充滿了讀成 "charged"
                out[i] = (d.k, d.p, "charged" if d.col == "blue" and d.charge <= 1000.0 + self.t else d.col)
        if self.anim_on:
            for ts, bi, ri in reversed(self.shots):
                if ts < self.t - ANIM_SEC:
                    break
                if ts > self.t:
                    continue
                for j in (bi, ri):                                             # 動畫中的兩格：每次讀都重抽一次
                    u = self.arng.random()
                    out[FLIP[j]] = (("unknown", 0, None) if u < ANIM_UNKNOWN else ("empty", 0, None) if u < ANIM_UNKNOWN + ANIM_EMPTY
                                    else ("boulder", 1, "blue"))
        return out

    def need(self):
        return sum(7 - d.p for _, d, ok in self._cells() if ok)

    def need_b(self):
        lay = self.brain_layout
        if lay is None:
            return self.need()
        return sum(7 - d.p for i, d, _ in self._cells() if d is not None and lay[i] == d.k)

    def n_placed(self):
        return sum(ok for _, _, ok in self._cells())

    def _gap(self):
        return sum((7 - d.p) if ok else 6 for _, d, ok in self._cells()) / 15.0

    def _land(self, arg):
        """飛彈落地：那格有骰子而且 <7 點就 +1；放對種類才算有效，放錯／空格／已 7 點都算浪費。"""
        cell, wid = arg
        j = FLIP[cell]
        d = self.b[j]
        if d is not None and d.k == "boulder":
            self.boulder_hits.append(self.t)
        if d is not None and d.k == "boulder" and self.recolor:        # 打中巨石（不管幾點）紅藍重抽、重新充能
            d.col = self.arng.choice(("red", "blue"))
            d.charge = 1000.0 + self.t + M.CHARGE_1 / d.p
        if d is not None and d.p >= 7:
            self.hit7 += 1
        if d is None or d.p >= 7:
            self.waste += 1
            res = "浪費（空格）" if d is None else "浪費（已 7 點）"
        else:
            d.p += 1
            if d.k == self.want[j]:
                if wid is not None:
                    while len(self.v2_by) <= wid:
                        self.v2_by.append(0)
                    self.v2_by[wid] += 1
                self.delivered += 1
                if self.save_t is not None:
                    self.v_cur += 1
                res = "有效"
            else:
                self.waste += 1
                res = f"浪費（放錯：該放{self.want[j]}）"
        if self.verbose:
            self.events.append(f"[{self.t:6.1f}s] 飛彈落地 畫面({cell // 5 + 1},{cell % 5 + 1})→巨扭({j // 5 + 1},{j % 5 + 1}) "
                               f"{'空' if d is None else d.k}{'' if d is None else d.p}：{res}")


def make_ally(sim, steps):
    """巨扭方每輪呼叫 ally(t, b)：把倒轉殺方推進到 t（它每輪走完才 yield，可能超過 t 一點點）。"""
    def ally(t, b):
        sim.b = b
        while sim.t < t:
            try:
                next(steps)
            except StopIteration:
                break
            sim.watch_stop()
    return ally


def play(seed, o, log=None):
    """跑一局，回傳 (巨扭方結果 dict, sim, 最後的巨扭盤面)。"""
    D.SOURCE_HOLD = HOLD0 if o["hold"] else 0.0
    deck = D.load_deck("倒轉殺（有特性）")
    cfg = D.Cfg(**dict(deck.get("rewind") or {}, **R._parse_sets(o.get("sets_d"))))
    brain = D.Brain(cfg, 0.0, layout=D.partner_layout("巨扭（旋律）"))
    o = dict(o, shots_log=[])                          # 每局自己一份，不同局不能共用
    sim = PairSim(seed=seed, income_scale=o.get("income", 1.0), meta_scale=o.get("income", 1.0))
    sim.verbose = bool(log)
    sim.brain = brain
    sim.recolor, sim.anim_on, sim.shots = bool(o["recolor"]), bool(o["anim"]), o["shots_log"]
    steps = R.coop_steps(brain, sim, SEC, True, log, o["info"])
    last = {}
    res = M.game(seed, o, trace=lambda t, b, cnt, dec: last.update(b=b), ally=make_ally(sim, steps))
    return res, sim, last["b"], brain


def _job(a):
    seed, o = a
    res, sim, b, _ = play(seed, o)
    want = {i: w.split("_")[0] for i, w in B.WANT.items()}
    st = sim.stats(horizon=SEC)
    t7, t66 = res["t7"], res.get("t66", M.CAP)
    ts = sim.shot_ts
    extra = dict(t66=t66, hold66=100.0 * res.get("hold66", 0.0), hit7=sim.hit7, f7=sum(x < t7 for x in ts),
                 f66=sum(t7 <= x < t66 for x in ts), after=sum(x >= t66 + 5.0 for x in ts) if t66 < M.CAP else 0,
                 clear=sim.clear_t, n_stop=sim.n_stop, left=sum(d is not None for d in sim.own.values()),
                 bad=sum(x > t66 + 5.0 for x in sim.boulder_hits) if t66 < M.CAP else 0,
                 sum_after=None if sim.summon0 is None else sim.n_summon - sim.summon0)
    return dict(**extra, seed=seed, t15=res["t15"], goal=res["goal"], t7=res["t7"], power=res["power"], eff=sim.delivered, waste=sim.waste,
                fired=sim.fired, saves=sim.saves, restores=sim.restores, t_sim=sim.t,
                right_end=sum(d is not None and d.k == want[i] for i, d in enumerate(b)), pips_end=sum(d.p for d in b if d is not None),
                cpu=res["cpu"], wall=res["wall"], need_end=st["need_end"])


def show_one(seed, o):
    """單局文字紀錄 + 結尾檢查。"""
    out = []
    res, sim, b, brain = play(seed, o, log=out.append)
    print("\n".join(out))
    want = {i: w.split("_")[0] for i, w in B.WANT.items()}
    s66 = f" t66={res['t66']:.1f} hold66={res['hold66']:.1%}" if "t66" in res else ""
    print(f"\n===== 種子 {seed}：t15={res['t15']:.1f} goal={res['goal']:.1f} t7={res['t7']:.1f}{s66} power={res['power']:.3f}｜"
          f"倒轉殺：有效 {sim.delivered}、浪費 {sim.waste}、存檔 {sim.saves}、召回 {sim.restores}（sim.t={sim.t:.1f}）=====")
    print("最後的巨扭盤面（行 1～3；種類＋點數，* = 放對）：")
    for r in range(3):
        print("  " + " ".join(f"{b[5 * r + c].k[:3]}{b[5 * r + c].p}{'*' if b[5 * r + c].k == want[5 * r + c] else ' '}" if b[5 * r + c] else "---- " for c in range(5)))
    print("倒轉殺畫面上看到的隊友盤面（上下已翻）：")
    pt = sim.partner_true()
    for r in range(3):
        print("  " + " ".join(f"{pt[5 * r + c][0][:3]}{pt[5 * r + c][1]} " for c in range(5)))


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--games", type=int, default=60)
    ap.add_argument("--seed0", type=int, default=0, help="第一局的亂數種子")
    ap.add_argument("--jobs", type=int, default=6)
    ap.add_argument("--code", default=None, help="bot.py／daozhuan.py 所在資料夾（預設 repo 根目錄；沒有的模組從 repo 補）")
    ap.add_argument("--see", type=int, choices=(0, 1), default=1, help="0 = 舊程式（旋律冷卻中常讀成 unknown）；1 = 新程式")
    ap.add_argument("--hold", type=int, choices=(0, 1), default=1, help="0 = 倒轉殺不留 1 點來源（daozhuan.SOURCE_HOLD=0）；1 = 預設")
    ap.add_argument("--set", action="append", default=[], help="暫時改 bot 的大寫參數，例如 --set MAX_REDS=5（同 sim_melody）")
    ap.add_argument("--knight", type=float, default=0, help="同 sim_melody：第幾秒騎士換盤，之後的 t15／goal 從換盤起算（t7、power 仍從開局算）")
    ap.add_argument("--income", type=float, default=1.0, help="倒轉殺方 SP 收入倍率（基本收入和轉移給的 SP 一起乘）")
    ap.add_argument("--set-d", action="append", default=[], metavar="KEY=VALUE", help="覆蓋倒轉殺的 Cfg 參數（可重複），例如 --set-d WAVE=false")
    ap.add_argument("--no-info", action="store_true", help="不傳 sp／cost／levels 給 Brain（實機就是這樣）")
    ap.add_argument("--recolor", type=int, choices=(0, 1), default=1, help="1 = 暗殺打中巨石（含已 7 點的）紅藍重抽、重新充能（連線實測）；0 = 不重抽")
    ap.add_argument("--anim", type=int, choices=(0, 1), default=1, help="1 = 觸發後 0.6 秒那兩格讀不準（81%% 認不出、9%% 空格、10%% 讀成 1 點藍巨石）；0 = 讀得準")
    ap.add_argument("--trig", type=float, default=1.1, help="巨石觸發間隔秒數（全 7 點時實測約每秒 0.88 次）")
    ap.add_argument("--after", type=float, default=600.0, help="達成 6 紅全 7（t66）之後再跑幾秒；0 = 照舊，達成 t7（全 7、紅 1～6 顆）就結束")
    ap.add_argument("--log", type=int, default=None, metavar="SEED", help="只跑這個種子一局，印文字紀錄")
    ap.add_argument("--json", default=None, help="每局原始數字存這個檔")
    a = ap.parse_args()
    o = dict(start="empty", wrong=0, help_gap=0, see=a.see, keep_source=1, late_summons=0, full=True, hold=a.hold, info=not a.no_info, knight=a.knight,
             recolor=a.recolor, anim=a.anim, trig_gap=a.trig, stop66=a.after, income=a.income, sets_d=a.set_d)
    M.init_worker(a.set)
    if a.log is not None:
        show_one(a.log, o)
        return
    t_wall = time.time()
    with mp.Pool(max(1, a.jobs), initializer=M.init_worker, initargs=(a.set,)) as pool:
        rows = pool.map(_job, [(a.seed0 + s, o) for s in range(a.games)], chunksize=1)
    wall = time.time() - t_wall
    print(f"程式碼：{M.CODE_DIR}｜see={a.see} hold={a.hold} recolor={a.recolor} anim={a.anim} trig={a.trig} after={a.after:g}（SOURCE_HOLD={D.SOURCE_HOLD if a.hold else 0}）info={int(o['info'])} {' '.join(a.set)}｜{a.games} 局，牆鐘 {wall:.0f} 秒")
    print(f"{'指標':<12}{'平均':>9}{'中位':>9}{'P90':>9}{'標準誤':>8}  備註")
    names = [("t15", "t15 秒"), ("goal", "goal 秒"), ("t7", "t7 秒"), *((("t66", "t66 秒"), ("hold66", "hold66 %")) if a.after else ()), ("power", "power(0~720s)"), ("eff", "倒轉殺有效發"), ("waste", "倒轉殺浪費發"),
             ("fired", "倒轉殺總發數"), *((("f7", "t7 前打幾發"), ("f66", "t7~t66 發數"), ("after", "t66+5 後發數")) if a.after else ()), ("hit7", "打中 7 點發"),
             *((("clear", "清空秒數"), ("n_stop", "停手時自己幾顆"), ("left", "收尾自己幾顆"), ("bad", "t66+5後打中巨石"), ("sum_after", "停手後召喚")) if a.after else ()), ("saves", "存檔"), ("restores", "召回"), ("right_end", "收尾放對格"), ("cpu", "CPU 秒/局"), ("wall", "單局牆鐘秒")]
    for key, zh in names:
        vals = [r[key] for r in rows if r[key] is not None]           # 清版那幾項：沒有值的局不算（舊版程式沒有停手）
        if not vals:
            print(f"{zh:<{12 - sum(ord(ch) > 255 for ch in zh)}}{'-':>9}")
            continue
        m, md, p90, se = M.stats(vals)
        note = f"超過{M.CAP:.0f}秒 {sum(r[key] >= M.CAP for r in rows)} 局" if key in ("t15", "goal", "t7", "t66") else ""
        fmt = ".3f" if key in ("cpu", "wall", "power") else ".1f"
        print(f"{zh:<{12 - sum(ord(ch) > 255 for ch in zh)}}{m:>9{fmt}}{md:>9{fmt}}{p90:>9{fmt}}{se:>8.2f}  {note}")
    if a.after:
        print(f"沒達成 t66（6 紅全 7）的局數：{sum(r['t66'] >= M.CAP for r in rows)}／{len(rows)}")
        stopped = [r for r in rows if r["n_stop"] is not None]
        print(f"停手過（收尾時還在停手）的局數：{len(stopped)}／{len(rows)}，其中沒清空的：{sum(r['clear'] is None for r in stopped)}／{len(stopped)}")
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(dict(args=vars(a), games=rows), f, ensure_ascii=False)


if __name__ == "__main__":
    main()
