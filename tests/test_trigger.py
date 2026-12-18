"""巨石觸發沒吃到（被沉默）的偵測：bot.TriggerWatch。純邏輯，不用錄影。

跑法：OPENBLAS_NUM_THREADS=1 python -X utf8 tests/test_trigger.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import bot as B

FRESH = set(range(15))


def board(cell1):
    b = {i: ("boulder", 3, "red") for i in range(15)}
    b[1] = ("boulder", 3, cell1)
    return b


def check(name, cond):
    print(("通過 " if cond else "失敗 ") + name)
    if not cond:
        raise SystemExit(1)


def t_two_fails_ban():
    tw = B.TriggerWatch()
    tw.record(1, 2, 0.0)
    check("第 1 次沒吃到：還不暫停", tw.check(board("charged"), FRESH, 0.5) == [] and not tw.banned())
    tw.record(1, 2, 1.0)
    check("連 2 次沒吃到：暫停那對藍／紅", tw.check(board("charged"), FRESH, 1.5) == [(1, 2)] and tw.banned() == {1, 2})
    tw.check(board("blue"), FRESH, 1.5 + B.TRIG_BAN + 0.1)
    check(f"{B.TRIG_BAN:.0f} 秒後解除", not tw.banned())


def t_success_resets():
    tw = B.TriggerWatch()
    tw.record(1, 2, 0.0)
    tw.check(board("charged"), FRESH, 0.5)
    tw.record(1, 2, 1.0)
    tw.check(board("blue"), FRESH, 1.5)           # 這次吃到了（變回沒充滿）
    tw.record(1, 2, 2.0)
    check("中間吃到一次就重算：不暫停", tw.check(board("charged"), FRESH, 2.5) == [])


def t_swap_is_success():
    tw = B.TriggerWatch()
    tw.record(1, 2, 0.0)
    tw.check(board("red"), FRESH, 0.5)            # 紅藍換位：藍格變紅
    tw.record(1, 2, 1.0)
    check("紅藍換位算吃到", tw.check(board("red"), FRESH, 1.5) == [] and tw.fails.get(1) == 0)


def t_stale_ignored():
    tw = B.TriggerWatch()
    tw.record(1, 2, 0.0)
    tw.check(board("charged"), FRESH, 10.0)       # 隔很久才看到：可能已重新充滿
    check("隔太久才看到不算沒吃到", not tw.fails.get(1) and not tw.pending)


def t_not_seen_waits():
    tw = B.TriggerWatch()
    tw.record(1, 2, 0.0)
    tw.check(board("charged"), FRESH - {1}, 0.5)  # 這張那格認不出來
    check("那格沒讀到就先不判", 1 in tw.pending and not tw.fails.get(1))


if __name__ == "__main__":
    for f in (t_two_fails_ban, t_success_resets, t_swap_is_success, t_stale_ignored, t_not_seen_waits):
        f()
    print("全部通過")
