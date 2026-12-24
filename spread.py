"""讀左下「目前 SP」和召喚鈕上的「費用」。讀不準一律回 None：讀錯比沒讀到危險（會以為沒點數而清版面）。

跟 daozhuan.read_charges 一樣用模板逐像素比，模板 templates_boss/sp_digits.npy（打包 exe 後走 c.res_dir）。
模板格式：(N, 17, 14) uint8，前 13 欄是字形，第 14 欄是資料：[種類 0=SP 1=費用, 數字, 字寬]。
"""
import os

import numpy as np

import core as c

SP_Y, SP_X0, SP_X1 = 799, 101, 202          # SP 白字 17 列；101 = 左邊 SP 圖示右緣
SP_CENTER = 146.0                           # SP 數字置中在這裡：少讀一位中心就會偏掉
SP_TOL = 2.0
SP_MAX_D, SP_LEAD = 20.0, 8.0               # 不合的像素數上限、要領先第二名（別的數字）多少
SP_HIDE, SP_HIDE_N = 190, 6                 # 該是暗的地方，亮過這個值的像素超過幾個就當作被蓋住
COST_Y, COST_X0, COST_X1 = 803, 254, 304    # 避開左邊 SP 圖示跟右邊鈕框
COST_CENTER = 277.75
COST_TOL = 1.5
COST_MAX_E, COST_LEAD = 0.11, 0.05          # 每像素平均誤差上限、要領先第二名多少
COST_ADV = (10, 7, 9, 9, 10, 9, 9, 9, 10, 9)    # 每個數字往右佔幾像素（字窗再多 1 像素外框）

_T = []


def templates():
    """回傳 (SP 模板, SP 標籤, 費用模板組, SP 該暗的位置)；檔案不在回 None。"""
    if not _T:
        p = os.path.join(c.res_dir("templates_boss"), "sp_digits.npy")
        out = None
        if os.path.exists(p):
            raw = np.load(p)
            meta, glyph = raw[:, :3, 13].astype(int), raw[:, :, :13].astype(np.float32) / 255
            sp = meta[:, 0] == 0
            k = np.flatnonzero(meta[:, 0] == 1)
            k = k[np.argsort(meta[k, 1], kind="stable")]        # 同一個數字的各種版本排在一起
            digit = meta[k, 1]
            keep = (np.arange(11) < (np.array(COST_ADV)[digit] + 1)[:, None]).astype(np.float32)
            cost = (glyph[k][:, :, :11] * keep[:, None, :], keep[:, None, :], 17 * keep.sum(axis=1),
                    np.searchsorted(digit, np.arange(10)))      # (字形, 有效欄, 有效像素數, 每個數字的起始列)
            # 每個 SP 模板的「該是暗的」位置：別的數字有筆畫、這個數字（含外緣 1 像素）沒有
            on = glyph[sp] > 0.5
            near = on.copy()
            near[:, 1:] |= on[:, :-1]
            near[:, :-1] |= on[:, 1:]
            near[:, :, 1:] |= on[:, :, :-1]
            near[:, :, :-1] |= on[:, :, 1:]
            dark = on.any(axis=0) & ~near
            out = glyph[sp].reshape(sp.sum(), -1), meta[sp, 1], cost, dark
        _T.append(out)
    return _T[0]


def sp_mask(img):
    """白字遮罩。背景的反光偏藍，所以除了夠亮還要不偏色。"""
    a = np.asarray(img)[SP_Y:SP_Y + 17, SP_X0:SP_X1, :3]
    lo = a.min(axis=2)
    m = (lo > 200) & (a.max(axis=2) - lo < 40)
    m[16] = False                   # 最下面一列字碰不到，反光的雜點會把兩段黏在一起
    return m


def _glyph(m, a, b, t, top):
    """m 的第 a–b 欄那段白色 → 數字；認不出回 None。top = 每個像素最亮的那個色版。"""
    seg, T, lab, dark = m[:, a:b], t[0], t[1], t[3]
    if not 4 <= seg.shape[1] <= 13:
        return None
    rows = seg.any(axis=1).nonzero()[0]
    if rows[0] > 2 or not 13 <= rows[-1] - rows[0] + 1 <= 16:
        return None
    g = np.zeros((17, 13), np.float32)
    g[:, :seg.shape[1]] = seg
    d = np.abs(T - g.ravel()).sum(axis=1)
    k = int(d.argmin())
    if d[k] > SP_MAX_D or d[lab != lab[k]].min() - d[k] < SP_LEAD:
        return None
    # 被彩色特效蓋掉一邊的「8」會長得跟「3」一樣：少掉的筆畫那裡應該是暗的外框，亮著就是被蓋住
    box = top[:, a:min(b, a + 13)]           # 只看這個字寬：再右邊是下一位
    if np.count_nonzero((box > SP_HIDE) & dark[k][:, :box.shape[1]]) > SP_HIDE_N:
        return None
    return int(lab[k])


def _cut(m, seg, t, top):
    """最後一位常跟右邊的背景反光黏成一段：從左緣切出一個字寬來認。回傳 (數字, 切出的段)。"""
    best = None
    for w in range(min(12, seg[1] - seg[0]), 5, -1):
        d = _glyph(m, seg[0], seg[0] + w, t, top)
        if d is not None:
            g = np.zeros((17, 13), np.float32)
            g[:, :w] = m[:, seg[0]:seg[0] + w]
            e = float(np.abs(t[0][t[1] == d] - g.ravel()).sum(axis=1).min())
            if best is None or e < best[0]:
                best = (e, d, (seg[0], seg[0] + w))
    return (None, seg) if best is None else best[1:]


def read_sp(img):
    """目前 SP；讀不準回 None。"""
    t = templates()
    if t is None:
        return None
    m = sp_mask(img)
    top = np.asarray(img)[SP_Y:SP_Y + 17, SP_X0:SP_X1, :3].max(axis=2)
    col = np.concatenate(([False], m.any(axis=0), [False]))
    edge = np.flatnonzero(col[1:] != col[:-1]).tolist()
    segs = [(a, b) for a, b in zip(edge[::2], edge[1::2]) if b - a > 2]    # 1–2 欄寬的是雜點，最窄的「1」也有 4 欄
    if not segs:
        return None
    mid = SP_CENTER - SP_X0
    i = j = min(range(len(segs)), key=lambda k: abs((segs[k][0] + segs[k][1]) / 2 - mid))
    digits = {i: _glyph(m, *segs[i], t, top)}
    if digits[i] is None:
        digits[i], segs[i] = _cut(m, segs[i], t, top)
    if digits[i] is None:
        return None
    bad = [False, False]            # 左、右緊鄰著認不出的東西
    for side, step in enumerate((-1, 1)):
        k = i + step
        while 0 <= k < len(segs):
            a, b = segs[min(k, k - step)], segs[max(k, k - step)]
            if b[0] - a[1] > 4:
                break
            d = _glyph(m, *segs[k], t, top)
            if d is None and step > 0 and segs[k][1] - segs[k][0] > 10:
                d, segs[k] = _cut(m, segs[k], t, top)
            if d is None:
                bad[side] = True
                break
            digits[k] = d
            i, j, k = min(i, k), max(j, k), k + step
    # 兩邊都有認不出的東西：可能是頭尾兩位同時被蓋住，中心檢查抓不到
    if all(bad) or abs((segs[i][0] + segs[j][1]) / 2 - mid) > SP_TOL:
        return None
    s = "".join(str(digits[k]) for k in range(i, j + 1))
    return None if len(s) > 1 and s[0] == "0" else int(s)


def cost_mask(img):
    """費用字的黑色外框（0–1）。亮鈕的白字跟白底、灰鈕的灰字跟灰底都是 0，所以兩種鈕共用一套模板。"""
    g = np.asarray(img)[COST_Y:COST_Y + 17, COST_X0:COST_X1, :3].astype(np.float32).sum(axis=2)
    bg = float(np.partition(g.ravel(), g.size // 2)[g.size // 2])
    if bg < 270:                    # 底色太暗 = 不是召喚鈕（結算畫面、轉場）
        return None
    return np.clip((bg - g) / bg, 0, 1)


def read_cost(img):
    """召喚費用（10 的倍數）；讀不準回 None。"""
    t = templates()
    if t is None:
        return None
    cost = t[2]
    m = cost_mask(img)
    if m is None:
        return None
    cols = np.flatnonzero((m > 0.55).any(axis=0))
    if not len(cols):
        return None
    x0, x1 = int(cols[0]), int(cols[-1]) + 1
    if abs(COST_X0 + (x0 + x1) / 2 - COST_CENTER) > COST_TOL or not 14 <= x1 - x0 <= 48:
        return None
    pad = np.zeros((17, m.shape[1] + 14), np.float32)
    pad[:, 2:2 + m.shape[1]] = m
    V, keep, size, start = cost
    errs = {}

    def err(x):
        """從第 x 欄開始的字窗跟 0–9 各差多少（每像素平均）。只算排得到的位置，比整排都算快。"""
        if x not in errs:
            diff = np.abs(V - pad[:, x + 2:x + 13]) * keep
            errs[x] = np.minimum.reduceat(diff.sum(axis=(1, 2)) / size, start)
        return errs[x]

    # 從左到右排字：每個位置記「到這裡為止誤差最小的排法」（總誤差, 佔寬, 前一位的 (起點, 數字)）
    best = {x: (0.0, 0, None) for x in (x0 - 1, x0, x0 + 1)}
    end = None
    for p in range(x0 - 1, x1 + 2):
        if p not in best:
            continue
        total, width, _ = best[p]
        if width and abs(p + 1 - x1) <= 1:              # 剛好排到字的右緣
            if end is None or total / width < end[0]:
                end = (total / width, p)
        if p > x1 - 6:
            continue
        e = err(p)
        for d in np.flatnonzero(e <= COST_MAX_E).tolist():
            w = COST_ADV[d]
            for q in (p + w - 1, p + w, p + w + 1):
                new = (total + float(e[d]) * w, width + w, (p, d))
                if q not in best or new[0] / new[1] < best[q][0] / best[q][1]:
                    best[q] = new
    if end is None:
        return None
    p, out = end[1], []
    while best[p][2]:
        p, d = best[p][2]
        e = err(p)
        if np.delete(e, d).min() - e[d] < COST_LEAD:     # 第二名太接近：被特效蓋到
            return None
        out.append(d)
    s = "".join(str(d) for d in reversed(out))
    if not 2 <= len(s) <= 5 or s[0] == "0" or s[-1] != "0":
        return None
    return int(s)
