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

結構：決策全是純函式／純類別（不呼叫 adb、不讀畫面）：target_need、plan_burst、plan_save、plan_build、RecallClock、
ShotLedger、Brain；主迴圈 main() 只負責讀圖與執行動作。重用 bot.py 的盤面合併（merge_board_reads／is_stable）、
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
from vision import Classifier

HERE = c.app_dir()

KINDS = ("assassin", "echo", "joker", "timewinder", "metastasis")
ZHK = {"assassin": "暗殺", "echo": "回音", "joker": "小丑", "timewinder": "時光", "metastasis": "轉移"}
PARTNER_ROWS = [177, 237, 297]      # 合作畫面上方隊友盤面每一行的中心 y（x 跟自己的盤面一樣）
PIP_MAX = 7
JOKER_HELP_AT = 10                  # 隊友放對幾格以後，才幫忙把錯位的小丑打到 7 點（見 helpful_jokers）

# 預設參數；牌組檔的 "rewind": {...} 區塊可以覆蓋（沒列在這裡的鍵會報錯）
DEFAULTS = dict(
    TRAIT=True,               # 暗殺有「目標瞄準」特性（落點 = 合併目的格的對應格）
    PARTNER_DECK="巨扭",       # 隊友牌組：用它的 dice 篩模板、用它的 layout 判斷哪些骰子放對位置
    SEC_PER_PIP=3.0,          # 時光召回倒數：每點幾秒（滿級約 3 秒，未強化約 1 秒）
    SEC_PER_PIP_INIT=1.0,     # 啟動時先假設的每點秒數（保守）；之後用實測「存檔 → 金色動畫」的秒數自動更新
    CD=100.0,                 # 召回次數冷卻
    CD_TICK=10.0,             # 場上時光每幾秒讓冷卻再縮短一次
    CD_PER_PIP=1.6,           # 每次縮短 = 1.6 × 場上時光點數總和
    CHARGE_MAX=2,             # 最多疊幾次
    SAVE_MIN_SHOTS=4,         # 存檔門檻：存檔後盤面預估一輪爆發至少要有幾發有效
    SAVE_PATIENCE=20.0,       # 有次數卻湊不到門檻，等超過這麼久就降為 2 發
    SILENCE_SEC=0.3,          # 金色動畫／鎖鏈消失後再等幾秒（實測鎖鏈本身就是沉默期，整段都有金色）
    SHOT_FLY=1.7,             # 暗殺飛行時間（飛行中的發數要從目標需求扣掉）
    KEEP_ASSASSIN=5,          # 盤滿時暗殺超過這個數才拿去重擲
    KEEP_TIME=2,              # 時光不超過這個數就不當材料
    KEEP_ECHO=2,              # 盤滿時回音超過這個數才合回音對重擲
    UPGRADE=["timewinder", "echo"],   # 升級順序（骰子種類名）
    DRAG_MS=80,               # 拖曳毫秒
    ENABLE_SAVE=True,         # False = 不用時光存檔（模擬比較用：平時有暗殺對就直接打）
    MOVE_SEC=0.15,            # 估計每一手合併要幾秒（拖曳 80 ms ＋ 放開等待；存檔後整批連發、不重讀圖）
    SAVE_GAP=0.08,            # 合時光後等幾秒才開始連發（讓存檔先成立）
    UP_TIME_LEVELS=4,         # 時光升幾次到 MAX（每級每點 +0.5 秒，1 → 3 秒）；升滿前不升別的
    UP_TIME_GIVEUP=40.0,      # 時光這麼久都升不動、別顆卻升得動 → 當它已經 MAX（中途開跑）
    BAN_SEC=4.0,              # 合併沒反應（被沉默？）封鎖該配對幾秒
    STABLE_N=2,               # 合併前兩格要連續幾張讀到同一顆
    STABLE_SEC=0.25,          # 且持續幾秒
    UPGRADE_EVERY=5.0,        # 平時幾秒試一次升級
    ANIM_TIMEOUT=2.5,         # 存檔後超過「預期召回 + 這麼久」都沒金色動畫 → 判定其實沒有次數
    BURST_CUTOFF=0.4,         # 預期召回前這麼久就不再開新的合併
    PARTNER_EVERY=0.3,        # 讀隊友盤面的最短間隔（秒）
    TRAIT_MIN_SAMPLES=8,      # 驗證特性：至少幾發有效樣本才下判斷
    TRAIT_MIN_RATE=0.3,       # 命中率低於這個就判定沒有特性
    REFILL_WINDOW=40.0,       # 用最近幾秒（有空格的時間）量「補一顆骰子要幾秒」
    REFILL_DEFAULT=4.0,       # 還沒量到之前先假設的補骰秒數
    REFILL_CHEAP=2.5,         # 補一顆不到這麼久 = SP 充足：有暗殺對就直接打，不等召回
    SAVE_GAIN=8.0,            # 存檔划算門檻（秒）：有效發數 × 補骰秒數 ≥ 這個才存（召回要沉默幾秒，SP 充足時反而慢）
    HOARD_MAX=9999.0,         # 有次數卻一直湊不到能存的盤面，等超過這麼久就先打
    CLOG_TIME=4,              # 時光塞到這麼多顆就存檔順便清掉
    MULTI_MOVES=3,            # SP 充足時一輪最多幾手養盤合併
    STUCK_CHEAP=0.6,          # 盤滿沒事做多久就解卡（SP 充足時）
    STUCK_SEC=8.0,            # 盤滿沒事做多久就解卡（SP 不足時：等回音冷卻、等召回次數）
    ENABLE_DECOMPOSE=True,    # 盤滿又完全沒事可做時，分解價值最低的骰子（爆發中絕不分解）
    DECOMPOSE_COOLDOWN=60.0,  # 分解冷卻
)


class Cfg:
    """本玩法參數。Cfg() = 預設；Cfg(TRAIT=False) 覆蓋；Cfg.from_deck(deck) 讀牌組檔的 "rewind" 區塊（未知鍵報錯）。"""

    def __init__(self, **kw):
        for k, v in DEFAULTS.items():
            setattr(self, k, copy.deepcopy(v))
        for k, v in kw.items():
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
    cx, cy = c.UPGRADE_X[slot] - 29, 857
    u = np.asarray(img)[cy - 10:cy + 10, cx - 7:cx + 9, :3].astype(np.int16)
    m = ((u[:, :, 0] > 200) & (u[:, :, 1] > 170) & (u[:, :, 2] < 90)).astype(np.float32)
    d = np.abs(t - m).sum(axis=(1, 2))
    k = int(d.argmin())
    if d[k] > 25:
        return None, None
    red = 0
    for j in range(36):              # 數字外圍一圈取樣：紅＝已冷卻的部分
        th = np.deg2rad(j * 10 + 5)
        px = np.asarray(img)[int(round(cy - 9.5 * np.cos(th))), int(round(cx + 9.5 * np.sin(th))), :3].astype(int)
        red += px[0] > 150 and px[1] < 90 and px[2] < 90
    return k, red / 36.0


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
        if raw[i][0] == "echo":
            ready[i] = not echo_cooling(c.crop_cell(img, x, y))
    return raw, ready


class PartnerReader:
    """讀隊友盤面（上方 y=177/237/297）。認不出（unknown）的格沿用最近 6 秒內的讀數（B.UNKNOWN_HOLD）。"""

    def __init__(self, clf, rows=None):
        self.clf = clf
        self.rows = rows or PARTNER_ROWS
        self.seen, self.stable = {}, {}
        self.board = None

    def read(self, img, now):
        raw = read_rows(self.clf, img, self.rows)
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


# ============================================================ 決策（純函式）============================================================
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


def target_need(partner, pending=None, layout=None, jokers=()):
    """隊友每格還差幾點到 7（扣掉飛行中的 pending）；空格／認不出／放錯位置 = 0。
    layout（15 格基本骰子名）有給時只算放對位置的骰子（巨石不分紅藍）；jokers = 例外要打的錯位小丑（helpful_jokers）。"""
    pending = pending or [0] * 15
    out = []
    for i in range(15):
        d = (partner or {}).get(i)
        if d is None or d[0] in ("empty", "unknown", "blocked") or d[1] <= 0:
            out.append(0)
            continue
        if layout is not None and layout[i] != d[0] and i not in jokers:
            out.append(0)
            continue
        out.append(max(0, PIP_MAX - d[1] - pending[i]))
    return out


def target_prio(partner, layout=None):
    """打哪格的優先度：扭曲 > 巨石；同類先把點數高的補到 7（早點完成）。"""
    out = []
    for i in range(15):
        d = (partner or {}).get(i)
        w = 0.0
        if d is not None and d[0] not in ("empty", "unknown", "blocked"):
            w = (2.0 if d[0] == "warp" else 1.0) + d[1] / 10.0
        out.append(w)
    return out


def _eff(shots, dst_need):
    return min(shots, dst_need)


def _pair_edge(board, a, b, need, prio, trait):
    """a、b 兩顆（暗殺／已就緒回音）合併的最佳方向。回傳 (權重, src, dst, 發數) 或 None。"""
    ka, kb = board[a][0], board[b][0]
    if ka == "echo" and kb == "echo":
        return None
    shots = 2 if "echo" in (ka, kb) else 1
    if not trait:
        return (shots * 1000, a, b, shots)
    best = None
    for src, dst in ((a, b), (b, a)):
        if shots > need[dst]:
            continue                   # 不超打：回音＋暗殺打在只差 1 點的格會浪費 1 發
        w = shots * 1000 + need[dst] * 10 + prio[dst]
        if best is None or w > best[0]:
            best = (w, src, dst, shots)
    return best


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


def eff_shots(moves, need, trait=True, cap=None):
    """一組 plan_burst 結果的「有效發數」。有特性：每手 min(發數, 目的格 need)；無特性：總數不超過 cap（預設 need 總和）。"""
    if trait:
        return sum(min(s, need[d]) for _, d, s in moves if s > 0)
    cap = sum(need) if cap is None else cap
    return min(cap, sum(s for _, _, s in moves))


def plan_burst(board, ready, need, cfg, usable=None, prio=None, trait=None, cap=None):
    """爆發規劃：回傳不重疊的 [(src, dst, shots)]，shots=0 是小丑複製（為了湊出下一對）。
    可用配對：回音(ready)＋暗殺同點 = 2 發、暗殺＋暗殺同點 = 1 發。
    有特性：src/dst 方向選到 need 最大的格、不超打（發數 ≤ 目的格 need）、沒有 need 就不打。
    無特性：方向不拘，總發數不超過 cap（預設總 need）。
    usable = 允許動的格（讀得穩、沒被封鎖）；None = 全部。"""
    trait = cfg.TRAIT if trait is None else trait
    prio = prio or [0.0] * 15
    cls = {}
    for i, d in board.items():
        if not is_die(d) or d[0] not in ("assassin", "echo") or d[1] >= PIP_MAX:
            continue
        if usable is not None and i not in usable:
            continue
        if d[0] == "echo" and i not in ready:
            continue
        cls.setdefault(d[1], []).append(i)
    moves = []
    for pip, nodes in cls.items():
        edges = {}
        for x in range(len(nodes)):
            for y in range(x + 1, len(nodes)):
                e = _pair_edge(board, nodes[x], nodes[y], need, prio, trait)
                if e is not None:
                    edges[(x, y)] = e
        moves += [(src, dst, sh, w) for (w, src, dst, sh) in _match(nodes, edges)]
    if not trait:
        total = sum(need) if cap is None else cap
        moves.sort(key=lambda m: -m[2])
        kept, left, dropped = [], total, []
        for m in moves:
            if m[2] <= left:
                kept.append(m)
                left -= m[2]
            else:
                dropped.append(m)
        if left > 0:          # 剩的額度用 1 發的暗殺對補（回音對拆不開，略過）
            for m in dropped:
                if m[2] == 1 and left > 0:
                    kept.append(m)
                    left -= 1
        moves = kept
    moves = [(s, d, sh) for s, d, sh, _ in sorted(moves, key=lambda m: -m[3])]
    taken = {x for m in moves for x in m[:2]}
    # 小丑複製同點暗殺：讓小丑那格變暗殺，湊出下一對（小丑格 need>0，或複製後真的能跟某顆湊成有效的一對）
    for j, d in sorted(board.items()):
        if not is_die(d) or d[0] != "joker" or j in taken or (usable is not None and j not in usable):
            continue
        pj = d[1]
        best = None
        for a, da in board.items():
            if a in taken or not is_die(da) or da[0] != "assassin" or da[1] != pj or pj >= PIP_MAX:
                continue
            if usable is not None and a not in usable:
                continue
            for q, dq in board.items():
                if q in (a, j) or q in taken or not is_die(dq) or dq[1] != pj or pj >= PIP_MAX:
                    continue
                if dq[0] not in ("assassin", "echo") or (dq[0] == "echo" and q not in ready):
                    continue
                if usable is not None and q not in usable:
                    continue
                fake = dict(board)
                fake[j] = ("assassin", pj, None)
                e = _pair_edge(fake, j, q, need, prio, trait)
                if e is not None and (best is None or e[0] > best[0]):
                    best = (e[0], j, a)
        if best is not None:
            moves.append((best[1], best[2], 0))
            taken |= {best[1], best[2]}
    return moves


def plan_extra(board, ready, usable=None, taken=()):
    """爆發快結束時順便合：轉移＋轉移、回音(ready)＋轉移（同點）。召回會還原，白賺 SP。回傳 [(src, dst, 0)]。"""
    out, taken = [], set(taken)
    cands = [i for i, d in sorted(board.items())
             if is_die(d) and d[0] in ("metastasis", "echo") and d[1] < PIP_MAX and i not in taken
             and (usable is None or i in usable) and (d[0] != "echo" or i in ready)]
    for x, a in enumerate(cands):
        if a in taken:
            continue
        for b in cands[x + 1:]:
            if b in taken or board[a][1] != board[b][1]:
                continue
            if {board[a][0], board[b][0]} <= {"metastasis"} or {board[a][0], board[b][0]} == {"metastasis", "echo"}:
                out.append((a, b, 0))
                taken |= {a, b}
                break
    return out


def time_pairs(board, usable=None):
    """同點（<7）的時光對 [(a, b, pip)]。"""
    cells = {}
    for i, d in board.items():
        if is_die(d) and d[0] == "timewinder" and d[1] < PIP_MAX and (usable is None or i in usable):
            cells.setdefault(d[1], []).append(i)
    return [(v[x], v[y], p) for p, v in sorted(cells.items()) for x in range(len(v)) for y in range(x + 1, len(v))]


def plan_save(board, ready, need, charges, waited, cfg, usable=None, prio=None, sec_per_pip=None, trait=None, min_shots=None):
    """存檔決策：回傳 (src, dst, V, pip, 手數) 或 None。
    需要 charges≥1、時光同點一對；以「合掉那對之後的盤面」算 plan_burst 有效發數 V，V ≥ 門檻才存
    （門檻 SAVE_MIN_SHOTS，等超過 SAVE_PATIENCE 秒降為 2）。挑「點數最低但倒數秒數夠打完（手數×MOVE_SEC＋1）」的那對，
    不夠就挑點數最高的。dst 選 need 最低的格（時光合出的隨機骰放哪都行，別佔用好的暗殺格）。
    min_shots 有給時蓋掉門檻（盤滿卡死時 0 發也存：召回後盤面停在合併後的狀態，等於免費重擲）。"""
    if charges < 1 or sum(need) <= 0:
        return None
    trait = cfg.TRAIT if trait is None else trait
    spp = sec_per_pip if sec_per_pip else cfg.SEC_PER_PIP_INIT
    thr = (2 if waited > cfg.SAVE_PATIENCE else cfg.SAVE_MIN_SHOTS) if min_shots is None else min_shots
    thr = max(1, min(thr, sum(need))) if min_shots is None else thr      # 只剩幾點就別要求 4 發
    cands = []
    for a, b, pip in time_pairs(board, usable):
        after = {i: d for i, d in board.items() if i not in (a, b)}
        moves = plan_burst(after, ready, need, cfg, usable=None, prio=prio, trait=trait)
        v = eff_shots(moves, need, trait)
        if v >= thr:
            dst, src = (a, b) if need[a] <= need[b] else (b, a)
            cands.append((pip, v, src, dst, len(moves)))
    if not cands:
        return None
    enough = [x for x in cands if spp * x[0] >= x[4] * cfg.MOVE_SEC + 0.4]
    if enough:
        pip, v, src, dst, n = min(enough, key=lambda x: (x[0], -x[1]))
    else:
        pip, v, src, dst, n = max(cands, key=lambda x: (x[0], x[1]))
    return (src, dst, v, pip, n)


def _first_pair(board, usable, kinds, ready, need=None, cfg=None, prio=None, trait=True, effective=False):
    """找第一組同點（<7）、種類在 kinds 內的可合併配對。effective=True 時只要暗殺對且（有特性）目的格 need>0。"""
    cells = {}
    for i, d in sorted(board.items()):
        if (is_die(d) and d[0] in kinds and d[1] < PIP_MAX and i in usable
                and (d[0] != "echo" or i in ready)):
            cells.setdefault(d[1], []).append(i)
    best = None
    for pip, v in cells.items():
        for x in range(len(v)):
            for y in range(x + 1, len(v)):
                a, b = v[x], v[y]
                if effective and need is not None:
                    e = _pair_edge(board, a, b, need, prio or [0.0] * 15, trait)
                    if e is None:
                        continue
                    cand = (e[0], e[1], e[2])
                else:
                    cand = (0, a, b)
                if best is None or cand[0] > best[0]:
                    best = cand
    return best


def plan_build(board, ready, need, charges, full, can_summon, cfg, usable=None, prio=None, trait=None, free=False):
    """養盤：回傳 (src, dst, 原因) 或 None。優先序：
    (a) 沒有時光對時，小丑複製同點時光湊對；(b) 盤滿或 SP 不足時 轉移＋轉移；(c) 小丑複製同點暗殺
    （有特性時小丑所在格 need>0 優先）；(d) 盤滿重擲：暗殺數 > KEEP_ASSASSIN 時合暗殺（照 need 選方向、立即有效）、
    多餘回音對。時光絕不在這裡合（合時光 = 存檔，只由 plan_save 決定；召回次數是估的，估錯會在不知情時開始倒數）。
    全隊友已滿 7（總 need = 0）：什麼都不合，只維持盤面。"""
    if sum(need) <= 0:
        return None
    trait = cfg.TRAIT if trait is None else trait
    prio = prio or [0.0] * 15
    usable = set(board) if usable is None else set(usable)
    dice = {i: d for i, d in board.items() if is_die(d)}
    jokers = [i for i, d in sorted(dice.items()) if d[0] == "joker" and i in usable]
    # (a) 小丑複製時光湊對
    if not free and not time_pairs(board) and jokers:
        for t, d in sorted(dice.items()):
            if d[0] == "timewinder" and t in usable and d[1] < PIP_MAX and any(dice[j][1] == d[1] for j in jokers):
                j = next(j for j in jokers if dice[j][1] == d[1])
                return (j, t, "小丑複製時光")
    # (b) 轉移對換 SP
    if full or not can_summon:
        e = _first_pair(board, usable, ("metastasis",), ready)
        if e:
            return (e[1], e[2], "轉移合成（換 SP）")
    # (c) 小丑複製暗殺
    order = sorted(jokers, key=lambda j: (-(need[j] > 0) if trait else 0, j))
    for j in order:
        pj = dice[j][1]
        if pj >= PIP_MAX:
            continue
        best = None
        for a, d in dice.items():
            if d[0] == "assassin" and d[1] == pj and a in usable:
                mates = sum(1 for q, dq in dice.items()
                            if q not in (a, j) and dq[1] == pj and (dq[0] == "assassin" or (dq[0] == "echo" and q in ready)))
                if best is None or mates > best[0]:
                    best = (mates, a)
        if best is not None and (best[0] > 0 or (trait and need[j] > 0)):
            return (j, best[1], "小丑複製暗殺")
    # (d) 盤滿重擲
    if full:
        n_a = sum(1 for d in dice.values() if d[0] == "assassin")
        if n_a > cfg.KEEP_ASSASSIN:
            e = _first_pair(board, usable, ("assassin",), ready, need, cfg, prio, trait, effective=True)
            if e:
                return (e[1], e[2], "合暗殺重擲")
        n_e = sum(1 for i, d in dice.items() if d[0] == "echo" and i in ready)
        if n_e > cfg.KEEP_ECHO:
            e = _first_pair(board, usable, ("echo",), ready)
            if e:
                return (e[1], e[2], "合回音重擲")
        # (e) 盤滿又沒事做（沒有時光對、暗殺不超過保留數）：照價值由低到高合掉同點對，免得整盤卡死；
        # 沒有 need 的暗殺對不合（會白打 1 發）→ 真的卡死就靠分解
        for kinds, why in ((("joker",), "合小丑重擲"), (("metastasis",), "合轉移重擲"), (("echo",), "合回音重擲"),
                           (("assassin",), "合暗殺重擲"), (("timewinder",), "合時光重擲")):
            if kinds == ("timewinder",) and cfg.ENABLE_SAVE and not (free and charges < 1):
                continue            # 要用召回時，合時光只由 plan_save 決定；不用召回（模擬比較）才把時光當一般材料
            eff = (why == "合暗殺重擲")
            e = _first_pair(board, usable, kinds, ready, need, cfg, prio, trait, effective=eff)
            if e:
                return (e[1], e[2], why)
    return None


def plan_unstick(board, ready, need, usable, trait=True):
    """盤滿又沒事做：找一手能騰出空格的合併（卡著不動 = 完全沒產出，比任何一手都差）。回傳 (src, dst, 原因, 時光點數或 0)。
    順序：時光對（有次數就等於存檔）→ 小丑複製成能湊對的骰子 → 回音對 → 回音＋轉移／時光以外的同點骰。
    → 暗殺對（對方用不到也合，換新骰）。"""
    dice = {i: d for i, d in board.items() if is_die(d) and i in usable}
    tp = time_pairs(board, usable)
    if tp:
        a, b, pip = min(tp, key=lambda x: x[2])
        return (a, b, "合時光解卡", pip)
    for j, d in sorted(dice.items()):
        if d[0] != "joker":
            continue
        for k in ("metastasis", "timewinder", "echo"):
            for t, dt in sorted(dice.items()):
                if dt[0] == k and dt[1] == d[1] and dt[1] < PIP_MAX:
                    return (j, t, "小丑湊對解卡", 0)
    ok = [i for i, d in sorted(dice.items()) if d[1] < PIP_MAX and (d[0] != "echo" or i in ready)]
    for kinds in (("echo",), ("metastasis",), ("joker",)):
        for a in ok:
            if board[a][0] != "echo":
                continue
            for b in ok:
                if b != a and board[b][0] in kinds and board[b][1] == board[a][1]:
                    return (a, b, "回音解卡", 0)
    # 最後手段：暗殺對打在已滿的格（頂多沒效果），換一顆新骰子；不然只差一兩點、湊不到位置時會整盤卡死
    for a in ok:
        for b in ok:
            if b != a and board[a][0] == board[b][0] == "assassin" and board[a][1] == board[b][1]:
                return (a, b, "暗殺重骰解卡", 0)
    return None


def plan_decompose(board, ready, usable=None, need=None):
    """盤滿又完全沒合併可做：分解價值最低的骰子（轉移 < 小丑 < 回音 < 暗殺 < 時光；同種先分解點數高的）。回傳格或 None。"""
    order = {"metastasis": 0, "joker": 1, "echo": 2, "assassin": 3, "timewinder": 4}
    best = None
    for i, d in board.items():
        if is_die(d) and (usable is None or i in usable):
            # 對方還缺點數的那格，自己這邊卻擺著合不動的骰子 → 優先清掉（特性的落點就是這格）
            block = need is not None and need[i] > 0 and not any(
                q != i and is_die(e) and e[1] == d[1] and (e[0] == d[0] or "echo" in (e[0], d[0])) for q, e in board.items())
            k = (0 if block else 1, order[d[0]], -d[1])
            if best is None or k < best[0]:
                best = (k, i)
    return None if best is None else best[1]


# ============================================================ 召回時鐘 ============================================================
class RecallClock:
    """估算召回次數、記錄存檔時間與預期召回時間，並追蹤狀態 build → burst → recall → silence → build。
    次數：開局 0；CD 秒冷卻（場上時光每 CD_TICK 秒再減 CD_PER_PIP × 時光點數總和）；最多 CHARGE_MAX 次。"""

    def __init__(self, cfg, now=0.0, log=None):
        self.cfg = cfg
        self.log = log or (lambda m: None)
        self.state = "build"
        self.charges = 0.0
        self.cd_left = cfg.CD
        self.last = now
        self.tick_acc = 0.0
        self.sec_per_pip = cfg.SEC_PER_PIP_INIT
        self.saved_at = None
        self.expect_at = None
        self.save_pip = 0
        self.timeout_at = None
        self.save_charge_before = 0.0
        self.silence_until = 0.0
        self.ready_since = None
        self.measured = []
        self.n_saves = self.n_false = self.n_recalls = 0
        self.near = False

    def whole_charges(self):
        return int(self.charges + 1e-9)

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
                    spp = min(3.5, max(0.8, dur / self.save_pip))
                    self.measured.append(spp)
                    self.sec_per_pip = spp
                    self.log(f"召回動畫出現：存檔後 {dur:.1f} 秒（{self.save_pip} 點 → 每點 {spp:.2f} 秒）")
                else:
                    self.log("出現召回動畫（不在爆發期）")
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
                self.log("召回完成，回到養盤")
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
        self.near = n < 1 and frac is not None and frac > 0.93     # 下一次快好了：這時合時光可能剛好觸發召回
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
        self.expect_at = now + self.sec_per_pip * pip
        # 還沒實測過每點幾秒時（預設 1.0 很保守），逾時判斷用「可能的最慢值」，免得第一次存檔就被誤判成沒次數
        spp_slow = self.sec_per_pip if self.measured else max(self.sec_per_pip, self.cfg.SEC_PER_PIP)
        self.timeout_at = now + spp_slow * pip + self.cfg.ANIM_TIMEOUT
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
    那格中途換了一顆、或一直讀不清楚 → 不算。樣本夠多且命中率過低 = 看起來沒有特性。"""
    FLY_MIN, JUDGE = 0.7, 3.5    # 出手後最快幾秒升點；最慢幾秒內一定讀得到（飛行 ≤1.7 秒＋盤面讀穩 ≤1 秒＋餘裕）

    def __init__(self, cfg):
        self.cfg = cfg
        self.shots = []          # dict(dst, t, done, void)
        self.known = {}          # 格 → (種類, 點數, 最後讀穩的時間)；這次沒讀穩就沿用上次的，升點那幾張剛好讀不清楚才不會漏算
        self.hits = 0
        self.misses = 0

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
            s["done"] = True
            _, p, seen = self.known[s["dst"]]
            if p < PIP_MAX and seen - s["t"] >= self.cfg.SHOT_FLY:      # 已經 7 點的打了也不會升，不算落空
                self.misses += 1
        self.shots = [s for s in self.shots if now - s["t"] < 6.0]

    def trait_ok(self):
        n = self.hits + self.misses
        return not (n >= self.cfg.TRAIT_MIN_SAMPLES and self.hits / n < self.cfg.TRAIT_MIN_RATE)


# ============================================================ 大腦 ============================================================
class Brain:
    """把「這張圖讀到的狀態」變成動作清單。純邏輯，不碰 adb。動作：
    ("summon",)、("upgrade", 骰子種類名)、("drag", src, dst, 原因, 發數)。"""

    def __init__(self, cfg=None, now=0.0, layout=None, log=None):
        self.cfg = cfg or Cfg()
        self.layout = layout
        self.logs = []
        self._log_fn = log
        self.clock = RecallClock(self.cfg, now, log=self.log)
        self.ledger = ShotLedger(self.cfg)
        self.trait = self.cfg.TRAIT
        self.pend = {}                # (a, b) → dict(da, db, t, tag, shots)
        self.bans = {}                # (a, b) → 封鎖到什麼時候
        self.last_upgrade = now
        self.up_i = 0
        self.fired = 0                # 累計發出的暗殺
        self.decomp_wait = 0.0
        self.moves_done = 0
        self.refill = []              # (時間, 這輪有空格的秒數, 補進幾顆)
        self.refill_sec = self.cfg.REFILL_DEFAULT
        self.empty_prev = None        # (時間, 上一輪的空格)
        self.stuck_since = None       # 盤滿又沒事做從什麼時候開始
        self.up_time = 0              # 時光已升幾級
        self.up_time_blocked = None   # 從什麼時候開始「時光升不動、別顆升得動」

    def log(self, msg):
        self.logs.append(msg)
        if self._log_fn:
            self._log_fn(msg)

    def pop_logs(self):
        out, self.logs = self.logs, []
        return out

    # ---- 內部 ----
    def _usable(self, now, board, fresh, stable):
        locked = {x for k in self.pend for x in k}
        out = set()
        for i, d in board.items():
            if not is_die(d) or i in locked:
                continue
            if B.is_stable(stable, board, fresh, i, now, self.cfg.STABLE_N, self.cfg.STABLE_SEC):
                out.add(i)
        return out

    def _banned(self, now, a, b):
        return self.bans.get((a, b), 0) > now or self.bans.get((b, a), 0) > now

    def _check_pending(self, now, board, fresh):
        for key, p in list(self.pend.items()):
            a, b = key
            if (a in fresh and board.get(a) != p["da"]) or (b in fresh and board.get(b) != p["db"]):
                del self.pend[key]
                self.moves_done += 1
                continue
            if now - p["t"] > 1.0 and (a in fresh or b in fresh):
                del self.pend[key]
                self.bans[key] = now + self.cfg.BAN_SEC
                self.log(f"{cell_zh(a)}→{cell_zh(b)} {p['tag']}沒反應，封鎖 {self.cfg.BAN_SEC:.0f} 秒")
                if p["shots"] > 0:
                    self.ledger.remove(b, p["t"], p["shots"])
                    self.fired -= p["shots"]
                if p["tag"] == "存檔":
                    self.clock.cancel_save()

    def _drag(self, acts, now, board, a, b, tag, shots):
        acts.append(("drag", a, b, tag, shots))
        self.pend[(a, b)] = dict(da=board[a], db=board[b], t=now, tag=tag, shots=shots)
        if shots > 0:
            self.ledger.add(b, shots, now)
            self.fired += shots

    def _ban_filter(self, now, moves):
        return [m for m in moves if not self._banned(now, m[0], m[1])]

    def _update_refill(self, now, board, fresh):
        """量補一顆骰子要幾秒：空格變成骰子 = 補進一顆（合併結果出現在目的格，本來就不是空格，不會誤算）。"""
        t0, e0 = self.empty_prev if self.empty_prev is not None else (now, set())
        born = {i for i in e0 if i in fresh and is_die(board.get(i))}
        if e0 and now - t0 < 2.0:
            self.refill.append((now, now - t0, len(born)))
        # 骰子落下的動畫那幾張會認不出來 → 空格要一直記到真的看到骰子為止，不然會少算補進的顆數、誤判成 SP 不足
        empty = (e0 - born) | {i for i, d in board.items() if d[0] == "empty"}
        self.empty_prev = (now, empty)
        self.refill = [x for x in self.refill if now - x[0] <= self.cfg.REFILL_WINDOW]
        sec, n = sum(x[1] for x in self.refill), sum(x[2] for x in self.refill)
        if n >= 2 or sec > 6.0:
            self.refill_sec = min(30.0, sec / max(1, n))

    def _burn_budget(self, now, n_empty, tw_sum):
        """現在可以直接合掉幾對暗殺（每對少 1 顆）：下次召回好之前補得滿才打；SP 充足就不限。"""
        cfg, g = self.cfg, self.refill_sec
        if not cfg.ENABLE_SAVE or g <= cfg.REFILL_CHEAP:
            return 99
        if self.clock.whole_charges() >= 1:
            return 1 if self.clock.waited(now) > cfg.HOARD_MAX else 0
        t_next = max(0.0, self.clock.cd_left) / (1.0 + cfg.CD_PER_PIP * tw_sum / cfg.CD_TICK)
        return max(0, int(t_next / g) - n_empty)

    # ---- 每輪 ----
    def step(self, now, board, fresh, stable, ready, partner, can_summon, anim, up_ok=None, partner_stable=None,
             can_decompose=False, charge=(None, None)):
        """board：自己盤面 {格: (名, 點, 色)}；fresh：這張圖真的讀到的格；stable：bot.merge_board_reads 的連續讀數；
        ready：可用的回音格集合；partner：隊友盤面或 None；can_summon：召喚鈕亮；anim：金色召回動畫；
        up_ok：{骰子種類名: 升級鈕可按}。回傳動作清單。"""
        cfg = self.cfg
        acts = []
        tw_sum = sum(d[1] for d in board.values() if is_die(d) and d[0] == "timewinder")
        state = self.clock.update(now, tw_sum, anim)
        self.clock.sync(*charge)
        if state in ("recall", "silence"):
            self.pend.clear()       # 召回會把合掉的骰子還原：不能當成「拖了沒反應」去封鎖配對、扣回發數
        self._check_pending(now, board, fresh)
        if partner is not None:
            ps = {i: d[:2] for i, d in partner.items() if d[0] not in ("empty", "unknown", "blocked")
                  and (partner_stable is None or i in partner_stable)}
            self.ledger.observe(now, ps)
            if self.trait and not self.ledger.trait_ok():
                self.trait = False
                self.log(f"警告：看起來沒有特性（{self.ledger.hits + self.ledger.misses} 發有效樣本、命中 "
                         f"{self.ledger.hits}），改用無特性打法")
        if state in ("recall", "silence"):
            return acts
        if partner is None:
            need, prio, cap = [0] * 15, [0.0] * 15, None
        elif self.trait:
            need = target_need(partner, self.ledger.pending(now), self.layout, helpful_jokers(partner, self.layout))
            prio, cap = target_prio(partner, self.layout), None
        else:
            need = target_need(partner, None, self.layout)
            prio = target_prio(partner, self.layout)
            cap = max(0, sum(need) - self.ledger.pending_total(now))
        usable = self._usable(now, board, fresh, stable)
        ban_cells = set()
        for (a, b), t in self.bans.items():
            if t > now:
                ban_cells |= {a, b}
        has_empty = any(d[0] == "empty" for d in board.values())
        full = not has_empty
        self._update_refill(now, board, fresh)
        if state == "burst":
            self._burst(acts, now, board, ready, need, usable, prio, cap)
            return acts
        # ---- build ----
        if has_empty and can_summon:
            acts.append(("summon",))
        if sum(need) > 0:
            n_tw = sum(1 for d in board.values() if is_die(d) and d[0] == "timewinder")
            cheap = self.refill_sec <= cfg.REFILL_CHEAP
            if cfg.ENABLE_SAVE and self.clock.whole_charges() >= 1:
                sv = plan_save(board, ready, need, self.clock.whole_charges(), self.clock.waited(now), cfg,
                               usable=usable - ban_cells, prio=prio, sec_per_pip=self.clock.sec_per_pip, trait=self.trait)
                if sv and sv[2] * self.refill_sec < cfg.SAVE_GAIN and n_tw < cfg.CLOG_TIME:
                    sv = None           # 補骰很快：直接打比等召回沉默划算
                if sv and not self._banned(now, sv[0], sv[1]):
                    src, dst, v, pip, n = sv
                    self.log(f"存檔：{cell_zh(src)}→{cell_zh(dst)} 時光{pip}點，預估爆發 {v} 發有效（{n} 手），"
                             f"倒數約 {self.clock.sec_per_pip * pip:.1f} 秒")
                    self._drag(acts, now, board, src, dst, "存檔", 0)
                    self.clock.save(now, pip)
                    # 存檔後整批連發：盤面已知，不等重新讀圖（未升級時 1 點只有 1 秒）
                    after = {i: d for i, d in board.items() if i not in (src, dst)}
                    n_max = max(1, int((self.clock.sec_per_pip * pip - cfg.SAVE_GAP - 0.1) / cfg.MOVE_SEC))
                    mv = plan_burst(after, ready, need, cfg, usable=usable - ban_cells - {src, dst}, prio=prio,
                                    trait=self.trait, cap=cap)
                    mv = [m for m in self._ban_filter(now, mv) if m[2] > 0][:n_max]
                    if mv:
                        acts.append(("wait", cfg.SAVE_GAP))
                        for s, d, sh in mv:
                            self._drag(acts, now, board, s, d, "暗殺", sh)
                    return acts
            budget = self._burn_budget(now, sum(1 for d in board.values() if d[0] == "empty"), tw_sum)
            if budget > 0:
                mv = plan_burst(board, ready, need, cfg, usable=usable - ban_cells, prio=prio, trait=self.trait, cap=cap)
                mv = self._ban_filter(now, mv)[:budget]
                if mv:
                    for s, d, sh in mv:
                        self._drag(acts, now, board, s, d, "暗殺" if sh else "小丑複製暗殺", sh)
                    return acts
            mv = plan_build(board, ready, need, self.clock.charges, full, can_summon, cfg,
                            usable=usable - ban_cells, prio=prio, trait=self.trait, free=cheap and cfg.ENABLE_SAVE and not self.clock.near)
            if mv is not None and self._banned(now, mv[0], mv[1]):
                mv = None
            if mv is not None or not full:
                self.stuck_since = None
            elif self.stuck_since is None:
                self.stuck_since = now
            elif now - self.stuck_since >= (cfg.STUCK_CHEAP if cheap else cfg.STUCK_SEC):
                self.stuck_since = None
                un = plan_unstick(board, ready, need, usable - ban_cells, self.trait)
                if un and not self._banned(now, un[0], un[1]):
                    src, dst, why, pip = un
                    if pip and cfg.ENABLE_SAVE and self.clock.whole_charges() >= 1:
                        self.log(f"盤滿卡住：{cell_zh(src)}→{cell_zh(dst)} 合時光{pip}點解卡（順便召回）")
                        self._drag(acts, now, board, src, dst, "存檔", 0)
                        self.clock.save(now, pip)
                    else:
                        self._drag(acts, now, board, src, dst, why, 0)
                    return acts
                if cfg.ENABLE_DECOMPOSE and can_decompose and now >= self.decomp_wait:
                    v = plan_decompose(board, ready, usable - ban_cells, need if self.trait else None)
                    if v is not None:
                        self.decomp_wait = now + cfg.DECOMPOSE_COOLDOWN
                        self.log(f"盤滿卡死：分解 {ZHK[board[v][0]]}{board[v][1]}（{cell_zh(v)}）")
                        acts.append(("decompose", v))
                        self.pend[(v, v)] = dict(da=board[v], db=board[v], t=now, tag="分解", shots=0)
                        return acts
            if mv and not self._banned(now, mv[0], mv[1]):
                src, dst, why = mv
                shots = 0
                if why == "合暗殺重擲" and is_die(board.get(dst)) and board[dst][0] == "assassin":
                    shots = 1
                self._drag(acts, now, board, src, dst, why, shots)
                used = {src, dst}
                while cheap and len(used) < 2 * cfg.MULTI_MOVES:      # SP 充足：一輪多做幾手互不重疊的合併
                    left = usable - ban_cells - used
                    rest = {i: d for i, d in board.items() if i not in used}
                    need2 = [n - (shots if i == dst else 0) for i, n in enumerate(need)]
                    mv = plan_build(rest, ready, need2, self.clock.charges, full, can_summon, cfg, usable=left, prio=prio,
                                    trait=self.trait, free=cfg.ENABLE_SAVE and not self.clock.near)
                    if not mv or self._banned(now, mv[0], mv[1]) or mv[2].startswith("小丑"):
                        break
                    src, dst, why = mv
                    need, shots = need2, 1 if why == "合暗殺重擲" and board[dst][0] == "assassin" else 0
                    self._drag(acts, now, board, src, dst, why, shots)
                    used |= {src, dst}
                return acts
        n_empty = sum(1 for d in board.values() if d[0] == "empty")
        if up_ok is not None and n_empty <= 1 and now - self.last_upgrade >= cfg.UPGRADE_EVERY and cfg.UPGRADE:
            k = self._pick_upgrade(now, up_ok)
            if k:
                self.last_upgrade = now
                acts.append(("upgrade", k))
                if k == "timewinder":
                    self.up_time += 1
                    self.clock.sec_per_pip = min(3.0, self.clock.sec_per_pip + 0.5)
        return acts

    def _pick_upgrade(self, now, up_ok):
        """時光先升滿（每級倒數多 0.5 秒／點，爆發能打更多手），之後才照 UPGRADE 順序升別的。"""
        others = [k for k in self.cfg.UPGRADE if k != "timewinder"]
        if "timewinder" in self.cfg.UPGRADE and self.up_time < self.cfg.UP_TIME_LEVELS:
            if up_ok.get("timewinder"):
                self.up_time_blocked = None
                return "timewinder"
            if any(up_ok.get(k) for k in others):
                self.up_time_blocked = self.up_time_blocked or now
                if now - self.up_time_blocked >= self.cfg.UP_TIME_GIVEUP:
                    self.up_time = self.cfg.UP_TIME_LEVELS
            return None
        return next((k for k in others if up_ok.get(k)), None)

    def _burst(self, acts, now, board, ready, need, usable, prio, cap):
        cfg = self.cfg
        remaining = (self.clock.expect_at or now) - now
        if not self.clock.measured:
            remaining = max(remaining, 30.0)     # 還沒實測過倒數秒數：不信預估，直接打到動畫出現為止
        if remaining < cfg.BURST_CUTOFF:
            return
        ban_cells = set()
        for (a, b), t in self.bans.items():
            if t > now:
                ban_cells |= {a, b}
        u = usable - ban_cells
        n_max = max(1, int(remaining / cfg.MOVE_SEC))
        moves = plan_burst(board, ready, need, cfg, usable=u, prio=prio, trait=self.trait, cap=cap)
        moves = self._ban_filter(now, moves)
        fire = [m for m in moves if m[2] > 0]
        if not fire or remaining < 2.0:
            taken = {x for m in moves for x in m[:2]}
            moves = moves + [m for m in plan_extra(board, ready, u, taken) if not self._banned(now, m[0], m[1])]
        for s, d, sh in moves[:n_max]:
            tag = "暗殺" if sh else ("小丑複製暗殺" if board[s][0] == "joker" else "轉移合成（換 SP）")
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
        print("省資源：" + B.lower_priority(), flush=True)
    print(f"牌組：{B.DECK_NAME}（倒轉殺專用主程式）｜特性 {'有' if cfg.TRAIT else '無'}｜隊友牌組 {cfg.PARTNER_DECK}", flush=True)

    clf = Classifier(names=B.DICE)
    p_names = partner_dice(cfg.PARTNER_DECK) or ["boulder", "warp", "transfer", "joker", "sword"]
    if "boulder" in p_names and "melody" not in p_names:
        p_names = p_names + ["melody"]      # 隊友可能用旋律版巨扭（版面只差一格紅藍，判斷相同）
    pr = PartnerReader(Classifier(names=p_names))
    layout = partner_layout(cfg.PARTNER_DECK)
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

    brain = Brain(cfg, start, layout=layout, log=blog)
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
                B.lower_priority()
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
                brain = Brain(cfg, time.time(), layout=layout, log=blog)
                ready_mem.clear()
                last_board = None
                partner = None
            else:
                brain.pend.clear()
            seen.clear()
            stable.clear()
            pr.seen.clear()
            pr.stable.clear()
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
        if tnow - p_at >= cfg.PARTNER_EVERY or brain.clock.state == "burst":
            p_at = tnow
            if args.fake_partner:
                partner = {i: ((layout[i] if layout and layout[i] else "boulder"), 1, None) for i in range(15)}
                p_fresh = set(range(15))
            else:
                partner, p_fresh = pr.read(img, tnow)
        if args.dry:
            print(show_board(board, ready))
            print("— 隊友盤面 —")
            print(B.show(partner) if partner else "（沒讀到）")
            print(f"金色召回動畫分數 {recall_anim_score(img):.3f}｜召回次數、冷卻進度 {read_charges(img, B.DICE.index('timewinder'))}")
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
        acts = brain.step(now, board, fresh, stable, ready, partner, can_summon, anim, up_ok=up_ok,
                          partner_stable=p_stable, can_decompose=can_decomp,
                          charge=read_charges(img, B.DICE.index("timewinder")))
        if brain.clock.state in ("recall", "silence"):
            seen.clear()            # 召回後盤面整個換掉：舊讀數作廢
            stable.clear()
            ready_mem.clear()
        msgs = []
        if acts:
            touched = run_actions(acts, board, cfg)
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
