"""畫面判斷規則的回歸測試（用本機錄影 mon3/、mon4/；錄影不在就跳過，錄影不上傳 GitHub）。

跑法：OPENBLAS_NUM_THREADS=1 python -X utf8 tests/test_rules.py
"""
import glob
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
os.chdir(ROOT)
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import numpy as np
from PIL import Image

import bot as B
import core as c

MON4 = sorted(glob.glob("mon4/*.jpg"), key=lambda f: float(os.path.basename(f)[:-4]))
MON3 = sorted(glob.glob("mon3/m*.png"))
LATE_DIR = os.path.join(os.path.dirname(ROOT), "RD_private", "late_20261222")   # 第 73–105 回合錄影（只在本機）


def load(f):
    return np.asarray(Image.open(f).convert("RGB"))


def check(name, cond, detail=""):
    print(("通過 " if cond else "失敗 ") + name + (f"（{detail}）" if detail and not cond else ""))
    if not cond:
        raise SystemExit(1)


def t_wave_number():
    seq = [B.wave_number(load(f)) for f in MON4]
    check("mon4 回合數全讀得到", seq.count(None) == 0, f"{seq.count(None)} 張讀不到")
    jumps = [(i, seq[i - 1], seq[i]) for i in range(1, len(seq)) if seq[i] not in (seq[i - 1], seq[i - 1] + 1)]
    check("mon4 回合數連續（只會 +1）", not jumps, str(jumps[:3]))
    check("mon4 第 15 回合有出現", 15 in seq)
    m3 = [B.wave_number(load(f)) for f in MON3]
    got = [n for n in m3 if n is not None]
    check("mon3 回合數遞增到 56", got == sorted(got) and got[-1] == 56, str(got[-5:]))


def t_banner_and_field():
    c.force_layout("coop")
    # 只看對戰畫面：魔劍選主人選單會讓整個畫面變暗、也會被當成橫幅，但那時 in_battle 是 False、bot 暫停
    ban = [f for f in MON4 if B.wave_banner(load(f)) and B.in_battle(load(f))]
    check("mon4 回合橫幅約每 20 秒一張（≥15 張）", len(ban) >= 15, str(len(ban)))
    warp = sum(B.field(load(f))[1] for f in ban)
    check("橫幅幀幾乎不判成怪在扭曲範圍（≤2）", warp <= 2, str(warp))
    a = load("mon4/1797424119.81.jpg")       # 142 血小怪站在左路轉角：背景相減抓不到，白字抓得到
    check("小怪（白字）算有怪", B.field(a)[0])


def t_late_knight():
    late = [f for f in MON3 if B.late_mode(load(f))]
    check("mon3 有 45 回合後畫面", len(late) >= 20, str(len(late)))
    odd = [(f, n) for f, n in ((f, B.wave_number(load(f))) for f in late) if n % 2]
    bad = [(f, n) for f, n in odd if B.late_boss_icon(load(f))[0] != B.boss_kind(n)]
    check("45 回合後 boss 回合的圖示照固定 9 隻輪替", len(odd) >= 10 and not bad, str(bad[:3]))
    hits = {B.wave_number(load(f)) for f in late if any(B.boss_info(load(f))[1:])}
    check("45 回合後只有第 50、51 回合認成騎士", hits == {50, 51}, str(hits))
    early = sum(B.boss_info(load(f))[1] for f in MON4)
    check("前期騎士圖示認得出來（mon4 ≥50 張）", early >= 50, str(early))
    wrong = [f for f in MON4 + MON3 if (B.wave_number(load(f)) or 0) <= 45 and B.late_mode(load(f))]
    check("45 回合以前不會判成 45 回合後", not wrong, str(wrong[:3]))


def t_late_brown_sky():
    """2026-12-22 第 73–76、101–105 回合天空是褐色，舊的 late_mode 整回合都判錯。"""
    fs = sorted(glob.glob(LATE_DIR + "/late_*.jpg"))[::5]
    if not fs:
        print("跳過褐色天空（找不到高回合錄影）")
        return
    miss, bad, seen = [], [], set()
    for f in fs:
        img = load(f)
        n, k = B.wave_number(img), B.late_boss_icon(img)[0]
        if not B.late_mode(img):
            miss.append(f)
        if n % 2 and k:
            seen.add(n)
            if k != B.boss_kind(n):
                bad.append((n, k))
    check(f"高回合 {len(fs)} 張全部判成 45 回合後", not miss, str(miss[:3]))
    check("boss 回合認得出來的圖示全部照固定輪替", len(seen) >= 14 and not bad, f"{sorted(seen)} {bad[:3]}")


def t_boss_gone_zones():
    c.force_layout("coop")
    # mon4 第 1 隻 boss 20:28:44 從左上出生、20:28:54 被隊友打掉 → 之後左路回到沒怪
    before, after = "mon4/1797424131.82.jpg", "mon4/1797424134.82.jpg"   # 20:28:51 boss 還在、20:28:54 已被打掉
    if not (os.path.exists(before) and os.path.exists(after)):
        print("跳過 boss 消失（找不到幀）")
        return
    zb, za = B.path_zones(load(before)), B.path_zones(load(after))
    check("boss 還在時左路高於 BOSS_GONE_PX", zb["left"] >= B.BOSS_GONE_PX, str(zb))
    check("boss 被打掉後整條路低於門檻", za["left"] < B.BOSS_GONE_PX and za["band"] < B.BAND_ON_PX and za["exit"] < 600, str(za))


def t_boss_in_warp_fast():
    c.force_layout("coop")
    # 第 10 回合下方 boss 剛踏進格 10 扭曲範圍（20:30:19）與上方 boss 到格 0 轉角（20:30:31）都要立刻超過 BOSS_WARP_PX
    for label, path in (("下方 boss 剛進扭曲範圍", "mon4/1797424219.85.jpg"),
                        ("上方 boss 到轉角扭曲範圍", "mon4/1797424231.85.jpg")):
        if not os.path.exists(path):
            continue
        z = B.path_zones(load(path))
        check(f"{label}立刻達 BOSS_WARP_PX", z["warp"] >= B.BOSS_WARP_PX, str(z))


if __name__ == "__main__":
    if not MON4 or not MON3:
        print("找不到 mon3/ 或 mon4/ 錄影，跳過")
        sys.exit(0)
    B.apply_deck("巨扭")
    for f in (t_wave_number, t_banner_and_field, t_late_knight, t_late_brown_sky, t_boss_gone_zones, t_boss_in_warp_fast):
        f()
    print("全部通過")
