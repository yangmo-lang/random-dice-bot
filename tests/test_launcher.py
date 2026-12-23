"""啟動器（launcher.py）的測試：清理舊解壓資料夾、兩台模擬器各跑一支腳本。
只動自己建的暫存資料夾；不碰真的 adb、ldconsole、模擬器，也不寫真的 .launcher_state.json。

跑法：python -X utf8 tests/test_launcher.py
"""
import json
import os
import sys
import tempfile
import time
import tkinter as tk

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


# ---- 兩台模擬器 ----
FAKE = "import os, sys, time\nprint('IDX=%s DEV=%s' % (os.environ.get('RDBOT_LD_INDEX'), os.environ.get('RDBOT_DEVICE')), flush=True)\n" \
       "rc = [int(a[3:]) for a in sys.argv if a.startswith('rc=')]\n" \
       "time.sleep(0.4 if rc or 'quit' in sys.argv else 60)\nsys.exit(rc[0] if rc else 0)\n"
os.environ["RDBOT_DEVICE"] = "stale-device"        # 不能被帶進子程式
decks = {d[0]: d for d in launcher.list_decks()}
SECOND = launcher.SECOND_DECK


def until(root, cond, t=6.0):
    end = time.time() + t
    while time.time() < end and not cond():
        root.update()
        time.sleep(0.02)
    root.update()
    return cond()


# build_cmd（純函式）
for idx in (0, 1):
    args, env = launcher.build_cmd(decks["巨扭"], 1, 300, idx)
    check(f"build_cmd 第 {idx} 台：RDBOT_LD_INDEX 正確、RDBOT_DEVICE 不帶", env["RDBOT_LD_INDEX"] == str(idx)
          and "RDBOT_DEVICE" not in env, str(env.get("RDBOT_LD_INDEX")))
check("build_cmd：巨扭正式跑 → juniu.py", launcher.build_cmd(decks["巨扭"], 0, 0, 0)[0][-1] == "juniu.py")
check("build_cmd：巨扭（旋律）→ juniu.py", launcher.build_cmd(decks["巨扭（旋律）"], 0, 0, 1)[0][-1] == "juniu.py")
check("build_cmd：倒轉殺 → daozhuan.py", launcher.build_cmd(decks[SECOND], 0, 0, 1)[0][-1] == "daozhuan.py")
check("每副牌組的骰子都有中文名稱", all(x in launcher.DICE_ZH or x in d[2].get("zh", {}) for d in decks.values() for x in d[2]["dice"]))
check("build_cmd：月劍魂 → bot.py --seconds 30", launcher.build_cmd(decks["月劍魂"], 3, 30, 0)[0][-3:] == ["bot.py", "--seconds", "30"])
sys.frozen = True
try:
    args, env = launcher.build_cmd(decks["巨扭"], 0, 0, 1)
    check("build_cmd 打包版：exe --run juniu.py、環境變數照設", args[:2] == [sys.executable, "--run"] and args[-1] == "juniu.py"
          and env["RDBOT_LD_INDEX"] == "1" and "RDBOT_DEVICE" not in env and env["PYTHONUNBUFFERED"] == "1")
finally:
    del sys.frozen


def fake_build(d, m, secs, idx):
    args, env = REAL_BUILD(d, m, secs, idx)       # 環境變數用真的，只把指令換成假腳本
    extra = [f"rc={exit_idx[idx]}"] if idx in exit_idx else ["quit"] if idx in quit_idx else []
    return [sys.executable, "-X", "utf8", "-u", fake_py] + extra, env


def adb_fake(i):
    adb_calls.append(i)
    return adb_ok.get(i, True)


def cancel_afters(root):
    for a in root.tk.splitlist(root.tk.call("after", "info")):
        root.after_cancel(a)


def new_app():
    root = tk.Tk()
    root.withdraw()
    return root, launcher.App(root)


with tempfile.TemporaryDirectory() as tmp:
    fake_py = os.path.join(tmp, "fake.py")
    with open(fake_py, "w", encoding="utf-8") as f:
        f.write(FAKE)
    launcher.STATE_FILE = os.path.join(tmp, "state.json")
    REAL_BUILD = launcher.build_cmd
    quit_idx, adb_calls, adb_ok = set(), [], {0: True, 1: False}
    exit_idx = {}                     # 第幾台的假腳本要用哪個代碼結束
    emus = [(0, "本", True), (1, "非本", True)]
    launcher.list_emulators = lambda: list(emus)
    launcher.adb_alive = adb_fake

    # 舊格式狀態檔：套用到第 0 台；第 1 台用預設
    with open(launcher.STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"deck": "月劍魂", "mode": "只辨識盤面"}, f, ensure_ascii=False)
    root, app = new_app()
    s0, s1 = app.slots[0], app.slots[1]
    check("舊格式狀態檔讀得進來（第 0 台）", (s0.deck, s0.mode) == ("月劍魂", "只辨識盤面"), str((s0.deck, s0.mode)))
    check("第 1 台沒記錄：預設牌組倒轉殺（第二台）、模式正式跑", (s1.deck, s1.mode) == (SECOND, "正式跑"), str((s1.deck, s1.mode)))
    cancel_afters(root)
    root.destroy()

    os.remove(launcher.STATE_FILE)
    root, app = new_app()
    s0, s1 = app.slots[0], app.slots[1]
    check("清單回來前先顯示雷電 0、雷電 1", s0.tile.t.cget("text") == "雷電 0" and s1.tile.t.cget("text") == "雷電 1")
    check("清單回來後名稱與開著嗎更新（本、非本）", until(root, lambda: s0.name == "本" and s1.name == "非本" and s1.up)
          and s1.tile.t.cget("text") == "非本" and s1.tile.s.cget("text") == "待命：" + SECOND, s1.tile.s.cget("text"))
    app.pick_deck([d[0] for d in app.decks].index("巨扭"))     # 第 0 台選巨扭、練習測試
    launcher.build_cmd = fake_build
    app.start_all()
    check("一起開始：兩個子程式同時活著", until(root, lambda: s0.proc and s1.proc and s0.proc.poll() is None
                                              and s1.proc.poll() is None))
    check("兩台輸出只在自己的 log、編號對、沒帶 RDBOT_DEVICE",
          until(root, lambda: "IDX=0" in s0.log.get("1.0", "end") and "IDX=1" in s1.log.get("1.0", "end"))
          and "IDX=1" not in s0.log.get("1.0", "end") and "IDX=0" not in s1.log.get("1.0", "end")
          and "DEV=None" in s0.log.get("1.0", "end") and "DEV=None" in s1.log.get("1.0", "end"))
    check("執行中的 Tile 字：● 執行中：牌組", s0.tile.s.cget("text") == "● 執行中：巨扭" and s1.tile.s.cget("text") == "● 執行中：" + SECOND,
          s0.tile.s.cget("text"))
    p0, p1 = s0.proc, s1.proc
    app.stop(s0)
    check("停第 0 台：第 1 台還活著", until(root, lambda: s0.proc is None and p0.poll() is not None) and p1.poll() is None
          and s1.proc is p1)
    check("停第 0 台後只有第 0 台變待命", s0.tile.s.cget("text") == "待命：巨扭" and s1.tile.s.cget("text").startswith("● 執行中"))

    quit_idx.add(0)
    app.start_slot(s0)
    p0 = s0.proc
    check("子程式自己結束：只有那台變回待命", until(root, lambda: s0.proc is None) and p1.poll() is None and s1.proc is p1
          and s0.tile.s.cget("text") == "待命：巨扭" and s1.tile.s.cget("text").startswith("● 執行中"))

    # 模擬器被關掉（代碼 4）
    import recover
    check("結束代碼跟 recover 一樣", launcher.EXIT_CLOSED == recover.EXIT_CLOSED == 4)
    closed = "■ 已停止：模擬器被關掉了"
    down, up = [(0, "本", False), (1, "非本", True)], [(0, "本", True), (1, "非本", True)]
    emus[:] = down                                     # 模擬器已經關了（背景每 10 秒也會問到同樣結果）
    app.apply_emus(emus)
    exit_idx[0] = 4
    app.start_slot(s0)
    check("代碼 4：那一格顯示模擬器被關掉了", until(root, lambda: s0.proc is None) and s0.tile.s.cget("text") == closed
          and s0.tile.s.cget("fg") == launcher.WARN, s0.tile.s.cget("text"))
    check("代碼 4：狀態列一樣、另一台不受影響", app.status.cget("text") == closed and app.status.cget("fg") == launcher.WARN
          and s1.proc is p1 and p1.poll() is None and s1.tile.s.cget("text").startswith("● 執行中"), app.status.cget("text"))
    app.apply_emus(down)
    check("那台還是關著：訊息留著", s0.tile.s.cget("text") == closed, s0.tile.s.cget("text"))
    emus[:] = up
    app.apply_emus(emus)
    check("那台又開著：回到待命", s0.tile.s.cget("text") == "待命：巨扭", s0.tile.s.cget("text"))
    emus[:] = down
    app.apply_emus(emus)
    app.start_slot(s0)
    until(root, lambda: s0.proc is None)
    del exit_idx[0]
    quit_idx.discard(0)
    app.start_slot(s0)
    check("停止狀態下再按開始：顯示執行中", not s0.closed and s0.tile.s.cget("text") == "● 執行中：巨扭", s0.tile.s.cget("text"))
    app.stop(s0)
    until(root, lambda: s0.proc is None)
    emus[:] = up
    app.apply_emus(emus)
    exit_idx[0] = 7
    app.start_slot(s0)
    check("其他非 0 代碼：照舊「結束（代碼 N）」", until(root, lambda: s0.proc is None) and app.status.cget("text") == "結束（代碼 7）"
          and s0.tile.s.cget("text") == "待命：巨扭", app.status.cget("text"))
    del exit_idx[0]
    quit_idx.add(0)

    # ADB：只顯示目前選的那台
    app.pick_slot(s1)
    check("切到第 1 台：重新檢查 ADB、訊息帶名稱", until(root, lambda: "非本 ADB 連不到" in app.adb_text.cget("text"))
          and 1 in adb_calls, app.adb_text.cget("text"))
    app.q.put(("adb", 0, True))
    until(root, lambda: False, 0.3)
    check("第 0 台的 ADB 結果不會顯示在第 1 台", "非本 ADB 連不到" in app.adb_text.cget("text"), app.adb_text.cget("text"))
    check("切到第 1 台：狀態列、按鈕、log 都換成第 1 台的", app.status.cget("text").startswith("● 執行中")
          and not app.start_btn.enabled and app.stop_btn.enabled and s1.wrap.winfo_manager() and not s0.wrap.winfo_manager())

    # Tile 字跟著名稱與開著嗎更新
    emus[:] = [(0, "本機", False), (1, "非本", True)]
    app.q.put(("emus", list(emus)))                   # 每 10 秒問一次的結果
    check("名稱與開著嗎更新後 Tile 字跟著變", until(root, lambda: s0.tile.t.cget("text") == "本機"
                                                 and s0.tile.s.cget("text") == "模擬器沒開"), s0.tile.s.cget("text"))

    # 一起開始之後馬上全部停止：還在排隊的那台不可以再開起來
    app.stop_all()
    until(root, lambda: s0.proc is None and s1.proc is None)
    emus[:] = [(0, "本", True), (1, "非本", True)]
    app.apply_emus(emus)
    app.start_all()
    until(root, lambda: s0.proc is not None)
    app.stop_all()
    until(root, lambda: False, 2.2)
    check("一起開始後馬上全部停止：兩台都沒在跑", s0.proc is None and s1.proc is None)
    app.start_slot(s1)
    p1 = s1.proc

    # 存檔再讀
    app.pick_deck([d[0] for d in app.decks].index("倒轉殺（有特性）"))
    app.pick_mode(3)
    app.secs.set("45")
    app.pick_slot(s0)
    app.pick_deck([d[0] for d in app.decks].index("月劍魂"))
    app.pick_mode(4)
    app._save_state()
    with open(launcher.STATE_FILE, encoding="utf-8") as f:
        st = json.load(f)
    check("狀態檔是 slots／selected 新格式", set(st["slots"]) == {"0", "1"} and st["selected"] == 0, str(st))
    t0 = time.time()
    cancel_afters(root)
    app.on_close()                                    # 關視窗：第 1 台還在跑 → 全部停掉
    check("關視窗：全部子程式結束", p1.poll() is not None and p0.poll() is not None and time.time() - t0 < 8)
    root, app = new_app()
    a0, a1 = app.slots[0], app.slots[1]
    check("存檔再讀：兩台的牌組、模式、秒數都還在",
          (a0.deck, a0.mode, a1.deck, a1.mode, a1.secs) == ("月劍魂", "只辨識盤面", "倒轉殺（有特性）", "只跑 N 秒", "45"),
          str((a0.deck, a0.mode, a1.deck, a1.mode, a1.secs)))
    cancel_afters(root)
    root.destroy()
    launcher.build_cmd = REAL_BUILD
print("全部通過")
