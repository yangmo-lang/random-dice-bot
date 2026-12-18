"""測試用：跑 bot 主迴圈 N 秒，每 30 秒把盤面和截圖存到 trial/。"""
import os as _os
_os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")   # 多執行緒時 OpenBLAS 偶爾要不到記憶體而當掉

import os
import subprocess
import sys
import time

from PIL import Image

import core as c
from bot import show, split_board
from vision import Classifier

def main():
    if "--fresh" in sys.argv:          # 先重開成空盤練習（啟動器「練習測試」用）
        import restart_practice
        if not restart_practice.fresh():
            sys.exit(1)
        # fresh() 的點擊在這支程式開了 monkey 連線；不關掉的話，下面開的 bot 連到的會是這條佔著的，
        # 點擊逾時後退回慢的 input（每下約 300 ms）
        c._MONKEY.close()

    OUT = os.path.join(os.path.dirname(__file__), "trial")
    os.makedirs(OUT, exist_ok=True)
    nums = [a for a in sys.argv[1:] if not a.startswith("--")]
    secs = float(nums[0]) if nums else 300
    extra = ["--practice-sp"] if ("--fresh" in sys.argv or "--practice-sp" in sys.argv) else []
    p = subprocess.Popen([sys.executable, "-X", "utf8", "bot.py", "--seconds", str(secs)] + extra,
                         stdout=open(os.path.join(OUT, "bot.log"), "w", encoding="utf-8"),
                         stderr=subprocess.STDOUT, cwd=os.path.dirname(__file__) or ".",
                         creationflags=c.NOWIN)
    clf = Classifier()
    t0 = time.time()
    k = 0
    restarts = 0
    while True:
        if p.poll() is not None:
            left = secs - (time.time() - t0)
            if p.returncode != 0 and left > 30 and restarts < 5:
                restarts += 1
                print(f"[{int(time.time() - t0)}s] bot 意外結束（代碼 {p.returncode}），重開第 {restarts} 次", flush=True)
                p = subprocess.Popen([sys.executable, "-X", "utf8", "bot.py", "--seconds", str(int(left))] + extra,
                                     stdout=open(os.path.join(OUT, "bot.log"), "a", encoding="utf-8"),
                                     stderr=subprocess.STDOUT, cwd=os.path.dirname(__file__) or ".",
                                     creationflags=c.NOWIN)
            else:
                break
        time.sleep(30)
        img = c.screencap()
        b = clf.read_board(img)
        keep, _, _ = split_board(b)
        Image.fromarray(img).save(os.path.join(OUT, f"snap{k:02d}.png"))
        print(f"[{int(time.time() - t0)}s] 位置正確 {len(keep)}/15", flush=True)
        print(show(b), flush=True)
        k += 1


if __name__ == "__main__":
    main()
