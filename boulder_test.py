"""巨石紅藍換位實驗（練習模式、空盤、無敵 ON）。

每回合：在格 0–4 放點數 A 的巨石、格 5–9 放點數 B 的巨石，等藍巨石充滿，
一次拖一顆「充滿的藍」到一顆紅巨石上，觸發後 0.8 秒讀兩格的種類／顏色／點數，記成一筆：
    trial_results.csv：時間, 藍點數, 紅點數, 觸發前藍格, 觸發前紅格, 觸發後藍格, 觸發後紅格, 其他格有沒有變
用法：
    python -X utf8 boulder_test.py [每回合秒數，預設 60]
"""
import os as _os
_os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
_os.environ.setdefault("RDBOT_DECK", "巨扭")

import csv
import os
import sys
import time

import core as c
from collect import clear_board
from vision import Classifier, boulder_color

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "trial", "boulder_swap.csv")
DRAG_MS = 150     # 拖曳時間（毫秒）：測「快速拖」會不會改變換位
GAP = 0.3         # 一次觸發後等多久再看下一次（秒）：0 = 連續觸發
ROUNDS = [(1, 1), (3, 3), (6, 6), (7, 7), (2, 5), (5, 2), (1, 7), (7, 1)]


def set_pip(p):
    for _ in range(7):
        c.tap(*c.PIP_MINUS)
        c.sleep(0.12)
    for _ in range(p - 1):
        c.tap(*c.PIP_PLUS)
        c.sleep(0.2)


def read(clf):
    img = c.screencap()
    b = {}
    for i, x, y in c.cells():
        crop = c.crop_cell(img, x, y)
        n, p = clf.predict(crop)
        col = boulder_color(crop) if n == "boulder" else None
        b[i] = (n, p, col)
    return b


def fmt(d):
    n, p, col = d
    return f"{n}{'' if col is None else ':' + col}{p}"


def main():
    secs = float(sys.argv[1]) if len(sys.argv) > 1 else 60
    c.force_layout("practice")
    clf = Classifier()
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    new = not os.path.exists(OUT)
    with open(OUT, "a", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["drag_ms", "gap", "time", "set_blue", "set_red", "pip_blue", "pip_red", "blue_before", "red_before",
                        "blue_after", "red_after", "others_changed"])
        for a, bpip in ROUNDS:
            clear_board()
            set_pip(a)
            for cell in range(5):
                c.swipe(c.PALETTE_X[0], c.PALETTE_Y, c.COLS_X[cell % 5], c.ROWS_Y[cell // 5], 150)
            set_pip(bpip)
            for cell in range(5, 10):
                c.swipe(c.PALETTE_X[0], c.PALETTE_Y, c.COLS_X[cell % 5], c.ROWS_Y[cell // 5], 150)
            c.sleep(1.0)
            print(f"回合 A={a} B={bpip}：", " ".join(fmt(read(clf)[i]) for i in range(10)), flush=True)
            end = time.time() + secs
            n = 0
            while time.time() < end:
                before = read(clf)
                blues = [i for i, d in before.items() if d[0] == "boulder" and d[2] == "charged"]
                reds = [i for i, d in before.items() if d[0] == "boulder" and d[2] == "red"]
                if not blues or not reds:
                    c.sleep(0.5)
                    continue
                # 盡量配不同組合：藍格在 0–4 就找 5–9 的紅，反之亦然
                bl = blues[0]
                other = [r for r in reds if (r < 5) != (bl < 5)] or reds
                rd = other[0]
                c.drag_cell(bl, rd, DRAG_MS)
                c.sleep(0.8)
                after = read(clf)
                changed = [i for i in range(15) if i not in (bl, rd) and after[i][:2] != before[i][:2]]
                setp = lambda i: a if i < 5 else bpip     # 放置時設定的點數（辨識的點數充電時常讀錯）
                row = [DRAG_MS, GAP, time.strftime("%H:%M:%S"), setp(bl), setp(rd), before[bl][1], before[rd][1], fmt(before[bl]), fmt(before[rd]),
                       fmt(after[bl]), fmt(after[rd]), ";".join(map(str, changed))]
                w.writerow(row)
                f.flush()
                n += 1
                print("  ", " ".join(map(str, row)), flush=True)
                c.sleep(GAP)
            print(f"回合 A={a} B={bpip} 共 {n} 次觸發", flush=True)


if __name__ == "__main__":
    main()
