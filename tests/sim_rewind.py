"""倒轉殺迷你遊戲模擬器（tests/test_daozhuan.py 用）：15 格、隨機召喚、回音冷卻、時光存檔／召回還原、
對方盤面 +1（有特性同格／無特性隨機）。SP 不限。只模擬規則，不碰畫面。"""
import random

KINDS = ("assassin", "echo", "joker", "timewinder", "metastasis")
LAYOUT = "W R B W R B B R R B W B R R R".split()     # 巨扭版面（W 扭曲、R/B 巨石）


class Sim:
    def __init__(self, seed=1, trait=True, up=2, echo_cd=6.0, partner_pips=(3, 5), charges0=0, fly=(1.25, 1.65), recall=True, summon_gap=0.0):
        self.rng = random.Random(seed)
        self.trait = trait
        self.summon_gap = summon_gap  # 兩次召喚最短間隔（秒）；0 = SP 不限
        self.next_summon = 0.0
        self.recall = recall          # False = 沒有召回次數（比較基準：時光只是一般骰子）
        self.up = up                  # 時光升了幾級：倒數 = 點數 + 0.5 × 升級次數（2026-12-22 實測；以前寫成「每點固定秒數」，4 點會多等好幾秒）
        self.echo_cd = echo_cd
        self.fly = fly
        self.t = 0.0
        self.own = {i: None for i in range(15)}        # 格 → [種類, 點數, 回音可用時間]
        self.partner = {i: ["warp" if LAYOUT[i] == "W" else "boulder", self.rng.randint(*partner_pips)] for i in range(15)}
        self.charges = float(charges0)
        self.cd_left = 100.0
        self.tick_acc = 0.0
        self.mode = "normal"          # normal / countdown / anim / chain
        self.mode_until = 0.0
        self.snapshot = None
        self.inflight = []            # (落地時間, 目的格)
        # 統計
        self.fired = 0
        self.eff = 0
        self.waste = 0
        self.saves = 0
        self.recalls = 0
        self.false_saves = 0
        self.tw_merge_in_burst = 0
        self.summon_in_burst = 0
        self.acts_in_silence = 0
        self.bad_moves = 0
        self.last_save_t = None
        self.recall_gap = []
        self.decomp_ok = 0.0
        self.decomps = 0
        self.decomp_in_burst = 0

    # ---- 輸出給 Brain 的畫面 ----
    def board(self):
        out = {}
        for i in range(15):
            d = self.own[i]
            out[i] = ("empty", 0, None) if d is None else (d[0], d[1], None)
        return out

    def ready(self):
        return {i for i, d in self.own.items() if d and d[0] == "echo" and d[2] <= self.t}

    def partner_board(self):
        return {i: (n, p, None) for i, (n, p) in self.partner.items()}

    def anim(self):
        return self.mode in ("anim", "chain")      # 實機：金色時鐘到鎖鏈斷開整段都有金色（2026-12-22 練習實測）

    def can_summon(self):
        return self.t >= self.next_summon

    def done(self):
        return all(p[1] >= 7 for p in self.partner.values())

    # ---- 時間推進 ----
    def advance(self, dt):
        self.t += dt
        tw = sum(d[1] for d in self.own.values() if d and d[0] == "timewinder")
        if self.recall and self.charges < 2:
            self.cd_left -= dt
            self.tick_acc += dt
            while self.tick_acc >= 10.0:
                self.tick_acc -= 10.0
                self.cd_left -= 1.6 * tw
            while self.cd_left <= 0 and self.charges < 2:
                self.charges += 1
                self.cd_left += 100.0 if self.charges < 2 else 0
        if self.charges >= 2:
            self.cd_left = 100.0
            self.tick_acc = 0.0
        for land in [x for x in self.inflight if x[0] <= self.t]:
            self.inflight.remove(land)
            self._land(land[1])
        if self.mode == "countdown" and self.t >= self.mode_until:
            self.mode, self.mode_until = "anim", self.t + 1.0
        elif self.mode == "anim" and self.t >= self.mode_until:
            self.mode, self.mode_until = "chain", self.t + 2.0
            self.own = {i: (None if d is None else list(d)) for i, d in self.snapshot.items()}
            self.recalls += 1
            if self.last_save_t is not None:
                self.recall_gap.append(self.t - self.last_save_t)
        elif self.mode == "chain" and self.t >= self.mode_until:
            self.mode = "normal"

    def _land(self, dst):
        if self.trait:
            cell = dst
        else:
            occ = [i for i, p in self.partner.items() if p]
            cell = self.rng.choice(occ)
        p = self.partner[cell]
        if p[1] < 7:
            p[1] += 1
            self.eff += 1
        else:
            self.waste += 1

    def _rand_die(self, pip):
        k = self.rng.choice(KINDS)
        return [k, pip, self.t + self.echo_cd if k == "echo" else 0.0]

    # ---- 動作 ----
    def act(self, a, state_hint=None):
        silent = self.mode in ("anim", "chain")
        if a[0] == "summon":
            if silent:
                self.acts_in_silence += 1
                return
            if self.mode == "countdown":
                self.summon_in_burst += 1
            for _ in range(2):
                emp = [i for i, d in self.own.items() if d is None]
                if emp and self.t >= self.next_summon:
                    self.next_summon = self.t + self.summon_gap
                    j = self.rng.choice(emp)
                    k = self.rng.choice(KINDS)
                    self.own[j] = [k, 1, self.t + self.echo_cd if k == "echo" else 0.0]
        elif a[0] == "decompose":
            if silent:
                self.acts_in_silence += 1
                return
            if self.mode == "countdown":
                self.decomp_in_burst += 1
            if self.t >= self.decomp_ok and self.own[a[1]] is not None:
                self.own[a[1]] = None
                self.decomp_ok = self.t + 60.0
                self.decomps += 1
            else:
                self.bad_moves += 1
        elif a[0] == "drag":
            if silent:
                self.acts_in_silence += 1
                return
            self._drag(a[1], a[2])

    def _drag(self, a, b):
        da, db = self.own[a], self.own[b]
        if da is None or db is None or a == b:
            self.bad_moves += 1
            return
        if da[0] == "joker" and db[0] != "joker":
            if da[1] == db[1]:                 # 只能複製同點數
                self.own[a] = [db[0], db[1], self.t + self.echo_cd if db[0] == "echo" else 0.0]
            else:
                self.bad_moves += 1
            return
        echo_ok = lambda d: d[0] != "echo" or d[2] <= self.t
        if da[1] != db[1] or da[1] >= 7 or not (echo_ok(da) and echo_ok(db)):
            self.bad_moves += 1
            return
        if not (da[0] == db[0] or "echo" in (da[0], db[0])):
            self.bad_moves += 1
            return
        if "timewinder" in (da[0], db[0]) and {da[0], db[0]} <= {"timewinder", "echo"}:     # 可用的回音＋時光也會存檔
            if self.mode == "countdown":
                self.tw_merge_in_burst += 1
            elif self.recall and self.charges >= 1:
                self.charges -= 1
                if self.charges + 1 >= 2:
                    self.cd_left, self.tick_acc = 100.0, 0.0
                self.own[a] = None
                self.own[b] = self._rand_die(da[1] + 1)
                self.snapshot = {i: (None if d is None else list(d)) for i, d in self.own.items()}
                self.mode, self.mode_until = "countdown", self.t + da[1] + 0.5 * self.up
                self.saves += 1
                self.last_save_t = self.t
                return
            else:
                self.false_saves += 1
        shots = 0
        if da[0] == db[0] == "assassin":
            shots = 1
        elif {da[0], db[0]} == {"echo", "assassin"}:
            shots = 2
        self.own[a] = None
        self.own[b] = self._rand_die(da[1] + 1)
        for _ in range(shots):
            self.inflight.append((self.t + self.rng.uniform(*self.fly), b))
            self.fired += 1


def run(brain_factory, sim, seconds=600.0, dt=0.15, noise=0.0, log=None):
    """跑虛擬時間 seconds 秒。回傳 (brain, sim)。"""
    import bot as B
    brain = brain_factory(sim)
    seen, stable = {}, {}
    rng = random.Random(99)
    n_ticks = int(seconds / dt)
    for _ in range(n_ticks):
        sim.advance(dt)
        raw = sim.board()
        if noise:
            for i in range(15):
                if rng.random() < noise:
                    raw[i] = ("unknown", 0, None)
        board, fresh = B.merge_board_reads(raw, seen, stable, sim.t)
        full = all(d[0] != "empty" for d in board.values())
        acts = brain.step(sim.t, board, fresh, stable, sim.ready(), sim.partner_board(), can_summon=sim.can_summon(),
                          anim=sim.anim(), up_ok=None, can_decompose=sim.t >= sim.decomp_ok,
                          charge=(int(sim.charges), 1.0 if sim.charges >= 2 else 1.0 - min(1.0, max(0.0, sim.cd_left / 100.0))))
        # 同一輪「先召喚、再合時光」是允許的（召喚在存檔之前）；存檔之後才召喚才算違規
        sv = next((k for k, a in enumerate(acts) if a[0] == "drag" and a[3] == "存檔"), None)
        if brain.clock.state == "burst" and any(a[0] == "summon" for a in (acts if sv is None else acts[sv:])):
            sim.summon_in_burst += 1
        for a in acts:
            sim.act(a)
        if log:
            for m in brain.pop_logs():
                log(f"[{sim.t:6.1f}s] {m}")
        del full
    return brain, sim


# ====================================================================================================================
# CoopSim：照 2026-12-22 合作實戰校正的模擬器（SP 有限、轉移給 SP、隊友盤面逐格就位、讀圖／動作要花時間）。
# 上面的 Sim／run 是舊版（SP 不限），test_daozhuan.py 還在用，不要動。
# 跑法：OPENBLAS_NUM_THREADS=1 python -X utf8 tests/sim_rewind.py --code <含 daozhuan.py 的資料夾> --seeds 20 --minutes 12
# ====================================================================================================================
import heapq

BASE_INCOME = [(0, 9), (60, 10), (120, 22), (180, 33), (300, 48), (420, 70), (600, 80), (1200, 80)]   # (秒, 每秒基本 SP)
PLACE_Q = [20, 30, 45, 55, 70, 95, 120, 150, 190, 240, 300, 370, 450, 560, 700]                        # 15 格的就位時間分位數
TARGET = "W B B R R B B R R B W R B W R".split()      # 隊友目標版面（畫面上看到的方向）；W 扭曲、其餘巨石
WRONG = ("joker", "sword", "melody")                  # 放錯的骰子
UP_COST = (100, 200, 400, 700)                        # 局內升級費用（升 4 次到 MAX）
BORN = 0.45                                           # 新骰子幾秒後才讀得到


def _income(t):
    """每秒基本 SP（對時間線性內插）。"""
    for (t0, v0), (t1, v1) in zip(BASE_INCOME, BASE_INCOME[1:]):
        if t <= t1:
            return v0 + (v1 - v0) * (t - t0) / (t1 - t0)
    return BASE_INCOME[-1][1]


class CoopSim:
    """合作模式倒轉殺模擬器。時間單位秒、t=0 開局。介面：advance(dt)、動作方法、view_*（給 run_coop 讀圖用）、stats()。
    校正用旋鈕（只動這三組，不動骰子規則）：income_scale（基本收入倍率）、meta_scale（轉移給的 SP 倍率）、place_scale（就位時間倍率）。"""

    def __init__(self, seed=1, trait=True, echo_time_saves=True, cd_per_pip=1.6, income_scale=1.0, meta_scale=1.0,
                 place_scale=1.0, reset_until=360.0, reset_every=60.0, joker_copy_wait=0.0):
        self.rng = random.Random(seed)
        self.trait = trait
        self.echo_time_saves = echo_time_saves
        self.joker_copy_wait = joker_copy_wait        # 小丑複製後要等幾秒才能合（待實測）
        self.cd_per_pip = cd_per_pip
        self.income_scale, self.meta_scale = income_scale, meta_scale
        self.t = 0.0
        self.sp = 100.0
        self.n_summon = 0
        self.levels = {k: 1 for k in KINDS}        # 1..5（5 = MAX）
        self.own = {i: None for i in range(15)}    # 格 → [種類, 點數, 出現時間, 回音可用時間]；None = 空
        self.heap, self._seq = [], 0
        self.mode = "normal"                        # normal / countdown / silence
        self.snapshot = None
        self.save_t = None
        self.v_cur = 0
        self.charges, self.cd_left, self.tick_acc = 2.0, 100.0, 0.0
        self.decomp_ok = 0.0
        self.events = []                            # 給 --log 用的重點事件文字
        # 隊友盤面（索引 = 畫面上看到的格）
        self.p_kind = ["warp" if TARGET[i] == "W" else "boulder" for i in range(15)]
        self.placed = [False] * 15
        self.p_pip = [0] * 15
        self.p_wrong = [None] * 15                  # 沒就位時：None = 空，否則放錯的骰子名
        qs = [q * self.rng.uniform(0.8, 1.2) * place_scale for q in PLACE_Q]
        order = list(range(15))
        self.rng.shuffle(order)
        for q, i in zip(qs, order):
            self._push(q, "place", i)
        for i in range(15):
            if self.rng.random() < 0.5:
                self.p_wrong[i] = self.rng.choice(WRONG)
                self.p_pip[i] = self.rng.randint(1, 3)
        tr = 0.0
        while True:
            tr += self.rng.expovariate(1.0 / reset_every)
            if tr > reset_until:
                break
            self._push(tr, "reset", None)
        # 統計
        self.delivered = 0
        self.fired = self.waste = 0
        self.saves = self.restores = 0
        self.v_list = []
        self.v2_list = []         # 每次存檔：倒數中發射、最後有效的發數（不管落在召回前或後）
        self.v2_by = []
        self.bad_moves = 0
        self.acts_in_silence = 0
        self.summon_in_burst = 0
        self.tw_merge_in_burst = 0
        self.full_sec = 0.0
        self.t_done = None
        self.t_done_b = None
        self.brain_layout = None   # run_coop 設成 Brain 用的 layout
        self.gap_acc = 0.0
        self.need_acc = 0.0
        self.sp_earned = 0.0
        self.rec = {}
        self._marks = sorted(set(range(60, 721, 60)) | {348, 636})
        self._mi = 0
        self._sp_mark = 0.0
        self._t_mark = 0.0

    # ---- 事件佇列 ----
    def _push(self, t, kind, arg=None):
        self._seq += 1
        heapq.heappush(self.heap, (t, self._seq, kind, arg))

    def echo_cd(self):
        return 34.0 - 3.0 * (self.levels["echo"] - 1)

    @property
    def silent(self):
        return self.mode == "silence"

    # ---- 隊友盤面 ----
    def need(self):
        return sum(7 - self.p_pip[i] for i in range(15) if self.placed[i])

    def need_b(self):
        """Brain 眼中的 need：只算它的 layout 認為「放對種類」的格（舊程式的 layout 上下沒翻，有 2 格永遠被它當成不用打）。"""
        lay = self.brain_layout
        if lay is None:
            return self.need()
        return sum(7 - self.p_pip[i] for i in range(15) if self.placed[i] and lay[i] == self.p_kind[i])

    def n_placed(self):
        return sum(self.placed)

    def _gap(self):
        return sum((7 - self.p_pip[i]) if self.placed[i] else 6 for i in range(15)) / 15.0

    def partner_true(self):
        out = {}
        for i in range(15):
            if self.placed[i]:
                out[i] = (self.p_kind[i], self.p_pip[i], None)
            elif self.p_wrong[i]:
                out[i] = (self.p_wrong[i], self.p_pip[i], None)
            else:
                out[i] = ("empty", 0, None)
        return out

    def _place(self, i):
        self.placed[i] = True
        self.p_wrong[i] = None
        self.p_pip[i] = self.rng.choice((1, 1, 1, 1, 1, 1, 1, 2, 2, 2))          # 70% 是 1 點、30% 是 2 點

    def _reset(self):
        cand = [i for i in range(15) if self.placed[i] and self.p_pip[i] <= 3]
        if not cand:
            return
        i = self.rng.choice(cand)
        self.placed[i] = False
        self.p_wrong[i] = self.rng.choice(WRONG)
        self.p_pip[i] = self.rng.randint(1, 2)
        self._push(self.t + self.rng.uniform(15, 40), "place", i)

    def _land(self, arg):
        cell, wid = arg
        ok = self.placed[cell] and self.p_pip[cell] < 7
        if ok and wid is not None:
            while len(self.v2_by) <= wid:
                self.v2_by.append(0)
            self.v2_by[wid] += 1
        if ok:
            self.p_pip[cell] += 1
            self.delivered += 1
            if self.save_t is not None:
                self.v_cur += 1
        else:
            self.waste += 1
            if not self.placed[cell] and self.p_wrong[cell] and self.p_pip[cell] < 7:
                self.p_pip[cell] += 1            # 放錯的骰子點數照加（但是浪費）

    # ---- 時間推進 ----
    def advance(self, dt):
        end = self.t + dt
        while self.t < end - 1e-9:
            step = min(0.05, end - self.t)
            self._tick(step)
        # 最後把 t 剛好落在 end 的事件處理完

    def _tick(self, dt):
        self.t += dt
        t = self.t
        inc = _income(t) * self.income_scale * dt
        self.sp += inc
        self.sp_earned += inc
        if t <= 720.0:
            self.gap_acc += self._gap() * dt
            self.need_acc += self.need() * dt
        if self.t_done is None and self.n_placed() >= 12 and self.need() <= 3:
            self.t_done = t
        if self.t_done_b is None and self.n_placed() >= 12 and self.need_b() <= 3:
            self.t_done_b = t
        # 召回次數
        if self.charges >= 2:
            self.full_sec += dt
            self.cd_left, self.tick_acc = 100.0, 0.0
        else:
            self.cd_left -= dt
            self.tick_acc += dt
            while self.tick_acc >= 10.0:
                self.tick_acc -= 10.0
                tw = sum(d[1] for d in self.own.values() if d and d[0] == "timewinder")
                self.cd_left -= self.cd_per_pip * tw
            while self.cd_left <= 0 and self.charges < 2:
                self.charges += 1
                self.cd_left += 100.0 if self.charges < 2 else 0.0
            if self.charges >= 2:
                self.cd_left = 100.0
        while self.heap and self.heap[0][0] <= t + 1e-9:
            _, _, kind, arg = heapq.heappop(self.heap)
            if kind == "place":
                self._place(arg)
            elif kind == "reset":
                self._reset()
            elif kind == "land":
                self._land(arg)
            elif kind == "sp":
                self.sp += arg
                self.sp_earned += arg
            elif kind == "restore":
                self._restore(arg)
            elif kind == "silence_end":
                self.mode = "normal"
        while self._mi < len(self._marks) and t >= self._marks[self._mi]:
            m = self._marks[self._mi]
            self._mi += 1
            self.rec[m] = dict(delivered=self.delivered, need=self.need(), need_b=self.need_b(), summons=self.n_summon, placed=self.n_placed(),
                               sp_per_wave=(self.sp_earned - self._sp_mark) / max(1.0, m - self._t_mark) * 19.5)
            self._sp_mark, self._t_mark = self.sp_earned, m

    # ---- 讀圖（給 run_coop）----
    def view_own(self):
        """自己盤面（沒雜訊）：沉默中全部 unknown；還沒出現的新骰子 unknown。"""
        out = {}
        for i in range(15):
            d = self.own[i]
            if self.silent:
                out[i] = ("unknown", 0, None)
            elif d is None:
                out[i] = ("empty", 0, None)
            elif d[2] > self.t:
                out[i] = ("unknown", 0, None)
            else:
                out[i] = (d[0], d[1], None)
        return out

    def ready_now(self):
        return {i for i, d in self.own.items() if d and d[0] == "echo" and d[2] <= self.t and d[3] <= self.t}

    def anim(self):
        return self.silent

    def cost(self):
        return 10 * (self.n_summon + 1)

    def can_summon(self):
        return self.sp >= self.cost() and any(d is None for d in self.own.values())

    def up_ok(self):
        return {k: self.levels[k] < 5 and self.sp >= UP_COST[self.levels[k] - 1] for k in KINDS}

    def charge(self):
        return (int(self.charges), 1.0 if self.charges >= 2 else 1.0 - min(1.0, max(0.0, self.cd_left / 100.0)))

    def can_decompose(self):
        return self.t >= self.decomp_ok

    # ---- 動作 ----
    def _new_die(self, pip):
        k = self.rng.choice(KINDS)
        return [k, pip, self.t + BORN, self.t + self.echo_cd() if k == "echo" else 0.0]

    def tap_summon(self):
        """點一下召喚鈕：SP 夠且有空格才出現。"""
        if self.silent:
            self.acts_in_silence += 1
            return False
        emp = [i for i, d in self.own.items() if d is None]
        if not emp or self.sp < self.cost():
            return False
        self.sp -= self.cost()
        self.n_summon += 1
        if self.mode == "countdown":
            self.summon_in_burst += 1
        j = self.rng.choice(emp)
        k = self.rng.choice(KINDS)
        self.own[j] = [k, 1, self.t + BORN, self.t + self.echo_cd() if k == "echo" else 0.0]
        return True

    def upgrade(self, kind):
        if self.silent:
            self.acts_in_silence += 1
            return False
        lv = self.levels.get(kind)
        if lv is None or lv >= 5 or self.sp < UP_COST[lv - 1]:
            return False
        self.sp -= UP_COST[lv - 1]
        self.levels[kind] += 1
        return True

    def decompose(self, i):
        if self.silent:
            self.acts_in_silence += 1
            return False
        if self.t >= self.decomp_ok and self.own[i] is not None and self.own[i][2] <= self.t:
            n = self.own[i][1]
            self.own[i] = None
            self.decomp_ok = self.t + 60.0
            others = [j for j, d in self.own.items() if d is not None and d[1] < 7]          # 分解 N 點，別的骰子有 N 顆各 +1 點（2026-12-23 連線實測）
            for j in self.rng.sample(others, min(n, len(others))):
                self.own[j][1] += 1
            return True
        self.bad_moves += 1
        return False

    def _echo_ok(self, d):
        return d[0] != "echo" or d[3] <= self.t

    def drag(self, a, b):
        """把 a 拖到 b。回傳是否生效。"""
        if self.silent:
            self.acts_in_silence += 1
            return False
        da, db = self.own[a], self.own[b]
        if da is None or db is None or a == b or da[2] > self.t or db[2] > self.t:
            self.bad_moves += 1
            return False
        if da[0] == "joker" and db[0] != "joker":                       # 小丑複製：變成目標那種骰子（點數不變）
            if da[1] != db[1]:
                self.bad_moves += 1
                return False
            cool = self.t + self.echo_cd() if db[0] == "echo" else 0.0      # 複製的回音一律從頭冷卻（2026-12-22 實測）
            self.own[a] = [db[0], db[1], self.t + self.joker_copy_wait, cool]
            return True
        if da[1] != db[1] or da[1] >= 7 or not (self._echo_ok(da) and self._echo_ok(db)):
            self.bad_moves += 1
            return False
        kinds = {da[0], db[0]}
        if not (da[0] == db[0] or "echo" in kinds):
            self.bad_moves += 1
            return False
        pip = da[1]
        # 時光存檔
        is_tw = da[0] == db[0] == "timewinder" or (self.echo_time_saves and kinds == {"echo", "timewinder"})
        save = False
        if is_tw:
            if self.mode == "countdown":
                self.tw_merge_in_burst += 1
            elif int(self.charges) >= 1:
                save = True
        self.own[a] = None
        self.own[b] = self._new_die(pip + 1)
        shots = 1 if da[0] == db[0] == "assassin" else (2 if kinds == {"echo", "assassin"} else 0)
        for _ in range(shots):
            cell = b if self.trait else self.rng.randrange(15)
            self._push(self.t + self.rng.uniform(1.25, 1.65), "land", (cell, len(self.v2_list) if self.mode == "countdown" else None))
            self.fired += 1
        trig = 1 if da[0] == db[0] == "metastasis" else (2 if kinds == {"echo", "metastasis"} else 0)
        for _ in range(trig):
            w = 1.0 + self.t / 19.5
            self._push(self.t + self.rng.uniform(4, 9), "sp", 10.0 * w ** 1.5 * self.meta_scale)
        if save:
            if self.charges >= 2:
                self.cd_left, self.tick_acc = 100.0, 0.0
            self.charges -= 1
            self.snapshot = {i: (None if d is None else [d[0], d[1], max(0.0, d[3] - self.t)]) for i, d in self.own.items()}
            secs = pip + 0.5 * (self.levels["timewinder"] - 1)
            self.mode = "countdown"
            self.save_t, self.v_cur = self.t, 0
            self.saves += 1
            self._push(self.t + secs, "restore", secs)
            self.events.append(f"[{self.t:6.1f}s] 存檔：時光{pip}點，倒數 {secs:.1f} 秒")
        return True

    def _restore(self, secs):
        self.own = {i: (None if d is None else [d[0], d[1], self.t, self.t + d[2]]) for i, d in self.snapshot.items()}
        self.mode = "silence"
        self._push(self.t + secs + 0.9, "silence_end", None)
        self.restores += 1
        self.v_list.append(self.v_cur)
        self.v2_list.append(None)                   # 先佔位；統計時才補（落地要 1.65 秒，可能還沒落）
        self.events.append(f"[{self.t:6.1f}s] 召回還原，沉默 {secs + 0.9:.1f} 秒；這次存檔到召回之間有效 {self.v_cur} 發")
        self.save_t = None

    # ---- 統計 ----
    def stats(self, horizon=720.0):
        span = max(1.0, min(self.t, horizon))
        v2 = [(self.v2_by[i] if i < len(self.v2_by) else 0) for i in range(len(self.v2_list))]
        out = dict(
            t_done=self.t_done, t_done_b=self.t_done_b, avg_gap=self.gap_acc / span, avg_need=self.need_acc / span, saves=self.saves,
            v_mean=(sum(self.v_list) / len(self.v_list)) if self.v_list else 0.0,
            v_zero=sum(1 for v in self.v_list if v == 0), v_list=list(self.v_list), v2_list=v2,
            fired=self.fired, effective=self.delivered, waste=self.waste, bad_moves=self.bad_moves,
            summons=self.n_summon, full_sec=self.full_sec, summon_in_burst=self.summon_in_burst,
            tw_merge_in_burst=self.tw_merge_in_burst, acts_in_silence=self.acts_in_silence,
            need_end=self.need(), placed_end=self.n_placed(), rec={str(k): v for k, v in self.rec.items()},
        )
        return out


STUCK_T = 540.0


class StuckSim(CoopSim):
    """中途卡住（2026-12-23 實戰第 9 分鐘）：隊友 15 格都就位、多數 7 點只差 6–12 點；自己召喚過 89 顆（下一顆 900）、
    收入約每秒 50，盤面 10–12 顆點數參差的骰子。時間從 STUCK_T 起算。"""

    def __init__(self, seed=1, income_scale=0.65, **kw):
        super().__init__(seed=seed, income_scale=income_scale, **kw)
        r = random.Random(seed * 131 + 7)
        self.heap = []
        self.t = STUCK_T
        self.placed, self.p_wrong, self.p_pip = [True] * 15, [None] * 15, [7] * 15
        left = r.randint(6, 12)
        while left > 0:
            i = r.randrange(15)
            if self.p_pip[i] > 2:
                n = min(left, r.randint(1, 3), self.p_pip[i] - 2)
                self.p_pip[i] -= n
                left -= n
        self.n_summon = 89
        self.sp = r.uniform(0, 900)
        self.levels["timewinder"], self.levels["echo"] = 3, 5
        self.charges, self.cd_left = float(r.randint(0, 1)), r.uniform(10, 100)
        for i in r.sample(range(15), r.randint(10, 12)):
            k = r.choice(KINDS)
            self.own[i] = [k, r.choices((1, 2, 3, 4, 5, 6), (30, 26, 18, 13, 8, 5))[0], STUCK_T, STUCK_T]


def run_stuck(brain_factory, sim, limit=900.0, noise=True, log=None, give_info=True):
    """從卡住的盤面跑到隊友全 7。回傳 (幾秒, brain)；limit 秒還沒全 7 回 limit。"""
    brain = brain_factory(sim)
    for _ in coop_steps(brain, sim, STUCK_T + limit, noise, log, give_info):
        if sim.need() == 0:
            return sim.t - STUCK_T, brain
    return limit, brain


class SwordSim(CoopSim):
    """隊友是聖劍牌組（月劍魂、月劍扭）。聖劍每次出現、被打中都重抽，GOLD_P 變金劍；7 點的打中點數不變、一樣重抽。
    打中後 BLIND 秒那格看不清楚；聖劍攻擊時會蓋住自己，每張有 HIDE 的機率看不清楚（5 分鐘實錄 28%）。"""
    GOLD_P, BLIND, HIDE = 0.15, 0.6, 0.28

    def __init__(self, seed=1, layout=(), start7=False, **kw):
        super().__init__(seed=seed, **kw)
        self.p_kind = list(layout)
        others = sorted(set(layout))
        self.p_wrong = [None if w is None else self.rng.choice(others) for w in self.p_wrong]
        self.others = others
        self.p_gold = [self.rng.random() < self.GOLD_P for _ in range(15)]
        self.hit_t = [-9.0] * 15
        self.vrng = random.Random(seed + 5000)
        self.t_all7 = self.t_goal = self.t_goal2 = None       # 全 7；全 7 而且全金；全 7 而且 2 金以上
        self.gold_lost = self.blue_hit = 0          # 打掉幾把 7 點金劍、打 7 點藍劍幾發
        if start7:                                  # 直接從全 7 開始，只看修金劍
            self.heap = []
            self.placed, self.p_wrong, self.p_pip = [True] * 15, [None] * 15, [7] * 15

    def _place(self, i):
        super()._place(i)
        self.p_gold[i] = self.rng.random() < self.GOLD_P

    def _reset(self):
        super()._reset()
        self.p_wrong = [None if w is None else w if w in self.others else self.rng.choice(self.others) for w in self.p_wrong]

    def _land(self, arg):
        i = arg[0]
        if self.placed[i] and self.p_kind[i] == "holysword":
            if self.p_pip[i] >= 7:
                self.gold_lost += self.p_gold[i]
                self.blue_hit += not self.p_gold[i]
            self.p_gold[i] = self.rng.random() < self.GOLD_P
            self.hit_t[i] = self.t
        super()._land(arg)

    def _tick(self, dt):
        super()._tick(dt)
        sw = [i for i in range(15) if self.p_kind[i] == "holysword"]
        if self.need() == 0 and self.n_placed() == 15:
            n = sum(self.p_gold[i] for i in sw)
            self.t_all7 = self.t_all7 or self.t
            self.t_goal = self.t_goal or (self.t if n == len(sw) else None)
            self.t_goal2 = self.t_goal2 or (self.t if n >= min(2, len(sw)) else None)

    def partner_true(self):
        out = super().partner_true()
        for i, d in out.items():
            if d[0] == "holysword":
                hide = self.t - self.hit_t[i] < self.BLIND or self.vrng.random() < self.HIDE
                out[i] = ("unknown", 0, None) if hide else (d[0], d[1], "gold" if self.p_gold[i] and self.placed[i] else "blue")
        return out


# ---- 有 boss 傷害的聖劍模擬 ----
WAVE_SEC = 19.5
BOSS_CYCLE = ("snake", "silence", "knight", "magician", "leon", "1x10", "slime", "gravitor", "basilisk")   # boss圖鑑.md 實測的固定輪替
BOSS_LATE_T = 880.0         # 晚開局：第 46 回合


def boss_of_wave(wave):
    """這一回合的第一隻 boss；不是 boss 回合回 None。第 5–45 回合每 5 回合，之後每 2 回合（47、49…）。"""
    if wave <= 45:
        n = wave // 5 if wave % 5 == 0 else 0
    else:
        n = 9 + (wave - 45) // 2 if (wave - 45) % 2 == 0 else 0
    return BOSS_CYCLE[(n - 1) % 9] if n else None


class BossSwordSim(SwordSim):
    """SwordSim 加上 boss 打掉骰子。casts=每隻 boss 放幾次招（0 = 沒有 boss 傷害）；partner=隊友盤面也受影響；
    late=晚開局（第 46 回合、隊友 15 格全 7、聖劍顏色隨機、我方召喚過 120–150 顆）。
    以下都是假設（沒有實測）：放招時間（出場後 3 秒起、每 6 秒一次，且 boss 一定活到放完）、重力合成的結果、
    隊友骰子被隕石打掉後 10–30 秒以 1 點放回、雷歐讓聖劍降點時金／藍不變、只算第一隻 boss（45 回合後的第二隻「+?」不算）、
    boss 掉的 SP 不另外算、蛇／沉默／1x10／史萊姆／巴西利斯克當成不影響骰子。"""
    CAST_FIRST, CAST_GAP = 3.0, 6.0

    def __init__(self, seed=1, layout=(), casts=1, partner=False, late=False, income_scale=None, **kw):
        if income_scale is None:
            income_scale = 0.65 if late else 1.0                       # 晚開局跟 StuckSim 一樣：每秒約 50
        super().__init__(seed=seed, layout=layout, start7=late, income_scale=income_scale, **kw)
        self.casts, self.hit_partner = casts, partner
        self.brng = random.Random(seed + 9000)
        self.queue = []                      # (時間, 序號, 種類, 參數)：boss 放招、隊友骰子放回
        self._bseq = 0
        if late:
            r = random.Random(seed * 131 + 11)
            self.t = BOSS_LATE_T
            self.n_summon = r.randint(120, 150)
            self.sp = r.uniform(0, 600)
            self.levels["timewinder"], self.levels["echo"] = 3, 4
            self.charges, self.cd_left = float(r.randint(0, 1)), r.uniform(10, 100)
            for i in r.sample(range(15), r.randint(10, 14)):
                k = r.choice(KINDS)
                self.own[i] = [k, r.choices((1, 2, 3, 4, 5), (34, 28, 20, 12, 6))[0], self.t, self.t]
        self.t_start = self.t
        self.next_wave = int(self.t // WAVE_SEC) + 2          # 下一個還沒開始的回合
        self.dice_int = self.dice_span = 0.0
        self.open_hits = []                                   # (被打的時間, 被打前幾顆)
        self.recover = []                                     # 補回原本顆數花了幾秒
        self.n_hits = self.lost_dice = 0

    def n_own(self):
        return sum(d is not None for d in self.own.values())

    def _q(self, t, kind, arg=None):
        self._bseq += 1
        heapq.heappush(self.queue, (t, self._bseq, kind, arg))

    def _tick(self, dt):
        super()._tick(dt)
        while (self.next_wave - 1) * WAVE_SEC <= self.t:
            kind = boss_of_wave(self.next_wave)
            if kind:
                for k in range(self.casts):
                    self._q((self.next_wave - 1) * WAVE_SEC + self.CAST_FIRST + k * self.CAST_GAP, kind)
            self.next_wave += 1
        while self.queue and self.queue[0][0] <= self.t:
            _, _, kind, arg = heapq.heappop(self.queue)
            if kind == "back":
                self.placed[arg], self.p_pip[arg] = True, 1
                self.p_gold[arg] = self.brng.random() < self.GOLD_P
            else:
                self._cast(kind)
        n = self.n_own()
        self.dice_int += n * dt
        self.dice_span += dt
        for t0, pre in [h for h in self.open_hits if n >= h[1]]:
            self.recover.append(self.t - t0)
            self.open_hits.remove((t0, pre))

    def _cast(self, kind):
        r = self.brng
        pre = self.n_own()
        dice = [i for i, d in self.own.items() if d is not None]
        if kind == "magician" and dice:
            self.own[r.choice(dice)] = None
        elif kind == "leon":
            for i in r.sample(dice, len(dice) // 2):
                d = self.own[i]
                if d[1] <= 1:
                    self.own[i] = None
                else:
                    self.own[i] = [d[0], d[1] - 1, self.t + BORN, d[3]]
        elif kind == "gravitor" and len(dice) >= 2:
            a = r.choice(dice)
            same = [i for i in dice if i != a and self.own[i][1] == self.own[a][1] < 7]
            if same:
                b = r.choice(same)
                self.own[b] = self._new_die(self.own[a][1] + 1)
            self.own[a] = None
        elif kind == "knight":
            for i in dice:
                self.own[i] = self._new_die(self.own[i][1])
        if self.n_own() < pre:
            self.n_hits += 1
            self.lost_dice += pre - self.n_own()
            self.open_hits.append((self.t, pre))
        if not self.hit_partner:
            return
        have = [i for i in range(15) if self.placed[i]]
        if kind == "magician" and have:
            i = r.choice(have)
            self.placed[i], self.p_pip[i], self.p_wrong[i] = False, 0, None
            self._q(self.t + r.uniform(10, 30), "back", i)
        elif kind == "leon":
            for i in r.sample(have, len(have) // 2):
                if self.p_pip[i] > 1:
                    self.p_pip[i] -= 1
                else:
                    self.p_gold[i] = r.random() < self.GOLD_P          # 1 點的換成另一顆 1 點
                self.hit_t[i] = self.t


def run_coop(brain_factory, sim, seconds=720.0, noise=True, log=None, give_info=True):
    """跑虛擬時間 seconds 秒，流程照 daozhuan.main()：截圖 → 辨識 0.22 秒 → brain.step → 逐一執行動作 → 睡。
    brain_factory(sim) → Brain。log(字串) 有給就印 Brain 訊息、動作與模擬器重點事件。回傳 (brain, sim)。"""
    brain = brain_factory(sim)
    for _ in coop_steps(brain, sim, seconds, noise, log, give_info):
        pass
    return brain, sim


def coop_steps(brain, sim, seconds=720.0, noise=True, log=None, give_info=True):
    """run_coop 的主迴圈做成產生器：每輪（讀圖、決策、動作、睡）結束 yield 一次，呼叫端可以邊跑邊看 sim.t（sim_pair 兩邊交錯用）。"""
    import inspect
    import bot as B
    params = inspect.signature(brain.step).parameters
    cfg = brain.cfg
    hand = getattr(cfg, "DRAG_MS", 80) / 1000.0 * 1.13 + 0.059     # 每手拖曳耗時（實測：80 ms → 0.149 秒、48 ms → 0.113 秒）
    sim.brain_layout = getattr(brain, "layout", None)
    nrng = random.Random(7919)
    seen, stable, ready_mem = {}, {}, {}
    p_seen, p_stable_raw, p_board = {}, {}, None
    p_at, partner, idle = -1e9, None, 0
    ev_n = 0

    def noisy(raw):
        if not noise:
            return raw
        out = {}
        for i, d in raw.items():
            if nrng.random() < 0.02:
                out[i] = ("unknown", 0, None)
            elif d[0] == "joker" and d[1] == 1 and nrng.random() < 0.03:
                out[i] = ("joker", 7, None)
            else:
                out[i] = d
        return out

    while sim.t < seconds:
        t0 = sim.t
        raw = noisy(sim.view_own())
        ready_now = sim.ready_now()
        can_summon, anim, up_ok = sim.can_summon(), sim.anim(), sim.up_ok()
        charge, can_dec, sp, cost = sim.charge(), sim.can_decompose(), sim.sp, sim.cost()
        levels = dict(sim.levels)
        praw = None
        if t0 - p_at >= cfg.PARTNER_EVERY or brain.clock.state == "burst":
            p_at = t0
            praw = noisy(sim.partner_true())
        sim.advance(0.22)                                                  # 辨識要花的時間
        board, fresh = B.merge_board_reads(raw, seen, stable, t0)
        for i in range(15):
            if i in fresh:
                if raw[i][0] == "echo":
                    ready_mem[i] = (i in ready_now, t0)
                else:
                    ready_mem.pop(i, None)
        ready = {i for i, (ok, tt) in ready_mem.items() if ok and board.get(i, ("",))[0] == "echo" and t0 - tt < B.UNKNOWN_HOLD}
        p_new = set()                                                      # 這一輪新讀到的隊友格
        if praw is not None:
            partner, p_new = B.merge_board_reads(praw, p_seen, p_stable_raw, t0, base=p_board)
            p_board = partner
        p_stable = {i for i, st in p_stable_raw.items() if st[1] >= 2}
        kw = dict(can_summon=can_summon, anim=anim, up_ok=up_ok, partner_stable=p_stable, can_decompose=can_dec, charge=charge)
        for k, v in (("levels", levels), ("sp", sp), ("cost", cost)):
            if give_info and k in params:
                kw[k] = v
        if "partner_fresh" in params:
            kw["partner_fresh"] = p_new
        acts = brain.step(sim.t, board, fresh, stable, ready, partner, **kw)
        if brain.clock.state in ("recall", "silence"):
            seen.clear()
            stable.clear()
            ready_mem.clear()
        act_txt = "；".join(_act_str(a, sim) for a in acts if a[0] != "wait") if log else ""
        touched = set()
        for a in acts:
            if a[0] == "summon":
                for _ in range(2):
                    sim.advance(0.04)
                    sim.tap_summon()
            elif a[0] == "upgrade":
                sim.advance(0.04)
                sim.upgrade(a[1])
            elif a[0] == "wait":
                sim.advance(a[1])
            elif a[0] == "drag":
                sim.advance(hand)
                sim.drag(a[1], a[2])
                touched |= {a[1], a[2]}
            elif a[0] == "decompose":
                sim.advance(0.3)
                sim.decompose(a[1])
                touched.add(a[1])
        for i in touched:
            seen.pop(i, None)
            stable.pop(i, None)
        if log:
            for m in brain.pop_logs():
                log(f"[{sim.t:6.1f}s] Brain：{m}")
            if act_txt:
                log(f"[{t0:6.1f}s] 動作：{act_txt}   (之後 SP {sim.sp:.0f}，召喚 {sim.n_summon}，次數 {sim.charges:.0f})")
            while ev_n < len(sim.events):
                log(sim.events[ev_n])
                ev_n += 1
        busy = any(a[0] != "upgrade" for a in acts)
        idle = 0 if busy else idle + 1
        st = brain.clock.state
        sim.advance(0.03 if st == "burst" else 0.1 if st in ("recall", "silence") else min(0.6, 0.12 + 0.08 * idle))
        yield


def _act_str(a, sim):
    n = {"assassin": "暗", "echo": "回", "joker": "丑", "timewinder": "時", "metastasis": "轉"}
    def lab(i):
        d = sim.own.get(i)
        return "空" if d is None else f"{n[d[0]]}{d[1]}"
    if a[0] == "summon":
        return "召喚×2"
    if a[0] == "drag":
        return f"拖 {lab(a[1])}({a[1] // 5 + 1},{a[1] % 5 + 1})→{lab(a[2])}({a[2] // 5 + 1},{a[2] % 5 + 1}) {a[3]}" + (f" {a[4]}發" if a[4] else "")
    return str(a)


# ---- 命令列 ----
def _parse_sets(items):
    out = {}
    for s in items or []:
        k, _, v = s.partition("=")
        try:
            import json
            out[k.strip()] = json.loads(v)
        except ValueError:
            out[k.strip()] = v
    return out


def _coop_job(job):
    """跑一局（子行程也走這裡）。回傳 (seed, stats)。"""
    import os
    import sys
    code = os.path.abspath(job["code"])
    sys.path = [code] + [p for p in sys.path if os.path.abspath(p) != code]
    os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
    import daozhuan as D
    deck = D.load_deck("倒轉殺（有特性）" if job["trait"] else "倒轉殺（無特性）")
    kw = dict(deck.get("rewind") or {})
    kw.update(job["sets"])
    cfg = D.Cfg(**kw)
    layout = D.partner_layout("巨扭（旋律）")
    sim = CoopSim(seed=job["seed"], trait=job["trait"], **job["simkw"])
    log = (lambda m: print(m, flush=True)) if job.get("log") else None
    run_coop(lambda s: D.Brain(cfg, 0.0, layout=layout), sim, seconds=job["minutes"] * 60.0, noise=job["noise"], log=log, give_info=job.get("give_info", True))
    return job["seed"], sim.stats(), D.__file__


def main(argv=None):
    import argparse
    import json
    import os
    import statistics
    import time
    ap = argparse.ArgumentParser(description="倒轉殺合作模擬器（CoopSim）")
    ap.add_argument("--code", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))), help="含 daozhuan.py 的資料夾")
    ap.add_argument("--seeds", type=int, default=20)
    ap.add_argument("--minutes", type=float, default=12.0)
    ap.add_argument("--no-trait", action="store_true", help="暗殺沒有特性（落點隨機）")
    ap.add_argument("--no-noise", action="store_true", help="關掉讀圖雜訊")
    ap.add_argument("--set", action="append", default=[], metavar="KEY=VALUE", help="覆蓋 Cfg 參數（可重複）")
    ap.add_argument("--sim", action="append", default=[], metavar="KEY=VALUE",
                    help="覆蓋 CoopSim 參數（income_scale／meta_scale／place_scale／echo_time_saves／cd_per_pip）")
    ap.add_argument("--log", type=int, default=None, metavar="SEED", help="只跑這個種子一局，印出 Brain 訊息與每個動作")
    ap.add_argument("--no-info", action="store_true", help="不傳 sp／cost／levels 給 Brain（實機就是這樣）")
    ap.add_argument("--seed0", type=int, default=1, help="起始種子（預設 1）")
    ap.add_argument("--procs", type=int, default=6)
    args = ap.parse_args(argv)
    base = dict(code=args.code, trait=not args.no_trait, minutes=args.minutes, noise=not args.no_noise,
                sets=_parse_sets(args.set), simkw=_parse_sets(args.sim), give_info=not args.no_info)
    if args.log is not None:
        seed, st, path = _coop_job(dict(base, seed=args.log, log=True))
        print(f"\n程式：{path}")
        print(json.dumps(st, ensure_ascii=False))
        return
    t0 = time.time()
    jobs = [dict(base, seed=s + args.seed0) for s in range(args.seeds)]
    n = max(1, min(args.procs, 6, args.seeds))
    if n == 1:
        res = [_coop_job(j) for j in jobs]
    else:
        import multiprocessing as mp
        with mp.Pool(n) as pool:
            res = pool.map(_coop_job, jobs)
    sts = [r[1] for r in sorted(res, key=lambda r: r[0])]
    print(f"程式：{res[0][2]}｜{args.seeds} 局 × {args.minutes:g} 分｜{'有' if base['trait'] else '無'}特性｜雜訊 {'關' if args.no_noise else '開'}｜"
          f"Cfg 覆蓋 {base['sets']}｜Sim 覆蓋 {base['simkw']}｜耗時 {time.time() - t0:.1f} 秒")

    def ms(vals):
        vals = [v for v in vals if v is not None]
        if not vals:
            return "—"
        return f"{statistics.mean(vals):.2f} ± {statistics.pstdev(vals):.2f}"

    def rec(key, field):
        return [s["rec"][key][field] for s in sts if key in s["rec"]]
    print("\n【每 60 秒】時間 | 召喚次數 | 已就位格 | need（全部就位格） | need_b（Brain 眼中） | 累計有效發數 | 每回合 SP")
    for m in sorted({int(k) for s in sts for k in s["rec"]}):
        if m % 60 and m not in (348, 636):
            continue
        k = str(m)
        print(f"  {m / 60:5.1f} 分 | {ms(rec(k, 'summons'))} | {ms(rec(k, 'placed'))} | {ms(rec(k, 'need'))} | "
              f"{ms(rec(k, 'need_b'))} | {ms(rec(k, 'delivered'))} | {ms(rec(k, 'sp_per_wave'))}")
    done = [s["t_done"] for s in sts]
    ok = [d for d in done if d is not None]
    print(f"\navg_gap（0–720 秒每格平均還差幾點，越低越好）：{ms([s['avg_gap'] for s in sts])}")
    print(f"avg_need（0–720 秒已就位格的總 need 時間平均）：{ms([s['avg_need'] for s in sts])}")
    print(f"t_done（就位≥12 格且 need≤3）：{len(ok)}/{len(done)} 局達成，" + (f"平均 {statistics.mean(ok) / 60:.2f} 分（{ms([d / 60 for d in ok])}）" if ok else "皆未達成"))
    okb = [s["t_done_b"] for s in sts if s["t_done_b"] is not None]
    print(f"t_done_b（同上，但 need 用 Brain 眼中的）：{len(okb)}/{len(sts)} 局達成" + (f"，平均 {statistics.mean(okb) / 60:.2f} 分（{ms([d / 60 for d in okb])}）" if okb else ""))
    print(f"存檔次數：{ms([s['saves'] for s in sts])}｜每次 V 平均：{ms([s['v_mean'] for s in sts])}｜V=0 的存檔數：{ms([s['v_zero'] for s in sts])}")
    allv = [v for s in sts for v in s["v_list"]]
    if allv:
        print(f"  全部存檔 V 分布：0:{allv.count(0)} 1:{allv.count(1)} 2:{allv.count(2)} 3:{allv.count(3)} ≥4:{sum(1 for v in allv if v >= 4)}（共 {len(allv)} 次，V=0 占 {allv.count(0) / len(allv):.0%}）")
    allv2 = [v for s in sts for v in s["v2_list"]]
    if allv2:
        print(f"  （對照）倒數中發射、最後有效的發數 V2：平均 {statistics.mean(allv2):.2f}，V2=0 占 {allv2.count(0) / len(allv2):.0%}")
    print(f"總發數：{ms([s['fired'] for s in sts])}｜有效：{ms([s['effective'] for s in sts])}｜浪費：{ms([s['waste'] for s in sts])}")
    print(f"無效拖曳：{ms([s['bad_moves'] for s in sts])}｜總召喚：{ms([s['summons'] for s in sts])}｜次數滿 2 次停住秒數：{ms([s['full_sec'] for s in sts])}")
    print(f"倒數中召喚：{ms([s['summon_in_burst'] for s in sts])}｜倒數中合時光：{ms([s['tw_merge_in_burst'] for s in sts])}｜沉默中動作：{ms([s['acts_in_silence'] for s in sts])}")
    print(json.dumps(dict(
        avg_gap=statistics.mean(s["avg_gap"] for s in sts), avg_need=statistics.mean(s["avg_need"] for s in sts),
        v2_mean=statistics.mean(allv2) if allv2 else 0.0, v2_zero_frac=(allv2.count(0) / len(allv2)) if allv2 else None,
        full_sec=statistics.mean(s["full_sec"] for s in sts), viol=statistics.mean(s["summon_in_burst"] + s["tw_merge_in_burst"] + s["acts_in_silence"] for s in sts), t_done=(statistics.mean(ok) if ok else None), t_done_n=len(ok),
        saves=statistics.mean(s["saves"] for s in sts), v_mean=statistics.mean(allv) if allv else 0.0,
        v_zero_frac=(allv.count(0) / len(allv)) if allv else None, fired=statistics.mean(s["fired"] for s in sts),
        effective=statistics.mean(s["effective"] for s in sts), waste=statistics.mean(s["waste"] for s in sts),
        summons=statistics.mean(s["summons"] for s in sts), bad_moves=statistics.mean(s["bad_moves"] for s in sts)),
        ensure_ascii=False))


if __name__ == "__main__":
    main()
