"""練習模式下自動擺骰子，收集 (種類, 點數) 模板到 templates/。

用法：先進練習模式，盤面清空，然後執行 python collect.py
"""
import os
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import numpy as np

import core as c

from bot import DICE as NAMES  # 牌組順序 = 調色盤順序（換牌組用 RDBOT_DECK）
OUT = os.path.join(os.path.dirname(__file__), "templates")
SHOTS = 3


def clear_board():
    for _, x, y in c.cells():
        c.swipe(x, y, *c.TRASH, 150)
    c.sleep(0.4)


def main():
    c.force_layout("practice")
    os.makedirs(OUT, exist_ok=True)
    clear_board()
    for _ in range(7):
        c.tap(*c.PIP_MINUS)
        c.sleep(0.15)
    for pip in range(1, 8):
        if pip > 1:
            c.tap(*c.PIP_PLUS)
            c.sleep(0.3)
        # 一次只擺一種骰子，避免轉換/小丑效果把位置換掉
        for t in range(5):
            slots = [t * 3 + k for k in range(3)]
            for n, cell in enumerate(slots):
                c.swipe(c.PALETTE_X[t], c.PALETTE_Y, c.COLS_X[cell % 5], c.ROWS_Y[cell // 5], 200)
                if n == 0:
                    # 先收單獨一顆的樣子（月骰 3 顆以上會變「活躍」外觀，兩種都要）
                    c.sleep(0.8)
                    img = c.screencap()
                    np.save(os.path.join(OUT, f"{NAMES[t]}_{pip}_{cell}_solo.npy"),
                            c.crop_cell(img, c.COLS_X[cell % 5], c.ROWS_Y[cell // 5]))
            c.sleep(0.8)
            for s in range(SHOTS):
                img = c.screencap()
                for i in slots:
                    crop = c.crop_cell(img, c.COLS_X[i % 5], c.ROWS_Y[i // 5])
                    np.save(os.path.join(OUT, f"{NAMES[t]}_{pip}_{i}_{s}.npy"), crop)
                c.sleep(0.5)
            for i in slots:
                c.swipe(c.COLS_X[i % 5], c.ROWS_Y[i // 5], *c.TRASH, 150)
            c.sleep(0.4)
        print("pip", pip, "done")
    # 空格模板（已有就不重收）
    if not os.path.exists(os.path.join(OUT, "empty_0_0_0.npy")):
        img = c.screencap()
        for i, x, y in c.cells():
            np.save(os.path.join(OUT, f"empty_0_{i}_0.npy"), c.crop_cell(img, x, y))


if __name__ == "__main__":
    main()
