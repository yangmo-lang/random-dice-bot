"""重開練習模式並打開無敵（從練習模式畫面開始）。
流程：右上離開 → 結束 → 確認 → 大廳 → 對戰模式 → 練習模式 → 無敵 ON。
"""
import os as _os
_os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")   # 多執行緒時 OpenBLAS 偶爾要不到記憶體而當掉

import numpy as np

import core as c


def invincible_on(img):
    """「ON」是綠字；OFF 時這區沒有綠色。"""
    px = img[40:68, 178:222].reshape(-1, 3).astype(int)
    return ((px[:, 1] > 180) & (px[:, 0] < 120)).sum() > 10


def leave():
    c.tap(516, 399); c.sleep(1.5)     # 離開
    c.tap(380, 593); c.sleep(4)       # 結束
    c.tap(270, 866); c.sleep(20)      # 確認 → 回大廳（會重新載入）


def enter():
    """從大廳進練習模式並開無敵。"""
    # 剛回大廳時畫面還在跑動畫，點擊常被吃掉 → 沒進到練習就整套重點
    for _ in range(4):
        c.tap(270, 905); c.sleep(2)   # 戰鬥分頁
        c.tap(145, 765); c.sleep(2)   # 對戰模式（會跳出子選單）
        c.tap(122, 832)               # 練習模式
        if wait_state("practice", 25):
            break
        c.tap(270, 905); c.sleep(3)   # 關掉可能開著的子選單，再來一次
    c.sleep(1.5)
    for _ in range(3):
        if invincible_on(c.screencap()):
            break
        c.tap(195, 53); c.sleep(1)
    print("無敵", "ON" if invincible_on(c.screencap()) else "OFF")


def screen_state(img):
    """practice = 練習模式畫面（上半部藍綠色），lobby = 大廳（深紫），其他 = 載入／結算中。"""
    r, g, b = img[100:250, 300:500].reshape(-1, 3).astype(int).mean(0)
    if g > 55 and b > 80 and g > r + 30:
        return "practice"
    if b > r + 15 and g < 40:
        return "lobby"
    return "other"


def wait_state(want, timeout=60):
    """等畫面變成 want；結算畫面卡住就點確認。"""
    t = 0
    while t < timeout:
        st = screen_state(c.screencap())
        if st == want:
            return True
        if st == "other" and t and t % 10 == 0:
            c.tap(270, 866)               # 結算畫面的確認
        c.sleep(2)
        t += 2
    return False


def empty_count():
    from vision import Classifier
    return sum(d[0] == "empty" for d in Classifier().read_board(c.screencap()).values())


def fresh(tries=3):
    """不管現在在大廳還是練習模式，都弄成「練習模式、空盤、無敵 ON」。"""
    for n in range(tries):
        st = screen_state(c.screencap())
        if st == "practice":
            if n == 0 or empty_count() < 15:
                c.tap(516, 399); c.sleep(1.5)     # 離開
                c.tap(380, 593); c.sleep(3)       # 結束
                c.tap(270, 866)                   # 確認
                wait_state("lobby", 60)
                c.sleep(5)                        # 大廳剛出來還在載入
            else:
                print("練習模式就緒：空盤", flush=True)
                return True
        elif st == "other":
            wait_state("lobby", 40)
        if screen_state(c.screencap()) == "lobby":
            enter()
            wait_state("practice", 20)
        if screen_state(c.screencap()) == "practice" and empty_count() == 15:
            print("練習模式就緒：空盤", flush=True)
            return True
        print(f"第 {n + 1} 次沒進到空盤練習，重試", flush=True)
    print("進不了練習模式，請手動確認畫面", flush=True)
    return False


def main():
    leave()
    enter()


if __name__ == "__main__":
    import sys
    if "--enter" in sys.argv:
        enter()
    elif "--fresh" in sys.argv:
        sys.exit(0 if fresh() else 1)
    else:
        main()
