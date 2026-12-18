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


def spot_scores(crop):
    img = crop.astype(np.float32)
    out = {}
    for k, (x, y) in SPOTS.items():
        r = np.hypot(_xx - x, _yy - y)
        disc = img[r <= 2.5]
        ring = img[(r >= 4.5) & (r <= 6)]
        contrast = np.linalg.norm(disc.mean(0) - ring.mean(0))
        out[k] = contrast - disc.std(0).mean() - ring.std(0).mean() * 0.5
    return out


def count_pips(crop):
    s = spot_scores(crop)
    best, best_v = 1, -1e9
    for n, on in LAYOUT.items():
        off = set(SPOTS) - on
        v = np.mean([s[k] for k in on]) - (np.mean([s[k] for k in off]) if off else 0)
        if v > best_v:
            best, best_v = n, v
    return best
