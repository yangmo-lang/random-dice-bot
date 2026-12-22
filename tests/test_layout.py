"""排版期執行器（bot.LayoutRunner）與「骰子被按住」判斷的測試。純邏輯，不用錄影、不碰雷電。

跑法：OPENBLAS_NUM_THREADS=1 python -X utf8 tests/test_layout.py
"""
import contextlib
import glob
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import numpy as np

import bot as B
import core as c
import sim_layout as S
import vision
from sim_layout import IMG, Clock

B.apply_deck("巨扭")
B.SAVE_DECOMP = False


def check(name, cond, detail=""):
    print(("通過 " if cond else "失敗 ") + name + (f"（{detail}）" if detail and not cond else ""))
    if not cond:
        raise SystemExit(1)


def perfect(**cells):
    """巨扭目標版面、全部 7 點；cells 用 c13=(...) 蓋掉指定格。"""
    b = {}
    for i, w in B.WANT.items():
        b[i] = ("warp", 7, None) if w == "warp" else ("boulder", 7, "red" if w.endswith("red") else "blue")
    b.update({int(k[1:]): v for k, v in cells.items()})
    return b


def play(board_at, secs, every=0.3, helps=B.HELP_MIN):
    """每 every 秒跑一輪排版期；board_at(t) 給那一刻的盤面。回傳 [(秒, 訊息)]。helps = 之前看過隊友打高幾次。"""
    clock, out = Clock(), []
    nop = lambda *a: None
    with S.patched(B_time=clock, B_summon_ready=lambda im: False, B_decompose_ready=lambda im: True,
                   B_upgrade_ok=lambda im, k: False, c_drag_cell=nop, c_swipe=nop, c_tap=nop):
        lr, seen, stable, t0 = B.LayoutRunner(), {}, {}, clock.now
        lr.helps = helps
        while clock.now - t0 < secs:
            clock.now += every
            board, fresh = B.merge_board_reads(board_at(clock.now - t0), seen, stable, clock.now)
            lr.expire_banned(clock.now)
            fired, acts = set(), []
            lr.step(IMG, None, board, fresh, seen, stable, fired, acts, clock.now, False)
            for i in fired:
                seen.pop(i, None)
                stable.pop(i, None)
            out += [(round(clock.now - t0, 1), a) for a in acts]
    return out


def t_joker_waits_for_partner():
    pips = [(0, 1), (8, 2), (20, 3), (50, 5), (80, 7)]          # 隊友每隔一段時間打高一點
    acts = play(lambda t: perfect(c13=("joker", [p for a, p in pips if t >= a][-1], None)), 90)
    cut = [a for a in acts if "分解" in a[1]]
    check("最後一格的小丑一直在升點：不分解", not cut, str(cut[:3]))
    copy = [t for t, a in acts if "小丑（第3行第4列）複製 巨石" in a]
    check("升到 7 點就複製 7 點巨石", copy and 80 < copy[0] < 83, str(acts[:3]))


def t_joker_gives_up():
    cut = [t for t, a in play(lambda t: perfect(c13=("joker", 2, None)), 90) if "分解 小丑2（第3行第4列）" in a]
    check(f"隊友沒來打高這顆小丑：等 {B.JOKER_HOLD:.0f} 秒後照樣分解", cut and B.JOKER_HOLD < cut[0] < B.JOKER_HOLD + 3, str(cut[:2]))
    cut = [t for t, a in play(lambda t: perfect(c13=("joker", 2 if t % 10 < 1.5 else 3, None)), 90) if "分解 小丑" in a]
    check("點數讀數在 2、3 之間跳：不會一直重新計時", cut and cut[0] < B.JOKER_HOLD + 6, str(cut[:2]))
    cut = [t for t, a in play(lambda t: perfect(c13=("joker", 2, None)), 10, helps=0) if "分解 小丑2（第3行第4列）" in a]
    check("整場沒看過隊友打高（隊友不是倒轉殺）：不等，馬上分解", cut and cut[0] < 3, str(cut[:2]))


def t_note_help():
    """隊友打高的次數：別格自己升點才算；我們動過的格子、換了種類、只閃一下都不算。"""
    def count(board_at, secs=12.0, fired_at=lambda t: set()):
        lr, seen, stable, t = B.LayoutRunner(), {}, {}, 0.0
        while t < secs:
            t += 0.3
            board, fresh = B.merge_board_reads(board_at(t), seen, stable, 100 + t)
            fired = fired_at(t)
            lr.note_help(board, fresh, stable, fired, 100 + t)
            for i in fired:
                seen.pop(i, None)
                stable.pop(i, None)
        return lr.helps
    low = perfect(c3=("boulder", 4, "blue"))
    check("隊友把一格打高兩次：算 2 次", count(lambda t: perfect(c3=("boulder", 4 + (t > 4) + (t > 8), "blue"))) == 2)
    check("點數只閃 0.6 秒：不算", count(lambda t: perfect(c3=("boulder", 6, "blue")) if 4 < t < 4.6 else low) == 0)
    check("我們自己合成的那格升點：不算", count(lambda t: perfect(c3=("boulder", 5, "blue")) if t > 4.2 else low,
                                       fired_at=lambda t: {3} if 3.9 < t < 4.5 else set()) == 0)
    check("換成別種、點數比較高：不算", count(lambda t: perfect(c3=("joker", 5, None)) if t > 4 else low) == 0)
    n = [S.game(s, right=0)[2] for s in range(30)]          # 整局從亂的開始，合成很多次，隊友完全沒幫忙
    check("自己合成出同一種、多一點的骰子：不算隊友打高", max(n) == 0, f"30 局各算成 {n} 次")


def t_joker_early_game():
    few = perfect(c13=("joker", 5, None), **{f"c{i}": ("transfer", 1, None) for i in (0, 1, 2, 3, 4, 5, 6)})
    cut = [t for t, a in play(lambda t: few, 10) if "分解 小丑5" in a]
    check("才排好 7 格時不等，照舊分解高點數的雜物", cut and cut[0] < 3, str(cut))


def t_full_of_singles():
    """排好 11 格、盤面滿、剩 4 顆合不起來的 1 點雜物：以前（未滿 12 格不分解 1 點）會永遠卡住。"""
    with S.patched(B_SWORD_CLEAR=False):
        singles = perfect(c1=("joker", 1, None), c2=("joker", 1, None), c6=("joker", 1, None), c7=("joker", 1, None))
        cut = [t for t, a in play(lambda t: singles, 70) if "分解 小丑1" in a]
        check("4 顆 1 點小丑：等完小丑保留時間就分解，不會永遠卡住", cut and cut[0] < B.JOKER_HOLD + B.STUCK_SEC + 3, str(cut[:2]))
        odd = perfect(c0=("boulder", 1, "red"), c1=("transfer", 1, None), c2=("warp", 1, None), c6=("sword", 1, None))
        cut = [t for t, a in play(lambda t: odd, 30) if "分解" in a]
        check(f"4 顆都不同種的 1 點雜物：卡 {B.STUCK_SEC:.0f} 秒後分解一顆", cut and B.STUCK_SEC < cut[0] < B.STUCK_SEC + 3, str(cut[:2]))
        pair = perfect(c0=("boulder", 1, "red"), c1=("transfer", 1, None), c2=("transfer", 1, None), c6=("sword", 1, None))
        cut = [a for a in play(lambda t: pair, 12) if "分解" in a[1]]
        check("還有得合成就先合成，不分解 1 點", not cut, str(cut[:2]))


def t_random_games():
    """隨機模擬整段收尾（tests/sim_layout.py）：不能有永遠卡住的局；有隊友打高小丑時要比較快。"""
    B.apply_deck("巨扭（旋律）")
    try:
        # 種子 54、99 以前會永遠卡住。上限給 2 小時：這個模擬沒有魔劍和旋律的能力，最後一格每 60 秒分解一次、五選一中，
        # 連續二十幾次沒中（超過 30 分鐘）只是運氣差，110 局大約會遇到一局，不是卡住
        t = [S.game(s, right=10, cap=7200.0)[0] for s in range(110)]
        check("排好 10 格開始 110 局：沒有一局永遠卡住（2 小時內都排好）", max(t) < 7200, str([s for s, x in enumerate(t) if x >= 7200]))
        print(f"  平均 {sum(t) / 110:.0f} 秒、最久 {max(t):.0f} 秒")
        new, old = ([S.game(s, right=13, help_gap=12.0, **k)[0] for s in range(100)] for k in ({}, dict(JOKER_HOLD_AT=99)))
        check(f"隊友會打高小丑：保留小丑平均 {sum(new) / 100:.0f} 秒排好、不保留 {sum(old) / 100:.0f} 秒", sum(new) < 0.8 * sum(old))
    finally:
        B.apply_deck("巨扭")


def t_summon_after_drag():
    """同一輪又要召喚又要拖曳：一定先拖。按完召喚 0.1 秒內就拖，連線對局有三成遊戲不收，那格白等 15 秒。"""
    log, clock = [], Clock()
    b = perfect(c13=("empty", 0, None), c6=("warp", 1, None), c12=("warp", 1, None))
    with S.patched(B_time=clock, B_summon_ready=lambda im: True, B_decompose_ready=lambda im: False,
                   B_upgrade_ok=lambda im, k: False, B_sword_pick=lambda v: "not_open", c_swipe=lambda *a: None,
                   c_drag_cell=lambda *a: log.append("拖"), c_tap=lambda *a: log.append("召喚") if a == c.SUMMON else None):
        lr, seen, stable = B.LayoutRunner(), {}, {}
        lr.last_sword = clock.now + 999            # 魔劍冷卻中，這輪只有合成跟召喚
        for _ in range(4):
            clock.now += 0.4
            board, fresh = B.merge_board_reads(dict(b), seen, stable, clock.now)
            log.clear()
            lr.step(IMG, None, board, fresh, seen, stable, set(), [], clock.now, False)
            if "拖" in log:
                break
    check("同一輪有合成也有召喚：先拖完才按召喚", "拖" in log and "召喚" in log and log.index("拖") < log.index("召喚"), str(log))


def t_done_watch():
    """月劍系排完自動停：有格子常被特效遮住也要停得下來；有一格是錯的就不能停。"""
    B.apply_deck("月劍魂")
    try:
        good = {i: (B.WANT[i], 7, None) for i in range(15)}
        bad = dict(good)
        bad[6] = ("moon", 1, None)

        def stop_at(board, fresh_at, secs=60.0, every=1.6):
            w, t = B.DoneWatch(), 0.0
            while t < secs:
                if w.step(board(t), fresh_at(round(t / every)), 100.0 + t):
                    return round(t, 1)
                t += every
            return None

        every_cell = set(range(15))
        t = stop_at(lambda t: good, lambda n: every_cell)
        check("全部看得清楚：3 秒多就停", t is not None and B.STOP_CONFIRM <= t < B.STOP_CONFIRM + 2, str(t))
        t = stop_at(lambda t: good, lambda n: every_cell - {n % 15, (n + 4) % 15, (n + 8) % 15})
        check("每張圖都有 3 格被特效遮住：照樣停得下來", t is not None and t < 10, str(t))
        check("有一格是錯的：不停", stop_at(lambda t: bad, lambda n: every_cell) is None)
        check("錯的那格多半被遮住、偶爾才看到：不停", stop_at(lambda t: bad, lambda n: every_cell - ({6} if n % 4 else set())) is None)
        t = stop_at(lambda t: bad if 3.0 < t < 5.0 else good, lambda n: every_cell)
        check("中途讀錯一次：那格重新計時", t is not None and t >= 5.0 + B.STOP_CONFIRM - 0.3, str(t))
    finally:
        B.apply_deck("巨扭")


def t_misread_boulder():
    """7 點巨石有 1.3% 的機會被讀成別的點數：閃一下不能拿去當小丑的複製對象。"""
    def flash(t):
        return perfect(c13=("joker", 5, None), c8=("boulder", 5 if 2.0 <= t < 2.7 else 7, "red"))
    acts = [a for a in play(flash, 6) if "複製" in a[1]]
    check("巨石點數閃 0.7 秒：小丑不照著複製", not acts, str(acts))
    acts = [a for a in play(lambda t: perfect(c13=("joker", 5, None), c8=("boulder", 5, "red")), 6) if "複製" in a[1]]
    check("真的有同點巨石：1 秒左右就複製", acts and acts[0][0] <= 1.5, str(acts[:2]))


def t_held_guard():
    g, state, ups = B.HeldGuard(), {"held": False}, []
    old = B.die_held, c.release
    B.die_held, c.release = (lambda img: state["held"]), (lambda *a: ups.append(1))
    try:
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            check_in = [g.holding(IMG, True, 0.0), g.holding(IMG, False, 1.0)]
            state["held"] = True
            hold = [g.holding(IMG, False, 2.0 + k) for k in range(10)]
            back = g.holding(IMG, True, 12.0)
            again = [g.holding(IMG, False, 100.0 + k) for k in range(20)]
        check("在對戰、或真的離開對戰：不算按住", check_in == [False, False])
        check("按住骰子：每輪跳過", all(hold) and not back)
        check("隔很久再按住：重新計時，15 秒後補一次放開、之後照離開對戰處理",
              again == [True] * 17 + [False] * 3 and len(ups) == 1, f"{again} {ups}")
        check("只印一次提示", buf.getvalue().count("先不動作") == 2)
        with contextlib.redirect_stdout(io.StringIO()) as buf:
            state["held"] = False
            g.holding(IMG, True, 200.0)
            state["held"] = True
            short = [g.holding(IMG, False, 201.0 + k * 0.3) for k in range(3)]
        check("bot 自己拖去分解、暗不到 1 秒：照樣跳過這幾輪，但不印提示", all(short) and not buf.getvalue(), buf.getvalue())
    finally:
        B.die_held, c.release = old


def t_joker_star_covered():
    """小丑 7 點的星星正中央被白球反光蓋住：量不出形狀就維持原判，不能改判成 1 點。"""
    n = bad = 0
    for f in sorted(glob.glob(os.path.join(vision.TPL_DIR, "joker_7_*.npy"))):
        crop = np.load(f).copy()
        if vision.joker_star(crop) is None:
            continue
        crop[24:27, 24:27] = 235                    # 只蓋 3x3：星星其餘部分還在，量得到顏色、但從中心往外量是 0
        n += 1
        bad += vision.joker_star(crop) is not None or vision.joker_pip(crop, 7) != 7
    check(f"小丑 7 點中央反光：維持 7 點（{n} 張模板）", n >= 5 and not bad, f"{bad} 張錯")


if __name__ == "__main__":
    for t in (t_joker_waits_for_partner, t_joker_gives_up, t_joker_early_game, t_note_help, t_full_of_singles, t_summon_after_drag, t_random_games,
              t_done_watch, t_misread_boulder, t_held_guard, t_joker_star_covered):
        t()
    print("全部通過")
