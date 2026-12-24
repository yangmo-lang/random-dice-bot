"""Random Dice 巨扭牌組（巨石 扭曲 轉換 小丑 魔劍）自動腳本，雷電模擬器 540x960。

用法：
    python -X utf8 bot.py              # 開始跑，Ctrl+C 停止
    python -X utf8 bot.py --dry        # 只辨識盤面並印出，不操作
    python -X utf8 bot.py --seconds 60
    python -X utf8 bot.py --basic      # 只做同種同點合成（不排版面），用來比較

實測機制（練習模式）：
- 藍巨石（充電）充滿時底色變深藍；把它拖到紅巨石（攻擊）上，紅巨石打出
  依目標當前血量比例的傷害，藍巨石電量歸零。
- 魔劍：按底部魔劍升級鈕 →「請選擇魔劍的主人」→ 點一顆骰子。
  10 秒後主人點數減半、魔劍等級 +1。所以主人挑最不重要的骰子，循環養魔劍。
- 轉換：拖到點數比它低的骰子上交換位置，被換的骰子吃攻擊增益。
"""
import os as _os
_os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")   # 多執行緒時 OpenBLAS 偶爾要不到記憶體而當掉

import glob
import argparse
import collections
import itertools
import json
import os
import subprocess
import time

import numpy as np

import core as c
from vision import Classifier
import recover

# ===== 規則設定 =====
# 巨扭是合作打法：自己只負責排版面，升 7 點交給隊友用暗殺「殺」。
# 位置正確的骰子留著不動；放錯位置的是材料，拿去合掉；小丑複製成自己那格要的骰子。
# 最終版面（使用者給的目標位置圖，自己視角）：W=扭曲 R=紅巨石 B=藍巨石
LAYOUT_GRID = [
    "W R B W R",
    "B B R R B",
    "W B R R R",
]
CODE = {"W": "warp", "R": "boulder_red", "B": "boulder_blue"}
WANT = {r * 5 + col: CODE[ch] for r, row in enumerate(LAYOUT_GRID) for col, ch in enumerate(row.split())}
FODDER_ORDER = ["sword", "transfer", "melody", "joker", "boulder_blue", "boulder_red", "warp"]
TRANSFER_TARGETS = ["boulder_red", "warp"]
TRANSFER_EVERY = 0      # 秒；0 = 不用轉換當增益（會打亂版面）
KEEP_TRANSFERS = 0       # 留幾顆轉換調整版面：拖到放錯位置的骰子上，把它換到轉換所在的格子
# 轉換的被動會自己跟較低點數骰子隨機換位，會打亂排好的格子 → 不留，優先合掉或分解
TRANSFER_RELEASE_AT = 12 # 版面正確格數到這個數就不留轉換，當材料處理掉
MAX_REDS = 0             # 最多留幾顆紅巨石，多出來的當成放錯、跟其他錯位一起重抽；0 = 不限。巨扭（旋律）設 6（使用者：6 紅 6 藍）
MAX_REDS_KNIGHT = 0      # 第 15 回合結束以前最多留幾顆紅（0 = 照 MAX_REDS）：藍多，騎士出生那一刻的滿藍才夠。巨扭（旋律）設 3
MELODY_RED_MARGIN = 0.5  # 旋律閒著時，紅＋還缺的巨石×0.5（新巨石一半是紅的）會超過 MAX_REDS，就先拿一顆紅去換點數、重抽顏色
MELODY_SETTLE = 1.5      # 旋律換完點數幾秒內不再用旋律，等畫面變過來；冷卻（實測 LV.1 49.7 秒、LV.5 38.2 秒）看圖就知道，不用計時
MELODY_AGAIN = 3.0       # 旋律拖了沒反應：先等這麼久再試一次（沒拖到，或冷卻只剩最後一點看不出來）
MELODY_RETRY = 50.0      # 連兩次都沒反應：等一輪冷卻再試，這段時間照樣可以合掉、砍掉、分解掉它
BOULDER_TRIGGER = True   # 藍巨石充滿 → 拖到紅巨石（維持期單紅固定目標）放傷害
TRIGGER_DRAG_MS = 70      # 巨石觸發拖曳時間（毫秒）：30 FPS 模擬器至少跨 2 幀（45ms 偶爾被吃掉拖曳）
BOULDER_SAME_PIP_OK = True   # 2026-12-16 實測藍滿2→紅2 不會合成（只觸發＋紅藍換位）
USE_SWORD_MASTER = False # 舊用法（養魔劍），不用
SWORD_CLEAR = True       # 魔劍主人選放錯位置的 1 點骰子：10 秒後減半 → 消失，用來清版
KEEP_SWORDS = 1          # 留幾顆魔劍在盤上才按得出魔劍鈕
SWORD_FROM = 0           # 從前期就用魔劍清錯位骰（使用者 2026-12-16 改）
SWORD_MID_AT = 8         # 正確格數未到這個數是前期：魔劍只打 2 點以上的錯位骰
SWORD_EVERY = 11.0
MASTER_ORDER = ["transfer", "joker", "sword", "boulder_blue", "warp", "boulder_red"]
UPGRADE_ORDER = [0, 1]   # 盤面滿時每輪輪流升級：0=巨石 1=扭曲（魔劍鈕會跳選主人，別放）
UPGRADE_WAIT = 0.0       # 排版時升級鈕要亮滿幾秒才按（牌組設定檔指定）。升一級的 SP 夠召喚一兩次，先等幾秒存 SP，空格才不用乾等
PRIORITY_CELLS = []       # 優先排好的格子（牌組設定檔指定）。巨扭、月劍扭用 [10]：格 10 左下扭曲的範圍蓋住左下出生點往上的路，boss 一出生就在範圍內（使用者 2026-12-16）
DECOMPOSE = True         # 卡住時把放錯位置的骰子拖到召喚鈕下方分解
SAVE_DECOMP = True       # 分解時存截圖到 logs/decomp_*.png（sim.py 離線模擬時會關掉）
DECOMPOSE_COOLDOWN = 60.0  # 分解冷卻 60 秒
DECOMPOSE_CONFIRM = 3    # 分解前同一格要連續幾張讀到同一顆骰子
DECOMPOSE_RETRY = 5.0    # 分解沒成功（冷卻計算有誤差）就等幾秒再試
JOKER_HOLD_AT = 10       # 排好幾格以後，錯位的小丑先留著等隊友（倒轉殺）打高，升到同點就能複製
JOKER_HOLD = 45.0        # 小丑剛出現、或剛升過點之後最多等幾秒；都沒再升才分解
HELP_MIN = 3             # 這場看過隊友打高幾次才等小丑；隊友不是倒轉殺就不等，白等會讓收尾慢一成
STUCK_SEC = 12.0         # 盤面滿、什麼都合不了幾秒（比魔劍冷卻久）→ 1 點雜物也拿去分解，不然會永遠卡住
UNKNOWN_HOLD = 6.0       # 認不出來的格子沿用幾秒內的舊讀數
SUMMON_TAPS = 2
TICK = 0.5
TRIGGER_COOLDOWN = 1.0  # 同一顆藍巨石觸發後幾秒內不再當來源（誤判充電時防狂拖）
BOSS_TRIGGER_COOLDOWN = 0.45  # Boss 全灌期間縮短來源冷卻（需 > TRIG_CHECK=0.40，確保沉默偵測不會被覆蓋）
MINION_WARP_PX = 950     # 扭曲範圍那段路跟背景差這麼多 = 有小怪在範圍內（3 顆 7 星扭曲光圈底噪約 600–670，門檻須高於底噪）
BAND_ON_PX = 750         # 中間共用橫路跟背景差這麼多 = 有怪（格 0＋格 3 皆為 7 星扭曲時空路光圈底噪 411–429、雷射／傷害浮字殘影最高 590）
MINION_WAIT_WARP = 5.0   # 有怪但還沒進扭曲範圍：先留著等它進範圍（範圍內 180% 秒殺、範圍外常打不死），
                         # 等這麼久還沒進才每 MINION_TRIGGER_GAP 秒放一顆。2026-12-18 mon4：這種狀態平均 2.3 秒、9 成 ≤5 秒，
                         # 46/55 次接著就進範圍
MINION_TRIGGER_GAP = 2.0  # 小怪回合巨石一次只放一顆，間隔幾秒（使用者 2026-12-16：小怪層慢慢放；
                          # 2026-12-18 使用者改「打有效傷害為主」→ 先等 MINION_WAIT_WARP 秒讓怪進扭曲範圍）
MINION_WARP_GAP = 0.5     # 維持期單紅模式：小怪在扭曲內（未快漏怪、非王波）至少間隔幾秒放一顆，減少無謂換位
HIT_SETTLE = 0.6          # 剛打過的紅巨石，幾秒內不再拿同點數的滿藍打它（換位了就會變成合成，見 _unsettled_pairs）
ANCHOR_SETTLE_MAX = 0.45  # 單紅模式觸發後，最多等幾秒讓畫面反映 50% 換位／放電結果（> TRIG_CHECK 0.40）
LEAK_GAP = 0.6            # 45 回合前、boss 前一回合：漏怪急救打一發之後，等幾秒看打死了沒才補下一發。拖完約 0.4 秒畫面才看得到結果，
                          # 每輪（約 0.25 秒）都補的話第二發一定是瞎打；出口警戒段走完要 2.5–3 秒，等得起。
                          # 2026-12-23 01:06 那場：騎士前 8 秒、2 秒各連打兩發，騎士出生時只剩 3 顆滿藍，整盤被換掉
BOSS_HOLD_ALL = True    # 每隻 boss 都留：boss 前一回合起留充滿藍巨石，boss 一出生立刻全灌死
BOSS_LIT_DELTA = 25      # boss 圖示比前一回合亮這麼多 = boss 出場了
BOSS_SPAWN_PX = 800      # 左下出生區跟背景差這麼多像素 = boss 真正現身可鎖定（傳送門空轉／剛冒頭無敵動畫 330–552 不可提前開火以免前幾發打空，真正現身 ≥864）
BOSS_WARP_PX = 950       # 扭曲範圍門檻（3 顆 7 星扭曲光圈底噪 ≤667）
BOSS_GONE_PX = 1500     # boss 出生後左邊路線差異低於這個（加上橫路、出口也沒怪）= boss 沒了
BOSS_FALLBACK = 15.0     # boss 回合開始幾秒還沒偵測到出場，就當作出來了（練習模式沒有背景圖）
BOSS_KEEP_CHARGED = 2   # 前期一般單王前一回合留幾顆充滿的藍巨石（依場上藍總數動態封頂，至少留藍清小怪）
BOSS_KEEP_KNIGHT = 5    # 第 14 回合（騎士前）留 5 顆充滿藍巨石避免被轉盤（一發剩 42～53% 血、出生 2 秒就轉盤，階級低的帳號 4 發不夠）
KNIGHT_SPARE = 0        # 第 14 回合：不夠留時，還准放幾顆清小怪。以前是 1，藍巨石一起充滿的那一刻（騎士出生前 5 秒）就白打一顆；0 = 快漏了才打
KNIGHT_PRE_SEC = 18.0   # 第 14 回合開始後，騎士最快幾秒出生（27 場 18～27 秒）；這之前充得回來的藍巨石可以先打，不算在留的裡面
CHARGE_SEC = 21.0       # 1 點藍巨石充滿要幾秒，n 點 = 這個 ÷ n。階級越高越快（實測階級 9 是 21.0 秒、階級 12 是 15.1 秒），
                        # 所以開局後自己量（WaveBossTracker.charge_sec），量到 5 次以前先用這個慢的
CHARGE_SLACK = 1.0      # 估「來不來得及充滿」時多算幾秒
BOSS_KEEP_LATE = 6      # 45 回合後雙 boss（含第 44 回合）：最多留 6 顆（依 total_blues-2 動態封頂：7 藍留 5、8 藍留 6，讓第 1、2 隻王各有 3 發齊射；快漏怪時解除保留）
BOSS_WARP_RESERVE = 0   # 零延遲出生秒殺：4500+ 回合王前搖僅 1.0 秒、走進圈前就會放技能，不等進圈直接在傳送門露頭當幀並行連發秒掉
BOSS_WARP_WAIT = 0.0    # 不等進圈（保留常數供調參）
BOSS_LATE_BURST_CAP = 1 # 45+ 雙王永續定頻連射每輪 1 發：高血量王（793m+）在格 10 扭曲圈外打不死、進 7 星扭曲圈則 1 發 103.5% 秒殺；
                        # 搭配 BOSS_SHOT_SETTLE=0.35s，即使只剩 6 顆藍也能 6×0.35=2.10s > 2.0s 充能達成「零斷火永續機槍」，
                        # 涵蓋 100%–300% 速進圈秒殺第 1、2 隻王，且比盲刷巨扭2.0（0.55s＋1s 停火空窗）更快更穩
BOSS_SHOT_SETTLE = 0.35 # 45+ 雙王每發間隔（秒）：快漏怪（leaking）與前期（<45 回合）單王不受限制
KNIGHT_KIND = 3         # 合作模式 boss 固定 9 隻輪替（見 boss_kind），騎士排第 3：第 15 回合，45 回合後是 51、69、87、105…
KNIGHT_HOLD = True      # 騎士 boss 前留著充滿的藍巨石不放，騎士出現再一次全放秒掉
KNIGHT_HOLD_DOTS = 3    # 上方 boss 進度圓點白了幾顆（= 再幾回合到 boss）就開始留；3 = 第 14 回合
IDLE_MAX = 2.0         # 一直沒事做（只剩升級）時，截圖間隔慢慢拉長到這麼久，省模擬器資源
IDLE_MAX_BOULDER = 0.8 # 有巨石觸發的牌組：回合高時王前搖短，不能睡太久
STOP_WHEN_DONE = False   # 版面 15 格都排對就自動停止（月劍扭／月劍魂用）
STOP_CONFIRM = 3.0       # 每格都要維持讀對幾秒才停（避免一張誤讀就停）
DICE = ["boulder", "warp", "transfer", "joker", "sword"]  # 牌組順序 = 練習模式調色盤順序 = 底部升級鈕順序
DECK_NAME = "巨扭"
# ====================
# 上面是預設值（巨扭）。牌組設定檔 decks/<名稱>.json 會蓋掉這些值：
# 用 --deck 名稱，或環境變數 RDBOT_DECK（啟動器 launcher.py 會設）。

DECK_DIR = c.res_dir("decks")
STRATEGIES = {"layout", "rewind"}   # layout = 照版面排；rewind = 倒轉殺（daozhuan.py，參數在牌組檔的 "rewind" 區塊，由 daozhuan 讀）


def apply_deck(name_or_path):
    """讀牌組設定檔，覆蓋上面的規則設定。"""
    global LAYOUT_GRID, CODE, WANT, DICE, DECK_NAME
    path = name_or_path if name_or_path.endswith(".json") else os.path.join(DECK_DIR, name_or_path + ".json")
    with open(path, encoding="utf-8") as f:
        deck = json.load(f)
    if deck.get("strategy", "layout") not in STRATEGIES:
        raise SystemExit(f"牌組 {deck.get('name')} 的打法 {deck.get('strategy')} 還沒寫")
    DECK_NAME = deck.get("name", os.path.basename(path)[:-5])
    DICE = deck.get("dice", DICE)
    ZH.update(deck.get("zh", {}))
    LAYOUT_GRID = deck.get("layout", LAYOUT_GRID)
    CODE = deck.get("codes", CODE)
    WANT = {r * 5 + col: CODE[ch] for r, row in enumerate(LAYOUT_GRID) for col, ch in enumerate(row.split())}
    g = globals()
    g["MAX_REDS"], g["MAX_REDS_KNIGHT"], g["UPGRADE_WAIT"] = 0, 0, 0.0      # 切換牌組時先歸零，避免旋律牌組設定殘留到其他牌組
    for k, v in deck.get("settings", {}).items():
        if k not in g or not k.isupper():
            raise SystemExit(f"牌組設定檔有不認得的設定：{k}")
        g[k] = v
    return deck


ZH = {"boulder": "巨石", "warp": "扭曲", "transfer": "轉換", "melody": "旋律", "joker": "小丑",
      "sword": "魔劍", "empty": "空", "blocked": "擋",
      "assassin": "暗殺", "echo": "回音", "timewinder": "時光", "metastasis": "轉移"}   # 後四個是倒轉殺的骰子（metastasis 轉移 ≠ transfer 轉換）
COLOR_ZH = {"red": "紅", "blue": "藍", "charged": "滿", "cooling": "冷"}     # cooling = 冷卻中的旋律

if os.environ.get("RDBOT_DECK"):      # 要放在 ZH 定義之後
    apply_deck(os.environ["RDBOT_DECK"])


PRACTICE_SP_BTN = (60, 53)


def now_sp_ok(img):
    """確認是練習模式畫面（左上有 SP +10000 鈕）才按。"""
    import restart_practice
    return restart_practice.screen_state(img) == "practice"


class _Tee:
    def __init__(self, *fs):
        self.fs = fs

    def write(self, x):
        for f in self.fs:
            try:
                f.write(x)
                f.flush()
            except (OSError, ValueError):
                pass

    def flush(self):
        pass


def _prune_files():
    """除錯檔只留最新的一批（每次啟動清一次），免得越堆越多。"""
    import glob
    here = c.app_dir()
    for pattern, keep in (("logs/bot_*.log", 30), ("logs/decomp_*.png", 200)):
        fs = sorted(glob.glob(os.path.join(here, pattern)), key=os.path.getmtime)
        for f in fs[:-keep]:
            try:
                os.remove(f)
            except OSError:
                pass


def _tee_log():
    """輸出同時存到 logs/bot_日期_時間.log（啟動器關掉後還能查）。"""
    import sys
    if isinstance(sys.stdout, _Tee):     # 出錯重來時不要再開一份
        return
    d = os.path.join(c.app_dir(), "logs")
    os.makedirs(d, exist_ok=True)
    f = open(os.path.join(d, time.strftime("bot_%Y%m%d_%H%M%S.log")), "a", encoding="utf-8")
    sys.stdout = _Tee(sys.stdout, f)


POPUP_OK = (270, 592)   # 「通知」對話框的黃色確認鈕


def popup_ok(img):
    """遊戲的「通知」對話框（例如網路斷線時的「網路連線不穩定，遊戲將重新連線」）：
    中間淺灰面板 + 下方黃色確認鈕。位置從 2026-12-16 使用者截圖換算。
    合作的「加入」視窗（輸入房間編號）確認鈕在同一個位置：有輸入框就不是通知。以前每 2 秒按一次確認，
    鍵盤一直被關掉，腳本先開著的話第二台打不進編號（2026-12-23 兩台測試發現）。"""
    if img.shape[0] < 960:
        return False
    # 輸入框的左右兩端，灰藍色。通知自己也有一塊灰框 (211, 215, 223)，只差 12：
    # 門檻以前是 14，斷線通知也被當成有輸入框，一直不按確認（2026-12-23 手機版測試時發現）
    box = img[438:458, [112, 124, 416, 428], :3].astype(int)
    if abs(box - (199, 207, 223)).max() < 6:
        return False
    px = img[565:620, 200:340, :3]
    yellow = ((px[:, :, 0] > 230) & (px[:, :, 1] > 150) & (px[:, :, 1] < 200) & (px[:, :, 2] < 80)).mean()
    panel = img[400:520, 80:460, :3].mean()
    return yellow > 0.5 and panel > 190


def sword_pick(v):
    """按魔劍鈕 → 確認選單有開 → 點第 v 格當主人。點完確認「請選擇魔劍的主人」選單關了；沒關
    就再按魔劍鈕取消（最多補按 2 次），免得選單蓋住 SP 圖示讓 bot 以為離開對戰而卡住。
    回傳 "ok"（成功）／"not_open"（選單沒開，通常在冷卻中）／"cancelled"（選單開了但點目標沒關，已取消）。"""
    k = DICE.index("sword")
    c.tap(c.UPGRADE_X[k], c.UPGRADE_Y)
    c.sleep(0.5)
    if not sword_menu_open(c.screencap()):
        return "not_open"      # 選單根本沒開（冷卻中、魔劍剛消失或點擊被吃掉），不要盲點盤面
    c.tap(c.COLS_X[v % 5], c.ROWS_Y[v // 5])
    c.sleep(0.35)
    for _ in range(2):
        if not sword_menu_open(c.screencap()):
            return "ok"
        c.tap(c.UPGRADE_X[k], c.UPGRADE_Y)
        c.sleep(0.3)
    return "cancelled"


def sword_menu_open(img):
    """「請選擇魔劍的主人」選單開著：盤面外圍一圈亮紫框（左邊框 x80–86）。
    實測練習模式 (214,121,255)、合作暗青底色 (197–209, 140, 205–223)；
    同時檢查 B-G>40 且 R-G>35，1,713 張實戰圖（含載入畫面紫龍）0 誤判、100% 命中合作與練習魔劍選單。"""
    px = img[470:730, 80:87, :3].astype(np.int16)
    purple = ((px[:, :, 0] > 175) & (px[:, :, 2] > 190) & (px[:, :, 1] < 165)
              & (px[:, :, 2] - px[:, :, 1] > 40) & (px[:, :, 0] - px[:, :, 1] > 35))
    return int(purple.any(axis=1).sum()) >= 120


HEALTH_EVERY = 300.0     # 幾秒記一次健康狀況
ERRORS = [0]             # 出錯重來的次數（__main__ 會加）


BOT_PRIORITY = True      # bot 自己：高於標準優先權＋Windows 效率模式。一輪只算十幾毫秒，整場約占一顆核心的 5%，搶不到別人的 CPU；
                         # 以前是低於標準，電腦滿載時最久停過 10.7 秒沒動作，怪就漏了（2026-12-23 第 66 回合）
STALL_LOG = IDLE_MAX + 0.5  # 對戰中兩輪之間隔超過幾秒就記一行；閒著時本來就隔 IDLE_MAX 秒，不能算停頓
LD_LOW_PRIORITY = False  # 不降級雷電核心優先權：避免雙開或高負載時 Android 網路心跳逾時斷線
LD_AFFINITY = None       # 絕不強制綁核（Intel 混合架構對 VirtualBox Ring-0 VT-x 硬鎖 E-core 易造成整機死當與 VM 當機）


def _eco(pid):
    """Windows 11 效率模式（EcoQoS）：SetProcessInformation(ProcessPowerThrottling)。"""
    import ctypes
    from ctypes import wintypes as W

    class PPTS(ctypes.Structure):
        _fields_ = [("Version", W.ULONG), ("ControlMask", W.ULONG), ("StateMask", W.ULONG)]
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x0200, False, pid)          # PROCESS_SET_INFORMATION
    if not h:
        return False
    try:
        st = PPTS(1, 1, 1)                           # EXECUTION_SPEED 節流 = 開
        return bool(k.SetProcessInformation(h, 4, ctypes.byref(st), ctypes.sizeof(st)))
    finally:
        k.CloseHandle(h)


_LD_PROCS = []   # 快取雷電行程（Ld9BoxHeadless.exe／dnplayer.exe），避免每次掃描全系統 350 個行程（約 500 ms）


def _ld_procs(psutil):
    global _LD_PROCS
    names = ("Ld9BoxHeadless.exe", "dnplayer.exe")
    alive = []
    for p in _LD_PROCS:
        try:
            if p.is_running() and p.name() in names:
                alive.append(p)
        except (psutil.Error, OSError):
            pass
    if alive:
        _LD_PROCS = alive
        return alive
    found = []
    for p in psutil.process_iter(["name"]):
        if p.info["name"] in names:
            found.append(p)
    _LD_PROCS = found
    return found


def _avail_commit_mb():
    """Windows 可用提交記憶體（MB）。用 GlobalMemoryStatusEx 只要 ~0.03 ms（psutil.swap_memory 要 350–630 ms）。"""
    import ctypes

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
            ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
        ]
    ms = MEMORYSTATUSEX(dwLength=ctypes.sizeof(MEMORYSTATUSEX))
    if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms)):
        return ms.ullAvailPageFile / 2**20
    return None


_BOT_PRIO_DONE = False
_HEALTH_N = 0


_ECORE_CACHE = [False, None]   # [已查詢?, E-core 邏輯核心清單或 None]


def _resolve_affinity():
    """把 LD_AFFINITY 解析成邏輯核心編號清單；"auto" 時偵測 Intel/混合架構的 E-core（取最後 4 顆）。"""
    if not LD_AFFINITY:
        return None
    if LD_AFFINITY != "auto":
        return list(LD_AFFINITY)
    if _ECORE_CACHE[0]:
        return _ECORE_CACHE[1]
    _ECORE_CACHE[0] = True
    try:
        import ctypes
        import struct
        from ctypes import wintypes as W
        k32 = ctypes.windll.kernel32
        n = W.DWORD(0)
        k32.GetSystemCpuSetInformation(None, 0, ctypes.byref(n), 0, 0)
        if n.value:
            buf = (ctypes.c_ubyte * n.value)()
            if k32.GetSystemCpuSetInformation(buf, n.value, ctypes.byref(n), 0, 0):
                off, effs = 0, []
                while off < n.value:
                    size, typ = struct.unpack_from("<II", buf, off)
                    if typ == 0:
                        _, _, lpi, _, _, _, eff = struct.unpack_from("<IHBBBBB", buf, off + 8)
                        effs.append((lpi, eff))
                    off += size
                # 同時有不同 EfficiencyClass 才是混合架構（P-core > 0，E-core == 0）
                classes = {e for _, e in effs}
                if len(classes) > 1:
                    low = min(classes)
                    ecores = [lpi for lpi, e in effs if e == low]
                    if len(ecores) >= 4:
                        _ECORE_CACHE[1] = ecores[-4:]
    except Exception:
        pass
    return _ECORE_CACHE[1]


class LoopGap:
    """量對戰中主迴圈兩輪之間隔多久：停頓要當場留紀錄，不然只能事後從截圖時間反推。"""

    def __init__(self):
        self.last = None         # 上一輪的時間；不在對戰中＝None
        self.n, self.worst = 0, 0.0

    def tick(self, now, battle):
        gap = now - self.last if battle and self.last is not None else 0.0
        self.last = now if battle else None
        if gap > STALL_LOG:
            self.n += 1
            self.worst = max(self.worst, gap)
            print(time.strftime("%H:%M:%S"), f"停頓：隔了 {gap:.1f} 秒才輪到下一輪（電腦太忙，或上一個動作卡住）", flush=True)
        return gap


GAP = LoopGap()


def tune_priority():
    """bot 自己調成高於標準優先權＋效率模式（啟動時套一次；若未來啟用雷電優先權／綁核則健康檢查時重套）。回傳說明字串。"""
    global _BOT_PRIO_DONE
    if (_BOT_PRIO_DONE or not BOT_PRIORITY) and not LD_LOW_PRIORITY and not LD_AFFINITY:
        return ""
    out = []
    try:
        import psutil
    except ImportError:
        return "沒有 psutil，略過"
    aff = _resolve_affinity()
    if BOT_PRIORITY and not _BOT_PRIO_DONE:
        try:
            me = psutil.Process()
            me.nice(psutil.ABOVE_NORMAL_PRIORITY_CLASS)
            if aff:
                me.cpu_affinity(aff)
            out.append("bot 高於標準" + ("＋效率模式" if _eco(me.pid) else ""))
            _BOT_PRIO_DONE = True
        except (psutil.Error, OSError):
            pass
    if LD_LOW_PRIORITY or aff:
        n = 0
        for p in _ld_procs(psutil):
            try:
                if LD_LOW_PRIORITY and p.nice() != psutil.BELOW_NORMAL_PRIORITY_CLASS:
                    p.nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)
                if aff and p.cpu_affinity() != aff:
                    p.cpu_affinity(aff)
                n += 1
            except (psutil.Error, OSError):
                pass
        out.append(f"雷電 {n} 個程序低優先" + (f"、綁定 E-core {aff}" if aff else ""))
    return "、".join(out)


def health(ticks, since, errors_box):
    """每 HEALTH_EVERY 秒印一行：截圖方式、每秒幾輪、雷電記憶體、系統可用提交記憶體、錯誤次數。"""
    global _HEALTH_N
    now = time.time()
    _HEALTH_N += 1
    tune_priority()                  # 雷電可能重開過，再套一次
    if _HEALTH_N % 6 == 0:           # 每 30 分鐘清一次除錯檔（啟動時已清過，省背景磁碟掃描）
        _prune_files()
    st = dict(c.STATS)
    msg = (f"健康：每秒 {ticks / max(1e-6, now - since):.1f} 輪｜截圖 視窗 {st['window']}（其中放大 {st.get('scaled', 0)}）、adb {st['adb']}"
           f"｜視窗還原 {st['restored']}、調大小 {st.get('resized', 0)}｜出錯重來 {errors_box[0]}"
           f"｜停頓 {GAP.n} 次" + (f"（最長 {GAP.worst:.1f} 秒）" if GAP.n else "") +
           f"｜恢復：{WD.summary() if WD else '無'}")
    try:
        import psutil
        ld_mb = WD.b.ld_mem_mb() if (WD is not None and hasattr(WD, "b") and hasattr(WD.b, "ld_mem_mb")) else None
        if ld_mb is None:
            ld = 0
            for p in _ld_procs(psutil):
                try:
                    if p.name() == "Ld9BoxHeadless.exe":
                        ld += p.memory_info().private
                except (psutil.Error, OSError):
                    pass
            ld_mb = ld / 2**20
        avail = _avail_commit_mb()
        if avail is None:
            avail = psutil.virtual_memory().available / 2**20
        msg += f"｜雷電 {ld_mb:.0f} MB｜可用記憶體約 {avail:.0f} MB"
    except Exception:
        pass
    print(time.strftime("%H:%M:%S"), msg, flush=True)
    if st["adb"] > HEALTH_ADB_WARN.get("last", 0):
        print(time.strftime("%H:%M:%S"),
              f"警告：有 {st['adb'] - HEALTH_ADB_WARN.get('last', 0)} 張改用 adb 截圖（會漏雷電記憶體）："
              f"{st['win_err'] or '原因不明'}。雷電視窗別最小化。", flush=True)
        HEALTH_ADB_WARN["last"] = st["adb"]
    return now


HEALTH_ADB_WARN = {}


WD = None    # 斷線／當機恢復（recover.Watchdog）；模組層級，出錯重來時沿用同一個，計數與重開次數限制才不會歸零


def in_battle(img):
    """對戰畫面才有左下 SP 圖示（實測固定色 133,201,204；練習、合作都一樣）。
    大廳、商店、結算、Android 桌面都沒有 → 不要動作，免得點到別的東西。"""
    if img.shape[0] < 812 or img.shape[1] < 540:
        return False
    px = img[795:812, 75:100, :3]
    s = px.sum(axis=(0, 1))
    n = px.shape[0] * px.shape[1]
    return (abs(int(s[0]) - 133 * n) < 25 * n
            and abs(int(s[1]) - 201 * n) < 25 * n
            and abs(int(s[2]) - 204 * n) < 25 * n)


# 合作模式第一隻 boss 的固定輪替（2026-12-22 用四份實錄核對：第 1–56、73–105、809–845 回合全部吻合）。
# 名稱是圖示的樣子；45 回合後同時出的第二隻是「+?」，種類看不到。詳見 boss圖鑑.md。
BOSS_KIND_ZH = {1: "蛇", 2: "牛角面具", 3: "騎士", 4: "三孔菱形", 5: "獅子", 6: "笑臉", 7: "八角環", 8: "三葉機械", 9: "眼鏡蛇"}


def boss_no(wave):
    """第 wave 回合出的是本場第幾隻 boss（只算第一隻）；不是 boss 回合回 None。
    第 45 回合以前每 5 回合一隻，之後奇數回合一隻。"""
    if wave is None or wave < 5:
        return None
    if wave <= 45:
        return wave // 5 if wave % 5 == 0 else None
    return 9 + (wave - 45) // 2 if wave % 2 == 1 else None


def boss_kind(wave):
    """第 wave 回合第一隻 boss 的種類 1–9（BOSS_KIND_ZH）；不是 boss 回合回 None。"""
    n = boss_no(wave)
    return None if n is None else (n - 1) % 9 + 1


BOSS_DIR = c.res_dir("templates_boss")
_BOSS = {}


def _icon_feat(a):
    v = a.astype(np.float32).ravel()
    v -= v.sum() / v.size
    return v / (float(v @ v) ** 0.5 + 1e-6)


_LATE = {}                      # 45 回合後上方資訊列的模板（第一次用到才載入）
_LATE_LAST = [None, False]      # 上一張「+?」附近的黑框遮罩與判斷結果：畫面沒變就沿用
LATE_PLUS_MIN = 0.4             # 「+?」黑框相似度門檻：46 回合以後最低 0.60、45 回合以前最高 0.15
LATE_ICON_MIN = 0.7             # 45 回合後 boss 圖示：最像的那種至少要這麼像（褐色天空時約 0.8，平常 0.99）
LATE_ICON_LEAD = 0.05           # 而且比第二名多這麼多才算認出來


def _unit(a):
    """每一列減平均、除以長度（之後相乘就是相關係數）。"""
    a = a - a.mean(axis=-1, keepdims=True)
    return a / np.sqrt(np.maximum((a * a).sum(axis=-1, keepdims=True), 1e-6))


def _late_templates():
    if not _LATE:
        p, q = (os.path.join(BOSS_DIR, k + ".npy") for k in ("late_plus", "late_icons"))
        _LATE["plus"] = _unit(np.load(p).astype(np.float32).ravel()) if os.path.exists(p) else None
        yy, xx = np.mgrid[0:50, 0:50]
        _LATE["mask"] = ~((yy >= 49 - (xx - 18) * 0.60) & (yy >= 26))     # 右下角是背景圓盤的白色光暈，不拿來比
        _LATE["icons"] = _unit(np.load(q).astype(np.float32)[:, _LATE["mask"]]) if os.path.exists(q) else None
    return _LATE


def late_mode(img):
    """45 回合後（上方只剩 1 顆圓點＋boss 圖示＋「+?」，雙 boss）。
    認「+?」兩個字的黑框，跟背景顏色無關：2026-12-22 第 73–76、101–105 回合天空是褐色，
    舊做法（看第一顆圓點的位置是不是藍天）整回合都判錯。"""
    T = _late_templates()["plus"]
    if T is None or img.shape[0] < 51 or img.shape[1] < 385:
        return False
    m = img[15:51, 330:385, :3].max(axis=2) < 70
    if _LATE_LAST[0] is not None and np.array_equal(m, _LATE_LAST[0]):
        return _LATE_LAST[1]
    w = np.lib.stride_tricks.sliding_window_view(m, (34, 34)).reshape(-1, 34 * 34).astype(np.float32)
    n = w.sum(axis=1)
    s = (w @ T) / np.sqrt(np.maximum(n - n * n / w.shape[1], 1e-6))
    _LATE_LAST[0], _LATE_LAST[1] = m, bool(s.max() >= LATE_PLUS_MIN)
    return _LATE_LAST[1]


def late_boss_icon(img):
    """45 回合後上方那隻 boss 是哪一種：回傳 (種類 1–9 或 None, 相似度, 領先第二名多少)。
    比的是「沒有顏色」的輪廓（圖示是灰白色、背景有顏色），圖示暗、亮、閃白都一樣；
    模板 templates_boss/late_icons.npy 由 2026-12-22 第 78–95 回合平均而成。"""
    L = _late_templates()
    if L["icons"] is None or img.shape[0] < 62 or img.shape[1] < 356:
        return None, 0.0, 0.0
    a = img[0:62, 280:356, :3].astype(np.float32)
    ch = a.max(axis=2) - a.min(axis=2)
    ch = 1 - np.clip(ch / max(25.0, 0.8 * float(np.percentile(ch[4:56], 70))), 0, 1)
    crops = np.stack([ch[6 + dy:56 + dy, 12 + dx:62 + dx][L["mask"]] for dy in (-1, 0, 1) for dx in range(-4, 5)])
    s = (_unit(crops) @ L["icons"].T).max(axis=0)
    o = np.argsort(-s)
    best, lead = float(s[o[0]]), float(s[o[0]] - s[o[1]])
    return (int(o[0]) + 1 if best >= LATE_ICON_MIN and lead >= LATE_ICON_LEAD else None), best, lead


def boss_info(img, check_icon=True):
    """畫面上方 boss 進度：回傳 (白點數 0–4, 下一隻是騎士?, 騎士亮了=騎士回合?)。
    4 顆圓點（x 268/289/310/331, y 31）每過一回合白一顆；右邊圖示是下一隻 boss，boss 回合時變亮。
    圖示模板在 templates_boss/（2026-12-16 合作實錄：騎士灰色相似度 1.00、其他 boss ≤0.78）。"""
    if not _BOSS:
        for k in ("knight_gray", "knight_lit"):
            p = os.path.join(BOSS_DIR, k + ".npy")
            if os.path.exists(p):
                _BOSS[k] = _icon_feat(np.load(p))
    late = late_mode(img)
    if late:
        # 45 回合後：每 2 回合一次雙 boss（47、49、51…），上方只剩 1 顆圓點（x 282）＋「+?」。
        # 雙 boss 回合圓點純白（81 像素的 75 百分位 ≥ 250 ⇔ 至少 21 像素 ≥ 250，免 np.percentile 開銷）
        white = 4 if int((img[27:36, 278:287, :3].min(axis=2) >= 250).sum()) >= 21 else 3
    else:
        dots = [img[28:35, x - 3:x + 4, :3].mean() for x in (268, 289, 310, 331)]
        top = max(dots)
        white = sum(d >= top - 10 for d in dots) if top > 180 else 0   # 填色中的那顆是灰白（快滿時差 12 左右），不算
    if not check_icon or "knight_gray" not in _BOSS:
        return white, False, False
    has_lit = "knight_lit" in _BOSS
    gray = lit = False
    if late:
        # 圖示移到 x≈290–340（只顯示第一隻，第二隻是「+?」看不到）；前一回合是下一隻、boss 回合是這一隻
        if late_boss_icon(img)[0] == KNIGHT_KIND:
            gray, lit = white < 4, white == 4
    else:
        g = img[8:58, 345:395, :3].astype(np.float32).mean(2)
        if g.shape == (50, 50):
            f = _icon_feat(g)
            gray = float(f @ _BOSS["knight_gray"]) > 0.9
            lit = has_lit and g.mean() > 140 and float(f @ _BOSS["knight_lit"]) > 0.85
    return white, gray, lit


def _white_mask(img, y0, y1, x0, x1):
    """區域內的純白／淺灰像素遮罩（min > 215 且 max - min < 25；原地 &= 減少暫存配置）。"""
    px = img[y0:y1, x0:x1, :3]
    m = px[:, :, 0] > 215
    if not m.any():
        return m
    m &= px[:, :, 1] > 215
    if not m.any():
        return m
    m &= px[:, :, 2] > 215
    if m.any():
        sub = px[m]
        ok = (sub.max(axis=1) - sub.min(axis=1)) < 25
        if not ok.all():
            m[m] = ok
    return m


_WAVE_T = []
_WAVE_LAST = [None, None, None]   # (上次二值圖, WAVE_DIGIT_MAX, 結果)：同回合字樣不動，直接沿用


def _label_cc(m):
    """純 Python 4-連通元件標記（取代 scipy.ndimage.label，免載入 scipy 省 ~28 MB 記憶體）。"""
    h, w = m.shape
    vis = np.zeros((h, w), dtype=np.bool_)
    ys, xs = np.nonzero(m)
    comps = []
    for y0, x0 in zip(ys.tolist(), xs.tolist()):
        if vis[y0, x0]:
            continue
        vis[y0, x0] = True
        stack = [(y0, x0)]
        pts = [(y0, x0)]
        miny = maxy = y0
        minx = maxx = x0
        while stack:
            y, x = stack.pop()
            if y > 0 and m[y - 1, x] and not vis[y - 1, x]:
                vis[y - 1, x] = True
                stack.append((y - 1, x))
                pts.append((y - 1, x))
                if y - 1 < miny:
                    miny = y - 1
            if y + 1 < h and m[y + 1, x] and not vis[y + 1, x]:
                vis[y + 1, x] = True
                stack.append((y + 1, x))
                pts.append((y + 1, x))
                if y + 1 > maxy:
                    maxy = y + 1
            if x > 0 and m[y, x - 1] and not vis[y, x - 1]:
                vis[y, x - 1] = True
                stack.append((y, x - 1))
                pts.append((y, x - 1))
                if x - 1 < minx:
                    minx = x - 1
            if x + 1 < w and m[y, x + 1] and not vis[y, x + 1]:
                vis[y, x + 1] = True
                stack.append((y, x + 1))
                pts.append((y, x + 1))
                if x + 1 > maxx:
                    maxx = x + 1
        comps.append((miny, maxy + 1, minx, maxx + 1, pts))
    return comps


def wave_number(img):
    """左上「回合 N」的 N（白字黑框）。讀不到（換畫面、被遮住）回 None。
    數字模板 templates_boss/wave_digits.npy（0–9，8x14），2026-12-18 用 mon4 依時間自動標註建的：
    mon4 261/261 全對、mon3（45 回合後）46–56 也對。"""
    if not _WAVE_T:
        p = os.path.join(BOSS_DIR, "wave_digits.npy")
        _WAVE_T.append(np.load(p) if os.path.exists(p) else None)
    T = _WAVE_T[0]
    if T is None:
        return None
    # 左邊界從 105 起（完整避開左上角王、且即使到 5–6 位數回合也絕不切半「回」字而冒出假「1」）；
    # 數字候選只收絕對座標 160 <= x < 262（嚴格落在「回合」右側與進度圓點左側之間）
    X_OFF = 105
    wpx = img[20:48, X_OFF:285, :3]
    H, W = wpx.shape[:2]
    m = wpx[:, :, 0] > 200
    m &= wpx[:, :, 1] > 200
    m &= wpx[:, :, 2] > 200
    if _WAVE_LAST[0] is not None and _WAVE_LAST[1] == WAVE_DIGIT_MAX and np.array_equal(m, _WAVE_LAST[0]):
        return _WAVE_LAST[2]
    from PIL import Image
    ds = []
    bad_boxes = []
    for y0, y1, x0, x1, pts in _label_cc(m):
        h, w = y1 - y0, x1 - x0
        ax0 = x0 + X_OFF
        if 13 <= h <= 19 and 3 <= w <= 14 and 2 <= y0 <= 8 and 160 <= ax0 < 262:
            patch = np.zeros((h, w), dtype=np.uint8)
            for py, px in pts:
                patch[py - y0, px - x0] = 255
            g = Image.fromarray(patch).resize((8, 14), Image.BILINEAR)
            b = np.asarray(g, dtype=np.float32) / 255
            d = np.abs(T - b).sum(axis=(1, 2))
            k = int(d.argmin())
            dv = float(d[k])
            if dv > 18.0:
                # 高波王波頂端藍白光暈會讓單一數字邊緣反鋸齒掉到 180–199 而歪 1 欄（如 843 的「8」飆到 25.07）：
                # 只針對這顆字局部 ±1px 小框補試 >180，絕不會跟相鄰數字沾黏（實測 843 的「8」降回 16.5）
                ly0, ly1 = max(0, y0 - 1), min(H, y1 + 1)
                lx0, lx1 = max(0, x0 - 1), min(W, x1 + 1)
                sub = wpx[ly0:ly1, lx0:lx1]
                m2 = (sub[:, :, 0] > 180) & (sub[:, :, 1] > 180) & (sub[:, :, 2] > 180)
                if m2.any():
                    ys, xs = np.nonzero(m2)
                    sy0, sy1 = int(ys.min()), int(ys.max()) + 1
                    sx0, sx1 = int(xs.min()), int(xs.max()) + 1
                    if 13 <= sy1 - sy0 <= 19 and 3 <= sx1 - sx0 <= 15:
                        g2 = Image.fromarray(m2[sy0:sy1, sx0:sx1].astype(np.uint8) * 255).resize((8, 14), Image.BILINEAR)
                        b2 = np.asarray(g2, dtype=np.float32) / 255
                        d2 = np.abs(T - b2).sum(axis=(1, 2))
                        k2 = int(d2.argmin())
                        if float(d2[k2]) < dv:
                            k, dv = k2, float(d2[k2])
            if dv <= WAVE_DIGIT_MAX:
                ds.append((x0, x1, k))
            else:
                bad_boxes.append((x0, x1))
    res = None
    if ds:
        ds.sort(key=lambda t: t[0])
        # 只取最左側那群連續數字（回合數），遇到 >=15px 大空隙即停（切掉右側圓點或雜訊）
        grp = [ds[0]]
        for item in ds[1:]:
            if item[0] - grp[-1][1] >= 15:
                break
            grp.append(item)
        # 若同群緊鄰（<15px）存在無法辨識的數字框，拒絕回傳殘缺數字（避免 843 漏讀「8」變成 43 < 45）
        gx0, gx1 = grp[0][0], grp[-1][1]
        has_missing = any(
            (bx1 <= gx0 and gx0 - bx1 < 15) or (bx0 >= gx1 and bx0 - gx1 < 15) or (gx0 <= bx0 <= gx1)
            for bx0, bx1 in bad_boxes
        )
        if not has_missing and 1 <= len(grp) <= 6:
            n = 0
            for _, _, k in grp:
                n = n * 10 + k
            res = n
    _WAVE_LAST[0], _WAVE_LAST[1], _WAVE_LAST[2] = m, WAVE_DIGIT_MAX, res
    return res


WAVE_DIGIT_MAX = 25.0   # 數字跟最像模板的差（112 格加總）超過這個就當讀不到


_CARD = []
_CARD_MAT = [None, None]   # (bool 矩陣 (K, 169), 對應數字 tuple)：一次向量化比對所有卡牌模板


def card_bonus(img):
    """右上角卡牌「+N」：boss 回合 +3（45 回合後 +6、111 回合後 +12），小怪回合 +1／+2／+4。認不出來回 None。
    實測各圖案每張畫面都幾乎一模一樣（13x13 二值），比圓點穩：圓點在 boss 前一回合會一閃一閃。"""
    if _CARD_MAT[0] is None:
        if not _CARD:
            # card_{d}.npy = 原生 540x960 的圖案；card_{d}_deg*.npy = 視窗縮小（439x781）再放大回來的樣子（螢幕 125% 縮放）
            for d in (1, 2, 3, 4, 6, 12, 18):
                for p in sorted(glob.glob(os.path.join(BOSS_DIR, f"card_{d}.npy")) + glob.glob(os.path.join(BOSS_DIR, f"card_{d}_deg*.npy"))):
                    _CARD.append((d, np.load(p)))
        if not _CARD:
            return None
        _CARD_MAT[0] = np.stack([t.astype(np.bool_).ravel() for _, t in _CARD])
        _CARD_MAT[1] = tuple(d for d, _ in _CARD)
    b = (img[21:34, 457:470, :3].min(axis=2) > 170).ravel()
    if int(b.sum()) < 6:
        return None   # 載入／全暗畫面 0 個白點若直接比對會誤中僅 10 像素的 card_1_deg0（誤差 10<=12）
    diffs = np.not_equal(_CARD_MAT[0], b).sum(axis=1)
    k = int(diffs.argmin())
    return _CARD_MAT[1][k] if int(diffs[k]) <= 12 else None


_PATH_BG = []


BANNER_Y = (372, 430)     # 「回合 N」橫幅蓋住的那幾行（整個寬度）


def wave_banner(img):
    """每回合開始的「回合 N」橫幅：橫跨整個寬度 y≈380–420 的深色條（2026-12-18 合作錄影 mon3/mon4）。
    左右兩側 (x0–95 與 x440–540, y385–415) 同時變暗（< 85）才是真正橫幅；單純暗色 Boss 走到右側出口時
    左側仍是亮的，不會誤判成橫幅而把 exit 遮掉。"""
    r = img[385:415, 440:540, :3]
    if int(r.sum()) >= 85 * r.size:
        return False
    l = img[385:415, 0:95, :3]
    return int(l.sum()) < 85 * l.size


_PZ_LAST = [None, None]   # (圖, 結果)：同一張圖 field() 與 boss 判斷都會呼叫，只算一次（每次約 3.6 ms）


def path_zones(img):
    if _PZ_LAST[0] is img:
        return _PZ_LAST[1]
    _PZ_LAST[1] = r = _path_zones(img)
    _PZ_LAST[0] = img
    return r


def _path_zones(img):
    """合作模式左邊怪物路線上幾個區域跟「沒怪的背景」差多少（像素數）：
    top = 左上出生點 (y 0–120)、bottom = 左下出生點 (y 720–800)、
    warp = 格 0／格 10 扭曲範圍蓋到的那段路 (y 470–720)。
    背景是 templates_boss/path_bg_coop.png（119 張合作畫面取中位數）。
    實測（2026-12-16 錄影 mon4）：沒怪 0–450；boss 2400–5000；boss 走在扭曲段 2000–3200。
    2026-12-18：templates_boss/path_ignore.png = 錄影裡一半以上畫面都跟背景不同的像素（背景本身不準／一直在動），
    不算（中間橫路沒怪時原本就有 ~900，「場上有怪」等於永遠成立）；「回合 N」橫幅那幾行也不算。"""
    if not _PATH_BG:
        from PIL import Image
        p = os.path.join(BOSS_DIR, "path_bg_coop.png")
        bg = np.asarray(Image.open(p).convert("RGB")).astype(np.int16) if os.path.exists(p) else None
        q = os.path.join(BOSS_DIR, "path_ignore.png")
        ignore = np.asarray(Image.open(q).convert("L")) > 127 if os.path.exists(q) else None
        if bg is not None:
            # 預先算好 uint8 上下界（|p - bg| > 70 ⇔ p > hi | p < lo），把 path_ignore 直接烘焙為 (255, 0)
            # 並拆成連續 2D 單通道陣列，省掉每輪 int16 轉換、跨步讀取與額外遮罩相乘（耗時減半）
            bg_hi = np.minimum(bg + 70, 255).astype(np.uint8)
            bg_lo = np.maximum(bg - 70, 0).astype(np.uint8)
            if ignore is not None:
                bg_hi[ignore] = 255
                bg_lo[ignore] = 0

            def _split(y0, y1, x0, x1):
                hi = bg_hi[y0:y1, x0:x1]
                lo = bg_lo[y0:y1, x0:x1]
                return (np.ascontiguousarray(hi[:, :, 0]), np.ascontiguousarray(hi[:, :, 1]),
                        np.ascontiguousarray(hi[:, :, 2]), np.ascontiguousarray(lo[:, :, 0]),
                        np.ascontiguousarray(lo[:, :, 1]), np.ascontiguousarray(lo[:, :, 2]))

            pre = (bg.shape[:2], _split(0, 800, 0, 95), _split(372, 452, 95, 540))
        else:
            pre = None
        _PATH_BG.append(pre)   # 建完輕量 uint8 上下界後不保留 3.6 MB 全圖 bg／ignore
    pre = _PATH_BG[0]
    if pre is None or img.shape[:2] != pre[0]:
        return None
    banner = wave_banner(img)

    def mask(px, h0, h1, h2, l0, l1, l2, y0, y1):
        p0, p1, p2 = px[:, :, 0], px[:, :, 1], px[:, :, 2]
        m = p0 > h0
        m |= p0 < l0
        m |= p1 > h1
        m |= p1 < l1
        m |= p2 > h2
        m |= p2 < l2
        if banner and y1 > BANNER_Y[0] and y0 < BANNER_Y[1]:
            m[max(0, BANNER_Y[0] - y0):max(0, BANNER_Y[1] - y0)] = False
        return m
    # 左路 (y0..800, x0..95) 與橫路＋出口 (y372..452, x95..540) 各算一次遮罩再切片加總
    ml = mask(img[0:800, 0:95, :3], *pre[1], 0, 800)
    mb = mask(img[372:452, 95:540, :3], *pre[2], 372, 452)
    # 扭曲範圍：格 10／格 0 蓋到的左路（含 y410 轉角與左下 y735 下緣）＋ 格 0／格 3 蓋到的中間橫路（x95–380, y380–440）
    # own_left = 我方下路（y435–800），徹底排除隊友上方私人直路 y0–408 的王體與下方血量字（y365–434 還在隊友側、我方打不到）；
    # 隊友上路王一轉進共用橫路（x>=95）立刻由 band 偵測並在格 0 扭曲圈內一發秒殺
    return {"top": int(ml[0:120].sum()), "bottom": int(ml[720:800].sum()),
            "warp": int(ml[410:735].sum()) + int(mb[8:68, :285].sum()),
            "own_left": int(ml[435:800].sum()),
            "left": int(ml.sum()), "band": int(mb[:, :285].sum()), "exit": int(mb[:, 285:].sum())}


def white_zones(img):
    """怪物底下的純白血量數字（白／淺灰、不偏色；路線的青白光不算），各區有幾個白點。
    合作模式只掃我方下路（y435–800，避開隊友上路王在轉角前 y365–434 的血量字害我方提前空放）；練習模式掃完整左路（y60–800）。
    warp = 扭曲範圍那段 (左邊 y435–735 ＋ 中間橫路 x95–380)、
    exit = 警戒防漏段（與 path_zones 一致看 x380–540，位於格 3 扭曲圈後段、離終點仍有約 2.5–3 秒；避免怪在橫路中段 x280 還在扭曲圈內就誤判 leaking 放光留藍）。"""
    if wave_banner(img):
        band = int(_white_mask(img, 372, 450, 80, 160).sum())
        ex = int(_white_mask(img, 372, 450, 380, 540).sum())
    else:
        mh = _white_mask(img, 372, 450, 80, 540)
        band = int(mh[:, :300].sum())
        ex = int(mh[:, 300:].sum())     # x = 80 + 300 = 380 到 540：對齊 path_zones exit，同時涵蓋轉角弧線 x=80..95 且不掃隊友上路 x<80
    if c.ROWS_Y == c.ROWS_Y_COOP:
        ml = _white_mask(img, 435, 800, 0, 95)
        own = int(ml.sum())
        return {"left": own, "own_left": own, "warp": int(ml[0:300].sum()) + band, "band": band, "exit": ex}
    ml = _white_mask(img, 60, 800, 0, 95)
    return {"left": int(ml.sum()), "own_left": int(ml[305:].sum()),
            "warp": int(ml[350:675].sum()) + band, "band": band, "exit": ex}


WHITE_ON = 30      # 血量數字白點超過這個 = 有怪（2026-12-16 實測沒怪 0–6、有怪 150 以上）


def field(img, need_leaking=True):
    """場上怪物狀況：回傳 (有怪, 有怪在扭曲範圍, 有怪快到出口)。
    合作模式只看我方打得到的路線（下路＋共用轉角 y410–800＋橫路／出口），不因隊友上方私人直路（y<410）空放巨石；
    背景相減（大隻、boss 準）或 血量白字（小隻小怪也抓得到）任一個有就算。
    need_leaking=False 時，只要白字已確認怪在扭曲範圍或出口段就直接返回，免算 path_zones 省 CPU。
    練習模式沒有背景圖，只看白字。"""
    w = white_zones(img)
    w_warp = w["warp"] > WHITE_ON
    w_exit = w["exit"] > WHITE_ON
    if c.ROWS_Y != c.ROWS_Y_COOP:
        m = w["left"] + w["band"] + w["exit"] > WHITE_ON
        return m, m, False
    if (w_warp and w_exit) or (not need_leaking and (w_warp or w_exit)):
        return True, w_warp, w_exit
    z = path_zones(img)
    if z is None:
        m = w["own_left"] + w["band"] + w["exit"] > WHITE_ON
        return m, m, False
    own_left = z.get("own_left", z["left"])
    in_warp = z["warp"] > MINION_WARP_PX or w_warp
    leaking = z["exit"] > 600 or w_exit
    on = (own_left > 1200 or z.get("bottom", 0) >= BOSS_SPAWN_PX or z["band"] > BAND_ON_PX or leaking
          or in_warp or w["own_left"] + w["band"] + w["exit"] > WHITE_ON)
    return on, in_warp, leaking


def boss_wave_flag_lit(wave_state, k_lit):
    return wave_state == "boss" and bool(k_lit)


def boss_icon_level(img):
    """上方 boss 圖示的平均亮度（45 回合前在 x 345–395，之後在 x 296–336）。"""
    ic = img[10:52, 296:336, :3] if late_mode(img) else img[8:58, 345:395, :3]
    return float(ic.mean())


HELD_MAX = 15.0      # 骰子被按住超過幾秒：當成觸控卡住，補一次放開，之後照離開對戰處理


def die_held(img):
    """不是 in_battle 的畫面，其實是有骰子被按住拖著（有人在模擬器裡手動操作）：按住約 1 秒後左下 SP 圖示會消失，
    但上方「回合 N」和右上「+N」還在（練習模式則是上半部的底色還在）。大廳、載入、選單變暗時這些都讀不到。
    2026-12-22 合作實測 12:51:00、12:54:14 兩次被誤判成離開對戰。"""
    import restart_practice
    if sword_menu_open(img):
        return False                        # 魔劍選主人選單也會蓋掉 SP 圖示，另外處理
    return (wave_number(img) is not None and (card_bonus(img) is not None or late_mode(img))
            or restart_practice.screen_state(img) == "practice")


class DoneWatch:
    """「版面排完」的判斷（STOP_WHEN_DONE）：每格從上次讀錯以來，都讀對 ≥ 2 次、維持 ≥ STOP_CONFIRM 秒。
    只看種類，也不要求 15 格在同一張圖都讀得出來：滿版時特效多，月劍魂的錄影有六成五的畫面至少一格被遮住，
    以前要連續幾張全部清楚才算，三次實跑都在排完後又等了 40–113 秒才停。"""

    def __init__(self):
        self.right = {}         # 格 → (讀對幾次, 從什麼時候開始)

    def step(self, board, fresh, now):
        for i in fresh:
            if fits(i, board[i]):
                n, since = self.right.get(i, (0, now))
                self.right[i] = (n + 1, since)
            else:
                self.right.pop(i, None)
        return len(self.right) == 15 and all(n >= 2 and now - t >= STOP_CONFIRM for n, t in self.right.values())


class HeldGuard:
    """三個主迴圈共用：骰子被按住時這輪什麼都不做，也不算離開對戰。"""

    def __init__(self):
        self.since = None
        self.said = False

    def holding(self, img, battle, now):
        """battle = in_battle(img)。回傳 True = 還按著，這輪跳過。"""
        if battle or not die_held(img):
            self.since, self.said = None, False
            return False
        if self.since is None:
            self.since = now
        if not self.said and now - self.since > 1.0:        # bot 自己拖去分解也會暗零點幾秒，不用印
            self.said = True
            print(time.strftime("%H:%M:%S"), "有骰子被按住（手動操作中？），先不動作", flush=True)
        if self.since < 0:
            return False                    # 已經補放開過還是一樣：照離開對戰處理
        if now - self.since > HELD_MAX:
            self.since = -1.0
            print(time.strftime("%H:%M:%S"), f"骰子被按住超過 {HELD_MAX:.0f} 秒，補一次放開", flush=True)
            c.release()
        return True


def decompose_ready(img):
    """召喚鈕下方的藍色高亮 = 分解冷卻好了（使用者 2026-12-16）。
    實測召喚鈕左側 (x190–230, y800–850) 平均色：好了約 (84,132,182)；剛分解完 (99,105,88)，
    冷卻快結束時藍色慢慢變亮（2 秒前約 (75,117,163)），所以門檻抓嚴一點。"""
    r, g, b = img[800:850, 190:230, :3].mean(axis=(0, 1))
    return b >= 165 and b - r >= 70       # 合作月劍魂實測好了時 (92,122,176)


def upgrade_ok(img, k):
    """第 k 顆骰子的升級鈕能不能按：下方 SP 圖示青色 = 可以；灰色 = 滿級 MAX 或升不起。
    實測青色約 (131,195,198)，MAX 灰色約 (120,120,120)。"""
    x = c.UPGRADE_X[k]
    r, g, b = img[936:948, x - 31:x - 19, :3].mean(axis=(0, 1))
    return g - r > 40


def summon_ready(img):
    """召喚鈕亮白 = 按得下去；SP 不夠（或盤面滿）時鈕變灰。
    實測：可按時區域內近白像素約 66%，灰掉時 <2%。"""
    r = img[760:800, 245:295, :3]
    return (r.min(axis=2) > 200).mean() > 0.2


def kind(d):
    name, _, color = d
    if name != "boulder":
        return name
    return "boulder_red" if color == "red" else "boulder_blue"


def cell_zh(i):
    """格號 → 第幾行第幾列（格 10 = 第3行第1列）。"""
    return f"第{i // 5 + 1}行第{i % 5 + 1}列"


def label(d):
    return ZH.get(d[0], d[0]) + COLOR_ZH.get(d[2], "") + (str(d[1]) if d[1] else "")


def fits(i, d):
    """第 i 格的骰子是否符合版面。巨石觸發有 50% 會紅藍換位，所以巨石格不分顏色。"""
    want = WANT[i]
    if want.startswith("boulder"):
        return d[0] == "boulder"
    return kind(d) == want


def melody_ready(d):
    """旋律現在能不能跟別的骰子換點數；冷卻中整顆變暗，vision 讀成 "cooling"。"""
    return d[0] == "melody" and d[2] is None


def red_cells(board):
    """放對格子的紅巨石（錯放在扭曲格的本來就要清掉，不算）。"""
    return [i for i, d in board.items() if kind(d) == "boulder_red" and WANT[i].startswith("boulder")]


def too_many_reds(board):
    return MAX_REDS > 0 and len(red_cells(board)) > MAX_REDS


def release_reds(board, keepers, fodder, sure=None, cap=None):
    """紅巨石超過 cap（預設 MAX_REDS）：點數最低的幾顆當成放錯，跟其他錯位的一起合成／魔劍／分解重抽。
    以前等 15 格都排對才放掉一顆，那時魔劍已經清掉、只剩 60 秒一次的分解：模擬有四分之一的場次因此多花 4～5 分鐘。
    sure = 這輪讀穩的格子：只算讀穩的紅，免得顏色閃一張讀錯就拆掉排好的。"""
    reds = sorted((i for i in red_cells(board) if i in keepers and (sure is None or i in sure)),
                  key=lambda i: (board[i][1], i))
    cap = MAX_REDS if cap is None else cap
    for i in reds[:max(0, len(reds) - cap)] if cap > 0 else ():
        keepers.discard(i)
        fodder.add(i)


def split_board(board):
    """回傳 (keepers, fodder, need)：
    keepers = 位置正確、留給隊友殺的骰子
    fodder  = 位置不對的骰子，可以合掉
    need    = 還沒排好的格子 {格: 要的種類}"""
    skip = ("empty", "blocked", "unknown")   # unknown = 認不出來（王技能雜訊），不動它
    keepers = {i for i, d in board.items() if d[0] not in skip and fits(i, d)}
    fodder = {i for i, d in board.items() if d[0] not in skip and i not in keepers}
    need = {i: WANT[i] for i in board if i not in keepers}
    return keepers, fodder, need


def unstick_monocolor(board, keepers, fodder):
    """防極端鎖死：15 格全排對但巨石全是同色（0 紅或 0 藍）無法觸發技能時，
    釋放 1 顆最低點數巨石當材料（優先選目標為缺色那格），讓分解／合成洗出另一色。"""
    if not BOULDER_TRIGGER or fodder or len(keepers) < 15:
        return False
    reds = [i for i, d in board.items() if kind(d) == "boulder_red"]
    blues = [i for i, d in board.items() if d[0] == "boulder" and d[2] in ("blue", "charged")]
    if reds and blues:
        return False
    pool = reds or blues
    if not pool:
        return False
    want_missing = "boulder_blue" if not blues else "boulder_red"
    pick = min(pool, key=lambda i: (0 if WANT[i] == want_missing else 1, board[i][1], i))
    keepers.discard(pick)
    fodder.add(pick)
    return True


class TriggerWatch:
    """巨石觸發有沒有吃到：拖完 TRIG_CHECK 秒後那格還是「充滿的藍」＝沒觸發（被沉默 Silence／駭入 1x10 等）。
    連續 TRIG_FAIL_N 次沒吃到 → 暫停那對 (藍, 紅) 配對 TRIG_BAN 秒，同時累計同一顆紅目標的連續失敗次數；
    當場上還有其他紅巨石時，紅目標連 2 次無效即暫時繞開該紅（避免單紅模式被沉默卡死 5 秒），若只剩 1 顆紅絕不封死。"""

    def __init__(self):
        self.pending = {}       # 藍格 → (紅格, 拖的時間, both_charged)
        self.fails = {}         # 藍格 → 連續沒吃到幾次
        self.fail_at = {}       # 藍格 → 上次失敗時間（超過 TRIG_BAN*2 秒自動歸零）
        self.ban = {}           # (藍格, 紅格) → 暫停到的時間
        self.red_fail_srcs = {} # 目標紅格 → {來源藍格: 失敗時間}（近 TRIG_BAN*2 秒內 2 顆不同藍撞不動才判該紅被沉默）
        self.red_ban = {}       # 目標紅格 → 暫停到的時間（場上有 ≥2 顆紅時繞開）

    def record(self, b, r, now, both_charged=False):
        self.pending[b] = (r, now, both_charged)

    def check(self, board, fresh, now):
        """回傳這輪新暫停的 (藍, 紅) 清單。"""
        out = []
        for b, item in list(self.pending.items()):
            r, t, both_charged = item
            if now - t > TRIG_CHECK + 1.6:
                del self.pending[b]      # 隔太久才看到（場上沒怪那幾輪不檢查）：可能已經重新充滿，不算
                continue
            if now - t < TRIG_CHECK or b not in fresh or (both_charged and r not in fresh):
                continue
            del self.pending[b]
            d = board[b]
            dr = board[r]
            still_charged = d[0] == "boulder" and d[2] == "charged"
            if both_charged:
                still_charged = still_charged and (dr[0] == "boulder" and dr[2] == "charged")
            if still_charged:
                added = False
                prev_n = self.fails.get(b, 0) if (now - self.fail_at.get(b, -1e9) <= TRIG_BAN * 2) else 0
                cur_n = prev_n + 1
                if cur_n >= TRIG_FAIL_N:
                    self.ban[(b, r)] = now + TRIG_BAN
                    self.fails[b] = 0
                    self.fail_at.pop(b, None)
                    out.append((b, r))
                    added = True
                else:
                    self.fails[b] = cur_n
                    self.fail_at[b] = now
                if not both_charged:
                    srcs = {k: ts for k, ts in self.red_fail_srcs.get(r, {}).items() if now - ts <= TRIG_BAN * 2}
                    srcs[b] = now
                    if len(srcs) >= TRIG_FAIL_N:
                        self.red_ban[r] = now + TRIG_BAN
                        self.red_fail_srcs.pop(r, None)
                        if not added:
                            out.append((b, r))
                    else:
                        self.red_fail_srcs[r] = srcs
            else:
                self.fails[b] = 0
                self.fail_at.pop(b, None)
                self.red_fail_srcs.pop(r, None)
                self.red_ban.pop(r, None)
        for pair in [k for k, t in self.ban.items() if now > t]:
            del self.ban[pair]
        for r in [k for k, t in self.red_ban.items() if now > t]:
            del self.red_ban[r]
        for b in [k for k, ts in self.fail_at.items() if now - ts > TRIG_BAN * 2]:
            del self.fail_at[b]
            self.fails.pop(b, None)
        for r in list(self.red_fail_srcs):
            fresh_srcs = {k: ts for k, ts in self.red_fail_srcs[r].items() if now - ts <= TRIG_BAN * 2}
            if fresh_srcs:
                self.red_fail_srcs[r] = fresh_srcs
            else:
                del self.red_fail_srcs[r]
        return out

    def banned_pairs(self):
        return set(self.ban)

    def banned_reds(self):
        return set(self.red_ban)

    def soft_banned(self, now=None):
        """最近剛失敗過 1 次的藍格：有其他健康滿藍時先讓健康藍上陣，避免重複拖同一顆被沉默的藍。
        超過 TRIG_BAN*2 秒自動失效，不會整場卡在隊尾。"""
        if now is None:
            return {b for b, n in self.fails.items() if n > 0}
        return {b for b, n in self.fails.items() if n > 0 and now - self.fail_at.get(b, -1e9) <= TRIG_BAN * 2}

    def banned(self):
        """相容舊介面：回傳目前被暫停配對涉及的所有格子。"""
        return {i for pair in self.ban for i in pair}

    def reset(self):
        self.pending.clear()
        self.fails.clear()
        self.fail_at.clear()
        self.ban.clear()
        self.red_fail_srcs.clear()
        self.red_ban.clear()


def merge_board_reads(raw, seen, stable, tnow, base=None):
    """把這張圖讀到的 raw 合併進盤面：更新 stable／seen、套用 UNKNOWN_HOLD，回傳 (board, fresh)。"""
    fresh = {i for i, d in raw.items() if d[0] != "unknown"}
    board = dict(base) if (base is not None and len(raw) < 15) else {}
    board.update(raw)
    for i, d in raw.items():           # 同一格連續幾張、持續多久讀到一樣（防 20 FPS 短暫特效誤操作）
        if i in fresh:
            prev = stable.get(i)
            stable[i] = (d, prev[1] + 1, prev[2]) if prev and prev[0] == d else (d, 1, tnow)
        # 認不出來（unknown）的那張不算數、也不歸零：搜魂的靈魂飄在格子上會一直遮住，
        # 歸零的話那格永遠湊不到 3 張，錯的骰子就一直不分解（使用者 2026-12-16 回報）
    # 狙擊鏡的準星圖示、特效閃一下就會讓骰子暫時認不出來 → 沿用幾秒內最後一次的讀數
    for i, d in raw.items():
        if d[0] == "unknown" and i in seen and tnow - seen[i][1] < UNKNOWN_HOLD:
            board[i] = seen[i][0]
        elif d[0] != "unknown":
            seen[i] = (d, tnow)
    return board, fresh


def is_stable(stable, board, fresh, i, now, min_n=2, min_sec=0.4):
    """該格當幀清晰可見（fresh），且連續 ≥min_n 幀、持續 ≥min_sec 秒都讀到同一顆骰子。
    同時檢查幀數與秒數，確保 20 FPS 王波期間 0.1–0.2 秒的特效閃爍不會誤觸發合成／魔劍／小丑／分解。"""
    if i not in fresh:
        return False
    st = stable.get(i)
    return st is not None and st[0] == board[i] and st[1] >= min_n and now - st[2] >= min_sec


class WaveBossTracker:
    """回合／boss／騎士狀態機與巨石觸發策略（bot.py 與 juniu.py 共用）。"""

    def __init__(self):
        self.tw = TriggerWatch()
        self.charge_log = collections.deque(maxlen=15)      # 最近幾次量到的充電秒數（換算成 1 點）；換場不清，同一個帳號不會變
        self.reset_match()

    def reset_match(self):
        self.wave_raw = None
        self.wave_n = 0
        self.wave_state = None
        self.boss_since = 0.0
        self.boss_out = True
        self.boss_shots = 0
        self.boss_fired_at = 0.0
        self.boss_seen = None
        self.boss_gone_n = 0
        self.boss_active = False
        self.is_late = False
        self.max_wave = 0
        self._last_wave = None
        self._base_wave = None      # 橫幅推算用：最後一次讀到的 45+ 回合數
        self._base_at = -1e9        # 上面那個數字何時變的
        self._banner_at = -1e9      # 最後一次看到「回合 N」橫幅的時間
        self._banner_edges = 0      # 上次讀到回合數之後又出現幾次橫幅（＝過了幾回合）
        self._inferred = None
        self.knight_next = False
        self.pre_at = None          # 這次 boss 前一回合從何時開始（沒看到開頭就是 None）
        self.blue_pips = {}         # 每格藍巨石充電中最後讀到的點數（見 _true_pips）
        self.blue_at = {}           # 每格藍巨石從何時開始充電（None = 充到一半點數變了，這次不量）
        self.boss_count = 0         # 目前出到第幾隻 boss（讀得到回合數時照 boss_no 校正，讀不到才自己加）
        self._icon_wave = None      # 已經核對過上方 boss 圖示的回合
        self._icon_at = 0.0         # 上次認圖示的時間（換回合時往後推，等圖示換成新的）
        self._icon_bad = 0          # 圖示連續幾次跟固定輪替不符
        self.rematch_n = 0
        self.rematch_since = 0.0
        self.last_trig = 0.0
        self.out_since = None
        self.trig_at = {}
        self.hit_at = {}            # 目標紅格 → (來源藍格, 來源點數, 打的時間)
        self.anchor_red = None
        self.anchor_pair = None
        self.anchor_fired_at = 0.0
        self.anchor_pending = False
        self.tw.reset()

    def waiting_boss(self):
        return self.wave_state == "boss" and not self.boss_out

    def boss_critical(self):
        """真正處於王波（等王出生、王仍在場上，或 45+ 雙王波全程含第 1／2 隻間隔）：
        此時暫停魔劍／分解／旋律／Watchdog 慢探測，避免第 2 隻王露頭時被 300–850 ms 操作卡住；
        45+ 回合偶數 pre 小怪波仍為 False，絕不鎖死旋律刷藍、排版恢復與監控。"""
        return self.wave_state == "boss" and (not self.boss_out or self.boss_active or self.is_late)

    def _infer_wave(self, wave_no, banner, now):
        """45+ 回合第二道保險：回合數讀不到時，用「上次讀到的回合數 ＋ 之後出現幾次回合橫幅」推算，回傳推算值或 None。
        2026-12-21 實跑第 843 回合數字漏讀、+18 卡牌當時不認得 → 整波被當成小怪波，騎士轉掉盤面後輸掉；
        1001+ 回合卡牌（+8／+24…）沒有模板，回合數是唯一依據，所以需要獨立的備援。
        橫幅準度：該場錄影 600 張（每秒 1 張）38 次換回合抓到 31 次、誤報 0。"""
        if banner:
            # 同一次橫幅只算一次；數字比橫幅早一點換掉時（剛讀到新回合 5 秒內）那次橫幅不算
            if now - self._banner_at >= 4.0 and now - self._base_at >= 5.0:
                self._banner_edges += 1
            self._banner_at = now
        if wave_no is not None:
            if wave_no != self._base_wave:
                self._base_wave, self._base_at, self._banner_edges = wave_no, now, 0
            elif now - self._banner_at >= 1.5:
                self._banner_edges = 0      # 橫幅過了數字還是同一個：以讀到的為準
            self._inferred = None
            return None
        if self._base_wave is None or not self._banner_edges:
            return None
        return self._base_wave + self._banner_edges

    def red_cap(self):
        """現在最多留幾顆紅巨石：第 15 回合結束以前用 MAX_REDS_KNIGHT，之後（或讀不到回合數，例如練習模式）用 MAX_REDS。"""
        return MAX_REDS_KNIGHT if MAX_REDS_KNIGHT and 0 < self.max_wave <= 5 * KNIGHT_KIND and not self.is_late else MAX_REDS

    def _knight_at(self, wave_no, ahead):
        """這一隻（ahead=0，boss 回合）或下一隻（ahead=1，boss 前一回合）是不是騎士。
        照固定輪替看回合數；回合數讀不到就看已經出到第幾隻。"""
        if wave_no is not None:
            return boss_kind(wave_no + ahead) == KNIGHT_KIND
        return (self.boss_count + ahead - 1) % 9 + 1 == KNIGHT_KIND

    def _check_icon(self, img, wave_no, now, acts):
        """45 回合後每回合認一次上方 boss 圖示，跟固定輪替核對；不符（遊戲改順序？）就印出來，圖示是騎士就當騎士。"""
        if wave_no is None or wave_no < 46 or wave_no == self._icon_wave or now < self._icon_at + 0.5:
            return
        self._icon_at = now
        want = boss_kind(wave_no) or boss_kind(wave_no + 1)
        got = late_boss_icon(img)[0]
        if got is None:
            return                          # 認不出來（特效蓋住）：等下再看
        if got == want:
            self._icon_wave, self._icon_bad = wave_no, 0
            return
        self._icon_bad += 1
        if self._icon_bad >= 3:
            self._icon_wave, self._icon_bad = wave_no, 0
            self.knight_next = self.knight_next or got == KNIGHT_KIND
            acts.append(f"boss 圖示跟固定輪替不符：回合 {wave_no} 應該是{BOSS_KIND_ZH[want]}，看到的是{BOSS_KIND_ZH[got]}")

    def update_wave(self, img, now):
        """更新回合／boss／騎士狀態機，回傳 (acts, hold, boss_wave, keep)。"""
        acts = []
        hold = False
        boss_wave = False
        keep = BOSS_KEEP_CHARGED
        if BOULDER_TRIGGER and KNIGHT_HOLD:
            need_icon = not (BOSS_HOLD_ALL and (self.is_late or (self.knight_next and self.wave_state in ("pre", "boss"))))
            white, k_gray, k_lit = boss_info(img, check_icon=need_icon)
            cb = card_bonus(img)
            # 一律讀 wave_number（內建 _WAVE_LAST 畫面未變快取僅 ~0.04ms）：
            # 500+ 回合卡片倍率變 x3，偶數小怪波是 +6、奇數王波是 +18（1000+ 是 +8/+24，1500+ 是 +10/+30），
            # 絕不能把 502 回合的 +6 誤認成王波，必須以 45+ 回合單雙數為最高依據！
            wave_no = wave_number(img)
            late_now = late_mode(img)
            if wave_no is not None and wave_no <= 3 and cb not in (4, 6, 12, 18) and (self.is_late or self.boss_count > 0):
                # +1 只會出現在前期（<45 回合）可直接確認開新局；
                # 1001+ 回合卡片倍率為 +8/+10/+24/+30（cb=None），20 FPS 王波下 0.1s 遮字就可能連 2 幀讀成 1/2/3，
                # 因此 cb!=1 時須同時確認非 late_mode、連續 ≥3 幀且持續 ≥1.5 秒才重置，絕不於王波中途誤清狀態
                if cb == 1:
                    self.reset_match()              # 快速開新局（暫停 ≤15 秒未重置）：自動清掉上場狀態
                    self.wave_raw, self.wave_n = None, 0
                elif not late_now:
                    if self.rematch_n == 0:
                        self.rematch_since = now
                    self.rematch_n += 1
                    if self.rematch_n >= 3 and now - self.rematch_since >= 1.5:
                        self.reset_match()
                        self.wave_raw, self.wave_n = None, 0
                else:
                    self.rematch_n = 0
                    self.rematch_since = 0.0
            else:
                self.rematch_n = 0
                self.rematch_since = 0.0
            if wave_no is not None and wave_no < 45 and late_now and self.max_wave >= 45:
                wave_no = None          # 畫面是 45+ 版面卻讀到 <45：漏讀數字（如 843→43），當作讀不到
            if late_now or cb in (4, 6, 12, 18) or (wave_no is not None and wave_no >= 45):
                self.is_late = True                 # 進 45 回合後鎖定雙王模式，僅開新局 reset_match() 才解除，絕不因 46–110 回合（cb=2）單幀 OCR 誤讀退回前期
            if wave_no is not None:
                if wave_no != self._last_wave:
                    self._icon_at, self._icon_bad = now + 2.0, 0    # 換回合後約 1.2 秒圖示才換成下一隻
                # 連 2 幀讀到相同回合數或正常遞增才推進 max_wave，防單幀 OCR 雜訊拉高
                if wave_no == self._last_wave or (self.max_wave > 0 and self.max_wave < wave_no <= self.max_wave + 5):
                    if wave_no > self.max_wave:
                        self.max_wave = wave_no
                self._last_wave = wave_no
            inferred = None
            if self.is_late and self.max_wave >= 45:
                inferred = self._infer_wave(wave_no, wave_banner(img), now)
                if inferred is not None and inferred != self._inferred:
                    self._inferred = inferred
                    acts.append(f"回合數讀不到，依橫幅推算為回合 {inferred}")
            if wave_no is not None and wave_no >= 45:
                # 45 回合起永遠是「奇數＝雙 Boss、偶數＝Boss 前小怪」，覆蓋 500+（+6/+18）、1000+（+8/+24）、1500+（+10/+30）所有倍率
                wr = "boss" if wave_no % 2 == 1 else "pre"
            elif inferred is not None and cb not in (12, 18):
                wr = "boss" if inferred % 2 == 1 else "pre"
            elif cb is None:
                wr = self.wave_raw                  # 認不出來（被遮住、換畫面）：維持原判斷
            elif cb in (12, 18) or (cb in (3, 6) and self.max_wave <= 111):
                # +12／+18 永遠只會是王波；+6 在 501–1000 回合（x3 倍率）是偶數小怪波，超過 111 回合後絕不再把 +6 判成王波
                wr = "boss"
            elif self.is_late:
                wr = "pre"                          # 45+ 回合讀不到回合數時，非 boss 獎勵（含 501–1000 的 +6）即為 pre
            elif wave_no is not None and wave_no < 45 and BOSS_HOLD_ALL:
                # 前期 5 回合一王：直接依回合數判第 4/9/14/…/44 回合為 pre，避免進度圓點閃爍導致 pre↔minion 亂跳把留藍放光
                wr = "pre" if wave_no % 5 == 4 else "minion"
            elif white >= KNIGHT_HOLD_DOTS and (k_gray or BOSS_HOLD_ALL):
                wr = "pre"                          # 讀不到回合數時退回進度圓點判斷
            else:
                wr = "minion"
            # 連 2 張讀到一樣才換狀態（圓點填色、換回合變暗時會跳來跳去）
            self.wave_n = self.wave_n + 1 if wr == self.wave_raw else 1
            self.wave_raw = wr
            late = self.is_late
            keep = (BOSS_KEEP_LATE if (late or wave_no == 44)
                    else (BOSS_KEEP_KNIGHT if self.knight_next else BOSS_KEEP_CHARGED))
            # 連 2 張才換狀態；但「boss 前一回合 → boss 回合」看的是右上卡牌（每張都一樣、很穩），1 張就換：
            # 騎士在回合一開始就出生、約 1 秒轉盤面，多等一張（0.5–0.8 秒）就來不及（2026-12-18 mon4 第 15 回合）
            if (self.wave_n >= 2 or (wr == "boss" and self.wave_state == "pre")) and wr != self.wave_state:
                if wr == "pre":
                    if wave_no is not None and boss_no(wave_no + 1):
                        self.boss_count = boss_no(wave_no + 1) - 1      # 中途開跑也能接上正確的隻數
                    self.knight_next = bool(k_gray) or self._knight_at(wave_no, 1)
                    self.pre_at = now if self.wave_state == "minion" else None     # 半路才開跑：不知道這回合過了多久
                    keep = (BOSS_KEEP_LATE if (late or wave_no == 44)
                            else (BOSS_KEEP_KNIGHT if self.knight_next else BOSS_KEEP_CHARGED))
                    self.boss_shots = 0
                    self.boss_fired_at = 0.0
                    acts.append(f"boss 快到了：留 {keep} 顆充滿的藍巨石"
                                + (f"（1 點充滿要 {self.charge_sec():.0f} 秒）" if self.knight_next and not late else ""))
                elif wr == "minion":
                    self.knight_next = False        # boss 回合結束：騎士標記與未用完砲數別帶到下一隻
                    self.boss_shots = 0
                    self.boss_fired_at = 0.0
                elif wr == "boss":
                    self.boss_count = boss_no(wave_no) or self.boss_count + 1
                    self.knight_next = self.knight_next or self._knight_at(wave_no, 0)
                    who = BOSS_KIND_ZH[KNIGHT_KIND if self.knight_next else (self.boss_count - 1) % 9 + 1]
                    acts.append(f"boss 回合（第 {self.boss_count} 隻{f'、回合 {wave_no}' if wave_no is not None else ''}）：等 boss 出場（{who}）")
                    self.boss_since, self.boss_out, self.boss_seen, self.boss_gone_n = now, False, None, 0
                    self.boss_shots, self.boss_fired_at = 0, 0.0
                self.wave_state = wr
            if self.wave_state == "pre":
                self.knight_next = (self.knight_next or bool(k_gray)   # boss 前一回合只要有一張認出騎士圖示就記住
                                    or (wave_no is not None and boss_kind(wave_no + 1) == KNIGHT_KIND))
                if self.knight_next and not late and wave_no != 44:
                    keep = max(keep, BOSS_KEEP_KNIGHT)                 # 騎士前一回合（如第 14 回合）多留幾顆避免被轉盤
            if boss_wave_flag_lit(self.wave_state, k_lit):
                self.knight_next = True                                # boss 回合圖示亮起是亮的騎士
            if self.is_late:
                self._check_icon(img, wave_no, now, acts)
            boss_wave = self.wave_state == "boss"
            hold = self.wave_state == "pre"
            if boss_wave and not self.boss_out:
                # 我方左下出生點一露頭就立刻出擊；不因隊友上方私人直路剛出生（我方還打不到）就過早開槍。
                # 絕不在王還沒出生前只靠扭曲區光圈／橫幅淡出就空放。
                z = path_zones(img) or {"top": 0, "bottom": 0, "warp": 0, "own_left": 0, "left": 0}
                if self.boss_seen is None and z.get("bottom", 0) >= BOSS_SPAWN_PX and not (self.is_late and wave_banner(img)):
                    self.boss_seen = now
                why = None
                if self.boss_seen is not None:
                    why = "騎士出生" if self.knight_next else "boss 出生"
                elif z.get("own_left", z.get("left", 0)) >= 2200 and not wave_banner(img) and now - self.boss_since >= 0.5:
                    # 備援：若跳幀錯過左下出生點，或隊友上路王走到共用轉角（0.5s 即可介入，搶在 4500+ 1.0s 前搖前秒王）
                    self.boss_seen = now
                    why = "boss 現身左路"
                elif now - self.boss_since >= 2.0 and (
                        white_zones(img)["exit"] > WHITE_ON
                        or (z.get("exit", 0) > 600 and not wave_banner(img))):
                    # 緊急備援：中途開跑／短暫重連或 300% 高速王已現身出口（等滿 2 秒避開開波上波殘怪與橫幅淡出誤觸發）
                    self.boss_seen = now
                    why = "boss 現身出口"
                elif now - self.boss_since > BOSS_FALLBACK:
                    why = "逾時"
                if why:
                    self.boss_out = True
                    self.boss_shots = 99
                    acts.append(f"{why}：立刻全放巨石灌死")
        return acts, hold, boss_wave, keep

    def _resolve_anchor_red(self, board, fresh, no_dst, blues, ban_pairs, now, want_wait=True):
        """維持期單紅固定目標：只追蹤並觸發同一顆紅巨石，其餘紅巨石完全不動。
        每次觸發 50% 換位時，依 (last_b, last_r) 追蹤該顆紅巨石的新落點；
        僅在該顆紅確實消失（被隊友暗殺轉掉／騎士轉盤）或被沉默封鎖時才改選下一顆。
        回傳 (target_red, waiting)。"""
        all_reds = [i for i, d in board.items() if kind(d) == "boulder_red"]

        def can_pair(r):
            if r in no_dst or kind(board.get(r, ("unknown", 0, None))) != "boulder_red":
                return False
            if not blues:
                return True
            return any((b, r) not in ban_pairs
                       and (BOULDER_SAME_PIP_OK or board[r][1] != board[b][1] or board[b][1] == 7)
                       for b in blues)

        if self.anchor_pair is not None:
            last_b, last_r = self.anchor_pair
            db = board.get(last_b, ("unknown", 0, None))
            dr = board.get(last_r, ("unknown", 0, None))
            if last_b in fresh and kind(db) == "boulder_red":
                self.anchor_red = last_b        # 50% 換位成功：藍格變紅，追蹤過去
                self.anchor_pair = None
            elif kind(dr) == "boulder_red" and last_b in fresh and db[0] == "boulder" and db[2] == "blue":
                self.anchor_red = last_r        # 沒換位且藍已放電：維持原格
                self.anchor_pair = None
            elif last_b in fresh and last_r in fresh and kind(db) != "boulder_red" and kind(dr) != "boulder_red":
                self.anchor_red = None          # 兩格都不是紅（被暗殺／轉盤）→ 改選新目標
                self.anchor_pair = None
            elif now - self.anchor_fired_at < ANCHOR_SETTLE_MAX:
                if want_wait:
                    self.anchor_pending = True  # 畫面還沒反映換位／放電，等下一幀，不亂碰其他紅
                return None, True
            else:
                self.anchor_pair = None
                if kind(dr) == "boulder_red":
                    self.anchor_red = last_r
                elif kind(db) == "boulder_red":
                    self.anchor_red = last_b
                else:
                    self.anchor_red = None

        if self.anchor_red is not None:
            if kind(board.get(self.anchor_red, ("unknown", 0, None))) != "boulder_red":
                if self.anchor_red not in fresh and now - self.anchor_fired_at < 1.2:
                    if want_wait:
                        self.anchor_pending = True
                    return None, True
                self.anchor_red = None
            elif can_pair(self.anchor_red):
                return self.anchor_red, False
            elif blues:
                self.anchor_red = None          # 這顆紅被沉默封鎖：改選 1 顆備援紅避免卡死
            else:
                return self.anchor_red, False

        cands = [r for r in all_reds if can_pair(r)] or all_reds
        if not cands:
            return None, False
        cands.sort(key=lambda i: (-board[i][1], i))
        self.anchor_red = cands[0]
        return self.anchor_red, False

    def _unsettled_pairs(self, board, fresh, now):
        """剛打過、畫面還看不出有沒有換位的紅巨石：一半機會那格已經換成同點數的藍，再拿同點數的滿藍打過去，
        遊戲會當成合成，兩顆藍變成一顆隨機骰子（2026-12-23 實戰加練習約 1670 發有 4 次，一次少 2～3 格）。
        回傳這時不能配的 (藍, 紅)；看到來源那格已經放電（＝沒換位）或過了 HIT_SETTLE 秒就解禁。"""
        out = set()
        for r, (b, p, t) in list(self.hit_at.items()):
            d = board.get(b, ("unknown", 0, None))
            if now - t >= HIT_SETTLE or (b in fresh and d == ("boulder", p, "blue")):
                del self.hit_at[r]
            elif p < 7:
                out |= {(i, r) for i, e in board.items() if e[0] == "boulder" and e[1] == p}
        return out

    def charge_sec(self):
        """這個帳號 1 點藍巨石充滿要幾秒：量到 5 次以上用中位數，不然用 CHARGE_SEC。"""
        s = sorted(self.charge_log)
        return s[len(s) // 2] if len(s) >= 5 else CHARGE_SEC

    def _true_pips(self, board, fresh, now):
        """藍巨石剛充滿那一兩張，1 點常被讀成 7 點；充電中讀到的比較可靠，兩個不一樣就取小的。回傳修正後的盤面。
        順便量充電秒數：一格從開始充電到充滿的時間 × 點數。點數高的充太快、量不準，只量 3 點以下。"""
        out = dict(board)
        for i, d in board.items():
            if d[0] == "boulder" and d[2] == "charged":
                p = self.blue_pips.get(i, d[1])
                if p < d[1]:
                    out[i] = (d[0], p, d[2])
                since = self.blue_at.pop(i, None) if i in fresh else None
                if since is not None and p <= 3 and 8.0 <= (now - since) * p <= 40.0:
                    self.charge_log.append((now - since) * p)
            elif i in fresh:
                if d[0] == "boulder" and d[2] == "blue":
                    if i not in self.blue_at:
                        self.blue_at[i] = now
                    elif self.blue_pips.get(i) != d[1]:
                        self.blue_at[i] = None
                    self.blue_pips[i] = d[1]
                else:
                    self.blue_pips.pop(i, None)
                    self.blue_at.pop(i, None)
        return out

    def trigger_boulders(self, img, board, fresh, banned, now, hold, boss_wave, keep,
                         allow_trigger=True, blue_only=False, single_red=False):
        """依場上怪物與 boss 狀態決定並執行巨石觸發，回傳 (fired, acts)。"""
        board = self._true_pips(board, fresh, now)
        fired = set()
        acts = []
        self.anchor_pending = False
        on_field, in_warp, leaking = (
            field(img, need_leaking=hold or boss_wave or single_red) if BOULDER_TRIGGER else (False, False, False)
        )
        if (boss_wave and self.boss_out and self.boss_seen is not None
                and self.boss_fired_at < self.boss_seen and now - self.boss_seen < 0.5):
            on_field = True         # 剛偵測到 boss 露頭且該王尚未開火：保證第一輪立刻放，開完火若已清場（on_field=False）絕不對空續灌浪費第 2 隻彈藥
        self.boss_active = bool(boss_wave and self.boss_out and on_field)
        if not on_field:
            self.out_since = None
            if boss_wave and self.boss_out and self.is_late:
                self.boss_seen = None       # 雙王第 1 隻清掉後重置，讓第 2 隻露頭同樣當幀觸發
                self.boss_fired_at = 0.0    # 清場後解除連射節流，隊友王一到轉角立刻零延遲開火
            if single_red and not blue_only and self.anchor_pair is not None:
                self._resolve_anchor_red(board, fresh, set(), (), (), now, want_wait=False)
        elif boss_wave and self.boss_out and self.boss_seen is None:
            self.boss_seen = now        # 雙王第 2 隻露頭：記錄新出生時間
        use_single_red = single_red and not leaking
        if not use_single_red:
            self.anchor_pair = None     # 王波或出口漏怪緊急保命切回多紅並行連發時清掉舊單紅配對，回平時小怪波再重新鎖定
        if BOULDER_TRIGGER and allow_trigger:
            # 每輪都核對 0.4 秒前的觸發結果（即使場上剛清完怪 on_field=False）：
            # 確保雙王第 1 隻清掉後的空檔也能立刻偵測到被沉默的藍巨石並進 soft_banned，絕不在第 2 隻王浪費爆發名額
            for b, r in self.tw.check(board, fresh, now):
                acts.append(f"巨石觸發沒反應（被沉默？）：{cell_zh(b)}／{cell_zh(r)} 暫停 {TRIG_BAN:.0f} 秒")
        if BOULDER_TRIGGER and allow_trigger and on_field:
            # 場上沒怪就先別放（使用者 2026-12-16：有怪再放巨石技能）
            # 來源藍巨石必須是這張圖真的看到充滿電；目標紅巨石若因剛射雷射粉紅閃光暫時 unknown，
            # 仍允許沿用 seen 記憶（不卡頓 1 秒），且 TriggerWatch 只暫停 (藍,紅) 配對不鎖死整顆紅。
            active_ban = {i for i, t in banned.items() if now <= t} if isinstance(banned, dict) else set(banned)
            cd = BOSS_TRIGGER_COOLDOWN if (boss_wave and self.boss_out) else TRIGGER_COOLDOWN
            no_src = active_ban | (set(board) - fresh) | {i for i, t in self.trig_at.items() if now - t < cd}
            if not blue_only:
                # 剛被打的紅格讀成「充滿的藍」，是來源那顆飛過去還沒打完的動畫：真的換位了也剛放電，
                # 拿它去打別顆同點數的紅會合掉（2026-12-23 第 35 回合，維持期少了兩格）
                no_src |= {r for r, (_, _, t) in self.hit_at.items() if now - t < HIT_SETTLE}
            red_cells = {i for i, d in board.items() if kind(d) == "boulder_red"}
            ban_reds = self.tw.banned_reds()
            if ban_reds and not (red_cells - ban_reds):
                ban_reds = set()     # 場上所有紅都被標記時不封死，保留最後手段
            no_dst = active_ban | ban_reds | {i for i in set(board) - fresh if kind(board[i]) != "boulder_red"}
            ban_pairs = self.tw.banned_pairs()
            only_red = None
            if use_single_red and not blue_only:
                blues = [i for i, d in board.items() if i not in no_src and d[0] == "boulder" and d[2] == "charged"]
                only_red, waiting = self._resolve_anchor_red(board, fresh, no_dst, blues, ban_pairs, now)
                if waiting:
                    return fired, acts
            if only_red is None:
                ban_pairs = ban_pairs | self._unsettled_pairs(board, fresh, now)
            moves = plan_boulders_all(board, no_src, blue_only=blue_only, dst_ban=no_dst,
                                      ban_pairs=ban_pairs, only_red=only_red, soft_ban=self.tw.soft_banned(now),
                                      fresh_dst=fresh)
            if hold:
                if leaking:
                    # boss 前回合怪真的過 x=380 快漏：單輪只放 1 顆清場（7 星紅一發秒 7 隻），絕不一口氣把留給 boss 的 5–7 顆滿藍全放光；
                    # 若下一幀（0.15s 後）仍有怪在出口會立刻再補 1 顆，保命與留藍兼得（45 回合前等 LEAK_GAP 秒看到結果再補）
                    moves = moves[:1] if self.is_late or now - self.last_trig >= LEAK_GAP else []
                else:
                    # boss 前且怪還沒過出口警戒段：動態封頂保留數（藍 ≤5 留 total-1、藍 ≥6 留 total-2，最多留 keep 顆，保底留藍清小怪；
                    # 45 回合前的騎士照 KNIGHT_SPARE，預設全留：第 14 回合小怪弱，盤面被轉掉要多花四分鐘重排。
                    # 2026-12-23 連線：五顆藍一起充滿，照 total-1 馬上放掉一顆，5 秒後騎士出生只剩 4 顆，差 3930 血沒打死）
                    total_blues = sum(1 for d in board.values() if d[0] == "boulder" and d[2] in ("blue", "charged"))
                    if self.knight_next and not self.is_late:
                        spare = KNIGHT_SPARE
                    else:
                        spare = 2 if total_blues >= 6 else 1
                    eff_keep = min(keep, max(0, total_blues - spare))
                    charged = sum(1 for i, d in board.items()
                                  if i not in no_src and d[0] == "boulder" and d[2] == "charged")
                    n = max(0, charged - eff_keep)
                    if self.knight_next and not self.is_late and self.pre_at is not None:
                        # 騎士出生前充得回來的先打：趁怪還在扭曲範圍打掉，不要拖到快漏了才救（那時打的到騎士出生還沒充滿）。
                        # 2026-12-23 五場連線有四場在騎士前 5～7 秒又打掉 1～3 顆，兩場因此只剩 2 發、整盤被換掉
                        left = self.pre_at + KNIGHT_PRE_SEC - now
                        full = self.charge_sec()
                        free = [m for m in moves if full / max(1, board[m[0]][1]) + CHARGE_SLACK <= left]
                        moves = free + [m for m in moves if m not in free][:max(0, n - len(free))]
                    else:
                        moves = moves[:n]
            if boss_wave and not self.boss_out:
                self.out_since = None
                moves = []              # boss 回合、boss 還沒出來：全部留著，絕不空放
            elif boss_wave:
                # boss 已出場：傳送門露頭當幀立刻多紅並行爆發（BOSS_WARP_RESERVE=0 不等進扭曲圈，搶在 4500+ 1.0s 前搖前秒王）；
                # 45+ 雙王單輪上限 BOSS_LATE_BURST_CAP (3) 發（~0.33s）保留彈藥給第 2 隻，若未死 50ms 後下一幀立即續補 3 發。
                self.out_since = None
                if (self.is_late and BOSS_WARP_RESERVE > 0 and not leaking
                        and self.boss_seen is not None and now - self.boss_seen < BOSS_WARP_WAIT):
                    pz = path_zones(img) if c.ROWS_Y == c.ROWS_Y_COOP else None
                    boss_in_warp = (pz["warp"] >= BOSS_WARP_PX) if pz is not None else in_warp
                    if not boss_in_warp:
                        # 圈外單發只有 57.5% 打不死王：就算場上有 7 顆滿藍，進圈前最多只先打 1 發探傷，
                        # 完整保留滿藍與紅巨石狀態等 0.35 秒王進扭曲圈（180% 增傷）立刻並行秒殺並留彈給第 2 隻
                        charged = sum(1 for i, d in board.items()
                                      if i not in no_src and d[0] == "boulder" and d[2] == "charged")
                        moves = moves[:min(1, max(0, charged - BOSS_WARP_RESERVE))]
                if self.is_late and not leaking:
                    if BOSS_SHOT_SETTLE > 0 and now - self.boss_fired_at < BOSS_SHOT_SETTLE:
                        moves = []
                    elif BOSS_LATE_BURST_CAP > 0:
                        moves = moves[:BOSS_LATE_BURST_CAP]
                if moves:
                    self.boss_fired_at = now
            elif in_warp or leaking:
                self.out_since = None
                # 小怪在扭曲範圍內（傷害 180%）或已過橫路中段快到出口：
                # 單紅維持期且還沒快漏怪時稍微節流（0.5 秒一發，7 星紅一次秒 7 隻），減少無謂換位；快漏怪立刻全速
                if single_red and not leaking and now - self.last_trig < MINION_WARP_GAP:
                    moves = []
            else:
                # 怪還沒走到扭曲範圍：先留著等它進範圍；等 MINION_WAIT_WARP 秒還沒進，才一次一顆、間隔 MINION_TRIGGER_GAP 秒
                self.out_since = self.out_since or now
                moves = (moves[:1] if now - self.out_since >= MINION_WAIT_WARP
                         and now - self.last_trig >= MINION_TRIGGER_GAP else [])
            drag_elapsed = 0.0
            for b, r, msg in moves:
                t_d0 = time.monotonic()
                c.drag_cell(b, r, TRIGGER_DRAG_MS)
                drag_elapsed += time.monotonic() - t_d0
                t_done = now + drag_elapsed
                self.last_trig = t_done
                acts.append(msg)
                fired |= {b, r}
                self.trig_at[b] = t_done
                self.hit_at[r] = (b, board[b][1], t_done)
                self.tw.record(b, r, t_done, both_charged=(board[r][0] == "boulder" and board[r][2] == "charged"))
                if use_single_red and not blue_only:
                    self.anchor_red = r
                    self.anchor_pair = (b, r)
                    self.anchor_fired_at = t_done
                    self.anchor_pending = True
        return fired, acts

    def step(self, img, board, fresh, banned, now, allow_trigger=True, blue_only=False, single_red=False):
        """執行這輪的回合／boss 判斷與巨石觸發，回傳 (fired, acts, critical)。"""
        acts, hold, boss_wave, keep = self.update_wave(img, now)
        fired, trig_acts = self.trigger_boulders(img, board, fresh, banned, now, hold, boss_wave, keep,
                                                 allow_trigger, blue_only=blue_only, single_red=single_red)
        if trig_acts:
            acts.extend(trig_acts)
        critical = self.boss_critical() or (hold and (BOSS_HOLD_ALL or self.knight_next or self.is_late))
        return fired, acts, critical


TRIG_CHECK = 0.4     # 拖完幾秒看有沒有觸發（實機練習：0.4 秒後 5/6 次已不是充滿）
TRIG_FAIL_N = 2      # 連續幾次沒吃到才暫停
TRIG_BAN = 5.0       # 暫停該配對幾秒（不封整顆紅，縮為 5 秒更快恢復）


def plan_boulders_all(board, ban=(), blue_only=False, dst_ban=None, ban_pairs=(), only_red=None, soft_ban=(), fresh_dst=None):
    """所有充滿的藍巨石配對觸發：
    - blue_only=False（標準規則）：各配一顆不同的紅巨石（點數高的紅優先，7 點紅一次打 7 隻）；
      指定 only_red 時只對該單一紅巨石觸發（其餘紅巨石完全不動）。
    - blue_only=True（保留選配）：只配藍巨石。
    ban = 來源封鎖格；dst_ban = 目標封鎖格；ban_pairs = 被暫停的 (來源, 目標) 配對；
    soft_ban = 最近失敗過 1 次的來源藍格（優先讓其他健康滿藍上陣，快速區分是藍被沉默還是紅被沉默）；
    fresh_dst = 當幀清晰可見的格子集合（同星數紅巨石優先打確認未換位跳走的紅格，閃光非 fresh 紅格作為次選仍照常連發）。"""
    if dst_ban is None:
        dst_ban = ban
    # 高點數藍巨石充電較快：只放 1 顆時先放高點藍，避免高點藍滿電閒置浪費充能時間；曾失敗 1 次的藍排後
    blues = sorted((i for i, d in board.items() if i not in ban and d[0] == "boulder" and d[2] == "charged"),
                   key=lambda i: (1 if i in soft_ban else 0, -board[i][1]))
    moves = []
    if blue_only:
        targets = sorted(
            (i for i, d in board.items() if i not in dst_ban and d[0] == "boulder" and d[2] in ("blue", "charged")),
            key=lambda i: (0 if board[i][2] == "blue" else 1, -board[i][1]),
        )
        used = set()
        for b in blues:
            if b in used:
                continue
            d = board[b]
            ok = [t for t in targets if t != b and t not in used and (b, t) not in ban_pairs
                  and (d[1] == 7 or board[t][1] != d[1])]
            if not ok:
                continue
            t = ok[0]
            used.add(b)
            used.add(t)
            moves.append((b, t, f"巨石觸發 {label(d)} → {label(board[t])}"))
        return moves
    if only_red is not None:
        reds = [only_red] if (only_red not in dst_ban and kind(board.get(only_red, ("unknown", 0, None))) == "boulder_red") else []
    else:
        reds = sorted((i for i, d in board.items() if kind(d) == "boulder_red" and i not in dst_ban),
                      key=lambda i: (-board[i][1], 0 if (fresh_dst is None or i in fresh_dst) else 1, i))
    for b in blues:
        d = board[b]
        ok = [r for r in reds if (b, r) not in ban_pairs and (BOULDER_SAME_PIP_OK or board[r][1] != d[1] or d[1] == 7)]
        if not ok:
            continue
        if d[1] < 7:
            # 非 7 星優先打不同點數紅巨石：萬一拖曳瞬間剛好放電／延遲，不同點絕不會誤合成變成別種骰子
            diff = [r for r in ok if board[r][1] != d[1]]
            if diff:
                ok = diff
        r = ok[0]
        reds.remove(r)
        moves.append((b, r, f"巨石觸發 {label(d)} → {label(board[r])}"))
    return moves


def plan_joker(board, fodder, need, ban=()):
    """小丑複製成「自己這格」要的骰子（同點數才複製得到）；優先處理 PRIORITY_CELLS 與高點數小丑。
    只從傳入的 fodder 挑小丑（配合外層連續 ≥2 幀＋當幀清晰可見防護，避免單幀誤讀把排好骰子拖去誤合成）。
    巨石格自動平衡紅藍：場上紅巨石 <2 顆時先補紅，已有 ≥2 顆紅時優先複製藍巨石（加速充能與輸出）。
    不複製旋律：最後要清掉的東西，多複製一顆就多清一顆（使用者 2026-12-20：「一直複製旋律幹嘛」）。"""
    jokers = sorted(
        (j for j in fodder if board[j][0] == "joker" and j in need and j not in ban),
        key=lambda j: (0 if j in PRIORITY_CELLS else 1, -board[j][1]),
    )
    red_n = sum(1 for d in board.values() if kind(d) == "boulder_red")
    for j in jokers:
        dj = board[j]
        want = need[j]
        if BOULDER_TRIGGER and want.startswith("boulder"):
            prefer = "boulder_red" if red_n < 2 else "boulder_blue"
            cand = [i for i, d in board.items()
                    if i != j and i not in ban and d[1] == dj[1] and kind(d) == prefer]
            if not cand:
                cand = [i for i, d in board.items()
                        if i != j and i not in ban and d[1] == dj[1] and d[0] == "boulder"]
        else:
            cand = [i for i, d in board.items()
                    if i != j and i not in ban and d[1] == dj[1] and kind(d) == want]
            if not cand and want.startswith("boulder"):
                cand = [i for i, d in board.items()
                        if i != j and i not in ban and d[1] == dj[1] and d[0] == "boulder"]
        if cand:
            return (j, cand[0], f"小丑（{cell_zh(j)}）複製 {label(board[cand[0]])}")
    return None


def _last_two(board, cells):
    """同色巨石剩 ≤2 顆就留著不清；其中有放對格子的，就只留放對的。
    以前放錯格子（扭曲格）的那顆也一起護著：排到只差它一格時，合成、魔劍、分解都不敢動它，整局就卡在那裡。
    2026-12-23 模擬騎士換盤後重排：600 局有 5 局卡超過 30 分鐘，改了之後 0 局，平均 268 → 252 秒。"""
    if len(cells) > 2:
        return set()
    return {i for i in cells if fits(i, board[i])} or cells


def kept_red_boulders(board):
    """保護紅巨石：場上紅巨石 ≤ 2 顆時不魔劍清除／分解／合成掉，避免失去所有巨石技能觸發目標（放錯格子的例外見 _last_two）。"""
    if not BOULDER_TRIGGER:
        return set()
    return _last_two(board, {i for i, d in board.items() if kind(d) == "boulder_red"})


def kept_blue_boulders(board):
    """保護藍巨石：場上藍巨石 ≤ 2 顆時不魔劍清除／分解／合成掉，避免失去充能來源（放錯格子的例外見 _last_two）。"""
    if not BOULDER_TRIGGER:
        return set()
    return _last_two(board, {i for i, d in board.items() if d[0] == "boulder" and d[2] in ("blue", "charged")})


def _merge_max_pip(board):
    """排版模式最高可合成點數：有魔劍清錯位時最多只合到 2 點（3 點以上交給魔劍減半或分解，
    絕不把 3+ 點越合越高變成 4–6 點無法處理的雜物或高星轉換）；沒魔劍時最多合到 3 點。"""
    if SWORD_CLEAR and "sword" in DICE and any(d[0] == "sword" for d in board.values()):
        return 2
    return 3


def plan_merge(board, fodder, max_pip=None):
    """只合材料骰；版面骰、最後保留的紅巨石不動；排版期不合成高星雜物以免卡死盤面。"""
    rank = {k: n for n, k in enumerate(FODDER_ORDER)}
    keep_r = kept_red_boulders(board) | kept_blue_boulders(board)
    cap = _merge_max_pip(board) if max_pip is None else max_pip
    best = None
    for a, b in itertools.combinations(sorted(fodder - keep_r), 2):
        da, db = board[a], board[b]
        if da[0] == "joker" or kind(da) != kind(db) or da[1] != db[1] or da[1] >= 7 or da[1] > cap:
            continue
        score = (0 if (a in PRIORITY_CELLS or b in PRIORITY_CELLS) else 1, da[1], rank.get(kind(da), 99))
        if best is None or score < best[0]:
            best = (score, a, b)
    if best:
        _, a, b = best
        # 合成後新骰子出現在被拖到的那格（b）：讓它落在要扭曲的格子（扭曲格少、小丑也難湊）
        if WANT[a] == "warp" and WANT[b] != "warp":
            a, b = b, a
        if a in PRIORITY_CELLS and b not in PRIORITY_CELLS:
            a, b = b, a        # 合成結果落在優先格
        return (a, b, f"合成 {label(board[a])}")
    return None


def plan_unstuck(board, keepers, fodder, all_fodder=None):
    """盤面滿又沒得合：放錯位置的小丑複製同點低星材料（≤ _merge_max_pip），湊一對下一輪合掉。
    不複製高星（避免把 3+ 點合成 4–6 星雜物）、不複製 7 點、不複製保留的魔劍／轉換、不複製旋律，有其他選擇時避開轉換。"""
    skip = kept_transfers(board, keepers) | kept_swords(board, keepers, all_fodder)
    cap = _merge_max_pip(board)
    for j in sorted(fodder):
        dj = board[j]
        if dj[0] != "joker" or dj[1] >= 7 or dj[1] > cap:
            continue
        cand = [i for i in fodder if i != j and i not in skip
                and board[i][1] == dj[1] and board[i][0] not in ("joker", "melody")]
        if cand:
            keep_b = kept_red_boulders(board) | kept_blue_boulders(board)
            cand.sort(key=lambda i: (1 if i in keep_b else 0, 1 if board[i][0] == "transfer" else 0, i))
            return (j, cand[0], f"卡住，小丑複製 {label(board[cand[0]])} 湊對")
    return None


def kept_transfers(board, keepers=None):
    """留著調位置的轉換（點數高的優先，點數高才換得動更多骰子）。"""
    if KEEP_TRANSFERS <= 0:
        return set()
    if keepers is None:
        keepers = split_board(board)[0]
    if len(keepers) >= TRANSFER_RELEASE_AT:
        return set()
    ts = sorted((i for i, d in board.items() if d[0] == "transfer"), key=lambda i: -board[i][1])
    return set(ts[:KEEP_TRANSFERS])


def sword_phase(board, keepers=None):
    if not SWORD_CLEAR:
        return False
    if keepers is None:
        keepers = split_board(board)[0]
    return len(keepers) >= SWORD_FROM


def only_swords_left(board, fodder=None, keepers=None):
    """除了魔劍以外全部排好（盤面 15 格皆已辨識且無空格／unknown／blocked，其餘全是 keepers，錯位的只剩魔劍）。"""
    if keepers is None or fodder is None:
        k2, f2, _ = split_board(board)
        keepers = k2 if keepers is None else keepers
        fodder = f2 if fodder is None else fodder
    return (bool(fodder) and len(keepers) + len(fodder) == len(board)
            and all(board[i][0] == "sword" for i in fodder))


def kept_swords(board, keepers=None, fodder=None):
    if not sword_phase(board, keepers) or only_swords_left(board, fodder, keepers):
        return set()
    # 優先留 1 點的魔劍當「按魔劍鈕用」；若場上沒有 1 點魔劍，保底留 1 顆 2 點魔劍免得把最後一把魔劍合掉／分解掉
    ss = sorted((i for i, d in board.items() if d[0] == "sword" and d[1] == 1))
    if not ss:
        ss = sorted((i for i, d in board.items() if d[0] == "sword" and d[1] == 2))
    return set(ss[:KEEP_SWORDS])


def pick_sword_victim(board, fodder, keepers=None, all_fodder=None):
    """魔劍主人：永遠先砍高星錯位與 ≥2 點轉換（不放著 6 星錯位跑去砍 1 星），無 ≥2 點錯位時中後期才清 1 點孤骰。"""
    if keepers is None or all_fodder is None:
        k2, f2, _ = split_board(board)
        keepers = k2 if keepers is None else keepers
        all_fodder = f2 if all_fodder is None else all_fodder
    if only_swords_left(board, all_fodder, keepers):   # 其他都排好了 → 魔劍自己當主人，點數減半到 1 點後消失
        return min(fodder, key=lambda i: board[i][1], default=None)   # fodder 可能被這輪觸發的格子扣光
    skip = kept_transfers(board, keepers) | kept_swords(board, keepers, all_fodder) | kept_red_boulders(board) | kept_blue_boulders(board)
    cand = [i for i in fodder if i not in skip
            and board[i][0] not in ("empty", "blocked", "joker")]  # 小丑不當魔劍主人
    if not cand:
        if (len(keepers) >= SWORD_MID_AT and all_fodder and all(board[i][0] in ("sword", "joker") for i in all_fodder)
                and not any(d[0] in ("unknown", "blocked") for d in board.values())):
            # 錯位的只剩魔劍和小丑：小丑留著等同點的來複製，先砍魔劍自己，不要空等
            return min((i for i in fodder if board[i][0] == "sword"), key=lambda i: board[i][1], default=None)
        return None
    # 1. 優先格（格 10）上的 ≥2 點錯位先砍
    pri = [i for i in cand if i in PRIORITY_CELLS and board[i][1] >= 2]
    if pri:
        return max(pri, key=lambda i: board[i][1])
    # 2. 有任何 ≥2 點錯位（特別是會亂換位的 ≥2 點轉換，其次點數最高的雜物如 扭曲6／魔劍5）→ 優先砍高星減半
    hi = [i for i in cand if board[i][1] >= 2]
    if hi:
        return max(hi, key=lambda i: (1 if board[i][0] == "transfer" else 0, board[i][1]))
    # 3. 全是 1 點錯位：前期留著合成省 SP；中後期優先清「優先格」或「沒得合成的孤立 1 點骰」
    if len(keepers) < SWORD_MID_AT:
        return None
    pri1 = [i for i in cand if i in PRIORITY_CELLS]
    if pri1:
        return pri1[0]
    counts = {}
    for i in all_fodder:
        if board[i][1] == 1 and board[i][0] not in ("empty", "blocked", "joker"):
            k = kind(board[i])
            counts[k] = counts.get(k, 0) + 1
    rank = {k: n for n, k in enumerate(FODDER_ORDER)}
    # 孤立 1 點（沒同伴可合成）優先，其次照 FODDER_ORDER（魔劍／轉換先清）
    return min(cand, key=lambda i: (0 if counts.get(kind(board[i]), 0) <= 1 else 1, rank.get(kind(board[i]), 99), i))


def plan_melody_joker(board, need, src, ok, touch=True):
    """旋律幫錯位的小丑湊點數（只在小丑現在沒得複製時）：
    - 旋律的點數場上有那格要的骰子 → 旋律跟小丑換，小丑馬上能複製；
    - 旋律跟小丑同點 → 旋律改跟一顆那格要的骰子換，換出一顆跟小丑同點的（會動到排好的，touch=False 時不做）。
    src = 現在能用的旋律，ok = 讀穩、沒被鎖的格子。
    2026-12-23 模擬：第 15 回合騎士把整盤換掉之後，有做這個平均快 9 秒排好；平常沒有差別。"""
    many = len(red_cells(board)) > 2
    best = None
    for j, want in need.items():
        if board[j][0] != "joker" or j not in ok:
            continue
        base, pj = want.split("_")[0], board[j][1]
        have = [k for k in ok if board[k][0] == base]
        pips = {board[k][1] for k in have}
        if not have or pj in pips:
            continue
        for m in src:
            if board[m][1] in pips:
                score, dst = (j not in PRIORITY_CELLS, 0, 0), j
            elif board[m][1] == pj and touch:
                # 先拿放錯位置的，再拿最低點的；巨石換完會重抽顏色，紅夠多就優先拿紅的
                dst = min(have, key=lambda k: (fits(k, board[k]), k in PRIORITY_CELLS,
                                               base == "boulder" and (kind(board[k]) == "boulder_red") != many, board[k][1], k))
                score = (j not in PRIORITY_CELLS, 1, board[dst][1])
            else:
                continue
            if best is None or score < best[0]:
                best = (score, (m, dst, f"旋律幫小丑：{label(board[m])} → {label(board[dst])}"))
    return best[1] if best else None


def plan_melody_red(board, need, src, ok, cap=None):
    """旋律刷藍：跟一顆不同點數的紅巨石換點數，那顆會重抽紅藍（實測各一半）。
    紅已經超過 cap（預設 MAX_REDS）、或照還缺的巨石估會超過時才換；先挑點數最接近的，少把 7 點換成 1 點。
    反過來一顆紅都沒有時，藍巨石沒有東西可打：拿一顆藍的去換，抽一顆紅回來。"""
    cap = MAX_REDS if cap is None else cap
    if cap <= 0:
        return None
    reds = red_cells(board)
    if reds:
        lack = sum(w.startswith("boulder") for w in need.values())
        if len(reds) + MELODY_RED_MARGIN * lack <= cap:
            return None
        pool, why = reds, "旋律刷藍"
    else:
        pool = [i for i, d in board.items() if d[0] == "boulder" and WANT[i].startswith("boulder")]
        if len(pool) < 2 or any(d[0] in ("unknown", "blocked") for d in board.values()):
            return None                         # 有格子沒讀到：說不定紅的就在那裡
        why = "旋律補紅"
    pairs = [(m, r) for m in src for r in pool if r in ok and board[r][1] != board[m][1]]
    if not pairs:
        return None
    m, r = min(pairs, key=lambda p: (abs(board[p[0]][1] - board[p[1]][1]), p))
    return (m, r, f"{why}：{label(board[m])} → {label(board[r])}（紅 {len(reds)} 顆）")


def plan_transfer_layout(board, fodder, keepers=None):
    """轉換 T 在格 q；把 T 拖到「q 格要的種類、但放錯位置、點數比 T 低」的骰子 X 上，
    交換後 X 就到了 q 格。來源轉換本身也須在 fodder（已通過封鎖與連續穩定檢查）內。"""
    fodder_set = set(fodder)
    for t in sorted(kept_transfers(board, keepers) & fodder_set, key=lambda i: -board[i][1]):
        tp = board[t][1]
        cand = [x for x in fodder if x != t and board[x][0] not in ("transfer", "joker")
                and board[x][1] < tp and fits(t, board[x])]
        if cand:
            x = max(cand, key=lambda x: board[x][1])
            return (t, x, f"轉換調位：{label(board[x])} 換到{cell_zh(t)}")
    return None


def pick_decompose(board, fodder, keepers=None, all_fodder=None, stuck=False):
    """分解目標（60 秒冷卻珍貴）：優先清 ≥2 點轉換與高星錯位（3–7 星）；
    1 點轉換不會跟任何骰子換位，非收尾期（<12 格排好）不拿 60 秒分解去浪費在 1 點骰上。
    stuck = 盤面滿又完全沒事可做（例如排好 11 格、剩 4 顆 1 點小丑）：不限點數，總比永遠卡住好。"""
    if keepers is None or all_fodder is None:
        k2, f2, _ = split_board(board)
        keepers = k2 if keepers is None else keepers
        all_fodder = f2 if all_fodder is None else all_fodder
    keep_t = kept_transfers(board, keepers) | kept_swords(board, keepers, all_fodder) | kept_red_boulders(board) | kept_blue_boulders(board)
    cand = [i for i in fodder if board[i][0] not in ("empty", "blocked") and i not in keep_t]
    if not cand:
        return None
    has_empty = any(d[0] == "empty" for d in board.values())
    # 優先格（格 10）放錯且 ≥2 點：先分解它（1 點優先格交給魔劍或合成即可，不浪費 60 秒冷卻）
    pri = [i for i in cand if i in PRIORITY_CELLS and board[i][1] >= 2]
    if pri:
        return max(pri, key=lambda i: board[i][1])
    if SWORD_CLEAR and "sword" in DICE and len(keepers) < SWORD_MID_AT and not stuck:
        # 前期（有魔劍的牌組）：只分解會亂換位的 ≥2 點轉換，或魔劍得砍很久的 ≥4 點高星雜物（絕不分解 1 點）
        cand = [i for i in cand if (board[i][0] == "transfer" and board[i][1] >= 2) or board[i][1] >= 4]
    else:
        # 中後期：優先保留 60 秒分解給 ≥2 點錯位；只有收尾（≥12 格排好）且盤面滿、沒有 ≥2 點錯位時才分解 1 點
        hi = [i for i in cand if board[i][1] >= 2]
        if hi:
            cand = hi
        elif has_empty or (len(keepers) < 12 and not stuck):
            return None
        else:
            # 收尾卡最後 1–3 格全是 1 點：優先格或非小丑先分解
            pri1 = [i for i in cand if i in PRIORITY_CELLS]
            if pri1:
                return pri1[0]
    if not cand:
        return None
    # 分數：點數 + (會亂換位的 ≥2 點轉換加 2 分)；同分優先保留小丑
    return max(cand, key=lambda i: (
        board[i][1] + (2 if board[i][0] == "transfer" and board[i][1] >= 2 else 0),
        board[i][0] != "joker",
        board[i][1],
    ))


def plan_transfer(board):
    transfers = sorted((i for i, d in board.items() if d[0] == "transfer"), key=lambda i: -board[i][1])
    for t in transfers:
        for target in TRANSFER_TARGETS:
            cand = [i for i, d in board.items() if kind(d) == target and d[1] < board[t][1]]
            if cand:
                i = max(cand, key=lambda i: board[i][1])
                return (t, i, f"轉換 {label(board[t])} → {label(board[i])}")
    return None


def pick_master(board):
    rank = {k: n for n, k in enumerate(MASTER_ORDER)}
    cand = [i for i, d in board.items() if d[0] not in ("empty", "blocked", "unknown")]
    if not cand:
        return None
    return min(cand, key=lambda i: (rank.get(kind(board[i]), 99), board[i][1]))


def show(board):
    return "\n".join(
        " ".join(label(board[r * 5 + col]).ljust(4, "　") for col in range(5)) for r in range(3))


def detect_juniu_deck(img):
    """從下方牌組欄第 3 格（UPGRADE_X[2]）自動辨識遊戲實際帶的是「巨扭（旋律）」還是「巨扭（轉換）」。
    實測：轉換按鈕（亮／暗）warm=1281–2102、pink=372–1114；旋律按鈕為銀白五線譜 warm≤100、pink≤28。
    畫面過暗或無法確定時回傳 None（維持原牌組）。"""
    if img is None or getattr(img, "ndim", 0) < 3 or img.shape[0] < 920 or img.shape[1] < 310:
        return None
    x2 = c.UPGRADE_X[2]
    patch = img[840:915, x2 - 32:x2 + 32, :3].astype(np.int16)
    if float(patch.mean()) < 60:
        return None
    r, g, b = patch[:, :, 0], patch[:, :, 1], patch[:, :, 2]
    warm = int((r > g + 25).sum())
    pink = int(((r > g + 35) & (r > 150)).sum())
    if warm >= 700 and pink >= 200:
        return "巨扭"
    if warm <= 250 and pink <= 80 and abs(float(r.mean() - g.mean())) <= 18 and float(b.mean() - r.mean()) >= -10:
        return "巨扭（旋律）"
    return None


def sync_coop_layout(img, wb):
    """非鎖定合作模式下依畫面更新盤面座標，有切換時回傳 True。"""
    mode_before = list(c.ROWS_Y)
    if not (c.ROWS_Y == c.ROWS_Y_COOP and (card_bonus(img) is not None or wb.is_late)):
        c.set_layout(img)
    return c.ROWS_Y != mode_before


def loop_sleep(wb, critical, acts, idle):
    """共用主迴圈休眠節奏：王波全程 20 FPS、關鍵期 0.15s、單紅換位確認 0.06s、閒置漸進降頻。"""
    cap = IDLE_MAX_BOULDER if BOULDER_TRIGGER else IDLE_MAX
    if wb.waiting_boss() or wb.wave_state == "boss":
        time.sleep(0.05)       # 王回合全程 20 FPS 緊盯（含等露頭與雙王第 1、2 隻間隔），絕不拉長休眠錯過王
    elif critical:
        time.sleep(0.15)       # boss 前一回合或關鍵期：看得很勤
    elif wb.anchor_pending:
        time.sleep(0.06)       # 單紅剛開火，短等 1 幀確認 50% 換位落點
    elif not any(a.startswith("巨石觸發") for a in acts):   # 剛觸發過就馬上再看一次
        time.sleep(min(cap, TICK + 0.25 * idle))


class LayoutRunner:
    """排版期共用狀態與執行引擎（bot.py 與 juniu.py 共用同一份實作，消除雙份維護漂移）。"""

    def __init__(self):
        self.last_transfer = 0.0
        self.last_sword = 0.0
        self.melody_wait = 0.0
        self.melody_miss = 0.0  # 上次旋律拖了沒反應是什麼時候；換成功就歸零
        self.sword_victim = None
        self.red_cap = None         # 這時候最多留幾顆紅（主程式每輪給，見 WaveBossTracker.red_cap）；None = MAX_REDS
        self.up_i = 0
        self.up_lit = {}            # 升級鈕從何時開始亮著
        self.last_move = None
        self.banned = {}
        self.decomp = None
        self.decomp_wait = 0.0
        self.last_sp = 0.0
        self.joker_up = {}      # 小丑格 → (讀穩的點數, 從什麼時候開始是這個點數)
        self.pips = {}          # 格 → (種類, 點數)，讀穩的；用來看隊友有沒有幫忙打高
        self.helps = 0          # 這場看到隊友打高幾次
        self.stuck_since = None  # 從什麼時候開始盤面滿、什麼都做不了

    def reset_transient(self):
        """短暫看不到對戰畫面之後：還沒確認結果的動作作廢。魔劍鎖住的那格照樣鎖滿 10 秒，不清掉。"""
        self.last_move = self.decomp = self.stuck_since = None
        self.pips.clear()

    def reset_match(self):
        self.sword_victim = None
        self.banned.clear()
        self.joker_up.clear()
        self.helps = 0
        self.decomp_wait = 0.0
        self.melody_wait = self.melody_miss = 0.0
        self.reset_transient()

    def note_help(self, board, fresh, stable, fired, now):
        """數隊友幫忙打高的次數：不是我們這輪動過的格子、同一種骰子、點數變高。"""
        rose = False
        for i in fired:
            self.pips.pop(i, None)
            self.joker_up.pop(i, None)
        for i in fresh - fired:
            if is_stable(stable, board, fresh, i, now, 3, 0.8):
                (k, p), old = board[i][:2], self.pips.get(i)
                same = old is not None and old[0] == k
                rose = rose or (same and p > old[1])
                self.pips[i] = (k, max(p, old[1]) if same else p)      # 記最高點數：讀數來回跳不算
        self.helps += rose

    def waiting_jokers(self, board, fresh, stable, keepers, need, now):
        """快排完時值得留著等隊友打高的錯位小丑：不分解、不拿去複製雜物。
        排好的骰子都是 7 點，小丑要升到 7 點才複製得到；2026-12-22 合作實測升到 3、5 點時各被分解一次，
        最後一格卡了 27 分鐘，唯一成功的那次就是小丑被打到 7 點。"""
        for i in list(self.joker_up):
            if i in fresh and board[i][0] != "joker":
                del self.joker_up[i]
        out = set()
        for i, d in board.items():
            if d[0] == "joker" and is_stable(stable, board, fresh, i, now, 2, 0.4):
                p, t = self.joker_up.get(i, (0, now))
                self.joker_up[i] = (max(p, d[1]), now if d[1] > p else t)      # 只有真的升點才重新計時
        if len(keepers) < JOKER_HOLD_AT or self.helps < HELP_MIN:
            return out
        for i, (p, t) in self.joker_up.items():
            want = need.get(i)
            if want and now - t <= JOKER_HOLD and any(
                    j != i and d[1] > p and (d[0] == "boulder" if want.startswith("boulder") else kind(d) == want)
                    for j, d in board.items()):
                out.add(i)
        return out

    def no_trigger(self):
        """巨石觸發要避開的格子 {格: 到什麼時候}：暫停中的，加上正被魔劍鎖住的。
        鎖住的巨石拖了沒反應，白白浪費一發（2026-12-23 統計：513 次「沒反應」有 32 次是這個原因）。"""
        if self.sword_victim is None:
            return self.banned
        i, _, until = self.sword_victim
        return {**self.banned, i: max(until, self.banned.get(i, 0.0))}

    def expire_banned(self, now):
        for i in [i for i, t in self.banned.items() if now > t]:
            del self.banned[i]

    def try_upgrade(self, img, acts, wait=0.0):
        """輪流檢查 UPGRADE_ORDER，點第一顆可升的升級鈕（滿級 MAX 或升不起會變灰跳過）。wait：鈕要亮滿幾秒才點。"""
        if not UPGRADE_ORDER:
            return False
        now = time.time()
        for k in set(UPGRADE_ORDER):
            if upgrade_ok(img, k):
                self.up_lit.setdefault(k, now)
            else:
                self.up_lit.pop(k, None)
        for _ in range(len(UPGRADE_ORDER)):
            k = UPGRADE_ORDER[self.up_i % len(UPGRADE_ORDER)]
            self.up_i += 1
            if k in self.up_lit and now - self.up_lit[k] >= wait:
                c.tap(c.UPGRADE_X[k], c.UPGRADE_Y)
                self.up_lit.clear()         # SP 花掉了，重新等
                acts.append("升級")
                return True
        return False

    def step(self, img, clf, board, fresh, seen, stable, fired, acts, now, boss_crit,
             practice_sp=False, basic=False, allow_transfer=True, allow_sword_master=True):
        """執行一輪排版期決策與操作（魔劍→小丑／旋律／合成／卡盤→分解→升級→拖曳→召喚）。
        回傳更新後的 (img, board, fresh, now)。"""
        def split():
            keepers, fodder, need = split_board(board)
            unstick_monocolor(board, keepers, fodder)
            release_reds(board, keepers, fodder,
                         {i for i in board if is_stable(stable, board, fresh, i, now, 2, 0.4)},
                         self.red_cap if need else None)        # 15 格都對了：不為了騎士再拆
            return keepers, fodder, need

        has_empty = any(d[0] == "empty" for d in board.values())
        can_summon = summon_ready(img)
        if (practice_sp and has_empty and not can_summon and now_sp_ok(img)
                and time.time() - self.last_sp > 3):
            c.tap(*PRACTICE_SP_BTN)            # 只在練習模式畫面才按（正式對局沒有這顆）
            self.last_sp = time.time()
            acts.append("練習補 SP")
            c.sleep(0.3)
            img = c.screencap()
            can_summon = summon_ready(img)
        # 召喚排在這輪最後才按：按完 0.1 秒內就拖，遊戲常不理那一手，那格白等 15 秒。
        # 2026-12-23 連線對局：先召喚再拖 30 次漏 9 次，只拖 90 次漏 0 次
        summon = has_empty and can_summon

        keepers, fodder, need = split()
        move = None
        if basic:
            move = plan_merge(board, {i for i, d in board.items() if d[0] not in ("empty", "blocked")}, max_pip=6)
        else:
            if (allow_sword_master and USE_SWORD_MASTER and now - self.last_sword > SWORD_EVERY
                    and any(d[0] == "sword" for d in board.values())):
                m = pick_master(board)
                if m is not None:
                    c.tap(c.UPGRADE_X[DICE.index("sword")], c.UPGRADE_Y)
                    c.sleep(0.5)
                    c.tap(c.COLS_X[m % 5], c.ROWS_Y[m // 5])
                    self.last_sword = now
                    acts.append(f"魔劍主人 {label(board[m])}")
                    c.sleep(0.3)
                    board, fresh = merge_board_reads(clf.read_board(c.screencap()), seen, stable, time.time())
                    keepers, fodder, need = split()
            if self.sword_victim:
                sv, sv_dice, sv_until = self.sword_victim
                cur_sv = board.get(sv, ("unknown", 0, None))
                # 魔劍紫色倒數光環偶爾會讓點數讀數抖動：只在時間到、該格變空、變成別種骰子或已放對時才解鎖。
                # 紅太多而砍的紅巨石本來就在對的格子，不能因為「已放對」就解鎖：巨石會去打它、合成會去拉它，全都沒反應（2026-12-23 連線）
                if (now >= sv_until or cur_sv[0] == "empty"
                        or (cur_sv[0] != "unknown" and (cur_sv[0] != sv_dice[0] or (sv in keepers and not fits(sv, sv_dice))))):
                    self.sword_victim = None
            sword_lock = {self.sword_victim[0]} if self.sword_victim else set()
            self.note_help(board, fresh, stable, fired, now)
            wait_j = self.waiting_jokers(board, fresh, stable, keepers, need, now)
            early = len(keepers) < SWORD_MID_AT
            decomp_ready = DECOMPOSE and now >= self.decomp_wait and not self.decomp and decompose_ready(img)
            sure_decomp = ({i for i in fodder - set(self.banned) - fired - sword_lock - wait_j
                            if is_stable(stable, board, fresh, i, now, DECOMPOSE_CONFIRM, 0.8)}
                           if decomp_ready else set())
            has_decomp_target = (pick_decompose(board, sure_decomp, keepers, fodder) is not None) if sure_decomp else False
            # 這輪剛拖過巨石就不用魔劍：拖曳後馬上按魔劍鈕，選主人的點擊常被吃掉（選單卡住）
            if (sword_phase(board, keepers) and (early or not has_decomp_target) and not fired and not boss_crit
                    and now - self.last_sword > SWORD_EVERY
                    and any(d[0] == "sword" for d in board.values())):
                decomp_pending = {self.decomp[0]} if self.decomp else set()
                sword_pool = {i for i in fodder - fired - decomp_pending - sword_lock - set(self.banned)
                              if (not has_empty or board[i][1] >= 2)
                              and is_stable(stable, board, fresh, i, now, 2, 0.4)}
                if self.melody_wait - now <= MELODY_AGAIN:       # 這顆旋律馬上要拿去刷顏色：換完再砍（一直換不動的照砍）
                    spare = plan_melody_red(board, need, {i for i in board if melody_ready(board[i])}, set(board), self.red_cap)
                    sword_pool -= {spare[0]} if spare else set()
                v = pick_sword_victim(board, sword_pool, keepers, fodder)
                if v is not None:
                    res = sword_pick(v)
                    t_sw = time.time()
                    if res == "ok":
                        self.last_sword = t_sw
                        self.sword_victim = (v, board[v], t_sw + 10.5)
                        sword_lock = {v}
                        fired.add(v)
                        acts.append(f"魔劍清除 {label(board[v])}（{cell_zh(v)}）")
                    elif res == "not_open":
                        self.last_sword = t_sw - SWORD_EVERY + 5.0   # 冷卻中／選單沒開：5 秒後再試，別狂點卡操作
                        acts.append("魔劍選單未開（冷卻中）")
                    else:
                        self.last_sword = t_sw - SWORD_EVERY + 3.0
                        self.banned[v] = t_sw + 5.0                  # 該格點不掉（剛換位？）：暫時避開 5 秒
                        acts.append(f"魔劍清除 {label(board[v])}（{cell_zh(v)}）：選單沒關，已取消")
                    img = c.screencap()
                    now = time.time()
                    board, fresh = merge_board_reads(clf.read_board(img), seen, stable, now)
                    has_empty = any(d[0] == "empty" for d in board.values())
                    keepers, fodder, need = split()
            if allow_transfer and not move and TRANSFER_EVERY and now - self.last_transfer > TRANSFER_EVERY:
                move = plan_transfer(board)
                if move:
                    self.last_transfer = now
            # 上一次拖曳後兩格都沒變 → 失敗（例如被王沉默）：目標格封鎖 15 秒、來源格 3 秒；
            # 若剛拖完未滿 0.8 秒但格子已變化就立刻清掉，未變化則先鎖住這兩格避免重複拖曳覆蓋計時
            pending_move = set()
            if self.last_move:
                la, lb, da, db, lt = self.last_move
                src_changed = la in fresh and board[la] != da
                dst_changed = lb in fresh and board[lb] != db
                # 合成／小丑複製／旋律交換成功時來源格 la 必定變化（消失、變身、變暗）；不因目標格 lb 短暫閃爍（IX10 跳點數、巨石充能）誤判成功而重複空拖
                need_src = da[0] in ("joker", "melody") or (da[0] != "transfer" and kind(da) == kind(db))
                if src_changed or (not need_src and dst_changed):
                    self.last_move = None
                    self.melody_miss = 0.0 if da[0] == "melody" else self.melody_miss
                elif now - lt > 0.8:
                    # 僅在當幀真的確認至少一格仍未變化才封鎖；若全程被特效遮成 unknown 則直接清掉不誤封
                    if (la in fresh and board[la] == da) or (lb in fresh and board[lb] == db):
                        if da[0] == "melody" != db[0]:
                            wait = MELODY_RETRY if now - self.melody_miss < 5 * MELODY_AGAIN else MELODY_AGAIN
                            self.melody_wait, self.melody_miss = now + wait, now
                            acts.append(f"{cell_zh(la)}旋律交換沒反應，{wait:.0f} 秒後再試")
                        elif da[0] == "joker" and db[0] == "boulder":
                            self.banned[la] = now + 15   # 小丑複製巨石沒反應：只封小丑 15 秒，絕不誤封巨石影響打王觸發
                            acts.append(f"{cell_zh(la)}小丑複製沒反應，暫停 15 秒")
                        else:
                            self.banned[lb] = now + 15
                            self.banned[la] = now + 3
                            acts.append(f"{cell_zh(lb)}沒反應，暫停 15 秒")
                    self.last_move = None
                else:
                    pending_move = {la, lb}
            if self.decomp:
                di, before, dt = self.decomp
                if di in fresh and board[di] != before:
                    self.decomp = None
                elif now - dt > 1.0:        # 超過 1 秒骰子還在：分解冷卻中
                    self.decomp_wait = now + DECOMPOSE_RETRY
                    acts.append("分解冷卻中")
                    self.decomp = None
            pending_decomp = {self.decomp[0]} if self.decomp else set()
            ban = set(self.banned) | fired | pending_move | pending_decomp | sword_lock
            usable = fodder - ban
            sure_usable = {i for i in usable if is_stable(stable, board, fresh, i, now, 2, 0.4)}
            # 複製對象是巨石時要讀得更穩：7 點巨石的水位線切過星星、或換位縮小那瞬間會讀成別的點數（實測 1.3%），
            # 照著複製只會沒反應、小丑白白停 15 秒
            joker_ban = ban | {i for i, d in board.items()
                               if not is_stable(stable, board, fresh, i, now, *((3, 0.8) if d[0] == "boulder" else (2, 0.4)))}
            merge_skip = kept_swords(board, keepers, fodder) | (kept_transfers(board, keepers) if allow_transfer else set())
            melodies = {i for i in sure_usable if melody_ready(board[i])} if now >= self.melody_wait else set()
            swap_ok = set(board) - joker_ban
            move = (move
                    or (plan_transfer_layout(board, sure_usable, keepers) if allow_transfer else None)
                    or plan_joker(board, sure_usable, need, joker_ban)
                    or plan_melody_joker(board, need, melodies, swap_ok, touch=not boss_crit)
                    or (plan_merge(board, sure_usable - merge_skip) if (not has_empty or can_summon) else None))
            if (not move or move[2].startswith("巨石觸發")) and not has_empty:
                move = plan_unstuck(board, keepers, sure_usable - wait_j, fodder) or move
            if not move and not boss_crit:
                move = plan_melody_red(board, need, melodies, swap_ok, self.red_cap)
            if move or has_empty or pending_move or self.decomp or self.sword_victim:
                self.stuck_since = None
            elif self.stuck_since is None:
                self.stuck_since = now
            if DECOMPOSE and not boss_crit and now >= self.decomp_wait and not self.decomp and decompose_ready(img):
                sure = {i for i in fodder - ban - wait_j
                        if is_stable(stable, board, fresh, i, now, DECOMPOSE_CONFIRM, 0.8)}
                stuck = self.stuck_since is not None and now - self.stuck_since > STUCK_SEC
                i = pick_decompose(board, sure, keepers, fodder, stuck)
                if i is not None and not (move and i in move[:2]):
                    if SAVE_DECOMP:
                        try:
                            from PIL import Image
                            cx, cy = c.COLS_X[i % 5], c.ROWS_Y[i // 5]
                            Image.fromarray(img[cy - 40:cy + 40, cx - 40:cx + 40, :3]).resize((160, 160)).save(
                                os.path.join(c.app_dir(), "logs",
                                             time.strftime("decomp_%H%M%S_") + f"{i}.png"))
                        except (OSError, ValueError):
                            pass
                    c.swipe(c.COLS_X[i % 5], c.ROWS_Y[i // 5], *c.DECOMPOSE, 300)
                    t_dec = time.time()
                    self.decomp = (i, board[i], t_dec)
                    self.decomp_wait = t_dec + DECOMPOSE_COOLDOWN
                    fired.add(i)
                    acts.append(f"分解 {label(board[i])}（{cell_zh(i)}）")
            will_open = (self.decomp is not None) or (move is not None and move[2].startswith("合成"))
            if not has_empty and not will_open:
                self.try_upgrade(img, acts, UPGRADE_WAIT)
        if move:
            a, b, msg = move
            c.drag_cell(a, b)
            for i in (a, b):
                self.pips.pop(i, None)          # 自己合成出來的點數變高，不是隊友幫忙打的
            self.last_move = (a, b, board[a], board[b], time.time())
            if board[a][0] == "melody" and board[b][0] != "melody":
                self.melody_wait = time.time() + MELODY_SETTLE
            acts.append(msg)
            fired |= {a, b}
        if summon:
            for _ in range(SUMMON_TAPS):
                c.tap(*c.SUMMON)
            acts.append("召喚")
        return img, board, fresh, now


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--basic", action="store_true")
    ap.add_argument("--seconds", type=float, default=0)
    ap.add_argument("--deck", help="牌組名稱（decks/ 裡的檔名）或 .json 路徑")
    ap.add_argument("--practice-sp", action="store_true",
                    help="練習模式測試用：SP 不夠召喚時按左上「SP +10000」")
    args = ap.parse_args()
    if not args.dry:
        _prune_files()
        _tee_log()
        print("優先權：" + tune_priority(), flush=True)
    if args.deck:
        apply_deck(args.deck)
    print(f"牌組：{DECK_NAME}", flush=True)

    clf = Classifier(names=DICE)
    start = time.time()
    lr = LayoutRunner()
    seen = {}              # 格 → (最後一次認得出來的骰子, 時間)
    stable = {}            # 格 → (骰子, 連續幾張都讀到它)
    idle = 0               # 連續沒事做的輪數（拿來拉長截圖間隔）
    paused = False
    done = DoneWatch()     # 版面排完了沒（STOP_WHEN_DONE 用）
    ticks, health_at = 0, time.time()
    errors_box = ERRORS
    off = 0                # 連續幾張不是對戰畫面
    sword_close_n = 0      # 連續快速關閉魔劍選單次數（上限 2，防止非對戰紫色畫面誤判造成無限迴圈）
    paused_at = 0.0
    critical = False
    boss_crit = False
    layout_init = False
    wb = WaveBossTracker()
    held = HeldGuard()
    import restart_practice
    global WD
    if WD is None and not args.dry:
        WD = recover.Watchdog(log=lambda m: print(m, flush=True))
    while True:
        try:
            img = c.screencap()
        except (OSError, subprocess.SubprocessError) as e:
            if WD is None or args.dry:
                raise
            WD.capture_failed(e)         # 模擬器被人關掉就停在這裡、當掉就重開；否則等一下再試，連續失敗才由例外外殼接手
            try:
                img = c.screencap()
            except (OSError, subprocess.SubprocessError):
                raise e
        ticks += 1
        battle_now = args.dry or in_battle(img)
        GAP.tick(time.time(), battle_now)
        if not layout_init and battle_now:
            layout_init = True
            c.force_layout("practice" if restart_practice.screen_state(img) == "practice" else "coop")
            print(f"盤面座標：{'練習' if c.ROWS_Y == c.ROWS_Y_PRACTICE else '合作'} {c.ROWS_Y}", flush=True)
            if DECK_NAME in ("巨扭", "巨扭（旋律）"):
                det = detect_juniu_deck(img)
                if det and det != DECK_NAME:
                    apply_deck(det)
                    clf = Classifier(names=DICE)
                    print(f"偵測到下方牌組為「{DECK_NAME}」，自動切換牌組與模板", flush=True)
        if battle_now:
            sword_close_n = 0
        else:
            critical = False         # 不在對戰畫面時絕不延後 Watchdog 探測／記憶體重開／健康檢查
            boss_crit = False
        if not args.dry and not boss_crit and time.time() - health_at >= HEALTH_EVERY:
            health_at = health(ticks, health_at, errors_box)
            ticks = 0
        if WD is not None and not args.dry:
            n_ld_before = getattr(WD, "n_ld", 0)
            WD.tick(img, battle_now, defer_slow=boss_crit and battle_now)
            if getattr(WD, "n_ld", 0) > n_ld_before:
                tune_priority()      # 雷電剛被重開：重新確認宿主防干擾設定
        off = 0 if battle_now else off + 1
        if off and not paused and not args.dry and sword_close_n < 2 and "sword" in DICE and sword_menu_open(img):
            c.tap(c.UPGRADE_X[DICE.index("sword")], c.UPGRADE_Y)
            sword_close_n += 1
            print(time.strftime("%H:%M:%S"), "魔劍選主人選單卡著，立刻按魔劍鈕關掉", flush=True)
            if args.seconds and time.time() - start > args.seconds:
                break
            time.sleep(0.3)
            continue
        if held.holding(img, battle_now, time.time()):
            off = 0
            if args.seconds and time.time() - start > args.seconds:
                break
            time.sleep(0.15)
            continue
        if off >= 3 or (paused and off):      # 特效偶爾蓋住 SP 圖示 → 連 3 張都不是才算離開對戰
            if not paused:
                print(time.strftime("%H:%M:%S"), "不在對戰畫面，暫停動作", flush=True)
                paused = True
                paused_at = time.time()
            if not args.dry and sword_close_n < 4 and "sword" in DICE and sword_menu_open(img):
                c.tap(c.UPGRADE_X[DICE.index("sword")], c.UPGRADE_Y)
                sword_close_n += 1
                print(time.strftime("%H:%M:%S"), "魔劍選主人選單卡著，再按魔劍鈕關掉", flush=True)
            if not args.dry and popup_ok(img):
                c.tap(*POPUP_OK)
                print(time.strftime("%H:%M:%S"), "按掉「通知」對話框（確認）", flush=True)
            if args.seconds and time.time() - start > args.seconds:
                break
            time.sleep(0.4 if time.time() - paused_at < 5.0 else 2.0)
            continue
        if off:                 # 可能是特效閃一下：後期／王波快檢 0.1s 避免盲等
            time.sleep(0.1 if (wb.is_late or boss_crit) else TICK)
            continue
        if paused:
            print(time.strftime("%H:%M:%S"), "回到對戰畫面，繼續", flush=True)
            paused = False
            if time.time() - paused_at > 15:
                wb.reset_match()           # 停很久 = 換了一場
                lr.reset_match()
                c.force_layout("practice" if restart_practice.screen_state(img) == "practice" else "coop")
            else:
                lr.reset_transient()
            seen.clear()
            stable.clear()                 # 連續讀數也作廢（換場後同一格可能剛好同樣讀數）
            done = DoneWatch()
        if sync_coop_layout(img, wb):
            print(f"盤面座標切換 → {c.ROWS_Y}", flush=True)
            seen.clear()
            stable.clear()
            done = DoneWatch()
        tnow = time.time()
        board, fresh = merge_board_reads(clf.read_board(img), seen, stable, tnow)
        if args.dry:
            print(show(board))
            return
        now = time.time()
        lr.expire_banned(now)
        # 巨石觸發最優先：每輪一開始就把所有充滿的藍巨石各拖到一顆紅巨石（回合高時王前搖短，要快）
        fired, acts, critical = wb.step(img, board, fresh, lr.no_trigger(), now, allow_trigger=not args.basic)
        boss_crit = wb.boss_critical()
        if STOP_WHEN_DONE and not args.dry:
            if done.step(board, fresh, now) and not too_many_reds(board):
                print(time.strftime("%H:%M:%S"), f"版面排完（15 格都維持 {STOP_CONFIRM:.0f} 秒以上），自動停止", flush=True)
                break
        lr.red_cap = wb.red_cap()
        img, board, fresh, now = lr.step(img, clf, board, fresh, seen, stable, fired, acts, now, boss_crit,
                                         practice_sp=args.practice_sp, basic=args.basic)
        for i in fired:            # 動過的格子：舊讀數作廢，下次要重新看到才算
            seen.pop(i, None)
            stable.pop(i, None)
            done.right.pop(i, None)
        if acts:
            print(time.strftime("%H:%M:%S"), "；".join(acts), flush=True)
        if args.seconds and time.time() - start > args.seconds:
            break
        busy = any(not a.startswith("升級") for a in acts)
        idle = 0 if busy else idle + 1
        loop_sleep(wb, critical, acts, idle)


def run_forever():
    import sys
    import traceback
    c.claim()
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
            if WD is not None:
                WD.stop_if_closed()      # 模擬器被人關掉時，點擊、拖曳也會出錯：直接停，不要重來
            # 長時間跑偶爾會遇到 ADB 斷線之類的例外：記下來、等幾秒重來，別整個停掉
            traceback.print_exc(file=sys.stdout)
            crashes = [t for t in crashes if time.time() - t < 300] + [time.time()]
            ERRORS[0] += 1
            if "--dry" in sys.argv or "--seconds" in sys.argv:
                raise          # 測試模式（trial.py 自己會重啟）→ 真的停
            mem = "MemoryError" in traceback.format_exc()
            # 長時間跑不放棄：5 分鐘內錯太多次、或系統記憶體用光 → 等久一點再來；之後 ADB 斷線也會自己重連
            wait = 60 if (len(crashes) > 5 or mem) else 5
            print(time.strftime("%H:%M:%S"), f"出錯（5 分鐘內第 {len(crashes)} 次），{wait} 秒後重新開始"
                  + ("：系統記憶體不足" if mem else ""), flush=True)
            time.sleep(wait)


if __name__ == "__main__":
    run_forever()
