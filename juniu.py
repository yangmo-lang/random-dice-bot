"""巨扭專用主程式（長時間掛機特化）。

用法（跟 bot.py 一樣，只是固定巨扭牌組）：
    python -X utf8 juniu.py              # 開始跑，Ctrl+C 停止
    python -X utf8 juniu.py --dry        # 只辨識盤面並印出，不操作
    python -X utf8 juniu.py --seconds 60
    python -X utf8 juniu.py --practice-sp

跟 bot.py 的差別：重用 bot.py 的辨識與規劃函式（import bot as B），自己寫精簡主迴圈。
- 拿掉巨扭用不到的東西：卡魂、轉換當增益、養魔劍、轉換調位、版面排完自動停止、--basic。
- 回合／boss／騎士判斷、巨石觸發、召喚、魔劍清錯位、小丑、合成、unstuck、分解、封鎖格、升級、面板、
  健康紀錄的邏輯跟 bot.py 完全一樣。
- 維持期：15 格都排對連續 3 秒就進入，之後不再召喚／合成／小丑／分解，只留巨石觸發與 boss 邏輯，
  升級 10 秒一次、面板 2 秒一次、讀盤只讀巨石格（全盤 5 秒一次）；任一格連續 3 張讀到放錯就回排版期。
- 斷線／當機恢復交給 recover.Watchdog（還沒寫好時用空替身）。
- 45 回合後的 boss 前後畫面每秒存一張到 logs/late/（RECORD_LATE），之後拿來校正 45 回合後的辨識。
"""
import os as _os
_os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")   # 多執行緒時 OpenBLAS 偶爾要不到記憶體而當掉
_os.environ.setdefault("RDBOT_DECK", "巨扭")          # vision.Classifier 只載入巨扭的骰子模板

import argparse
import glob
import os
import re
import sys
import time

import numpy as np

import bot as B
import core as c
import vision
from vision import Classifier
from dash import Dash

B.apply_deck("巨扭")

HERE = os.path.dirname(os.path.abspath(__file__))

# ===== 維持期設定 =====
MAINT_CONFIRM = 3.0        # 15 格都這張圖真的讀到、位置正確，要連續幾秒才進維持期
MAINT_EXIT_N = 3           # 維持期任一格連續幾張真的讀到放錯 → 回排版期
MAINT_UPGRADE_EVERY = 10.0  # 維持期升級檢查間隔（秒）
MAINT_DASH_EVERY = 2.0     # 維持期面板更新間隔（秒）
# 2026-12-18 用 mon4 實測：維持期 read_board 全盤約 20 ms（> 5 ms）→ 每輪只讀 12 顆巨石格，全盤 5 秒讀一次
MAINT_PARTIAL = True
MAINT_FULL_EVERY = 5.0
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

    def tick(self, img, in_battle_now):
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
    """只讀指定幾格（維持期讀巨石格用）。快取方式跟 Classifier.read_board 一樣、共用同一份快取。"""
    cache = clf.__dict__.setdefault("_cache", {})
    want = set(idxs)
    out = {}
    for i, x, y in c.cells():
        if i not in want:
            continue
        crop = c.crop_cell(img, x, y)
        sig = crop[::2, ::2, :3].astype(np.int16)
        hit = cache.get((i, y))
        if hit is not None and np.abs(sig - hit[0]).max() <= vision.CACHE_TOL:
            out[i] = hit[1]
            continue
        name, pip = clf.predict(crop)
        color = vision.boulder_color(crop) if name == "boulder" else None
        out[i] = (name, pip, color)
        cache[(i, y)] = (sig, out[i])
    return out


_late_state = {"last": 0.0, "files": None, "dir": None}


def record_late(img, now, wave_state, out_dir=None):
    """45 回合後（late_mode）且是 boss 前／boss 回合：每秒存一張 jpg 到 logs/late/，總數上限 LATE_MAX
    （超過刪最舊）。回傳存的檔名或 None。"""
    if not RECORD_LATE or wave_state not in ("pre", "boss"):
        return None
    if now - _late_state["last"] < LATE_EVERY or not B.late_mode(img):
        return None
    from PIL import Image
    d = out_dir or LATE_DIR
    _late_state["last"] = now
    try:
        os.makedirs(d, exist_ok=True)
        if _late_state["files"] is None or _late_state["dir"] != d:     # 第一次：記下資料夾裡原有的檔案
            _late_state["files"] = sorted(glob.glob(os.path.join(d, "late_*.jpg")))
            _late_state["dir"] = d
        name = os.path.join(d, time.strftime("late_%Y%m%d_%H%M%S", time.localtime(now))
                            + f"_{int(now * 100) % 100:02d}_{wave_state}.jpg")
        Image.fromarray(np.asarray(img)[:, :, :3]).save(name, quality=LATE_QUALITY)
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
    ap.add_argument("--practice-sp", action="store_true",
                    help="練習模式測試用：SP 不夠召喚時按左上「SP +10000」")
    args = ap.parse_args(argv)
    if not args.dry:
        _prune_logs()
        _tee_log()
        print("省資源：" + B.lower_priority(), flush=True)
    print(f"牌組：{B.DECK_NAME}（巨扭專用主程式）", flush=True)

    clf = Classifier(names=B.DICE)
    start = time.time()
    last_sword = 0.0
    up_i = 0
    last_move = None   # (a, b, 拖之前的 a, 拖之前的 b, 時間)
    banned = {}        # 格 → 封鎖到的時間（被沉默等原因，拖了沒反應）
    decomp = None          # (格, 當時的骰子, 時間)：上次分解，下一輪檢查有沒有成功
    decomp_wait = 0.0      # 冷卻到這個時間前不分解
    last_sp = 0.0
    seen = {}              # 格 → (最後一次認得出來的骰子, 時間)
    stable = {}            # 格 → (骰子, 連續幾張都讀到它)
    idle = 0               # 連續沒事做的輪數（拿來拉長截圖間隔）
    dash = None if args.dry else Dash(B.WANT, B.ZH, B.COLOR_ZH)
    paused = False
    ticks, health_at = 0, time.time()
    off = 0                # 連續幾張不是對戰畫面
    wave_raw, wave_n, wave_state = None, 0, None   # 這張圖讀到的回合類型、連續幾張、確定的類型
    boss_since, boss_out = 0.0, True
    boss_shots = 0         # boss 出場後還要一次放幾顆
    boss_seen = None       # 這個 boss 回合看到 boss 出生的時間
    boss_gone_n = 0        # boss 出生後連續幾張整條路都沒怪（boss 被打掉了）
    knight_next = False    # 下一隻 boss 是騎士
    boss_count = 0         # 這場第幾隻 boss（回到對戰畫面、而且中間停超過 15 秒 = 新的一場，歸零）
    paused_at = 0.0
    last_trig = 0.0        # 上次巨石觸發時間（小怪回合限速用）
    out_since = None       # 有怪但都還沒進扭曲範圍，從什麼時候開始
    trig_at = {}           # 藍巨石格 → 上次觸發時間（同一格 TRIGGER_COOLDOWN 秒內不再觸發）
    tw = B.TriggerWatch()   # 巨石觸發有沒有吃到（被沉默就暫停那對）
    # --- 維持期 ---
    maint = False          # 是不是維持期
    ok_since = None        # 15 格全對從什麼時候開始
    wrong_n = {}           # 格 → 連續幾張真的讀到放錯（維持期用）
    last_full = 0.0        # 上次讀全盤的時間（維持期用）
    last_board = None      # 上一輪的盤面（維持期只讀巨石格時，其他格沿用）
    last_up = 0.0          # 上次升級檢查時間（維持期用）
    dash_at = 0.0          # 上次更新面板（維持期用）
    dash_acts = []         # 維持期兩次面板更新之間累積的動作
    boulder_cells = [i for i in range(15) if B.WANT[i].startswith("boulder")]
    global _WD
    if _WD is None and not args.dry:     # 模組層級：出錯重來時沿用同一個，計數與重開次數限制才不會歸零
        _WD = Watchdog(log=lambda m: print(m, flush=True))
    wd = None if args.dry else _WD
    if wd is not None and hasattr(B, "WD"):
        B.WD = wd                        # bot.health 的健康紀錄會印 wd.summary()
    first = c.screencap()
    import restart_practice
    c.force_layout("practice" if restart_practice.screen_state(first) == "practice" else "coop")
    print(f"盤面座標：{'練習' if c.ROWS_Y == c.ROWS_Y_PRACTICE else '合作'} {c.ROWS_Y}", flush=True)
    while True:
        try:
            img = c.screencap()
        except OSError as e:
            if wd is None or not hasattr(wd, "capture_failed"):
                raise
            wd.capture_failed(e)         # 雷電關了就啟動；否則等一下再試，連續失敗才由例外外殼接手
            try:
                img = c.screencap()
            except OSError:
                raise e
        ticks += 1
        inb = B.in_battle(img)
        if wd is not None:
            wd.tick(img, inb)               # 斷線／當機恢復（需要時會在裡面阻塞處理）
        if not args.dry and time.time() - health_at >= B.HEALTH_EVERY:
            health_at = B.health(ticks, health_at, B.ERRORS)
            if wd is not None and not hasattr(B, "WD"):    # bot.health 沒印恢復摘要時自己補一行
                print(stamp(), "斷線恢復：" + wd.summary(), flush=True)
            ticks = 0
        off = 0 if (args.dry or inb) else off + 1
        if off >= 3 or (paused and off):      # 特效偶爾蓋住 SP 圖示 → 連 3 張都不是才算離開對戰
            if not paused:
                print(stamp(), "不在對戰畫面，暫停動作", flush=True)
                paused = True
                paused_at = time.time()
            if not args.dry and B.sword_menu_open(img):
                c.tap(c.UPGRADE_X[B.DICE.index("sword")], c.UPGRADE_Y)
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
                boss_count = 0             # 停很久 = 換了一場
                knight_next = False
                wave_raw, wave_n, wave_state = None, 0, None
            seen.clear()
            stable.clear()                 # 連續讀數也作廢（換場後同一格可能剛好同樣讀數）
            last_move = decomp = None
            maint, ok_since, last_board = False, None, None   # 換場／重開後重新排版
            wrong_n.clear()
        mode_before = list(c.ROWS_Y)
        c.set_layout(img)
        if c.ROWS_Y != mode_before:
            print(f"盤面座標切換 → {c.ROWS_Y}", flush=True)
            seen.clear()
            maint, ok_since, last_board = False, None, None
            wrong_n.clear()
        # ---- 讀盤 ----
        tnow = time.time()
        if maint and MAINT_PARTIAL and last_board is not None and tnow - last_full < MAINT_FULL_EVERY:
            raw = read_cells(clf, img, boulder_cells)       # 維持期：只讀 12 顆巨石格
        else:
            raw = clf.read_board(img)
            last_full = tnow
        fresh = {i for i, d in raw.items() if d[0] != "unknown"}   # 這張圖真的看到的格子
        board = dict(last_board) if (last_board is not None and len(raw) < 15) else {}
        board.update(raw)
        for i, d in raw.items():           # 同一格連續幾張讀到一樣（分解前確認用）
            if i in fresh:
                prev = stable.get(i)
                stable[i] = (d, prev[1] + 1) if prev and prev[0] == d else (d, 1)
            # 認不出來（unknown）的那張不算數、也不歸零：搜魂的靈魂飄在格子上會一直遮住，
            # 歸零的話那格永遠湊不到 3 張，錯的骰子就一直不分解（使用者 2026-12-16 回報）
        # 狙擊鏡的準星圖示、特效閃一下就會讓骰子暫時認不出來 → 沿用幾秒內最後一次的讀數
        for i, d in raw.items():
            if d[0] == "unknown" and i in seen and tnow - seen[i][1] < B.UNKNOWN_HOLD:
                board[i] = seen[i][0]
            elif d[0] != "unknown":
                seen[i] = (d, tnow)
        if args.dry:
            print(B.show(board))
            return
        last_board = dict(board)
        now = time.time()
        acts = []

        # ---- 維持期進出 ----
        if maint:
            for i in fresh:
                if raw[i][0] == "blocked":
                    continue                # 被王技能的深色方塊蓋住：不算放錯
                wrong_n[i] = 0 if B.fits(i, raw[i]) else wrong_n.get(i, 0) + 1
            bad = [i for i in range(15) if wrong_n.get(i, 0) >= MAINT_EXIT_N]
            if bad:
                desc = "、".join(f"{cell_zh(i)} {B.label(board[i])}（要{B.ZH.get(B.WANT[i].split('_')[0], B.WANT[i])}）"
                                 for i in bad)
                print(stamp(), f"版面跑掉：{desc}，回到排版", flush=True)
                maint, ok_since = False, None
                wrong_n.clear()
        else:
            # 15 格都是這張圖真的看到（不是沿用的舊讀數）而且位置正確，連續 MAINT_CONFIRM 秒
            full = all(i in fresh and B.fits(i, board[i]) for i in range(15))
            ok_since = (ok_since or now) if full else None
            if ok_since and now - ok_since >= MAINT_CONFIRM:
                maint, ok_since = True, None
                wrong_n.clear()
                last_move = decomp = None     # 排版期留下的待確認動作作廢（回排版時才不會拿舊讀數誤判「沒反應」）
                last_full = now
                print(stamp(), "版面排好，進入維持期", flush=True)

        # 巨石觸發最優先：每輪一開始就把所有充滿的藍巨石各拖到一顆紅巨石（回合高時王前搖短，要快）
        fired = set()          # 這輪觸發過的格子，其他動作不要碰（盤面讀數已經舊了）
        hold = False
        boss_wave = False
        if B.BOULDER_TRIGGER and B.KNIGHT_HOLD:
            white, k_gray, k_lit = B.boss_info(img)
            cb = B.card_bonus(img)
            if cb is None:
                wr = wave_raw                       # 認不出來（被遮住、換畫面）：維持原判斷
            elif cb in (3, 6):
                wr = "boss"
            elif white >= B.KNIGHT_HOLD_DOTS and (k_gray or B.BOSS_HOLD_ALL):
                wr = "pre"                          # boss 前一回合（45 回合後每個小怪回合都是）
            else:
                wr = "minion"
            # 連 2 張讀到一樣才換狀態（圓點填色、換回合變暗時會跳來跳去）
            wave_n = wave_n + 1 if wr == wave_raw else 1
            wave_raw = wr
            keep = B.BOSS_KEEP_LATE if B.late_mode(img) else B.BOSS_KEEP_CHARGED
            wave_no = B.wave_number(img)       # 左上「回合 N」（讀不到 = None，退回數 boss）
            # 連 2 張才換狀態；但「boss 前一回合 → boss 回合」看的是右上卡牌（每張都一樣、很穩），1 張就換：
            # 騎士在回合一開始就出生、約 1 秒轉盤面，多等一張（0.5–0.8 秒）就來不及（2026-12-18 mon4 第 15 回合）
            if (wave_n >= 2 or (wr == "boss" and wave_state == "pre")) and wr != wave_state:
                if wr == "pre":
                    # 下一隻是騎士：圖示認得出來，或這場已經數到第 2 隻（下一隻是第 3 隻＝第 15 回合騎士）
                    knight_next = bool(k_gray) or (
                        wave_no + 1 in B.KNIGHT_WAVES if wave_no is not None
                        else boss_count + 1 in B.KNIGHT_BOSS_NO and not B.late_mode(img))
                    acts.append(f"boss 快到了：留 {keep} 顆充滿的藍巨石")
                elif wr == "minion":
                    knight_next = False        # boss 回合結束：騎士標記別帶到下一隻
                elif wr == "boss":
                    boss_count += 1
                    if (wave_no in B.KNIGHT_WAVES if wave_no is not None
                            else boss_count in B.KNIGHT_BOSS_NO and not B.late_mode(img)):   # 讀不到回合數才數 boss
                        knight_next = True     # 合作模式第 3 隻 boss（第 15 回合）實測三場都是騎士
                    acts.append(f"boss 回合（第 {boss_count} 隻{f"、回合 {wave_no}" if wave_no is not None else ""}）：等 boss 出場" + ("（騎士）" if knight_next else ""))
                    boss_since, boss_out, boss_seen, boss_gone_n = now, False, None, 0
                wave_state = wr
            if wave_state == "pre":
                knight_next = (knight_next or bool(k_gray)   # boss 前一回合只要有一張認出騎士圖示就記住
                               or (wave_no is not None and wave_no + 1 in B.KNIGHT_WAVES))
            if B.boss_wave_flag_lit(wave_state, k_lit):
                knight_next = True                          # boss 回合圖示亮起是亮的騎士
            boss_wave = wave_state == "boss"
            hold = wave_state == "pre"
            if boss_wave and not boss_out:
                # boss 從左上或左下出生點出來（畫面跟沒怪背景差很多）才算出場；
                # 騎士：出生約 1 秒就轉盤面 → 一出生就放；其他 boss：等走進格 0／10 扭曲範圍（傷害 180%）再放。
                z = B.path_zones(img) or {"top": 0, "bottom": 0, "warp": 0}   # 練習模式沒有背景 → 靠逾時
                if boss_seen is None and max(z["top"], z["bottom"]) >= B.BOSS_SPAWN_PX:
                    boss_seen = now
                    acts.append("boss 出生" + ("（騎士：立刻放）" if knight_next else "，等它走進扭曲範圍"))
                why = None
                # boss 出生後整條路又變回沒怪（例如隊友先打掉了）：連 2 張就當 boss 沒了，不浪費巨石
                gone = (boss_seen is not None and now - boss_seen > 1.0 and z.get("left", 9999) < B.BOSS_GONE_PX
                        and z.get("band", 9999) < 400 and z.get("exit", 9999) < 600)
                boss_gone_n = boss_gone_n + 1 if gone else 0
                if boss_gone_n >= 2:
                    boss_out, boss_shots = True, 0
                    acts.append("boss 消失了（被打掉），這隻不放")
                elif boss_seen is not None and knight_next:
                    why = "騎士出生"
                elif gone:
                    pass               # 疑似消失：這張先不放，等下一張確認（免得剛好撞到逾時又放一顆）
                elif boss_seen is not None and z["warp"] >= B.BOSS_WARP_PX:
                    why = "boss 進扭曲範圍"
                elif boss_seen is not None and now - boss_seen > B.BOSS_WARP_WAIT:
                    why = f"出生 {B.BOSS_WARP_WAIT:.0f} 秒還沒進扭曲範圍"
                elif now - boss_since > B.BOSS_FALLBACK:
                    why = "逾時"
                if why:
                    boss_out, boss_shots = True, keep
                    acts.append(f"{why}：放 {keep} 顆巨石秒 boss")
            record_late(img, now, wave_state)
        on_field, in_warp, leaking = B.field(img) if B.BOULDER_TRIGGER else (False, False, False)
        if not on_field:
            out_since = None
        if B.BOULDER_TRIGGER and on_field:
            # 場上沒怪就先別放（使用者 2026-12-16：有怪再放巨石技能）
            # 只用這張圖真的看到的讀數觸發（沿用的舊讀數可能早就不是充滿電了），
            # 同一顆藍巨石 TRIGGER_COOLDOWN 秒內不重複觸發（誤判充電時會整輪不睡、狂拖）
            for b, r in tw.check(board, fresh, now):
                acts.append(f"巨石觸發沒反應（被沉默？）：{cell_zh(b)}／{cell_zh(r)} 暫停 {B.TRIG_BAN:.0f} 秒")
            no_trig = set(banned) | tw.banned() | (set(board) - fresh) | {
                i for i, t in trig_at.items() if now - t < B.TRIGGER_COOLDOWN}
            moves = B.plan_boulders_all(board, no_trig)
            if hold:
                # boss 前：留 keep 顆充滿的，多的照常放（使用者 2026-12-16）
                charged = sum(1 for i, d in board.items()
                              if i not in no_trig and d[0] == "boulder" and d[2] == "charged")
                moves = moves[:max(0, charged - keep)]
            if boss_wave and (not boss_out or boss_shots > 0):
                out_since = None   # boss 處理中：小怪「等進扭曲範圍」的計時歸零，boss 放完再重新算
            if boss_wave and not boss_out:
                moves = []         # boss 回合、boss 還沒出來：一顆都不放（使用者 2026-12-16）
            elif boss_wave and boss_shots > 0:
                moves = moves[:boss_shots]     # boss 出場：一次放 keep 顆（一顆就秒），點數高的紅先
                boss_shots -= len(moves)
            elif in_warp or leaking:
                out_since = None
                # 小怪在扭曲範圍內（傷害 180%）或快漏到出口：能放的全放（使用者 2026-12-16：一直漏怪）
                pass
            else:
                # 怪還沒走到扭曲範圍：先留著等它進範圍；等 MINION_WAIT_WARP 秒還沒進，才一次一顆、間隔 MINION_TRIGGER_GAP 秒
                out_since = out_since or now
                moves = (moves[:1] if now - out_since >= B.MINION_WAIT_WARP
                         and now - last_trig >= B.MINION_TRIGGER_GAP else [])
            for b, r, msg in moves:
                last_trig = now
                c.drag_cell(b, r, B.TRIGGER_DRAG_MS)
                acts.append(msg)
                fired |= {b, r}
                trig_at[b] = now
                tw.record(b, r, now)
        has_empty = any(d[0] == "empty" for d in board.values())
        can_summon = False
        keepers = {i for i in range(15) if i in board and board[i][0] not in ("empty", "blocked", "unknown")
                   and B.fits(i, board[i])} if maint else None

        if not maint:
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
            # 魔劍本身不花 SP，但骰子消失後補位要召喚（費用越來越高）。
            # 實測前期一直清 1 點骰，SP 被補位吃光、盤面清空 → 盤沒滿時只砍 2 點以上（減半不會消失）
            # 使用者指定：分解優先，分解冷卻中才用魔劍
            # 前期（正確 < SWORD_MID_AT）：魔劍優先，把 2 點以上的錯位骰砍到 1 點再拿去合
            early = len(keepers) < B.SWORD_MID_AT
            # 等 boss 出生、或下一隻是騎士的前一回合：不用魔劍（一次卡 ~1.1 秒）、不分解（0.3 秒），
            # 騎士出生約 1 秒就轉盤面，主迴圈不能被卡住（2026-12-18 mon2：騎士回合第一輪就在用魔劍）
            critical = (boss_wave and not boss_out) or (hold and knight_next)
            decomp_ready = B.DECOMPOSE and now >= decomp_wait and not decomp
            # 這輪剛拖過巨石就不用魔劍：拖曳後馬上按魔劍鈕，選主人的點擊常被吃掉（選單卡住）
            if (B.sword_phase(board) and (early or not decomp_ready) and not fired and not critical
                    and now - last_sword > B.SWORD_EVERY
                    and any(d[0] == "sword" for d in board.values())):
                v = B.pick_sword_victim(board, fodder - fired)
                if v is not None and has_empty and board[v][1] < 2:
                    v = None      # 盤沒滿：1 點的砍了會消失、要花 SP 補位 → 留給合成
                if v is not None:
                    ok = B.sword_pick(v)
                    last_sword = now
                    acts.append(f"魔劍清除 {B.label(board[v])}（{cell_zh(v)}）" + ("" if ok else "：選單沒關，已取消"))
                    board = clf.read_board(c.screencap())
                    last_board = dict(board)
                    keepers, fodder, need = B.split_board(board)
            # 上一次拖曳後兩格都沒變 → 失敗（例如被王沉默）：目標格封鎖 15 秒、來源格 3 秒
            if last_move and now - last_move[4] > 0.8:
                la, lb, da, db, _ = last_move
                if board[la] == da and board[lb] == db:
                    banned[lb] = now + 15
                    banned[la] = now + 3
                    acts.append(f"{cell_zh(lb)}沒反應，暫停 15 秒")
                last_move = None
            for i in [i for i, t in banned.items() if now > t]:
                del banned[i]
            ban = set(banned) | fired
            usable = fodder - ban
            move = (B.plan_joker(board, usable, need, ban)
                    or (B.plan_merge(board, usable - B.kept_swords(board))
                        if (not has_empty or can_summon) else None))
            # ↑ 有空格又叫不起骰子時不合成：合了只會少一顆骰子、DPS 掉、SP 更少
            if (not move or move[2].startswith("巨石觸發")) and not has_empty:
                move = B.plan_unstuck(board, keepers, fodder - ban) or move
            if decomp and now - decomp[2] > 1.0:
                i, before, _ = decomp
                if board[i] == before:      # 骰子還在：分解冷卻中
                    decomp_wait = now + B.DECOMPOSE_RETRY
                    acts.append("分解冷卻中")
                decomp = None
            # 巨石觸發幾乎每輪都有，不能擋住分解
            # 分解冷卻好了就用（不必等盤面滿）；不分解這輪要拖的骰子
            # 盤沒滿也分解 2 點以上的錯位骰（pick_decompose 會篩），60 秒才一次，SP 負擔小
            if B.DECOMPOSE and not critical and now >= decomp_wait and not decomp and B.decompose_ready(img):
                # 分解會把骰子丟掉：只挑「連續 DECOMPOSE_CONFIRM 張都看到同一顆」的格子，
                # 避免一張誤讀（例如雪球 1 被看成月 7）就把排好的骰子分解掉（使用者 2026-12-16 回報）
                sure = {i for i in fodder - fired
                        if i in stable and stable[i][0] == board[i] and stable[i][1] >= B.DECOMPOSE_CONFIRM}
                i = B.pick_decompose(board, sure)
                if i is not None and not (move and i in move[:2]):
                    try:      # 除錯：存下分解那格的畫面（logs/decomp_時間_格.png）
                        from PIL import Image
                        cx, cy = c.COLS_X[i % 5], c.ROWS_Y[i // 5]
                        Image.fromarray(img[cy - 40:cy + 40, cx - 40:cx + 40, :3]).resize((160, 160)).save(
                            os.path.join(HERE, "logs", time.strftime("decomp_%H%M%S_") + f"{i}.png"))
                    except (OSError, ValueError):
                        pass
                    c.swipe(c.COLS_X[i % 5], c.ROWS_Y[i // 5], *c.DECOMPOSE, 300)
                    decomp = (i, board[i], now)
                    decomp_wait = now + B.DECOMPOSE_COOLDOWN
                    acts.append(f"分解 {B.label(board[i])}（{cell_zh(i)}）")
            if not has_empty and B.UPGRADE_ORDER:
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
                last_move = (a, b, board[a], board[b], now)
                c.drag_cell(a, b)
                acts.append(zh_cells(msg))
                fired |= {a, b}
            if decomp and decomp[2] == now:
                fired.add(decomp[0])
        else:
            # 維持期：不召喚、不合成、不小丑、不分解、不用魔劍；升級 10 秒檢查一次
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
        if acts:
            print(stamp(), "；".join(acts), flush=True)
        if dash:
            try:
                if not maint:
                    dash.update(img, board, keepers if keepers is not None else B.split_board(board)[0], acts, {
                        "分解冷卻": round(max(0.0, decomp_wait - now), 1),
                        "魔劍冷卻": round(max(0.0, B.SWORD_EVERY - (now - last_sword)), 1),
                        "封鎖格": sorted(banned), "可召喚": bool(can_summon)})
                else:
                    dash_acts += acts          # 維持期面板 2 秒一次，動作先累積起來一起送
                    if now - dash_at >= MAINT_DASH_EVERY:
                        dash_at = now
                        dash.update(img, board, keepers, dash_acts, {
                            "分解冷卻": round(max(0.0, decomp_wait - now), 1),
                            "魔劍冷卻": round(max(0.0, B.SWORD_EVERY - (now - last_sword)), 1),
                            "封鎖格": sorted(banned), "可召喚": False})
                        dash_acts = []
            except OSError:
                pass   # 面板讀檔時剛好撞到，下一輪再寫
        if args.seconds and time.time() - start > args.seconds:
            break
        # 有實際動作（不只升級）就回到最快；閒著就每輪多睡 0.25 秒，上限 IDLE_MAX_BOULDER
        busy = any(not a.startswith("升級") for a in acts)
        idle = 0 if busy else idle + 1
        cap = B.IDLE_MAX_BOULDER if B.BOULDER_TRIGGER else B.IDLE_MAX
        if (boss_wave and not boss_out) or (hold and knight_next):
            time.sleep(0.15)       # 等 boss 出生／下一隻是騎士的前一回合：騎士 1 秒就轉盤面，要看得很勤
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
