"""點數辨識：檢查骰面 7 個標準位置有沒有圓點。7 點是星星，交給模板判斷。"""
import numpy as np

# 52x52 格子裡的點位（x, y）
SPOTS = {
    "TL": (14, 14), "TR": (37, 14),
    "ML": (14, 25.5), "MR": (37, 25.5),
    "BL": (14, 37), "BR": (37, 37),
    "C": (25.5, 25.5),
}
LAYOUT = {
    1: {"C"},
    2: {"TR", "BL"},
    3: {"TR", "C", "BL"},
    4: {"TL", "TR", "BL", "BR"},
    5: {"TL", "TR", "BL", "BR", "C"},
    6: {"TL", "TR", "ML", "MR", "BL", "BR"},
}

_yy, _xx = np.mgrid[0:52, 0:52]
_SPOT_IDX = {}
for _k, (_x, _y) in SPOTS.items():
    _r = np.hypot(_xx - _x, _yy - _y)
    _SPOT_IDX[_k] = (np.flatnonzero(_r <= 2.5), np.flatnonzero((_r >= 4.5) & (_r <= 6)))
_LAYOUT_PAIRS = [(n, tuple(on), tuple(set(SPOTS) - on)) for n, on in LAYOUT.items()]


def spot_scores(crop):
    flat = crop.reshape(-1, 3).astype(np.float32)
    out = {}
    for k, (di, ri) in _SPOT_IDX.items():
        disc = flat[di]
        ring = flat[ri]
        contrast = np.linalg.norm(disc.mean(0) - ring.mean(0))
        out[k] = contrast - disc.std(0).mean() - ring.std(0).mean() * 0.5
    return out


def count_pips(crop):
    s = spot_scores(crop)
    best, best_v = 1, -1e9
    for n, on, off in _LAYOUT_PAIRS:
        v = sum(s[k] for k in on) / len(on) - (sum(s[k] for k in off) / len(off) if off else 0.0)
        if v > best_v:
            best, best_v = n, v
    return best
