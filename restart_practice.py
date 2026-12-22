"""重開練習模式並打開無敵（從練習模式畫面開始）。
流程：右上離開 → 結束 → 確認 → 大廳 → 對戰模式 → 練習模式 → 無敵 ON。
"""
import os as _os
_os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")   # 多執行緒時 OpenBLAS 偶爾要不到記憶體而當掉


import core as c


def invincible_on(img):
    """「ON」是綠字；OFF 時這區沒有綠色。"""
    px = img[40:68, 178:222, :3]
    return int(((px[:, :, 1] > 180) & (px[:, :, 0] < 120)).sum()) > 10


def leave():
    c.tap(516, 399); c.sleep(1.5)     # 離開
    c.tap(380, 593); c.sleep(4)       # 結束
    c.tap(270, 866); c.sleep(20)      # 確認 → 回大廳（會重新載入）


def rdtv_open(img):
    """大廳的「RD TV」公告（YouTube 影片連結）開著：右上白色 X 鈕亮、下方對戰／合作鈕被蓋暗。
    2026-12-18：雷電重開後會跳出來，盲點會點到影片連結開瀏覽器。"""
    x = img[55:85, 467:497, :3].mean(axis=(0, 1))
    coop = img[740:790, 300:500, :3].mean(axis=(0, 1))
    return x.min() > 180 and coop.max() < 70


def popup_x(img):
    """大廳上有視窗開著時，右上角白圈 X 的位置；沒有就 None。
    對戰模式選單在 (475, 64)、友誼賽視窗在 (475, 299)（2026-12-23 實測）。"""
    for x, y in ((475, 64), (475, 299)):
        ring = [img[y + dy, x + dx, :3].min() for r in (14, 18) for dx, dy in ((r, 0), (-r, 0), (0, r), (0, -r))]
        if min(ring) > 240 and img[y, x, :3].max() < 170:
            return x, y
    return None


def enter():
    """從大廳進練習模式並開無敵。不在大廳就不點（載入中、公告、別的 app 都可能點錯）。"""
    for _ in range(30):                  # 先等到真的是大廳；有 RD TV 公告就按右上 X 關掉
        img = c.screencap()
        if screen_state(img) == "lobby":
            break
        if screen_state(img) != "practice" and rdtv_open(img):
            c.tap(482, 70)
            print("關掉 RD TV 公告")
        elif popup_x(img):
            c.tap(*popup_x(img))
        c.sleep(2)
    else:
        print("等不到大廳，不點")
        return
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
    r, g, b = img[100:250:2, 300:500:2, :3].mean(axis=(0, 1))
    if g > 55 and b > 80 and g > r + 30:
        return "practice"
    # 大廳：下方橘色「對戰模式」＋藍色「合作模式」按鈕（2026-12-18 實測 (235,145,51)／(91,147,198)）。
    # 舊判斷（上方深紫）會把「正在載入」的紫色畫面也當成大廳 → 盲點到公告的影片連結開了瀏覽器
    pvp = img[740:790:2, 40:250:2, :3].mean(axis=(0, 1))
    coop = img[740:790:2, 300:500:2, :3].mean(axis=(0, 1))
    if pvp[0] > 200 and pvp[2] < 100 and coop[2] > coop[0] + 60 and coop[2] > 150:
        return "lobby"
    return "other"


def wait_state(want, timeout=60):
    """等畫面變成 want；等大廳時若有公告或視窗先按右上 X 關掉，結算畫面卡住就點確認。
    等練習模式時什麼都不點：對戰模式選單還開著的話，確認鈕的位置正好是「友誼賽 創建房間」。"""
    t = 0
    while t < timeout:
        img = c.screencap()
        st = screen_state(img)
        if st == want:
            return True
        if want == "lobby" and st == "other" and rdtv_open(img):
            c.tap(482, 70)
            print("關掉 RD TV 公告", flush=True)
        elif want == "lobby" and popup_x(img):
            c.tap(*popup_x(img))
        elif want == "lobby" and st == "other" and t and t % 10 == 0:
            c.tap(270, 866)               # 結算畫面的確認
        c.sleep(2)
        t += 2
    return False


_CLF = None


def empty_count():
    global _CLF
    c.force_layout("practice")
    if _CLF is None:
        from vision import Classifier
        _CLF = Classifier()
    return sum(d[0] == "empty" for d in _CLF.read_board(c.screencap()).values())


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
