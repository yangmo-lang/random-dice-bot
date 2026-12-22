"""45+ 回合「回合數讀不到 → 依橫幅推算單雙數」與黑盒子寫檔的測試。純邏輯，不用錄影。

跑法：OPENBLAS_NUM_THREADS=1 python -X utf8 tests/test_wave_infer.py
"""
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import numpy as np

import blackbox
import bot as B

IMG = np.zeros((960, 540, 3), np.uint8)


def check(name, cond):
    print(("通過 " if cond else "失敗 ") + name)
    if not cond:
        raise SystemExit(1)


class Feed:
    """把 bot 的畫面判斷換成假的：每次 update 指定回合數、卡牌、橫幅。"""

    def __init__(self):
        self.v = dict(wave=None, cb=None, banner=False)
        self.old = {}
        fakes = dict(wave_number=lambda img: self.v["wave"], card_bonus=lambda img: self.v["cb"],
                     wave_banner=lambda img: self.v["banner"], late_mode=lambda img: True,
                     boss_info=lambda img, check_icon=True: (0, False, False),
                     path_zones=lambda img: {}, white_zones=lambda img: {"exit": 0})
        for k, f in fakes.items():
            self.old[k] = getattr(B, k)
            setattr(B, k, f)
        self.wb = B.WaveBossTracker()
        self.t = 1000.0
        self.acts = []

    def run(self, secs, wave, cb, banner=False):
        self.v.update(wave=wave, cb=cb, banner=banner)
        for _ in range(int(round(secs / 0.125))):
            self.t += 0.125
            self.acts += self.wb.update_wave(IMG, self.t)[0]

    def close(self):
        for k, f in self.old.items():
            setattr(B, k, f)


def warm(f):
    f.run(1, 841, 18, True)
    f.run(15, 841, 18)
    f.run(1, 842, 6, True)
    f.run(18, 842, 6)
    check("正常讀到 842：小怪波", f.wb.wave_state == "pre")


def t_843_missed():
    for bad, name in ((43, "漏讀成 43"), (None, "讀不到")):
        f = Feed()
        try:
            warm(f)
            f.run(1, bad, None, True)
            check(f"843 {name}、卡牌也不認得：橫幅推算成王波", f.wb.wave_state == "boss")
            check("留下推算紀錄", any("依橫幅推算為回合 843" in a for a in f.acts))
            f.run(14, bad, None)
            check("整波維持王波", f.wb.wave_state == "boss")
            f.run(1, bad, None, True)
            check("下一次橫幅推算成 844 小怪波", f.wb.wave_state == "pre")
            f.run(1, 845, None, True)
            check("又讀得到時以讀到的為準", f.wb.wave_state == "boss" and f.wb._banner_edges == 0)
        finally:
            f.close()


def t_number_before_banner():
    f = Feed()
    try:
        warm(f)
        f.run(0.5, 843, None)                  # 數字比橫幅早換
        f.run(1, None, None, True)             # 橫幅出現時剛好讀不到
        check("數字先換、橫幅後到：不多算一回合", f.wb.wave_state == "boss")
        f.run(5, None, None)
        check("之後讀不到仍是王波", f.wb.wave_state == "boss")
    finally:
        f.close()


def t_flicker():
    f = Feed()
    try:
        warm(f)
        f.run(3, None, None)
        check("沒有新橫幅只是讀不到：維持原狀態", f.wb.wave_state == "pre")
        check("沒有推算", not any("依橫幅推算" in a for a in f.acts))
    finally:
        f.close()


def t_blackbox():
    d = tempfile.mkdtemp()
    try:
        bb = blackbox.BlackBox(d)
        rng = np.random.default_rng(0)
        for k in range(60):
            bb.feed(rng.integers(0, 255, IMG.shape, np.uint8), k * 0.125)
        check("緩衝只留最近 5 秒", len(bb.ring) == 20)
        p = bb.dump("layout", IMG, now=7.5, info="x")
        bb.flush(10)
        check("事故回放完整寫出", len(os.listdir(p)) == 22)
        check("20 秒內同原因不重複存", bb.dump("layout", IMG, now=10) is None)
    finally:
        shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    for t in (t_843_missed, t_number_before_banner, t_flicker, t_blackbox):
        t()
    print("全部通過")
