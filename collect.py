"""練習模式下自動擺骰子，收集 (種類, 點數) 模板到 templates/。

用法：先進練習模式，盤面清空，然後執行：
    python -X utf8 collect.py                                    # 收集目前牌組全部 5 顆骰子
    RDBOT_DECK=巨扭（旋律） python -X utf8 collect.py --only melody  # 只收集指定單一顆新骰子（約 15 秒）
"""
import os
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import argparse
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
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", help="只收集指定單一骰子（例如 melody），不重收其他 4 顆")
    ap.add_argument("--index", type=int, default=0, help="雷電模擬器編號（0=本、1=非本）")
    ap.add_argument("--slot", type=int, default=None, help="手動指定調色盤第幾格（0–4），搭配 --only 使用")
    args = ap.parse_args()
    if args.index != 0:
        c.LD_INDEX = args.index
        c.DEVICE = f"127.0.0.1:{5555 + 2 * args.index}"
        c._MONKEY.PORT_PC = 11080 + args.index
        c.reset_capture()
    if args.only:
        if args.slot is not None:
            targets = [(args.slot, args.only)]
        elif args.only in NAMES:
            targets = [(NAMES.index(args.only), args.only)]
        else:
            raise SystemExit(f"目前牌組 {NAMES} 裡沒有 {args.only}（請設定環境變數 RDBOT_DECK 或加 --slot）")
    else:
        targets = [(t, NAMES[t]) for t in range(5)]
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
        # 一次只擺一種骰子，避免轉換/小丑/旋律效果把位置換掉
        for t, dice_name in targets:
            slots = [t * 3 + k for k in range(3)]
            for n, cell in enumerate(slots):
                c.swipe(c.PALETTE_X[t], c.PALETTE_Y, c.COLS_X[cell % 5], c.ROWS_Y[cell // 5], 200)
                if n == 0:
                    # 先收單獨一顆的樣子（月骰 3 顆以上會變「活躍」外觀，兩種都要）
                    c.sleep(0.8)
                    img = c.screencap()
                    np.save(os.path.join(OUT, f"{dice_name}_{pip}_{cell}_solo.npy"),
                            c.crop_cell(img, c.COLS_X[cell % 5], c.ROWS_Y[cell // 5]))
            c.sleep(0.8)
            for s in range(SHOTS):
                img = c.screencap()
                for i in slots:
                    crop = c.crop_cell(img, c.COLS_X[i % 5], c.ROWS_Y[i // 5])
                    np.save(os.path.join(OUT, f"{dice_name}_{pip}_{i}_{s}.npy"), crop)
                c.sleep(0.5)
            for i in slots:
                c.swipe(c.COLS_X[i % 5], c.ROWS_Y[i // 5], *c.TRASH, 150)
            c.sleep(0.4)
        print("pip", pip, "done", flush=True)
    # 空格模板（已有就不重收）
    if not os.path.exists(os.path.join(OUT, "empty_0_0_0.npy")):
        img = c.screencap()
        for i, x, y in c.cells():
            np.save(os.path.join(OUT, f"empty_0_{i}_0.npy"), c.crop_cell(img, x, y))


if __name__ == "__main__":
    main()
