"""練習模式：照 bot.LAYOUT_GRID 把整盤擺成 7 點，用來測試腳本。
巨石擺下去紅藍是隨機的，擺了就不動（不丟掉重擺）。
"""
import os as _os
_os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import core as c
from bot import WANT, DICE, KEEP_MELODY
from vision import Classifier

TARGET = dict(WANT)
if KEEP_MELODY > 0 and "melody" in DICE:
    non_warp = [i for i in range(14, -1, -1) if TARGET[i] != "warp"]
    for i in non_warp[:KEEP_MELODY]:
        TARGET[i] = "melody"
WANT_NAME = {w: ("boulder" if w.startswith("boulder_") else w) for w in set(TARGET.values())}
PALETTE = {w: DICE.index(n) for w, n in WANT_NAME.items()}   # 調色盤順序 = 牌組順序


def main(pip=7):
    c.force_layout("practice")
    clf = Classifier(names=DICE)
    for _ in range(7):
        c.tap(*c.PIP_MINUS)
    for _ in range(pip - 1):
        c.tap(*c.PIP_PLUS)
    c.sleep(0.3)
    board = clf.read_board(c.screencap())
    for i in range(15):
        want = TARGET[i]
        x, y = c.COLS_X[i % 5], c.ROWS_Y[i // 5]
        if board[i][0] == WANT_NAME[want] and board[i][1] == pip:
            continue  # 已經擺好，不動
        if board[i][0] != "empty":
            print(i, "格子不是空的，跳過")
            continue
        c.swipe(c.PALETTE_X[PALETTE[want]], c.PALETTE_Y, x, y, 150)
        c.sleep(0.3)
        print(i, want, "ok")
    print(clf.read_board(c.screencap()))


if __name__ == "__main__":
    main()
