"""啟動器（launcher.py）清理舊解壓資料夾的測試。只動自己建的暫存資料夾。

跑法：python -X utf8 tests/test_launcher.py
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import launcher


def check(name, cond, detail=""):
    print(("通過 " if cond else "失敗 ") + name + (f"（{detail}）" if detail and not cond else ""))
    if not cond:
        raise SystemExit(1)


with tempfile.TemporaryDirectory() as tmp:
    def make(name, sub):
        os.makedirs(os.path.join(tmp, name, sub))
        p = os.path.join(tmp, name, sub, "x.npy")
        with open(p, "wb") as f:
            f.write(b"x")
        return p

    make("_MEI1", "templates_boss")             # 自己這次的
    make("_MEI2", "templates_boss")             # 以前當掉留下的
    make("_MEI3", "other_app")                  # 別的程式的
    using = open(make("_MEI4", "templates_boss"), "rb")      # 另一個啟動器正在用
    launcher._clean_old_unpack()
    check("不是打包版（沒有 _MEIPASS）：什麼都不刪", len(os.listdir(tmp)) == 4)
    sys._MEIPASS = os.path.join(tmp, "_MEI1")
    try:
        launcher._clean_old_unpack()
        left = sorted(os.listdir(tmp))
        check("只刪以前留下的那份；自己的、別的程式的、還在用的都留著", left == ["_MEI1", "_MEI3", "_MEI4"], str(left))
        using.close()
        launcher._clean_old_unpack()
        left = sorted(os.listdir(tmp))
        check("不再有人用之後，下次啟動就清掉", left == ["_MEI1", "_MEI3"], str(left))
    finally:
        using.close()
        del sys._MEIPASS
print("全部通過")
