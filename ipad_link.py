"""跟 iPad 連線的那支程式（ipad.py 開的子行程）：配對、掛開發者映像、叫出遊戲、開本機畫面伺服器。

    python -X utf8 -u ipad_link.py --port N --game com.percent.royaldice      密碼在環境變數 RD_IPAD_PW

stdout 每行一個 JSON（step／ready／front／error），紀錄寫 stderr。stdin 讀到 EOF（爸爸不在了）就收尾離開。
pymobiledevice3 到用的時候才 import：in_front 這種純函式沒裝也能測。
"""
import argparse
import asyncio
import contextlib
import json
import logging
import os
import re
import subprocess
import sys
import threading

GAME = "com.percent.royaldice"
DISPLAY_SERVICE = "com.apple.coredevice.displayservice"
MEDIA_IN_USE = 9022         # 相機／麥克風被別的 App 占用
TRUST_SHOW_AFTER = 2.0      # 配對超過這麼久，八成在等使用者按「信任」
OPEN_LIMIT = 15.0           # 開通道、叫出遊戲最多等幾秒（正常不到 2 秒），過了就重來
HOTSPOT_PORT = 62078        # iPad 的 lockdownd
FRONT_EVERY = 0.3           # 隔幾秒問一次誰在最前面
BATTERY_EVERY = 30.0        # 隔幾秒讀一次電量
ALWAYS_FRONT = {"com.apple.InputUI"}        # 鍵盤服務，一直都算前景
log = logging.getLogger("ipad_link")

NO_DRIVER = "電腦還沒裝 Apple 的 iPad 驅動程式"
NO_DEVICE = "請用 USB 線把 iPad 接上電腦，並解鎖"
WIFI_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "ipad_wifi.txt")     # 上次的 IP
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
        self.bring = True           # 要不要把遊戲叫到最前面：只有第一次連上要
        self.checked = False        # 上一輪有連上：斷線重連不用再查配對、版本、開發者模式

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


def turns(display):
    """(影像要順時針轉幾度才會正, 面板裝的角度)。pymobiledevice3 只看 currentOrientation，沒算面板本身是怎麼裝的：
    iPad mini 6 的面板是橫的（nativeOrientation = rot270），直拿時 currentOrientation 是 rot0，影像卻是躺著的。"""
    now, native = (int((display.get(k) or "rot0")[3:]) for k in ("currentOrientation", "nativeOrientation"))
    return (now - native) % 360, native


def in_front(procs, game):
    """行程清單 → (遊戲在不在最前面, 擋在前面的別的 App)。切換 App 的動畫中兩個都算前景，那時就當作不在。"""
    front = {p.get("bundleIdentifier") or p.get("name") for p in procs
             if p.get("foregroundRunning") and p.get("isApplication")}
    others = sorted(front - {game} - ALWAYS_FRONT)
    return game in front and not others, others


def hotspot_hosts():
    """arp 表裡接在電腦「行動熱點」上的位址。Windows 的熱點固定是 192.168.137.x；
    只看這段：那是自己開的熱點，不要去戳別人網路上的裝置。"""
    try:
        text = subprocess.run(["arp", "-a"], capture_output=True, text=True, errors="replace", timeout=5,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    except (OSError, subprocess.SubprocessError):
        log.debug("arp 跑不起來", exc_info=True)
        return []
    found = re.findall(r"^\s*(192\.168\.137\.(\d+))\s+((?:[0-9a-fA-F]{2}-){5}[0-9a-fA-F]{2})\s", text, re.M)
    return [ip for ip, last, mac in found if last not in ("1", "255") and mac != "00-00-00-00-00-00"]


async def port_open(ip):
    try:
        _, writer = await asyncio.wait_for(asyncio.open_connection(ip, HOTSPOT_PORT), 1.5)
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    return True


def remember_ip(ip):
    try:
        with open(WIFI_FILE, "w", encoding="utf-8") as f:
            f.write(ip)
    except OSError:
        pass


async def over_wifi():
    """走區網連一台配對過、開了 Wi-Fi 連線的 iPad；找不到就丟例外。
    先試上次的 IP（0.4 秒）：在 Windows 上用 mDNS 找，常常好幾次才有一次回應（2026-12-24 實測）。
    iPad 連電腦的熱點時每次 IP 都不同，所以接著問 arp 表。"""
    from pymobiledevice3.exceptions import PyMobileDevice3Exception
    from pymobiledevice3.lockdown import create_using_mobdev2
    last = None
    try:
        with open(WIFI_FILE, encoding="utf-8") as f:
            last = f.read().strip()
        return await asyncio.wait_for(create_using_mobdev2(last), 5)
    except (OSError, asyncio.TimeoutError, PyMobileDevice3Exception):
        log.debug("上次的 IP 連不上", exc_info=True)
    hosts = [ip for ip in await in_thread(hotspot_hosts) if ip != last]
    for ip, up in zip(hosts, await asyncio.gather(*map(port_open, hosts))):
        if up:
            try:
                lockdown = await asyncio.wait_for(create_using_mobdev2(ip), 5)
            except (OSError, asyncio.TimeoutError, PyMobileDevice3Exception):
                log.debug("熱點上的 %s 連不上", ip, exc_info=True)
                continue
            remember_ip(ip)
            return lockdown
    lockdown = await create_using_mobdev2()
    remember_ip(lockdown.hostname)
    return lockdown


async def wifi_tunnel():
    """給 UserspaceRsdTunnel：它自己只會走 USB。"""
    from pymobiledevice3.remote.tunnel_service import CoreDeviceTunnelProxy
    from pymobiledevice3.remote.userspace_tunnel import TunnelProvider
    lockdown = await over_wifi()
    try:
        return TunnelProvider(await CoreDeviceTunnelProxy.create(lockdown), lockdown)
    except BaseException:
        await lockdown.close()
        raise


async def find_device(out):
    """(序號, 是不是走 Wi-Fi)。接著線就用線。"""
    from pymobiledevice3 import usbmux
    from pymobiledevice3.exceptions import ConnectionFailedError, PyMobileDevice3Exception
    while True:
        try:
            devices = [d for d in await usbmux.list_devices() if d.is_usb]
        except (ConnectionFailedError, OSError):
            log.debug("usbmuxd 連不上", exc_info=True)
            out.step(NO_DRIVER)
            await asyncio.sleep(2)
            continue
        if devices:
            return devices[0].serial, False
        try:
            lockdown = await over_wifi()
            await lockdown.close()
            out.step("用 Wi-Fi 找到 iPad")
            return lockdown.udid, True
        except (OSError, asyncio.TimeoutError, PyMobileDevice3Exception):
            log.debug("Wi-Fi 上找不到", exc_info=True)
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


async def check_device(out, udid, wifi):
    """配對、版本、開發者模式。"""
    lockdown = await (over_wifi() if wifi else pair(out, udid))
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


async def in_thread(fn):
    """在另一條執行緒跑會卡很久的 fn。不用 asyncio.to_thread：它結束程式時會等 fn 做完，停止要馬上停。"""
    loop = asyncio.get_running_loop()
    done = loop.create_future()

    def finish(result, error):
        if not done.done():
            done.set_exception(error) if error else done.set_result(result)

    def work():
        result = error = None
        try:
            result = fn()
        except Exception as e:
            error = e
        try:
            loop.call_soon_threadsafe(finish, result, error)
        except RuntimeError:
            pass            # 已經停了
    threading.Thread(target=work, daemon=True).start()
    return await done


async def download_image(out):
    """先把開發者映像抓到快取，再開通道：函式庫在通道裡下載會卡住整條連線。沒網路就算了，可能早就掛好了。"""
    from pymobiledevice3.services.cryptexd import fetch_cryptex_ddi
    task = asyncio.ensure_future(in_thread(fetch_cryptex_ddi))
    try:
        if not (await asyncio.wait({task}, timeout=1))[0]:
            out.step("正在下載 iPad 要用的開發者映像（約 20 MB，只有第一次）")
        await task
    except asyncio.CancelledError:
        task.cancel()
        raise
    except Exception:
        log.exception("開發者映像下載失敗")


async def mount(rsd, replace=False):
    """掛開發者映像；已經掛著就算了。"""
    from pymobiledevice3.exceptions import AlreadyMountedError
    from pymobiledevice3.services.mobile_image_mounter import auto_mount
    try:
        await auto_mount(rsd, replace=replace)
    except AlreadyMountedError:
        pass


def has_display_service(rsd):
    from pymobiledevice3.exceptions import InvalidServiceError
    try:
        rsd.get_service_port(DISPLAY_SERVICE)
    except InvalidServiceError:
        return False
    return True


async def clear_old(rsd):
    """結束上次留在 iPad 上的連線。拔線、Wi-Fi 斷掉、程式被砍都來不及收尾，手指會一直算按著（拖到一半的骰子懸在半空）。"""
    from pymobiledevice3.remote.core_device.display_service import DisplayService
    try:
        await asyncio.wait_for(DisplayService.stop_all_streams(rsd), 6)
    except Exception:
        log.debug("清不掉上次的連線", exc_info=True)


async def launch(rsd, game):
    """把遊戲叫到最前面，已經在跑的不會重開。用 DVT 叫只要 0.1 秒（CoreDevice 的 launchapplication 要 12 秒）。"""
    from pymobiledevice3.remote.core_device.app_service import AppServiceService
    from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
    from pymobiledevice3.services.dvt.instruments.process_control import ProcessControl
    try:
        async with DvtProvider(rsd) as dvt, ProcessControl(dvt) as control:
            await control.launch(game, kill_existing=False)
    except Exception:
        log.exception("遊戲打不開")
        async with AppServiceService(rsd) as apps:
            if not any(game in a.values() for a in await apps.list_apps()):
                raise Retry("iPad 上沒有 Random Dice，裝好會自動繼續", 10)
        raise Retry("遊戲打不開，請把 iPad 解鎖")


async def is_front(rsd, game):
    from pymobiledevice3.services.dvt.instruments.device_info import DeviceInfo
    from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
    async with DvtProvider(rsd) as dvt, DeviceInfo(dvt) as info:
        return in_front(await info.proclist(), game)[0]


async def watch_front(out, rsd, game):
    """一直看遊戲在不在最前面。問一次約 0.35 秒，離開遊戲 1 秒內會知道。
    不用 App 狀態通知：它只說 Running／Suspended，按 Home 離開後好幾秒都還是 Running。"""
    from pymobiledevice3.services.dvt.instruments.device_info import DeviceInfo
    from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
    last = None
    while True:
        try:
            async with DvtProvider(rsd) as dvt, DeviceInfo(dvt) as info:
                while True:
                    now = in_front(await asyncio.wait_for(info.proclist(), 5), game)
                    if now != last:
                        log.info("遊戲在最前面：%s，別的 App：%s", *now)
                        out.front(now[0])
                        last = now
                    await asyncio.sleep(FRONT_EVERY)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("問不到誰在最前面")
        last = None
        out.front(False)
        await asyncio.sleep(2)


async def watch_battery(out, rsd):
    """電量給視窗看。讀不到就算了，不能影響打。"""
    from pymobiledevice3.services.diagnostics import DiagnosticsService
    while True:
        try:
            async with asyncio.timeout(10), DiagnosticsService(rsd) as service:
                b = await service.get_battery_info()
            if b is not None and b.level is not None:
                out.send(t="battery", level=b.level, plugged=bool(b.external_connected), charging=bool(b.is_charging),
                         full=bool(b.fully_charged))
        except Exception:
            log.debug("讀不到電量", exc_info=True)
        await asyncio.sleep(BATTERY_EVERY)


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
    from pymobiledevice3.remote.core_device import screen_stream

    def upright(display):
        rot, native = turns(display)
        out.send(t="panel", rot=native)     # 觸控座標不管面板怎麼裝，ipad.py 要知道這個才換算得對
        return rot
    screen_stream.display_rotation = upright
    server = screen_stream.ScreenStreamServer(rsd, bind="127.0.0.1", http_port=port, password=password, audio_default_on=False)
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


@contextlib.asynccontextmanager
async def tunnel(udid, wifi):
    """開通道。開和關都有時間上限：Wi-Fi 上偶爾會卡在半路，不出錯也不回來。"""
    from pymobiledevice3.remote.userspace_tunnel import UserspaceRsdTunnel
    t = UserspaceRsdTunnel(serial=udid, provider_factory=wifi_tunnel if wifi else None)
    rsd = await asyncio.wait_for(t.aopen(), OPEN_LIMIT)
    try:
        yield rsd
    finally:
        try:
            await asyncio.wait_for(t.aclose(), 5)
        except (Exception, asyncio.TimeoutError):
            log.debug("通道關不掉", exc_info=True)


async def session(out, port, password, game, stop):
    """從找裝置到斷線的一輪。"""
    udid, wifi = await find_device(out)
    if not out.checked:
        await asyncio.wait_for(check_device(out, udid, wifi), 90 if not wifi else OPEN_LIMIT)       # 接線時要等使用者按「信任」
        await download_image(out)
    out.checked = False         # 這輪沒連上的話，下一輪就重查
    tries = 0
    while True:
        async with tunnel(udid, wifi) as rsd:
            if not has_display_service(rsd):        # 還沒掛映像（剛重新開機），或掛的是舊的
                if tries == 2:
                    raise Fatal("iPad 準備好了卻沒有看畫面的功能：把 iPad 重新開機，再重開這個視窗")
                out.step("正在準備 iPad")
                await asyncio.wait_for(mount(rsd, replace=tries == 1), 120)
                tries += 1
                continue                            # 重開通道才看得到新的功能
            await clear_old(rsd)
            # 斷線重連時，遊戲不在最前面就不叫：使用者可能正在用別的 App，不能把人拉走。
            # 在最前面的話還是要叫一次：有一次重連沒叫，之後拖曳有效、按鈕全部沒反應，50 秒召喚不了（2026-12-24 合作對局）
            if out.bring:
                out.step("正在打開遊戲")
            if out.bring or await asyncio.wait_for(is_front(rsd, game), OPEN_LIMIT):
                await asyncio.wait_for(launch(rsd, game), OPEN_LIMIT)
            out.bring, out.checked = False, True
            watchers = [asyncio.ensure_future(w) for w in (watch_front(out, rsd, game), watch_battery(out, rsd))]
            try:
                await serve(out, rsd, port, password, stop)
            finally:
                for w in watchers:
                    w.cancel()
                await asyncio.wait(watchers)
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
    out.bring, out.checked = not args.no_launch, args.no_launch
    threading.Thread(target=watch_stdin, args=(asyncio.get_running_loop(), stop), daemon=True).start()
    return await supervise(out, stop, lambda: run_forever(out, args.port, password, args.game, stop))


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--game", default=GAME)
    p.add_argument("--no-launch", action="store_true", help="不要把遊戲叫到最前面（重連時用）")
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    log.setLevel(logging.DEBUG)
    sys.exit(asyncio.run(main(p.parse_args(), os.environ.get("RD_IPAD_PW") or None),
                         loop_factory=asyncio.SelectorEventLoop))
