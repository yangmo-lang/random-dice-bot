"""補收巨石在各種充電狀態下的模板（練習模式）。"""
import os

import numpy as np

import core as c
from collect import OUT, clear_board


def main():
    clear_board()
    for _ in range(7):
        c.tap(*c.PIP_MINUS)
        c.sleep(0.15)
    for pip in range(1, 8):
        if pip > 1:
            c.tap(*c.PIP_PLUS)
            c.sleep(0.3)
        slots = list(range(10))
        for cell in slots:
            c.swipe(c.PALETTE_X[0], c.PALETTE_Y, c.COLS_X[cell % 5], c.ROWS_Y[cell // 5], 150)
        for s in range(8):
            c.sleep(1.0)
            img = c.screencap()
            for i in slots:
                crop = c.crop_cell(img, c.COLS_X[i % 5], c.ROWS_Y[i // 5])
                np.save(os.path.join(OUT, f"boulder_{pip}_{i}_c{s}.npy"), crop)
        clear_board()
        print("pip", pip, "done")


if __name__ == "__main__":
    main()
