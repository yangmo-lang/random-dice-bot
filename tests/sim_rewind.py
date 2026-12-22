"""倒轉殺迷你遊戲模擬器（tests/test_daozhuan.py 用）：15 格、隨機召喚、回音冷卻、時光存檔／召回還原、
對方盤面 +1（有特性同格／無特性隨機）。SP 不限。只模擬規則，不碰畫面。"""
import random

KINDS = ("assassin", "echo", "joker", "timewinder", "metastasis")
LAYOUT = "W R B W R B B R R B W B R R R".split()     # 巨扭版面（W 扭曲、R/B 巨石）


class Sim:
    def __init__(self, seed=1, trait=True, spp=2.0, echo_cd=6.0, partner_pips=(3, 5), charges0=0, fly=(1.25, 1.65), recall=True, summon_gap=0.0):
        self.rng = random.Random(seed)
        self.trait = trait
        self.summon_gap = summon_gap  # 兩次召喚最短間隔（秒）；0 = SP 不限
        self.next_summon = 0.0
        self.recall = recall          # False = 沒有召回次數（比較基準：時光只是一般骰子）
        self.spp = spp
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
            if db[1] == 1 or da[1] == db[1]:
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
        if da[0] == db[0] == "timewinder":
            if self.mode == "countdown":
                self.tw_merge_in_burst += 1
            elif self.recall and self.charges >= 1:
                self.charges -= 1
                if self.charges + 1 >= 2:
                    self.cd_left, self.tick_acc = 100.0, 0.0
                self.own[a] = None
                self.own[b] = self._rand_die(da[1] + 1)
                self.snapshot = {i: (None if d is None else list(d)) for i, d in self.own.items()}
                self.mode, self.mode_until = "countdown", self.t + self.spp * da[1]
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
