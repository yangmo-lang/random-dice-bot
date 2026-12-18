"""骰子辨識：最近鄰比對 templates/ 裡的模板。"""
import gc
import glob
import math
import os

import numpy as np
from PIL import Image

import core as c
import pips

TPL_DIR = os.path.join(os.path.dirname(__file__), "templates")
FEAT = 24
STAR_SIM = 0.42     # 中央最像 7 點模板、而且相似度到這個值才算 ★（合作實測 ★ 0.45–1.0，非 ★ ≤0.3）
CACHE_TOL = 12      # read_board 快取：格子畫面每個取樣點差都在這以內就沿用上次結果
DEGRADE_K = 439 / 540   # 螢幕 125% 縮放時雷電畫面只到 439x781
CENTER_DEGRADED = False   # 退化模板是否也進 center（實測會把 mon3 的紅巨石 7 點星星讀成 1 點，所以不加）
CHARGED_DEGRADED = False
UNKNOWN_SIM = 0.7   # 最像的模板相似度低於這個就回報 unknown（實測王技能雜訊 0.47–0.66，正常 ≥0.8）


def _bilin_mat(src, dst):
    """預先計算 1D 雙線性縮放矩陣（跟 Pillow Image.BILINEAR 完全一致），免每格進出 Pillow。"""
    W = np.stack([
        np.asarray(Image.fromarray(np.eye(src, dtype=np.float32)[i:i + 1].T).resize((1, dst), Image.BILINEAR),
                   dtype=np.float32).ravel()
        for i in range(src)
    ], axis=1)
    return np.ascontiguousarray(W), np.ascontiguousarray(W.T)


def _sobel_mats(n):
    """純 NumPy 建 n×n Sobel 矩陣（mode='reflect'，跟 scipy.ndimage.sobel 結果一致，免載入 scipy 省 ~28 MB）。"""
    D = np.zeros((n, n), dtype=np.float32)
    S = np.zeros((n, n), dtype=np.float32)
    for i in range(n):
        im = i - 1 if i > 0 else 0
        ip = i + 1 if i < n - 1 else n - 1
        D[i, im] -= 1.0
        D[i, ip] += 1.0
        S[i, im] += 1.0
        S[i, i] += 2.0
        S[i, ip] += 1.0
    return np.ascontiguousarray(D), np.ascontiguousarray(S), np.ascontiguousarray(D.T), np.ascontiguousarray(S.T)


_BILIN_W, _BILIN_WT = _bilin_mat(40, FEAT)
_BILIN20_W, _BILIN20_WT = _bilin_mat(40, 20)
_SOBEL_D, _SOBEL_S, _SOBEL_DT, _SOBEL_ST = _sobel_mats(24)
_SOBEL40_D, _SOBEL40_S, _SOBEL40_DT, _SOBEL40_ST = _sobel_mats(40)


def feature(crop):
    """裁掉外框，縮成 24x24，正規化亮度。"""
    inner = crop[6:-6, 6:-6]
    if inner.shape[:2] == (40, 40) and inner.shape[2] == 3:
        x = np.moveaxis(inner.astype(np.float32), 2, 0)         # (3, 40, 40)
        v = (_BILIN_W @ x @ _BILIN_WT).transpose(1, 2, 0).ravel()
    else:
        im = Image.fromarray(inner).resize((FEAT, FEAT), Image.BILINEAR)
        v = np.asarray(im, dtype=np.float32).ravel()
    v -= v.sum() / v.size
    n = math.sqrt(float(v @ v))
    return v / n if n else v


def center_feature(crop):
    """骰面中央 24x24 的邊緣強度，用來分 1 點圓點和 7 點星星。"""
    g = crop[14:38, 14:38].astype(np.float32).sum(2) * (1.0 / 3.0)
    e = np.hypot(_SOBEL_D @ g @ _SOBEL_ST, _SOBEL_S @ g @ _SOBEL_DT).ravel()
    e -= e.sum() / e.size
    return e / (math.sqrt(float(e @ e)) + 1e-6)


def edge_feature(crop):
    g = crop[6:-6, 6:-6].astype(np.float32).sum(2) * (1.0 / 3.0)
    e = np.hypot(_SOBEL40_D @ g @ _SOBEL40_ST, _SOBEL40_S @ g @ _SOBEL40_DT)
    v = (_BILIN20_W @ e @ _BILIN20_WT).ravel()
    v -= v.sum() / v.size
    return v / (math.sqrt(float(v @ v)) + 1e-6)


def is_blocked(crop):
    """被深色方塊（敵人技能）蓋住。充好電的巨石是深藍，不算。"""
    inner = crop[10:-10, 10:-10]
    return int(inner.sum()) < 70 * inner.size and int(inner[:, :, 1].sum()) < 45 * inner[:, :, 1].size


def is_charged(crop):
    """藍巨石充滿電時底色變深藍；滿電發光／閃電脈衝最高亮度時深藍佔比會略低於 0.22，
    搭配外環深藍比例與低紅像素比例補抓，避免 Boss 關漏判滿電藍巨石（2026-12-18 回合 105 實測）。"""
    x = crop[8:-8, 8:-8]
    r, b = x[:, :, 0], x[:, :, 2]
    dark_b = int(((r < 60) & (b > 60) & (b < 170)).sum()) / r.size
    if dark_b >= 0.22:
        return True
    if dark_b < 0.19:
        return False
    if int((r < 45).sum()) < 0.23 * r.size:
        return False
    # 外圈 5px（貼近格框）：滿電發光時外環仍偏深藍（≥0.48），剛放電／半水位則顯著偏低
    ring_dark = (
        int(((r[:5, :] < 70) & (b[:5, :] > 60)).sum())
        + int(((r[-5:, :] < 70) & (b[-5:, :] > 60)).sum())
        + int(((r[:, :5] < 70) & (b[:, :5] > 60)).sum())
        + int(((r[:, -5:] < 70) & (b[:, -5:] > 60)).sum())
    )
    ring_n = 10 * (r.shape[0] + r.shape[1])
    return ring_dark >= 0.48 * ring_n


def boulder_color(crop, charged=None):
    """巨石外觀：'red'（攻擊）或 'blue'（充電）。"""
    x = crop[8:-8, 8:-8].astype(np.int16)
    r, g, b = x[:, :, 0], x[:, :, 1], x[:, :, 2]
    # 暖色（r 明顯大於 g）vs 冷色（b 明顯大於 r）。1 點紅巨石的桃紅像素很少，
    # 舊的 pink>15 門檻在合作模式會誤判成藍（2026-12-16）
    warm = int((r > g + 25).sum())
    cool = int((b > r + 25).sum())
    if warm > cool and warm > 100:
        return "red"
    if charged is None:
        charged = is_charged(crop)
    return "charged" if charged else "blue"


def degrade(crop):
    """模擬視窗縮小（0.813 倍，BILINEAR）再放大回原尺寸（core.SCALE_METHOD）：螢幕 125% 縮放時視窗擷取的樣子。"""
    h, w = crop.shape[:2]
    im = Image.fromarray(np.ascontiguousarray(crop))
    im = im.resize((round(w * DEGRADE_K), round(h * DEGRADE_K)), Image.BILINEAR).resize((w, h), c.SCALE_METHOD)
    return np.asarray(im)


def deck_dice():
    """目前牌組的骰子（環境變數 RDBOT_DECK）；沒設就回傳 None = 全部模板都用。"""
    import json
    path = os.environ.get("RDBOT_DECK")
    if not path:
        return None
    if not path.endswith(".json"):
        path = os.path.join(os.path.dirname(__file__), "decks", path + ".json")
    with open(path, encoding="utf-8") as f:
        return json.load(f).get("dice")


class Classifier:
    def __init__(self, tpl_dir=TPL_DIR, names=None, degraded=True):
        # 只載入這副牌組的骰子模板，避免跟別副牌的骰子搞混
        names = names or deck_dice()
        keep = None if names is None else set(names) | {"empty"}
        feats, labels = [], []
        center, charged = {}, []
        for f in sorted(glob.glob(os.path.join(tpl_dir, "*.npy"))):
            crop = np.load(f)
            if is_blocked(crop) and not os.path.basename(f).startswith("empty"):
                continue
            name, pip = os.path.basename(f).split("_")[:2]
            if keep is not None and name not in keep:
                continue
            # 原版 + 退化版（視窗縮小再放大的樣子，標籤同原版）
            for k, cr in enumerate((crop, degrade(crop)) if degraded else (crop,)):
                feats.append(feature(cr))
                labels.append((name, int(pip)))
                if k == 0 or CENTER_DEGRADED:
                    center.setdefault(name, []).append((center_feature(cr), int(pip)))
                if name == "boulder" and is_charged(cr) and (k == 0 or CHARGED_DEGRADED):
                    charged.append((edge_feature(cr), int(pip)))
        self.X = np.stack(feats)
        self.y = labels
        self._center_mat = {}
        for name, items in center.items():
            ordered = sorted(items, key=lambda t: t[1])
            mat = np.stack([f for f, _ in ordered])
            slices = []
            a = 0
            while a < len(ordered):
                p = ordered[a][1]
                b = a + 1
                while b < len(ordered) and ordered[b][1] == p:
                    b += 1
                slices.append((p, a, b))
                a = b
            self._center_mat[name] = (mat, slices)
        self._charged_mat = (
            (np.stack([f for f, _ in charged]), [p for _, p in charged])
            if charged else None
        )
        self._diff_pip_mask = {
            (name, pip): np.array([yn == name and yp != pip for yn, yp in labels], dtype=bool)
            for name, pip in set(labels)
        }
        del feats, center, charged
        gc.collect()

    @staticmethod
    def _quick_empty(crop):
        """空格內部幾乎單色而且偏暗（剛放完電的藍巨石一片單色但很亮，不算空格）。
        先看亮度（便宜）再看標準差，亮格直接短路，同時回傳 (結果或 None, 亮度平均) 供 is_blocked 重用。"""
        inner = crop[10:-10, 10:-10]
        mean = int(inner.sum()) / inner.size
        if mean < 110:
            if inner.astype(np.float32).std(axis=(0, 1)).mean() < 25:
                return (("blocked", 0) if is_blocked(crop) else ("empty", 0)), mean
        return None, mean

    def _predict_from_scores(self, crop, d, inner_mean=None):
        """由模板相似度向量 d 決定 (name, pip, charged_flag)。"""
        j0 = int(np.argmax(d))
        name = self.y[j0][0]
        if d[j0] < UNKNOWN_SIM:
            # 紅巨石發射粉紅雷射瞬間會整格亮粉紅（sim ~0.54、R>190 且 R-G>60、B-G>35），
            # 直接辨識回紅巨石，避免單紅連發時因當幀變 unknown 卡頓 1 秒（2026-12-18 回合 105 實測）
            if name == "boulder" and d[j0] >= 0.48 and boulder_color(crop) == "red":
                p = crop[8:-8, 8:-8].astype(np.float32)
                rm, gm, bm = p.mean(axis=(0, 1))
                if rm > 190 and rm - gm > 60 and bm > gm + 35:
                    return ("boulder", self.y[j0][1], False)
            # 跟所有模板都不像：王技能的雜訊、變身中的骰子… 不猜，交給 bot 跳過
            return ("unknown", 0, None)
        if name == "empty":
            return ("empty", 0, None)
        if (inner_mean is None or inner_mean < 70) and is_blocked(crop):
            return ("blocked", 0, None)
        charged = is_charged(crop) if name == "boulder" else None
        if charged and self._charged_mat is not None:
            # 充電巨石的點排在三角形上，改用充電模板投票
            x = edge_feature(crop)
            mat, ps = self._charged_mat
            sims = mat @ x
            k = min(5, len(ps))
            top = np.argpartition(-sims, k - 1)[:k] if len(ps) > k else np.arange(len(ps))
            top = sorted(top.tolist(), key=lambda idx: -float(sims[idx]))
            votes = {}
            for idx in top:
                p = ps[idx]
                votes[p] = votes.get(p, 0) + 1
            return (name, max(votes, key=votes.get), True)
        n = pips.count_pips(crop)
        # 跟某個模板幾乎一模一樣（>0.96），且明顯比別的點數像 → 信模板的點數。
        # 金色天上聖劍是橘點配黃底，數點位會錯，靠這個
        if d[j0] > 0.96 and self.y[j0][1] != 7:
            mask = self._diff_pip_mask.get(self.y[j0])
            if mask is None or not mask.any() or float(d[j0] - d[mask].max()) > 0.03:
                n = self.y[j0][1]
        # 7 點（★）和 1 點（中央單點／圓圈）看骰子中央最準，數點位常錯：
        # 合作模式實測月亮 1 點（圓圈）被數成 5、金色天上聖劍 7 點被數成 5（2026-12-16）。
        # 中央邊緣圖跟同種所有點數的模板比，★ 最像 → 7；1 點明顯最像 → 1
        cm = self._center_mat.get(name)
        if cm is not None:
            x = center_feature(crop)
            mat, slices = cm
            scores = mat @ x
            sims = {p: float(scores[a:b].max()) for p, a, b in slices}
            if sims:
                top = max(sims, key=sims.get)
                if top == 7 and (sims[7] >= STAR_SIM or (
                        self.y[j0][1] == 7 and sims[7] >= 0.36 and sims[7] - sims.get(1, 0.0) >= 0.06)):
                    n = 7
                elif top == 1 and n != 1 and sims[1] - sims.get(n, -1.0) > 0.15:
                    n = 1
        return (name, n, charged)

    def predict(self, crop):
        """種類用模板最近鄰；點數 7（星星）看模板，其餘數點位。"""
        quick, mean = self._quick_empty(crop)
        if quick is not None:
            return quick
        name, n, _ = self._predict_from_scores(crop, self.X @ feature(crop), inner_mean=mean)
        return (name, n)

    def read_board(self, img, idxs=None):
        """回傳盤面 dict：{index: (name, pip, color)}，空格 name='empty'。
        idxs=None 讀全部 15 格；指定 idxs 時只讀那幾格（維持期讀巨石格用），共用同一份快取。
        省 CPU：格子畫面跟上一次幾乎一樣（隔點取樣，每個像素差都 ≤ CACHE_TOL）就沿用上次的結果；
        未命中的非空格合併成一次矩陣乘法（SGEMM），只讀一次模板矩陣。"""
        board = {}
        cache = self.__dict__.setdefault("_cache", {})
        want = None if idxs is None else set(idxs)
        pending = []
        for i, x, y in c.cells():
            if want is not None and i not in want:
                continue
            crop = c.crop_cell(img, x, y)
            sub = crop[::2, ::2, :3]
            hit = cache.get((i, y))
            if hit is not None and hit[2] == CACHE_TOL:
                lo, hi = hit[0], hit[1]
                if not (sub > hi).any() and not (sub < lo).any():
                    board[i] = hit[3]
                    continue
            quick, mean = self._quick_empty(crop)
            if quick is not None:
                res = (quick[0], quick[1], None)
                board[i] = res
                s16 = sub.astype(np.int16)
                cache[(i, y)] = (np.maximum(s16 - CACHE_TOL, 0).astype(np.uint8),
                                 np.minimum(s16 + CACHE_TOL, 255).astype(np.uint8),
                                 CACHE_TOL, res)
                continue
            pending.append((i, y, sub, crop, mean, feature(crop)))
        if pending:
            D = self.X @ np.stack([p[5] for p in pending]).T   # (N_tpl, M) 單次 SGEMM
            for idx, (i, y, sub, crop, mean, _) in enumerate(pending):
                name, pip, charged = self._predict_from_scores(crop, D[:, idx], inner_mean=mean)
                color = boulder_color(crop, charged=charged) if name == "boulder" else None
                res = (name, pip, color)
                board[i] = res
                s16 = sub.astype(np.int16)
                cache[(i, y)] = (np.maximum(s16 - CACHE_TOL, 0).astype(np.uint8),
                                 np.minimum(s16 + CACHE_TOL, 255).astype(np.uint8),
                                 CACHE_TOL, res)
        return board
