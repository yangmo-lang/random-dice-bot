"""雷電模擬器 9 省資源最佳化工具（兼顧順跑 Random Dice，支援一鍵還原）。

用法：
    python -X utf8 optimize_ld.py                       # 套用即時生效的優化（宿主防干擾＋Android 安全精簡）＋磁碟當機修正
    python -X utf8 optimize_ld.py --apply-config        # 另外修改雷電設定檔（需先關閉模擬器，或搭配 --restart）
    python -X utf8 optimize_ld.py --apply-config --restart
    python -X utf8 optimize_ld.py --restore             # 還原 Android 精簡與雷電設定檔（搭配 --restart 自動重開）

安全原則：
- 絕不碰 Google Play 服務（gms／gsf）、Google Play 遊戲、Play 商店與 Random Dice，確保登入與存檔正常。
- 模擬器保持 2 核心、30 FPS、ASTC 紋理快取開啟、540×960 原生解析度，確保遊戲順暢不掉幀、辨識準確。
- 虛擬磁碟改用同步讀寫（ld_disk.py），修掉安卓當機、開機卡死；所有模擬器共用，下次開機生效。這是修錯，--restore 不會還原它。
- 記憶體上限 4096 → 3072 MB（比實測峰值 1.6 GB 多留 1.4 GB 餘裕，防百回合閃退也防 page cache 膨脹）。
"""
import os as _os
_os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import argparse
import json
import os
import subprocess
import time

import bot as B
import core as c
import ld_disk

CONFIG_PATH = os.path.join(os.path.dirname(c.LDCONSOLE), "vms", "config", f"leidian{c.LD_INDEX}.config")

# 與 Random Dice 完全無關的背景耗資源套件（停用或限制背景，隨時可 --restore 還原）
# 注意：絕不可停用 com.android.chrome！雷電 9（Android 9）沒有獨立 Android System WebView，
# Chrome 是系統唯一的 WebView 提供者；停用會導致 Random Dice 啟動黑屏。
BLOAT_PKGS = [
    "com.android.ld.appstore",                  # 雷電商店（常駐 ~92 MB + 廣告推播）
    "com.android.providers.calendar",           # 行事曆同步（常駐 ~39 MB）
    "com.google.android.syncadapters.calendar",
    "com.android.contacts",                     # 通訊錄同步（常駐 ~43 MB）
    "com.android.providers.contacts",
    "com.google.android.syncadapters.contacts",
    "com.android.gallery3d",                    # 相簿
]

ANIM_KEYS = ("window_animation_scale", "transition_animation_scale", "animator_duration_scale")

# 雷電設定檔目標值（維持順跑：2 核心 / 30 FPS / ASTC 開啟 / 540x960）
LD_OPT_CONFIG = {
    "advancedSettings.cpuCount": 2,
    "advancedSettings.memorySize": 3072,
    "basicSettings.fps": 30,
    "basicSettings.astc": True,
    "basicSettings.heightFrameRate": False,
    "basicSettings.verticalSync": False,
    "basicSettings.autoRotate": False,
    "basicSettings.lockWindow": True,
    "basicSettings.rightToolBar": False,
}

LD_RESTORE_CONFIG = {
    "advancedSettings.memorySize": 4096,
    "basicSettings.autoRotate": True,
    "basicSettings.lockWindow": False,
    "basicSettings.rightToolBar": True,
}


def _adb_out(cmd):
    try:
        return c._service("shell:" + cmd, timeout=10).decode("utf-8", "replace").strip()
    except OSError:
        return c.adb("shell", cmd).strip()


def _ld_running():
    out = subprocess.run([c.LDCONSOLE, "isrunning", "--index", str(c.LD_INDEX)],
                         capture_output=True, timeout=15, creationflags=c.NOWIN)
    return out.stdout.decode("utf-8", "replace").strip().lower() == "running"


def optimize_android():
    """免重開、即時生效的 Android 內部安全精簡。"""
    c.reconnect()
    print("=== Android 內部安全精簡 ===")
    # 0. 確保系統 WebView 提供者（Chrome）維持啟用，避免遊戲啟動黑屏
    _adb_out("pm enable com.android.chrome >/dev/null 2>&1")
    # 1. 關閉系統過場動畫（不影響 Unity 遊戲內動畫）
    for k in ANIM_KEYS:
        _adb_out(f"settings put global {k} 0")
    print("已關閉系統過場動畫（window / transition / animator = 0）")

    # 2. 關閉自動同步與藍牙、媒體音量歸零（減少音訊與同步背景喚醒）
    _adb_out("settings put global auto_sync 0")
    _adb_out("settings put global bluetooth_on 0")
    _adb_out("cmd media_session volume --stream 3 --set 0 >/dev/null 2>&1 || media volume --stream 3 --set 0 >/dev/null 2>&1")
    print("已關閉背景自動同步、藍牙與媒體音量")

    # 3. 限制／停用無關背景套件
    installed = set(_adb_out("pm list packages").replace("package:", "").split())
    disabled, bg_limited = [], []
    for pkg in BLOAT_PKGS:
        if pkg not in installed:
            continue
        out = _adb_out(f"pm disable-user --user 0 {pkg} 2>&1")
        if "disabled" in out.lower():
            disabled.append(pkg)
        else:
            _adb_out(f"cmd appops set {pkg} RUN_IN_BACKGROUND ignore")
            _adb_out(f"cmd appops set {pkg} RUN_ANY_IN_BACKGROUND ignore")
            bg_limited.append(pkg)
        _adb_out(f"am force-stop {pkg}")
    if disabled:
        print(f"已停用 {len(disabled)} 個非必要套件：{', '.join(disabled)}")
    if bg_limited:
        print(f"已限制背景執行 {len(bg_limited)} 個套件：{', '.join(bg_limited)}")


def restore_android():
    """還原 Android 內部設定與套件。"""
    c.reconnect()
    print("=== 還原 Android 設定 ===")
    for k in ANIM_KEYS:
        _adb_out(f"settings put global {k} 1")
    _adb_out("settings put global auto_sync 1")
    installed = set(_adb_out("pm list packages").replace("package:", "").split())
    for pkg in BLOAT_PKGS + ["com.android.chrome"]:
        if pkg not in installed:
            continue
        _adb_out(f"pm enable {pkg} >/dev/null 2>&1")
        _adb_out(f"cmd appops set {pkg} RUN_IN_BACKGROUND allow >/dev/null 2>&1")
        _adb_out(f"cmd appops set {pkg} RUN_ANY_IN_BACKGROUND allow >/dev/null 2>&1")
    print("已還原系統動畫、自動同步與所有套件")


def patch_ld_config(updates, restart=False):
    """修改 leidian0.config。雷電執行中不能直接改（關掉時會被覆蓋），需先關閉。"""
    if not os.path.exists(CONFIG_PATH):
        print(f"找不到設定檔：{CONFIG_PATH}")
        return False
    running = _ld_running()
    if running and not restart:
        print("雷電模擬器正在執行中，略過修改設定檔（避免關閉時被覆蓋）。")
        print("要一併修改設定檔，請先關閉雷電後執行 --apply-config，或直接加 --restart。")
        return False
    if running and restart:
        print("正在關閉雷電模擬器以套用設定檔…")
        subprocess.run([c.LDCONSOLE, "quit", "--index", str(c.LD_INDEX)],
                       capture_output=True, timeout=60, creationflags=c.NOWIN)
        for _ in range(20):
            if not _ld_running():
                break
            time.sleep(1)
        time.sleep(5)   # 雷電 9 關閉後至少等 5 秒再開，避免 SurfaceFlinger / hw vsync 開機死鎖
    with open(CONFIG_PATH, encoding="utf-8", errors="surrogateescape") as f:
        data = json.load(f)
    changed = []
    for k, v in updates.items():
        if data.get(k) != v:
            changed.append(f"{k}: {data.get(k)} → {v}")
            data[k] = v
    if changed:
        with open(CONFIG_PATH, "w", encoding="utf-8", errors="surrogateescape") as f:
            json.dump(data, f, indent=4, ensure_ascii=False)
        print("已更新雷電設定檔：")
        for line in changed:
            print("  " + line)
    else:
        print("雷電設定檔已是目標值，無需修改")
    if running and restart:
        print("正在重新啟動雷電模擬器…")
        subprocess.run([c.LDCONSOLE, "launch", "--index", str(c.LD_INDEX)],
                       capture_output=True, timeout=60, creationflags=c.NOWIN)
    return True


def main():
    ap = argparse.ArgumentParser(description="雷電模擬器 9 省資源最佳化工具")
    ap.add_argument("--apply-config", action="store_true", help="一併修改 leidian0.config（3072 MB、鎖視窗、關自動旋轉與右工具列）")
    ap.add_argument("--restart", action="store_true", help="若雷電執行中，先關閉套用設定檔再自動重開")
    ap.add_argument("--restore", action="store_true", help="還原所有優化設定")
    args = ap.parse_args()

    if args.restore:
        if _ld_running():
            restore_android()
        if args.apply_config or args.restart or not _ld_running():
            patch_ld_config(LD_RESTORE_CONFIG, restart=args.restart)
        return

    ok, msg = ld_disk.ensure()
    print(msg or "雷電虛擬磁碟：已是同步讀寫（不會當機的模式）")
    if _ld_running():
        if ok and ld_disk.is_async(ld_disk.read_log()):
            print("  目前這次開機還是舊模式，關掉重開一次雷電才會換過來")
        print("套用宿主防干擾設定：" + B.lower_priority())
        optimize_android()
    else:
        print("雷電目前沒在跑，跳過即時 Android 精簡（啟動後再跑一次即可）")

    if args.apply_config:
        patch_ld_config(LD_OPT_CONFIG, restart=args.restart)


if __name__ == "__main__":
    main()
