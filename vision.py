"""骰子辨識：最近鄰比對 templates/ 裡的模板。"""
import gc
import glob
import hashlib
import math
import os
import sys

import numpy as np
from PIL import Image

import core as c
import pips

TPL_DIR = c.res_dir("templates")
FEAT = 24
STAR_SIM = 0.42     # 中央最像 7 點模板、而且相似度到這個值才算 ★（合作實測 ★ 0.45–1.0，非 ★ ≤0.3）
CACHE_TOL = 12      # read_board 快取：格子畫面每個取樣點差都在這以內就沿用上次結果
DEGRADE_K = 439 / 540   # 螢幕 125% 縮放時雷電畫面只到 439x781
CENTER_DEGRADED = False   # 退化模板是否也進 center（實測會把 mon3 的紅巨石 7 點星星讀成 1 點，所以不加）
CHARGED_DEGRADED = False
UNKNOWN_SIM = 0.7   # 最像的模板相似度低於這個就回報 unknown（實測王技能雜訊 0.47–0.66，正常 ≥0.8）
_CACHE_VER = 1      # 模板特徵磁碟快取版本（特徵公式變動時遞增即可自動重建）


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
_SOBEL14_D, _SOBEL14_S, _SOBEL14_DT, _SOBEL14_ST = _sobel_mats(14)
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


def star_feature(crop):
    """骰面正中央 14x14（緊貼星星／圓點本體、避開外圈巨石三角形背景與充電水位線）的邊緣強度。"""
    g = crop[19:33, 19:33].astype(np.float32).sum(2) * (1.0 / 3.0)
    e = np.hypot(_SOBEL14_D @ g @ _SOBEL14_ST, _SOBEL14_S @ g @ _SOBEL14_DT).ravel()
    e -= e.sum() / e.size
    return e / (math.sqrt(float(e @ e)) + 1e-6)


_RAY_A = np.deg2rad(np.arange(0, 360, 6))       # joker_star：從中心往 60 個方向量
_RAY_R = np.arange(0, 10.01, 0.25)
_RAY_DY, _RAY_DX = -np.outer(np.cos(_RAY_A), _RAY_R), np.outer(np.sin(_RAY_A), _RAY_R)
JOKER_STAR_MIN, JOKER_DOT_MAX = 0.025, 0.018    # 243 張實測：圓點最高 0.011、星星最低 0.035；兩者之間就維持原判


def joker_star(crop):
    """小丑骰面中央那個彩虹色塊像不像五角星：星星（7 點）約 0.04–0.22，圓點（1 點）≤ 0.011；太暗或被蓋住回 None。
    小丑每張顏色都不同，用邊緣跟模板比分不開 1 和 7 點；改量色塊往 60 個方向各伸多遠，看有沒有五個朝上的尖角。"""
    x = crop[12:40, 12:40, :3].astype(np.float32)
    s = x.max(axis=2) - x.min(axis=2)               # 彩度：骰面是白的，只有色塊高
    top = float(np.median(s[11:16, 11:16]))
    if top < 100:
        return None
    yy, xx = np.nonzero(s > 0.55 * top)
    near = np.hypot(yy - 13.6, xx - 13.0) < 5.0
    if int(near.sum()) < 15:
        return None
    y, x = float(yy[near].mean()) + _RAY_DY, float(xx[near].mean()) + _RAY_DX
    y0, x0 = np.clip(np.floor(y).astype(int), 0, 26), np.clip(np.floor(x).astype(int), 0, 26)
    fy, fx = y - y0, x - x0
    v = (s[y0, x0] * (1 - fy) * (1 - fx) + s[y0 + 1, x0] * fy * (1 - fx)
         + s[y0, x0 + 1] * (1 - fy) * fx + s[y0 + 1, x0 + 1] * fy * fx)
    out = v < 0.55 * top
    ext = np.where(out.any(axis=1), _RAY_R[out.argmax(axis=1)], _RAY_R[-1])
    if ext.min() < 2.0:             # 中央被白球反光蓋住（正常的圓點、星星每個方向都 ≥ 3）：量不出來。以前 7 點因此被改判成 1 點
        return None
    return float((ext * np.cos(5 * _RAY_A)).sum() / ext.sum() * 2)


_JOKER_SPOTS = [(k, pips._SPOT_IDX[k][0]) for k in pips.SPOTS]


def joker_dots(crop):
    """小丑用彩度數點：每一刻所有圓點都是同一個鮮豔顏色，骰面是白底淡彩圈（彩度最多到圓點的 0.45）。
    用對比度數的話，青綠色的中央點常被漏掉（3 點讀成 2 點），錄影裡 7% 讀錯。
    取包含所有亮點位的最小點數（白球蓋住其中一顆也數得對）；太暗、或排法不合理回 None。"""
    flat = crop[:, :, :3].reshape(-1, 3)
    s = {}
    for k, idx in _JOKER_SPOTS:
        m = flat[idx].astype(np.float32).mean(axis=0)
        s[k] = float(m.max() - m.min())
    top = max(s.values())
    if top < 60:
        return None
    on = {k for k, v in s.items() if v > 0.65 * top}
    return min((n for n, spots in pips.LAYOUT.items() if on <= spots), default=None)


def joker_pip(crop, n):
    """小丑判成 1 或 7 點時用中央形狀覆核（其他點數、量不出來就維持原判）。"""
    v = joker_star(crop) if n in (1, 7) else None
    if v is None or JOKER_DOT_MAX < v < JOKER_STAR_MIN:
        return n
    return 7 if v >= JOKER_STAR_MIN else 1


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
    """藍巨石充滿電時底色是深海藍（低 R、低 G < 115、B 明顯大於 R 且 B > G+4）；
    排除：
    1. 未充滿的青色水位（G 高達 130–170，外圈幾乎無深海藍）；
    2. 半水位未充滿藍巨石（上半部大面積白底 top_wht >= 0.36，即使下半有換位水花也不誤判）；
    3. 粉紅爆炸／暗殺特效疊蓋（warm = (r > g + 25) >= 80）；
    4. 換位中的暗色空格（平滑無邊緣，edge_dens < 0.18 且 b > 165 < 5%）。
    同時支援低星（1–3 點）滿電藍巨石（三角形較暗 b > 165 僅 1–4%，但 b > 120 >= 4% 且內部邊緣密度 >= 0.18）。"""
    x = crop[8:-8, 8:-8]
    # 先用零拷貝 uint8 快速篩除白底未充滿骰（0%–55% 水位 top_w >= 0.68；閃白電光真滿電最高 0.37，門檻設 0.46）與亮青色未充滿水位
    if int(((x[:10, :, 0] > 120) & (x[:10, :, 1] > 140)).sum()) >= 0.46 * (10 * x.shape[1]):
        return False
    if int(((x[:, :, 0] < 100) & (x[:, :, 1] > 135) & (x[:, :, 2] > 150)).sum()) >= 0.48 * (x.shape[0] * x.shape[1]):
        return False
    r = x[:, :, 0].astype(np.int16)
    g = x[:, :, 1].astype(np.int16)
    b = x[:, :, 2].astype(np.int16)
    if int((r > g + 25).sum()) >= 80:
        return False
    navy = (r < 55) & (g < 115) & (b > 50) & (b - r > 15) & (b - g > 4)
    navy_frac = int(navy.sum()) / r.size
    if navy_frac < 0.09:
        return False
    bm = (r < 65) & (g < 120) & (b > 50) & (b - r > 15) & (b - g > 4)
    top_r = int(bm[:6, :].sum()) / (6 * r.shape[1])
    bot_r = int(bm[-6:, :].sum()) / (6 * r.shape[1])
    ring = (
        int(bm[:5, :].sum()) + int(bm[-5:, :].sum())
        + int(bm[:, :5].sum()) + int(bm[:, -5:].sum())
    ) / (10 * (r.shape[0] + r.shape[1]))
    if top_r < 0.08 or bot_r < 0.06 or ring < 0.15:
        return False
    if not (navy_frac >= 0.14 or ring >= 0.18):
        return False
    if int((b > 165).sum()) >= 0.05 * r.size:
        return True
    if int((b > 120).sum()) < 0.04 * r.size:
        return False
    gr = x.astype(np.float32).sum(2) * (1.0 / 3.0)
    ed = ((np.abs(gr[1:, :] - gr[:-1, :]) > 20).mean() + (np.abs(gr[:, 1:] - gr[:, :-1]) > 20).mean()) * 0.5
    return ed >= 0.18


def boulder_color(crop, charged=None):
    """巨石外觀：'red'（攻擊）或 'blue'（充電）。"""
    if charged is True:
        return "charged"       # is_charged 已確認 warm < 80（絕非紅巨石），直接短路省去 int16 拷貝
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


_META_OUT = ("TL", "TR", "ML", "MR", "BL", "BR")
_META_LAYOUTS = ((0, ()), (2, ("TR", "BL")), (4, ("TL", "TR", "BL", "BR")), (6, _META_OUT))


def metastasis_pips(crop):
    """轉移（metastasis）的點數。淺色版直接用 pips.count_pips；深色「首領骰子」外觀（中央亮度 < 135）
    中央可能是粉紅菱形（裝飾，不算點）或白圈圓點（算 1 點），count_pips 會把菱形多算成中央點 →
    只用 TL/TR/ML/MR/BL/BR 六個點位判外圈（0/2/4/6 顆），中央有圓點（沒有粉紅菱形）才再加 1；全無 = 1 點（只有中央）。"""
    if float(crop[12:40, 12:40].astype(np.float32).mean()) >= 135:
        return pips.count_pips(crop)
    s = pips.spot_scores(crop)
    best, bv = 0, -1e9
    for n, on in _META_LAYOUTS:
        if on:
            off = [k for k in _META_OUT if k not in on]
            v = sum(s[k] for k in on) / len(on) - (sum(s[k] for k in off) / len(off) if off else 0.0)
        else:
            v = -sum(s[k] for k in _META_OUT) / len(_META_OUT)
        if v > bv:
            best, bv = n, v
    ctr = crop[17:35, 17:35].astype(np.int16)
    diamond = int(((ctr[:, :, 0] > 190) & (ctr[:, :, 1] < 120) & (ctr[:, :, 2] > 90)).sum()) >= 10
    return max(1, best + (0 if diamond else 1))


COOL_DIM = 0.44     # 冷卻中的旋律：還沒轉亮的部分，亮度剩 0.44 倍（2026-12-22 實測）
COOL_SIM = 0.78     # 還原後要多像旋律模板才算（實測乾淨的 ≥ 0.9；巨扭 1,785 張實戰圖裡別的東西最高 0.78，再認一次也都不是旋律）
COOL_GRAY = 0.85    # 冷卻中的旋律整格沒有彩度；特效、雜訊 95% 過不了這關，省下還原的時間
COOL_DARK = 0.06    # 灰暗像素至少這麼多才算冷卻中（亮的旋律模板最多 0.04）
_YY, _XX = np.mgrid[0:c.CELL, 0:c.CELL]
_CLOCK = (np.degrees(np.arctan2(_XX - (c.CELL - 1) / 2, (c.CELL - 1) / 2 - _YY)) + 360) % 360    # 每個像素在幾點鐘方向：12 點 = 0 度，順時針


def deck_dice():
    """目前牌組的骰子（環境變數 RDBOT_DECK）；沒設就回傳 None = 全部模板都用。"""
    import json
    path = os.environ.get("RDBOT_DECK")
    if not path:
        return None
    if not path.endswith(".json"):
        path = os.path.join(c.res_dir("decks"), path + ".json")
    with open(path, encoding="utf-8") as f:
        return json.load(f).get("dice")


class Classifier:
    def __init__(self, tpl_dir=TPL_DIR, names=None, degraded=True):
        # 只載入這副牌組的骰子模板，避免跟別副牌的骰子搞混
        names = names or deck_dice()
        keep = None if names is None else set(names) | {"empty"}
        files = []
        sig = hashlib.sha1(f"{_CACHE_VER}|{degraded}|{CENTER_DEGRADED}|{CHARGED_DEGRADED}|{sorted(keep) if keep else '*'}".encode())
        for f in sorted(glob.glob(os.path.join(tpl_dir, "*.npy"))):
            base = os.path.basename(f)
            name, pip = base.split("_")[:2]
            if keep is not None and name not in keep:
                continue
            st = os.stat(f)
            sig.update(f"|{base}:{st.st_size}:{st.st_mtime_ns}".encode())
            files.append((f, base, name, int(pip)))
        meipass = getattr(sys, "_MEIPASS", None)
        in_meipass = bool(meipass and os.path.abspath(tpl_dir).startswith(os.path.abspath(meipass)))
        cache_path = None if in_meipass else os.path.join(tpl_dir, f".cache_{sig.hexdigest()[:12]}.npz")
        loaded = False
        if files and cache_path and os.path.exists(cache_path):
            try:
                with np.load(cache_path, allow_pickle=False) as z:
                    self.X = np.ascontiguousarray(z["X"])
                    labels = list(zip(z["y_names"].tolist(), z["y_pips"].tolist()))
                    self.y = labels
                    self._center_mat = {}
                    self._star_mat = {}
                    for nm in z["c_keys"].tolist():
                        self._center_mat[nm] = (np.ascontiguousarray(z[f"c_{nm}"]),
                                                [tuple(row) for row in z[f"cs_{nm}"].tolist()])
                    for nm in z["s_keys"].tolist():
                        self._star_mat[nm] = (np.ascontiguousarray(z[f"s_{nm}"]),
                                              [tuple(row) for row in z[f"ss_{nm}"].tolist()])
                    self._charged_mat = (
                        (np.ascontiguousarray(z["chg_X"]), z["chg_p"].tolist())
                        if "chg_X" in z else None
                    )
                    loaded = True
            except Exception:
                loaded = False
        if not loaded:
            feats, labels = [], []
            center, star, charged = {}, {}, []
            for f, base, name, pip_i in files:
                crop = np.load(f)
                if is_blocked(crop) and not base.startswith("empty"):
                    continue
                # 原版 + 退化版（視窗縮小再放大的樣子，標籤同原版）
                for k, cr in enumerate((crop, degrade(crop)) if degraded else (crop,)):
                    feats.append(feature(cr))
                    labels.append((name, pip_i))
                    if k == 0 or CENTER_DEGRADED:
                        center.setdefault(name, []).append((center_feature(cr), pip_i))
                        star.setdefault(name, []).append((star_feature(cr), pip_i))
                    if name == "boulder" and is_charged(cr) and (k == 0 or CHARGED_DEGRADED):
                        charged.append((edge_feature(cr), pip_i))
            self.X = np.ascontiguousarray(np.stack(feats))
            self.y = labels
            self._center_mat = {}
            self._star_mat = {}
            for dst, src in ((self._center_mat, center), (self._star_mat, star)):
                for name, items in src.items():
                    ordered = sorted(items, key=lambda t: t[1])
                    mat = np.ascontiguousarray(np.stack([f for f, _ in ordered]))
                    slices = []
                    a = 0
                    while a < len(ordered):
                        p = ordered[a][1]
                        b = a + 1
                        while b < len(ordered) and ordered[b][1] == p:
                            b += 1
                        slices.append((p, a, b))
                        a = b
                    dst[name] = (mat, slices)
            self._charged_mat = (
                (np.ascontiguousarray(np.stack([f for f, _ in charged])), [p for _, p in charged])
                if charged else None
            )
            del feats, center, star, charged
            if cache_path:
                try:
                    payload = {
                        "X": self.X,
                        "y_names": np.array([n for n, _ in labels]),
                        "y_pips": np.array([p for _, p in labels], dtype=np.int32),
                        "c_keys": np.array(list(self._center_mat.keys())),
                        "s_keys": np.array(list(self._star_mat.keys())),
                    }
                    for nm, (mat, sl) in self._center_mat.items():
                        payload[f"c_{nm}"] = mat
                        payload[f"cs_{nm}"] = np.array(sl, dtype=np.int32)
                    for nm, (mat, sl) in self._star_mat.items():
                        payload[f"s_{nm}"] = mat
                        payload[f"ss_{nm}"] = np.array(sl, dtype=np.int32)
                    if self._charged_mat is not None:
                        payload["chg_X"] = self._charged_mat[0]
                        payload["chg_p"] = np.array(self._charged_mat[1], dtype=np.int32)
                    tmp = f"{cache_path}.{os.getpid()}.tmp.npz"
                    np.savez(tmp, **payload)
                    os.replace(tmp, cache_path)
                    # 只保留最新 4 份牌組快取，避免殘留舊檔
                    old_caches = sorted(glob.glob(os.path.join(tpl_dir, ".cache_*.npz")), key=os.path.getmtime)
                    for old in old_caches[:-4]:
                        try:
                            os.remove(old)
                        except OSError:
                            pass
                except OSError:
                    pass
        self._non_st_mask = np.array([yn[0] not in ("sword", "transfer") for yn in self.y], dtype=bool)
        self._non_mel_mask = np.array([yn[0] != "melody" for yn in self.y], dtype=bool)
        self._mel_X = None if self._non_mel_mask.all() else np.ascontiguousarray(self.X[~self._non_mel_mask])
        self._diff_pip_mask = {
            (name, pip): np.array([yn == name and yp != pip for yn, yp in self.y], dtype=bool)
            for name, pip in set(self.y)
        }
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

    def _vote_charged_pip(self, crop, fallback, return_sim=False):
        """充電巨石的點排在三角形上，改用充電邊緣模板最近鄰（Top-1）判點數：
        避免舊版無權重 Top-5 因 1/2/5 星模板數較多而把相似度大幅領先的 3/7 星壓過去。"""
        if self._charged_mat is None:
            return (fallback, 1.0) if return_sim else fallback
        x = edge_feature(crop)
        mat, ps = self._charged_mat
        sims = mat @ x
        best = int(np.argmax(sims))
        pip = ps[best]
        return (pip, float(sims[best])) if return_sim else pip

    def _cooling_pip(self, crop):
        """冷卻中的旋律幾點；不是就回 None。
        旋律跟別的骰子交換完點數會整顆變暗，從 12 點鐘方向順時針慢慢轉亮，轉完一圈（49.7 秒）才能再交換。
        找出轉到幾度、把暗的部分還原再認。沒做這個的話，冷卻的 50 秒裡有 35 秒認不出來，那格就一直沒人處理。"""
        if self._mel_X is None or crop.shape[:2] != _CLOCK.shape:
            return None
        s = crop[6:-6:2, 6:-6:2, :3].astype(np.int16)
        lum = s.sum(axis=2)
        if (((s.max(axis=2) - s.min(axis=2)) < 45).mean() < COOL_GRAY
                or ((lum > 165) & (lum < 375)).mean() < COOL_DARK):
            return None
        x = crop[:, :, :3].astype(np.float32)
        lit = np.minimum(x * (1.0 / COOL_DIM), 255.0)
        best, at = -1.0, 0.0
        for tries in (range(0, 360, 30), (-12, -8, -4, 4, 8, 12)):      # 先每 30 度粗找，再細找
            deg = np.array([t + at for t in tries], dtype=np.float32)
            m = (_CLOCK[None, 6:-6, 6:-6] >= deg[:, None, None])[:, :, :, None]
            v = np.where(m, lit[6:-6, 6:-6], x[6:-6, 6:-6]).transpose(0, 3, 1, 2)
            v = (_BILIN_W @ v @ _BILIN_WT).transpose(0, 2, 3, 1).reshape(len(deg), -1)     # 同 feature()，一次算好幾個角度
            v -= v.mean(axis=1, keepdims=True)
            v /= np.linalg.norm(v, axis=1, keepdims=True) + 1e-6
            sims = (self._mel_X @ v.T).max(axis=0)
            k = int(np.argmax(sims))
            if sims[k] > best:
                best, at = float(sims[k]), float(deg[k])
        if best < COOL_SIM:
            return None
        u = np.where((_CLOCK >= at)[:, :, None], lit, x).astype(np.uint8)
        name, pip, _ = self._predict_from_scores(u, self.X @ feature(u), cooling=False)
        return pip if name == "melody" else None

    def _predict_from_scores(self, crop, d, inner_mean=None, cooling=True):
        """由模板相似度向量 d 決定 (name, pip, flag)；flag：巨石 = 充滿了沒，旋律 = 冷卻中（True）。"""
        j0 = int(np.argmax(d))
        name = self.y[j0][0]
        if cooling and (name == "melody" or d[j0] < UNKNOWN_SIM):
            pip = self._cooling_pip(crop)
            if pip:
                return ("melody", pip, True)
        if d[j0] < UNKNOWN_SIM:
            # 滿電藍巨石垂直白閃電脈衝瞬間會把相似度拉到 0.55–0.69，確認符合深海藍滿電特徵且充電邊緣相似度 ≥ 0.58 時救回；
            # 縮小換位中的跳躍動畫格邊緣相似度僅 0.45–0.50，直接留 unknown 絕不誤判成 巨石滿1/滿5 去空拖；
            # 不再把粉紅低分塊救成紅巨石：隊友暗殺準星／升級箭頭蓋在扭曲格上也是粉紅（0.50–0.54），誤救會導致把排好的扭曲合成或分解掉
            if name == "boulder" and d[j0] >= 0.52 and is_charged(crop):
                cpip, csim = self._vote_charged_pip(crop, self.y[j0][1], return_sim=True)
                if csim >= 0.58:
                    return ("boulder", cpip, True)
            # 跟所有模板都不像：王技能的雜訊、暗殺準星、變身中的骰子… 不猜，交給 bot 沿用記憶或跳過
            return ("unknown", 0, None)
        if name in ("sword", "transfer"):
            # 全部真實魔劍（63 張）與轉換（54 張）模板皆無青綠色（teal=0）；剛放完電 0% 水位的藍巨石（teal≈860）
            # 或扭曲（teal≈608–688）偶爾與其同分被誤判並遭合成／分解 → 有明顯青綠且幾乎無紫時，改取非魔劍／轉換的最佳候選
            px = crop[4:-4, 4:-4].astype(np.int16)
            r_, g_, b_ = px[:, :, 0], px[:, :, 1], px[:, :, 2]
            teal = int(((b_ > r_ + 25) & (g_ > r_ + 15)).sum())
            purple = int(((r_ > g_ + 15) & (b_ > g_ + 15)).sum())
            if teal >= 200 and purple < 50:
                if not self._non_st_mask.any():
                    return ("unknown", 0, None)
                j0 = int(np.argmax(np.where(self._non_st_mask, d, -np.inf)))
                if d[j0] < UNKNOWN_SIM:
                    return ("unknown", 0, None)
                name = self.y[j0][0]
        if name == "melody":
            # 全部 70 張真實旋律模板皆為銀白五線譜（warm=0、cool≤44）；紅巨石 warm≥649、藍巨石 cool≥664，
            # 偶爾因去均值餘弦相似度高達 0.84 誤判成旋律，害真旋律被踢出保留並分解 → 改取非旋律最佳候選
            px = crop[6:-6, 6:-6].astype(np.int16)
            r_, g_, b_ = px[:, :, 0], px[:, :, 1], px[:, :, 2]
            if int((r_ > g_ + 25).sum()) >= 150 or int((b_ > r_ + 25).sum()) >= 180:
                if not self._non_mel_mask.any():
                    return ("unknown", 0, None)
                j0 = int(np.argmax(np.where(self._non_mel_mask, d, -np.inf)))
                if d[j0] < UNKNOWN_SIM:
                    return ("unknown", 0, None)
                name = self.y[j0][0]
        if name == "empty":
            return ("empty", 0, None)
        if name in ("warp", "melody", "sword", "transfer"):
            # 全部乾淨的扭曲／旋律／魔劍／轉換模板皆無純綠優勢像素（green_dom=0）；IX10 嚴重駭入故障條紋瞬間可達 138–294，
            # 遮住點位害 扭曲3 誤讀成 扭曲2 並重複誤觸發合成 → 僅在嚴重閃爍（>=120）回 unknown，平靜幀（87–101）仍可照常魔劍／分解清掉
            px_g = crop[6:-6, 6:-6].astype(np.int16)
            if int(((px_g[:, :, 1] > px_g[:, :, 0] + 25) & (px_g[:, :, 1] > px_g[:, :, 2] + 25)).sum()) >= 120:
                return ("unknown", 0, None)
        if (inner_mean is None or inner_mean < 70) and is_blocked(crop):
            return ("blocked", 0, None)
        charged = is_charged(crop) if name == "boulder" else None
        if charged and self._charged_mat is not None:
            cpip, csim = self._vote_charged_pip(crop, self.y[j0][1], return_sim=True)
            if csim < 0.58:
                return ("unknown", 0, None)   # 縮小換位中的跳躍動畫格不誤判點數、不空拖
            return (name, cpip, True)
        # 先跑中央邊緣（比 count_pips 快 5 倍）：7 點星星直接短路，維持期全 7 點紅巨石／扭曲免跑 count_pips
        dots = joker_dots(crop) if name == "joker" else None
        cm = self._center_mat.get(name)
        sims = None
        top = None
        if cm is not None:
            x = center_feature(crop)
            mat, slices = cm
            scores = mat @ x
            sims = {p: float(scores[a:b].max()) for p, a, b in slices}
            if sims:
                top = max(sims, key=sims.get)
                # 小丑數出別的點數、中央又不是星形 → 不是 7 點（爆開的光點會讓星星旁邊多一個亮點位）
                if top == 7 and (dots in (None, 1) or (joker_star(crop) or 0) >= JOKER_STAR_MIN) and (sims[7] >= STAR_SIM or (
                        self.y[j0][1] == 7 and sims[7] >= 0.36 and sims[7] - sims.get(1, 0.0) >= 0.06)):
                    return (name, joker_pip(crop, 7) if name == "joker" else 7, charged)
        # 跟某個非 7 點模板幾乎一模一樣（>0.96）且明顯比別的點數像 → 直接信模板點數，也省掉 count_pips
        n = None
        if d[j0] > 0.96 and self.y[j0][1] != 7:
            mask = self._diff_pip_mask.get(self.y[j0])
            if mask is None or not mask.any() or float(d[j0] - d[mask].max()) > 0.03:
                n = self.y[j0][1]
        if n is None:
            n = dots or pips.count_pips(crop)
        if name == "metastasis" and float(crop[12:40, 12:40].astype(np.float32).mean()) < 135:
            n = metastasis_pips(crop)      # 深色首領外觀的菱形／中央圓點，count_pips 會多算
        if sims and top == 1 and n != 1 and not dots and sims[1] - sims.get(n, -1.0) > 0.15:
            n = 1
        # 判成 1 點時，用 14x14 正中央緊密邊緣覆核：藍巨石水位線常干擾 24x24 造成 7 星誤判為 1 星
        if n == 1:
            sm = self._star_mat.get(name)
            if sm is not None:
                s_scores = sm[0] @ star_feature(crop)
                s_sims = {p: float(s_scores[a:b].max()) for p, a, b in sm[1]}
                if s_sims:
                    s_top = max(s_sims, key=s_sims.get)
                    if s_top == 7 and s_sims[7] >= 0.55 and s_sims[7] - s_sims.get(1, 0.0) >= 0.12:
                        n = 7
        if name == "joker":
            n = joker_pip(crop, n)
        return (name, n, charged)

    def predict(self, crop):
        """種類用模板最近鄰；點數 7（星星）看模板，其餘數點位。"""
        quick, mean = self._quick_empty(crop)
        if quick is not None:
            return quick
        name, n, _ = self._predict_from_scores(crop, self.X @ feature(crop), inner_mean=mean)
        return (name, n)

    def read_board(self, img, idxs=None):
        """回傳盤面 dict：{index: (name, pip, color)}，空格 name='empty'；冷卻中（不能交換）的旋律 color='cooling'。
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
                color = boulder_color(crop, charged=charged) if name == "boulder" else "cooling" if charged else None
                res = (name, pip, color)
                board[i] = res
                s16 = sub.astype(np.int16)
                cache[(i, y)] = (np.maximum(s16 - CACHE_TOL, 0).astype(np.uint8),
                                 np.minimum(s16 + CACHE_TOL, 255).astype(np.uint8),
                                 CACHE_TOL, res)
        return board
