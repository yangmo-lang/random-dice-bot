"""跟 iPad 連線的那支程式（ipad.py 開的子行程）：配對、掛開發者映像、叫出遊戲、開本機畫面伺服器。

    python -X utf8 -u ipad_link.py --port N --game com.percent.royaldice      密碼在環境變數 RD_IPAD_PW

stdout 每行一個 JSON（step／ready／front／error），紀錄寫 stderr。stdin 讀到 EOF（爸爸不在了）就收尾離開。
pymobiledevice3 到用的時候才 import：front_after 這種純函式沒裝也能測。
"""
import argparse
import asyncio
import json
import logging
import os
import sys
import threading

GAME = "com.percent.royaldice"
DISPLAY_SERVICE = "com.apple.coredevice.displayservice"
MEDIA_IN_USE = 9022         # 相機／麥克風被別的 App 占用
TRUST_SHOW_AFTER = 2.0      # 配對超過這麼久，八成在等使用者按「信任」
log = logging.getLogger("ipad_link")

NO_DRIVER = "電腦還沒裝 Apple 的 iPad 驅動程式"
NO_DEVICE = "請用 USB 線把 iPad 接上電腦，並解鎖"
TRUST = "請在 iPad 按「信任」，並輸入密碼"
DEV_MODE = "請在 iPad 打開：設定 → 隱私權與安全性 → 開發者模式，照畫面重新開機"


class Fatal(Exception):
    """做不下去。"""


class Retry(Exception):
    """說明原因、等幾秒後從頭來。"""

    def __init__(self, text, wait=3.0):
        super().__init__(text)
        self.text, self.wait = text, wait


class Out:
    """給 ipad.py 的訊息。"""

    def __init__(self, stream=None):
        self.stream = stream
        self.last_step = None
        self.serving = False        # 畫面伺服器開著：停止時要讓它自己收尾

    def send(self, **msg):
        try:
            print(json.dumps(msg, ensure_ascii=False), file=self.stream or sys.stdout, flush=True)
        except (OSError, ValueError):
            pass            # 爸爸不在了，stdin EOF 會叫我們收尾

    def step(self, text):
        if text != self.last_step:      # 同一句不要一直送
            self.last_step = text
            self.send(t="step", text=text)

    def ready(self):
        self.last_step = None
        self.send(t="ready")

    def front(self, on):
        self.send(t="front", on=on)


def _containers(x):
    if isinstance(x, dict):
        yield x, list(x.items())
        for v in x.values():
            yield from _containers(v)
    elif isinstance(x, (list, tuple)):
        yield x, [(None, v) for v in x]
        for v in x:
            yield from _containers(v)


def front_after(payload, game, on):
    """DVT 的 App 狀態通知 → 遊戲在不在最前面。跟遊戲無關的事件不改變 on。"""
    for _, items in _containers(payload):
        if not any(isinstance(v, str) and v == game for _, v in items):
            continue
        texts = [(str(k).lower(), v) for k, v in items if isinstance(v, str) and v != game]
        # 有名字像狀態的欄位就只看它們：執行檔路徑之類的字串不算
        states = [v for k, v in texts if "state" in k] or [v for _, v in texts]
        for v in states:
            if "Foreground" in v:
                return True
            if any(w in v for w in ("Background", "Suspended", "Terminated", "Unknown")):
                return False
    return on


async def find_device(out):
    from pymobiledevice3 import usbmux
    from pymobiledevice3.exceptions import ConnectionFailedError
    while True:
        try:
            devices = [d for d in await usbmux.list_devices() if d.is_usb]
        except (ConnectionFailedError, OSError):
            log.debug("usbmuxd 連不上", exc_info=True)
            out.step(NO_DRIVER)
            await asyncio.sleep(2)
            continue
        if devices:
            return devices[0].serial
        out.step(NO_DEVICE)
        await asyncio.sleep(1)


async def pair(out, udid):
    from pymobiledevice3 import exceptions as ex
    from pymobiledevice3.lockdown import create_using_usbmux
    task = asyncio.ensure_future(create_using_usbmux(serial=udid, connection_type="USB", pair_timeout=60))
    try:
        done, _ = await asyncio.wait({task}, timeout=TRUST_SHOW_AFTER)
        if not done:
            out.step(TRUST)
        return await task
    except ex.UserDeniedPairingError:
        raise Retry("iPad 上按了「不信任」：把線拔掉再接一次，然後按「信任」", 5)
    except ex.PairingDialogResponsePendingError:
        raise Retry(TRUST)
    except (ex.PasswordRequiredError, ex.PasscodeRequiredError):
        raise Retry("請先解鎖 iPad")
    finally:
        if not task.done():
            task.cancel()


async def check_device(out, udid):
    """配對、版本、開發者模式。"""
    lockdown = await pair(out, udid)
    try:
        version = lockdown.product_version
        if int(version.split(".")[0]) < 27:
            raise Fatal(f"這台 iPad 是 iPadOS {version}，要 27 以上")
        if not await lockdown.get_developer_mode_status():
            # 只讓選項出現，開不開由使用者自己決定
            from pymobiledevice3.services.amfi import AmfiService
            await AmfiService(lockdown).reveal_developer_mode_option_in_ui()
            raise Retry(DEV_MODE, 5)
    finally:
        await lockdown.close()


async def mount(rsd, replace=False):
    """掛開發者映像；回傳有沒有真的掛了東西（有的話要重開通道才看得到新服務）。"""
    from pymobiledevice3.exceptions import AlreadyMountedError
    from pymobiledevice3.services.mobile_image_mounter import auto_mount
    try:
        await auto_mount(rsd, replace=replace)
    except AlreadyMountedError:
        return False
    return True


def has_display_service(rsd):
    from pymobiledevice3.exceptions import InvalidServiceError
    try:
        rsd.get_service_port(DISPLAY_SERVICE)
    except InvalidServiceError:
        return False
    return True


async def launch(rsd, game):
    from pymobiledevice3.exceptions import CoreDeviceError
    from pymobiledevice3.remote.core_device.app_service import AppServiceService
    async with AppServiceService(rsd) as apps:
        try:
            await apps.launch_application(game, kill_existing=False)
        except CoreDeviceError:
            log.exception("遊戲打不開")
            if not any(game in a.values() for a in await apps.list_apps()):
                raise Retry("iPad 上沒有 Random Dice，裝好會自動繼續", 10)
            raise Retry("遊戲打不開，請把 iPad 解鎖")


async def watch_front(out, rsd, game):
    """看 App 狀態通知。通道斷了先當作不在最前面，重開後重新叫出遊戲才算。"""
    from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
    from pymobiledevice3.services.dvt.instruments.notifications import Notifications
    on, again = True, False
    while True:
        try:
            async with DvtProvider(rsd) as dvt, Notifications(dvt) as events:
                if again:
                    await launch(rsd, game)
                    on = True
                    out.front(on)
                async for payload in events:
                    log.debug("App 狀態通知：%r", payload)
                    now = front_after(payload, game, on)
                    if now != on:
                        on = now
                        out.front(on)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("App 狀態通知斷了")
        on, again = False, True
        out.front(on)
        await asyncio.sleep(2)


async def wait_port(port, task):
    """畫面伺服器開始接受連線；task 先結束了回 False。"""
    while not task.done():
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 1)
        except (OSError, asyncio.TimeoutError):
            await asyncio.wait({task}, timeout=0.3)
            continue
        writer.close()
        return True
    return False


async def serve(out, rsd, port, password, stop):
    """開畫面伺服器直到斷線或 stop。收尾一定走 serve() 自己的 finally，不然 iPad 會卡在「被錄影中」。"""
    from pymobiledevice3.remote.core_device.display_service import DisplayService
    from pymobiledevice3.remote.core_device.screen_stream import ScreenStreamServer
    server = ScreenStreamServer(rsd, bind="127.0.0.1", http_port=port, password=password, audio_default_on=False)
    out.serving = True
    task = asyncio.ensure_future(server.serve())
    stopper = asyncio.ensure_future(stop.wait())
    ready = asyncio.ensure_future(wait_port(port, task))
    try:
        await asyncio.wait({ready, stopper}, return_when=asyncio.FIRST_COMPLETED)
        if ready.done() and ready.result():
            out.ready()
        await asyncio.wait({task, stopper}, return_when=asyncio.FIRST_COMPLETED)
        if task.done():
            task.result()           # 斷線、相機被占用：丟出去給外面處理
            raise Retry("畫面伺服器停了，重新連線中")
    finally:
        stopper.cancel()
        was_ready = ready.done() and not ready.cancelled() and ready.result()
        ready.cancel()
        if not task.done():
            task.cancel()
            await asyncio.wait({task})
            # 還沒開好就取消的話 serve() 不會走到它的收尾，自己叫 iPad 結束串流
            if not was_ready and task.cancelled():
                try:
                    await asyncio.wait_for(DisplayService.stop_all_streams(rsd), 6)
                except Exception:
                    log.debug("stop_all_streams", exc_info=True)
        out.serving = False


async def session(out, port, password, game, stop):
    """從找裝置到斷線的一輪。"""
    from pymobiledevice3.remote.userspace_tunnel import UserspaceRsdTunnel
    udid = await find_device(out)
    await check_device(out, udid)
    mounted = replaced = False
    while True:
        async with UserspaceRsdTunnel(serial=udid) as rsd:
            if not mounted:
                out.step("正在準備 iPad（第一次要下載，約一分鐘）")
                mounted = True
                if await mount(rsd):
                    continue        # 重開通道
            if not has_display_service(rsd):        # 舊的映像
                if replaced:
                    raise Fatal("iPad 準備好了卻沒有看畫面的功能：把 iPad 重新開機，再重開這個視窗")
                replaced = True
                await mount(rsd, replace=True)
                continue
            out.step("正在打開遊戲")
            await launch(rsd, game)
            out.front(True)
            watcher = asyncio.ensure_future(watch_front(out, rsd, game))
            try:
                await serve(out, rsd, port, password, stop)
            finally:
                watcher.cancel()
                await asyncio.wait({watcher})
            return


async def run_forever(out, port, password, game, stop):
    """一直重連，直到 stop 或 Fatal。"""
    while not stop.is_set():
        wait = 3.0
        try:
            await session(out, port, password, game, stop)
        except (Fatal, asyncio.CancelledError):
            raise
        except Retry as e:
            out.step(e.text)
            wait = e.wait
        except Exception as e:
            if getattr(e, "code", None) == MEDIA_IN_USE:
                out.step("請先關掉 iPad 上的相機或錄音 App")
                wait = 5.0
            else:
                log.exception("連線出錯")
                out.step(f"連線斷了，重新連線中（{type(e).__name__}）")
        out.front(False)
        try:
            await asyncio.wait_for(stop.wait(), wait)
        except asyncio.TimeoutError:
            pass


async def supervise(out, stop, make_worker):
    """跑到 worker 自己結束或 stop。stop 時讓畫面伺服器自己收尾（serve() 看著 stop），其他情況直接取消。"""
    worker = asyncio.ensure_future(make_worker())
    stopper = asyncio.ensure_future(stop.wait())
    await asyncio.wait({worker, stopper}, return_when=asyncio.FIRST_COMPLETED)
    stopper.cancel()
    if not worker.done():
        # 在畫面伺服器裡的話，serve() 看到 stop 會自己收尾；等一下還沒結束代表卡在別的地方
        await asyncio.wait({worker}, timeout=11.0 if out.serving else 0)
        if not worker.done():
            worker.cancel()
            await asyncio.wait({worker}, timeout=8)
    if worker.done() and not worker.cancelled():
        e = worker.exception()
        if isinstance(e, Fatal):
            out.send(t="error", text=str(e))
            return 1
        if e is not None:
            log.error("結束時出錯", exc_info=e)
            out.send(t="error", text=f"連線程式出錯：{type(e).__name__}: {e}")
            return 1
    return 0


def watch_stdin(loop, stop):
    try:
        while sys.stdin.buffer.read(4096):
            pass
    except (OSError, ValueError, AttributeError):
        pass
    try:
        loop.call_soon_threadsafe(stop.set)
    except RuntimeError:
        pass


async def main(args, password):
    out, stop = Out(), asyncio.Event()
    threading.Thread(target=watch_stdin, args=(asyncio.get_running_loop(), stop), daemon=True).start()
    return await supervise(out, stop, lambda: run_forever(out, args.port, password, args.game, stop))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--game", default=GAME)
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log.setLevel(logging.DEBUG)
    sys.exit(asyncio.run(main(p.parse_args(), os.environ.get("RD_IPAD_PW") or None),
                         loop_factory=asyncio.SelectorEventLoop))
