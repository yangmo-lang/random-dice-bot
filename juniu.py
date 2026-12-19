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
import re
import subprocess
import sys
import threading
import time

import numpy as np

import bot as B
import core as c
import vision
from vision import Classifier

if not B.DECK_NAME.startswith("巨扭"):
    B.apply_deck("巨扭")

HERE = os.path.dirname(os.path.abspath(__file__))

# ===== 維持期設定 =====
MAINT_CONFIRM = 3.0        # 15 格都這張圖真的讀到、位置正確，要連續幾秒才進維持期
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


def cell_zh(i):
    """格號 → 第幾行第幾列（格 10 = 第3行第1列）。"""
    return f"第{i // 5 + 1}行第{i % 5 + 1}列"


def zh_cells(msg):
    """把 bot.py 規劃函式訊息裡的「（格 N）」換成第幾行第幾列。"""
    return re.sub(r"（格 (\d+)）", lambda m: "（" + cell_zh(int(m.group(1))) + "）", msg)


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
        print("省資源：" + B.lower_priority(), flush=True)
    print(f"牌組：{B.DECK_NAME}（巨扭專用主程式）", flush=True)

    clf = Classifier(names=B.DICE)
    start = time.time()
    last_sword = 0.0
    melody_wait = 0.0      # 旋律交換冷卻到期時間（巨扭（旋律）用）
    sword_victim = None    # (格, 當時骰子, 保護到的時間)：魔劍選中後 10 秒內不拿去合成或分解
    up_i = 0
    last_move = None   # (a, b, 拖之前的 a, 拖之前的 b, 時間)
    banned = {}        # 格 → 封鎖到的時間（被沉默等原因，拖了沒反應）
    decomp = None          # (格, 當時的骰子, 時間)：上次分解，下一輪檢查有沒有成功
    decomp_wait = 0.0      # 冷卻到這個時間前不分解
    last_sp = 0.0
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
    wb = B.WaveBossTracker(fmt_cell=cell_zh)
    # --- 維持期 ---
    maint = False          # 是不是維持期
    ok_since = None        # 15 格全對從什麼時候開始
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
    while True:
        try:
            img = c.screencap()
        except (OSError, subprocess.SubprocessError) as e:
            if wd is None or not hasattr(wd, "capture_failed"):
                raise
            wd.capture_failed(e)         # 雷電關了就啟動；否則等一下再試，連續失敗才由例外外殼接手
            try:
                img = c.screencap()
            except (OSError, subprocess.SubprocessError):
                raise e
        if not layout_init:
            layout_init = True
            c.force_layout("practice" if restart_practice.screen_state(img) == "practice" else "coop")
            print(f"盤面座標：{'練習' if c.ROWS_Y == c.ROWS_Y_PRACTICE else '合作'} {c.ROWS_Y}", flush=True)
        ticks += 1
        inb = B.in_battle(img)
        if inb or args.dry:
            sword_close_n = 0
        else:
            critical = False         # 不在對戰畫面時絕不延後 Watchdog 探測／記憶體重開／健康檢查
            boss_crit = False
        if wd is not None:
            n_ld_before = getattr(wd, "n_ld", 0)
            wd.tick(img, inb, defer_slow=boss_crit and inb)    # 斷線／當機恢復（僅王波期間延後慢探測，45+ 偶數小怪波照常巡檢）
            if getattr(wd, "n_ld", 0) > n_ld_before:
                B.lower_priority()   # 雷電剛被重開：重新確認宿主防干擾設定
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
        if off >= 3 or (paused and off):      # 特效偶爾蓋住 SP 圖示 → 連 3 張都不是才算離開對戰
            if not paused:
                print(stamp(), "不在對戰畫面，暫停動作", flush=True)
                paused = True
                paused_at = time.time()
            if not args.dry and sword_close_n < 4 and "sword" in B.DICE and B.sword_menu_open(img):
                c.tap(c.UPGRADE_X[B.DICE.index("sword")], c.UPGRADE_Y)
                sword_close_n += 1
                print(stamp(), "魔劍選主人選單卡著，再按魔劍鈕關掉", flush=True)
            if not args.dry and B.popup_ok(img):
                c.tap(*B.POPUP_OK)
                print(stamp(), "按掉「通知」對話框（確認）", flush=True)
            if args.seconds and time.time() - start > args.seconds:
                break
            time.sleep(2.0)
            continue
        if off:                 # 可能是特效閃一下：這輪先不動作
            time.sleep(B.TICK)
            continue
        if paused:
            print(stamp(), "回到對戰畫面，繼續", flush=True)
            paused = False
            if time.time() - paused_at > 15:
                wb.reset_match()           # 停很久 = 換了一場
                banned.clear()
                decomp_wait = 0.0
                melody_wait = 0.0
            seen.clear()
            stable.clear()                 # 連續讀數也作廢（換場後同一格可能剛好同樣讀數）
            last_move = decomp = sword_victim = None
            maint, ok_since, last_board = False, None, None   # 換場／重開後重新排版
            last_ok.clear()
            last_fired.clear()
            wrong_n.clear()
            wrong_since.clear()
        if not maint:
            mode_before = list(c.ROWS_Y)
            if not (c.ROWS_Y == c.ROWS_Y_COOP and (B.card_bonus(img) is not None or wb.is_late)):
                c.set_layout(img)
            if c.ROWS_Y != mode_before:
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
        for i in [i for i, t in banned.items() if now > t]:
            del banned[i]

        # ---- 維持期進出 ----
        km = B.kept_melodies(board)
        if maint:
            for i in fresh:
                if raw[i][0] == "blocked":
                    continue                # 被王技能的深色方塊蓋住：不算放錯
                if raw[i][0] == "empty" and B.WANT[i].startswith("boulder") and now - last_fired.get(i, 0.0) <= 1.0:
                    continue                # 巨石剛觸發 50% 換位起跳動畫短暫變空（約 0.2 秒）：不算放錯
                if B.fits(i, raw[i]) or i in km:
                    wrong_n[i] = 0
                    wrong_since.pop(i, None)
                else:
                    if wrong_n.get(i, 0) == 0:
                        wrong_since[i] = now
                    wrong_n[i] = wrong_n.get(i, 0) + 1
            bad = [i for i in range(15)
                   if wrong_n.get(i, 0) >= MAINT_EXIT_N and now - wrong_since.get(i, now) >= MAINT_EXIT_SEC]
            if bad:
                desc = "、".join(f"{cell_zh(i)} {B.label(board[i])}（要{B.ZH.get(B.WANT[i].split('_')[0], B.WANT[i])}）"
                                 for i in bad)
                print(stamp(), f"版面跑掉：{desc}，回到排版", flush=True)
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
                    if B.fits(i, raw[i]) or i in km:
                        last_ok[i] = now
                    elif raw[i][0] == "empty" and B.WANT[i].startswith("boulder") and now - last_fired.get(i, 0.0) <= 1.5:
                        continue
                    elif raw[i][0] != "blocked":
                        last_ok.pop(i, None)
                        has_wrong = True
            has_red = any(B.kind(d) == "boulder_red" for d in board.values())
            has_blue = any(d[0] == "boulder" and d[2] in ("blue", "charged") for d in board.values())
            full = (not has_wrong and has_red and has_blue and len(km) >= B.KEEP_MELODY
                    and all(i in last_ok and now - last_ok[i] <= MAINT_CONFIRM + 2.0 for i in range(15)))
            ok_since = (ok_since or now) if full else None
            if ok_since and now - ok_since >= MAINT_CONFIRM:
                maint, ok_since = True, None
                wrong_n.clear()
                wrong_since.clear()
                last_move = decomp = sword_victim = None     # 排版期留下的待確認動作作廢（回排版時才不會拿舊讀數誤判「沒反應」）
                last_full = now
                print(stamp(), "版面排好，進入維持期", flush=True)

        # 巨石觸發最優先：滿藍 → 紅巨石
        # 維持期小怪／留藍回合啟用 single_red 保護其餘紅巨石不動；Boss 回合解除單紅改多紅並行爆發，讓王連技能都放不出來就秒殺
        acts, hold, boss_wave, keep = wave_done if wave_done is not None else wb.update_wave(img, now)
        single_red = maint and MAINT_SINGLE_RED and not boss_wave
        fired, trig_acts = wb.trigger_boulders(img, board, fresh, banned, now, hold, boss_wave, keep,
                                               allow_trigger=True, single_red=single_red)
        trig_fired = set(fired)
        if trig_acts:
            acts.extend(trig_acts)
        boss_crit = wb.boss_critical()
        critical = boss_crit or (hold and (B.BOSS_HOLD_ALL or wb.knight_next or wb.is_late))
        record_late(img, now, wb.wave_state, async_save=True, is_late=wb.is_late)
        if not maint:
            has_empty = any(d[0] == "empty" for d in board.values())
            can_summon = B.summon_ready(img)
            if (args.practice_sp and has_empty and not can_summon and B.now_sp_ok(img)
                    and time.time() - last_sp > 3):
                c.tap(*B.PRACTICE_SP_BTN)            # 只在練習模式畫面才按（正式對局沒有這顆）
                last_sp = time.time()
                acts.append("練習補 SP")
                c.sleep(0.3)
                img = c.screencap()
                can_summon = B.summon_ready(img)
            if has_empty and can_summon:
                for _ in range(B.SUMMON_TAPS):
                    c.tap(*c.SUMMON)
                acts.append("召喚")

            keepers, fodder, need = B.split_board(board)
            B.unstick_monocolor(board, keepers, fodder)
            B.ensure_melody_slot(board, keepers, fodder)
            if sword_victim:
                sv, sv_dice, sv_until = sword_victim
                cur_sv = board.get(sv, ("unknown", 0, None))
                # 魔劍紫色倒數光環偶爾會讓點數讀數抖動：只在時間到、該格變空、變成別種骰子或已放對時才解鎖
                if now >= sv_until or cur_sv[0] == "empty" or (cur_sv[0] != "unknown" and (cur_sv[0] != sv_dice[0] or B.fits(sv, cur_sv) or sv in km)):
                    sword_victim = None
            sword_lock = {sword_victim[0]} if sword_victim else set()
            # 魔劍本身不花 SP，但骰子消失後補位要召喚（費用越來越高）。
            # 實測前期一直清 1 點骰，SP 被補位吃光、盤面清空 → 盤沒滿時只砍 2 點以上（減半不會消失）
            # 分解冷卻好且真的有目標可分解時讓分解先；否則魔劍不應被空的分解就緒擋住
            early = len(keepers) < B.SWORD_MID_AT
            decomp_ready = B.DECOMPOSE and now >= decomp_wait and not decomp and B.decompose_ready(img)
            sure_decomp = ({i for i in fodder - set(banned) - fired - sword_lock
                            if B.is_stable(stable, board, fresh, i, now, B.DECOMPOSE_CONFIRM, 0.8)}
                           if decomp_ready else set())
            has_decomp_target = (B.pick_decompose(board, sure_decomp, keepers, fodder) is not None) if sure_decomp else False
            # 這輪剛拖過巨石就不用魔劍：拖曳後馬上按魔劍鈕，選主人的點擊常被吃掉（選單卡住）
            if (B.sword_phase(board, keepers) and (early or not has_decomp_target) and not fired and not boss_crit
                    and now - last_sword > B.SWORD_EVERY
                    and any(d[0] == "sword" for d in board.values())):
                decomp_pending = {decomp[0]} if decomp else set()
                # 盤沒滿時先篩出 2 點以上再挑目標，同時排除無反應封鎖格（banned）與待分解／已砍格；
                # 須連續至少 2 幀讀到同一顆錯位骰才用魔劍砍，防止單幀特效誤讀把排好的骰子砍掉
                sword_pool = {i for i in fodder - fired - decomp_pending - sword_lock - set(banned)
                              if (not has_empty or board[i][1] >= 2)
                              and B.is_stable(stable, board, fresh, i, now, 2, 0.4)}
                v = B.pick_sword_victim(board, sword_pool, keepers, fodder)
                if v is not None:
                    res = B.sword_pick(v)
                    t_sw = time.time()
                    if res == "ok":
                        last_sword = t_sw
                        sword_victim = (v, board[v], t_sw + 10.5)
                        sword_lock = {v}
                        fired.add(v)
                        acts.append(f"魔劍清除 {B.label(board[v])}（{cell_zh(v)}）")
                    elif res == "not_open":
                        last_sword = t_sw - B.SWORD_EVERY + 5.0   # 冷卻中／選單沒開：5 秒後再試，別狂點卡操作
                        acts.append("魔劍選單未開（冷卻中）")
                    else:
                        last_sword = t_sw - B.SWORD_EVERY + 3.0
                        banned[v] = t_sw + 5.0                    # 該格點不掉（剛換位？）：暫時避開 5 秒
                        acts.append(f"魔劍清除 {B.label(board[v])}（{cell_zh(v)}）：選單沒關，已取消")
                    img = c.screencap()
                    now = time.time()
                    board, fresh = B.merge_board_reads(clf.read_board(img), seen, stable, now)
                    last_board = dict(board)
                    has_empty = any(d[0] == "empty" for d in board.values())
                    keepers, fodder, need = B.split_board(board)
                    B.unstick_monocolor(board, keepers, fodder)
                    B.ensure_melody_slot(board, keepers, fodder)
                    km = B.kept_melodies(board)
            # 上一次拖曳後兩格都沒變 → 失敗（例如被王沉默）：目標格封鎖 15 秒、來源格 3 秒；
            # 若剛拖完未滿 0.8 秒但格子已變化就立刻清掉，未變化則先鎖住這兩格避免重複拖曳覆蓋計時
            pending_move = set()
            if last_move:
                la, lb, da, db, lt = last_move
                if (la in fresh and board[la] != da) or (lb in fresh and board[lb] != db):
                    last_move = None
                elif now - lt > 0.8:
                    # 僅在當幀真的確認至少一格仍未變化才封鎖；若全程被特效遮成 unknown 則直接清掉不誤封
                    if (la in fresh and board[la] == da) or (lb in fresh and board[lb] == db):
                        if da[0] == "joker" and db[0] == "boulder":
                            banned[la] = now + 15   # 小丑複製巨石沒反應：只封小丑 15 秒，絕不誤封巨石影響打王觸發
                            acts.append(f"{cell_zh(la)}小丑複製沒反應，暫停 15 秒")
                        else:
                            banned[lb] = now + 15
                            banned[la] = now + 3
                            acts.append(f"{cell_zh(lb)}沒反應，暫停 15 秒")
                    last_move = None
                else:
                    pending_move = {la, lb}
            if decomp:
                di, before, dt = decomp
                if di in fresh and board[di] != before:
                    decomp = None
                elif now - dt > 1.0:        # 超過 1 秒骰子還在：分解冷卻中
                    decomp_wait = now + B.DECOMPOSE_RETRY
                    acts.append("分解冷卻中")
                    decomp = None
            pending_decomp = {decomp[0]} if decomp else set()
            ban = set(banned) | fired | pending_move | pending_decomp | sword_lock
            usable = fodder - ban
            # 合成／小丑複製／卡住湊對會改變骰子種類：只對當幀清晰可見（fresh）且連續 ≥2 幀讀到同一顆錯位骰操作，
            # 避免單幀誤讀或被特效蓋住的過期記憶把排好的骰子合掉
            sure_usable = {i for i in usable if B.is_stable(stable, board, fresh, i, now, 2, 0.4)}
            joker_ban = ban | {i for i in board if not B.is_stable(stable, board, fresh, i, now, 2, 0.4)}
            move = (B.plan_joker(board, sure_usable, need, joker_ban)
                    or (B.plan_merge(board, sure_usable - B.kept_swords(board, keepers, fodder))
                        if (not has_empty or can_summon) else None))
            # ↑ 有空格又叫不起骰子時不合成：合了只會少一顆骰子、DPS 掉、SP 更少
            if (not move or move[2].startswith("巨石觸發")) and not has_empty:
                move = B.plan_unstuck(board, keepers, sure_usable, fodder) or move
            if not move and B.KEEP_MELODY > 0 and not boss_crit and not fired and now >= melody_wait:
                mel_src = {i for i in km - ban
                           if B.is_stable(stable, board, fresh, i, now, 2, 0.4)}
                mel_ban = ban | {i for i in board if not B.is_stable(stable, board, fresh, i, now, 2, 0.4)}
                move = B.plan_melody_farm(board, mel_src, ban_dst=mel_ban)
            # 巨石觸發幾乎每輪都有，不能擋住分解
            # 分解冷卻好了就用（不必等盤面滿）；不分解這輪要拖的骰子與魔劍正在砍的目標
            if B.DECOMPOSE and not boss_crit and now >= decomp_wait and not decomp and B.decompose_ready(img):
                # 分解會把骰子丟掉：只挑「連續 DECOMPOSE_CONFIRM 張都看到同一顆」且未被封鎖／拖曳／魔劍選中的格子
                sure = {i for i in fodder - ban
                        if B.is_stable(stable, board, fresh, i, now, B.DECOMPOSE_CONFIRM, 0.8)}
                i = B.pick_decompose(board, sure, keepers, fodder)
                if i is not None and not (move and i in move[:2]):
                    if B.SAVE_DECOMP:
                        try:      # 除錯：存下分解那格的畫面（logs/decomp_時間_格.png）
                            from PIL import Image
                            cx, cy = c.COLS_X[i % 5], c.ROWS_Y[i // 5]
                            Image.fromarray(img[cy - 40:cy + 40, cx - 40:cx + 40, :3]).resize((160, 160)).save(
                                os.path.join(HERE, "logs", time.strftime("decomp_%H%M%S_") + f"{i}.png"))
                        except (OSError, ValueError):
                            pass
                    c.swipe(c.COLS_X[i % 5], c.ROWS_Y[i // 5], *c.DECOMPOSE, 300)
                    t_dec = time.time()
                    decomp = (i, board[i], t_dec)
                    decomp_wait = t_dec + B.DECOMPOSE_COOLDOWN
                    fired.add(i)
                    acts.append(f"分解 {B.label(board[i])}（{cell_zh(i)}）")
            will_open = (decomp is not None) or (move is not None and move[2].startswith("合成"))
            if not has_empty and not will_open and B.UPGRADE_ORDER:
                # 滿級（MAX）或升不起的鈕，下面 SP 圖示會變灰 → 跳過，全灰就不點
                for _ in range(len(B.UPGRADE_ORDER)):
                    k = B.UPGRADE_ORDER[up_i % len(B.UPGRADE_ORDER)]
                    up_i += 1
                    if B.upgrade_ok(img, k):
                        c.tap(c.UPGRADE_X[k], c.UPGRADE_Y)
                        acts.append("升級")
                        break
            if move:
                a, b, msg = move
                c.drag_cell(a, b)
                if msg.startswith("旋律"):
                    melody_wait = time.time() + B.MELODY_COOLDOWN   # 旋律同點互換可能仍為紅巨石，不進 last_move 防誤封紅格
                else:
                    last_move = (a, b, board[a], board[b], time.time())
                acts.append(zh_cells(msg))
                fired |= {a, b}
        else:
            # 維持期：不召喚、不合成、不小丑、不分解、不用魔劍；旋律牌組紅巨石 >4 顆時非王波自動刷藍；升級 10 秒檢查一次
            if B.KEEP_MELODY > 0 and not boss_crit and not fired and not wb.anchor_pending and now >= melody_wait:
                mel_src = {i for i in km - set(banned)
                           if B.is_stable(stable, board, fresh, i, now, 2, 0.4)}
                mel_ban = set(banned) | fired | {i for i in board if not B.is_stable(stable, board, fresh, i, now, 2, 0.4)}
                mv = B.plan_melody_farm(board, mel_src, ban_dst=mel_ban, avoid_red=wb.anchor_red)
                if mv:
                    a, b, msg = mv
                    c.drag_cell(a, b)
                    melody_wait = time.time() + B.MELODY_COOLDOWN
                    acts.append(zh_cells(msg))
                    fired |= {a, b}
            if B.UPGRADE_ORDER and now - last_up >= MAINT_UPGRADE_EVERY:
                last_up = now
                for _ in range(len(B.UPGRADE_ORDER)):
                    k = B.UPGRADE_ORDER[up_i % len(B.UPGRADE_ORDER)]
                    up_i += 1
                    if B.upgrade_ok(img, k):
                        c.tap(c.UPGRADE_X[k], c.UPGRADE_Y)
                        acts.append("升級")
                        break
        for i in fired:            # 動過的格子：舊讀數作廢，下次要重新看到才算
            seen.pop(i, None)
            stable.pop(i, None)
            wrong_n.pop(i, None)
            wrong_since.pop(i, None)
        for i in trig_fired:       # 僅巨石觸發格才標記換位動畫保護，避免分解／合成格誤享換位豁免
            last_fired[i] = now
        if acts:
            print(stamp(), "；".join(acts), flush=True)
        if args.seconds and time.time() - start > args.seconds:
            break
        # 有實際動作（不只升級）就回到最快；閒著就每輪多睡 0.25 秒，上限 IDLE_MAX_BOULDER
        busy = any(not a.startswith("升級") for a in acts)
        idle = 0 if busy else idle + 1
        cap = B.IDLE_MAX_BOULDER if B.BOULDER_TRIGGER else B.IDLE_MAX
        if wb.waiting_boss() or wb.wave_state == "boss":
            time.sleep(0.05)       # 王回合全程 20 FPS 緊盯（含等露頭、雙王第 1／2 隻空檔與進扭曲圈爆發），絕不睡 0.8s 錯過王
        elif critical:
            time.sleep(0.15)       # boss 還沒死或下一隻是騎士的前一回合：看得很勤
        elif wb.anchor_pending:
            time.sleep(0.06)       # 單紅剛開火，短等 1 幀確認 50% 換位落點
        elif not any(a.startswith("巨石觸發") for a in acts):   # 剛觸發過就馬上再看一次
            time.sleep(min(cap, B.TICK + 0.25 * idle))


if __name__ == "__main__":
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
            # 長時間跑偶爾會遇到 ADB 斷線之類的例外：記下來、等幾秒重來，別整個停掉
            traceback.print_exc(file=sys.stdout)
            crashes = [t for t in crashes if time.time() - t < 300] + [time.time()]
            ERRORS[0] += 1
            if "--dry" in sys.argv or "--seconds" in sys.argv:
                raise          # 測試模式 → 真的停
            mem = "MemoryError" in traceback.format_exc()
            # 長時間跑不放棄：5 分鐘內錯太多次、或系統記憶體用光 → 等久一點再來
            wait = 60 if (len(crashes) > 5 or mem) else 5
            print(stamp(), f"出錯（5 分鐘內第 {len(crashes)} 次），{wait} 秒後重新開始"
                  + ("：系統記憶體不足" if mem else ""), flush=True)
            time.sleep(wait)
