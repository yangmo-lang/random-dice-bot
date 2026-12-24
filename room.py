"""iPad 版：輸入房號自動進房。大廳 → 合作模式 → 與好友一起 → 加入 → 打房號 → 等房主開始。

座標和顏色是 2026-12-24 在 iPad mini 6 上量的。「540 座標」= 置中的 540x960 對戰畫面；只有鍵盤用整張畫面。
bot、restart_practice 到用的時候才 import：phone.run 會把它們清掉重載。
"""
import time

import numpy as np

import phone

X_RING = (89, 108, 140)         # 對話框右上角灰藍色的 X 圈
ORANGE = (247, 178, 12)         # 黃色按鈕
# 有 X 圈的對話框：(狀態, X 圈中心, 另外要符合的點和顏色)。照順序判斷
DIALOGS = (
    ("modes", (527, 103), (((375, 358), (255, 172, 0)),)),
    ("pvp", (475, 63), ()),
    ("coop", (475, 147), ()),
    ("host", (475, 174), ()),
    ("wait", (475, 261), (((195, 593), (231, 234, 240)), ((115, 448), (231, 235, 240)))),
    ("join", (475, 272), (((195, 593), ORANGE), ((115, 448), (198, 207, 221)))),
    ("friend", (475, 293), (((85, 575), ORANGE), ((300, 575), ORANGE))),
)
NAMES = {"lobby": "大廳", "modes": "合作模式清單", "coop": "合作模式", "friend": "與好友一起",
         "pvp": "對戰模式選單", "result": "結算畫面", "wait": "原本的房間"}
# 這個畫面要點哪裡（540 座標）
TAPS = {"lobby": (395, 765), "modes": (425, 358), "coop": (160, 805), "friend": (380, 560),
        "pvp": (475, 63), "result": (270, 866), "wait": (475, 261)}
FIELD, CONFIRM = (270, 448), (270, 593)
RDTV_X = (482, 70)
IN_BATTLE = "正在對戰，打完再換房"

POLL = 0.2                  # 隔幾秒看一次畫面
AFTER_TAP = 0.5             # 點完先等一下，點之前的圖不要拿來判斷
STALE = 1.5                 # 點完這麼久都沒有新畫面 = 畫面真的沒變，用手上這張
RETAP = 2.5                 # 同一個畫面幾秒內不重點
RESULT_WAIT = 6.0           # 結算點完要載入回大廳
MAX_TAPS = 4
AWAY_LIMIT = 15.0
UNKNOWN_LIMIT = 20.0
KB_WAIT, KB_GONE, ENTER_WAIT = 5.0, 3.0, 8.0
BACKSPACES, BACK_GAP, DIGIT_GAP = 8, 0.12, 0.15


def _x(img, x, y):
    d = np.abs(img[y - 9:y + 10, x - 9:x + 10, :3].astype(np.int16) - X_RING)
    return (d.max(axis=2) < 12).mean() >= 0.4


def _near(img, p, color):
    x, y = p
    return np.abs(img[y - 3:y + 4, x - 3:x + 4, :3].mean(axis=(0, 1)) - color).max() < 25


def screen(img):
    """540x960 RGB → 現在是哪個畫面；都不像回 "?"。"""
    for name, at, more in DIALOGS:
        if _x(img, *at) and all(_near(img, p, c) for p, c in more):
            return name
    if _near(img, (205, 866), (247, 175, 18)) and img[863:870, 97:104, :3].mean(axis=(0, 1)).max() < 80:
        return "result"
    import restart_practice
    if restart_practice.screen_state(img) == "lobby":
        return "lobby"
    import bot
    return "battle" if bot.in_battle(img) else "?"


def _runs(row, least):
    """一列裡寬度超過 least 的白色連續段 [(左, 右)]。"""
    edge = np.flatnonzero(np.diff(np.concatenate(([False], row, [False])).astype(np.int8)))
    return [(a, b) for a, b in zip(edge[::2], edge[1::2]) if b - a > least]


def _number_row(row, width):
    """是數字列的話回 12 段的中心。第 12 段是 ⌫，圖示會把它切短，寬度和間距不看它。"""
    runs = _runs(row, 0.03 * width)
    if len(runs) != 12:
        return None
    w = np.array([b - a for a, b in runs[:11]])
    centers = np.array([(a + b - 1) / 2 for a, b in runs])
    gap = np.diff(centers[:11])
    if (np.abs(w - np.median(w)) >= 0.2 * np.median(w)).any():
        return None
    if (np.abs(gap - np.median(gap)) >= 0.1 * np.median(gap)).any():
        return None
    return centers


def keyboard(full):
    """整張 RGB → ({數字: (x, y)}, ⌫ 的位置, 藍色打勾的位置)；沒有螢幕鍵盤（或認不得）回 None。"""
    H, W = full.shape[:2]
    white = (full[:, :, :3] > 238).all(axis=2)
    for top in range(int(0.55 * H), H):
        centers = _number_row(white[top], W)
        if centers is not None:
            break
    else:
        return None
    # 字會把中間幾列切斷，改看鍵的左側（字蓋不到）往下白到哪裡。第二排符號也是 12 鍵，不能用「最後一個像數字列的列」
    runs = _runs(white[top], 0.03 * W)[:10]
    side = [int(x - 0.35 * np.median([b - a for a, b in runs])) for x in centers[:10]]
    below = white[top + 4:, side]           # 最上面幾列是圓角
    bottom = top + 3 + float(np.median(np.where(below.all(axis=0), len(below), below.argmin(axis=0))))
    y = (top + bottom) / 2
    y0 = max(0, int(y - 0.16 * H))
    area = full[y0:int(y - 0.05 * H), :, :3]
    r, g, b = area[:, :, 0], area[:, :, 1], area[:, :, 2]
    ys, xs = np.nonzero((r < 90) & (g > 90) & (g < 170) & (b > 180))
    if len(xs) <= 100:
        return None
    keys = {d: (float(x), y) for d, x in zip("1234567890", centers)}
    back = (float(centers[10] + np.median(np.diff(centers[:11]))), y)
    return keys, back, (float(np.median(xs)), float(y0 + np.median(ys)))


class _Screen:
    """看和點。"""

    def __init__(self, bridge):
        self.bridge = bridge
        self.full, self.view, self.stale = None, None, 0.0
        self.confirmed = False      # 按過「確認」了：之後看到等待開始才是這次進的房間

    def look(self):
        """最新的整張 RGB；還在等點完的新畫面、或還沒有任何畫面回 None。"""
        data = self.bridge.frame(300)
        W, H = self.bridge.size()[:2]
        if data is not None and len(data) == W * H * 4:
            self.full = np.frombuffer(data, np.uint8).reshape(H, W, 4)
            self.view, self.stale = phone.View(W, H, W, H), 0.0
        elif time.monotonic() < self.stale:
            return None
        return None if self.full is None else self.full[:, :, :3]

    def small(self):
        """目前這張的 540x960。"""
        return self.view.image(self.full.reshape(-1))

    def tap_full(self, p):
        self.bridge.tap(*p)

    def tap(self, p):
        """點 540 座標。"""
        self.tap_full(self.view.point(*p))

    def settle(self):
        """點完之後：不要拿點之前的圖判斷。"""
        self.stale = time.monotonic() + STALE
        time.sleep(AFTER_TAP)

    def wait(self, seconds, test):
        """每 POLL 秒看一次，test(整張) 不是 None 就回它；時間到、按停止、離開遊戲回 None。"""
        end = time.monotonic() + seconds
        while time.monotonic() < end and not self.bridge.stopped() and self.bridge.foreground() == self.bridge.game:
            full = self.look()
            if full is not None:
                got = test(full)
                if got is not None:
                    return got
            time.sleep(POLL)
        return None


def _enter_number(see, number):
    """在「輸入房號」畫面打號碼、按確認。回傳 (結果, 錯誤訊息)：
    "in" = 進去了，"" = 回大迴圈重看，"error" = 做不下去。"""
    bridge = see.bridge
    lost = lambda: bridge.stopped() or bridge.foreground() != bridge.game
    see.tap(FIELD)
    last = [None]

    def appeared(full):
        # 鍵盤是滑上來的：連兩次位置一樣才算數
        kb = keyboard(full)
        same = kb is not None and last[0] is not None and abs(kb[0]["1"][1] - last[0][0]["1"][1]) < 3
        last[0] = kb
        return kb if same else None

    see.settle()
    kb = see.wait(KB_WAIT, appeared)
    if kb is None:
        return ("", "") if lost() else ("error", "鍵盤沒有跳出來，或是認不得這種鍵盤（浮動、分割鍵盤要先關掉）")
    keys, back, ok = kb
    # 框裡會留著上次的房號，先刪掉
    for p, gap in [(back, BACK_GAP)] * BACKSPACES + [(keys[d], DIGIT_GAP) for d in number]:
        if lost():
            return "", ""
        see.tap_full(p)
        time.sleep(gap)
    time.sleep(0.4)
    if lost():
        return "", ""
    see.tap_full(ok)
    see.settle()
    see.wait(KB_GONE, lambda full: True if keyboard(full) is None else None)
    if lost():
        return "", ""
    see.tap(CONFIRM)
    see.confirmed = True
    see.settle()
    now = [""]

    def entered(full):
        now[0] = screen(see.small())
        # 房主馬上開始的話，可能直接看到對戰
        if now[0] in ("wait", "battle"):
            return "in"
        return None if now[0] in ("join", "?") else ""     # "?" = 換畫面的動畫

    got = see.wait(ENTER_WAIT, entered)
    if got is not None:
        return got, ""
    if now[0] == "join" and not lost():
        return "error", f"進不去 {number}：房號不對、房主已經關掉，或版本、伺服器不同"
    return "", ""


def join(bridge, number, say, limit=90):
    """走到房號 number 的房間裡等房主開始。成功回 ""，不然回原因。"""
    see = _Screen(bridge)
    say(f"正在進房 {number}")
    t0 = time.monotonic()
    away = unknown = None
    last, count, tapped = "", 0, 0.0        # 上一個點過的畫面、點了幾次、什麼時候點的
    while True:
        why = bridge.stopped()
        if why:
            return why
        now = time.monotonic()
        if now - t0 > limit:
            return f"{limit} 秒內沒有進到房間"
        if bridge.foreground() != bridge.game:
            away = now if away is None else away
            if now - away >= AWAY_LIMIT:
                return "遊戲不在最前面"
            unknown = None
            time.sleep(0.3)
            continue
        away = None
        if see.look() is None:
            time.sleep(POLL)
            continue
        img = see.small()
        state = screen(img)
        if state != "?":
            unknown = None
        if state == "wait" and see.confirmed:      # 還沒按過確認就在房間裡 = 別間房，下面會按 X 退出去
            say("進房了，等房主開始")
            return ""
        if state == "battle":
            return IN_BATTLE
        if state == "host":
            return "iPad 自己開著房間，先退出再試"
        if state == "join":
            result, error = _enter_number(see, number)
            if result == "in":
                say("進房了，等房主開始")
                return ""
            if result == "error":
                return error
            last, count = "", 0
        elif state == "?":
            unknown = now if unknown is None else unknown
            if now - unknown >= UNKNOWN_LIMIT:
                return "認不出 iPad 現在的畫面，請先回到遊戲大廳"
            if now - tapped >= RETAP:
                import restart_practice
                p = RDTV_X if restart_practice.rdtv_open(img) else restart_practice.popup_x(img)
                if p:
                    see.tap(p)
                    tapped = now
                    see.settle()
        else:
            if state != last:
                last, count, tapped = state, 0, 0.0
            if not count or now - tapped >= (RESULT_WAIT if state == "result" else RETAP):
                if count >= MAX_TAPS:
                    return f"卡在{NAMES[state]}，點不動"
                see.tap(TAPS[state])
                count, tapped = count + 1, time.monotonic()
                see.settle()
        time.sleep(POLL)
