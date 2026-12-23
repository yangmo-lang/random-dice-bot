"""巨扭專用主程式（長時間掛機特化）。

用法（跟 bot.py 一樣，只是固定巨扭牌組）：
    python -X utf8 juniu.py              # 開始跑，Ctrl+C 停止
    python -X utf8 juniu.py --dry        # 只辨識盤面並印出，不操作
    python -X utf8 juniu.py --seconds 60
    python -X utf8 juniu.py --practice-sp

跟 bot.py 的差別：重用 bot.py 的辨識與規劃函式（import bot as B），自己寫精簡主迴圈。
- 拿掉巨扭用不到的東西：轉換當增益、養魔劍、轉換調位、版面排完自動停止、--basic。
- 回合／boss／騎士判斷、巨石觸發、召喚、魔劍清錯位、小丑、合成、unstuck、分解、封鎖格、升級、
  健康紀錄的邏輯跟 bot.py 完全一樣。
- 維持期：15 格都排對連續 3 秒就進入，之後不再召喚／合成／小丑／分解，只留巨石觸發與 boss 邏輯，
  升級 10 秒一次、讀盤只讀巨石格（全盤 5 秒一次）；任一格連續 3 張讀到放錯就回排版期。
- 斷線／當機恢復交給 recover.Watchdog（還沒寫好時用空替身）。
- 45 回合後的 boss 前後畫面每秒存一張到 logs/late/（RECORD_LATE），之後拿來校正 45 回合後的辨識。
"""
import os as _os
_os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")   # 多執行緒時 OpenBLAS 偶爾要不到記憶體而當掉
_os.environ.setdefault("RDBOT_DECK", "巨扭")          # 未指定牌組時預設巨扭；支援巨扭／巨扭（旋律）

import argparse
import glob
import os
import queue
import subprocess
import sys
import threading
import time

import numpy as np

import bot as B
import blackbox
import core as c
import vision
from vision import Classifier

if not B.DECK_NAME.startswith("巨扭"):
    B.apply_deck("巨扭")

HERE = c.app_dir()

# ===== 維持期設定 =====
MAINT_CONFIRM = 3.0        # 15 格都這張圖真的讀到、位置正確，要連續幾秒才進維持期
MAINT_OK_N = 3             # 每格至少讀對幾次才算：隊友的飛彈蓋住那格好幾秒，中間誤讀成巨石一張就當成排好（2026-12-23 第 51 回合）
MAINT_EXIT_N = 3           # 維持期任一格連續幾張真的讀到放錯（且持續 ≥ MAINT_EXIT_SEC 秒）→ 回排版期
MAINT_EXIT_SEC = 0.8       # 20 FPS 王波下 3 幀僅 0.15 秒（短於換位動畫／特效閃爍），須同時持續 ≥ 0.8 秒才退出維持期
MAINT_UPGRADE_EVERY = 10.0  # 維持期升級檢查間隔（秒）
# 2026-12-18 用 mon4 實測：維持期 read_board 全盤約 20 ms（> 5 ms）→ 每輪只讀 12 顆巨石格，全盤 5 秒讀一次
MAINT_PARTIAL = True
MAINT_FULL_EVERY = 5.0
MAINT_SINGLE_RED = True    # 維持期固定只打同一顆紅巨石（追蹤其 50% 換位落點），其餘紅巨石完全不動
# ===== 45 回合後錄影 =====
RECORD_LATE = True         # 45 回合後 boss 前／boss 回合每秒存一張 jpg（拿來校正 45 回合後的 boss 辨識）
LATE_DIR = os.path.join(HERE, "logs", "late")
LATE_MAX = 600             # 最多留幾張，超過刪最舊
LATE_EVERY = 1.0
LATE_QUALITY = 85
LOG_KEEP = 30              # logs/juniu_*.log 留幾份
# ===== 自動黑盒子（blackbox.py）=====
RECORD_BLACKBOX = True     # 事件存證 logs/events、事故前 5 秒慢動作 logs/crash、高回合樣本 logs/milestones
BLACKBOX_DIR = os.path.join(HERE, "logs")
OFFBATTLE_RECENT = 10.0    # 最近幾秒內還在對戰，掉出對戰畫面才存回放（剛開腳本就在大廳不存）


# ===== 斷線恢復（recover.py）=====
class _NullWatchdog:
    """recover.py 還沒有時的空替身，介面跟 recover.Watchdog 一樣。"""

    def __init__(self, log=print):
        self.log = log

    def tick(self, img, in_battle_now, defer_slow=False):
        pass

    def summary(self):
        return "斷線恢復未啟用（找不到 recover.py）"


try:
    from recover import Watchdog
except ImportError:
    Watchdog = _NullWatchdog


def stamp():
    return time.strftime("%H:%M:%S")


def _prune_logs():
    """除錯檔只留最新的一批（每次啟動清一次）。logs/late/ 不在這裡清（有自己的上限）。"""
    B._prune_files()
    fs = sorted(glob.glob(os.path.join(HERE, "logs", "juniu_*.log")), key=os.path.getmtime)
    for f in fs[:-LOG_KEEP]:
        try:
            os.remove(f)
        except OSError:
            pass


def _tee_log():
    """輸出同時存到 logs/juniu_日期_時間.log。"""
    if isinstance(sys.stdout, B._Tee):     # 出錯重來時不要再開一份
        return
    d = os.path.join(HERE, "logs")
    os.makedirs(d, exist_ok=True)
    f = open(os.path.join(d, time.strftime("juniu_%Y%m%d_%H%M%S.log")), "a", encoding="utf-8")
    sys.stdout = B._Tee(sys.stdout, f)


def read_cells(clf, img, idxs):
    """只讀指定幾格（維持期讀巨石格用）。委派給 Classifier.read_board(img, idxs)，共用同一份快取。"""
    return clf.read_board(img, idxs)


_late_state = {"last": 0.0, "files": None, "dir": None, "q": None}


def _late_worker(q):
    from PIL import Image
    while True:
        item = q.get()
        if item is None:
            return
        arr, name, d = item
        try:
            os.makedirs(d, exist_ok=True)
            if _late_state["files"] is None or _late_state["dir"] != d:
                _late_state["files"] = sorted(glob.glob(os.path.join(d, "late_*.jpg")))
                _late_state["dir"] = d
            Image.fromarray(arr).save(name, quality=LATE_QUALITY)
            files = _late_state["files"]
            files.append(name)
            while len(files) > LATE_MAX:
                try:
                    os.remove(files.pop(0))
                except OSError:
                    pass
        except OSError:
            pass


def record_late(img, now, wave_state, out_dir=None, async_save=False, is_late=None):
    """45 回合後（late_mode 或 wb.is_late）且是 boss 前／boss 回合：每秒存一張 jpg 到 logs/late/，總數上限 LATE_MAX
    （超過刪最舊）。async_save=True 時交給背景執行緒壓縮寫碟，避免 Boss 爆發期卡主迴圈。回傳檔名或 None。"""
    if not RECORD_LATE or wave_state not in ("pre", "boss"):
        return None
    if now - _late_state["last"] < LATE_EVERY:
        return None
    if not (B.late_mode(img) if is_late is None else (is_late or B.late_mode(img))):
        return None
    d = out_dir or LATE_DIR
    _late_state["last"] = now
    name = os.path.join(d, time.strftime("late_%Y%m%d_%H%M%S", time.localtime(now))
                        + f"_{int(now * 100) % 100:02d}_{wave_state}.jpg")
    arr = np.asarray(img)[:, :, :3]
    if async_save:
        q = _late_state["q"]
        if q is None:
            q = _late_state["q"] = queue.Queue(maxsize=2)
            threading.Thread(target=_late_worker, args=(q,), daemon=True).start()
        try:
            q.put_nowait((arr.copy(), name, d))
            return name
        except queue.Full:
            return None
    from PIL import Image
    try:
        os.makedirs(d, exist_ok=True)
        if _late_state["files"] is None or _late_state["dir"] != d:     # 第一次：記下資料夾裡原有的檔案
            _late_state["files"] = sorted(glob.glob(os.path.join(d, "late_*.jpg")))
            _late_state["dir"] = d
        Image.fromarray(arr).save(name, quality=LATE_QUALITY)
        files = _late_state["files"]
        files.append(name)
        while len(files) > LATE_MAX:
            try:
                os.remove(files.pop(0))
            except OSError:
                pass
        return name
    except OSError:
        return None


_WD = None
ERRORS = B.ERRORS       # __main__ 外殼會加這個（跟 bot.py 同一個 list，B.health 讀得到）
_BB = None


def _bb():
    """模組層級的黑盒子（出錯重來時沿用，事故前的緩衝才不會丟）。"""
    global _BB
    if _BB is None or _BB.root != BLACKBOX_DIR:
        _BB = blackbox.BlackBox(BLACKBOX_DIR, enabled=RECORD_BLACKBOX)
    _BB.enabled = RECORD_BLACKBOX
    return _BB


def _bb_info(wb, maint, extra=""):
    s = (f"回合 {wb.max_wave}｜狀態 {wb.wave_state}｜維持期 {'是' if maint else '否'}｜"
         f"雙王 {'是' if wb.is_late else '否'}｜boss 已出場 {'是' if wb.boss_out else '否'}")
    return s + (f"｜{extra}" if extra else "")


def _bb_dump(bb, reason, img, wb, maint, extra=""):
    if bb is None:
        return
    d = bb.dump(reason, img, info=_bb_info(wb, maint, extra))
    if d:
        print(stamp(), f"黑盒子：已存事故前 {blackbox.RING_SEC:.0f} 秒慢動作回放 → {os.path.relpath(d, HERE)}", flush=True)


_BB_EVENT_KEYS = (("沒反應", "silence"), ("現身出口", "bossexit"), ("現身左路", "bossleft"), ("逾時：立刻", "timeout"),
                  ("依橫幅推算", "waveocr"), ("圖示跟固定輪替不符", "bossorder"))


def _bb_events(bb, acts, img, wb, maint):
    if bb is None or not acts:
        return
    joined = "；".join(acts)
    for key, code in _BB_EVENT_KEYS:
        if key in joined:
            bb.event(code, img, info=_bb_info(wb, maint, joined[:200]))


KNIGHT_REPLAY_AT = 3.0      # 騎士出生幾秒後存回放：緩衝留 5 秒，剛好看得到出生前 2 秒有幾顆充滿、之後打了幾發、有沒有被換盤


def _bb_knight(bb, wb, img, now, maint):
    """45 回合前的騎士（第 15 回合）每場存一份慢動作回放。
    實戰 14 場有 6 場被換盤：出生後 1 秒內打出 4 發以上的 7 場都沒事，3 發的 3 場換了 2 場，2 發以下的 4 場全被換（2026-12-23 統計）。"""
    if (bb is not None and wb.wave_state == "boss" and wb.knight_next and not wb.is_late and wb.boss_seen is not None
            and KNIGHT_REPLAY_AT <= now - wb.boss_seen <= KNIGHT_REPLAY_AT + 3.0):
        _bb_dump(bb, "knight", img, wb, maint)


def _bb_wave(bb, wb, img, now):
    if bb is None:
        return
    name = bb.wave_tick(img, wb.max_wave or None, now, B.card_bonus)
    if name:
        print(stamp(), f"黑盒子：高回合樣本存檔 → {os.path.relpath(name, HERE)}", flush=True)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--seconds", type=float, default=0)
    ap.add_argument("--deck", help="牌組名稱（decks/ 裡的檔名，例如 巨扭 或 巨扭（旋律））或 .json 路徑")
    ap.add_argument("--practice-sp", action="store_true",
                    help="練習模式測試用：SP 不夠召喚時按左上「SP +10000」")
    args = ap.parse_args(argv)
    if args.deck:
        B.apply_deck(args.deck)
    if not args.dry:
        _prune_logs()
        _tee_log()
        print("優先權：" + B.tune_priority(), flush=True)
    print(f"牌組：{B.DECK_NAME}（巨扭專用主程式）", flush=True)

    clf = Classifier(names=B.DICE)
    start = time.time()
    lr = B.LayoutRunner()
    seen = {}              # 格 → (最後一次認得出來的骰子, 時間)
    stable = {}            # 格 → (骰子, 連續幾張都讀到它)
    idle = 0               # 連續沒事做的輪數（拿來拉長截圖間隔）
    paused = False
    ticks, health_at = 0, time.time()
    off = 0                # 連續幾張不是對戰畫面
    sword_close_n = 0      # 連續快速關閉魔劍選單次數（上限 2，防止非對戰紫色畫面誤判造成無限迴圈）
    paused_at = 0.0
    critical = False
    boss_crit = False
    layout_init = False
    wb = B.WaveBossTracker()
    held = B.HeldGuard()
    # --- 維持期 ---
    maint = False          # 是不是維持期
    ok_since = None        # 15 格全對從什麼時候開始
    ok_n = {}              # 格 → 上次讀錯之後讀對幾次
    last_ok = {}           # 格 → 最近一次這張圖真的讀到放對的時間（避免巨石換位 1 幀閃 unknown 卡死永遠進不了維持期）
    last_fired = {}        # 格 → 最近一次巨石觸發拖動的時間（允許 1.5 秒內換位動畫暫時變空／unknown）
    wrong_n = {}           # 格 → 連續幾張真的讀到放錯（維持期用）
    wrong_since = {}       # 格 → 連續讀錯開始時間（防 20 FPS 特效閃 0.15 秒誤退出）
    last_full = 0.0        # 上次讀全盤的時間（維持期用）
    last_board = None      # 上一輪的盤面（維持期只讀巨石格時，其他格沿用）
    last_up = 0.0          # 上次升級檢查時間（維持期用）
    boulder_cells = [i for i in range(15) if B.WANT[i].startswith("boulder")]
    import restart_practice
    global _WD
    if _WD is None and not args.dry:     # 模組層級：出錯重來時沿用同一個，計數與重開次數限制才不會歸零
        _WD = Watchdog(log=lambda m: print(m, flush=True))
    wd = None if args.dry else _WD
    if wd is not None and hasattr(B, "WD"):
        B.WD = wd                        # bot.health 的健康紀錄會印 wd.summary()
    bb = None if args.dry else _bb()
    last_inb_t = -1e9      # 最後一次在對戰畫面的時間（黑盒子判斷「戰中掉出」用）
    while True:
        try:
            img = c.screencap()
        except (OSError, subprocess.SubprocessError) as e:
            if wd is None or not hasattr(wd, "capture_failed"):
                raise
            wd.capture_failed(e)         # 模擬器被人關掉就停在這裡、當掉就重開；否則等一下再試，連續失敗才由例外外殼接手
            try:
                img = c.screencap()
            except (OSError, subprocess.SubprocessError):
                raise e
        ticks += 1
        inb = B.in_battle(img)
        B.GAP.tick(time.time(), inb)
        if bb is not None:
            t_bb = time.time()
            bb.feed(img, t_bb)
            if inb:
                last_inb_t = t_bb
        if not layout_init and (inb or args.dry):
            layout_init = True
            c.force_layout("practice" if restart_practice.screen_state(img) == "practice" else "coop")
            print(f"盤面座標：{'練習' if c.ROWS_Y == c.ROWS_Y_PRACTICE else '合作'} {c.ROWS_Y}", flush=True)
            if B.DECK_NAME in ("巨扭", "巨扭（旋律）"):
                det = B.detect_juniu_deck(img)
                if det and det != B.DECK_NAME:
                    B.apply_deck(det)
                    clf = Classifier(names=B.DICE)
                    boulder_cells = [i for i in range(15) if B.WANT[i].startswith("boulder")]
                    print(f"偵測到下方牌組為「{B.DECK_NAME}」，自動切換牌組與模板", flush=True)
        if inb or args.dry:
            sword_close_n = 0
        else:
            critical = False         # 不在對戰畫面時絕不延後 Watchdog 探測／記憶體重開／健康檢查
            boss_crit = False
        if wd is not None:
            rec_before = (getattr(wd, "n_ld", 0), getattr(wd, "n_game", 0), getattr(wd, "n_cap", 0))
            wd.tick(img, inb, defer_slow=boss_crit and inb)    # 斷線／當機恢復（僅王波期間延後慢探測，45+ 偶數小怪波照常巡檢）
            rec_after = (getattr(wd, "n_ld", 0), getattr(wd, "n_game", 0), getattr(wd, "n_cap", 0))
            if rec_after[0] > rec_before[0]:
                B.tune_priority()    # 雷電剛被重開：重新確認宿主防干擾設定
            if rec_after != rec_before:
                _bb_dump(bb, "ldrecover", img, wb, maint)   # 緩衝不收凍結畫面 → 留的是凍結「之前」5 秒
        if not args.dry and not boss_crit and time.time() - health_at >= B.HEALTH_EVERY:
            health_at = B.health(ticks, health_at, B.ERRORS)
            if wd is not None and not hasattr(B, "WD"):    # bot.health 沒印恢復摘要時自己補一行
                print(stamp(), "斷線恢復：" + wd.summary(), flush=True)
            ticks = 0
        off = 0 if (args.dry or inb) else off + 1
        if off and not paused and not args.dry and sword_close_n < 2 and "sword" in B.DICE and B.sword_menu_open(img):
            # 魔劍選單卡住時蓋住 SP 圖示 → 立刻關掉（最多連續試 2 次，免得誤判卡無限迴圈）
            c.tap(c.UPGRADE_X[B.DICE.index("sword")], c.UPGRADE_Y)
            sword_close_n += 1
            print(stamp(), "魔劍選主人選單卡著，立刻按魔劍鈕關掉", flush=True)
            if args.seconds and time.time() - start > args.seconds:
                break
            time.sleep(0.3)
            continue
        if held.holding(img, args.dry or inb, time.time()):
            off = 0
            if args.seconds and time.time() - start > args.seconds:
                break
            time.sleep(0.15)
            continue
        if off >= 3 or (paused and off):      # 特效偶爾蓋住 SP 圖示 → 連 3 張都不是才算離開對戰
            if not paused:
                print(stamp(), "不在對戰畫面，暫停動作", flush=True)
                paused = True
                paused_at = time.time()
                if paused_at - last_inb_t <= OFFBATTLE_RECENT and c.ROWS_Y == c.ROWS_Y_COOP:   # 練習模式的選王轉盤也會走到這，不用存
                    _bb_dump(bb, "offbattle", img, wb, maint)   # 戰中掉出或比賽結束：留下結束前 5 秒
            if not args.dry and sword_close_n < 4 and "sword" in B.DICE and B.sword_menu_open(img):
                c.tap(c.UPGRADE_X[B.DICE.index("sword")], c.UPGRADE_Y)
                sword_close_n += 1
                print(stamp(), "魔劍選主人選單卡著，再按魔劍鈕關掉", flush=True)
            if not args.dry and B.popup_ok(img):
                c.tap(*B.POPUP_OK)
                print(stamp(), "按掉「通知」對話框（確認）", flush=True)
            if args.seconds and time.time() - start > args.seconds:
                break
            time.sleep(0.4 if time.time() - paused_at < 5.0 else 2.0)
            continue
        if off:                 # 可能是特效閃一下：後期／王波快檢 0.1s 避免左下王遮住 SP 圖示盲等
            time.sleep(0.1 if (wb.is_late or boss_crit) else B.TICK)
            continue
        if paused:
            print(stamp(), "回到對戰畫面，繼續", flush=True)
            paused = False
            if time.time() - paused_at > 15:
                wb.reset_match()           # 停很久 = 換了一場
                lr.reset_match()
                c.force_layout("practice" if restart_practice.screen_state(img) == "practice" else "coop")
                if B.DECK_NAME in ("巨扭", "巨扭（旋律）"):
                    det = B.detect_juniu_deck(img)
                    if det and det != B.DECK_NAME:
                        B.apply_deck(det)
                        clf = Classifier(names=B.DICE)
                        boulder_cells = [i for i in range(15) if B.WANT[i].startswith("boulder")]
                        print(f"偵測到下方牌組為「{B.DECK_NAME}」，自動切換牌組與模板", flush=True)
                maint, ok_since, last_board = False, None, None   # 換場／重開後重新排版
                last_ok.clear()
                last_fired.clear()
                wrong_n.clear()
                wrong_since.clear()
            else:
                lr.reset_transient()       # 短暫遮擋（≤15 秒）：保留維持期，避免戰中瞬間閃爍把維持期洗掉
            seen.clear()
            stable.clear()                 # 連續讀數也作廢（換場後同一格可能剛好同樣讀數）
        if not maint and B.sync_coop_layout(img, wb):
            print(f"盤面座標切換 → {c.ROWS_Y}", flush=True)
            seen.clear()
            stable.clear()
            maint, ok_since, last_board = False, None, None
            last_ok.clear()
            last_fired.clear()
            wrong_n.clear()
            wrong_since.clear()
        # ---- 維持期等 Boss 出生快速通道：不讀 12 格，只看 Boss 進度，出生當幀再立刻讀並放巨石 ----
        tnow = time.time()
        wave_done = None
        if maint and MAINT_PARTIAL and wb.waiting_boss() and last_board is not None and tnow - last_full < MAINT_FULL_EVERY:
            w_acts, hold, boss_wave, keep = wb.update_wave(img, tnow)
            _bb_wave(bb, wb, img, tnow)
            if wb.waiting_boss():
                record_late(img, tnow, wb.wave_state, async_save=True, is_late=wb.is_late)
                wb.out_since = None
                if w_acts:
                    print(stamp(), "；".join(w_acts), flush=True)
                critical = True
                boss_crit = True
                if args.seconds and time.time() - start > args.seconds:
                    break
                time.sleep(0.05)
                continue
            wave_done = (w_acts, hold, boss_wave, keep)
        # ---- 讀盤 ----
        need_full = any(wrong_n.values()) or wb.boss_active
        if maint and MAINT_PARTIAL and not need_full and last_board is not None and tnow - last_full < MAINT_FULL_EVERY:
            raw = read_cells(clf, img, boulder_cells)       # 維持期平時只讀 12 顆巨石格；王在場或任一格讀錯立刻全盤確認
        else:
            raw = clf.read_board(img)
            last_full = tnow
        board, fresh = B.merge_board_reads(raw, seen, stable, tnow, base=last_board)
        if args.dry:
            print(B.show(board))
            return
        last_board = dict(board)
        now = time.time()
        lr.expire_banned(now)

        # ---- 維持期進出 ----
        if maint:
            for i in fresh:
                if raw[i][0] == "blocked":
                    continue                # 被王技能的深色方塊蓋住：不算放錯
                if raw[i][0] == "empty" and B.WANT[i].startswith("boulder") and now - last_fired.get(i, 0.0) <= 1.0:
                    continue                # 巨石剛觸發 50% 換位起跳動畫短暫變空（約 0.2 秒）：不算放錯
                if B.fits(i, raw[i]):
                    wrong_n[i] = 0
                    wrong_since.pop(i, None)
                else:
                    if wrong_n.get(i, 0) == 0:
                        wrong_since[i] = now
                    wrong_n[i] = wrong_n.get(i, 0) + 1
            bad = [i for i in range(15)
                   if wrong_n.get(i, 0) >= MAINT_EXIT_N and now - wrong_since.get(i, now) >= MAINT_EXIT_SEC]
            if bad:
                desc = "、".join(f"{B.cell_zh(i)} {B.label(board[i])}（要{B.ZH.get(B.WANT[i].split('_')[0], B.WANT[i])}）"
                                 for i in bad)
                print(stamp(), f"版面跑掉：{desc}，回到排版", flush=True)
                _bb_dump(bb, "layout", img, wb, maint, desc)
                maint, ok_since = False, None
                last_ok.clear()
                wrong_n.clear()
                wrong_since.clear()
                wb.anchor_red = wb.anchor_pair = None
                wb.anchor_pending = False
        else:
            # 15 格都曾於近 MAINT_CONFIRM+2 秒內真的讀到放對，且這張圖沒有任何格真的讀到放錯
            # （巨石觸發 1.5 秒內換位動畫偶爾閃 1 幀 unknown／empty 不重置計時，否則激戰期永遠進不了維持期）
            has_wrong = False
            for i in range(15):
                if i in fresh:
                    if B.fits(i, raw[i]):
                        ok_n[i] = ok_n[i] + 1 if now - last_ok.get(i, -1e9) <= MAINT_CONFIRM + 2.0 else 1
                        last_ok[i] = now
                    elif raw[i][0] == "empty" and B.WANT[i].startswith("boulder") and now - last_fired.get(i, 0.0) <= 1.5:
                        continue
                    elif raw[i][0] != "blocked":
                        last_ok.pop(i, None)
                        has_wrong = True
            has_red = any(B.kind(d) == "boulder_red" for d in board.values())
            has_blue = any(d[0] == "boulder" and d[2] in ("blue", "charged") for d in board.values())
            full = (not has_wrong and has_red and has_blue
                    and not B.too_many_reds(board)
                    and all(i in last_ok and now - last_ok[i] <= MAINT_CONFIRM + 2.0 and ok_n[i] >= MAINT_OK_N
                            for i in range(15)))
            ok_since = (ok_since or now) if full else None
            if ok_since and now - ok_since >= MAINT_CONFIRM:
                maint, ok_since = True, None
                wrong_n.clear()
                wrong_since.clear()
                lr.reset_transient()     # 排版期留下的待確認動作作廢（回排版時才不會拿舊讀數誤判「沒反應」）
                last_full = now
                print(stamp(), "版面排好，進入維持期", flush=True)

        # 巨石觸發最優先：滿藍 → 紅巨石
        # 維持期小怪／留藍回合啟用 single_red 保護其餘紅巨石不動；Boss 回合解除單紅改多紅並行爆發，讓王連技能都放不出來就秒殺
        acts, hold, boss_wave, keep = wave_done if wave_done is not None else wb.update_wave(img, now)
        _bb_wave(bb, wb, img, now)
        single_red = maint and MAINT_SINGLE_RED and not boss_wave
        fired, trig_acts = wb.trigger_boulders(img, board, fresh, lr.no_trigger(), now, hold, boss_wave, keep,
                                               allow_trigger=True, single_red=single_red)
        trig_fired = set(fired)
        if trig_acts:
            acts.extend(trig_acts)
        boss_crit = wb.boss_critical()
        critical = boss_crit or (hold and (B.BOSS_HOLD_ALL or wb.knight_next or wb.is_late))
        record_late(img, now, wb.wave_state, async_save=True, is_late=wb.is_late)
        _bb_knight(bb, wb, img, now, maint)
        if not maint:
            lr.red_cap = wb.red_cap()
            img, board, fresh, now = lr.step(
                img, clf, board, fresh, seen, stable, fired, acts, now, boss_crit,
                practice_sp=args.practice_sp, basic=False, allow_transfer=False, allow_sword_master=False,
            )
            last_board = dict(board)
        else:
            # 維持期：不召喚、不合成、不小丑、不分解、不用魔劍；升級 10 秒檢查一次
            if B.UPGRADE_ORDER and now - last_up >= MAINT_UPGRADE_EVERY:
                last_up = now
                lr.try_upgrade(img, acts)
        for i in fired:            # 動過的格子：舊讀數作廢，下次要重新看到才算
            seen.pop(i, None)
            stable.pop(i, None)
            wrong_n.pop(i, None)
            wrong_since.pop(i, None)
        for i in trig_fired:       # 僅巨石觸發格才標記換位動畫保護，避免分解／合成格誤享換位豁免
            last_fired[i] = now
        if acts:
            print(stamp(), "；".join(acts), flush=True)
            _bb_events(bb, acts, img, wb, maint)
        if args.seconds and time.time() - start > args.seconds:
            break
        # 有實際動作（不只升級）就回到最快；閒著就每輪多睡 0.25 秒，上限 IDLE_MAX_BOULDER
        busy = any(not a.startswith("升級") for a in acts)
        idle = 0 if busy else idle + 1
        B.loop_sleep(wb, critical, acts, idle)


def _bb_flush():
    if _BB is not None:
        _BB.flush(3.0)       # 背景寫檔是 daemon 執行緒：結束前等一下，最後一份事故回放才不會只寫一半


def run_forever():
    c.claim()
    try:
        _run_forever()
    finally:
        _bb_flush()


def _run_forever():
    import traceback
    crashes = []
    while True:
        try:
            main()
            break
        except KeyboardInterrupt:
            print("停止")
            break
        except SystemExit:
            raise
        except Exception:
            if hasattr(_WD, "stop_if_closed"):
                _WD.stop_if_closed()     # 模擬器被人關掉時，點擊、拖曳也會出錯：直接停，不要重來
            # 長時間跑偶爾會遇到 ADB 斷線之類的例外：記下來、等幾秒重來，別整個停掉
            traceback.print_exc(file=sys.stdout)
            crashes = [t for t in crashes if time.time() - t < 300] + [time.time()]
            ERRORS[0] += 1
            if _BB is not None and _BB.enabled:
                d = _BB.dump("exception", None, info=traceback.format_exc()[-1500:].replace("\n", " / "))
                if d:
                    print(stamp(), f"黑盒子：已存例外前 {blackbox.RING_SEC:.0f} 秒回放 → {os.path.relpath(d, HERE)}", flush=True)
            if "--dry" in sys.argv or "--seconds" in sys.argv:
                raise          # 測試模式 → 真的停
            mem = "MemoryError" in traceback.format_exc()
            # 長時間跑不放棄：5 分鐘內錯太多次、或系統記憶體用光 → 等久一點再來
            wait = 60 if (len(crashes) > 5 or mem) else 5
            print(stamp(), f"出錯（5 分鐘內第 {len(crashes)} 次），{wait} 秒後重新開始"
                  + ("：系統記憶體不足" if mem else ""), flush=True)
            time.sleep(wait)


if __name__ == "__main__":
    run_forever()
