"""搜魂卡魂（複製靈魂 bug，限 2 人以上合作，隊友要留在遊戲裡）。

流程（使用者提供的攻略）：
  1. 「切」3 次：切 = 不關遊戲、短暫離開（按 Home 再叫回來）
  2. 讓要複製的搜魂「改變狀態」拋出靈魂：這裡用分解（拖到召喚鈕下方）移除它
  3. 靈魂拋出後會「向上 → 滯空 → 向下」，在向下時切第 4 次 → 靈魂翻倍
     靈魂會跑到它周圍 3x3 內的其他搜魂身上，所以目標旁邊要有搜魂

時間（2026-12-16 練習模式實測，移除後計時）：
  向上 0.1–0.4 秒、滯空 0.5–0.9 秒、向下約 0.9–1.1 秒、飛向鄰格 1.2–1.5 秒
  Home 鍵送出約 0.15 秒，回到遊戲約 0.4 秒
  → 預設在移除後 0.85 秒送 Home（實際離開約 1.0 秒，落在向下那段）

練習模式只有一個人，不會翻倍，所以時機只能在合作模式實測後微調 CUT_DELAY。

單獨測試（合作對局中，自己挑格子）：
    python -X utf8 soul.py --cell 7 --delay 0.85
"""
import os as _os
_os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")   # 多執行緒時 OpenBLAS 偶爾要不到記憶體而當掉

import argparse
import glob
import os
import time

import numpy as np

import core as c

PKG = "com.percent.royaldice/com.google.firebase.MessagingUnityPlayerActivity"
# 叫回遊戲：用跟「點桌面圖示」一模一樣的意圖（MAIN + LAUNCHER，旗標 NEW_TASK|RESET_TASK_IF_NEEDED）。
# 2026-12-16 原本用 `am start -n` 沒帶這些，每次都跳「網路連線不穩定」、也不會翻倍；使用者的切法是 Home → 點圖示
LAUNCH = ("am start -a android.intent.action.MAIN -c android.intent.category.LAUNCHER "
          f"-f 0x10200000 -n {PKG} >/dev/null 2>&1")
CUT_DELAY = 1.35      # 移除後幾秒送 Home（第 4 次切）：要卡在鄰格「正在吸收」（實測飛到鄰格 1.2–1.5 秒），不是剛飛出
MIN_RECEIVERS = 1     # 被移除的搜魂 3x3 內至少要有幾顆搜魂接靈魂（「兩顆以上搜魂」含被移除那顆）
PRE_CUTS = 3          # 先切幾次
CUT_GAP = 1.0         # 每次切之間等幾秒（回到遊戲後再等）
HOME_LATENCY = 0.15   # Home 指令本身要花的時間（已算進 CUT_DELAY 的換算）


def board_sig(img):
    """盤面區域縮小灰階，用來判斷「回到遊戲了沒」。"""
    g = img[490:740, 80:460].astype(np.float32).mean(2)[::10, ::10].ravel()
    g -= g.mean()
    return g / (np.linalg.norm(g) + 1e-6)


def cut(ref=None, timeout=6.0, out=0.0):
    """切一次：Home →（在桌面停 out 秒）→ 叫回遊戲 → 等畫面回來。回傳花了幾秒。"""
    ref = board_sig(c.screencap_fast()) if ref is None else ref
    t = time.time()
    c.shell("input keyevent KEYCODE_HOME")
    if out > 0:
        time.sleep(out)
    c.shell(LAUNCH)
    while time.time() - t < timeout + out:
        if float(board_sig(c.screencap_fast()) @ ref) > 0.6:
            return time.time() - t
        time.sleep(0.05)
    return None


def soul_neighbors(board, i):
    r, col = divmod(i, 5)
    return [j for j in board if j != i and board[j][0] == "soul"
            and abs(j // 5 - r) <= 1 and abs(j % 5 - col) <= 1]


TPL_SOUL = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates_soul")
DIGIT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "soul_digits")
_DIG = []
_DIG_MAT = [None]     # (chars, mat, widths)
_DIG_MT = [0.0, 0.0]  # (資料夾 mtime, 上次檢查時間)


def _canvas(m, dx=0):
    c = np.zeros((10, 12), np.float32)
    h, w = m.shape
    h, w = min(h, 10), min(w, 10)
    x0 = (12 - w) // 2 + dx
    c[:h, x0:x0 + w] = m[:h, :w]
    c -= c.mean()
    return c.ravel() / (np.linalg.norm(c) + 1e-6)


def _read_digit(m):
    """回傳 (數字字元, 相似度)；左右各容許偏 1 格（切出來的寬度常差 1）。"""
    pack = _DIG_MAT[0]
    if pack is None:
        return (None, -1.0)
    chars, mat, ws = pack
    pen = 0.02 * np.abs(ws - m.shape[1])
    best = (None, -1.0)
    for dx in (-1, 0, 1):
        scores = mat @ _canvas(m, dx) - pen
        j = int(np.argmax(scores))
        sim = float(scores[j])
        if sim > best[1]:
            best = (chars[j], sim)
    return best


def _digit_segments(img, cell):
    """搜魂下方青色魂數（例如 451）切成一個個數字（10 列高的二值圖）。"""
    x, y = c.COLS_X[cell % 5], c.ROWS_Y[cell // 5]
    r = img[y + 16:y + 26, x - 25:x + 25, :3]
    m = (r[:, :, 1] > 170) & (r[:, :, 2] > 170) & (r[:, :, 0] < 160)
    cols = m.sum(0)
    out, s = [], None
    for j, v in enumerate(list(cols) + [0]):
        if v >= 2 and s is None:
            s = j
        if v < 2 and s is not None:
            if j - s >= 3:
                out.append(m[:, s:j])
            s = None
    return out


def soul_count(img, cell, save_unknown=True):
    """讀第 cell 格搜魂的魂數，回傳 (位數, 數值)；位數靠切出來的數字個數（被遮住也大致準），
    數值有任一位認不出來就是 None（那張數字存到 soul_digits/ 等人標）。
    模板在 templates_soul/d<數字>_<來源>.npy（2026-12-16 只有 1 3 4 5 6）。"""
    now = time.time()
    if not _DIG or now - _DIG_MT[1] >= 5.0:   # 每 5 秒查一次資料夾 mtime（補數字不用重開 bot，也不必每輪 stat）
        _DIG_MT[1] = now
        try:
            mt = os.path.getmtime(TPL_SOUL)
        except OSError:
            mt = 0
        if not _DIG or mt != _DIG_MT[0]:
            _DIG.clear()
            _DIG_MT[0] = mt
            for f in sorted(glob.glob(os.path.join(TPL_SOUL, "d*.npy"))):
                m = np.load(f)
                _DIG.append((os.path.basename(f)[1], _canvas(m), m.shape[1]))
            _DIG_MAT[0] = (
                ([ch for ch, _, _ in _DIG],
                 np.stack([t for _, t, _ in _DIG]),
                 np.array([w for _, _, w in _DIG], dtype=np.float32))
                if _DIG else None
            )
    segs = _digit_segments(img, cell)
    if not segs or not _DIG:
        return (len(segs), None)
    # 搜魂骰子的青色花紋會往下伸進數字列，切出來像一個字：跟每個數字都不像（<0.5）就當花紋丟掉
    reads = [(m,) + _read_digit(m) for m in segs]
    reads = [r for r in reads if r[2] >= 0.5]
    if not reads:
        return (0, None)
    s = ""
    for k, (m, ch, sim) in enumerate(reads):
        if sim < 0.7:
            if save_unknown:
                os.makedirs(DIGIT_DIR, exist_ok=True)
                np.save(os.path.join(DIGIT_DIR, time.strftime("u_%H%M%S_") + f"{cell}_{k}.npy"), m)
            return (len(reads), None)
        s += ch
    return (len(reads), int(s))


_LAST_SAVE = [0.0]
_SEEN = {}   # 格 → (位數, 魂數, 時間)：最近一次讀得出來的魂數（準星、特效常常蓋住數字）


def observe(img, board):
    """每輪呼叫：把讀得出來的搜魂魂數記下來，挑目標時用。"""
    now = time.time()
    for i, d in board.items():
        if d[0] != "soul":
            _SEEN.pop(i, None)
            continue
        can_save = now - _LAST_SAVE[0] > 20
        digits, n = soul_count(img, i, save_unknown=can_save)   # 認不出的數字每 20 秒存一張等標註
        if n is None:
            if can_save and digits > 0:
                _LAST_SAVE[0] = now
        else:
            _SEEN[i] = (digits, n, now)


def pick_target(board, img=None, min_receivers=None):
    """挑魂數最高的搜魂（使用者 2026-12-16），周圍 3x3 要有別的搜魂接靈魂。
    先比位數（四位數一定比三位數多），再比數值（讀不到當 -1），同分挑鄰居多的。"""
    need = MIN_RECEIVERS if min_receivers is None else min_receivers
    cand = [i for i, d in board.items() if d[0] == "soul" and len(soul_neighbors(board, i)) >= need]
    if img is None:
        return max(cand, key=lambda i: len(soul_neighbors(board, i)), default=None)
    def key(i):
        digits, n = soul_count(img, i)
        if n is None and i in _SEEN and time.time() - _SEEN[i][2] < 30:
            digits, n = _SEEN[i][:2]          # 這張被蓋住：用 30 秒內讀到的
        return (digits, -1 if n is None else n, len(soul_neighbors(board, i)))
    keys = {i: key(i) for i in cand}
    best = max(cand, key=lambda i: keys[i], default=None)
    # 除錯：記下每顆搜魂讀到的魂數和當時畫面（soul_digits/pick_時間.png）
    try:
        os.makedirs(DIGIT_DIR, exist_ok=True)
        stamp = time.strftime("%H%M%S")
        from PIL import Image
        Image.fromarray(img[:, :, :3]).save(os.path.join(DIGIT_DIR, f"pick_{stamp}.png"))
        with open(os.path.join(DIGIT_DIR, "picks.log"), "a", encoding="utf-8") as f:
            f.write(f"{stamp} 挑格 {best}：" + "，".join(f"格{i}={keys[i][1]}({keys[i][0]}位)" for i in cand) + "\n")
    except OSError:
        pass
    return best


def _cell_feat(img, x, y):
    g = img[y - 22:y + 22, x - 22:x + 22, :3].astype(np.float32).mean(2)
    g -= g.mean()
    return g.ravel() / (np.linalg.norm(g) + 1e-6)


def _popup(img):
    if img.shape[0] < 960:
        return False
    px = img[565:620, 200:340, :3]
    yellow = ((px[:, :, 0] > 230) & (px[:, :, 1] > 150) & (px[:, :, 1] < 200) & (px[:, :, 2] < 80)).mean()
    return yellow > 0.5 and img[400:520, 80:460, :3].mean() > 190


def _counts(cells, tries=6):
    """連抓幾張，讀每格魂數（取讀得到的最大值；準星、靈魂常會遮住數字）。"""
    best = {}
    for _ in range(tries):
        img = c.screencap_fast()
        for i in cells:
            n = soul_count(img, i, save_unknown=False)[1]
            if n is not None:
                best[i] = max(best.get(i, -1), n)
        time.sleep(0.25)
    return best


def _sweep_delay(default, name="delays.txt"):
    """實驗用：soul_digits/<name> 有一串秒數（逗號分隔）就輪流用，沒有就用預設。"""
    p = os.path.join(DIGIT_DIR, name)
    try:
        with open(p, encoding="utf-8") as f:
            ds = [float(x) for x in f.read().replace("\n", ",").split(",") if x.strip()]
    except (OSError, ValueError):
        return default
    if not ds:
        return default
    q = os.path.join(DIGIT_DIR, name + ".n")
    try:
        with open(q, encoding="utf-8") as f:
            k = int(f.read().strip() or 0)
    except (OSError, ValueError):
        k = 0
    with open(q, "w", encoding="utf-8") as f:
        f.write(str(k + 1))
    return ds[k % len(ds)]


def dupe(cell, delay=CUT_DELAY, log=print, board=None):
    """對第 cell 格的搜魂做一次卡魂。回傳 True = 流程跑完、False = 切了回不來而中止、
    "cooldown" = 分解還在冷卻，骰子沒移除。
    有給 board 就量結果：移除前後讀接收搜魂的魂數，寫進 soul_digits/results.log（看有沒有翻倍）。"""
    delay = _sweep_delay(delay)
    out = _sweep_delay(0.0, "outs.txt")       # 第 4 次切在桌面停多久（實驗）
    recv = soul_neighbors(board, cell) if board else []
    pre = _counts([cell] + recv, tries=4) if board else {}
    ref = board_sig(c.screencap_fast())
    for k in range(PRE_CUTS):
        dt = cut(ref)
        if dt is None:
            log(f"卡魂：第 {k + 1} 次切後沒回到遊戲，中止")
            return False
        time.sleep(CUT_GAP)
    x, y = c.COLS_X[cell % 5], c.ROWS_Y[cell // 5]
    before = _cell_feat(c.screencap_fast(), x, y)
    c.swipe(x, y, *c.DECOMPOSE, 150)        # 移除 → 拋出靈魂（shell 會等拖曳做完才回來）
    t0 = time.time()
    # 確認真的分解掉了：骰子還在 = 分解還在冷卻 → 不切第 4 次（白白斷線一次）
    # 視窗擷取只要 ~13 ms，太快會拍到骰子還沒消失的那格 → 先等 0.15 秒（還在 1.35 秒的切出時機之內）
    time.sleep(0.15)
    if float(_cell_feat(c.screencap_fast(), x, y) @ before) > 0.85:
        log(f"卡魂：格 {cell} 沒被分解掉（分解還在冷卻），不切第 4 次")
        return "cooldown"
    time.sleep(max(0.0, delay - HOME_LATENCY - (time.time() - t0)))
    dt = cut(ref, out=out)
    log(f"卡魂：格 {cell} 移除後 {delay:.2f} 秒切第 4 次（桌面停 {out:.1f} 秒），"
        + (f"{dt:.2f} 秒回到遊戲" if dt else "沒回到遊戲！"))
    if board and recv:
        # 等「網路連線不穩定」對話框、按確認、等盤面回來，再讀接收那幾顆的魂數
        t1 = time.time()
        while time.time() - t1 < 25:
            img = c.screencap_fast()
            if _popup(img):
                c.tap(270, 592)
                time.sleep(1.0)
                continue
            if float(board_sig(img) @ ref) > 0.6 and time.time() - t1 > 3:
                break
            time.sleep(0.5)
        time.sleep(1.5)
        post = _counts(recv)
        removed = pre.get(cell)
        gain = sum(post.get(i, 0) - pre.get(i, 0) for i in recv if i in post and i in pre)
        msg = (f"{time.strftime('%H:%M:%S')} delay={delay:.2f} out={out:.1f} 移除格{cell}={removed} "
               + " ".join(f"格{i}:{pre.get(i)}→{post.get(i)}" for i in recv)
               + (f" 增加 {gain}" + (f"（{gain / removed:.2f} 倍）" if removed else "")))
        log("卡魂結果：" + msg)
        try:
            os.makedirs(DIGIT_DIR, exist_ok=True)
            with open(os.path.join(DIGIT_DIR, "results.log"), "a", encoding="utf-8") as f:
                f.write(msg + "\n")
        except OSError:
            pass
    return dt is not None


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--cell", type=int, help="要移除的搜魂格子（0–14）；不填就自動挑")
    ap.add_argument("--delay", type=float, default=CUT_DELAY)
    a = ap.parse_args()
    import restart_practice
    c.force_layout("practice" if restart_practice.screen_state(c.screencap()) == "practice" else "coop")
    cell = a.cell
    if cell is None:
        from vision import Classifier
        img = c.screencap()
        cell = pick_target(Classifier().read_board(img), img)
        if cell is None:
            raise SystemExit("盤上找不到旁邊有搜魂的搜魂")
    dupe(cell, a.delay)
