"""監控面板的資料輸出：bot 每輪呼叫 Dash.update()，寫 dash/state.json（和每 2 秒一張截圖）。
面板網頁在 dash/index.html，用 `python -m http.server 8765 -d dash` 開。"""
import json
import os
import time

import numpy as np
from PIL import Image

DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dash")
CATS = ["召喚", "升級", "巨石觸發", "合成", "小丑", "轉換", "分解", "魔劍", "卡住", "沒反應"]


def _cat(msg):
    for k in CATS:
        if k in msg:
            return k
    return "其他"


class Dash:
    def __init__(self, want, zh, color_zh):
        os.makedirs(DIR, exist_ok=True)
        self.want, self.zh, self.color_zh = want, zh, color_zh
        self.start = time.time()
        self.counts = {k: 0 for k in CATS}
        self.history = []      # [秒, 正確格數]
        self.log = []
        self.best = 0
        self.last_shot = 0.0
        self.last_write = 0.0

    def update(self, img, board, keepers, acts, timers):
        now = time.time()
        t = round(now - self.start, 1)
        for a in acts:
            k = _cat(a)
            self.counts[k] = self.counts.get(k, 0) + 1
        if acts:
            self.log.append([time.strftime("%H:%M:%S"), "；".join(acts)])
            self.log = self.log[-40:]
        n = len(keepers)
        self.best = max(self.best, n)
        if not self.history or t - self.history[-1][0] >= 1.0:
            self.history.append([t, n])
            if len(self.history) > 2000:
                # 長時間跑：每秒一筆會無限長，每次寫 state.json 都要整段重寫 → 超過就隔一筆刪一筆（舊的越來越粗）
                self.history = self.history[::2]
        cells = []
        for i in range(15):
            d = board[i]
            cells.append({
                "want": self.want[i], "name": d[0], "pip": d[1], "color": d[2],
                "label": self.zh.get(d[0], d[0]) + self.color_zh.get(d[2], "") + (str(d[1]) if d[1] else ""),
                "ok": i in keepers,
            })
        if not acts and now - self.last_write < 1.0:
            return             # 沒新動作就最多每秒寫一次，少一點磁碟 IO
        self.last_write = now
        state = {"t": t, "correct": n, "best": self.best, "cells": cells,
                 "counts": self.counts, "history": self.history, "log": self.log[::-1],
                 "timers": timers, "updated": time.strftime("%H:%M:%S")}
        tmp = os.path.join(DIR, "state.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False)
        os.replace(tmp, os.path.join(DIR, "state.json"))
        if img is not None and now - self.last_shot > 10.0:
            self.last_shot = now
            Image.fromarray(np.asarray(img)[380:760]).save(os.path.join(DIR, "screen.tmp.png"),
                                                            compress_level=1)   # 壓縮少一點，省 CPU
            os.replace(os.path.join(DIR, "screen.tmp.png"), os.path.join(DIR, "screen.png"))
