"""打包手機版 APK（在 Windows 上跑）。

用法：python -X utf8 android/build_apk.py [--abi arm64-v8a,x86_64] [--offline] [--prepare]

專案路徑有中文，Android 的工具容易出事，所以先複製到沒有中文的資料夾（環境變數 RD_PHONE_BUILD）再打包。
"""
import argparse
import ast
import glob
import hashlib
import os
import shutil
import subprocess
import sys
import time
import zipfile

SRC = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(SRC)
BUILD = os.path.abspath(os.environ.get("RD_PHONE_BUILD") or r"D:\build\rd-phone")
MAIN = os.path.join("app", "src", "main")


def modules():
    """phone.py 的 MODULES ＋ phone。用讀的，不 import（免得要裝 numpy）。"""
    with open(os.path.join(ROOT, "phone.py"), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "MODULES" for t in node.targets):
            return list(ast.literal_eval(node.value)) + ["phone"]
    sys.exit("phone.py 裡找不到 MODULES")


def update(path, data):
    """內容有變才寫，Gradle 的快取才有用。"""
    try:
        with open(path, "rb") as f:
            if f.read() == data:
                return
    except FileNotFoundError:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)


def copy_sources():
    want = {}                   # 目的地相對路徑 -> 來源
    for base, dirs, files in os.walk(SRC):
        dirs[:] = [d for d in dirs if d not in ("__pycache__", ".gradle", "build")]
        for name in files:
            path = os.path.join(base, name)
            rel = os.path.relpath(path, SRC)
            if rel not in ("build_apk.py", "local.properties"):
                want[rel] = path
    for name in modules():
        want[os.path.join(MAIN, "python", name + ".py")] = os.path.join(ROOT, name + ".py")
    for rel, path in want.items():
        with open(path, "rb") as f:
            update(os.path.join(BUILD, rel), f.read())
    # 只清 app/src 裡多出來的舊檔，build 快取不動；assets 是下一步做的
    keep = {os.path.normcase(os.path.join(BUILD, rel)) for rel in want}
    assets = os.path.normcase(os.path.join(BUILD, MAIN, "assets"))
    for base, _, files in os.walk(os.path.join(BUILD, "app", "src")):
        if os.path.normcase(base) == assets:
            continue
        for name in files:
            path = os.path.join(base, name)
            if os.path.normcase(path) not in keep:
                os.remove(path)


def make_data():
    files = []
    for folder, pattern in (("templates", "*.npy"), ("templates_boss", "*"), ("templates_phone", "*.npz"), ("decks", "*.json")):
        # glob 本來就不含點開頭的檔（.cache_*）
        found = [p for p in glob.glob(os.path.join(glob.escape(ROOT), folder, pattern)) if os.path.isfile(p)]
        if not found:
            sys.exit(f"{folder} 裡沒有檔案")
        files += [(f"{folder}/{os.path.basename(p)}", p) for p in found]
    files.sort()
    digest = hashlib.sha256()
    for name, path in files:
        with open(path, "rb") as f:
            data = f.read()
        digest.update(f"{name}\0{len(data)}\0".encode("utf-8"))
        digest.update(data)
    version = digest.hexdigest()

    assets = os.path.join(BUILD, MAIN, "assets")
    os.makedirs(assets, exist_ok=True)
    zip_path = os.path.join(assets, "data.zip")
    txt_path = os.path.join(assets, "data.txt")
    try:
        with open(txt_path, encoding="utf-8") as f:
            if f.read() == version and os.path.isfile(zip_path):
                print(f"data.zip 沒變（{len(files)} 個檔）")
                return
        os.remove(txt_path)
    except FileNotFoundError:
        pass
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, path in files:
            z.write(path, name)
    update(txt_path, version.encode("ascii"))       # 最後寫，做到一半斷掉下次會重做
    print(f"data.zip：{len(files)} 個檔，{os.path.getsize(zip_path) / 1e6:.1f} MB")


def find_gradle():
    if os.environ.get("GRADLE"):
        return os.environ["GRADLE"]
    found = glob.glob(os.path.expanduser("~/.gradle/wrapper/dists/gradle-9.5.0-*/*/gradle-9.5.0/bin/gradle.bat"))
    gradle = found[0] if found else shutil.which("gradle")
    if not gradle:
        sys.exit("找不到 Gradle，用環境變數 GRADLE 指定")
    return gradle


def git(*args):
    return subprocess.check_output(["git", "-C", ROOT, *args], text=True).strip()


def build(abi, offline):
    env = dict(os.environ)
    for key, path in (("ANDROID_HOME", r"D:\devtools\android-sdk"), ("JAVA_HOME", r"C:\Program Files\Java\jdk-17")):
        if not env.get(key) and os.path.isdir(path):
            env[key] = path
    # --no-daemon：才不會接到舊的常駐程式（優先權不對），跑完也不留著
    cmd = [find_gradle(), "-p", BUILD, ":app:assembleRelease", "--no-daemon",
           f"-Pabi={abi}",
           f"-PversionCode={git('rev-list', '--count', 'HEAD')}",
           f"-PversionName={git('rev-parse', '--short', 'HEAD')}",
           f"-PbuildPython={sys.executable}"]
    if offline:
        cmd.append("--offline")
    # Windows 上 Gradle 有時一開就「BindException: Address already in use」：只用 IPv4，還是起不來就再試
    env["GRADLE_OPTS"] = (env.get("GRADLE_OPTS", "") + " -Djava.net.preferIPv4Stack=true").strip()
    for _ in range(3):
        t0 = time.time()
        code = subprocess.call(cmd, env=env, creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS)
        if not code or time.time() - t0 > 20:
            break
        print("Gradle 起不來，再試一次", flush=True)
    if code:
        sys.exit(code)
    apk = os.path.join(BUILD, "app", "build", "outputs", "apk", "release", "app-release.apk")
    out = os.path.join(ROOT, "dist", "RD手機版.apk")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    shutil.copyfile(apk, out)
    print(f"{out}（{os.path.getsize(out) / 1e6:.1f} MB）")


def main():
    ap = argparse.ArgumentParser(description="打包手機版 APK")
    ap.add_argument("--abi", default="arm64-v8a", help="逗號分隔，模擬器測試加 x86_64")
    ap.add_argument("--offline", action="store_true", help="Gradle 不連網路")
    ap.add_argument("--prepare", action="store_true", help="只複製檔案和做 data.zip")
    a = ap.parse_args()
    if not BUILD.isascii():
        sys.exit(f"打包資料夾不能有中文：{BUILD}")
    if os.path.normcase(BUILD + os.sep).startswith(os.path.normcase(ROOT + os.sep)):
        sys.exit("打包資料夾不能放在專案裡面")
    if not a.prepare and sys.version_info[:2] != (3, 13):
        sys.exit("打包要用 Python 3.13（和 App 裡的一樣）")
    copy_sources()
    make_data()
    if not a.prepare:
        build(a.abi, a.offline)


if __name__ == "__main__":
    main()
