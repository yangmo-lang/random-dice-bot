"""骰子辨識：最近鄰比對 templates/ 裡的模板。"""
import glob
import os

import numpy as np
from PIL import Image
from scipy import ndimage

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


def feature(crop):
    """裁掉外框，縮成 24x24，正規化亮度。"""
    inner = crop[6:-6, 6:-6]
    im = Image.fromarray(inner).resize((FEAT, FEAT), Image.BILINEAR)
    v = np.asarray(im, dtype=np.float32).ravel()
    v -= v.mean()
    n = np.linalg.norm(v)
    return v / n if n else v


def center_feature(crop):
    """骰面中央 24x24 的邊緣強度，用來分 1 點圓點和 7 點星星。"""
    g = crop[14:38, 14:38].astype(np.float32).mean(2)
    e = np.hypot(ndimage.sobel(g, 0), ndimage.sobel(g, 1)).ravel()
    e -= e.mean()
    return e / (np.linalg.norm(e) + 1e-6)


def edge_feature(crop):
    g = crop[6:-6, 6:-6].astype(np.float32).mean(2)
    e = Image.fromarray(np.hypot(ndimage.sobel(g, 0), ndimage.sobel(g, 1)))
    v = np.array(e.resize((20, 20), Image.BILINEAR), dtype=np.float32).ravel()
    v -= v.mean()
    return v / (np.linalg.norm(v) + 1e-6)


def is_blocked(crop):
    """被深色方塊（敵人技能）蓋住。充好電的巨石是深藍，不算。"""
    inner = crop[10:-10, 10:-10]
    return float(inner.mean()) < 70 and float(inner[:, :, 1].mean()) < 45


def is_charged(crop):
    """藍巨石充滿電時底色變深藍。"""
    x = crop[8:-8, 8:-8]
    r, b = x[:, :, 0], x[:, :, 2]
    return float(((r < 60) & (b > 60) & (b < 170)).mean()) >= 0.22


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
        self.center = {}
        self.charged = []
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
                    self.center.setdefault(name, []).append((center_feature(cr), int(pip)))
                if name == "boulder" and is_charged(cr) and (k == 0 or CHARGED_DEGRADED):
                    self.charged.append((edge_feature(cr), int(pip)))
        self.X = np.stack(feats)
        self.y = labels
        self._center_mat = {
            name: (np.stack([f for f, _ in items]), [p for _, p in items])
            for name, items in self.center.items()
        }
        self._charged_mat = (
            (np.stack([f for f, _ in self.charged]), [p for _, p in self.charged])
            if self.charged else None
        )
        self._diff_pip_mask = {
            (name, pip): np.array([yn == name and yp != pip for yn, yp in labels], dtype=bool)
            for name, pip in set(labels)
        }

    def predict(self, crop):
        """種類用模板最近鄰；點數 7（星星）看模板，其餘數點位。"""
        # 空格內部幾乎單色而且偏暗（就算被扭曲範圍染成青色也一樣）；
        # 剛放完電的藍巨石也是一片單色，但很亮，不算空格
        inner = crop[10:-10, 10:-10].astype(np.float32)
        if inner.std(axis=(0, 1)).mean() < 25 and inner.mean() < 110:
            return ("blocked", 0) if is_blocked(crop) else ("empty", 0)
        d = self.X @ feature(crop)
        j0 = int(np.argmax(d))
        name = self.y[j0][0]
        if d[j0] < UNKNOWN_SIM:
            # 跟所有模板都不像：王技能的雜訊、變身中的骰子… 不猜，交給 bot 跳過
            return ("unknown", 0)
        if name == "empty":
            return ("empty", 0)
        if is_blocked(crop):
            return ("blocked", 0)
        if name == "boulder" and is_charged(crop) and self._charged_mat is not None:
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
            return (name, max(votes, key=votes.get))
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
            mat, ps = cm
            scores = mat @ x
            sims = {}
            for s_val, p in zip(scores.tolist(), ps):
                if s_val > sims.get(p, -1.0):
                    sims[p] = s_val
            if sims:
                top = max(sims, key=sims.get)
                if top == 7 and sims[7] >= STAR_SIM:
                    n = 7
                elif top == 1 and n != 1 and sims[1] - sims.get(n, -1.0) > 0.15:
                    n = 1
        return (name, n)

    def read_board(self, img, idxs=None):
        """回傳盤面 dict：{index: (name, pip, color)}，空格 name='empty'。
        idxs=None 讀全部 15 格；指定 idxs 時只讀那幾格（維持期讀巨石格用），共用同一份快取。
        省 CPU：格子畫面跟上一次幾乎一樣（隔點取樣，每個像素差都 ≤ CACHE_TOL）就沿用上次的結果；
        充電變色、點數變、被特效蓋到都會超過門檻而重新辨識。"""
        board = {}
        cache = self.__dict__.setdefault("_cache", {})
        want = None if idxs is None else set(idxs)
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
            name, pip = self.predict(crop)
            color = boulder_color(crop) if name == "boulder" else None
            board[i] = (name, pip, color)
            s16 = sub.astype(np.int16)
            cache[(i, y)] = (np.maximum(s16 - CACHE_TOL, 0).astype(np.uint8),
                             np.minimum(s16 + CACHE_TOL, 255).astype(np.uint8),
                             CACHE_TOL, board[i])
        return board
