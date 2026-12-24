"""recover.Watchdog 的 mock 測試：假 ldconsole／adb／假時鐘，不碰模擬器。
執行：OPENBLAS_NUM_THREADS=1 python -X utf8 tests/test_recover.py"""
import os
import re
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
        self.resets = 0               # 安卓當機後自己重開過幾次（每次開機歸零）
        self.crash_after = []         # 第 k 次開機後幾秒安卓當機（None = 不當機）
        self.async_disk = False
        self.stale = False            # adb 連線名稱過期（模擬器好好的，重連就會換成對的）
        self.boot = 1                 # 虛擬機紀錄：第幾次開機
        self.vlog = [(0.0, 1, False)]  # (看得到的時間, 第幾次開機, 有沒有正常關機)
        self.readable = True          # 紀錄檔讀不讀得到
        self.launch_works = True      # False = launch 沒作用（開不起來，紀錄也沒換新的）
        self.log_lag = 0.0            # launch 後幾秒新紀錄才出現

    def _write(self, off, lag=0.0):
        self.vlog.append((self.clk.now() + lag, self.boot, off))

    def boot_log(self):
        if not self.readable:
            return "", False
        _, boot, off = [r for r in self.vlog if r[0] <= self.clk.now()][-1]
        return f"boot{boot}", off

    def user_close(self, lag=0.0):
        """使用者自己關掉雷電；lag = 紀錄晚幾秒才寫到。"""
        self.running = self.alive = False
        self._write(True, lag)

    def adb_alive(self, timeout=5):
        self.calls.append("probe")
        return self.alive and not self.stale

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
        self._write(True)

    def ld_launch(self):
        self.calls.append("launch")
        if not self.launch_works:
            return
        self.boot += 1
        self._write(False, self.log_lag)
        self.running = True
        self.alive = True
        self.launched_at = self.clk.now()
        self.resets = 0
        self.crash_at = self.crash_after.pop(0) if self.crash_after else None

    def fix_disk(self):
        self.calls.append("fix_disk")
        return ""

    def disk_async(self):
        return self.async_disk

    def guest_resets(self):
        if self.launched_at is not None and self.crash_at is not None and self.clk.now() - self.launched_at >= self.crash_at:
            return 1
        return self.resets

    def adb_connect(self):
        self.calls.append("connect")
        self.stale = False

    def booted(self):
        return self.launched_at is not None and self.clk.now() - self.launched_at >= self.booted_after

    def game_in_front(self, strict=False):
        return self.front

    def reset_capture(self):
        self.calls.append("reset_capture")


def make(setup=None):
    clk = Clock()
    be = FakeBackend(clk)
    if setup:
        setup(be)                 # 腳本開始前的狀態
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


def check(name, cond, detail=""):
    print(("通過 " if cond else "失敗 ") + name + (f"（{detail}）" if detail and not cond else ""))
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
    def front(strict=False):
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


def exit_code(fn):
    """跑 fn，回傳它要結束程式的代碼；沒有要結束回 None。"""
    try:
        fn()
    except SystemExit as e:
        return e.code
    return None


def stopped(code, logs):
    return code == recover.EXIT_CLOSED == 4 and any("模擬器被關掉了：停止腳本" in m for m in logs)


def by_tick(clk, be, wd, close):
    """定期檢查這條路：剛好在下一次檢查前一秒發生。"""
    wd.next_probe = clk.now() + recover.PROBE_EVERY
    run(clk, wd, 59)
    close()
    return exit_code(lambda: run(clk, wd, 5))


def by_capture(clk, be, wd, close):
    """截圖失敗這條路。"""
    run(clk, wd, 5)
    close()
    return exit_code(lambda: wd.capture_failed(OSError("截不到")))


ROUTES = (("定期檢查", by_tick), ("截圖失敗", by_capture))


def t_user_closed():
    for name, route in ROUTES:
        for lag, what in ((0, "被人關掉"), (4, "剛關掉、紀錄晚 4 秒才寫到")):
            clk, be, logs, wd = make()
            code = route(clk, be, wd, lambda: be.user_close(lag))
            check(f"{what}（{name}）：停掉腳本、不重開", stopped(code, logs) and not seq(be) and wd.n_ld == 0)


def t_abnormal_end():
    for name, route in ROUTES:
        clk, be, logs, wd = make()

        def die():
            be.running = be.alive = False      # 當掉、被強制結束：紀錄裡沒有關機
        code = route(clk, be, wd, die)
        check(f"不正常結束（{name}）：只 launch、不 quit", code is None and seq(be) == ["launch"] and wd.n_ld == 1)


def t_log_unreadable():
    for name, route in ROUTES:
        clk, be, logs, wd = make(lambda be: setattr(be, "readable", False))
        code = route(clk, be, wd, be.user_close)
        check(f"紀錄檔讀不到（{name}）：照舊重開", code is None and seq(be) == ["launch"] and wd.n_ld == 1)


def t_own_quit():
    clk, be, logs, wd = make()
    be.launch_works = False
    code = exit_code(lambda: wd.restart_ld("測試"))
    check("自己關掉後每次都開不起來：不算被人關", code is None and be.calls.count("launch") == 3 and wd.n_ld == 1
          and any("都沒成功" in m for m in logs))
    code = exit_code(lambda: run(clk, wd, 65, battle=False))
    check("下次定期檢查再重開，不停掉腳本", code is None and wd.n_ld == 2 and be.calls.count("launch") == 6)

    clk, be, logs, wd = make()
    be.log_lag, be.booted_after = 6.0, 10.0
    code = exit_code(lambda: wd.restart_ld("測試"))
    check("新紀錄晚 6 秒才出現（中間讀到自己關掉的舊紀錄）：正常完成重開", code is None and seq(be) == ["quit", "launch"]
          and wd.n_ld == 1 and any("遊戲已在前景" in m for m in logs))


def t_closed_after_restart():
    clk, be, logs, wd = make()
    wd.restart_ld("測試")
    code = by_capture(clk, be, wd, be.user_close)
    check("自己重開成功後使用者再關掉：停", stopped(code, logs) and seq(be) == ["quit", "launch"] and wd.n_ld == 1)


def t_closed_while_starting():
    clk, be, logs, wd = make()

    def booted():
        be.user_close()              # 開機途中被關掉
        return False
    be.booted = booted
    code = exit_code(lambda: wd.restart_ld("測試"))
    check("開機途中被人關掉：停，launch 只有一次", stopped(code, logs) and seq(be) == ["quit", "launch"] and wd.n_ld == 1)

    clk, be, logs, wd = make()
    be.front = False
    be.shell = lambda cmd: be.user_close()     # 叫遊戲途中被關掉
    code = exit_code(lambda: wd.restart_ld("測試"))
    check("叫遊戲途中被人關掉：停，launch 只有一次", stopped(code, logs) and seq(be) == ["quit", "launch"] and wd.n_ld == 1
          and any("雷電開機完成" in m for m in logs))


def t_closed_before_start():
    def off(be):
        be.running = be.alive = False
        be._write(True)
    for name, route in ROUTES:
        clk, be, logs, wd = make(off)
        code = route(clk, be, wd, lambda: None)
        check(f"腳本開始前就關著（{name}）：照舊幫忙打開", code is None and seq(be) == ["launch"] and wd.n_ld == 1)
        code = route(clk, be, wd, be.user_close)
        check(f"打開後使用者再關掉（{name}）：停", stopped(code, logs) and seq(be) == ["launch"])


def t_closed_at_limit():
    clk, be, logs, wd = make()
    for _ in range(3):
        wd.restart_ld("測試")
        clk.t += 600
    check("到上限：第 4 次不執行", wd.restart_ld("測試") is False and wd.n_ld == 3)
    before = seq(be)
    be.user_close()
    code = exit_code(lambda: wd.capture_failed(OSError("截不到")))
    check("一小時內已重開 3 次時使用者關掉：也要停", stopped(code, logs) and seq(be) == before)


def t_closed_window_frozen():
    clk, be, logs, wd = make()
    run(clk, wd, 5)
    be.alive = False
    be._write(True)                  # 視窗還在、畫面凍結，紀錄顯示已經被關掉
    code = exit_code(lambda: run(clk, wd, 35, frozen=True))
    check("畫面凍結、adb 沒回應、紀錄是被人關掉：停，不 quit、不 launch", stopped(code, logs) and not seq(be) and wd.n_ld == 0)


def t_shut_down():
    import ld_disk as D
    run_ = "00:00:05.100000 Console: Machine state changed to 'Running'\n"
    stopping = "00:35:37.836436 Console: Machine state changed to 'Stopping'\n"
    off = ("00:35:39.000797 Console: Machine state changed to 'PoweredOff'\n"
           "00:35:39.483127 VBoxHeadless: exiting\n")
    check("關機紀錄：正常關掉", D.shut_down(run_ + stopping + off) is True)
    check("關機紀錄：只寫到 Stopping", D.shut_down(run_ + stopping) is True)
    check("關機紀錄：還在跑", D.shut_down(run_) is False)
    check("關機紀錄：安卓當機重開過但沒關", D.shut_down(run_ + "00:10:00.000000 Reset initiated by ACPI\n") is False)
    check("關機紀錄：開機失敗不算", D.shut_down("00:00:01.000000 Console: Machine state changed to 'PoweredOff'\n"
                                          "00:00:01.100000 Power up failed (vrc=VERR_X, rc=E_FAIL (0X80004005))\n") is False)
    check("關機紀錄：虛擬機服務掛掉不算", D.shut_down(run_ + stopping + "00:35:39.483127 VBoxHeadless: VBoxSVC became "
                                             "unavailable, exiting.\n") is False)
    check("關機紀錄：空字串", D.shut_down("") is False)


def t_boot_log():
    import tempfile
    import core as c
    old = c.LDCONSOLE
    with tempfile.TemporaryDirectory() as td:
        try:
            c.LDCONSOLE = os.path.join(td, "ldconsole.exe")
            d = os.path.join(td, "vms", f"leidian{c.LD_INDEX}", "Logs")
            os.makedirs(d)
            path = os.path.join(d, "VBox.log")
            be = recover.Backend()
            check("boot_log：檔案不存在", be.boot_log() == ("", False))
            head = VBOX_LOG.format(h=3, m=0)
            boot = "2026-12-22T03:00:00.123456700Z"
            for extra, off, name in (("00:00:05.1 Console: Machine state changed to 'Running'\n", False, "還在跑"),
                                     ("00:35:37.8 Console: Machine state changed to 'Stopping'\n"
                                      "00:35:39.0 Console: Machine state changed to 'PoweredOff'\n", True, "正常關掉")):
                with open(path, "w", encoding="utf-8") as f:
                    f.write(head + extra)
                check(f"boot_log：{name}", be.boot_log() == (boot, off))
        finally:
            c.LDCONSOLE = old


# 子程式：跑真的主程式 run_forever()＋真的 Watchdog／Backend，雷電換成暫存資料夾裡的假 ldconsole.bat 和虛擬機紀錄
CHILD = r"""
import importlib, os, subprocess, sys
import numpy as np
import core as c, ld_disk, recover
name, root = sys.argv[1], sys.argv[2]
del sys.argv[1:]

def boom(*a, **k):
    raise OSError("假的：adb 沒開")
c.LDCONSOLE = os.path.join(root, "ldconsole.bat")
c.ADB = os.path.join(root, "no_adb.exe")
c._service = boom
ld_disk.ensure = lambda: (True, "")
import bot
mod = importlib.import_module(name)
for m in (bot, mod):
    for f in ("_tee_log", "_prune_files", "_prune_logs"):
        if hasattr(m, f):
            setattr(m, f, lambda: None)
    if hasattr(m, "RECORD_BLACKBOX"):
        m.RECORD_BLACKBOX = False
bot.tune_priority = lambda: ""
log_path = os.path.join(root, "vms", f"leidian{c.LD_INDEX}", "Logs", "VBox.log")

def put(path, text, mode="w"):
    with open(path, mode, encoding="utf-8") as f:
        f.write(text)

def close():
    put(os.path.join(root, "state.txt"), "stop")
    put(log_path, "00:35:37.8 Console: Machine state changed to 'Stopping'\n"
                  "00:35:39.0 Console: Machine state changed to 'PoweredOff'\n", "a")

def start(mode):
    put(os.path.join(root, "state.txt"), "running")
    put(log_path, "00:00:00.004 Log opened 2026-12-23T0%d:00:00.000000000Z\n" % mode)
    bot.WD = None
    if mod is not bot:
        mod._WD = None
    n = [0]

    def shot():
        n[0] += 1
        if n[0] > 12:
            raise KeyboardInterrupt       # 保險：沒停下來就別一直跑
        if mode == 1 and n[0] > 3:
            close()
            raise OSError("截不到")
        if mode == 2 and n[0] == 2:
            close()
        return np.zeros((960, 540, 3), np.uint8)

    def tap(x, y):
        close()
        raise subprocess.CalledProcessError(1, "adb")
    c.screencap = shot
    recover.PROBE_EVERY = 0.0 if mode == 2 else 60.0
    bot.popup_ok = (lambda img: True) if mode == 3 else (lambda img: False)
    c.tap = tap
    print("=== 關法 %d" % mode, flush=True)
    mod.run_forever()

for mode in (1, 2):
    try:
        start(mode)
    except SystemExit as e:
        print("關法 %d 代碼 %s" % (mode, e.code), flush=True)
start(3)
"""


def t_mains_exit():
    import subprocess
    import tempfile
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    procs = []
    with tempfile.TemporaryDirectory() as td:
        # 三支同時跑，編號要分開（同一個編號會互相擋）；都是不存在的編號
        for name, deck, idx in (("bot", "月劍魂", "96"), ("juniu", "巨扭", "95"), ("daozhuan", "倒轉殺（第二台）", "94")):
            d = os.path.join(td, name)
            os.makedirs(os.path.join(d, "vms", "leidian" + idx, "Logs"))
            with open(os.path.join(d, "ldconsole.bat"), "w", encoding="ascii", newline="\r\n") as f:
                f.write('@echo off\necho %*>>"%~dp0calls.txt"\nif "%1"=="isrunning" type "%~dp0state.txt"\n')
            env = dict(os.environ, RDBOT_LD_INDEX=idx, RDBOT_DECK=deck, PYTHONIOENCODING="utf-8")
            env.pop("RDBOT_DEVICE", None)
            procs.append((name, d, subprocess.Popen([sys.executable, "-X", "utf8", "-c", CHILD, name, d], cwd=root, env=env,
                                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT)))
        try:
            for name, d, p in procs:
                out = p.communicate(timeout=60)[0].decode("utf-8", "replace")
                calls = ""
                if os.path.exists(os.path.join(d, "calls.txt")):
                    with open(os.path.join(d, "calls.txt"), encoding="utf-8", errors="replace") as f:
                        calls = f.read()
                ok = (p.returncode == 4 and "關法 1 代碼 4" in out and "關法 2 代碼 4" in out
                      and out.count("模擬器被關掉了：停止腳本") == 3 and "Traceback" not in out
                      and "isrunning" in calls and "launch" not in calls and "quit" not in calls)
                if not ok:
                    print(f"代碼 {p.returncode}\n{out}\n{calls}")
                check(f"{name} 主程式：三種關法都結束（代碼 4）、不 launch", ok)
        finally:
            for _, _, p in procs:
                if p.poll() is None:
                    p.kill()
                    p.wait()


def t_trial():
    import contextlib
    import io
    import subprocess
    import tempfile
    import time
    import core as c
    import restart_practice
    import trial

    class Child:
        def __init__(self, rc, after_wait=None):
            self.returncode, self.after_wait, self.terminated = rc, after_wait, False

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            if self.after_wait is None:
                raise subprocess.TimeoutExpired("假子程式", timeout)
            self.returncode = self.after_wait

        def terminate(self):
            self.terminated = True

    class NoClassifier:
        def __init__(self, **k):
            pass

    old = (trial._spawn, trial.Classifier, c.claim, c.screencap, c.force_layout, c.app_dir, time.sleep,
           restart_practice.screen_state, sys.argv)
    shots, spawned = [], []
    with tempfile.TemporaryDirectory() as td:
        def shot():
            shots.append(1)
            if len(shots) > 1:          # 開始時那張之後都截不到
                raise OSError("截不到")
            return np.zeros((960, 540, 3), np.uint8)

        def go(child):
            shots.clear()
            spawned.clear()

            def spawn(*a):
                spawned.append(a)
                return child
            trial._spawn = spawn
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                try:
                    trial.main()
                    result = None
                except SystemExit as e:
                    result = e.code
                except OSError as e:
                    result = str(e)
            return result, out.getvalue()
        try:
            trial.Classifier = NoClassifier
            c.claim, c.screencap, c.force_layout, c.app_dir = lambda keep=True: None, shot, lambda m: None, lambda: td
            time.sleep = lambda s: None
            restart_practice.screen_state = lambda img: "coop"
            sys.argv = ["trial.py", "300"]
            r, out = go(Child(4))
            check("trial：子程式代碼 4 不重開、以 4 結束、有印原因", r == 4 and len(spawned) == 1
                  and "模擬器被關掉了：停止測試" in out, f"{r} {len(spawned)}")
            r, out = go(Child(None, after_wait=4))
            check("trial：截圖失敗、子程式隨後以 4 結束：一樣停", r == 4 and len(spawned) == 1
                  and "模擬器被關掉了：停止測試" in out, f"{r}")
            child = Child(None)
            r, out = go(child)
            check("trial：截圖失敗、子程式還在跑：照舊丟原本的例外", r == "截不到" and child.terminated
                  and "停止測試" not in out, f"{r}")
        finally:
            (trial._spawn, trial.Classifier, c.claim, c.screencap, c.force_layout, c.app_dir, time.sleep,
             restart_practice.screen_state, sys.argv) = old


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


def seq(be):
    return [x for x in be.calls if x in ("quit", "launch")]


def t_adb_stale_name():
    clk, be, logs, wd = make()
    be.stale = True
    run(clk, wd, 200, battle=False)
    check("adb 連線名稱過期、模擬器正常：重連就好，不重開雷電", wd.n_ld == 0 and wd.n_adb == 0 and be.calls.count("connect") == 1)
    be.stale, be.moving = True, True
    run(clk, wd, 25, frozen=True)
    check("畫面凍結時遇到過期名稱：也是重連後再判斷", wd.n_ld == 0 and wd.n_cap == 1)


def t_guest_crash_running():
    clk, be, logs, wd = make()
    run(clk, wd, 30)
    be.resets = 1                          # 安卓當機重開：adb 還有回應、視窗也還有圖
    run(clk, wd, 65, battle=False)
    check("執行中安卓當機（adb 還有回應）：一分鐘內重開雷電", wd.n_ld == 1 and seq(be) == ["quit", "launch"]
          and any("安卓當機" in x for x in logs))
    n = len(be.calls)
    run(clk, wd, 200)
    check("重開後恢復正常：不再重開", wd.n_ld == 1 and "quit" not in be.calls[n:])


def t_guest_crash_frozen():
    clk, be, logs, wd = make()
    run(clk, wd, 5)
    be.resets, be.moving = 1, None         # 當機後畫面卡死、adb 截不到圖
    run(clk, wd, 25, frozen=True)
    check("對戰中當機、畫面凍結：20 秒就重開雷電，不等 adb 截圖", wd.n_ld == 1 and "adb_moving" not in be.calls)


def t_guest_reset_before_start():
    clk = Clock()
    be = FakeBackend(clk)
    be.resets = 2                          # bot 啟動前就重置過、現在正常
    wd = recover.Watchdog(log=lambda m: None, backend=be, clock=clk.now, sleep=clk.sleep)
    run(clk, wd, 130)
    check("bot 啟動前的重置不算", wd.n_ld == 0)
    be.resets = 0                          # 使用者自己重開雷電：紀錄換新檔
    run(clk, wd, 65)
    be.resets = 1
    run(clk, wd, 65)
    check("使用者自己重開後再當機：照樣抓得到", wd.n_ld == 1)


def t_crash_after_boot():
    for sec, name in ((0, "開機途中"), (5, "開機完成後 5 秒"), (20, "叫遊戲時")):
        clk, be, logs, wd = make()
        be.crash_after = [sec]
        be.front = True
        wd.restart_ld("測試")
        check(f"{name}安卓當機：關掉再開一次就好", seq(be) == ["quit", "launch"] * 2 and wd.n_ld == 1
              and any("第 2 次" in x for x in logs) and logs[-2].endswith("遊戲已在前景"))


def t_crash_while_booting():
    clk, be, logs, wd = make()
    be.crash_after = [8]
    be.booted = lambda: be.calls.count("launch") >= 2      # 第 1 次開到一半當機，永遠開不好
    t0 = clk.now()
    wd.restart_ld("測試")
    check("開機途中當機：馬上關掉重開，不等滿 2 分鐘", seq(be) == ["quit", "launch"] * 2 and clk.now() - t0 < 90)


def t_game_never_front():
    clk, be, logs, wd = make()
    be.game_in_front = lambda strict=False: be.calls.count("launch") >= 2
    wd.restart_ld("測試")
    check("開機後叫不起遊戲：關掉雷電再開（以前會放著空轉）", seq(be) == ["quit", "launch"] * 2
          and any("叫不起遊戲" in x for x in logs) and any("遊戲已在前景" in x for x in logs))


def t_boot_always_crash():
    clk, be, logs, wd = make()
    be.crash_after = [5] * 99
    wd.restart_ld("測試")
    check("每次開機都當機：試 3 次就停", be.calls.count("launch") == 3 and any("都沒成功" in x for x in logs))
    run(clk, wd, 65, battle=False)
    check("之後定期檢查會再處理", wd.n_ld == 2)
    run(clk, wd, 500, battle=False)
    check("但一小時最多 3 輪，超過就不再動", wd.n_ld == 3 and any("不再處理" in x for x in logs))


def t_async_warning():
    clk = Clock()
    be = FakeBackend(clk)
    logs = []
    be.async_disk = True
    recover.Watchdog(log=logs.append, backend=be, clock=clk.now, sleep=clk.sleep)
    check("啟動時雷電還在用舊磁碟模式：提醒，不擅自重開", any("舊的磁碟模式" in x for x in logs) and not seq(be)
          and "fix_disk" in be.calls)


VBOX_LOG = """00:00:00.004 VirtualBox VM 6.1.34 r2905292600 win.amd64 release log
00:00:00.004 Log opened 2026-12-22T0{h}:00:00.123456700Z
00:00:00.067 [/Devices/virtio-scsi/0/LUN#0/AttachedDriver/Config/] (level 6)
00:00:00.067   BlockCache <integer> = 0x000000000000000{m} ({m})
00:00:00.067   UseNewIo   <integer> = 0x000000000000000{m} ({m})
00:00:00.067   UseNewIo   <integer> = 0x000000000000000{m} ({m})
"""


def t_ld_disk():
    import subprocess
    import tempfile
    import ld_disk as D
    log = VBOX_LOG.format(h=1, m=1)
    check("紀錄：看得出非同步模式", D.is_async(log) is True and D.is_async(VBOX_LOG.format(h=1, m=0)) is False
          and D.is_async("") is None)
    log += "00:00:26.1 PIIX3 ATA\n00:00:26.5 Reset initiated by ACPI\n"
    check("紀錄：數得出安卓重開次數", D.guest_resets(log) == 1 and D.guest_resets("") == 0)

    be, old_read = recover.Backend(), D.read_log
    try:
        D.read_log = lambda: log
        check("平時：重置照算", be.guest_resets() == 1)
        be._old_log = D.log_id(log)
        check("剛開機、新紀錄還沒產生：不把上一次的重置算進來", be.guest_resets() == 0)
        D.read_log = lambda: VBOX_LOG.format(h=2, m=0) + "00:00:16.6 Reset initiated by ACPI\n"
        check("新紀錄產生後：重置照算", be.guest_resets() == 1)
    finally:
        D.read_log = old_read

    # 假的虛擬機服務：啟動時讀設定檔、之後只改記憶體、自己從不寫檔（雷電改過的行為）
    import xml.etree.ElementTree as ET
    old_run, old_xml = subprocess.run, D.GLOBAL_XML
    svc = {"mem": None, "set": 0}

    def fake(cmd, **k):
        if svc["mem"] is None:             # 服務沒在跑：被帶起來、讀設定檔（格式壞掉會直接出錯）
            root = ET.parse(D.GLOBAL_XML).getroot() if os.path.exists(D.GLOBAL_XML) else ()
            svc["mem"] = {e.get("name"): e.get("value") for e in (root.iter() if len(root) else ())
                          if e.tag.endswith("ExtraDataItem")}
        out = ""
        if cmd[1] == "getextradata":
            out = "".join(f"Key: {a}, Value: {b}\r\n" for a, b in svc["mem"].items())
        else:
            svc["set"] += 1
            svc["mem"].pop(cmd[3], None) if len(cmd) < 5 else svc["mem"].__setitem__(cmd[3], cmd[4])

        class R:
            stdout = out.encode()
        return R

    def restart_service():
        svc["mem"] = None
    with tempfile.TemporaryDirectory() as td:
        try:
            D.GLOBAL_XML = os.path.join(td, "VirtualBox.xml")
            subprocess.run = fake
            fake(["", "getextradata"])     # 雷電開著、服務早就在跑，還沒有設定檔
            ok, msg = D.ensure()
            check("雷電開著時第一次設定：檔案與服務都設好、有說明", ok and "同步讀寫" in msg and D.file_ok()
                  and not D.live_missing() and svc["set"] == 6)
            check("已設好：不再改任何東西、不說話", D.ensure() == (True, "") and svc["set"] == 6)
            restart_service()
            check("電腦重開機：服務從設定檔讀回來", not D.live_missing() and svc["set"] == 6)
            os.remove(D.GLOBAL_XML)
            check("設定檔被刪掉：補回來", D.ensure()[0] and D.file_ok())
            os.remove(D.GLOBAL_XML)
            restart_service()
            check("服務沒在跑、也沒有設定檔：寫檔後服務直接讀到", D.ensure()[0] and svc["set"] == 6)
            with open(D.GLOBAL_XML, encoding="utf-8") as f:
                s = f.read()
            with open(D.GLOBAL_XML, "w", encoding="utf-8") as f:
                f.write(s.replace("    <ExtraData>\n", '    <ExtraData>\n      <ExtraDataItem name="GUI/Other" value="x"/>\n')
                        .replace('UseNewIo" value="0"', 'UseNewIo" value="1"'))
            restart_service()
            check("設定檔有別人的內容、值又被改掉：只改自己的六項", D.ensure()[0] and D.file_ok()
                  and not D.live_missing() and svc["mem"].get("GUI/Other") == "x"
                  and D._read_xml().count("virtio-scsi") == 6)
            D.remove()
            check("還原：六項都拿掉、別人的留著", len(D.live_missing()) == 6 and "virtio-scsi" not in D._read_xml()
                  and "GUI/Other" in D._read_xml())
            restart_service()
            check("還原後的設定檔仍是正確格式", len(D.live_missing()) == 6)
            with open(D.GLOBAL_XML, "w", encoding="utf-8") as f:
                f.write("<VirtualBox/>")
            check("看不懂的設定檔：不亂改、回報失敗", D.ensure()[0] is False and D._read_xml() == "<VirtualBox/>")
            os.remove(D.GLOBAL_XML)

            def boom(*a, **k):
                raise FileNotFoundError("VBoxManage")
            subprocess.run = boom
            check("找不到 VBoxManage：回報失敗、不丟例外", D.ensure()[0] is False)
        finally:
            subprocess.run, D.GLOBAL_XML = old_run, old_xml


class FakePhone:
    """假手機，照 2026-12-22 實機行為：monkey 只服務一個客戶端，客戶端走了它還占著 port；
    這時再開一個會因為 port 被占而結束，連過去的客戶端也只會讓舊的當掉。"""

    def __init__(self):
        self.mon = None                 # 占著 port 的 monkey：None、"new"（還沒人連過）、"used"
        self.online = {"emulator-5556"}
        self.got = []                   # 真的送到的指令

    def connect(self, addr, timeout=None):
        return FakeSock(self, addr[1] == 5037)

    def shell(self, cmd):
        m = re.search(r"pkill -f '([^']+)'", cmd)
        if m and re.search(m[1], cmd):
            return                      # 比對到自己這行指令：連自己一起關掉
        if m and re.search(m[1], "com.android.commands.monkey"):
            self.mon = None
        if "monkey --port" in cmd and self.mon is None:
            self.mon = "new"


class FakeSock:
    def __init__(self, phone, is_adb):
        self.phone, self.out = phone, b""
        self.ok = not is_adb and phone.mon == "new"
        if not is_adb:
            phone.mon = "used" if self.ok else None

    def sendall(self, b):
        msg = b[4:].decode()
        if msg.startswith("host:transport:"):
            self.out += b"OKAY" if msg[15:] in self.phone.online else b"FAIL"
        else:
            self.phone.shell(msg)
            self.out += b"OKAY"

    def recv(self, n):
        r, self.out = self.out[:n], self.out[n:]
        return r

    def makefile(self, mode):
        return self

    def write(self, s):
        if self.ok:
            self.phone.got.append(s.strip())

    def flush(self):
        pass

    def readline(self):
        return "OK\n" if self.ok else ""

    def close(self):
        pass


def t_monkey_leftover():
    """bot 被停掉再開（或觸控連線斷掉重連）：手機上留著上一個 monkey，第一次觸控還是要馬上成功。"""
    import core as c
    clk, phone, shells = Clock(), FakePhone(), []
    clk.time = clk.now
    old = c.socket, c.time, c.adb, c.reconnect, c.shell, c.DEVICE, c._MONKEY
    c.socket = type("S", (), {"create_connection": staticmethod(phone.connect)})
    c.time, c.adb, c.shell = clk, (lambda *a, **k: ""), shells.append

    def reconnect():
        c.DEVICE = "emulator-5556"
    c.reconnect = reconnect
    try:
        for name, dev in (("第一次開", "emulator-5556"), ("停掉重開", "emulator-5556"), ("停掉重開、連線名稱又過期", "127.0.0.1:5557")):
            c.DEVICE, c._MONKEY, t0 = dev, c._Monkey(), clk.t
            c.tap(11, 22)
            check(f"{name}：第一次觸控就走快速通道、不到 1 秒", not shells and phone.got[-1] == "tap 11 22" and clk.t - t0 < 1.0)
        c._MONKEY.close()
        t0 = clk.t
        c.release()
        check("連線斷掉後補放開：馬上重連送出", not shells and phone.got[-1] == "touch up 515 700" and clk.t - t0 < 1.0)
        c._MONKEY.dead_until = clk.t + 30
        c.release()
        check("快速通道不能用時補放開：改點空白處", shells == ["input tap 515 700"])
    finally:
        c.socket, c.time, c.adb, c.reconnect, c.shell, c.DEVICE, c._MONKEY = old


def t_priority():
    """bot 不可以排在別的程式後面：2026-12-23 電腦滿載時 bot 停了 10.7 秒，漏怪輸掉。"""
    import psutil
    import bot as B
    me = psutil.Process()
    old = me.nice()
    try:
        msg = B.tune_priority()
        check("bot 的優先權高於標準", me.nice() == psutil.ABOVE_NORMAL_PRIORITY_CLASS and "高於標準" in msg)
        check("套過一次就不再重套", B.tune_priority() == "")
    finally:
        me.nice(old)


def t_claim():
    """一台模擬器同時只能有一支腳本。用 97 這個不存在的編號，不影響正在跑的 bot。"""
    import subprocess
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ, RDBOT_LD_INDEX="97", PYTHONIOENCODING="utf-8")

    def run_py(code, env=env, wait=True):
        p = subprocess.Popen([sys.executable, "-X", "utf8", "-c", "import core as c; " + code], cwd=root, env=env,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        return (p, p.communicate(timeout=30)[0].decode("utf-8", "replace")) if wait else (p, p.stdout.readline())
    first, _ = run_py("c.claim(); c.claim(); print('ok', flush=True); input()", wait=False)      # 同一支再占一次（出錯重來）沒關係
    try:
        p, out = run_py("c.claim(); print('搶到了')")
        check("第二支腳本不能操作同一台：說明原因、代碼 3", p.returncode == 3 and "另一支腳本" in out and "搶到了" not in out)
        check("只檢查也一樣會擋", run_py("c.claim(keep=False)")[0].returncode == 3)
        check("另一台不受影響", run_py("c.claim()", dict(env, RDBOT_LD_INDEX="98"))[0].returncode == 0)
    finally:
        first.communicate(b"\n", timeout=30)
    p, out = run_py("c.claim(keep=False); import subprocess, sys; "
                    "print(subprocess.run([sys.executable, '-c', 'import core as c; c.claim()']).returncode)")
    check("前一支結束就放掉；只檢查不占著，子程式照樣能占", p.returncode == 0 and out.strip().endswith("0"))


def t_loop_gap():
    import contextlib
    import io
    import bot as B
    g, out = B.LoopGap(), io.StringIO()
    with contextlib.redirect_stdout(out):
        for t, battle in ((0, False), (60, True), (60.5, True), (62.55, True), (73.25, True), (73.35, False), (200, False), (260, True), (260.4, True)):
            g.tick(t, battle)
    check("對戰中停 10.7 秒記一次；大廳的空檔、閒著時隔的 2 秒不算", g.n == 1 and abs(g.worst - 10.7) < 1e-6 and out.getvalue().count("停頓") == 1)


if __name__ == "__main__":
    for f in (t_priority, t_loop_gap, t_claim, t_monkey_leftover, t_freeze_adb_alive, t_freeze_adb_dead, t_adb_three_fails, t_limit,
              t_away, t_no_false_freeze, t_freeze_capture_stuck, t_freeze_adb_moving_none, t_launch_retry, t_boot_stuck,
              t_mem_restart_outside_battle, t_mem_below_limit, t_mem_no_base_before_battle,
              t_defer_slow_in_critical, t_strict_game_in_front, t_ld_running_glitch_guard,
              t_adb_stale_name, t_guest_crash_running, t_guest_crash_frozen, t_guest_reset_before_start, t_crash_after_boot, t_crash_while_booting,
              t_game_never_front, t_boot_always_crash, t_async_warning, t_ld_disk,
              t_user_closed, t_abnormal_end, t_log_unreadable, t_own_quit, t_closed_after_restart, t_closed_while_starting,
              t_closed_before_start, t_closed_at_limit, t_closed_window_frozen, t_shut_down, t_boot_log, t_trial,
              t_mains_exit):
        f()
    print("全部通過")
