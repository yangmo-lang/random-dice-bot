"""倒轉殺專用主程式（暗殺＋回音＋小丑＋時光＋轉移，合作時幫隊友把盤面殺到 7 點）。

用法（跟 juniu.py 一樣）：
    python -X utf8 daozhuan.py              # 開始跑，Ctrl+C 停止
    python -X utf8 daozhuan.py --dry        # 只辨識盤面（自己＋隊友）並印出，不操作
    python -X utf8 daozhuan.py --seconds 60
    python -X utf8 daozhuan.py --practice-sp
    python -X utf8 daozhuan.py --fake-partner   # 練習模式沒有隊友盤面：假裝隊友是 1 點巨扭，拿來測動作

玩法（細節見 倒轉殺流程.md）：
- 合併暗殺 → 對方骰子 +1。有特性：落點 = 合併目的格在對方盤面「畫面上同行同列」那格；無特性：隨機。
- 回音（冷卻完）可跟任何同點骰合併並讓技能多觸發一次：回音＋暗殺 = 2 發、暗殺＋暗殺 = 1 發。
- 時光＋時光（同點、有召回次數）→ 把「合併後的盤面」存檔，倒數後盤面還原：存檔後的爆發期內合掉的骰子都會回來，
  對方被 +1 的點數保留 → 白賺。所以平時養盤面、等到爆發一次能打很多發才存檔。
- 隊友全 7 點、6 紅 6 藍就停手：之後不再召喚，把自己的盤面清空並保持空盤（暗殺只合在隊友扭曲對到的格，其他骰子照合，剩下的分解）。
- 隊友有聖劍時（自動認）：有特性殺到全 7 點、每把聖劍都變金劍才停手；沒特性全 7 點、2 把以上金劍就停手。

結構：決策全是純函式／純類別（不呼叫 adb、不讀畫面）：target_need、cell_values、盤面價值函數（class_value／Valuer／Eval）、
burst_plan、RecallClock、ShotLedger、Brain；主迴圈 main() 只負責讀圖與執行動作。重用 bot.py 的盤面合併（merge_board_reads／is_stable）、
core 的點擊與截圖、vision 的辨識、recover 的斷線恢復與 blackbox 的事故存證。
"""
import os as _os
_os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")   # 多執行緒時 OpenBLAS 偶爾要不到記憶體而當掉
_os.environ.setdefault("RDBOT_DECK", "倒轉殺（有特性）")  # 未指定牌組時預設有特性版

import argparse
import copy
import glob
import json
import os
import subprocess
import sys
import time

import numpy as np

import bot as B
import blackbox
import core as c
import spread
from vision import Classifier, UNKNOWN_SIM, feature

HERE = c.app_dir()

KINDS = ("assassin", "echo", "joker", "timewinder", "metastasis")
ZHK = {"assassin": "暗殺", "echo": "回音", "joker": "小丑", "timewinder": "時光", "metastasis": "轉移"}
PARTNER_ROWS = [177, 237, 297]      # 合作畫面上方隊友盤面每一行的中心 y（x 跟自己的盤面一樣）
PIP_MAX = 7
SLOW_DRAG = (80, 0.15)              # 拖曳常常沒反應時，這場改用的 (DRAG_MS, MOVE_SEC)：2026-12-22 以前一直用的速度
JOKER_HELP_AT = 10                  # 隊友放對幾格以後，才幫忙把錯位的小丑打到 7 點（見 helpful_jokers）
SOURCE_HOLD = 300.0                 # 留給隊友小丑複製的 1 點骰子最多幾秒不打（見 held_sources）；0 = 不留
RED_GOAL = 6                        # 隊友全部 7 點以後，12 顆巨石剛好這麼多顆紅的就停手（使用者：滿 7＋6 藍 6 紅就停）；0 = 不管紅藍，全 7 就停
FIX_STUCK = 1.0                     # 只差紅藍、盤滿又沒暗殺可合時，等幾秒就先合別的翻新盤面（平常是 STUCK_SEC）：只缺一兩發，囤貨沒用了
GOLD_ENOUGH = 2                     # 沒有特性時，隊友全 7 點、金劍（天上聖劍）有這麼多把就停手；有特性要全部變金（使用者 2026-12-23）
GOLD_FEW = 3                        # 有特性、只剩這麼多把藍劍時，盤滿卡住只等 FIX_STUCK 秒就翻新盤面
FIRST_LOOK = 1.0                    # 剛開始看隊友盤面的這麼多秒先不打、不召喚：巨石換位的動畫會讓第一眼讀成 1 點（中途接手、斷線回來時，隊友可能早就全 7）
CLEAR_WAIT = 1.0                    # 停手清版：這麼久沒有不用回音的合成可做，才用小丑複製、回音、分解（剛合出來的骰子要先落下、讀穩）

# 預設參數；牌組檔的 "rewind": {...} 區塊可以覆蓋（沒列在這裡、也不在 LEGACY_KEYS 的鍵會報錯）
DEFAULTS = dict(
    TRAIT=True,               # 暗殺有「目標瞄準」特性（落點 = 合併目的格的對應格）
    PARTNER_DECK="巨扭",        # 隊友牌組：用它的 dice 篩模板、用它的 layout 判斷哪些骰子放對位置
    CD=100.0,                 # 召回次數冷卻
    CD_TICK=10.0,             # 場上時光每幾秒讓冷卻再縮短一次
    CD_PER_PIP=1.6,           # 每次縮短 = 1.6 × 場上時光點數總和（跟時光階級有關：12 階 1.6，第一台那顆 2.5）
    CD_PER_PIP_MAX=3.0,       # 判斷「現在合時光會不會剛好觸發存檔」用的保守值：不管哪個階級都不會誤存
    CHARGE_MAX=2,             # 最多疊幾次
    SHOT_FLY=1.7,             # 暗殺飛行時間（飛行中的發數要從目標需求扣掉）
    ECHO_CD=34.0,             # 回音冷卻（每升一級 −3 秒）
    UPGRADE=["timewinder", "echo"],# 允許升級的骰子種類（不在裡面的會從 UPGRADE_PLAN 略過）
    UPGRADE_PLAN=["timewinder"] * 4 + ["echo"] * 4,# 升級順序（每項 = 升一次）：前期先把時光升到 MAX（使用者 2026-12-24：倒轉殺通常不缺錢），再升回音
    UPGRADE_EARLY=8,          # 停手以前只升前幾項，後面的停手後才升；8 = 全部都在停手前升（模擬數字見 倒轉殺流程.md）
    UP_TIME_GIVEUP=40.0,      # 讀不到等級時：同一項升級這麼久都升不動、別種卻升得動 → 當作已滿、跳下一項
    DRAG_MS=48,               # 拖曳毫秒（2026-12-22 實測：48 ms＋放開後 0.04 秒，每手 0.113 秒、連續 6 手全成；放開只等 0.025 秒會漏手）
    MOVE_SEC=0.115,           # 估計每一手合併要幾秒（拖曳 48 ms ＋ 放開等待；存檔後整批連發、不重讀圖）
    SAVE_GAP=0.08,            # 合時光後等幾秒才開始連發（讓存檔先成立）
    BURST_MARGIN=0.05,        # 預期召回前這麼久就不再開新的合併（2026-12-22 實測：真正的召回比公式再晚 0.12–0.21 秒）
    STABLE_N=2,               # 合併前兩格要連續幾張讀到同一顆
    STABLE_SEC=0.25,          # 且持續幾秒
    ANIM_TIMEOUT=2.5,         # 存檔後超過「預期召回 + 這麼久」都沒金色動畫 → 判定其實沒有次數
    SILENCE_SEC=0.3,          # 金色動畫／鎖鏈消失後再等幾秒（鎖鏈本身就是沉默期，整段都有金色）
    PARTNER_EVERY=0.3,        # 讀隊友盤面的最短間隔（秒）
    TRAIT_MIN_SAMPLES=8,      # 驗證特性：至少幾發有效樣本才下判斷
    TRAIT_MIN_RATE=0.3,       # 命中率低於這個就判定沒有特性
    REFILL_WINDOW=40.0,       # 用最近幾秒（有空格的時間）量「補一顆骰子要幾秒」
    REFILL_DEFAULT=4.0,       # 還沒量到之前先假設的補骰秒數
    ENABLE_DECOMPOSE=True,    # 盤滿又完全沒事可做時，分解價值最低的骰子（爆發中絕不分解）
    DECOMPOSE_COOLDOWN=60.0,  # 分解冷卻
    JOKER_COPY_WAIT=0.0,      # 小丑複製後要等幾秒才能合（2026-12-22 實測：約 0.1 秒後就能合，下一手本來就晚這麼久）
    LAYOUT_AFTER=150.0,       # 開局這麼久之後才檢查「版面對不上」
    LAYOUT_BAD_SEC=20.0,      # 放對的不到一半連續這麼久 → 不用版面
    # ---- 盤面價值函數（以下到最後的數字是 2026-12-22 用 tests/sim_rewind.py 的 CoopSim 自動調出來的，改了要重跑模擬比較）----
    W_S=0.36,                 # 場上每 1 點時光的價值（時光點數總和）
    W_V0=1.9,                 # 時光價值 = W_S × 時光點數 × (W_V0 + 囤貨發數)/(W_V0 + 6)：囤貨少時多存也打不出東西
    S_CAP=15.0,               # 時光點數總和超過這個就不再加值（時光對供不上那麼快的次數）
    W_BLK=0.87,               # 時光壓在「隊友還缺點」的格：那格永遠打不到，扣分（缺的格越少扣越重）
    W_BLK_M=0.17,             # 轉移壓在缺點格（很快會合掉，扣得少）
    T_NEED=26.0,              # 未來總需求（還沒就位的格算 5）低於這個，時光價值按比例降：剩沒幾發，多幾次召回也沒用
    BLK_N=4.4,                # 壓格扣分 × BLK_N ÷ 缺點格數（上限 BLK_MAX）
    BLK_MAX=1.9,
    NEED_K=5.6,               # 快收尾時：立刻打的價值至少 NEED_K ÷ 剩餘總需求
    W_T1=2.0,                 # 湊出第 1 對同點時光（可存檔）的價值
    W_T2=0.67,                # 第 2 對
    W_ET=1.1,                 # 沒有時光對、但有「回音＋同點時光」可存檔的價值
    KAPPA=0.72,               # 小丑複製回音（要冷卻）的折扣
    KAPPA_T=0.74,             # 小丑當一顆時光湊對的折扣
    MU=0.2,                   # 一次轉移觸發（換 SP）的價值
    S1=0.38,                  # 沒配到的單顆 1 點骰子的價值
    SDEC=0.47,                # 點數每高 1 點，單顆價值乘這個
    W_NOW_NEAR=0.25,          # 立刻打出 1 發有效的價值（有召回次數時：反正等不到更好）
    W_NOW_FAR=0.69,           # 沒次數、離下一次很久時
    W_NOW_SPAN=45.0,          # 離下一次這麼多秒以上就用 W_NOW_FAR
    THETA_FULL=0.015,         # 盤滿時，養盤一手 gain 超過這個才做
    THETA_OPEN=0.41,          # 盤沒滿時的門檻
    THETA_DEC=0.17,           # 分解的門檻
    ALPHA_T=18.0,             # 補骰折扣：預計補得到的時間 / 這個
    MULTI_MOVES=3,            # 一輪最多幾手互不重疊的養盤合併
    # ---- 存檔 ----
    SAVE_FULL=2.8,            # 次數滿 2：爆發價值 W ≥ 這個就存
    SAVE_FULL_DECAY=0.024,    # 次數滿後每多等 1 秒，門檻降這麼多
    SAVE_FULL_MIN=1.0,        # 門檻最低
    SAVE_LATE=1.0,            # 次數 1 而且快好第 2 次時的門檻
    SAVE_EARLY=5.0,           # 次數 1、離第 2 次還很久時的門檻
    SAVE_EARLY_FRAC=0.85,     # 或 W ≥ 這個比例 × 回音全可用時的 W
    LATE_SEC=21.0,            # 離下一次次數 +1 不到這麼久 = 快好
    OMEGA=0.62,               # 存檔候選的「永久損失」（拿掉那兩顆本身的價值）權重
    V_REF0=3.8,               # 最近存檔 W 的平均（初值）
    WAIT_COST=0.0072,         # 每等 1 秒的成本
    WAIT_FILL=0.46,           # 等待期間補骰的價值係數
    STUCK_SEC=11.0,           # 盤滿沒事做多久就解死結
    STUCK_LONG=13.0,          # 次數 0、等召回時，多久才解死結
    # ---- 存錢一波打（使用者 2026-12-24：一直沒 SP 叫骰子就清空版面，存一波錢再叫骰子殺）----
    WAVE=True,                # 總開關；False = 完全照以前的打法
    WAVE_REFILL=10.0,         # 「沒 SP」= 有空格、召喚鈕不亮，而且補一顆要超過這麼多秒
    POOR_SEC=20.0,            # 「沒 SP」累計這麼久才開始清盤存錢（補骰變快就歸零）
    WAVE_AFTER=0.0,           # 開局這麼久以後才會觸發
    WAVE_DICE=12,             # 存到買得起這麼多顆（空格比這少就以空格數為準）就開打
    SAVE_MAX=25.0,            # 最多存這麼多秒，到了不管多少都開打（模擬：存越久越慢，90 秒比 25 秒慢）
    WAVE_QUIET=3.0,           # 空格還不到 WAVE_DICE 時，清盤沒事可做這麼久，錢夠就開打
    WAVE_REST=45.0,           # 一波打完至少隔這麼久才會再觸發（新召喚的回音要冷卻 34 秒）
    WAVE_CLEAR="keep",        # 存錢時盤面怎麼清："keep" 只停召喚，盤面照價值判斷合（用盤滿的門檻）；"all" 能合的全合、合不掉的分解（模擬卡住情境慢 1 成到 1 倍）
    SP_KEEP=15.0,             # SP 一時讀不到時，沿用上次讀到的值（扣掉召喚花費）最多幾秒
    WAVE_SWORD_ONLY=True,     # 存錢一波打只用在聖劍牌組的隊友（使用者 2026-12-24：存錢主要是為了殺金劍）
    # ---- 聖劍隊友的備用 SP（使用者 2026-12-24：後期容易被 boss 影響缺骰子，手上要留錢補）----
    SWORD_RESERVE=0,          # 留幾顆骰子的 SP 不花；0 = 不留（模擬沒有比較快，見下一行）。只在隊友是聖劍牌組、而且讀得到 SP 時有效
    SWORD_MIN_DICE=12,        # 盤面少於這麼多顆就動用備用 SP 補到這麼多。2026-12-24 模擬：留 3、4 顆＋下限 12 跟不留比沒有穩定變快（晚開局無特性還慢 50–90 秒），要試改 SWORD_RESERVE=3
)
UP_PRICES = (100, 200, 400, 700)      # 局內升級費用（升第 1–4 次），只用來判斷升級會不會吃掉備用 SP

# 舊版 Cfg 的鍵：牌組檔還可能有，讀到就忽略（舊版 exe 讀到不認得的鍵會停掉，所以牌組檔不能加新鍵）
LEGACY_KEYS = frozenset("""SEC_PER_PIP SEC_PER_PIP_INIT SAVE_MIN_SHOTS SAVE_PATIENCE KEEP_ASSASSIN KEEP_TIME KEEP_ECHO ENABLE_SAVE
UP_TIME_LEVELS BAN_SEC UPGRADE_EVERY BURST_CUTOFF REFILL_CHEAP SAVE_GAIN HOARD_MAX CLOG_TIME STUCK_CHEAP""".split())


class Cfg:
    """本玩法參數。Cfg() = 預設；Cfg(TRAIT=False) 覆蓋；Cfg.from_deck(deck) 讀牌組檔的 "rewind" 區塊（舊鍵忽略、未知鍵報錯）。"""

    def __init__(self, **kw):
        for k, v in DEFAULTS.items():
            setattr(self, k, copy.deepcopy(v))
        for k, v in kw.items():
            if k in LEGACY_KEYS:
                continue
            if k not in DEFAULTS:
                raise SystemExit(f"牌組設定檔 rewind 區塊有不認得的設定：{k}")
            d = DEFAULTS[k]
            ok = (isinstance(v, bool) if isinstance(d, bool)
                  else isinstance(v, (int, float)) and not isinstance(v, bool) if isinstance(d, (int, float))
                  else isinstance(v, type(d)))
            if not ok:
                raise SystemExit(f"牌組設定檔 rewind 區塊的 {k} 型別不對（要 {type(d).__name__}，拿到 {type(v).__name__}）")
            setattr(self, k, copy.deepcopy(v))

    @classmethod
    def from_deck(cls, deck):
        return cls(**(deck.get("rewind") or {}))


def load_deck(name_or_path=None):
    """讀牌組 json（預設環境變數 RDBOT_DECK）。"""
    name_or_path = name_or_path or os.environ.get("RDBOT_DECK") or "倒轉殺（有特性）"
    path = name_or_path if name_or_path.endswith(".json") else os.path.join(c.res_dir("decks"), name_or_path + ".json")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


cell_zh = B.cell_zh


def stamp():
    return time.strftime("%H:%M:%S")


# ============================================================ 畫面判讀 ============================================================
_yy, _xx = np.mgrid[0:52, 0:52]
_COOL_MASK = np.ones((52, 52), bool)
for _sx, _sy in ((14, 14), (37, 14), (14, 25.5), (37, 25.5), (14, 37), (37, 37), (25.5, 25.5)):
    _COOL_MASK &= np.hypot(_xx - _sx, _yy - _sy) > 7      # 避開 7 個點位（圓點本身又黑又暗）
_COOL_MASK[:10] = False
_COOL_MASK[42:] = False
_COOL_MASK[:, :10] = False
_COOL_MASK[:, 42:] = False
_COOL_N = int(_COOL_MASK.sum())
COOL_THR = 0.02       # 冷卻灰色扇形面積比例門檻
ANIM_THR = 0.05       # 金色召回動畫門檻（「+1.6」小字 ≤ 0.031；動畫最小 0.061）


def echo_cool_ratio(crop):
    """回音骰面的「半透明灰色冷卻扇形」面積比例：灰（max 通道 60–150、RGB 差 < 30）、避開 7 個點位。
    規格原本的「max 通道 < 150 的比例 > 0.05」會把圓點、深色外框全算進去，準備好的回音幾乎全判成冷卻中。"""
    x = crop.astype(np.int16)
    mx = x.max(axis=2)
    mn = x.min(axis=2)
    m = (mx >= 60) & (mx <= 150) & (mx - mn < 30) & _COOL_MASK
    return float(m.sum()) / _COOL_N


def echo_cooling(crop):
    return echo_cool_ratio(crop) > COOL_THR


def recall_anim_score(img, rows=None):
    """自己盤面區域內金色（R>200、G>180、B<120）像素比例。召回動畫的時鐘特效滿版金色。"""
    rows = rows or c.ROWS_Y
    reg = np.asarray(img)[rows[0] - 26:rows[-1] + 26, c.COLS_X[0] - 26:c.COLS_X[-1] + 26, :3].astype(np.int16)
    m = (reg[:, :, 0] > 200) & (reg[:, :, 1] > 180) & (reg[:, :, 2] < 120)
    return float(m.mean())


def recall_anim(img, rows=None, thr=ANIM_THR):
    return recall_anim_score(img, rows) > thr


_CHARGE_T = []


def read_charges(img, slot):
    """讀時光升級鈕左上紅圈：回傳 (可用召回次數 0–2, 下一次的冷卻進度 0–1)；認不出回 (None, None)。
    2026-12-22 練習實測：開局就有 2 次；合時光後 2→1→0；紅色扇形＝冷卻進度（順時針長滿就 +1 次），2 次時全紅。"""
    if not _CHARGE_T:
        p = os.path.join(B.BOSS_DIR, "charge_digits.npy")
        _CHARGE_T.append(np.load(p) if os.path.exists(p) else None)
    t = _CHARGE_T[0]
    if t is None:
        return None, None
    a, best = np.asarray(img), None
    for dy in (0, -1, 1):            # 升級過的按鈕會一直停在往右 1 像素的位置（2026-12-22：沒對準時「0」讀不到，次數 0 還去存檔）
        for dx in (0, 1, -1):
            cx, cy = c.UPGRADE_X[slot] - 29 + dx, 857 + dy
            u = a[cy - 10:cy + 10, cx - 7:cx + 9, :3].astype(np.int16)
            m = ((u[:, :, 0] > 200) & (u[:, :, 1] > 170) & (u[:, :, 2] < 90)).astype(np.float32)
            d = np.abs(t - m).sum(axis=(1, 2))
            k = int(d.argmin())
            if best is None or d[k] < best[0]:
                best = (float(d[k]), k, cx, cy)
    d, k, cx, cy = best
    if d > 25:
        return None, None
    red = 0
    for j in range(36):              # 數字外圍一圈取樣：紅＝已冷卻的部分
        th = np.deg2rad(j * 10 + 5)
        px = a[int(round(cy - 9.5 * np.cos(th))), int(round(cx + 9.5 * np.sin(th))), :3].astype(int)
        red += px[0] > 150 and px[1] < 90 and px[2] < 90
    return k, red / 36.0


_LEVEL_T = []
LEVEL_MIN, LEVEL_LEAD = 0.6, 0.15   # 79 個樣本最低 0.66、領先第二名至少 0.23；被倒數字蓋住的最高 0.44


def _level_feat(img, x, dy=0, dx=0):
    a = np.asarray(img)[875 + dy:896 + dy, x + 3 + dx:x + 20 + dx, :3].astype(np.float32).min(axis=2)
    a = a - a.mean()
    return (a / (np.sqrt((a * a).sum()) + 1e-6)).ravel()


_LEVEL_LAST = {}                    # 第幾顆鈕 → (那塊畫面, 等級或 None)：鈕沒變就不用重比


def read_levels(img, dice, only=None):
    """讀底部升級鈕的等級：{骰子種類: 1–5}（5 = MAX），認不出的不放。only = 只讀這幾種。
    比「LV.N」最後一個字，先減平均再比 → SP 不夠、鈕變暗也讀得到。倒數秒數要靠時光等級算，自己數點了幾次會因為沒點成而數錯。"""
    if not _LEVEL_T:
        p = os.path.join(B.BOSS_DIR, "level_labels.npy")
        _LEVEL_T.append(np.load(p) if os.path.exists(p) else None)
    t, out = _LEVEL_T[0], {}
    if t is None:
        return out
    for k, name in enumerate(dice):
        if only is not None and name not in only:
            continue
        x = c.UPGRADE_X[k]
        px = np.asarray(img)[874:897, x + 2:x + 21, :3]
        last = _LEVEL_LAST.get(k)
        if last is not None and np.array_equal(px, last[0]):
            if last[1]:
                out[name] = last[1]
            continue
        lv = None
        s = np.max([t @ _level_feat(img, x, dy, dx) for dy in (-1, 0, 1) for dx in (-1, 0, 1)], axis=0)
        o = np.argsort(-s)
        if s[o[0]] >= LEVEL_MIN and s[o[0]] - s[o[1]] >= LEVEL_LEAD:
            lv = out[name] = int(o[0]) + 1
        _LEVEL_LAST[k] = (px.copy(), lv)
    return out


_ANG = np.deg2rad(np.arange(0, 360, 6))        # 從骰面中心往 60 個方向量圖案伸多遠
_RAY = np.arange(0, 10.01, 0.25)
_RAY_DY, _RAY_DX = -np.outer(np.cos(_ANG), _RAY), np.outer(np.sin(_ANG), _RAY)
_RAD = np.hypot(*(np.mgrid[0:28, 0:28] - 13.5))
STAR_FLAT, STAR_R = 0.03, 6.5       # 沒有尖角、又沒伸太遠 = 圓點；150 張真 7 點沒有一張這樣（被泡泡蓋住的平均半徑都 ≥ 7.3）


def center_shape(crop):
    """骰面中央的暗色圖案：(五角星成分, 平均半徑)；對比太低回 None。星星約 0.14–0.23，圓點約 0。
    用最暗的色頻、不看顏色：時光、回音的點又暗又不鮮豔，小丑用的彩度量法（vision.joker_star）量不到。"""
    x = np.asarray(crop)[12:40, 12:40, :3].astype(np.float32).min(axis=2)
    lo, hi = float(np.median(x[11:16, 11:16])), float(np.percentile(x[(_RAD > 7.5) & (_RAD < 12.5)], 75))
    if hi - lo < 35:
        return None
    v = np.clip((x - lo) / (hi - lo), 0, 1)
    yy, xx = np.nonzero((v < 0.5) & (_RAD < 5.0))
    if len(yy) < 15:
        return None
    y, x_ = float(yy.mean()) + _RAY_DY, float(xx.mean()) + _RAY_DX
    y0, x0 = np.clip(np.floor(y).astype(int), 0, 26), np.clip(np.floor(x_).astype(int), 0, 26)
    fy, fx = y - y0, x_ - x0
    w = (v[y0, x0] * (1 - fy) * (1 - fx) + v[y0 + 1, x0] * fy * (1 - fx)
         + v[y0, x0 + 1] * (1 - fy) * fx + v[y0 + 1, x0 + 1] * fy * fx)
    out = w >= 0.5
    ext = np.where(out.any(axis=1), _RAY[out.argmax(axis=1)], _RAY[-1])
    if ext.sum() <= 0:                  # 正中央剛好是反光：量不出來
        return None
    return float((ext * np.cos(5 * _ANG)).sum() / ext.sum() * 2), float(ext.mean())


def fix_seven(crop, d):
    """讀成 7 點、中央卻是圓點 → 其實是 1 點。骰子攻擊時圓點會放大一下，那幾張常被讀成 7
    （2026-12-22 練習連續錄影：約 2–4% 的畫面），害「連續兩張讀到同一顆」中斷、能合的對子漏掉。"""
    if d[1] != PIP_MAX or d[0] not in KINDS:
        return d
    s = center_shape(crop)
    return (d[0], 1, d[2]) if s is not None and s[0] < STAR_FLAT and s[1] <= STAR_R else d


# ---- 隊友的聖劍：藍的、金的（天上聖劍）----
# 聖劍每次被召喚有 15% 變成金劍（遊戲內說明），暗殺打中 = 重新召喚：7 點的藍劍打中有機會變金，7 點的金劍打中 85% 變回藍的。
# vision 的模板金、藍混在一起，金劍的點數又常讀錯（金底上圓點不明顯），所以金劍另外比對。
_GOLD_T = []
_GOLD_MASK = np.zeros((52, 52), bool)
for _sx, _sy in ((14, 14), (37, 14), (14, 25.5), (37, 25.5), (14, 37), (37, 37), (25.5, 25.5)):
    _GOLD_MASK |= np.hypot(_xx - _sx, _yy - _sy) <= 8.5
GOLD_TONE = 200        # 暖色減冷色像素多於這個才可能是金劍（模板最少 680）
BLUE_TONE = -300       # 少於這個才算藍劍（藍劍模板最多 -685）；中間 = 被特效蓋住，看不出來
GOLD_FIT = 0.5         # 跟標準圖吻合的像素比例。月劍魂滿盤 5 分鐘錄影：這樣讀出來的 9,036 格金劍全部是 7 點，沒有一格讀錯


def sword_tone(crop):
    """骰面內框暖色像素減冷色像素。"""
    x = np.asarray(crop)[6:-6, 6:-6, :3].astype(np.int16)
    r, b = x[:, :, 0], x[:, :, 2]
    return int((r > b + 40).sum()) - int((b > r + 40).sum())


def gold_pip(crop):
    """這格是金劍的話回傳幾點，不是金劍回 None，被蓋住看不清楚回 0。
    跟 1–7 點的標準圖（templates_boss/gold_sword.npy）逐像素比，每個像素的誤差有上限：金劍攻擊時射出的橘球會蓋住骰面，蓋住的部分不會左右結果。"""
    if not _GOLD_T:
        p = os.path.join(B.BOSS_DIR, "gold_sword.npy")
        _GOLD_T.append(np.load(p)[:, _GOLD_MASK].astype(np.int16) if os.path.exists(p) else None)
    t = _GOLD_T[0]
    if t is None:
        return None
    d = np.abs(t - np.asarray(crop)[_GOLD_MASK][:, :3].astype(np.int16)).sum(axis=2)
    e = np.minimum(d, 150).mean(axis=1)
    k, k2 = np.argsort(e)[:2]
    if (d[k] < 90).mean() < GOLD_FIT:
        return None
    return int(k) + 1 if e[k2] - e[k] >= 1.0 else 0


def color_swords(raw, img, rows):
    """聖劍牌組的辨識器讀完以後，補上聖劍的顏色："gold"／"blue"；看不出是哪一色的當認不出來（沿用幾秒內的讀數）。"""
    a = np.asarray(img)
    for i, d in raw.items():
        if d[0] in ("empty", "blocked"):
            continue
        x, y = c.COLS_X[i % 5], rows[i // 5]
        crop = a[y - 26:y + 26, x - 26:x + 26]
        tone = sword_tone(crop)
        n = gold_pip(crop) if tone > GOLD_TONE else None
        if n:
            raw[i] = ("holysword", n, "gold")
        elif n == 0 or (d[0] == "holysword" and tone > BLUE_TONE):
            raw[i] = ("unknown", 0, None)
        elif d[0] == "holysword":
            raw[i] = ("holysword", d[1], "blue")
    return raw


def read_rows(clf, img, rows):
    """用 Classifier 讀指定 3 行 y 的盤面（暫時把 c.ROWS_Y 換掉，讀完還原）。"""
    old = list(c.ROWS_Y)
    c.ROWS_Y[:] = rows
    try:
        return clf.read_board(img)
    finally:
        c.ROWS_Y[:] = old


def read_own(clf, img):
    """讀自己盤面：回傳 (raw 盤面, {回音格: 是否可用})。"""
    raw = clf.read_board(img)
    ready = {}
    for i, x, y in c.cells():
        if raw[i][1] == PIP_MAX:
            raw[i] = fix_seven(c.crop_cell(img, x, y), raw[i])
        if raw[i][0] == "echo":
            ready[i] = not echo_cooling(c.crop_cell(img, x, y))
    return raw, ready


class PartnerReader:
    """讀隊友盤面（上方 y=177/237/297）。認不出（unknown）的格沿用最近 6 秒內的讀數（B.UNKNOWN_HOLD）。
    clf 認巨扭的骰子；load_sword 是載入聖劍牌組辨識器的函式（用到才載入），None = 不管聖劍。
    平常只用現在這副讀。當成巨扭時有 3 格以上認不出來、當成聖劍牌組時每 2 秒一次，就逐格比哪一副的模板比較像：
    另一副多贏 3 格以上，連續 3 次、跨 1 秒都這樣就換過去（換成聖劍牌組還要真的看到聖劍）。
    實測：73 張巨扭隊友盤面，聖劍那副一格都沒贏過；153 張月劍滿盤，巨扭那副最多贏 1 格、聖劍那副通常贏 9 格以上。"""
    UNSURE, MORE, VOTES, VOTE_SEC, RECHECK, EDGE = 3, 3, 3, 1.0, 2.0, 0.05

    def __init__(self, clf, rows=None, load_sword=None):
        self.clf = clf
        self.rows = rows or PARTNER_ROWS
        self.load_sword, self.sword_clf = load_sword, None
        self.reset()

    def reset(self):
        """換了一場：從巨扭重新認。"""
        self.sword = False                 # 隊友現在當成聖劍牌組來讀
        self.votes, self.look_at = [], -1e9
        self.seen, self.stable = {}, {}
        self.board = None

    def _read_as(self, img, sword):
        if not sword:
            return read_rows(self.clf, img, self.rows)
        if self.sword_clf is None:
            self.sword_clf = self.load_sword()
        return color_swords(read_rows(self.sword_clf, img, self.rows), img, self.rows)

    def _lead(self, img):
        """逐格比兩副的模板 → 聖劍牌組比巨扭多贏幾格（兩副都不像的格不算）。"""
        a, n = np.asarray(img), 0
        for y in self.rows:
            for x in c.COLS_X:
                f = feature(a[y - 26:y + 26, x - 26:x + 26])
                p, q = float((self.clf.X @ f).max()), float((self.sword_clf.X @ f).max())
                if max(p, q) >= UNKNOWN_SIM and abs(p - q) > self.EDGE:
                    n += 1 if q > p else -1
        return n

    def _which(self, img, raw, now, quick):
        """該不該換成另一副來讀；換了就回傳另一副讀到的盤面。"""
        if self.load_sword is None:
            return raw
        if not self.votes and (now - self.look_at < self.RECHECK if self.sword else sum(d[0] == "unknown" for d in raw.values()) < self.UNSURE):
            return raw
        self.look_at = now
        other = self._read_as(img, not self.sword)
        lead = self._lead(img)
        if (-lead if self.sword else lead) < self.MORE or not (self.sword or any(d[0] == "holysword" for d in other.values())):
            self.votes = []
            return raw
        self.votes.append(now)
        if not quick and (len(self.votes) < self.VOTES or now - self.votes[0] < self.VOTE_SEC):
            return raw
        sword = not self.sword
        self.reset()
        self.sword, self.look_at = sword, now
        return other

    def read(self, img, now, quick=False):
        """quick：一張就決定要不要換（--dry 只讀一次）。"""
        raw = self._which(img, self._read_as(img, self.sword), now, quick)
        board, fresh = B.merge_board_reads(raw, self.seen, self.stable, now, base=self.board)
        self.board = board
        return board, fresh


def read_partner(img, clf, memo, now, rows=None):
    """函式版：memo 是 {"seen": {}, "stable": {}, "board": None}，回傳 (盤面, 這張圖讀到的格)。"""
    raw = read_rows(clf, img, rows or PARTNER_ROWS)
    board, fresh = B.merge_board_reads(raw, memo.setdefault("seen", {}), memo.setdefault("stable", {}), now,
                                       base=memo.get("board"))
    memo["board"] = board
    return board, fresh


def partner_layout(deck_name):
    """隊友牌組的目標版面 → 我們畫面上方那 15 格各要什麼基本骰子（巨石不分紅藍）；沒 layout 回傳 None。
    隊友盤面在我們畫面上是上下顛倒的（對方的第 1 行顯示在第 3 行）：2026-12-22 合作 11 張截圖全部如此。
    以前沒翻，巨扭的第1行第4列、第3行第4列兩格一直被當成放錯位置，一發都不打。
    自己讀 deck json，不動 bot 的全域 WANT。"""
    try:
        d = load_deck(deck_name)
    except (OSError, ValueError):
        return None
    grid, codes = d.get("layout"), d.get("codes")
    if not grid or not codes:
        return None
    out = []
    for row in reversed(grid):
        for ch in row.split():
            out.append(str(codes.get(ch, "")).split("_")[0])
    return out if len(out) == 15 else None


def partner_dice(deck_name):
    try:
        return load_deck(deck_name).get("dice")
    except (OSError, ValueError):
        return None


def sword_decks():
    """decks/ 裡每副有聖劍的牌組（使用者自己加的也算）→ (骰子種類, [(牌組名稱, 我們畫面上看到的版面)], 中文名)。"""
    dice, lays, zh = [], [], {}
    for p in sorted(glob.glob(os.path.join(c.res_dir("decks"), "*.json"))):
        try:
            d = load_deck(p)
        except (OSError, ValueError):
            continue
        if "holysword" not in (d.get("dice") or ()):
            continue
        dice += [k for k in d["dice"] if k not in dice]
        zh.update(d.get("zh") or {})
        lay = partner_layout(p)
        if lay is not None:
            lays.append((d.get("name") or os.path.basename(p), lay))
    return dice, lays, zh


# ============================================================ 決策（純函式）============================================================
CORE = ("warp", "boulder")          # 不看版面時，隊友的哪些骰子要打（巨扭）
SWORD_CORE = ("holysword", "moon", "warp", "scope", "snowball", "soul")    # 同上，隊友是聖劍牌組
SAFE7 = ("warp", "moon", "snowball")        # 7 點時被暗殺打中什麼都不變的骰子；搜魂會把吸到的靈魂丟給旁邊，巨石、聖劍會重抽顏色
UNSURE_LAY = ["?"] * 15             # 還看不出隊友排哪一副版面：當成每格都還沒放對
PICK_MIN, PICK_LEAD = 5, 2          # 放對這麼多格、又比別副多這麼多格，才採用那副聖劍版面
SETTLE = 180.0                      # 聖劍牌組的隊友 15 格滿、這麼久沒換過骰子 = 自己的排法：每格都算放對（還在排的，60 秒就能分解一顆）


def pick_layout(partner, layouts, cur=None):
    """隊友盤面最像哪一副版面 [(名稱, 版面)] → (名稱, 版面)；沒把握就回 cur。"""
    n = [sum(d[1] > 0 and d[0] == lay[i] for i, d in partner.items()) for _, lay in layouts]
    if not n:
        return cur
    k = n.index(max(n))
    return layouts[k] if n[k] >= PICK_MIN and n[k] - max(n[:k] + n[k + 1:], default=0) >= PICK_LEAD else cur


def is_die(d):
    return d is not None and d[0] in KINDS


def helpful_jokers(partner, layout):
    """隊友放錯位置、但值得幫忙打到 7 點的小丑格。
    隊友排到最後幾格時，排好的骰子都已經 7 點，小丑要一樣 7 點才複製得到；自己慢慢合幾乎到不了。
    2026-12-22 合作實測：最後一格卡了 27 分鐘，唯一成功的那次就是小丑被打到 7、複製了 7 點巨石。
    條件：已放對 ≥ JOKER_HELP_AT 格、那格要的骰子場上有 7 點的、而且小丑現在的點數還沒得複製。"""
    dice = {i: d for i, d in (partner or {}).items() if d[0] not in ("empty", "unknown", "blocked") and d[1] > 0}
    if layout is None or sum(d[0] == layout[i] for i, d in dice.items()) < JOKER_HELP_AT:
        return set()
    out = set()
    for j, d in dice.items():
        pips = {e[1] for e in dice.values() if e[0] == layout[j]}
        if d[0] == "joker" and layout[j] != "joker" and PIP_MAX in pips and d[1] not in pips:
            out.add(j)
    return out


def held_sources(partner, layout):
    """隊友還沒排完時先別打的格：最後一顆 1 點巨石；還缺扭曲的話，最後一顆 1 點扭曲也是。
    隊友新抽的骰子都是 1 點，小丑要同點才複製得到；全部打高的話，1 點小丑只能等 60 秒一次的分解重抽。
    2026-12-23 模擬巨扭（旋律）從空盤排完：照打 342 秒，留著 292 秒。"""
    if not partner or layout is None:
        return set()
    out = set()
    for k in ("boulder", "warp"):
        lack = any(layout[i] == k and d[0] not in (k, "unknown", "blocked") for i, d in partner.items())
        ones = [i for i, d in partner.items() if d[0] == k == layout[i] and d[1] == 1]
        if lack and len(ones) == 1:
            out.add(ones[0])
    return out


def target_need(partner, pending=None, layout=None, jokers=(), hold=()):
    """隊友每格還差幾點到 7（扣掉飛行中的 pending）；空格／認不出／放錯位置 = 0。
    layout（15 格基本骰子名）有給時只算放對位置的骰子（巨石不分紅藍）；jokers = 例外要打的錯位小丑（helpful_jokers）；
    hold = 先留著不打的格（held_sources）。"""
    pending = pending or [0] * 15
    out = []
    for i in range(15):
        d = (partner or {}).get(i)
        if d is None or d[0] in ("empty", "unknown", "blocked") or d[1] <= 0:
            out.append(0)
            continue
        if i in hold or (layout is not None and layout[i] != d[0] and i not in jokers):
            out.append(0)
            continue
        out.append(max(0, PIP_MAX - d[1] - pending[i]))
    return out


def target_prio(partner, layout=None):
    """打哪格的優先度：扭曲 > 巨石、聖劍 > 其他；同類先把點數高的補到 7（早點完成）。"""
    out = []
    for i in range(15):
        d = (partner or {}).get(i)
        w = 0.0
        if d is not None and d[0] not in ("empty", "unknown", "blocked"):
            w = (2.0 if d[0] in ("warp", "holysword") else 1.0) + d[1] / 10.0
        out.append(w)
    return out

def _match(nodes, edges):
    """nodes: 節點清單；edges: {(i,j): (權重, src, dst, shots)}（i<j 為 nodes 的索引）。
    回傳最大權重不重疊配對。節點 ≤12 用位元遮罩 DP（精確），更多就依權重貪婪。"""
    n = len(nodes)
    if not edges:
        return []
    if n > 12:
        used, out = set(), []
        for (i, j), e in sorted(edges.items(), key=lambda kv: -kv[1][0]):
            if i not in used and j not in used:
                used |= {i, j}
                out.append(e)
        return out
    adj = {}
    for (i, j), e in edges.items():
        adj.setdefault(i, []).append((j, e))
    memo = {}

    def best(mask):
        if mask == 0:
            return 0, ()
        if mask in memo:
            return memo[mask]
        i = (mask & -mask).bit_length() - 1
        rest = mask & ~(1 << i)
        v, m = best(rest)                              # i 不配對
        for j, e in adj.get(i, ()):
            if rest >> j & 1:
                v2, m2 = best(rest & ~(1 << j))
                if v2 + e[0] > v:
                    v, m = v2 + e[0], m2 + (e,)
        memo[mask] = (v, m)
        return v, m

    return list(best((1 << n) - 1)[1])



def partner_need(partner, pending=None, layout=None, jokers=(), hold=(), core=CORE):
    """每格還差幾點到 7（扣掉飛行中）。有版面 = target_need；沒版面（退路）只算 core（扭曲／巨石）。"""
    if layout is not None:
        return target_need(partner, pending, layout, jokers, hold)
    pending = pending or [0] * 15
    out = []
    for i in range(15):
        d = (partner or {}).get(i)
        out.append(max(0, PIP_MAX - d[1] - pending[i]) if d is not None and d[0] in core and d[1] > 0 else 0)
    return out


def cell_values(partner, need, layout=None, jokers=(), trait=True, hold=(), core=CORE):
    """每格 g∈{0,1,2} =「之後打這格最多還有幾發有效」。回傳 (g 清單, 待命?)。
    有版面：放對種類 → min(2, need)（7 點 0）；幫忙的小丑格同理；其餘（空格、認不出、放錯、還沒就位、hold 先留著的）→ 2（之後要打，值得留著）。
    沒版面：扭曲／巨石照 need，其餘 1。沒有隊友盤面 → 全 2。無特性：還有 need 或還有沒就位的格 → 全 2，否則全 0。
    隊友 15 格都就位而且全 7 → 全 0 且待命（養盤不合成、不存檔；停手以後清空自己的盤面由 Brain._clear 做）。"""
    if partner is None:
        return [2] * 15, False
    placed = []
    for i in range(15):
        d = partner.get(i)
        ok = (d is not None and d[1] > 0 and d[0] not in ("empty", "unknown", "blocked")
              and ((layout[i] == d[0]) if layout is not None else d[0] in core))
        placed.append(ok)
    if all(placed[i] and partner[i][1] >= PIP_MAX for i in range(15)):
        return [0] * 15, True
    if not trait:
        return ([2] * 15 if (sum(need) > 0 or not all(placed)) else [0] * 15), False
    g = []
    for i in range(15):
        if i in hold:
            g.append(2)
        elif placed[i]:
            g.append(0 if partner[i][1] >= PIP_MAX else min(2, need[i]))
        elif i in jokers:
            g.append(min(2, need[i]))
        else:
            g.append(2 if layout is not None else 1)
    return g, False


def color_need(tone, off, reach=()):
    """隊友全部 7 點以後修紅藍：回傳 (每格要不要打, 現在不能打的巨石格)。
    暗殺打中 7 點巨石，點數不變、紅藍重抽（約一半會變色）：紅的多了 off 顆就挑紅的打，少了就挑藍的。
    一次最多挑「差幾顆」那麼多格，全部變色也剛好；等落地、重新數過再打下一批。
    tone：{巨石格: (紅不紅, 從什麼時候開始)}；reach：現在有暗殺可以打到的格，優先挑；
    再來挑最久沒變色的：巨石一直在互換位置，剛換過的那格，飛到的時候常常又換成另一色。"""
    wrong = sorted((i for i, (red, _) in tone.items() if red == (off > 0)), key=lambda i: (i not in reach, tone[i][1], i))
    pick = set(wrong[:abs(off)]) if off else set()
    return [1 if i in pick else 0 for i in range(15)], set(tone) - pick


# ---------------------------------------------------------------- 盤面價值函數 ----------------------------------------------------------------
# 一顆骰子 = (種類, 點數, g)。同點數的暗殺／回音／小丑／轉移互相湊對，價值只跟「各 g 有幾顆」有關 → 用數量遞迴＋記憶，跟格子無關。
# 盤面 = 7 個點數、每個點數一個 11 格的數量組：暗殺 g0–g2、回音 g0–g2、小丑 g0–g2、轉移、時光。
_ZERO = (0,) * 11
_IDX = {"assassin": 0, "echo": 3, "joker": 6, "metastasis": 9, "timewinder": 10}


def _single(cfg, p, t, g):
    """沒配到的單顆：點數越高越難等到下一個同點，所以越低價。"""
    base = cfg.S1 * cfg.SDEC ** (p - 1)
    if t == 3:
        return base * 0.24
    return base * (1.0, 1.1, 1.2)[t] * (0.6 + 0.2 * g)


def _pair(cfg, ti, x, tj, y, ha, he, hm):
    """一對的價值。ti、tj：0 暗殺 1 回音 2 小丑 3 轉移；x、y 是兩格的 g；ha／he／hm：這個點數有沒有暗殺／回音／轉移可複製。"""
    if ti > tj:
        ti, x, tj, y = tj, y, ti, x
    m = max(x, y)
    if ti == 0:
        if tj == 0:
            return min(1, m)
        if tj == 1:
            return m
        if tj == 2:
            return cfg.KAPPA * m if he else min(1, m)
        return 0.0
    if ti == 1:
        if tj == 2:
            return m if ha else 0.0
        if tj == 3:
            return 2 * cfg.MU
        return 0.0
    if ti == 2:
        if tj == 2:
            if ha and he:
                return cfg.KAPPA ** 2 * m
            return min(1, m) if ha else (cfg.MU if hm else 0.0)
        return cfg.MU
    return cfg.MU


def class_value(p, A, E, J, M, cfg):
    """同一個點數那一類（p）的價值：A、E、J = 暗殺／回音／小丑按 g 分的數量 (n0,n1,n2)；M = 轉移數量。"""
    ha, he, hm = sum(A) > 0, sum(E) > 0, M > 0
    memo = {}

    def tg(i):
        return (3, 0) if i == 9 else (i // 3, i % 3)

    def best(st):
        i = next((k for k in range(10) if st[k]), -1)
        if i < 0:
            return 0.0
        v0 = memo.get(st)
        if v0 is not None:
            return v0
        t, g = tg(i)
        lst = list(st)
        lst[i] -= 1
        v1 = _single(cfg, p, t, g) + best(tuple(lst))
        if p < PIP_MAX:
            for j in range(i, 10):
                if lst[j]:
                    tj, gj = tg(j)
                    pv = _pair(cfg, t, g, tj, gj, ha, he, hm)
                    if pv > 0:
                        l2 = list(lst)
                        l2[j] -= 1
                        v1 = max(v1, pv + best(tuple(l2)))
        memo[st] = v1
        return v1

    return best(tuple(A) + tuple(E) + tuple(J) + (M,))


def _slot(kind, g):
    k = _IDX[kind]
    return k + g if k < 9 else k


def _bump(st, p, k, n):
    """盤面數量組 st 的 p 點、第 k 欄加 n（回傳新的）。"""
    t = st[p - 1]
    return st[:p - 1] + (t[:k] + (t[k] + n,) + t[k + 1:],) + st[p:]


class Valuer:
    """盤面價值 U（一輪一個）：Σ 各點數類的價值 ＋ 時光價值（時光點數 × 囤貨多寡、可存檔的對數，次數越急越值錢）− 壓住缺點格的扣分。
    pc：每個點數的數量組 → 算好的結果，跟次數、需求無關，整場共用。"""

    def __init__(self, cfg, urg, n_need=15, fut=90.0, pc=None):
        self.cfg = cfg
        self.tf = min(1.0, fut / cfg.T_NEED)             # 剩下的需求越少，召回次數越不值錢
        self.urg = urg * (0.3 + 0.7 * self.tf)
        self.blk = min(cfg.BLK_MAX, cfg.BLK_N / max(1, n_need))        # 缺點的格越少，壓住一格越傷
        self.pc = {} if pc is None else pc
        self.cache = {}
        self.addc = {}

    def f(self, n):
        c = self.cfg
        if n <= 0:
            return 0.0
        if n == 1:
            return c.W_T1
        if n == 2:
            return c.W_T1 + c.W_T2
        return c.W_T1 + c.W_T2 + 0.3 * c.W_T2 * (n - 2)

    def block(self, kind, g):
        """這種骰子壓在 g 的格要扣幾分（還沒乘 self.blk）。"""
        return (self.cfg.W_BLK if kind == "timewinder" else self.cfg.W_BLK_M if kind == "metastasis" else 0.0) * g / 2

    def state(self, dice):
        """[(種類, 點數, g)] → (盤面數量組, 壓格扣分)。"""
        st, blk = (_ZERO,) * 7, 0.0
        for kind, p, g in dice:
            st = _bump(st, p, _slot(kind, g), 1)
            blk += self.block(kind, g)
        return st, blk

    def _pip(self, p, t):
        v = self.pc.get((p, t))
        if v is None:
            cv = class_value(p, t[0:3], t[3:6], t[6:9], t[9], self.cfg)
            n, et, jd = 0, False, None
            if p < PIP_MAX and t[10]:
                n, et = t[10] // 2, sum(t[3:6]) > 0
                if t[10] % 2 and sum(t[6:9]):              # 小丑可代替一顆時光湊對：拿 g 最低的那顆
                    k = next(x for x in (6, 7, 8) if t[x])
                    j = [t[x] - (x == k) for x in (6, 7, 8)]
                    jd = class_value(p, t[0:3], t[3:6], j, t[9], self.cfg) - cv
            v = self.pc[(p, t)] = (cv, p * t[10], n, et, jd)
        return v

    def V(self, st):
        """盤面價值（不含壓格扣分）。"""
        v = self.cache.get(st)
        if v is not None:
            return v
        cfg, stock, sw, n, et, jd = self.cfg, 0.0, 0, 0, False, None
        for i in range(7):
            t = st[i]
            if t is _ZERO:
                continue
            c = self._pip(i + 1, t)
            stock += c[0]
            sw += c[1]
            n += c[2]
            et = et or c[3]
            if c[4] is not None and (jd is None or c[4] > jd):
                jd = c[4]
        v = stock + cfg.W_S * self.tf * min(sw, cfg.S_CAP) * (cfg.W_V0 + stock) / (cfg.W_V0 + 6.0) + self.urg * self.f(n)
        if n == 0 and et:
            v += self.urg * min(cfg.W_ET, cfg.W_T1)             # 回音＋同點時光也能存檔
        if jd is not None:                                       # 小丑代打一顆時光（最多一顆）
            v += max(0.0, cfg.KAPPA_T * self.urg * (self.f(n + 1) - self.f(n)) + jd)
        self.cache[st] = v
        return v

    def U(self, dice):
        st, blk = self.state(dice)
        return self.V(st) - self.blk * blk

    def add_avg(self, st, p, g):
        """盤面 st 加上一顆 p 點隨機骰（5 種平均）的價值增加量。"""
        v = self.addc.get((st, p, g))
        if v is None:
            v = sum(self.V(_bump(st, p, _slot(k, g), 1)) for k in KINDS) / len(KINDS) - self.V(st)
            v -= self.blk * sum(self.block(k, g) for k in KINDS) / len(KINDS)
            self.addc[(st, p, g)] = v
        return v


class Eval:
    """一輪的價值環境：盤面、g、need、召回狀態、補骰速度。gain 全部從這裡算。"""

    def __init__(self, cfg, board, g, need, h, charges, progress, t_next, bank, refill_sec, trait=True, tw_sum=0, fut=90.0, pc=None):
        self.cfg, self.board, self.g, self.need, self.h, self.trait = cfg, board, g, need, h, trait
        self.charges, self.progress, self.t_next = charges, progress, t_next
        self.bank, self.refill_sec = bank, refill_sec
        # 次數 0 才能把時光＋時光、回音＋時光當普通合成；離下一次太近就不行（場上時光每 10 秒會一口氣縮短冷卻，進度會跳）
        self.sv_safe = charges == 0 and (1.0 - progress) * cfg.CD > cfg.CD_PER_PIP_MAX * tw_sum + 3.0
        self.urg = 1.0 if charges >= 1 else 0.4 + 0.6 * max(0.0, min(1.0, progress))
        self.val = Valuer(cfg, self.urg, sum(1 for x in g if x > 0), fut, pc)
        self.n_empty = sum(1 for d in board.values() if d[0] == "empty")
        self.w_now = self._w_now()
        self._now(board)

    def _w_now(self):
        """立刻打出 1 發有效的價值：有次數 → NEAR；沒次數 → 離下一次越久越高；剩下沒幾點了 → 趕快收尾。"""
        cfg = self.cfg
        if self.charges >= 1:
            w = cfg.W_NOW_NEAR
        else:
            w = cfg.W_NOW_NEAR + (cfg.W_NOW_FAR - cfg.W_NOW_NEAR) * min(1.0, self.t_next / cfg.W_NOW_SPAN)
        return max(w, min(2.0, cfg.NEED_K / max(1, sum(self.need))))

    def rebase(self, board, need):
        """連續做幾手時，把「已經合掉的格」拿掉、需求扣掉，再重算現在的價值。"""
        self.board, self.need = board, need
        self.n_empty = sum(1 for d in board.values() if d[0] == "empty")
        self.w_now = self._w_now()
        self._now(board)

    def _now(self, board):
        self.st, self.blk = self.val.state([(d[0], d[1], self.g[i]) for i, d in board.items() if is_die(d)])
        self.u_now = self.val.V(self.st) - self.val.blk * self.blk

    def without(self, board, cells):
        """拿掉幾格之後的 (盤面數量組, 壓格扣分)。"""
        st, blk = self.st, self.blk
        for i in cells:
            d = board[i]
            st = _bump(st, d[1], _slot(d[0], self.g[i]), -1)
            blk -= self.val.block(d[0], self.g[i])
        return st, blk

    def alpha(self, extra=0):
        t_fill = max(0.0, self.n_empty + extra + 1 - self.bank) * self.refill_sec
        return max(0.1, min(1.0, 1.0 - t_fill / self.cfg.ALPHA_T))

    def eff(self, shots, dst):
        if shots <= 0:
            return 0.0
        return float(min(shots, self.need[dst])) if self.trait else shots * self.h

    def after(self, board, src, dst, extra=0):
        """合掉 src、dst 之後的盤面價值（含 dst 新骰與 src 補骰的期望）。回傳 (U 之後, 單獨拿掉兩顆的 U)。"""
        st, blk = self.without(board, (src, dst))
        p = board[src][1]
        return (self.val.V(st) - self.val.blk * blk + self.val.add_avg(st, p + 1, self.g[dst])
                + self.alpha(extra) * self.val.add_avg(st, 1, self.g[src]))

    def merge_gain(self, board, src, dst, shots, trig, extra=0, u_cur=None):
        u_cur = self.u_now if u_cur is None else u_cur
        return self.w_now * self.eff(shots, dst) + self.cfg.MU * trig + self.after(board, src, dst, extra) - u_cur

    def perm_loss(self, board, a, b):
        """存檔合掉 a、b 之後的「永久損失」：這兩顆本身的價值（扣掉補回來的期望）。"""
        return self.u_now - self.after(board, a, b)

    def copy_gain(self, board, j, t):
        kind, p, g = board[t][0], board[j][1], self.g[j]
        st, blk = self.without(board, (j,))
        return self.val.V(_bump(st, p, _slot(kind, g), 1)) - self.val.blk * (blk + self.val.block(kind, g)) - self.u_now

    def decompose_gain(self, board, i):
        st, blk = self.without(board, (i,))
        return self.val.V(st) - self.val.blk * blk + self.alpha() * self.val.add_avg(st, 1, self.g[i]) - self.u_now


def pair_info(ka, kb):
    """兩種骰子合併 → (發數, 轉移觸發數, 類別)。類別：ok 一般價值合成、sv 會觸發存檔（時光對、回音＋時光）、misc 其他（只在解死結用）。"""
    s = {ka, kb}
    if s == {"assassin"}:
        return 1, 0, "ok"
    if s == {"assassin", "echo"}:
        return 2, 0, "ok"
    if s == {"metastasis"}:
        return 0, 1, "ok"
    if s == {"metastasis", "echo"}:
        return 0, 2, "ok"
    if s == {"joker"}:
        return 0, 0, "ok"
    if s == {"timewinder"} or s == {"timewinder", "echo"}:
        return 0, 0, "sv"
    return 0, 0, "misc"


def merge_cands(board, usable, ready):
    """所有同點（<7）可合併的格對 (a, b, 發數, 轉移數, 類別)（a<b；回音要可用；不同種類只有回音能配任何骰子）。"""
    cells = {}
    for i in sorted(usable):
        d = board.get(i)
        if is_die(d) and d[1] < PIP_MAX and (d[0] != "echo" or i in ready):
            cells.setdefault(d[1], []).append(i)
    out = []
    for v in cells.values():
        for x in range(len(v)):
            for y in range(x + 1, len(v)):
                a, b = v[x], v[y]
                ka, kb = board[a][0], board[b][0]
                if ka != kb and "echo" not in (ka, kb):
                    continue
                s, t, k = pair_info(ka, kb)
                out.append((a, b, s, t, k))
    return out


def save_cands(board, usable, ready):
    """能存檔的格對 [(a, b, 點數)]：同點時光對，加上（可用回音，同點時光）。"""
    return [(a, b, board[a][1]) for a, b, _, _, k in merge_cands(board, usable, ready) if k == "sv"]


def burst_plan(board, ready, need, n_moves, cfg, usable=None, prio=None, trait=True, mu=None, h=1.0):
    """爆發規劃（召回會還原，爆發內合掉的骰子全部免費；可以超打，價值只算有效的）。
    回傳 (價值, [(src, dst, 發數, 標籤)])。小丑複製全部排最前面（複製來源的暗殺之後會被合掉）；其餘依「價值 ÷ 手數」由高到低、總手數 ≤ n_moves。
    配對：回音＋暗殺 2 發、暗殺＋暗殺 1 發、回音／暗殺＋小丑（先複製暗殺）多花 1 手、回音＋轉移 2 次觸發、轉移＋轉移／小丑＋轉移 1 次。"""
    mu = cfg.MU if mu is None else mu
    prio = prio or [0.0] * 15
    cls = {}
    for i, d in board.items():
        if not is_die(d) or d[1] >= PIP_MAX or d[0] == "timewinder" or (usable is not None and i not in usable):
            continue
        if d[0] == "echo" and i not in ready:
            continue
        cls.setdefault(d[1], []).append(i)
    ranked = []                                   # (價值/手數, 價值, 手數, 複製清單, src, dst, 發數, 標籤, 轉移數)
    for p, nodes in cls.items():
        As = [i for i in nodes if board[i][0] == "assassin"]
        Es = [i for i in nodes if board[i][0] == "echo"]
        edges = {}
        for x in range(len(nodes)):
            for y in range(x + 1, len(nodes)):
                a, b = nodes[x], nodes[y]
                ka, kb = sorted((board[a][0], board[b][0]))
                s = t = 0
                cp = None
                mv = 1
                if ka == kb == "assassin":
                    s = 1
                elif (ka, kb) == ("assassin", "echo"):
                    s = 2
                elif (ka, kb) == ("echo", "joker") and As:
                    s, mv, cp = 2, 2, (b if board[b][0] == "joker" else a, As[0])
                elif (ka, kb) == ("assassin", "joker"):
                    s, mv, cp = 1, 2, (b if board[b][0] == "joker" else a, a if board[a][0] == "assassin" else b)
                elif ka == kb == "metastasis":
                    t = 1
                elif (ka, kb) == ("echo", "metastasis"):
                    t = 2
                elif (ka, kb) == ("joker", "metastasis"):
                    t, mv, cp = 1, 2, (a if board[a][0] == "joker" else b, b if board[b][0] == "metastasis" else a)
                else:
                    continue
                if s:
                    e1 = min(s, need[a]) if trait else s * h
                    e2 = min(s, need[b]) if trait else s * h
                    val = max(e1, e2)
                else:
                    val = t * mu
                if val <= 0:
                    continue
                edges[(x, y)] = (val * 1000 + (max(need[a], need[b]) * 10 if trait else 0) + max(prio[a], prio[b]) - 5 * (mv - 1), a, b, s, t, mv, cp)
        for e in _match(nodes, edges):
            _, a, b, s, t, mv, cp = e
            ranked.append([0.0, 0.0, mv, cp, a, b, s, t])
    if not ranked:
        return 0.0, []
    rem = list(need)
    # 先估每條的價值（暫不扣超打），依 價值÷手數 排序，再依序扣需求算有效價值
    def nominal(r):
        a, b, s, t = r[4], r[5], r[6], r[7]
        if s:
            return max(min(s, rem[a]), min(s, rem[b])) if trait else s * h
        return t * mu
    ranked.sort(key=lambda r: (-nominal(r) / r[2], -max(prio[r[4]], prio[r[5]])))
    total, used, moves, copies = 0.0, 0, [], []
    for r in ranked:
        _, _, mv, cp, a, b, s, t = r
        if used + mv > n_moves:
            continue
        if s:
            if trait:
                dst, src = (a, b) if (rem[a], prio[a]) >= (rem[b], prio[b]) else (b, a)
                val = min(s, rem[dst])
                if val <= 0:
                    continue
                rem[dst] = max(0, rem[dst] - s)
            else:
                dst, src, val = b, a, s * h
        else:
            dst, src, val = b, a, t * mu
        used += mv
        total += val
        if cp is not None:
            copies.append((cp[0], cp[1], 0, "小丑複製暗殺" if s else "小丑複製轉移"))
        moves.append((src, dst, s, "暗殺" if s else "轉移合成（換 SP）"))
    return total, copies + moves


# ============================================================ 召回時鐘 ============================================================
class RecallClock:
    """估算召回次數、記錄存檔時間與預期召回時間，並追蹤狀態 build → burst → recall → silence → build。
    次數：開局 0；CD 秒冷卻（場上時光每 CD_TICK 秒再減 CD_PER_PIP × 時光點數總和）；最多 CHARGE_MAX 次。
    倒數秒數 = 時光點數 + 0.5 × 時光升級次數（2026-12-22 實測：1 點升 0／2／4 級 = 1.0／2.0／3.0 秒，不是相乘）。"""

    def __init__(self, cfg, now=0.0, log=None):
        self.cfg = cfg
        self.log = log or (lambda m: None)
        self.state = "build"
        self.charges = 0.0
        self.cd_left = cfg.CD
        self.progress = None          # 畫面讀到的下一次冷卻進度 0–1（讀不到 = None）
        self.last = now
        self.tick_acc = 0.0
        self.up = 0                   # 時光升級次數 0–4
        self.up_sure = False          # up 是 levels 或實測確認過的
        self.up_odd = 0               # 連續幾次實測跟記的不同
        self.saved_at = None
        self.expect_at = None
        self.save_pip = 0
        self.timeout_at = None
        self.save_charge_before = 0.0
        self.silence_until = 0.0
        self.ready_since = None
        self.measured = []
        self.n_saves = self.n_false = self.n_recalls = 0

    def countdown(self, pip):
        return pip + 0.5 * self.up

    def set_up(self, n):
        """畫面／levels 直接告訴升了幾級。"""
        self.up = max(0, min(4, int(n)))
        self.up_sure = True
        self.up_odd = 0

    def whole_charges(self):
        return int(self.charges + 1e-9)

    def prog(self):
        if self.progress is not None:
            return self.progress
        return max(0.0, min(1.0, 1.0 - self.cd_left / self.cfg.CD))

    def t_next(self, tw_sum):
        """到下一次次數 +1 還要幾秒（次數已滿 = 0）。"""
        if self.charges >= self.cfg.CHARGE_MAX:
            return 0.0
        return (1.0 - self.prog()) * self.cfg.CD / (1.0 + self.cfg.CD_PER_PIP * tw_sum / self.cfg.CD_TICK)

    def _accrue(self, now, tw_sum):
        dt = max(0.0, min(5.0, now - self.last))
        self.last = now
        if self.charges >= self.cfg.CHARGE_MAX:
            self.tick_acc = 0.0
            return
        self.cd_left -= dt
        self.tick_acc += dt
        while self.tick_acc >= self.cfg.CD_TICK:
            self.tick_acc -= self.cfg.CD_TICK
            self.cd_left -= self.cfg.CD_PER_PIP * tw_sum
        while self.cd_left <= 0 and self.charges < self.cfg.CHARGE_MAX:
            self.charges += 1
            self.cd_left += self.cfg.CD if self.charges < self.cfg.CHARGE_MAX else 0.0
        if self.charges >= self.cfg.CHARGE_MAX:
            self.cd_left = self.cfg.CD

    def update(self, now, tw_sum, anim):
        """每輪呼叫。anim = 畫面上有金色召回動畫。回傳狀態字串。"""
        self._accrue(now, tw_sum)
        if self.charges >= 1 and self.ready_since is None and self.state == "build":
            self.ready_since = now
        if anim:
            if self.state in ("build", "burst"):
                if self.state == "burst" and self.saved_at is not None and self.save_pip:
                    dur = now - self.saved_at
                    est = max(0, min(4, round((dur - self.save_pip - 0.5) / 0.5)))
                    self.measured.append(est)
                    if est == self.up:
                        self.up_sure, self.up_odd = True, 0
                    else:
                        self.up_odd += 1            # 連續 2 次實測都跟記的不同 → 採用實測值
                        if self.up_odd >= 2:
                            self.up, self.up_sure, self.up_odd = est, True, 0
                    self.log(f"召回動畫出現：存檔後 {dur:.1f} 秒（{self.save_pip} 點 → 推算升級 {est} 級，目前採用 {self.up} 級）")
                else:
                    self.log("盤面出現金色特效（不是自己的召回），先等它過去")
                self.state = "recall"
                self.n_recalls += 1
            elif self.state == "silence":
                self.state = "recall"
        else:
            if self.state == "recall":
                self.state = "silence"
                self.silence_until = now + self.cfg.SILENCE_SEC
            elif self.state == "silence" and now >= self.silence_until:
                self.state = "build"
                self.saved_at = self.expect_at = None
                self.save_pip = 0
                self.ready_since = now if self.charges >= 1 else None
            elif (self.state == "burst" and self.timeout_at is not None and now > self.timeout_at):
                self.n_false += 1
                self.log(f"存檔後 {now - self.saved_at:.1f} 秒都沒有召回動畫：判定其實沒有召回次數，"
                         f"回到養盤、次數歸 0、冷卻重估為剩 20 秒")
                self.state = "build"
                self.charges = 0.0
                self.cd_left = 20.0
                self.tick_acc = 0.0
                self.saved_at = self.expect_at = None
                self.save_pip = 0
                self.ready_since = None
        return self.state

    def sync(self, n, frac):
        """用畫面上讀到的次數／冷卻進度校正（讀得到就以畫面為準；爆發中次數已扣過，不動）。"""
        if n is None or self.state == "burst":
            return
        if n != self.whole_charges():
            self.charges = float(n)
        self.progress = frac
        if frac is not None and n < self.cfg.CHARGE_MAX:
            self.cd_left = self.cfg.CD * (1.0 - frac)
        if n < 1:
            self.ready_since = None

    def save(self, now, pip):
        """剛拖了時光對：進爆發期。"""
        self.save_charge_before = self.charges
        self.charges = max(0.0, self.charges - 1)
        if self.save_charge_before >= self.cfg.CHARGE_MAX:
            self.cd_left = self.cfg.CD
            self.tick_acc = 0.0
        self.state = "burst"
        self.saved_at = now
        self.save_pip = pip
        cd = self.countdown(pip)
        self.expect_at = now + 0.14 + cd
        # 升級次數還沒被 levels／實測確認：逾時用「可能的最慢值」，免得第一次存檔就被誤判成沒次數
        self.timeout_at = now + 0.14 + (cd if self.up_sure else pip + 2.0) + self.cfg.ANIM_TIMEOUT
        self.ready_since = None
        self.n_saves += 1

    def cancel_save(self):
        """時光對沒合成功（被沉默？）：還原次數、回養盤。"""
        if self.state == "burst":
            self.charges = self.save_charge_before
            self.state = "build"
            self.saved_at = self.expect_at = None
            self.save_pip = 0
            self.n_saves -= 1

    def waited(self, now):
        return 0.0 if self.ready_since is None else now - self.ready_since


# ============================================================ 落點驗證（特性）============================================================
class ShotLedger:
    """記錄每發暗殺 (目的格, 時間)。pending() 算飛行中（SHOT_FLY 秒內、還沒看到升點）每格的發數。
    observe() 看目的格有沒有升點：有升 → 命中；過了 JUDGE 秒還是同一顆、點數沒變 → 落空；
    那格中途換了一顆、或到 GIVE_UP 秒都讀不清楚 → 不算。樣本夠多且命中率過低 = 看起來沒有特性。
    準星和升點特效會蓋住那格約 2 秒：落空一定要在 SEEN_MIN 秒之後真的又讀到舊點數才算。"""
    FLY_MIN, JUDGE, SEEN_MIN, GIVE_UP = 0.7, 3.5, 2.5, 5.5    # 出手後最快幾秒升點；幾秒後才判斷；幾秒後讀到的才能證明沒升；幾秒後放棄
    BACK_RATE = 0.5              # 改用無特性打法以後，命中率到這個 = 其實有特性（隨機落點只有約 1/15）

    def __init__(self, cfg):
        self.cfg = cfg
        self.shots = []          # dict(dst, t, done, void)
        self.known = {}          # 格 → (種類, 點數, 最後讀穩的時間)；這次沒讀穩就沿用上次的，升點那幾張剛好讀不清楚才不會漏算
        self.hits = 0
        self.misses = 0
        self.base = (0, 0)       # 上次改打法時的 (命中, 落空)：判斷有沒有特性只看之後的

    def add(self, dst, n, now):
        for _ in range(n):
            self.shots.append(dict(dst=dst, t=now, done=dst not in self.known, void=False))

    def remove(self, dst, t, n):
        """沒合成功：撤回剛記的 n 發。"""
        k = 0
        for s in reversed(self.shots):
            if s["dst"] == dst and s["t"] == t and k < n:
                s["void"] = True
                k += 1

    def pending(self, now):
        out = [0] * 15
        for s in self.shots:
            if not s["void"] and not s.get("hit") and now - s["t"] < self.cfg.SHOT_FLY:
                out[s["dst"]] += 1
        return out

    def pending_total(self, now):
        return sum(self.pending(now))

    def observe(self, now, dice):
        """dice: {格: (種類, 點數)}（只放讀得穩的格）。"""
        for i, (name, p) in dice.items():
            old = self.known.get(i)
            self.known[i] = (name, p, now)
            if old is None or (name == old[0] and p == old[1]):
                continue
            wait = [s for s in self.shots if s["dst"] == i and not s["done"] and not s["void"]]
            if name != old[0] or p < old[1]:
                for s in wait:
                    s["done"] = True
                continue
            for s in [s for s in wait if now - s["t"] >= self.FLY_MIN][:p - old[1]]:
                s["done"] = s["hit"] = True
                self.hits += 1
        for s in self.shots:
            if s["done"] or s["void"] or now - s["t"] < self.JUDGE:
                continue
            _, p, seen = self.known[s["dst"]]
            if seen - s["t"] >= self.SEEN_MIN:
                s["done"] = True
                self.misses += p < PIP_MAX                              # 已經 7 點的打了也不會升，不算落空
            elif now - s["t"] >= self.GIVE_UP:
                s["done"] = True
        self.shots = [s for s in self.shots if now - s["t"] < 6.0]

    def _since(self):
        """上次改打法以後的 (命中, 有效樣本)。"""
        h, m = self.hits - self.base[0], self.misses - self.base[1]
        return h, h + m

    def trait_ok(self):
        h, n = self._since()
        return not (n >= self.cfg.TRAIT_MIN_SAMPLES and h / n < self.cfg.TRAIT_MIN_RATE)

    def trait_back(self):
        """改用無特性打法以後，還是幾乎都打中目的格 → 其實有特性。"""
        h, n = self._since()
        return n >= self.cfg.TRAIT_MIN_SAMPLES and h / n >= self.BACK_RATE

    def rebase(self):
        self.base = (self.hits, self.misses)


# ============================================================ 隊友盤面讀穩、該不該停手 ============================================================
class PartnerWatch:
    """隊友盤面讀穩以後的結論：每格採用哪個讀數、紅巨石幾顆、該不該停手。
    巨石互換位置的動畫會讓 7 點巨石閃成 1 點、5 點或空格。2026-12-23 連線，隊友全 7 之後 13 分鐘的錄影：1157 張有 205 張至少讀錯一格，
    229 次讀錯全都不到 0.7 秒。以前讀錯一張就當成隊友又缺點數，全 7 之後還一直打；暗殺打中 7 點巨石會重抽紅藍，紅的顆數就一直變。"""
    LOW_N, LOW_SEC = 3, 1.0        # 放對的骰子讀到變差（點數變低、換了種類、空格）：同一個讀數連續幾張、幾秒才相信；變好馬上相信
    RED_N, RED_SEC = 2, 0.3        # 紅的顆數：只看「每顆巨石都讀成 7 點」的畫面，連續幾張、跨幾秒都一樣才算（錄影 2569 張這種畫面，沒有一張數錯）
    AWAY_N, AWAY_SEC = 5, 3.0      # 停手以後，讀到變差、或紅的顆數不對，都要連續這麼多張、這麼久才再打：讀錯一次就會重新召喚，又要清一次盤面

    def __init__(self, core=CORE):
        self.core = core           # 沒有版面時，哪些骰子算放對
        self.gold = {}             # 聖劍格 → [金不金, [這個顏色最近讀到的時間…]]
        self.kind = {}             # 格 → [種類, 從什麼時候開始, 正在懷疑的新種類, 從什麼時候]
        self.board = {}            # 格 → 採用的讀數 (種類, 點數, 色)
        self.low = {}              # 格 → [變差的讀數 (種類, 點數), 連續幾張, 從什麼時候]
        self.tone = {}             # 巨石格 → (紅不紅, 從什麼時候開始是這個顏色)
        self.reds = []             # 每顆巨石都讀成 7 點的畫面：(時間, 紅的幾顆；沒有顏色資訊 = None, 巨石幾顆)
        self.done = False          # 停手中

    def right(self, layout, i, d):
        """第 i 格的骰子 d 放對了嗎（沒有版面時，core 裡的都算）。"""
        return d[1] > 0 and (d[0] == layout[i] if layout is not None else d[0] in self.core)

    def _note(self, now, i, d):
        """記下聖劍的顏色、這格換了種類沒有。d：這張真的讀到的。"""
        if d[0] == "holysword" and d[2] in ("gold", "blue"):
            g = self.gold.get(i)
            if g is None or g[0] != (d[2] == "gold"):
                g = self.gold[i] = [d[2] == "gold", []]
            g[1] = g[1][-39:] + [now]
        k = self.kind.get(i)
        if k is None or (k[0] != d[0] and k[2] == d[0] and now - k[3] >= self.LOW_SEC):
            self.kind[i] = [d[0], now, None, now]
        elif k[0] == d[0]:
            k[2] = None
        elif k[2] != d[0]:
            k[2:] = [d[0], now]

    def settled(self, now, sec):
        """15 格都是 core 的骰子，而且這麼久沒換過種類。"""
        return len(self.kind) == 15 and all(k[0] in self.core and now - k[1] >= sec for k in self.kind.values())

    def feed(self, now, partner, fresh, layout):
        """餵一張新讀到的隊友盤面；fresh = 這張真的讀到的格。"""
        clean = len(partner) == 15
        for i, d in partner.items():
            old = self.board.get(i)
            keep = old is not None and self.right(layout, i, old)
            if i not in fresh or d[0] == "blocked":
                clean = clean and keep and old[0] != "boulder"
                # 很久都認不出來、或被王的深色方塊蓋住：還沒滿的先不打；已經 7 點的看不到就照舊，反正不用再打
                if old is None or (d[0] in ("unknown", "blocked") and not (keep and old[1] >= PIP_MAX)):
                    self.board[i] = d
                continue
            self._note(now, i, d)
            ok = self.right(layout, i, d)
            clean = clean and ok and d[1] >= PIP_MAX
            if keep and not (ok and d[1] >= old[1]):
                r = self.low.get(i)
                if r is None or r[0] != d[:2]:
                    r = self.low[i] = [d[:2], 0, now]
                r[1] += 1
                n, sec = (self.AWAY_N, self.AWAY_SEC) if self.done else (self.LOW_N, self.LOW_SEC)
                if r[1] < n or now - r[2] < sec:
                    continue
            self.low.pop(i, None)
            self.board[i] = d
            if d[0] != "boulder":
                self.tone.pop(i, None)
            elif i not in self.tone or self.tone[i][0] != (d[2] == "red"):
                self.tone[i] = (d[2] == "red", now)
        if clean and self.full(layout):
            cols = [d[2] for d in partner.values() if d[0] == "boulder"]
            self.reds = self.reds[-59:] + [(now, None if None in cols else cols.count("red"), len(cols))]

    def full(self, layout):
        """15 格都放對而且都 7 點。"""
        return len(self.board) == 15 and all(self.right(layout, i, d) and d[1] >= PIP_MAX for i, d in self.board.items())

    def verdict(self, layout, landed):
        """→ (結論, 紅的多幾顆)：("raise", 0) 還有格子沒放對或沒滿 7；("wait", 0) 全 7，紅的顆數還沒數準（暗殺還在飛也是）；
        ("color", n) 全 7，紅比 RED_GOAL 多 n 顆（負的 = 少）；("stop", 0) 停手。landed：最後一發暗殺落地的時間，之前的畫面不算。"""
        if not self.full(layout):
            self.done = False
            return "raise", 0
        run = []                                    # 最近連續幾張數到一樣的
        for x in reversed(self.reds):
            if x[0] < landed or (run and x[1:] != run[-1][1:]):
                break
            run.append(x)
        if run and (RED_GOAL <= 0 or run[0][1] is None or run[0][2] != 2 * RED_GOAL):
            self.done = True                        # 沒有紅藍可以湊（隊友不是 12 顆巨石、或沒有顏色資訊）：全 7 就停
            return "stop", 0
        n, sec = (self.AWAY_N, self.AWAY_SEC) if self.done else (self.RED_N, self.RED_SEC)
        if len(run) < n or run[0][0] - run[-1][0] < sec:
            return ("stop" if self.done else "wait"), 0
        off = run[0][1] - RED_GOAL
        self.done = off == 0
        return ("color", off) if off else ("stop", 0)

    def _sure(self, i, landed, n, sec):
        """第 i 格聖劍現在的顏色，在 landed（最後一發落地）之後連續看到 n 張、跨 sec 秒了嗎。"""
        t = [x for x in self.gold[i][1] if x >= landed] if i in self.gold else []
        return len(t) >= n and t[-1] - t[0] >= sec

    def gold_verdict(self, layout, landed, goal=None):
        """隊友是聖劍牌組時代替 verdict → (結論, 金劍格, 藍劍格, 現在可以打的藍劍格)，都只算放對而且 7 點的。
        結論："raise" 還有格子沒放對或沒滿 7；"gold" 全 7、金劍不夠；"wait" 看起來夠了、還沒看穩；"stop" 停手。
        goal：要幾把金劍（None = 全部）；landed：每格最後一發暗殺落地的時間，之前看到的顏色不算數。
        看到金的馬上算金的（不能再打），藍的要看穩才可以打。"""
        sw = {i for i, d in self.board.items() if d[0] == "holysword" and d[1] >= PIP_MAX and self.right(layout, i, d)}
        gold = {i for i in sw if i in self.gold and self.gold[i][0]}
        blue = sw - gold
        ready = {i for i in blue if self._sure(i, landed[i], self.RED_N, self.RED_SEC)}
        if not self.full(layout):
            self.done = False
            return "raise", gold, blue, ready
        goal = len(sw) if goal is None else min(goal, len(sw))
        if self.done:                               # 停手以後：藍的看到夠久才算真的變回藍的
            if len(sw) - sum(self._sure(i, landed[i], self.AWAY_N, self.AWAY_SEC) for i in blue) >= goal:
                return "stop", gold, blue, set()
            self.done = False
        if len(gold) < goal:
            return "gold", gold, blue, ready
        self.done = sum(self._sure(i, landed[i], self.RED_N, self.RED_SEC) for i in gold) >= goal
        return "stop" if self.done else "wait", gold, blue, set()


# ============================================================ 大腦 ============================================================
class Brain:
    """把「這張圖讀到的狀態」變成動作清單。純邏輯，不碰 adb。動作：
    ("summon",)、("upgrade", 骰子種類名)、("wait", 秒)、("drag", src, dst, 原因, 發數)、("decompose", 格)。
    決策核心是「盤面價值函數」（Valuer／Eval）：養盤、存檔、解死結、分解都是比較 gain，不再有一堆互相打架的門檻。"""

    def __init__(self, cfg=None, now=0.0, layout=None, log=None, look=0.0):
        self.cfg = cfg or Cfg()
        self.layout = layout
        self.layout_on = layout is not None
        self.layout_bad = None
        self.sword = False            # 隊友是聖劍牌組（set_deck）
        self.layouts = []             # 聖劍牌組的幾副版面
        self.lay_name = None          # 採用了哪一副
        self.hit_at = [-1e9] * 15     # 隊友每格最後一發暗殺最晚什麼時候落地
        self.hold_at = {}             # 留給隊友小丑複製的格 → 從什麼時候開始留（見 _held）
        self.watch = PartnerWatch()
        self.look, self.look_at = look, None  # 剛開始先看幾秒（FIRST_LOOK）、從什麼時候開始看
        self.said = None              # 上次印出來的結論（停手、修紅藍）
        self.land_at = -1e9           # 最後一發暗殺最晚什麼時候落地
        self.quota = None             # 這一輪最多再打幾手暗殺（None = 不限；只有修紅藍、又沒有特性時才限）
        self.fixing = False           # 隊友全 7、正在修紅藍
        self.no_hit = frozenset()     # 這一輪不能打的隊友格（全 7 以後，不需要變色的巨石）
        self.logs = []
        self.pc = {}                  # 估值快取（Valuer.pc），整場共用
        self._log_fn = log
        self.clock = RecallClock(self.cfg, now, log=self.log)
        self.ledger = ShotLedger(self.cfg)
        self.trait = self.cfg.TRAIT
        self.t0 = self.last_now = self.last_act = self.stat_at = now
        self.n_steps = 0
        self.prev_state = "build"
        self.pend = {}                # (a, b) → dict(da, db, t, tag, shots)
        self.bans = {}                # 格對 → 封鎖到什麼時候
        self.ban_n = {}               # 格對 → 連續失敗次數
        self.cool = {}                # 格 → 小丑複製後不能動到什麼時候
        self.fired = 0                # 累計發出的暗殺
        self.decomp_wait = 0.0
        self.stop_at = now            # 這次停手從什麼時候開始
        self.clear_at = self.quiet = -1e9   # 清版上一次動作的時間；合時光之後，到 quiet 以前都不動
        self.cleared = False          # 自己的盤面清空了（log 只印一次）
        self.moves_done = 0
        self.recent = []              # 最近 20 手拖曳有沒有反應
        self.refill = []              # (時間, 這輪有空格的秒數, 補進幾顆)
        self.refill_sec = self.cfg.REFILL_DEFAULT
        self.empty_prev = None        # (時間, 上一輪的空格)
        self.bank = 0.0               # 盤滿期間 SP 估計累積了幾顆
        self.wave = ""                # 存錢一波打的階段："" 平常、"save" 清盤存錢、"open" 開打
        self.poor = 0.0               # 「沒 SP」累計秒數
        self.wave_t = 0.0             # 這個階段過了幾秒（召回、沉默、爆發期間不算）
        self.wave_calm = 0.0          # 清盤沒事可做多久了；開打時 = 召喚鈕暗了多久
        self.holding = False          # 這一輪有沒有為了備用 SP 而不召喚
        self.rest_until = -1e9        # 一波打完，到這之前不再觸發
        self.sp_seen = self.cost_seen = None      # 上次讀到的 SP [值, 時間]、下一次召喚費用
        self.ups = {k: 0 for k in KINDS}      # 各種骰子升了幾級
        self.up_skip = set()
        self.up_blocked = None        # (計畫第幾項, 從什麼時候開始升不動)
        self.lv_read = set()          # 畫面上讀到過等級的骰子種類
        self.echo_seen = {}           # 格 → (點數, 出現時間)：估回音冷卻
        self.saved_echo = {}
        self.v_hist = []              # 最近幾次存檔的 W
        self.save_fired = self.save_hits = 0
        self.saved_w = 0.0
        self.last_u = 0.0

    def log(self, msg):
        self.logs.append(msg)
        if self._log_fn:
            self._log_fn(msg)

    def pop_logs(self):
        out, self.logs = self.logs, []
        return out

    def set_deck(self, sword, layouts=(), layout=None):
        """認出隊友換成另一種牌組：聖劍牌組給 layouts（[(名稱, 版面)]，之後自己挑最像的），巨扭給 layout。"""
        self.sword, self.layouts, self.lay_name = sword, list(layouts), None
        self.layout = UNSURE_LAY if sword else layout
        self.layout_on, self.layout_bad = self.layout is not None, None
        self.watch = PartnerWatch(SWORD_CORE if sword else CORE)
        self.ledger = ShotLedger(self.cfg)            # 之前用錯的辨識器記的點數、命中都不算
        self.hold_at, self.look_at, self.said, self.fixing, self.no_hit = {}, None, None, False, frozenset()
        self.wave, self.poor, self.wave_t, self.wave_calm = "", 0.0, 0.0, 0.0
        self.holding = False
        self.log("隊友有聖劍：殺到全部 7 點、" + ("聖劍全部變金劍" if self.trait else f"{GOLD_ENOUGH} 把以上金劍") + "就停手" if sword else
                 "隊友沒有聖劍，改回巨扭的打法")

    # ---- 內部 ----
    def _usable(self, now, board, fresh, stable):
        locked = {x for k in self.pend for x in k}
        out = set()
        for i, d in board.items():
            if not is_die(d) or i in locked or self.cool.get(i, 0) > now:
                continue
            if B.is_stable(stable, board, fresh, i, now, self.cfg.STABLE_N, self.cfg.STABLE_SEC):
                out.add(i)
        return out

    @staticmethod
    def _key(a, b):
        return (a, b) if a < b else (b, a)

    def _banned(self, now, a, b):
        return self.bans.get(self._key(a, b), 0) > now

    def _fail(self, now, a, b):
        k = self._key(a, b)
        n = self.ban_n.get(k, 0)
        self.ban_n[k] = n + 1
        sec = (4.0, 15.0, 60.0)[min(n, 2)]
        self.bans[k] = now + sec
        return sec

    def _note_drag(self, ok):
        """最近 20 手有 5 手以上沒反應（平常約 1%）→ 遊戲跟不上這麼快的拖曳（特效多、掉幀），這場改用慢的。"""
        self.recent = (self.recent + [ok])[-20:]
        if self.recent.count(False) >= 5 and self.cfg.DRAG_MS < SLOW_DRAG[0]:
            self.cfg = copy.copy(self.cfg)            # 只改這場的：下一場的 Brain 會從原本的設定重新開始
            self.cfg.DRAG_MS, self.cfg.MOVE_SEC = SLOW_DRAG
            self.recent = []
            self.log(f"警告：最近的拖曳常常沒反應，這場改用 {SLOW_DRAG[0]} 毫秒慢慢拖")

    def _check_pending(self, now, board, fresh):
        for key, p in list(self.pend.items()):
            a, b = key
            if p["tag"].startswith("小丑複製"):
                # 複製後馬上又被合掉（chained）：看不到「變成目標種類」，讀數變了就算成功
                done = a in fresh and board.get(a) != p["da"] and (board.get(a, ("",))[0] == p["db"][0] or p.get("chained"))
                fail = (not done) and now - p["t"] > 1.0 and a in fresh
            else:
                done = (a in fresh and board.get(a) != p["da"]) or (b in fresh and board.get(b) != p["db"])
                fail = (not done) and now - p["t"] > 1.0 and (a in fresh or b in fresh)
            if done:
                del self.pend[key]
                self.moves_done += 1
                self.ban_n.pop(self._key(a, b), None)
                self._note_drag(True)
            elif fail:
                del self.pend[key]
                sec = self._fail(now, a, b)
                self._note_drag(False)
                self.log(f"{cell_zh(a)}→{cell_zh(b)} {p['tag']}沒反應，封鎖 {sec:.0f} 秒")
                if p["tag"] == "分解":
                    self.decomp_wait = now + sec         # 沒分解成功，遊戲的冷卻沒開始：鈕還亮著就再試
                if p["shots"] > 0:
                    self.ledger.remove(b, p["t"], p["shots"])
                    self.fired -= p["shots"]
                if p["tag"] == "存檔":
                    self.clock.cancel_save()
                    self.quiet = -1e9                    # 清版時合的時光沒存成：不用等召回

    def _drag(self, acts, now, board, a, b, tag, shots):
        acts.append(("drag", a, b, tag, shots))
        for k2, p2 in self.pend.items():
            if p2["tag"].startswith("小丑複製") and k2[0] in (a, b):
                p2["chained"] = True
        self.pend[(a, b)] = dict(da=board[a], db=board[b], t=now, tag=tag, shots=shots)
        if shots > 0:
            self.ledger.add(b, shots, now)
            self.fired += shots
            n = sum(1 for x in acts if x[0] == "drag")         # 同一輪的手是一手一手拖的，後面的晚出手
            self.land_at = max(self.land_at, now + n * self.cfg.MOVE_SEC + self.cfg.SHOT_FLY + 0.3)
            self.hit_at[b] = now + n * self.cfg.MOVE_SEC + self.cfg.SHOT_FLY + 0.3
        if tag.startswith("小丑複製") and self.cfg.JOKER_COPY_WAIT > 0:
            self.cool[a] = now + self.cfg.JOKER_COPY_WAIT

    def _update_refill(self, now, board, fresh, measure=True):
        """量補一顆骰子要幾秒：空格變成骰子 = 補進一顆（合併結果出現在目的格，本來就不是空格，不會誤算）。回傳這輪補進幾顆。
        measure=False：這段時間是故意不召喚（留備用 SP），只數補進幾顆，不算進「補一顆要幾秒」。"""
        t0, e0 = self.empty_prev if self.empty_prev is not None else (now, set())
        born = {i for i in e0 if i in fresh and is_die(board.get(i))}
        if measure and e0 and now - t0 < 2.0:
            self.refill.append((now, now - t0, len(born)))
        # 骰子落下的動畫那幾張會認不出來 → 空格要一直記到真的看到骰子為止，不然會少算補進的顆數、誤判成 SP 不足
        empty = (e0 - born) | {i for i, d in board.items() if d[0] == "empty"}
        self.empty_prev = (now, empty)
        self.refill = [x for x in self.refill if now - x[0] <= self.cfg.REFILL_WINDOW]
        sec, n = sum(x[1] for x in self.refill), sum(x[2] for x in self.refill)
        if n >= 2 or sec > 6.0:
            self.refill_sec = min(30.0, sec / max(1, n))
        return len(born)

    def _update_bank(self, dt, born, full, sp, cost):
        """bank = 現在 SP 買得起幾顆（有 sp、cost 時用真值；沒有就用盤滿的秒數 ÷ 補一顆秒數估）。"""
        if sp is not None and cost is not None:
            n, tot, c = 0, 0.0, cost
            while tot + c <= sp and n < 30:
                tot += c
                c += 10
                n += 1
            self.bank = float(n)
            return
        self.bank = max(0.0, self.bank - born)
        if full:
            self.bank = min(15.0, self.bank + dt / max(0.5, self.refill_sec))

    def _sp_fill(self, now, born, sp, cost):
        """SP、費用有一張讀不到：費用沿用上次的（只隨召喚上漲）；SP 在 SP_KEEP 秒內沿用上次的、扣掉召喚花費，再久就回傳 None 用估計。"""
        if born and self.cost_seen is not None:
            if self.sp_seen is not None:
                self.sp_seen[0] = max(0, self.sp_seen[0] - sum(self.cost_seen + 10 * k for k in range(born)))
            self.cost_seen += 10 * born
        if cost is not None:
            self.cost_seen = cost
        if sp is not None:
            self.sp_seen = [sp, now]
        elif self.sp_seen is not None and now - self.sp_seen[1] <= self.cfg.SP_KEEP:
            sp = self.sp_seen[0]
        return (None, None) if sp is None or self.cost_seen is None else (sp, self.cost_seen)

    # ---- 存錢一波打 ----
    def _wave_tick(self, now, dt, mode, standby, can_summon, n_empty, known_sp):
        """階段切換。平常 →（一直沒 SP）→ 清盤存錢 →（存夠或超時）→ 開打 →（補滿或 SP 用完）→ 平常。
        停手、修紅藍：直接回平常；隊友盤面還在看（wait）：原地暫停。"""
        cfg = self.cfg
        if standby or mode in ("stop", "color"):
            if self.wave:
                self.log("不用再補點數了：取消存錢一波打")
            self.wave, self.poor = "", 0.0
            return
        if mode not in ("raise", "gold"):
            return
        if self.wave == "":
            if now < self.rest_until or now - self.t0 < cfg.WAVE_AFTER:
                return
            if self.refill_sec <= cfg.WAVE_REFILL:
                self.poor = 0.0
            elif n_empty and not can_summon:
                self.poor += dt
            if self.poor >= cfg.POOR_SEC:
                self.wave, self.wave_t, self.wave_calm = "save", 0.0, 0.0
                if not known_sp:
                    self.bank = 0.0               # 召喚鈕不亮 = 一顆都買不起：之前盤滿時估的作廢
                self.log(f"一直沒 SP 叫骰子（補一顆 {self.refill_sec:.0f} 秒）：" + ("先清空盤面、存錢" if cfg.WAVE_CLEAR == "all" else "先不召喚、存錢"))
            return
        self.wave_t += dt
        if self.wave == "save":
            goal = min(cfg.WAVE_DICE, max(1, n_empty))
            enough = self.bank >= goal and (n_empty >= cfg.WAVE_DICE or self.wave_calm >= cfg.WAVE_QUIET)
            if enough or self.wave_t >= cfg.SAVE_MAX:
                self.log((f"存夠 {goal} 顆的 SP" if enough else f"存了 {self.wave_t:.0f} 秒（SP 約 {int(self.bank)} 顆）") + "，開打")
                self.wave, self.wave_t, self.wave_calm = "open", 0.0, 0.0
            return
        self.wave_calm = 0.0 if can_summon else self.wave_calm + dt
        if not n_empty or self.wave_calm >= 2.0 or self.wave_t >= 30.0:
            self.wave, self.poor, self.rest_until = "", 0.0, now + cfg.WAVE_REST
            self.log("這一波叫完了（" + ("盤面滿了" if not n_empty else "SP 用完") + "），照平常打")

    def _wave_clear(self, now, ev, board, usable, ready, need, can_decompose):
        """存錢時清盤（不召喚、不升級）。打得到缺點格的暗殺、轉移合成照做；其他能合的合掉 → 小丑複製成對 →
        用回音合 → 目的格不缺點的暗殺（沒別的辦法才打）→ 分解（60 秒一次）。存檔另外走 _plan_save。回傳動作清單。
        停手清版（_clear）把暗殺當垃圾、避開巨石，這裡相反：暗殺要打在缺點的格。"""
        cfg, acts = self.cfg, []
        if cfg.WAVE_CLEAR == "keep":
            for src, dst, tag, shots in self._plan_moves(now, ev, board, usable, ready, need, True):
                self._drag(acts, now, board, src, dst, tag, shots)
            if not acts and cfg.ENABLE_DECOMPOSE and can_decompose and now >= self.decomp_wait and usable:
                gn, i = max((ev.decompose_gain(board, i), i) for i in sorted(usable))
                if gn > cfg.THETA_DEC:
                    acts += self._do_decompose(now, board, i)
            return acts
        part = self.watch.board
        # 不缺點的格裡，打了不會壞事的：扭曲（7 點打中沒變化）、或還沒 7 點的骰子
        safe = {i for i, d in part.items() if d[0] in SAFE7 or 0 < d[1] < PIP_MAX} if self.trait else set()
        b2, u2, need2 = dict(board), set(usable), list(need)
        later = None                                  # 用回音的合成、沒效果的暗殺：(順位, gain, src, dst, 標籤, 發數)
        for _ in range(cfg.MULTI_MOVES):
            best = None
            for a, b, s, t, k in merge_cands(b2, u2, ready):
                if self._banned(now, a, b) or (k == "sv" and not ev.sv_safe) or (s and self.quota == 0):
                    continue
                for src, dst in ((a, b), (b, a)):
                    if (s and dst in self.no_hit) or (b2[src][0] == "joker" and b2[dst][0] != "joker"):
                        continue
                    hit = bool(s) and (need2[dst] > 0 if self.trait else sum(need2) > 0)
                    if hit or t:
                        cls = 0
                    elif s:
                        cls = 3 if dst in safe else 4
                    else:
                        cls = 2 if "echo" in (b2[a][0], b2[b][0]) else 1
                    m = (cls, -ev.merge_gain(b2, src, dst, s, t), src, dst, "暗殺" if s else "轉移合成（換 SP）" if t else "合併", s)
                    if best is None or m < best:
                        best = m
            if best is None or best[0] > 1:
                later = best
                break
            _, _, src, dst, tag, s = best
            self._drag(acts, now, board, src, dst, tag, s)
            need2[dst] = max(0, need2[dst] - s)
            if s and self.quota is not None:
                self.quota -= 1
            b2[src] = b2[dst] = ("empty", 0, None)
            u2 -= {src, dst}
            ev.rebase(b2, need2)
        ev.rebase(board, need)
        if not acts and now - self.clear_at >= CLEAR_WAIT:
            copies = [(board[j][1], j, x) for j in usable for x in usable
                      if board[j][0] == "joker" and board[x][0] in ("assassin", "timewinder", "metastasis")
                      and board[j][1] == board[x][1] < PIP_MAX and not self._banned(now, j, x)
                      and (board[x][0] != "timewinder" or ev.sv_safe)]
            if copies:
                _, j, x = min(copies)
                self._drag(acts, now, board, j, x, "小丑複製" + ZHK[board[x][0]], 0)
            elif later is not None:
                _, _, src, dst, tag, s = later
                self._drag(acts, now, board, src, dst, tag, s)
            elif cfg.ENABLE_DECOMPOSE and can_decompose and now >= self.decomp_wait and usable:
                acts += self._do_decompose(now, board, max((ev.decompose_gain(board, i), i) for i in sorted(usable))[1])
        if acts:
            self.clear_at = now
        return acts

    def _echo_track(self, now, board, fresh):
        cd = self.cfg.ECHO_CD - 3.0 * self.ups["echo"]
        for i, d in board.items():
            if i not in fresh:
                continue
            if is_die(d) and d[0] == "echo":
                e = self.echo_seen.get(i)
                if e is None or e[0] != d[1]:
                    self.echo_seen[i] = (d[1], now - cd / 2 if self.n_steps == 0 else now)    # 開局就在場上的：不知道冷卻了多久，抓一半
            else:
                self.echo_seen.pop(i, None)

    def _echo_left(self, now, ready, board):
        """還在冷卻的回音 → {格: 估計剩幾秒}。"""
        cd = self.cfg.ECHO_CD - 3.0 * self.ups["echo"]
        out = {}
        for i, (p, born) in self.echo_seen.items():
            d = board.get(i)
            if i in ready or not is_die(d) or d[0] != "echo":
                continue
            out[i] = max(0.5, born + cd - now)
        return out

    def _layout_now(self, now, partner):
        """版面不符的退路：開局 LAYOUT_AFTER 秒後，隊友盤面 ≥8 格有骰子、放對的不到一半、連續 LAYOUT_BAD_SEC 秒 → 不用版面。
        聖劍牌組：先挑最像的那副版面；隊友排滿很久沒動過，沒放對的也算（自己的排法），之後都不看版面。"""
        if self.sword and self.layout_on and partner is not None:
            pick = pick_layout(partner, self.layouts, (self.lay_name, self.layout))
            if pick[0] != self.lay_name:
                self.lay_name, self.layout = pick
                self.log(f"隊友的版面像「{self.lay_name}」")
            if self.watch.settled(now, SETTLE) and any(k[0] != self.layout[i] for i, k in self.watch.kind.items()):
                self.layout_on = False
                self.log(f"隊友盤面 {SETTLE:.0f} 秒沒換過骰子：照隊友自己的排法，每格都打到 7 點")
        lay = self.layout
        if lay is None or partner is None:
            return lay if self.layout_on else None
        dice = [i for i, d in partner.items() if d[0] not in ("empty", "unknown", "blocked") and d[1] > 0]
        ratio = sum(1 for i in dice if partner[i][0] == lay[i]) / len(dice) if len(dice) >= 8 else None
        if self.layout_on:
            if now - self.t0 >= self.cfg.LAYOUT_AFTER and ratio is not None and ratio < 0.5:
                if self.layout_bad is None:
                    self.layout_bad = now
                elif now - self.layout_bad >= self.cfg.LAYOUT_BAD_SEC:
                    self.layout_on = False
                    self.log(f"警告：隊友盤面放對的只有 {ratio:.0%}，版面可能不對，改成" + ("每格都打" if self.sword else "只要是扭曲／巨石就打"))
            else:
                self.layout_bad = None
        elif ratio is not None and ratio >= 0.6 and not self.sword:
            self.layout_on = True
            self.layout_bad = None
            self.log(f"隊友盤面放對的回到 {ratio:.0%}，恢復使用版面")
        return lay if self.layout_on else None

    def _held(self, now, partner, lay):
        """held_sources 加上時間上限：同一顆留超過 SOURCE_HOLD 秒就照打（隊友可能沒打算排完）。沒特性時打哪顆是隨機的，不用留。"""
        h = held_sources(partner, lay) if self.trait and not self.sword else set()
        self.hold_at = {i: self.hold_at.get(i, now) for i in h}
        return {i for i, t in self.hold_at.items() if now - t < SOURCE_HOLD}

    def _mu_b(self, need):
        """爆發內轉移觸發的價值：需求快打完而且 SP 充足時降到 0.2（SP 已經不缺）。"""
        if sum(need) <= 6 and (self.refill_sec < 1.5 or self.bank >= 5):
            return 0.2
        return self.cfg.MU

    # ---- 每輪 ----
    def step(self, now, board, fresh, stable, ready, partner, can_summon, anim, up_ok=None, partner_stable=None,
             can_decompose=False, charge=(None, None), levels=None, sp=None, cost=None, partner_fresh=None):
        """board：自己盤面 {格: (名, 點, 色)}；fresh：這張圖真的讀到的格；stable：bot.merge_board_reads 的連續讀數；
        ready：可用的回音格集合；partner：隊友盤面或 None；can_summon：召喚鈕亮；anim：金色召回動畫；
        up_ok：{骰子種類名: 升級鈕可按}；levels：{種類: 1–5}（5 = MAX，讀底部升級鈕）；sp、cost：目前 SP、下一次召喚費用（實機目前沒有）；
        partner_fresh：這一輪新讀到的隊友格（這輪沒重讀就給空集合；None = partner 就是新讀的，認得出的格都算）。
        回傳動作清單。"""
        cfg = self.cfg
        acts = []
        self._now = now
        dt = max(0.0, min(5.0, now - self.last_now))
        self.last_now = now
        if levels:
            for k, v in levels.items():
                if k in self.ups:
                    self.ups[k] = max(0, int(v) - 1)
                    self.lv_read.add(k)
        tw_sum = sum(d[1] for d in board.values() if is_die(d) and d[0] == "timewinder")
        prev = self.prev_state
        state = self.clock.update(now, tw_sum, anim)
        self.prev_state = state
        self.clock.sync(*charge)
        if levels and "timewinder" in levels:
            self.clock.set_up(levels["timewinder"] - 1)
        if state == "recall" and prev == "burst":
            shift = now - (self.clock.saved_at or now)         # 回音冷卻在爆發期間停住：還原後出現時間要往後移
            self.echo_seen = {i: (p, b + shift) for i, (p, b) in self.saved_echo.items()}
        if prev == "silence" and state == "build":
            self.log(f"召回完成：這次打出 {self.fired - self.save_fired} 發、確認命中 {self.ledger.hits - self.save_hits}")
        if state in ("recall", "silence"):
            self.pend.clear()       # 召回會把合掉的骰子還原：不能當成「拖了沒反應」去封鎖配對、扣回發數
        self._check_pending(now, board, fresh)
        if partner is not None:
            pf = {i for i, d in partner.items() if d[0] != "unknown"} if partner_fresh is None else partner_fresh
            # 只給這張真的讀到的格：沿用的舊讀數會讓「被特效蓋住、其實打中」的算成落空（2026-12-24 四場因此誤判沒有特性）
            ps = {i: d[:2] for i, d in partner.items() if i in pf and d[0] not in ("empty", "unknown", "blocked")
                  and (partner_stable is None or i in partner_stable)}
            self.ledger.observe(now, ps)
            if pf or not self.watch.board:
                self.watch.feed(now, partner, pf, self.layout if self.layout_on else None)
            if self.trait and not self.ledger.trait_ok():
                self.trait = False
                h_, n_ = self.ledger._since()
                self.ledger.rebase()
                self.log(f"警告：看起來沒有特性（{n_} 發有效樣本、命中 {h_}），改用無特性打法")
            elif cfg.TRAIT and not self.trait and self.ledger.trait_back():
                self.trait = True
                h_, n_ = self.ledger._since()
                self.ledger.rebase()
                self.log(f"其實有特性（{n_} 發有效樣本、命中 {h_}），改回有特性打法")
        if state in ("recall", "silence"):
            return acts
        # ---- 隊友需求與每格價值 ----
        lay = self._layout_now(now, partner)
        mode, off = "raise", 0
        gold = blue = hit7 = frozenset()          # 隊友 7 點的聖劍：金的、藍的、藍的裡面現在可以打的
        if partner is not None:
            partner = self.watch.board            # 以下都用讀穩的盤面
            if self.sword:
                mode, gold, blue, hit7 = self.watch.gold_verdict(lay, self.hit_at if self.trait else [self.land_at] * 15,
                                                                 None if self.trait else GOLD_ENOUGH)
            else:
                mode, off = self.watch.verdict(lay, self.land_at)
            if self.look_at is None:
                self.look_at = now
            if mode == "raise" and now - self.look_at < self.look:
                mode = "wait"
            if self.sword:
                self._say_gold(mode, len(gold), len(gold) + len(blue))
            else:
                self._say(mode, off)
        jk = helpful_jokers(partner, lay) if (partner is not None and lay is not None) else set()
        hold = self._held(now, partner, lay)
        if partner is None:
            need, prio = [0] * 15, [0.0] * 15
        else:
            need = partner_need(partner, self.ledger.pending(now) if self.trait else None, lay, jk, hold, self.watch.core)
            prio = target_prio(partner, lay)
        g, standby = cell_values(partner, need, lay, jk, self.trait, hold, self.watch.core)
        usable = self._usable(now, board, fresh, stable)
        self.quota, self.no_hit, self.fixing = None, frozenset(), mode == "color"
        if mode == "stop":
            need, g, standby = [0] * 15, [0] * 15, True
            self.last_act = now                   # 停手不是卡住：之後要再打時，解死結重新計時
        elif self.sword and partner is not None:
            need, g, standby = self._gold_need(now, mode, need, g, blue, hit7)
            if self.trait:                        # 金劍打中多半會變回藍的、搜魂會丟掉靈魂：7 點以後都不能再打
                self.no_hit = gold | {i for i, d in partner.items() if d[0] == "soul" and d[1] >= PIP_MAX}
        elif mode != "raise":                     # 全 7：只修紅藍
            tone = self.watch.tone
            g, standby = [1 if i in tone else 0 for i in range(15)], False
            if self.trait:
                need, self.no_hit = color_need(tone, off, {x for a, b, s, _, _ in merge_cands(board, usable, ready) if s for x in (a, b)})
            else:                                 # 打到哪顆是隨機的：一次一手，打完重新數
                need = [1 if off and i in tone and tone[i][0] == (off > 0) else 0 for i in range(15)]
                self.quota = int(off != 0)
        cap = max(0, sum(need) - self.ledger.pending_total(now))
        n_dice = sum(1 for d in (partner or {}).values() if d[0] not in ("empty", "unknown", "blocked"))
        h = 1.0 if self.trait else (0.0 if cap <= 0 else sum(1 for x in need if x > 0) / max(1, n_dice))
        has_empty = any(d[0] == "empty" for d in board.values())
        full = not has_empty
        # 停手，或全 7 還在數紅藍（可能馬上停手，多召喚一顆就要多清一顆）：不召喚。這時的空格不是 SP 不夠，不量補骰速度，SP 照盤滿算
        hold_sp = mode in ("stop", "wait")
        saving = self.wave == "save"                 # 清盤存錢中也不召喚，一樣不量
        wave_on = cfg.WAVE and (self.sword or not cfg.WAVE_SWORD_ONLY)
        reserve = cfg.SWORD_RESERVE if self.sword and mode != "stop" else 0
        if hold_sp or saving:
            born, self.empty_prev = 0, None
        else:
            born = self._update_refill(now, board, fresh, measure=not self.holding)
        if wave_on or reserve:
            sp, cost = self._sp_fill(now, born, sp, cost)
        self._update_bank(dt, born, full or hold_sp or saving, sp, cost)
        # 備用 SP：盤面夠厚時，bank 只算備用以外的部分（合併、解死結的估值也要知道這些錢不會拿來補）。
        # 沒有 SP 讀數就照舊打，絕不因此卡住不召喚。
        self.holding, spare_sp = False, None
        if reserve and sp is not None and cost is not None:
            spare_sp = sp - sum(cost + 10 * k for k in range(reserve))       # 扣掉備用以後還能花的 SP（升級用）
            n_dice = sum(1 for d in board.values() if d[0] != "empty")
            if not hold_sp and n_dice >= cfg.SWORD_MIN_DICE:
                taps = min(B.SUMMON_TAPS, max(1, 15 - n_dice))               # 召喚一次會連點幾下：點完還要留得住
                self.holding = self.bank < reserve + taps
                self.bank = max(0.0, self.bank - reserve)
        if saving and sp is None and not full:       # 沒有 SP 讀數、有空格：召喚鈕亮不亮是唯一的線索
            self.bank = max(1.0, self.bank) if can_summon else min(self.bank, 0.9)
        self._echo_track(now, board, fresh)
        self.n_steps += 1
        if now - self.stat_at >= 60.0 and partner is not None:
            self.stat_at = now
            n_pl = sum(1 for i in range(15) if partner[i][0] != "unknown" and self.watch.right(lay, i, partner[i]))
            reds = self.watch.reds[-1][1] if mode != "raise" and self.watch.reds and not self.sword else None
            self.log((f"狀態：隊友還差 {sum(need)} 點（就位 {n_pl} 格）" if mode == "raise" else
                      "狀態：隊友全 7" + ("" if reds is None else f"、紅 {reds} 顆") + (f"、金劍 {len(gold)}／{len(gold) + len(blue)}" if self.sword else "") + (f"（停手，自己還剩 {sum(1 for d in board.values() if is_die(d))} 顆）" if standby else "")) +
                     f"｜召回 {self.clock.whole_charges()} 次、下次 "
                     f"{self.clock.t_next(tw_sum):.0f} 秒｜囤貨潛力 {self.last_u:.1f}｜補一顆 {self.refill_sec:.1f} 秒｜累計 {self.fired} 發"
                     + {"save": f"｜清盤存錢中（{self.wave_t:.0f} 秒，SP 約 {int(self.bank)} 顆）", "open": "｜一波開打中"}.get(self.wave, ""))
        if state == "burst":
            if not standby:
                self._burst_round(acts, now, board, fresh, ready, need, prio, h)
            return acts
        # ---- 養盤 ----
        c = self.clock.whole_charges()
        ev = Eval(cfg, board, g, need, h, c, self.clock.prog(), self.clock.t_next(tw_sum), self.bank, self.refill_sec, self.trait, tw_sum,
                  fut=sum(need) + 5.0 * sum(1 for i in range(15) if g[i] == 2 and (need[i] == 0 or i in hit7)), pc=self.pc)
        self.last_u = ev.u_now
        if wave_on:
            self._wave_tick(now, dt, "wait" if partner is None else mode, standby, can_summon, ev.n_empty, sp is not None and cost is not None)
        if standby:
            acts += self._clear(now, ev, board, usable, ready, can_decompose)
        else:
            if c >= 1 and sum(need) > 0 and (mode == "raise" or (mode == "gold" and self.trait)):      # 修紅藍只差一兩發，不值得存檔；金劍平均一把要打 6、7 發
                sv = self._plan_save(now, ev, board, usable, ready, need, prio, h, tw_sum, forced=False)
                if sv:                   # 存檔這一輪不召喚，召回完再補
                    acts += sv
                    self.last_act = now
                    return acts
            if self.wave == "save":
                cleared = self._wave_clear(now, ev, board, usable, ready, need, can_decompose)
                self.wave_calm = 0.0 if cleared or self.pend else self.wave_calm + dt
                acts += cleared
            else:
                moves = self._plan_moves(now, ev, board, usable, ready, need, full)
                for src, dst, tag, shots in moves:
                    self._drag(acts, now, board, src, dst, tag, shots)
                if not moves and full:
                    acts += self._stuck(now, ev, board, usable, ready, need, prio, h, tw_sum, can_decompose)
        if has_empty and can_summon and not hold_sp and not self.holding and self.wave != "save":     # 一定排在拖曳後面：召喚後 0.1 秒內就拖，遊戲可能不理那一手（數字見 倒轉殺流程.md）
            acts.append(("summon",))
        if (full or standby) and self.wave == "" and not any(a[0] in ("drag", "decompose") for a in acts):
            k = self._upgrade_pick(now, up_ok, mode == "stop")     # 只在這一輪不可能召喚（盤滿或停手）而且沒有別的動作時升
            if k and spare_sp is not None and spare_sp < UP_PRICES[min(self.ups[k], len(UP_PRICES) - 1)]:
                k = None                                           # 升了會吃掉備用 SP：先不升
            if k:
                acts.append(("upgrade", k))
                self.ups[k] += 1
                if k == "timewinder" and not levels:
                    self.clock.up = min(4, self.clock.up + 1)
        if any(a[0] in ("summon", "drag", "decompose") for a in acts):
            self.last_act = now
        return acts

    def _say(self, mode, off):
        """停手、修紅藍、又要打：結論變了才印一次。"""
        n = RED_GOAL + off
        now_said = "stop" if mode == "stop" else (n if mode == "color" else self.said if mode == "wait" else None)
        if now_said == self.said:
            return
        if mode == "stop":
            self.log("隊友全部 7 點" + (f"、{RED_GOAL} 紅 {RED_GOAL} 藍" if self.watch.reds and self.watch.reds[-1][1] is not None else "")
                     + "：停手，不再召喚，把自己的盤面清空")
            self.stop_at, self.cleared = self._now, False
        elif mode == "color":
            self.log(f"隊友全部 7 點、{n} 紅 {2 * RED_GOAL - n} 藍：打{'紅' if off > 0 else '藍'}的重抽，湊到 {RED_GOAL} 紅 {RED_GOAL} 藍就停")
        elif self.said is not None:
            self.log("隊友又有骰子沒滿 7 點：繼續打")
        self.said = now_said

    def _gold_need(self, now, mode, need, g, blue, hit7):
        """隊友是聖劍牌組時，7 點的藍劍也要打 → (每格要不要打, 每格價值, 停手中)。
        有特性：看穩了的藍劍各打 1 發。同一把連兩發只有最後一發算數（每發都重抽），所以落地、看過顏色才再打；
        反正平均要 6、7 發，跟其他格補點數一起做，那格的價值也照「還要打很多發」算。
        沒特性：打到誰是隨機的，隨時可能打掉已經有的金劍，所以全 7 以後一次一手，看過結果再打。"""
        if mode == "wait":
            self.quota = 0
            return [0] * 15, g, False
        if self.trait:
            need = [1 if i in hit7 else x for i, x in enumerate(need)]
            g = [2 if i in blue else x for i, x in enumerate(g)]
            self.fixing = mode == "gold" and len(blue) <= GOLD_FEW
            return need, g, False
        if mode == "raise":
            return need, g, False
        self.quota = int(now >= self.land_at + self.watch.RED_SEC)
        self.fixing = True
        return [1 if i in blue else 0 for i in range(15)], [2] * 15, False

    def _say_gold(self, mode, n, total):
        """隊友是聖劍牌組時代替 _say：金劍的把數變了、停手、又要打，才印一次。"""
        now_said = "stop" if mode == "stop" else n if mode == "gold" else self.said if mode == "wait" else None
        if now_said == self.said:
            return
        goal = "全部變金" if self.trait else f"{GOLD_ENOUGH} 把"
        if mode == "stop":
            self.log(f"隊友全部 7 點、金劍 {n}／{total}：停手，不再召喚，把自己的盤面清空")
            self.stop_at, self.cleared = self._now, False
        elif mode == "gold":
            self.log(f"隊友全部 7 點、金劍 {n}／{total}：打藍的聖劍重抽，{goal}就停")
        else:
            self.log("隊友又有骰子沒滿 7 點：繼續打")
        self.said = now_said

    # ---- 升級 ----
    def _upgrade_pick(self, now, up_ok, stopped=True):
        """照 UPGRADE_PLAN 的順序升；下一項升不起就等。等級讀得到的一直等到升得起（滿了會讀到 MAX）；
        讀不到等級的，同一項太久升不動、別種卻升得動 → 當作已滿、跳下一項。stopped：已經停手（UPGRADE_EARLY 之後的項目才看）。"""
        if not up_ok:
            return None
        cfg = self.cfg
        plan = [k for k in cfg.UPGRADE_PLAN if k in cfg.UPGRADE]
        seen = {}
        for idx, k in enumerate(plan):
            seen[k] = seen.get(k, 0) + 1
            if idx in self.up_skip or self.ups.get(k, 0) >= seen[k]:
                continue
            if idx >= cfg.UPGRADE_EARLY and not stopped:
                return None
            if up_ok.get(k):
                self.up_blocked = None
                return k
            if k not in self.lv_read and any(up_ok.get(o) for o in cfg.UPGRADE if o != k):
                if self.up_blocked is None or self.up_blocked[0] != idx:
                    self.up_blocked = (idx, now)
                elif now - self.up_blocked[1] >= cfg.UP_TIME_GIVEUP:
                    self.up_skip.add(idx)
                    self.up_blocked = None
                    continue
            return None
        return None

    # ---- 一輪的養盤合併 ----
    def _best(self, ev, board, usable, ready, loose):
        """所有合法的一手（合併兩個方向＋小丑複製）裡 gain 最大的：(gain, src, dst, 標籤, 發數) 或 None。"""
        cfg, now, c = self.cfg, self._now, ev.charges
        plain_sv = ev.sv_safe                              # 次數 0 而且離下一次還遠：時光＋時光、回音＋時光只是普通合成
        best = None
        for a, b, s, t, k in merge_cands(board, usable, ready):
            if self._banned(now, a, b) or (k == "sv" and not plain_sv) or (k == "misc" and not loose) or (s and self.quota == 0):
                continue
            tag = "暗殺" if s else ("轉移合成（換 SP）" if t else "合併")
            for src, dst in ((a, b), (b, a)):
                if s and dst in self.no_hit:
                    continue
                gn = ev.merge_gain(board, src, dst, s, t)
                if best is None or gn > best[0]:
                    best = (gn, src, dst, tag, s)
        for j in sorted(usable):
            d = board.get(j)
            if not is_die(d) or d[0] != "joker" or d[1] >= PIP_MAX:
                continue
            for tg in sorted(usable):
                e = board.get(tg)
                if tg == j or not is_die(e) or e[0] == "joker" or e[1] != d[1] or self._banned(now, j, tg):
                    continue
                if not loose and not (e[0] == "echo" or (e[0] == "timewinder" and (c >= 1 or ev.progress >= 0.5))):
                    continue       # 小丑→暗殺留到爆發裡做（召回後會變回小丑，免費）
                gn = ev.copy_gain(board, j, tg)
                if best is None or gn > best[0]:
                    best = (gn, j, tg, "小丑複製" + ZHK[e[0]], 0)
        return best

    def _plan_moves(self, now, ev, board, usable, ready, need, full):
        cfg = self.cfg
        theta = cfg.THETA_FULL if full else cfg.THETA_OPEN
        b2, u2, need2 = dict(board), set(usable), list(need)
        out = []
        for _ in range(cfg.MULTI_MOVES):
            best = self._best(ev, b2, u2, ready, False)
            if best is None or best[0] <= theta:
                break
            _, src, dst, tag, shots = best
            out.append((src, dst, tag, shots))
            if tag.startswith("小丑複製"):
                b2[src] = (b2[dst][0], b2[src][1], None)
            else:
                b2[src] = b2[dst] = ("empty", 0, None)
                need2[dst] = max(0, need2[dst] - shots)
                if shots and self.quota is not None:
                    self.quota -= 1
            u2 -= {src, dst}
            ev.rebase(b2, need2)
        ev.rebase(board, need)
        return out

    def _stuck(self, now, ev, board, usable, ready, need, prio, h, tw_sum, can_decompose):
        """盤滿、沒事做：先試分解（價值最低的）；停太久就解死結（做 gain 最大的一手，就算負的）。"""
        cfg = self.cfg
        c = ev.charges
        idle = now - self.last_act
        pairs = save_cands(board, usable, ready) if c >= 1 else []
        limit = FIX_STUCK if self.fixing else cfg.STUCK_SEC if c >= 1 else cfg.STUCK_LONG
        if cfg.ENABLE_DECOMPOSE and can_decompose and now >= self.decomp_wait and idle >= 1.0:
            gains = [(ev.decompose_gain(board, i), i) for i in sorted(usable)]
            if gains:
                gn, i = max(gains)
                if gn > cfg.THETA_DEC:
                    return self._do_decompose(now, board, i, gn)
        if idle < limit or not (c >= 1 or self.bank >= 3):
            return []
        best = self._best(ev, board, usable, ready, True)
        if pairs and not (self.fixing and best):           # 修紅藍時先合別的：存檔要多等召回那幾秒
            sv = self._plan_save(now, ev, board, usable, ready, need, prio, h, tw_sum, forced=True)
            if sv:
                return sv
        self.last_act = now
        if best is not None:
            _, src, dst, tag, shots = best
            self.log(f"盤滿卡住 {idle:.0f} 秒：{cell_zh(src)}→{cell_zh(dst)} {tag}（解死結）")
            acts = []
            self._drag(acts, now, board, src, dst, tag, shots)
            return acts
        if cfg.ENABLE_DECOMPOSE and can_decompose and now >= self.decomp_wait and usable:
            gn, i = max((ev.decompose_gain(board, i), i) for i in sorted(usable))
            return self._do_decompose(now, board, i, gn)
        return []

    def _do_decompose(self, now, board, i, gn=None):
        self.decomp_wait = now + self.cfg.DECOMPOSE_COOLDOWN
        self.last_act = now
        self.log(f"清版：分解 {ZHK[board[i][0]]}{board[i][1]}（{cell_zh(i)}）" if gn is None else
                 f"盤滿：分解 {ZHK[board[i][0]]}{board[i][1]}（{cell_zh(i)}），價值 {gn:+.2f}")
        self.pend[(i, i)] = dict(da=board[i], db=board[i], t=now, tag="分解", shots=0)
        return [("decompose", i)]

    # ---- 停手以後：清空自己的盤面 ----
    def _clear(self, now, ev, board, usable, ready, can_decompose):
        """停手以後不再召喚，把自己的盤面清空：合一次少一顆，合得掉的都合；合不掉的等分解（60 秒一次）。回傳動作清單。
        暗殺只合在隊友扭曲對到的格：7 點的扭曲被打中什麼都不變，巨石被打中會重抽紅藍（聖劍牌組還有月、雪球也可以，見 SAFE7）。
        沒有特性瞄不準，暗殺全部用分解（分解不會出手）。
        順序：不用回音的合成（一輪最多 MULTI_MOVES 手）→ 小丑複製成一對 → 用回音合 → 分解。後三種等剛合出來的骰子落下、讀穩（CLEAR_WAIT）才做，一次一手。
        有召回次數時合時光會存檔，之後召回把盤面還原，中間做的都白做：所以那一輪只做這一手，等召回過去再繼續。"""
        if all(d[0] == "empty" for d in board.values()):
            if not self.cleared:
                self.cleared = True
                self.log(f"清版完成：自己的盤面空了（停手後 {now - self.stop_at:.0f} 秒）")
            return []
        if usable:
            self.cleared = False
        if now < self.quiet:
            return []
        cfg = self.cfg
        safe = {i for i, d in self.watch.board.items() if d[0] in SAFE7} if self.trait else set()
        save_ok = ev.charges >= 1 or ev.sv_safe           # 次數 0 但快有了：分不清合時光會不會存檔，先不合
        todo = []                                         # (要用回音, 會存檔, 點數, 目的格不是扭曲, 來源, 目的, 標籤, 發數)，小的先做
        for a, b, s, t, k in merge_cands(board, usable, ready):
            if self._banned(now, a, b) or (k == "sv" and not save_ok):
                continue
            tag = "暗殺" if s else "轉移合成（換 SP）" if t else "合併"
            for src, dst in ((a, b), (b, a)):
                if (s and dst not in safe) or (board[src][0] == "joker" and board[dst][0] != "joker"):       # 小丑拖到別種骰子上是複製
                    continue
                todo.append(("echo" in (board[a][0], board[b][0]), k == "sv" and ev.charges >= 1, board[a][1], dst not in safe, src, dst, tag, s))
        todo.sort()
        acts, used = [], set()

        def merge(_echo, saves, pip, _far, src, dst, tag, s):
            used.update((src, dst))
            if not saves:
                self._drag(acts, now, board, src, dst, tag, s)
                return
            self._start_save(acts, now, board, src, dst)
            self.quiet = now + 2 * self.clock.countdown(pip) + 1.5
            self.log(f"清版：合時光（{pip} 點、有召回次數），等召回過去再動")

        for m in todo:
            echo, saves, src, dst = m[0], m[1], m[4], m[5]
            if echo or (saves and acts) or len(acts) >= cfg.MULTI_MOVES:
                break
            if not {src, dst} & used:
                merge(*m)
                if saves:
                    break
        if not acts and now - self.clear_at >= CLEAR_WAIT:
            copies = [(board[j][1], j, x) for j in usable for x in usable                                    # 複製出來的回音要從頭冷卻，不複製
                      if board[j][0] == "joker" and board[x][0] in ("assassin", "timewinder", "metastasis")
                      and board[j][1] == board[x][1] < PIP_MAX and not self._banned(now, j, x)
                      and (board[x][0] != "assassin" or {j, x} & safe) and (board[x][0] != "timewinder" or save_ok)]
            dec = [i for i in usable if not self._banned(now, i, i)]
            if copies:
                _, j, x = min(copies)
                self._drag(acts, now, board, j, x, "小丑複製" + ZHK[board[x][0]], 0)
            elif todo:                                    # 剩下的都要用回音
                merge(*todo[0])
            elif cfg.ENABLE_DECOMPOSE and can_decompose and now >= self.decomp_wait and dec:
                # 小丑、回音跟誰都湊得成對，留到最後；合不掉的暗殺先；再來點數低的
                acts += self._do_decompose(now, board, min(dec, key=lambda i: (
                    board[i][0] in ("joker", "echo"), board[i][0] != "assassin" or i in safe, board[i][1], i)))
        if acts:
            self.clear_at = now
        return acts

    # ---- 存檔 ----
    def _start_save(self, acts, now, board, src, dst):
        """拖時光對（或回音＋時光）存檔：進爆發期，記下這次存檔的起點。"""
        self._drag(acts, now, board, src, dst, "存檔", 0)
        self.clock.save(now, board[src][1])
        self.save_fired, self.save_hits = self.fired, self.ledger.hits
        self.saved_echo = {i: v for i, v in self.echo_seen.items() if i not in (src, dst)}

    def _plan_save(self, now, ev, board, usable, ready, need, prio, h, tw_sum, forced):
        """存檔決策。候選 = 同點時光對 ＋（可用回音，同點時光）；挑 net = W − OMEGA×永久損失 − 0.02×倒數 最大的，再看「等或存」和門檻。
        回傳動作清單（合時光、等一下、整批爆發手順）或 None。"""
        cfg, clock = self.cfg, self.clock
        c = clock.whole_charges()
        cands = save_cands(board, usable, ready)
        if not cands:
            return None
        mu = self._mu_b(need)

        def plan(a, b, pip, rd):
            n = int((clock.countdown(pip) - cfg.SAVE_GAP - cfg.BURST_MARGIN) / cfg.MOVE_SEC)
            n = n if self.quota is None else min(n, self.quota)
            return burst_plan(board, rd - {a, b}, need, max(0, n), cfg, usable - {a, b}, prio, self.trait, mu, h)

        best = None
        for a, b, pip in cands:
            w, mv = plan(a, b, pip, ready)
            net = w - cfg.OMEGA * ev.perm_loss(board, a, b) - 0.02 * clock.countdown(pip)
            if best is None or net > best[0]:
                best = (net, a, b, pip, w, mv)
        _, a, b, pip, w, mv = best
        if not forced:
            left = self._echo_left(now, ready, board)
            if left:
                s_ = tw_sum
                rate = cfg.CD / (1.0 + cfg.CD_PER_PIP * s_ / cfg.CD_TICK)
                v_ref = sum(self.v_hist[-4:]) / len(self.v_hist[-4:]) if self.v_hist else cfg.V_REF0
                t_cap = 0.0 if c >= cfg.CHARGE_MAX else clock.t_next(tw_sum)
                n_empty = sum(1 for d in board.values() if d[0] == "empty")
                best_net = w
                for dl in sorted({5.0, 10.0, 15.0, 20.0} | {float(int(r) + 1) for r in left.values() if r <= 20.0}):
                    rd = ready | {i for i, r in left.items() if r <= dl}
                    w_d = plan(a, b, pip, rd)[0] + cfg.WAIT_FILL * min(n_empty, dl / max(0.5, self.refill_sec))
                    cost_d = cfg.WAIT_COST * dl + (v_ref / rate) * max(0.0, dl - t_cap)
                    best_net = max(best_net, w_d - cost_d)
                if best_net > w + 0.2:
                    return None
            if c >= cfg.CHARGE_MAX:
                ok = w >= max(cfg.SAVE_FULL_MIN, cfg.SAVE_FULL - cfg.SAVE_FULL_DECAY * clock.waited(now))
            elif clock.t_next(tw_sum) <= cfg.LATE_SEC:
                ok = w >= cfg.SAVE_LATE
            else:
                w_all = plan(a, b, pip, ready | set(left))[0]
                ok = w >= cfg.SAVE_EARLY or (w >= cfg.SAVE_EARLY_FRAC * w_all and w >= cfg.SAVE_LATE + 1.0)
            if not ok:
                return None
        # 方向：g 較大的那格當來源（空出來會補新骰），g 較小的當目的格
        src, dst = (a, b) if ev.g[a] >= ev.g[b] else (b, a)
        acts = []
        self._start_save(acts, now, board, src, dst)
        self.saved_w = w
        self.v_hist.append(w)
        mv = [m for m in mv if not self._banned(now, m[0], m[1])]
        if mv:
            acts.append(("wait", cfg.SAVE_GAP))
            for s, d, sh, tag in mv:
                self._drag(acts, now, board, s, d, tag, sh)
        shots = sum(m[2] for m in mv)
        trig = sum(1 for m in mv if m[3].startswith("轉移"))
        self.log(f"存檔#{clock.n_saves}：時光{pip}點、倒數 {clock.countdown(pip):.1f} 秒｜爆發 {len(mv)} 手：暗殺 {shots} 發、"
                 f"轉移 {trig} 次（次數剩 {clock.whole_charges()}）" + ("｜解死結直接存" if forced else ""))
        return acts

    # ---- 爆發 ----
    def _burst_round(self, acts, now, board, fresh, ready, need, prio, h):
        cfg = self.cfg
        n = int((self.clock.expect_at - now - cfg.BURST_MARGIN) / cfg.MOVE_SEC) if self.clock.expect_at else 0
        n = n if self.quota is None else min(n, self.quota)
        if n < 1:
            return
        locked = {x for k in self.pend for x in k}
        usable = {i for i, d in board.items() if is_die(d) and i in fresh and i not in locked}
        _, mv = burst_plan(board, ready, need, n, cfg, usable, prio, self.trait, self._mu_b(need), h)
        for s, d, sh, tag in mv:
            if not self._banned(now, s, d):
                self._drag(acts, now, board, s, d, tag, sh)


# ============================================================ 主迴圈（讀圖與執行動作）============================================================
LOG_KEEP = 30              # logs/daozhuan_*.log 留幾份
RECORD_BLACKBOX = True     # 事件存證／事故前 5 秒回放（blackbox.py）
BLACKBOX_DIR = os.path.join(HERE, "logs")
OFFBATTLE_RECENT = 10.0    # 最近幾秒內還在對戰，掉出對戰畫面才存回放

_WD = None
ERRORS = B.ERRORS
_BB = None


class _NullWatchdog:
    """recover.py 沒有時的空替身，介面跟 recover.Watchdog 一樣。"""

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


def _prune_logs():
    B._prune_files()
    fs = sorted(glob.glob(os.path.join(HERE, "logs", "daozhuan_*.log")), key=os.path.getmtime)
    for f in fs[:-LOG_KEEP]:
        try:
            os.remove(f)
        except OSError:
            pass


def _tee_log():
    """輸出同時存到 logs/daozhuan_日期_時間.log。"""
    if isinstance(sys.stdout, B._Tee):     # 出錯重來時不要再開一份
        return
    d = os.path.join(HERE, "logs")
    os.makedirs(d, exist_ok=True)
    f = open(os.path.join(d, time.strftime("daozhuan_%Y%m%d_%H%M%S.log")), "a", encoding="utf-8")
    sys.stdout = B._Tee(sys.stdout, f)


def _bb():
    global _BB
    if _BB is None or _BB.root != BLACKBOX_DIR:
        _BB = blackbox.BlackBox(BLACKBOX_DIR, enabled=RECORD_BLACKBOX)
    _BB.enabled = RECORD_BLACKBOX
    return _BB


def _bb_info(brain, extra=""):
    s = (f"狀態 {brain.clock.state}｜估計召回次數 {brain.clock.charges:.1f}｜"
         f"特性 {'有' if brain.trait else '無'}｜命中 {brain.ledger.hits}／不符 {brain.ledger.misses}")
    return s + (f"｜{extra}" if extra else "")


def _bb_flush():
    if _BB is not None:
        _BB.flush(3.0)


def show_board(board, ready):
    rows = []
    for r in range(3):
        cells = []
        for col in range(5):
            i = r * 5 + col
            lab = B.label(board[i])
            if board[i][0] == "echo":
                lab += "(可)" if i in ready else "(冷)"
            cells.append(lab.ljust(6, "　"))
        rows.append(" ".join(cells))
    return "\n".join(rows)


def run_actions(acts, board, cfg):
    """把 Brain 的動作送到雷電。回傳動過的格子。"""
    touched = set()
    for a in acts:
        if a[0] == "summon":
            for _ in range(B.SUMMON_TAPS):
                c.tap(*c.SUMMON)
        elif a[0] == "upgrade":
            c.tap(c.UPGRADE_X[B.DICE.index(a[1])], c.UPGRADE_Y)
        elif a[0] == "wait":
            time.sleep(a[1])
        elif a[0] == "drag":
            c.drag_cell(a[1], a[2], cfg.DRAG_MS)
            touched |= {a[1], a[2]}
        elif a[0] == "decompose":
            i = a[1]
            c.swipe(c.COLS_X[i % 5], c.ROWS_Y[i // 5], *c.DECOMPOSE, 300)
            touched.add(i)
    return touched


def act_text(a, board):
    if a[0] == "summon":
        return "召喚"
    if a[0] == "upgrade":
        return f"升級{ZHK.get(a[1], a[1])}"
    if a[0] == "wait":
        return ""
    if a[0] == "drag":
        return f"{B.label(board[a[1]])}（{cell_zh(a[1])}）→{B.label(board[a[2]])}（{cell_zh(a[2])}）{a[3]}" + (f" {a[4]}發" if a[4] else "")
    if a[0] == "decompose":
        return f"分解 {B.label(board[a[1]])}（{cell_zh(a[1])}）"
    return str(a)


def sync_layout(img):
    """依畫面更新盤面座標；有切換時回傳 True。"""
    before = list(c.ROWS_Y)
    if not (c.ROWS_Y == c.ROWS_Y_COOP and B.card_bonus(img) is not None):
        c.set_layout(img)
    return c.ROWS_Y != before


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--seconds", type=float, default=0)
    ap.add_argument("--deck", help="牌組名稱（decks/ 裡的檔名，例如 倒轉殺（有特性））或 .json 路徑")
    ap.add_argument("--practice-sp", action="store_true",
                    help="練習模式測試用：SP 不夠召喚時按左上「SP +10000」")
    ap.add_argument("--fake-partner", action="store_true",
                    help="練習模式沒有隊友盤面：假裝隊友是全 1 點，只拿來測動作")
    args = ap.parse_args(argv)
    if args.deck:
        B.apply_deck(args.deck)
    deck = load_deck(args.deck)
    if deck.get("strategy") != "rewind":
        raise SystemExit(f"牌組 {deck.get('name')} 不是倒轉殺（strategy 要是 rewind）")
    cfg = Cfg.from_deck(deck)
    if B.DICE != deck.get("dice"):        # bot 在被 import 時用的牌組跟這次要跑的不同（例如單獨 import 測試）
        B.apply_deck(args.deck or os.environ.get("RDBOT_DECK") or deck.get("name"))
    if not args.dry:
        _prune_logs()
        _tee_log()
        print("優先權：" + B.tune_priority(), flush=True)
    print(f"牌組：{B.DECK_NAME}（倒轉殺專用主程式）｜特性 {'有' if cfg.TRAIT else '無'}｜隊友牌組 {cfg.PARTNER_DECK}", flush=True)

    clf = Classifier(names=B.DICE)
    p_deck = cfg.PARTNER_DECK
    if "holysword" in (partner_dice(p_deck) or ()):
        p_deck = "巨扭"                      # 聖劍牌組會自己認出來，先當成巨扭
    p_names = partner_dice(p_deck) or ["boulder", "warp", "transfer", "joker", "sword"]
    if "boulder" in p_names and "melody" not in p_names:
        p_names = p_names + ["melody"]      # 隊友可能用旋律版巨扭（版面只差一格紅藍，判斷相同）
    s_names, s_lays, s_zh = sword_decks()
    pr = PartnerReader(Classifier(names=p_names), load_sword=(lambda: Classifier(names=s_names)) if s_names else None)
    for k, v in s_zh.items():
        B.ZH.setdefault(k, v)
    B.COLOR_ZH.setdefault("gold", "金")
    layout = partner_layout(p_deck)
    start = time.time()
    bb = None
    cur = {"img": None}

    def blog(m):
        """Brain 的訊息：印出，並把「估錯」的狀況存證（沒有召回次數、看起來沒有特性、合併沒反應）。"""
        print(stamp(), m, flush=True)
        if bb is not None and cur["img"] is not None:
            for key, code in (("其實沒有召回次數", "falsesave"), ("沒有特性", "notrait"), ("沒反應", "silence")):
                if key in m:
                    bb.event(code, cur["img"], info=_bb_info(brain, m[:160]))

    brain = Brain(cfg, start, layout=layout, log=blog, look=FIRST_LOOK)
    seen, stable = {}, {}
    ready_mem = {}
    last_board = None
    partner, p_fresh, p_at = None, set(), 0.0
    idle = 0
    paused = False
    ticks, health_at = 0, time.time()
    off = 0
    paused_at = 0.0
    layout_init = False
    last_sp = 0.0
    import restart_practice
    global _WD
    if _WD is None and not args.dry:
        _WD = Watchdog(log=lambda m: print(m, flush=True))
    wd = None if args.dry else _WD
    if wd is not None and hasattr(B, "WD"):
        B.WD = wd
    bb = None if args.dry else _bb()
    held = B.HeldGuard()
    last_inb_t = -1e9
    while True:
        try:
            img = c.screencap()
        except (OSError, subprocess.SubprocessError) as e:
            if wd is None or not hasattr(wd, "capture_failed"):
                raise
            wd.capture_failed(e)
            try:
                img = c.screencap()
            except (OSError, subprocess.SubprocessError):
                raise e
        ticks += 1
        cur["img"] = img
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
        busy_state = brain.clock.state != "build"
        if wd is not None:
            rec_before = (getattr(wd, "n_ld", 0), getattr(wd, "n_game", 0), getattr(wd, "n_cap", 0))
            wd.tick(img, inb, defer_slow=busy_state and inb)
            rec_after = (getattr(wd, "n_ld", 0), getattr(wd, "n_game", 0), getattr(wd, "n_cap", 0))
            if rec_after[0] > rec_before[0]:
                B.tune_priority()
            if rec_after != rec_before and bb is not None:
                d = bb.dump("ldrecover", img, info=_bb_info(brain))
                if d:
                    print(stamp(), f"黑盒子：已存事故前 {blackbox.RING_SEC:.0f} 秒回放 → {os.path.relpath(d, HERE)}", flush=True)
        if not args.dry and not busy_state and time.time() - health_at >= B.HEALTH_EVERY:
            health_at = B.health(ticks, health_at, B.ERRORS)
            if wd is not None and not hasattr(B, "WD"):
                print(stamp(), "斷線恢復：" + wd.summary(), flush=True)
            ticks = 0
        off = 0 if (args.dry or inb) else off + 1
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
                if bb is not None and paused_at - last_inb_t <= OFFBATTLE_RECENT and c.ROWS_Y == c.ROWS_Y_COOP:   # 練習模式的選王轉盤不用存
                    d = bb.dump("offbattle", img, info=_bb_info(brain))
                    if d:
                        print(stamp(), f"黑盒子：已存事故前 {blackbox.RING_SEC:.0f} 秒回放 → {os.path.relpath(d, HERE)}", flush=True)
            if not args.dry and B.popup_ok(img):
                c.tap(*B.POPUP_OK)
                print(stamp(), "按掉「通知」對話框（確認）", flush=True)
            if args.seconds and time.time() - start > args.seconds:
                break
            time.sleep(0.4 if time.time() - paused_at < 5.0 else 2.0)
            continue
        if off:
            time.sleep(0.1)
            continue
        if paused:
            print(stamp(), "回到對戰畫面，繼續", flush=True)
            paused = False
            if time.time() - paused_at > 15:      # 停很久 = 換了一場：大腦（召回次數估計）重來
                c.force_layout("practice" if restart_practice.screen_state(img) == "practice" else "coop")
                brain = Brain(cfg, time.time(), layout=layout, log=blog, look=FIRST_LOOK)
                ready_mem.clear()
                last_board = None
                partner = None
            else:
                brain.pend.clear()
            seen.clear()
            stable.clear()
            pr.seen.clear()
            pr.stable.clear()
            if not brain.sword:             # 新的一場（大腦重來）：隊友可能換了牌組，重新認
                pr.reset()
        if sync_layout(img):
            print(f"盤面座標切換 → {c.ROWS_Y}", flush=True)
            seen.clear()
            stable.clear()
        tnow = time.time()
        raw, ready_now = read_own(clf, img)
        board, fresh = B.merge_board_reads(raw, seen, stable, tnow, base=last_board)
        last_board = dict(board)
        for i in range(15):
            if i in fresh:
                if raw[i][0] == "echo":
                    ready_mem[i] = (ready_now.get(i, False), tnow)
                else:
                    ready_mem.pop(i, None)
        ready = {i for i, (ok, t) in ready_mem.items() if ok and board.get(i, ("",))[0] == "echo" and tnow - t < B.UNKNOWN_HOLD}
        p_new = set()                         # 這一輪新讀到的隊友格
        if tnow - p_at >= cfg.PARTNER_EVERY or brain.clock.state == "burst":
            p_at = tnow
            if args.fake_partner:
                partner = {i: ((layout[i] if layout and layout[i] else "boulder"), 1, None) for i in range(15)}
                p_fresh = set(range(15))
            else:
                partner, p_fresh = pr.read(img, tnow, quick=args.dry)
                if pr.sword != brain.sword:
                    brain.set_deck(pr.sword, s_lays, layout)
            p_new = p_fresh
        if args.dry:
            print(show_board(board, ready))
            print("— 隊友盤面 —")
            print(B.show(partner) if partner else "（沒讀到）")
            print(f"金色召回動畫分數 {recall_anim_score(img):.3f}｜召回次數、冷卻進度 {read_charges(img, B.DICE.index('timewinder'))}｜SP {spread.read_sp(img)}、召喚費用 {spread.read_cost(img)}")
            return
        p_stable = {i for i, st in pr.stable.items() if st[1] >= 2} if not args.fake_partner else p_fresh
        now = time.time()
        can_summon = B.summon_ready(img)
        has_empty = any(d[0] == "empty" for d in board.values())
        if (args.practice_sp and has_empty and not can_summon and B.now_sp_ok(img) and time.time() - last_sp > 3):
            c.tap(*B.PRACTICE_SP_BTN)
            last_sp = time.time()
            print(stamp(), "練習補 SP", flush=True)
            c.sleep(0.3)
            img = c.screencap()
            can_summon = B.summon_ready(img)
        anim = recall_anim(img)
        up_ok = {name: B.upgrade_ok(img, B.DICE.index(name)) for name in cfg.UPGRADE if name in B.DICE}
        can_decomp = B.decompose_ready(img)
        sp, cost = (spread.read_sp(img), spread.read_cost(img)) if brain.sword else (None, None)      # 只有殺金劍的存錢用得到
        acts = brain.step(now, board, fresh, stable, ready, partner, can_summon, anim, up_ok=up_ok, sp=sp, cost=cost,
                          partner_stable=p_stable, can_decompose=can_decomp,
                          charge=read_charges(img, B.DICE.index("timewinder")), levels=read_levels(img, B.DICE, cfg.UPGRADE), partner_fresh=p_new)
        if brain.clock.state in ("recall", "silence"):
            seen.clear()            # 召回後盤面整個換掉：舊讀數作廢
            stable.clear()
            ready_mem.clear()
        msgs = []
        if acts:
            touched = run_actions(acts, board, brain.cfg)
            for i in touched:
                seen.pop(i, None)
                stable.pop(i, None)
            msgs = [m for m in (act_text(a, board) for a in acts) if m]
            print(stamp(), "；".join(msgs), flush=True)
        if args.seconds and time.time() - start > args.seconds:
            break
        busy = any(a[0] != "upgrade" for a in acts)
        idle = 0 if busy else idle + 1
        st = brain.clock.state
        if st == "burst":
            time.sleep(0.03)
        elif st in ("recall", "silence"):
            time.sleep(0.1)
        else:
            time.sleep(min(0.6, 0.12 + 0.08 * idle))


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
            wait = 60 if (len(crashes) > 5 or mem) else 5
            print(stamp(), f"出錯（5 分鐘內第 {len(crashes)} 次），{wait} 秒後重新開始"
                  + ("：系統記憶體不足" if mem else ""), flush=True)
            time.sleep(wait)


if __name__ == "__main__":
    run_forever()
