"""雷電 9 虛擬磁碟改用同步讀寫，避免安卓核心當機、模擬器卡死。

病因（2026-12-22 實測，雷電 9.5.15.1，底層 VirtualBox 6.1.50）：
- 雷電預設用非同步磁碟讀寫（UseNewIo=1）。讀寫量大時（主要是開機）虛擬磁碟的請求佇列會壞掉，
  安卓核心印出 `virtio_scsi: request:id N is not a head!`，之後所有讀寫失敗、核心 panic、5 秒後自己重開。
- 安卓重開後畫面服務接不回雷電的顯示端，停在 94%／「正在啟動」／不會動的桌面，adb 卻還有回應。
- 改成同步讀寫（UseNewIo=0、BlockCache=0）就不會壞，開機時間一樣。

做法：設在虛擬機服務（Ld9BoxSVC）的「全域」設定，所有模擬器（含之後新增的）下次開機都會套用。兩邊都要設：
- 設定檔 .Ld9VirtualBox/VirtualBox.xml：服務啟動時會讀，但雷電改過的服務自己從不寫這個檔 → 由這裡寫。
- 正在跑的服務：已經讀過檔案了 → 用雷電自帶的 VBoxManage 直接改它記憶體裡的值。
不能寫進各台的 leidian.vbox：雷電每次啟動都會用自己的範本蓋掉。
只改雷電自己的設定，不動 Windows；remove() 可還原。
"""
import os
import re
import subprocess

import core as c

VBOXMANAGE = r"C:\Program Files\ldplayer9box\VBoxManage.exe"
GLOBAL_XML = os.path.join(os.path.expanduser("~"), ".Ld9VirtualBox", "VirtualBox.xml")
# 三顆虛擬磁碟：0 = system.vmdk、1 = data.vmdk、2 = sdcard.vmdk
KEYS = [f"VBoxInternal/Devices/virtio-scsi/0/LUN#{n}/AttachedDriver/Config/{k}"
        for n in range(3) for k in ("UseNewIo", "BlockCache")]
# 空白的全域設定（跟沒有這個檔時服務用的預設值一樣）。格式版本寫舊的，之後雷電升級底層也讀得懂。
EMPTY_XML = """<?xml version="1.0"?>
<VirtualBox xmlns="http://www.virtualbox.org/" version="1.12-windows">
  <Global>
    <ExtraData>
    </ExtraData>
    <MachineRegistry/>
    <NetserviceRegistry>
      <DHCPServers/>
    </NetserviceRegistry>
    <SystemProperties defaultHardDiskFormat="VDI" VRDEAuthLibrary="VBoxAuth" webServiceAuthLibrary="VBoxAuth" LogHistoryCount="3" proxyMode="0" exclusiveHwVirt="false"/>
    <USBDeviceFilters/>
  </Global>
</VirtualBox>
"""


def _vbox(*args):
    out = subprocess.run([VBOXMANAGE, *args], capture_output=True, timeout=30, creationflags=c.NOWIN)
    return out.stdout.decode("utf-8", "replace")


def _read_xml():
    try:
        with open(GLOBAL_XML, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def _write_xml(on):
    """把六項寫進設定檔（on=False 是拿掉），保留檔案裡其他內容。"""
    s = _read_xml() or EMPTY_XML
    s = re.sub(r'[ \t]*<ExtraDataItem name="VBoxInternal/Devices/virtio-scsi/[^>]*/>\n?', "", s)
    if on:
        if "    </ExtraData>" not in s:
            raise ValueError("看不懂現有的 VirtualBox.xml")
        items = "".join(f'      <ExtraDataItem name="{k}" value="0"/>\n' for k in KEYS)
        s = s.replace("    </ExtraData>", items + "    </ExtraData>", 1)
    tmp = GLOBAL_XML + ".tmp"      # 寫到一半的檔案會讓雷電完全開不起來 → 先寫暫存檔再一次換過去
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        f.write(s)
    os.replace(tmp, GLOBAL_XML)


def file_ok():
    """設定檔裡六項都是 0（管下次服務啟動）。"""
    s = _read_xml()
    return all(f'name="{k}" value="0"' in s for k in KEYS)


def live_missing():
    """正在跑的服務裡還沒設成 0 的項目。服務沒在跑時，這個查詢會把它帶起來並讀設定檔。"""
    out = _vbox("getextradata", "global", "enumerate")
    return [k for k in KEYS if f"Key: {k}, Value: 0" not in out]


def ensure():
    """確保已設成同步讀寫。回傳 (是否設好, 說明)；本來就設好時說明是空字串。正在跑的模擬器要下次開機才生效。"""
    try:
        changed = not file_ok()
        if changed:
            _write_xml(True)
        miss = live_missing()
        if miss:
            changed = True
            for k in miss:
                _vbox("setextradata", "global", k, "0")
            miss = live_missing()
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return False, f"雷電磁碟模式設定失敗：{e}"
    if miss:
        return False, f"雷電磁碟模式設定失敗：還有 {len(miss)} 項沒生效"
    return True, "雷電虛擬磁碟已改成同步讀寫（預設模式會讓安卓當機卡死），下次開模擬器起生效" if changed else ""


def remove():
    """還原成雷電預設（非同步）。"""
    if _read_xml():
        _write_xml(False)
    for k in KEYS:
        _vbox("setextradata", "global", k)


def read_log():
    """目前（或最近一次）開機的虛擬機紀錄；檔案不到 0.2 MB，整份讀。讀不到回空字串。"""
    path = os.path.join(os.path.dirname(c.LDCONSOLE), "vms", f"leidian{c.LD_INDEX}", "Logs", "VBox.log")
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def log_id(log):
    """這份紀錄是哪一次開機（每次開機換新檔，開頭有建立時間）。"""
    m = re.search(r"Log opened (\S+)", log)
    return m.group(1) if m else ""


def guest_resets(log):
    """這次開機以來安卓自己重開過幾次（核心 panic 後會重開）。"""
    return log.count("Reset initiated by ACPI")


def shut_down(log):
    """這次開機是正常關掉的：按視窗的關閉、ldconsole quit 都先留 Stopping，關完再留 PoweredOff（2026-12-23 八份實際紀錄都是，
    最久差 4 秒），分不出是誰關的。被強制結束的來不及寫這兩行；開機失敗、虛擬機服務掛掉也可能寫，但會另外註明原因。"""
    return (re.search(r"Machine state changed to '(?:Stopping|PoweredOff)'", log) is not None
            and re.search(r"Power up failed|VBoxSVC became unavailable", log) is None)


def is_async(log):
    """這次開機用的是會當機的非同步模式；紀錄裡看不出來回 None。"""
    m = re.findall(r"UseNewIo\s+<integer> = \S+ \((\d+)\)", log)
    return any(x != "0" for x in m) if m else None
