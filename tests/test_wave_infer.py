"""45+ 回合「回合數讀不到 → 依橫幅推算單雙數」、boss 固定輪替與黑盒子寫檔的測試。純邏輯，不用錄影。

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


def t_boss_order():
    check("第 5–45 回合每 5 回合一隻，9 種各出一次", [B.boss_kind(w) for w in range(5, 46, 5)] == list(range(1, 10)))
    check("不是 boss 的回合沒有種類", all(B.boss_kind(w) is None for w in (None, 1, 4, 14, 46, 100, 842)))
    kn = [w for w in range(1, 900) if B.boss_kind(w) == B.KNIGHT_KIND]
    check("騎士在 15、51、69、87、105…843", kn[:5] == [15, 51, 69, 87, 105] and 843 in kn and all(w % 18 == 15 for w in kn))
    check("第 79 回合是第 26 隻", B.boss_no(79) == 26)


def t_late_knight():
    f = Feed()
    try:
        f.run(16, 49, 6)
        check("中途開跑也接得上隻數", any("第 11 隻、回合 49）：等 boss 出場（牛角面具）" in a for a in f.acts))
        f.run(16, 50, 2)
        check("第 50 回合就知道下一隻是騎士", f.wb.knight_next)
        f.run(16, 51, 6)
        check("第 51 回合標成騎士", any("第 12 隻、回合 51）：等 boss 出場（騎士）" in a for a in f.acts))
        f.run(16, 52, 2)
        check("下一隻不是騎士就解除", not f.wb.knight_next)
        f.run(16, 53, 6)
        check("第 53 回合是三孔菱形", any("回合 53）：等 boss 出場（三孔菱形）" in a for a in f.acts))
        f.run(16, 86, 2)
        f.run(16, None, 6)
        check("第 87 回合讀不到數字也知道是騎士", any("第 30 隻）：等 boss 出場（騎士）" in a for a in f.acts))
    finally:
        f.close()


def t_icon_check():
    f = Feed()
    old = B.late_boss_icon
    seen = []
    try:
        B.late_boss_icon = lambda img: (seen.append(f.t), (4, 0.99, 0.2))[1]
        f.run(16, 52, 2)                       # 52 顯示的是 53 的三孔菱形：相符
        check("換回合 2.5 秒後才認圖示，相符就不再重複認", len(seen) == 1 and seen[0] - 1000 >= 2.5)
        B.late_boss_icon = lambda img: (3, 0.99, 0.2)
        f.run(16, 56, 2)                       # 56 應該顯示 57 的笑臉，看到騎士
        bad = [a for a in f.acts if "圖示跟固定輪替不符" in a]
        check("圖示不符：只報一次，並當成騎士", bad == ["boss 圖示跟固定輪替不符：回合 56 應該是笑臉，看到的是騎士"]
              and f.wb.knight_next)
        B.late_boss_icon = lambda img: (None, 0.3, 0.0)
        f.run(16, 58, 2)
        check("認不出來不亂報", len([a for a in f.acts if "圖示跟固定輪替不符" in a]) == 1)
    finally:
        B.late_boss_icon = old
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
    for t in (t_843_missed, t_number_before_banner, t_flicker, t_boss_order, t_late_knight, t_icon_check, t_blackbox):
        t()
    print("全部通過")
