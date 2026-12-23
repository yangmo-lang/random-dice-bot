"""斷線／當機恢復：主迴圈每輪呼叫 Watchdog.tick(img, in_battle_now)。

偵測：
1. 畫面凍結：對戰中畫面一定有動畫。縮小圖雜湊連續 FREEZE_SEC 秒完全不變 → 探測 adb：
   有回應：再用 adb 隔 1 秒截兩張，有變 = 只是視窗擷取卡住（重抓視窗）、沒變 = 遊戲當住（force-stop 再叫起）；
   沒回應 = 重開雷電。
2. adb 探測：每 PROBE_EVERY 秒 `echo ok`，沒回應先重連再試，連續 PROBE_FAILS 次失敗 → 重開雷電。
   （視窗擷取在 Android 當掉時照樣有圖，不能只靠截圖成敗判斷。）
3. 雷電沒在跑 → 看虛擬機紀錄：被人關掉的就停掉腳本、不重開（EmulatorClosed）；當機、被強制結束、看不出來 → 啟動雷電。
   腳本自己關的、腳本開始前就關著的不算被人關掉。
4. 遊戲不在前景超過 AWAY_SEC 秒 → 叫回遊戲。
5. 雷電記憶體比基準多 MEM_LIMIT_MB → 不在對戰時重開雷電。
6. 安卓核心當機後自己重開（虛擬機紀錄多一次重置）→ 重開雷電：這時畫面多半卡死，adb 卻還有回應，前面幾項都查不到。
   根本原因是雷電預設的磁碟讀寫模式，ld_disk.py 會改掉；這項是保險。
重開雷電時，開機途中或開機後又當機、或叫不起遊戲，都算這次開機失敗：關掉、等 QUIT_WAIT 秒再開，最多試 BOOT_TRIES 次。
限制：1 小時內最多重開雷電 MAX_RESTARTS 次，超過只記 log、每 10 分鐘再檢查。
"""
import json
import os
import subprocess
import time

import core as c
import ld_disk

LD_AUTO_RESTART = True
FREEZE_SEC = 20.0        # 對戰中畫面完全不變幾秒算凍結（縮短為 20 秒更早發現模擬器當機）
PROBE_EVERY = 60.0       # adb 探測間隔
PROBE_TIMEOUT = 5.0
PROBE_FAILS = 3          # 連續幾次失敗就重開雷電
AWAY_SEC = 60.0          # 遊戲不在前景幾秒就叫回
FRONT_EVERY = 30.0       # 離開對戰畫面時多久查一次前景
MAX_RESTARTS = 3         # 每小時最多重開雷電幾次
RESTART_WINDOW = 3600.0
LIMIT_RECHECK = 600.0    # 超過上限後多久再檢查
# 5. 雷電記憶體過高 → 不在對戰時重開雷電（使用者 2026-12-18：門檻比基準多 1.5 GB）
MEM_RESTART = True
MEM_LIMIT_MB = 1536.0    # 比基準多這麼多就要重開
MEM_EVERY = 60.0         # 多久量一次
MEM_BASE_AFTER = 180.0   # 啟動／重開雷電後，對戰中滿這麼久才記基準（剛開機、載入中記憶體偏低）
MEM_IDLE_SEC = 30.0      # 記憶體過高時，要連續不在對戰這麼久（比賽結束、大廳）才重開，不中斷比賽
QUIT_WAIT = 15.0         # 關掉後等幾秒再開（使用者 2026-12-22：打不開就關機等 15 秒再開）
BOOT_TIMEOUT = 120.0     # 開機超過這麼久 = 卡死（2026-12-22 實測停在 94%／「正在啟動」，正常約 25–75 秒）
BOOT_TRIES = 3           # 卡死就關掉重開，總共試幾次
BOOT_POLL = 3.0
AFTER_BOOT_WAIT = 10.0
LAUNCH_RETRY = 15.0      # 開機後叫遊戲：每幾秒確認一次有沒有進前景
LAUNCH_TIMEOUT = 120.0
CLOSE_WAIT = 10.0        # 雷電剛關掉時虛擬機紀錄可能還沒寫到，最多等這麼久再判斷是不是被人關掉的
EXIT_CLOSED = 4          # 模擬器被人關掉而停止時的結束代碼（3 = 已有另一支腳本）；啟動器和 trial.py 靠它認
GAME_PKG = "com.percent.royaldice"
# 叫回遊戲：與點擊桌面圖示相同（MAIN + LAUNCHER，NEW_TASK|RESET_TASK_IF_NEEDED）
LAUNCH = ("am start -a android.intent.action.MAIN -c android.intent.category.LAUNCHER "
          "-f 0x10200000 -n com.percent.royaldice/com.google.firebase.MessagingUnityPlayerActivity")
HASH_EVERY = 0.5         # 畫面凍結雜湊最短檢查間隔（秒）：30 秒凍結門檻不需在 20 FPS 王波下每 50ms 重算雜湊


class EmulatorClosed(SystemExit):
    """模擬器被人關掉了：主程式正常收尾、結束。用 SystemExit 是因為主程式的「出錯就重來」不會接它。"""

    def __init__(self):
        super().__init__(EXIT_CLOSED)


class Backend:
    """真的去碰雷電／adb 的函式都集中在這裡，測試時換成假的。"""

    def __init__(self):
        self._ld_procs = []   # 快取 Ld9BoxHeadless.exe 行程，免得每 60 秒掃描全系統 350 個行程（~500 ms）
        self._old_log = None  # 開機前那份虛擬機紀錄的編號：新紀錄還沒產生時，不要把上一次的重置算進來

    def adb_alive(self, timeout=PROBE_TIMEOUT):
        try:
            return b"ok" in c._service("shell:echo ok", timeout=timeout)
        except (OSError, ValueError):
            return False

    def adb_moving(self):
        """用 adb（不經過視窗）隔 1 秒截兩張，畫面有變 = 遊戲其實在動，是視窗擷取卡住。
        adb 截圖每張會漏雷電約 2.3 MB，只在疑似凍結時用兩張。截不到回 None。"""
        try:
            a = c.screencap_raw()[::8, ::8]
            time.sleep(1.0)
            b = c.screencap_raw()[::8, ::8]
            return bool((a != b).any())
        except (OSError, ValueError):
            return None

    def shell(self, cmd):
        c.shell(cmd)

    def ld_running(self):
        try:
            out = subprocess.run([c.LDCONSOLE, "isrunning", "--index", str(c.LD_INDEX)],
                                 capture_output=True, timeout=15, creationflags=c.NOWIN)
            s = out.stdout.decode("utf-8", "replace").strip().lower()
            if out.returncode != 0 or s not in ("running", "stop"):
                return True      # ldconsole 偶爾回空／錯誤碼：視為仍在跑，絕不戰中誤觸 25 秒重連流程
            if s == "stop" and self.adb_alive(timeout=2):
                return True      # ADB 仍活著代表模擬器其實還在跑（避免 ldconsole 誤報 stop 觸發 25 秒阻塞）
            return s == "running"
        except (OSError, subprocess.SubprocessError):
            return True      # 查不到就當作在跑，免得誤殺

    def _instance_pids(self):
        """從 ldconsole list2 取得目前 LD_INDEX 對應的 (dnplayer_pid, vbox_pid)。"""
        pids = []
        try:
            out = subprocess.run([c.LDCONSOLE, "list2"], capture_output=True, timeout=10,
                                 creationflags=c.NOWIN).stdout.decode("utf-8", "replace")
            for line in out.splitlines():
                f = line.split(",")
                if len(f) >= 7 and f[0].strip() == str(c.LD_INDEX):
                    for col in (5, 6):
                        s = f[col].strip()
                        if s.isdigit() and int(s) > 0:
                            pids.append(int(s))
        except (OSError, subprocess.SubprocessError):
            pass
        return pids

    def ld_quit(self):
        self._ld_procs = []
        pids = self._instance_pids()
        try:
            subprocess.run([c.LDCONSOLE, "quit", "--index", str(c.LD_INDEX)],
                           capture_output=True, timeout=30, creationflags=c.NOWIN)
        except (OSError, subprocess.SubprocessError):
            pass
        # 若 Ld9BoxHeadless 卡在 uCountStall < 100 等強制對話框，ldconsole quit 關不掉 → 補殺該實例殘留 PID
        if pids:
            time.sleep(3.0)
            alive = set(self._instance_pids())
            for pid in pids:
                if pid in alive:
                    try:
                        subprocess.run(["taskkill", "/F", "/PID", str(pid)],
                                       capture_output=True, timeout=10, creationflags=c.NOWIN)
                    except (OSError, subprocess.SubprocessError):
                        pass

    def _fix_ld_window_config(self):
        """雷電 9 透過 ldconsole quit 關機偶爾會把 leidianN.config 的 width/height 寫回 0，導致下次卡在「平板電腦正在啟動...」；
        啟動前自動補回 540x960（UTF-8 無 BOM），確保重開雷電絕不卡死。"""
        cfg_path = os.path.join(os.path.dirname(c.LDCONSOLE), "vms", "config", f"leidian{c.LD_INDEX}.config")
        try:
            with open(cfg_path, encoding="utf-8") as f:
                cfg = json.load(f)
            if not cfg.get("basicSettings.width") or not cfg.get("basicSettings.height"):
                cfg["basicSettings.width"] = 540
                cfg["basicSettings.height"] = 960
                cfg["basicSettings.realWidth"] = 580
                cfg["basicSettings.realHeigh"] = 995
                if not cfg.get("basicSettings.left"):
                    cfg["basicSettings.left"] = 1104 if c.LD_INDEX == 0 else 500
                if not cfg.get("basicSettings.top"):
                    cfg["basicSettings.top"] = 1
                with open(cfg_path, "w", encoding="utf-8", newline="\n") as f:
                    json.dump(cfg, f, indent=4, ensure_ascii=False)
        except (OSError, ValueError):
            pass

    def fix_disk(self):
        """把雷電虛擬磁碟設成不會當機的模式（ld_disk.py）。有事要說才回傳文字。"""
        return ld_disk.ensure()[1]

    def disk_async(self):
        """雷電正在跑，而且這次開機還在用會當機的磁碟模式。"""
        return self.ld_running() and bool(ld_disk.is_async(ld_disk.read_log()))

    def guest_resets(self):
        """這次開機以來安卓自己重開過幾次。"""
        log = ld_disk.read_log()
        return 0 if ld_disk.log_id(log) == self._old_log else ld_disk.guest_resets(log)

    def boot_log(self):
        """最近一次開機的 (編號, 是不是被關掉的)；紀錄讀不到回 ("", False)。"""
        log = ld_disk.read_log()
        boot = ld_disk.log_id(log)
        return boot, bool(boot) and ld_disk.shut_down(log)

    def ld_launch(self):
        self._ld_procs = []
        self._fix_ld_window_config()
        self.fix_disk()
        self._old_log = ld_disk.log_id(ld_disk.read_log())
        # 明確指定一般優先權，雷電不受 bot 自己的優先權影響
        subprocess.run([c.LDCONSOLE, "launch", "--index", str(c.LD_INDEX)], capture_output=True, timeout=60,
                       creationflags=c.NOWIN | getattr(subprocess, "NORMAL_PRIORITY_CLASS", 0))

    def adb_connect(self):
        c.reconnect()

    def booted(self):
        try:
            return c._service("shell:getprop sys.boot_completed", timeout=5).decode(errors="replace").strip() == "1"
        except (OSError, ValueError):
            return False

    def game_in_front(self, strict=False):
        """平時（strict=False）查不到就當作是，免得誤判亂開；重開雷電叫遊戲（strict=True）須真的確認 royaldice 在前景。"""
        try:
            out = c._service("shell:dumpsys window | grep mCurrentFocus").decode("utf-8", "replace")
        except (OSError, ValueError):
            return not strict
        if not out.strip():
            return not strict
        return "royaldice" in out

    def reset_capture(self):
        c.reset_capture()

    def _index_vbox_pid(self):
        """從 ldconsole list2 找出 c.LD_INDEX 對應那台 Ld9BoxHeadless.exe 的 PID（第 7 欄），
        雙開多台雷電時只量測自己那台的記憶體，不受其他模擬器開關影響。"""
        try:
            out = subprocess.run([c.LDCONSOLE, "list2"], capture_output=True, timeout=10,
                                 creationflags=c.NOWIN).stdout.decode("utf-8", "replace")
            for line in out.splitlines():
                f = line.split(",")
                if len(f) > 6 and f[0].strip() == str(c.LD_INDEX) and f[6].strip().isdigit():
                    pid = int(f[6])
                    if pid > 0:
                        return pid
        except (OSError, subprocess.SubprocessError, ValueError):
            pass
        return None

    def ld_mem_mb(self):
        """雷電模擬器主機程序（Ld9BoxHeadless.exe）的私有記憶體（MB）；量不到回 None。"""
        try:
            import psutil
            alive = []
            for p in self._ld_procs:
                try:
                    if p.is_running() and p.name() == "Ld9BoxHeadless.exe":
                        alive.append(p)
                except (psutil.Error, OSError):
                    pass
            if not alive:
                pid = self._index_vbox_pid()
                if pid is not None:
                    try:
                        p = psutil.Process(pid)
                        if p.is_running() and p.name() == "Ld9BoxHeadless.exe":
                            alive = [p]
                    except (psutil.Error, OSError):
                        pass
                if not alive:
                    alive = [p for p in psutil.process_iter(["name"]) if p.info["name"] == "Ld9BoxHeadless.exe"]
            self._ld_procs = alive
            n = 0
            for p in alive:
                try:
                    n += p.memory_info().private
                except (psutil.Error, OSError):
                    pass
            return n / 2**20 if n else None
        except Exception:
            return None


class Watchdog:
    def __init__(self, log=print, backend=None, clock=time.time, sleep=time.sleep):
        self._log = log
        self.b = backend or Backend()
        self.now = clock
        self.sleep = sleep
        t = clock()
        self.last_hash = None
        self.last_hash_at = 0.0
        self.last_change = t
        self.battle_at_change = False
        self.next_probe = t + PROBE_EVERY
        self.fails = 0
        self.away_since = None
        self.next_front = 0.0
        self.restarts = []          # 重開雷電的時間
        self.limit_until = 0.0
        self.limit_logged = False
        self.n_ld = self.n_game = self.n_adb = self.n_cap = self.n_mem = 0
        self.mem_base = None        # 雷電記憶體基準（MB）
        self.mem_from = t           # 從這時候起算「對戰中滿 MEM_BASE_AFTER 秒才記基準」
        self.next_mem = t + MEM_EVERY
        self.mem_high = False
        self.off_since = None       # 連續不在對戰從什麼時候開始
        self.resets = self.b.guest_resets()   # 安卓自己重開過幾次的基準（bot 啟動前的不算）
        boot, off = self.b.boot_log()
        self.not_user = {boot} if off else set()   # 關掉了但不算被人關的開機編號：腳本開始前就關著的、腳本自己關的
        msg = self.b.fix_disk()
        if msg:
            self.log(msg)
        if self.b.disk_async():
            self.log("這次開機的雷電還在用舊的磁碟模式，可能突然當機卡死：有空時關掉重開一次雷電就會換成新模式"
                     "（關掉時腳本會停，開好再按開始）")

    def log(self, msg):
        self._log(time.strftime("%H:%M:%S") + " " + msg)

    def summary(self):
        base = f"、記憶體基準 {self.mem_base:.0f} MB" if self.mem_base else ""
        return (f"重開雷電 {self.n_ld}（其中記憶體過高 {self.n_mem}）、重開遊戲 {self.n_game}、"
                f"adb 無回應 {self.n_adb}、重抓視窗 {self.n_cap}{base}")

    # ---- 主入口 ----
    def tick(self, img, in_battle_now, defer_slow=False):
        t = self.now()
        if img is None:
            if self.last_hash is not None:
                self.last_hash, self.last_change = None, t
                self.battle_at_change = bool(in_battle_now)
        elif self.last_hash is None or t - self.last_hash_at >= HASH_EVERY:
            self.last_hash_at = t
            h = hash(img[::8, ::8].tobytes())
            if h != self.last_hash:
                self.last_hash, self.last_change = h, t
                self.battle_at_change = bool(in_battle_now)
        if t < self.limit_until:
            return           # 重開上限：先不處理，等下次檢查
        # 1. 凍結
        if self.battle_at_change and t - self.last_change >= FREEZE_SEC:
            self.log(f"畫面凍結超過 {int(t - self.last_change)} 秒，探測 adb")
            self.last_change = t
            if self._guest_crashed():
                return
            if self._adb_ok():
                moving = self.b.adb_moving()
                if moving is True:
                    # 誤判保護：Android 畫面在動，只是視窗擷取拿到舊圖 → 重抓視窗，不要關遊戲（會掉整場）
                    self.n_cap += 1
                    self.log("adb 截圖畫面有在動：是視窗擷取卡住，重新抓雷電視窗（不關遊戲）")
                    self.b.reset_capture()
                    return
                if moving is None:
                    # adb 截圖暫時失敗無法確認是否當住 → 先重抓視窗，絕不誤殺進行中的對局
                    self.n_cap += 1
                    self.log("adb 截圖失敗，無法確認是否當住：先重抓雷電視窗（不關遊戲）")
                    self.b.reset_capture()
                    return
                self.log("adb 有回應、畫面也不動：遊戲當住，強制關閉後重新叫起")
                self._relaunch_game()
            else:
                self.n_adb += 1
                self.log("adb 無回應：重開雷電")
                self.restart_ld("畫面凍結且 adb 無回應")
            return
        # 5. 離開對戰計時先更新；騎士／等 boss 關鍵期（defer_slow）延後非緊急的慢探測（ldconsole／adb／記憶體）
        self.off_since = None if in_battle_now else (self.off_since or t)
        if defer_slow:
            return
        # 2./3. adb 探測與雷電是否在跑
        if t >= self.next_probe:
            self.next_probe = t + PROBE_EVERY
            if not self.b.ld_running():
                self.stop_if_closed(CLOSE_WAIT)
                self.restart_ld("雷電沒在跑", quit_first=False)
                return
            if self._guest_crashed():
                return
            if self._adb_ok():
                self.fails = 0
            else:
                self.fails += 1
                self.n_adb += 1
                self.log(f"adb 無回應（連續第 {self.fails} 次）")
                if self.fails >= PROBE_FAILS:
                    self.restart_ld(f"adb 連續 {self.fails} 次無回應")
                    return
        # 5. 記憶體
        if MEM_RESTART and self._check_mem(t, in_battle_now):
            return
        # 4. 前景
        if in_battle_now:
            self.away_since = None
        elif t >= self.next_front:
            self.next_front = t + FRONT_EVERY
            if self.b.game_in_front():
                self.away_since = None
            elif self.away_since is None:
                self.away_since = t
            elif t - self.away_since >= AWAY_SEC:
                self.log(f"遊戲不在前景超過 {int(AWAY_SEC)} 秒，重新叫回遊戲")
                try:
                    self.b.shell(LAUNCH)
                except (OSError, subprocess.SubprocessError) as e:
                    self.log(f"叫回遊戲失敗：{e}")
                self.away_since = None

    def _check_mem(self, t, in_battle_now):
        """雷電記憶體比基準多 MEM_LIMIT_MB 就標記；標記後連續不在對戰 MEM_IDLE_SEC 秒才重開。回傳有沒有重開。"""
        if t >= self.next_mem:
            self.next_mem = t + MEM_EVERY
            mb = self.b.ld_mem_mb()
            if mb is not None:
                if self.mem_base is None:
                    if in_battle_now and t - self.mem_from >= MEM_BASE_AFTER:
                        self.mem_base = mb
                        self.log(f"雷電記憶體基準 {mb:.0f} MB（超過 {mb + MEM_LIMIT_MB:.0f} MB 就在比賽外重開）")
                elif mb - self.mem_base > MEM_LIMIT_MB and not self.mem_high:
                    self.mem_high = True
                    self.log(f"雷電記憶體 {mb:.0f} MB，比基準多 {mb - self.mem_base:.0f} MB：等比賽結束（不在對戰）就重開雷電")
        if self.mem_high and self.off_since is not None and t - self.off_since >= MEM_IDLE_SEC:
            if self.restart_ld("記憶體過高"):
                self.n_mem += 1
            return True
        return False

    def capture_failed(self, err):
        """截圖丟例外（雷電關了、adb 斷了）：馬上查一次雷電與 adb，免得主程式一直重來。"""
        self.log(f"截圖失敗：{err}")
        running = self.b.ld_running()
        if not running:
            self.stop_if_closed(CLOSE_WAIT)      # 到了重開次數上限也要停，所以先查
        if running or self.now() < self.limit_until:
            self.sleep(3)
        else:
            self.restart_ld("雷電沒在跑", quit_first=False)

    def stop_if_closed(self, wait=0.0):
        """模擬器被人關掉了就停掉腳本（丟 EmulatorClosed），不要重開；其他情況直接返回，照原本的流程恢復。
        2026-12-23 使用者關了三次，三次都被腳本重開；以前這樣重開也從來沒有接回過對戰。
        wait：剛關掉時紀錄可能還沒寫到，最多等幾秒。"""
        t0 = self.now()
        boot, off = self.b.boot_log()
        while not off and self.now() - t0 < wait:
            self.sleep(1.0)
            boot, off = self.b.boot_log()
        if off and boot not in self.not_user:
            self.log("模擬器被關掉了：停止腳本（虛擬機紀錄是正常關機，也不是腳本自己關的，所以不重開）")
            raise EmulatorClosed()

    def _adb_ok(self):
        """adb 有沒有回應；沒回應就先重連一次再判斷。
        同一台模擬器在 adb 有兩個名稱（127.0.0.1:5557／emulator-5556），哪個活著會變；用到不在線的那個時模擬器其實好好的
        （2026-12-22 實際發生：不在對戰、沒有點擊會觸發重連，探測連錯 3 次就把正常的模擬器重開了）。"""
        if self.b.adb_alive():
            return True
        self.b.adb_connect()
        return self.b.adb_alive()

    def _guest_crashed(self):
        """安卓在 bot 執行期間當機重開過就重開雷電。回傳有沒有當機。"""
        n = self.b.guest_resets()
        if n <= self.resets:
            self.resets = n          # 使用者自己重開過雷電：紀錄換新檔、從 0 算起
            return False
        self.log("安卓當機、自己重開過（之後畫面多半卡死）")
        self.restart_ld("安卓當機")  # 超過重開上限時不更新基準，之後再處理
        return True

    # ---- 動作 ----
    def _relaunch_game(self):
        self.n_game += 1
        try:
            self.b.shell(f"am force-stop {GAME_PKG}")
            self.sleep(2)
            self.b.shell(LAUNCH)
        except (OSError, subprocess.SubprocessError) as e:
            self.log(f"重開遊戲失敗：{e}")
        self.last_change = self.now()
        self.away_since = None

    def _quit(self):
        """自己關掉雷電，並記下這次開機是腳本關的（等完再記，那時紀錄一定還是同一份）。"""
        self.b.ld_quit()
        self.sleep(QUIT_WAIT)
        self.not_user.add(self.b.boot_log()[0])

    def _crashed(self):
        """剛開好的這次安卓有沒有又當機；開到一半又被人關掉就直接停掉腳本。"""
        self.stop_if_closed()
        return self.b.guest_resets() > 0

    def _wait_boot(self):
        """等開機完成。成功回空字串，失敗回原因。"""
        t0 = self.now()
        while True:
            self.b.adb_connect()
            if self._crashed():
                return "開機途中安卓當機"
            if self.b.booted():
                self.log("雷電開機完成")
                return ""
            if self.now() - t0 >= BOOT_TIMEOUT:
                return f"開機超過 {int(BOOT_TIMEOUT)} 秒沒好（卡死）"
            self.sleep(BOOT_POLL)

    def _start_game(self):
        """開機後叫起遊戲，確認進前景且安卓沒有當機。成功回空字串，失敗回原因。"""
        self.sleep(AFTER_BOOT_WAIT)
        self.b.reset_capture()
        # 2026-12-18 實測：開機完成 10 秒後送 LAUNCH 會被吃掉（停在桌面）→ 確認遊戲進前景，沒有就每 15 秒重送，最多 2 分鐘
        t0 = self.now()
        while True:
            if self._crashed():
                return "開機後安卓當機"
            try:
                self.b.shell(LAUNCH)
            except (OSError, subprocess.SubprocessError):
                self.b.adb_connect()
            self.sleep(LAUNCH_RETRY)
            if self._crashed():
                return "開機後安卓當機"
            if self.b.game_in_front(strict=True):
                self.log("遊戲已在前景")
                return ""
            if self.now() - t0 > LAUNCH_TIMEOUT:
                return f"開機後 {int(LAUNCH_TIMEOUT)} 秒叫不起遊戲"
            self.b.adb_connect()

    def restart_ld(self, reason, quit_first=True):
        """重開（或啟動）雷電並等開機、叫起遊戲。回傳是否執行。"""
        self.stop_if_closed()        # 所有會開雷電的路都經過這裡
        t = self.now()
        self.restarts = [x for x in self.restarts if t - x < RESTART_WINDOW]
        if not LD_AUTO_RESTART:
            self.log(f"需要重開雷電（{reason}），但 LD_AUTO_RESTART 關閉，只記錄")
            self.limit_until = t + LIMIT_RECHECK
            return False
        if len(self.restarts) >= MAX_RESTARTS:
            self.log(f"需要重開雷電（{reason}），但 1 小時內已重開 {len(self.restarts)} 次，"
                     f"不再處理，{int(LIMIT_RECHECK // 60)} 分鐘後再檢查")
            self.limit_until = t + LIMIT_RECHECK
            return False
        self.restarts.append(t)
        self.n_ld += 1
        self.log(f"{'重開' if quit_first else '啟動'}雷電（{reason}）")
        try:
            if quit_first:
                self._quit()
            why = ""
            for k in range(BOOT_TRIES):
                if k:
                    self.log(f"{why}：關掉、等 {int(QUIT_WAIT)} 秒再開（第 {k + 1} 次）")
                    self._quit()
                self.b.ld_launch()
                why = self._wait_boot() or self._start_game()
                if not why:
                    break
            else:
                self.log(f"{why}：試了 {BOOT_TRIES} 次都沒成功，之後由定期檢查繼續處理")
        except (OSError, subprocess.SubprocessError) as e:
            self.log(f"重開雷電過程出錯：{e}")
        t = self.now()
        self.last_change = t
        self.last_hash = None
        self.fails = 0
        self.away_since = None
        self.next_probe = t + PROBE_EVERY
        self.mem_base, self.mem_from, self.mem_high = None, t, False   # 重開後重新記基準
        self.off_since = None
        self.resets = 0              # 新的一次開機從 0 算；開機一直失敗時，下次定期檢查會再處理
        self.log("雷電恢復流程結束")
        return True
