"""測試用：跑 bot 主迴圈 N 秒，每 30 秒把盤面和截圖存到 trial/。"""
import os as _os
_os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")   # 多執行緒時 OpenBLAS 偶爾要不到記憶體而當掉

import os
import subprocess
import sys
import time

from PIL import Image

import core as c
import bot as B
import recover
from vision import Classifier


def _spawn(script, secs, extra, log_path, mode):
    if getattr(sys, "frozen", False):
        cmd = [sys.executable, "--run", script, "--seconds", str(secs)] + extra
    else:
        cmd = [sys.executable, "-X", "utf8", script, "--seconds", str(secs)] + extra
    with open(log_path, mode, encoding="utf-8") as log_f:
        return subprocess.Popen(cmd, stdout=log_f, stderr=subprocess.STDOUT,
                                cwd=c.app_dir(), creationflags=c.NOWIN)


def main():
    import restart_practice
    c.claim(keep=False)
    if "--fresh" in sys.argv:          # 先重開成空盤練習（啟動器「練習測試」用）
        if not restart_practice.fresh():
            sys.exit(1)
        # fresh() 的點擊在這支程式開了 monkey 連線；不關掉的話，下面開的 bot 連到的會是這條佔著的，
        # 點擊逾時後退回慢的 input（每下約 300 ms）
        c._MONKEY.close()

    OUT = os.path.join(c.app_dir(), "trial", f"ld{c.LD_INDEX}" if c.LD_INDEX else "")    # 兩台同時測，輸出分開放
    os.makedirs(OUT, exist_ok=True)
    nums = [a for a in sys.argv[1:] if not a.startswith("--")]
    secs = float(nums[0]) if nums else 300
    extra = ["--practice-sp"] if ("--fresh" in sys.argv or "--practice-sp" in sys.argv) else []
    script = "juniu.py" if B.DECK_NAME.startswith("巨扭") else ("daozhuan.py" if B.DECK_NAME.startswith("倒轉殺") else "bot.py")
    log_path = os.path.join(OUT, "bot.log")
    p = _spawn(script, secs, extra, log_path, "w")
    clf = Classifier(names=B.DICE)
    c.force_layout("practice" if restart_practice.screen_state(c.screencap()) == "practice" else "coop")
    t0 = time.time()
    k = 0
    restarts = 0
    try:
        while True:
            if p.poll() is not None:
                left = secs - (time.time() - t0)
                if p.returncode not in (0, 3, recover.EXIT_CLOSED) and left > 30 and restarts < 5:      # 3 = 這台已經有別支腳本、4 = 模擬器被關掉了
                    restarts += 1
                    print(f"[{int(time.time() - t0)}s] {script} 意外結束（代碼 {p.returncode}），重開第 {restarts} 次", flush=True)
                    p = _spawn(script, int(left), extra, log_path, "a")
                else:
                    break
            time.sleep(30)
            try:
                img = c.screencap()
            except (OSError, subprocess.SubprocessError):
                try:
                    p.wait(20)          # 主程式這時多半也截不到圖、正要自己停
                except subprocess.TimeoutExpired:
                    pass
                if p.returncode == recover.EXIT_CLOSED:
                    break
                raise
            c.set_layout(img)
            b = clf.read_board(img)
            keep, _, _ = B.split_board(b)
            Image.fromarray(img).save(os.path.join(OUT, f"snap{k:02d}.png"))
            print(f"[{int(time.time() - t0)}s] 位置正確 {len(keep)}/15", flush=True)
            print(B.show(b), flush=True)
            k += 1
    finally:
        if p.poll() is None:
            p.terminate()
    if p.returncode == recover.EXIT_CLOSED:
        print("模擬器被關掉了：停止測試", flush=True)
        sys.exit(recover.EXIT_CLOSED)


if __name__ == "__main__":
    main()
