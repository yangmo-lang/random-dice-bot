"""recover.Watchdog 的 mock 測試：假 ldconsole／adb／假時鐘，不碰模擬器。
執行：OPENBLAS_NUM_THREADS=1 python -X utf8 tests/test_recover.py"""
import os
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import recover


class Clock:
    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


class FakeBackend:
    def __init__(self, clock):
        self.clk = clock
        self.alive = True
        self.running = True
        self.booted_after = 0.0       # launch 後幾秒才 boot_completed
        self.launched_at = None
        self.calls = []
        self.front = True
        self.moving = False           # adb 截圖畫面有沒有在動（True = 只是視窗擷取卡住）
        self.mem = 2000.0             # 雷電記憶體（MB）

    def adb_alive(self, timeout=5):
        self.calls.append("probe")
        return self.alive

    def ld_mem_mb(self):
        return self.mem

    def adb_moving(self):
        self.calls.append("adb_moving")
        return self.moving

    def shell(self, cmd):
        self.calls.append("shell:" + ("LAUNCH" if cmd == recover.LAUNCH else cmd))

    def ld_running(self):
        return self.running

    def ld_quit(self):
        self.calls.append("quit")
        self.running = False

    def ld_launch(self):
        self.calls.append("launch")
        self.running = True
        self.alive = True
        self.launched_at = self.clk.now()

    def adb_connect(self):
        self.calls.append("connect")

    def booted(self):
        return self.launched_at is not None and self.clk.now() - self.launched_at >= self.booted_after

    def game_in_front(self):
        return self.front

    def reset_capture(self):
        self.calls.append("reset_capture")


def make():
    clk = Clock()
    be = FakeBackend(clk)
    logs = []
    wd = recover.Watchdog(log=logs.append, backend=be, clock=clk.now, sleep=clk.sleep)
    return clk, be, logs, wd


def frame(k):
    img = np.zeros((960, 540, 3), np.uint8)
    img[::8, ::8] = k % 250
    return img


def run(clk, wd, seconds, battle=True, frozen=False, step=1.0):
    """跑 seconds 秒，每秒一輪；frozen 時送同一張圖。"""
    fixed = frame(7)
    for _ in range(int(seconds / step)):
        clk.t += step
        wd.tick(fixed if frozen else frame(int(clk.t)), battle)


def check(name, cond):
    print(("通過 " if cond else "失敗 ") + name)
    if not cond:
        raise SystemExit(1)


def t_freeze_adb_alive():
    clk, be, logs, wd = make()
    run(clk, wd, 10)                       # 正常有動畫
    run(clk, wd, 35, frozen=True)
    check("凍結+adb 活：force-stop 後叫起遊戲、不重開雷電",
          any("force-stop" in x for x in be.calls) and "shell:LAUNCH" in be.calls and "quit" not in be.calls
          and wd.n_game == 1 and wd.n_ld == 0)


def t_freeze_adb_dead():
    clk, be, logs, wd = make()
    run(clk, wd, 5)
    be.alive = False
    run(clk, wd, 35, frozen=True)
    check("凍結+adb 死：重開雷電（quit→launch→reset_capture→LAUNCH）",
          wd.n_ld == 1 and be.calls.index("quit") < be.calls.index("launch")
          < be.calls.index("reset_capture") < be.calls.index("shell:LAUNCH"))


def t_boot_stuck():
    clk, be, logs, wd = make()
    real = be.booted
    be.booted = lambda: be.calls.count("launch") >= 2 and real()      # 第 1 次開機卡死
    wd.restart_ld("測試")
    k = [i for i, x in enumerate(be.calls) if x in ("quit", "launch")]
    check("開機卡死：關掉再開一次就好", [be.calls[i] for i in k] == ["quit", "launch", "quit", "launch"]
          and any("卡死" in x for x in logs) and any("雷電開機完成" in x for x in logs))


def t_launch_retry():
    clk, be, logs, wd = make()
    n = {"k": 0}
    def front():
        n["k"] += 1
        return n["k"] >= 3               # 前兩次確認時遊戲還沒進前景
    be.game_in_front = front
    wd.restart_ld("測試")
    check("開機後遊戲沒進前景：重送 LAUNCH 直到進前景",
          be.calls.count("shell:LAUNCH") == 3 and any("遊戲已在前景" in x for x in logs))


def t_adb_three_fails():
    clk, be, logs, wd = make()
    be.alive = False
    # 每秒畫面都在動，只有 adb 探測失敗：60、120、180 秒三次
    run(clk, wd, 125)
    check("adb 連 2 次失敗還不重開", wd.n_ld == 0 and wd.n_adb == 2)
    run(clk, wd, 60)
    check("adb 連 3 次失敗：重開雷電", wd.n_ld == 1 and "quit" in be.calls)


def t_ld_not_running():
    clk, be, logs, wd = make()
    be.running = False
    run(clk, wd, 65)
    check("雷電沒在跑：只 launch、不 quit", wd.n_ld == 1 and "launch" in be.calls and "quit" not in be.calls)


def t_limit():
    clk, be, logs, wd = make()
    for _ in range(3):
        be.alive = False
        wd.restart_ld("測試")
        clk.t += 600
    check("3 次都執行", wd.n_ld == 3)
    be.alive = False
    before = list(be.calls)
    run(clk, wd, 400, frozen=True)        # 凍結 + adb 死，但已達上限
    check("1 小時超過 3 次：不再重開、有記 log", wd.n_ld == 3 and "quit" not in be.calls[len(before):]
          and any("不再處理" in m for m in logs))
    run(clk, wd, 100, frozen=True)        # 10 分鐘內不重複洗 log
    clk.t += 3700                         # 1 小時後恢復
    run(clk, wd, 40, frozen=True)
    check("滿 1 小時後可再重開", wd.n_ld == 4)


def t_away():
    clk, be, logs, wd = make()
    be.front = False
    run(clk, wd, 100, battle=False)
    check("遊戲不在前景 >60 秒：叫回", be.calls.count("shell:LAUNCH") == 1)


def t_freeze_capture_stuck():
    clk, be, logs, wd = make()
    run(clk, wd, 5)
    be.moving = True
    run(clk, wd, 35, frozen=True)
    check("凍結但 adb 畫面在動：只重抓視窗，不關遊戲、不重開雷電",
          "reset_capture" in be.calls and not any("force-stop" in x for x in be.calls)
          and wd.n_game == 0 and wd.n_ld == 0 and wd.n_cap == 1)


def t_freeze_adb_moving_none():
    clk, be, logs, wd = make()
    run(clk, wd, 5)
    be.moving = None
    run(clk, wd, 35, frozen=True)
    check("凍結但 adb 截圖暫時失敗（None）：只重抓視窗，絕不 force-stop 誤殺對局",
          "reset_capture" in be.calls and not any("force-stop" in x for x in be.calls)
          and wd.n_game == 0 and wd.n_ld == 0 and wd.n_cap == 1)


def t_mem_restart_outside_battle():
    clk, be, logs, wd = make()
    run(clk, wd, 250)                               # 對戰 250 秒：滿 180 秒後記基準 2000
    check("對戰中滿 3 分鐘才記記憶體基準", wd.mem_base == 2000.0)
    be.mem = 3600.0                                 # +1600 > 1536
    run(clk, wd, 120)                               # 還在對戰：不重開
    check("記憶體過高但還在對戰：不重開", wd.mem_high and wd.n_ld == 0)
    run(clk, wd, 20, battle=False)                  # 離開對戰 20 秒：還不到 30 秒
    check("離開對戰不到 30 秒：還不重開", wd.n_ld == 0)
    run(clk, wd, 15, battle=False)
    check("離開對戰滿 30 秒：重開雷電", wd.n_ld == 1 and wd.n_mem == 1 and "quit" in be.calls)
    check("重開後基準重記", wd.mem_base is None and not wd.mem_high)


def t_mem_below_limit():
    clk, be, logs, wd = make()
    run(clk, wd, 250)
    be.mem = 3400.0                                 # +1400 < 1536
    run(clk, wd, 120)
    run(clk, wd, 60, battle=False)
    check("比基準多不到 1.5 GB：不重開", wd.n_ld == 0 and not wd.mem_high)


def t_mem_no_base_before_battle():
    clk, be, logs, wd = make()
    be.mem = 500.0
    run(clk, wd, 300, battle=False)                 # 一直在大廳（剛開機記憶體偏低）
    check("沒對戰過不記基準（避免剛開機偏低的基準）", wd.mem_base is None and wd.n_ld == 0)


def t_no_false_freeze():
    clk, be, logs, wd = make()
    run(clk, wd, 100, battle=False, frozen=True)       # 大廳畫面靜止不算凍結
    check("非對戰靜止畫面不判凍結", wd.n_game == 0 and wd.n_ld == 0)


def t_defer_slow_in_critical():
    clk, be, logs, wd = make()
    clk.t += 65                                        # 超過 PROBE_EVERY（60 秒）
    wd.tick(frame(1), True, defer_slow=True)           # 騎士關鍵期：延後慢探測
    check("關鍵期延後 adb 定期探測", "probe" not in be.calls)
    clk.t += 1
    wd.tick(frame(2), True, defer_slow=False)          # 關鍵期結束：立刻補做探測
    check("關鍵期結束後立即補做探測", "probe" in be.calls)


def t_strict_game_in_front():
    import core as c
    be = recover.Backend()
    old_svc = c._service
    try:
        def boom(*a, **k):
            raise OSError("device offline")
        c._service = boom
        check("平時查詢 game_in_front(strict=False) 遇 adb offline 回 True 防誤觸", be.game_in_front() is True)
        check("重開雷電叫遊戲 game_in_front(strict=True) 遇 adb offline 回 False 繼續重連重送",
              be.game_in_front(strict=True) is False)
        c._service = lambda *a, **k: b""
        check("game_in_front(strict=True) 空回應也回 False", be.game_in_front(strict=True) is False)
        c._service = lambda *a, **k: b"mCurrentFocus=Window{royaldice}"
        check("game_in_front(strict=True) 確認到 royaldice 回 True", be.game_in_front(strict=True) is True)
    finally:
        c._service = old_svc


def t_ld_running_glitch_guard():
    import subprocess
    be = recover.Backend()
    old_run = subprocess.run
    old_alive = be.adb_alive
    try:
        class R:
            def __init__(self, rc, out):
                self.returncode, self.stdout = rc, out
        # 1. ldconsole 回空字串或非 0 exit code → 當作仍在跑，不誤重開
        subprocess.run = lambda *a, **k: R(0, b"")
        be.adb_alive = lambda timeout=2: False
        check("ldconsole isrunning 回空字串時不誤判停機", be.ld_running() is True)
        subprocess.run = lambda *a, **k: R(1, b"stop")
        check("ldconsole isrunning 回非 0 代碼時不誤判停機", be.ld_running() is True)
        # 2. ldconsole 誤報 stop 但 ADB 仍活著 → 當作仍在跑，不阻塞 25 秒
        subprocess.run = lambda *a, **k: R(0, b"stop\r\n")
        be.adb_alive = lambda timeout=2: True
        check("ldconsole 誤報 stop 但 ADB 仍活著時不誤觸重開", be.ld_running() is True)
        # 3. 真的關機（returncode=0, stop 且 ADB 也斷線）→ 正確回 False
        be.adb_alive = lambda timeout=2: False
        check("ldconsole 回 stop 且 ADB 斷線時正確判未執行", be.ld_running() is False)
    finally:
        subprocess.run = old_run
        be.adb_alive = old_alive


if __name__ == "__main__":
    for f in (t_freeze_adb_alive, t_freeze_adb_dead, t_adb_three_fails, t_ld_not_running, t_limit,
              t_away, t_no_false_freeze, t_freeze_capture_stuck, t_freeze_adb_moving_none, t_launch_retry, t_boot_stuck,
              t_mem_restart_outside_battle, t_mem_below_limit, t_mem_no_base_before_battle,
              t_defer_slow_in_critical, t_strict_game_in_front, t_ld_running_glitch_guard):
        f()
    print("全部通過")
