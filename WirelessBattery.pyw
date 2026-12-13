#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
WirelessBattery - 无线设备电量条

显示：任务栏左端悬浮电量条（可切换为嵌入任务栏）
数据：WinRT BLE GATT 0x2A19（权威值）+ 连接状态；回退到 PnP 电池属性
用法：
    WirelessBattery.pyw              正常启动（自动脱离控制台）
    WirelessBattery.pyw --diag       打印所有设备电量与连接状态
    WirelessBattery.pyw --no-detach  调试用，不脱离控制台
    WirelessBattery.pyw --dock taskbar|float   临时指定停靠方式
"""

import asyncio
import ctypes
import os
import subprocess
import sys
import threading
import time
import uuid
from ctypes import wintypes

FROZEN = bool(getattr(sys, "frozen", False))
if FROZEN:
    # PyInstaller 打包后 __file__ 指向临时解压目录（onefile 模式下退出即删），
    # 日志、历史这些要落在 exe 旁边，所以用 exe 自己的目录。
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
    # 但 --add-data 带进去的资源在 _MEIPASS 里，两回事
    RES_DIR = getattr(sys, "_MEIPASS", BASE_DIR)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    RES_DIR = BASE_DIR
    # 源码运行时用项目内置的 lib/（PIL、winrt）；打包后这些已经进 exe 了
    sys.path.insert(0, os.path.join(BASE_DIR, "lib"))

import tkinter as tk  # noqa: E402
from PIL import Image, ImageDraw, ImageFont, ImageTk  # noqa: E402

try:
    import winreg
except ImportError:  # pragma: no cover
    winreg = None

APP_NAME = "WirelessBattery"
REG_PATH = r"Software\WirelessBattery"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
DATA_DIR = os.path.join(
    os.environ.get("LOCALAPPDATA", os.path.expanduser("~")), "WirelessBattery"
)
HISTORY_FILE = os.path.join(DATA_DIR, "history.csv")
POLL_SECONDS = 60

# 任务栏自己也是 TopMost，一碰它就把电量条压到下面。靠这个间隔把它重新抬回来，
# 所以这个值直接决定"点任务栏后电量条消失多久"。150ms 肉眼基本只是一闪。
KEEP_TOP_MS = 150

KEY_COLOR = "#010203"
STRIP_H = 30
STRIP_RADIUS = 9
PAD_X = 10
GAP = 13

BATT_SVC = uuid.UUID("0000180f-0000-1000-8000-00805f9b34fb")
BATT_CHR = uuid.UUID("00002a19-0000-1000-8000-00805f9b34fb")

DEBUG = bool(os.environ.get("WIRELESSBATTERY_DEBUG"))


def _dbg(msg):
    if not DEBUG:
        return
    try:
        with open(os.path.join(BASE_DIR, "debug.log"), "a", encoding="utf-8") as f:
            f.write("%s %s\n" % (time.strftime("%H:%M:%S"), msg))
    except Exception:
        pass


# --------------------------------------------------------------------------
# 主题
# --------------------------------------------------------------------------

THEMES = {
    "dark": {
        "bg": (30, 30, 32, 243),
        "text": (240, 240, 242),
        "dim": (146, 148, 156),
        "low": (255, 96, 92),
        "glyph": (206, 208, 214),
        "glyph_dim": (120, 122, 130),
    },
    "light": {
        "bg": (250, 250, 252, 246),
        "text": (26, 26, 30),
        "dim": (132, 134, 140),
        "low": (203, 44, 44),
        "glyph": (72, 74, 82),
        "glyph_dim": (150, 152, 160),
    },
}


def system_is_light():
    if not winreg:
        return False
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        ) as k:
            return bool(winreg.QueryValueEx(k, "SystemUsesLightTheme")[0])
    except OSError:
        return False


# --------------------------------------------------------------------------
# 设置
# --------------------------------------------------------------------------


class Settings(object):
    DEFAULTS = {
        "Threshold": 20,
        "Dock": "taskbar",
        "PosX": -1,
        "PosY": -1,
        # 低电量弹窗默认关掉。电量条本身就是常驻提示，
        # 再弹一个窗口属于重复打扰。想要的话右键菜单里能开。
        "Notify": 0,
    }

    def __init__(self):
        self.values = dict(self.DEFAULTS)
        self._load()

    def _load(self):
        if not winreg:
            return
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH) as k:
                for name in self.DEFAULTS:
                    try:
                        val = winreg.QueryValueEx(k, name)[0]
                    except OSError:
                        continue
                    if isinstance(self.DEFAULTS[name], str):
                        self.values[name] = str(val)
                    else:
                        self.values[name] = int(val)
        except OSError:
            pass

    def get(self, name):
        return self.values.get(name, self.DEFAULTS.get(name))

    def set(self, name, value):
        self.values[name] = value
        if not winreg:
            return
        try:
            with winreg.CreateKey(winreg.HKEY_CURRENT_USER, REG_PATH) as k:
                if isinstance(value, str):
                    winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)
                else:
                    winreg.SetValueEx(k, name, 0, winreg.REG_DWORD, int(value))
        except OSError:
            pass


def autostart_command():
    if FROZEN:
        # 打包后 exe 自己就是 GUI 子系统程序，直接跑它
        return '"%s"' % os.path.abspath(sys.executable)
    exe = sys.executable
    pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.exists(pyw):
        exe = pyw
    return '"%s" "%s"' % (exe, os.path.abspath(__file__))


def is_autostart_enabled():
    if not winreg:
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, APP_NAME)
            return True
    except OSError:
        return False


def set_autostart(enabled):
    if not winreg:
        return
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
        if enabled:
            winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, autostart_command())
        else:
            try:
                winreg.DeleteValue(k, APP_NAME)
            except OSError:
                pass


# --------------------------------------------------------------------------
# PnP：枚举带电池属性的蓝牙设备
# --------------------------------------------------------------------------

setupapi = ctypes.WinDLL("setupapi", use_last_error=True)

DIGCF_PRESENT = 0x02
ERROR_INSUFFICIENT_BUFFER = 122
DEVPROP_TYPE_BYTE = 0x03
DEVPROP_TYPE_STRING = 0x12
DEVPROP_TYPE_UINT32 = 0x07

GUID_DEVCLASS_BLUETOOTH = uuid.UUID("{e0cbf06c-cd8b-4647-bb8a-263b43f0f974}")
GUID_BT_BATTERY = uuid.UUID("{104ea319-6ee2-4701-bd47-8ddbf425bbe5}")
GUID_DEVICE = uuid.UUID("{a45c254e-df1c-4efd-8020-67d146a850e0}")
GUID_STATUS = uuid.UUID("{4340a6c5-93fa-4706-972c-7b648008a5a7}")

KEY_BATTERY = (GUID_BT_BATTERY, 2)
KEY_FRIENDLY_NAME = (GUID_DEVICE, 14)
KEY_PROBLEM_CODE = (GUID_STATUS, 3)


class DEVPROPKEY(ctypes.Structure):
    _fields_ = [("fmtid", ctypes.c_ubyte * 16), ("pid", wintypes.DWORD)]


class SP_DEVINFO_DATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("ClassGuid", ctypes.c_ubyte * 16),
        ("DevInst", wintypes.DWORD),
        ("Reserved", ctypes.c_void_p),
    ]


setupapi.SetupDiGetClassDevsW.restype = wintypes.HANDLE
setupapi.SetupDiGetClassDevsW.argtypes = [
    ctypes.c_void_p, wintypes.LPCWSTR, wintypes.HWND, wintypes.DWORD
]
setupapi.SetupDiEnumDeviceInfo.restype = wintypes.BOOL
setupapi.SetupDiEnumDeviceInfo.argtypes = [
    wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(SP_DEVINFO_DATA)
]
setupapi.SetupDiGetDevicePropertyW.restype = wintypes.BOOL
setupapi.SetupDiGetDevicePropertyW.argtypes = [
    wintypes.HANDLE, ctypes.POINTER(SP_DEVINFO_DATA), ctypes.POINTER(DEVPROPKEY),
    ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p, wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD), wintypes.DWORD,
]
setupapi.SetupDiGetDeviceInstanceIdW.restype = wintypes.BOOL
setupapi.SetupDiGetDeviceInstanceIdW.argtypes = [
    wintypes.HANDLE, ctypes.POINTER(SP_DEVINFO_DATA), wintypes.LPWSTR,
    wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
]
setupapi.SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL
setupapi.SetupDiDestroyDeviceInfoList.argtypes = [wintypes.HANDLE]


def _key(prop):
    fmtid, pid = prop
    k = DEVPROPKEY()
    ctypes.memmove(k.fmtid, fmtid.bytes_le, 16)
    k.pid = pid
    return k


def _get_prop(hdev, did, prop):
    key = _key(prop)
    ptype = wintypes.DWORD()
    need = wintypes.DWORD()
    buf = ctypes.create_string_buffer(256)
    ok = setupapi.SetupDiGetDevicePropertyW(
        hdev, ctypes.byref(did), ctypes.byref(key), ctypes.byref(ptype),
        buf, 256, ctypes.byref(need), 0,
    )
    if not ok:
        if ctypes.get_last_error() == ERROR_INSUFFICIENT_BUFFER and need.value:
            buf = ctypes.create_string_buffer(need.value)
            ok = setupapi.SetupDiGetDevicePropertyW(
                hdev, ctypes.byref(did), ctypes.byref(key), ctypes.byref(ptype),
                buf, need.value, ctypes.byref(need), 0,
            )
        if not ok:
            return None, None
    return ptype.value, buf.raw


def _as_str(raw):
    if not raw:
        return ""
    return raw.decode("utf-16-le", "ignore").split("\x00", 1)[0]


def _addr_from_iid(iid):
    upper = iid.upper()
    pos = upper.find("DEV_")
    if pos < 0:
        return None
    rest = upper[pos + 4:]
    hexpart = rest.split("\\", 1)[0]
    if len(hexpart) < 12:
        return None
    try:
        return int(hexpart[:12], 16)
    except ValueError:
        return None


class Device(object):
    __slots__ = ("iid", "name", "addr", "cached", "connected", "level",
                 "shown", "updated")

    def __init__(self, iid, name, addr, cached):
        self.iid = iid
        self.name = name
        self.addr = addr
        self.cached = cached
        self.connected = None
        # level 是原始读数，历史记录用它；shown 是平滑之后给界面用的值。
        # 分开是因为 GATT 的整数百分比在低电量时会抖（实测 17~21 来回），
        # 界面要稳，但历史要真。
        self.level = cached
        self.shown = cached
        self.updated = time.time()

    @property
    def is_live(self):
        return self.connected is True and self.level is not None

    def kind(self):
        n = (self.name or "").lower()
        if any(k in n for k in ("mouse", "鼠标", "g3", "mchose")):
            return "mouse"
        if any(k in n for k in ("keyboard", "键盘", "keychron", "k87", "k99")):
            return "keyboard"
        if any(k in n for k in ("headset", "耳机", "buds", "airpods", "bowie",
                                "soundcore", "wh-", "wf-", "tws")):
            return "headset"
        return "generic"


def enumerate_devices():
    """返回当前在系统中出现、且带电池属性的蓝牙设备。"""
    found = []
    guid = ctypes.create_string_buffer(GUID_DEVCLASS_BLUETOOTH.bytes_le, 16)
    hdev = setupapi.SetupDiGetClassDevsW(guid, None, None, DIGCF_PRESENT)
    if not hdev or hdev == wintypes.HANDLE(-1).value:
        return found
    try:
        index = 0
        while True:
            did = SP_DEVINFO_DATA()
            did.cbSize = ctypes.sizeof(SP_DEVINFO_DATA)
            if not setupapi.SetupDiEnumDeviceInfo(hdev, index, ctypes.byref(did)):
                break
            index += 1

            ptype, raw = _get_prop(hdev, did, KEY_BATTERY)
            if ptype != DEVPROP_TYPE_BYTE or not raw:
                continue
            ptype, praw = _get_prop(hdev, did, KEY_PROBLEM_CODE)
            if ptype == DEVPROP_TYPE_UINT32 and praw and int.from_bytes(praw[:4], "little") != 0:
                continue

            ptype, nraw = _get_prop(hdev, did, KEY_FRIENDLY_NAME)
            name = _as_str(nraw) if ptype == DEVPROP_TYPE_STRING else ""

            buf = ctypes.create_unicode_buffer(512)
            need = wintypes.DWORD()
            iid = ""
            if setupapi.SetupDiGetDeviceInstanceIdW(
                hdev, ctypes.byref(did), buf, 512, ctypes.byref(need)
            ):
                iid = buf.value

            addr = _addr_from_iid(iid)
            if addr is None:
                continue
            found.append(Device(iid, name, addr, raw[0]))
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(hdev)

    best = {}
    for d in found:
        old = best.get(d.addr)
        if old is None or (not old.name and d.name):
            best[d.addr] = d
    return list(best.values())


def _same_physical(a, b):
    """两条配对记录是不是同一台物理设备。"""
    na = (a.name or "").strip().lower()
    nb = (b.name or "").strip().lower()
    if not na or na != nb:
        return False
    # 低 4 字节（OUI 之后的设备部分）相同，基本可以确定是同一台。
    # 实测 MCHOSE G3 A 会同时留下 c05268537e22 和 c01168537e22 两个节点，
    # 只有第二字节不同，剩下的 68:53:7e:22 完全一样。
    if (a.addr & 0xFFFFFFFF) == (b.addr & 0xFFFFFFFF):
        return True
    # 同名、但只有一个连着：另一个大概率是这台设备换蓝牙通道或者重新配对
    # 留下的孤儿记录。两个都连着时不合并——那可能是真的有两台同型号。
    return (a.connected is True) != (b.connected is True)


def prune_devices(devices):
    """把同一台设备的多条配对记录收敛成一条。

    为什么必须做这件事：Windows 给每对过一次的 BLE 设备留一个 PnP 节点，
    节点上带着最后一次读到的电量。旧节点再也不会更新，但属性还在，
    于是电量条上会同时出现「MCHOSE G3 A 100%」和「MCHOSE G3 A 21%」。
    前者是早先配对留下的僵尸，100% 是它当时缓存的值。
    """
    # 先合并同物理设备：优先留已连接的那条
    groups = []
    for d in devices:
        for g in groups:
            if _same_physical(g[0], d):
                g.append(d)
                break
        else:
            groups.append([d])

    out = []
    for g in groups:
        live = [d for d in g if d.connected is True]
        if live:
            out.append(live[0])
        else:
            out.append(g[0])

    # 再过滤：只要有设备连着，没连着的就别显示。
    # 全都没连（鼠标休眠、超出范围）时还是留着，灰色显示最后已知电量，
    # 总比整条变成「未发现设备」强。
    if any(d.connected is True for d in out):
        out = [d for d in out if d.connected is True]
    return out


# --------------------------------------------------------------------------
# WinRT：真实连接状态 + GATT 电量
# --------------------------------------------------------------------------


def _winrt_available():
    try:
        import winrt.windows.devices.bluetooth  # noqa: F401
        import winrt.windows.devices.bluetooth.genericattributeprofile  # noqa: F401
        import winrt.windows.storage.streams  # noqa: F401
        return True
    except Exception:
        return False


WINRT_OK = _winrt_available()


async def _read_one(addr, timeout=6.0):
    """返回 (connected, level)。"""
    from winrt.windows.devices.bluetooth import BluetoothLEDevice
    from winrt.windows.storage.streams import DataReader

    async def inner():
        dev = await BluetoothLEDevice.from_bluetooth_address_async(addr)
        if dev is None:
            return (None, None)
        try:
            connected = int(dev.connection_status) == 1
            if not connected:
                return (False, None)
            res = await dev.get_gatt_services_async()
            for svc in res.services:
                if svc.uuid != BATT_SVC:
                    continue
                cr = await svc.get_characteristics_async()
                for ch in cr.characteristics:
                    if ch.uuid != BATT_CHR:
                        continue
                    vr = await ch.read_value_async()
                    return (True, DataReader.from_buffer(vr.value).read_byte())
            return (True, None)
        finally:
            try:
                dev.close()
            except Exception:
                pass

    try:
        return await asyncio.wait_for(inner(), timeout)
    except Exception:
        return (None, None)


async def _read_all(addrs):
    results = {}
    for addr in addrs:
        results[addr] = await _read_one(addr)
    return results


def read_all_devices():
    devices = enumerate_devices()
    if WINRT_OK and devices:
        try:
            results = asyncio.run(_read_all([d.addr for d in devices]))
        except Exception:
            results = {}
        for d in devices:
            conn, level = results.get(d.addr, (None, None))
            d.connected = conn
            if conn is True and level is not None:
                d.level = level
                d.updated = time.time()
    return devices


# --------------------------------------------------------------------------
# 历史记录
# --------------------------------------------------------------------------


def log_history(devices, last_logged):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        new_file = not os.path.exists(HISTORY_FILE)
        now = time.time()
        rows = []
        for d in devices:
            if not d.is_live:
                continue
            prev_time = last_logged.get(("t", d.addr))
            prev_level = last_logged.get(("lv", d.addr))
            if prev_time is not None and now - prev_time < 300 and prev_level == d.level:
                continue
            last_logged[("t", d.addr)] = now
            last_logged[("lv", d.addr)] = d.level
            rows.append("%s,%s,%s,%d\n" % (
                time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
                "%012x" % d.addr, (d.name or "").replace(",", " "), d.level,
            ))
        if rows:
            with open(HISTORY_FILE, "a", encoding="utf-8") as f:
                if new_file:
                    f.write("time,addr,name,level\n")
                f.writelines(rows)
    except Exception:
        pass


# --------------------------------------------------------------------------
# 绘制
# --------------------------------------------------------------------------


def _font(size, bold=True):
    for name in (("segoeuib.ttf" if bold else "segoeui.ttf"), "arialbd.ttf", "msyh.ttc"):
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _glyph(kind, size, color):
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    c = color + (255,)
    if kind == "mouse":
        d.rounded_rectangle([3, 1, size - 4, size - 2], radius=4, outline=c, width=2)
        d.line([size // 2, 2, size // 2, size // 2 - 1], fill=c, width=1)
    elif kind == "keyboard":
        d.rounded_rectangle([1, 4, size - 2, size - 4], radius=2, outline=c, width=2)
        for i in range(3):
            x = 4 + i * 4
            d.line([x, 8, x, 9], fill=c, width=1)
    elif kind == "headset":
        d.arc([1, 1, size - 2, size - 2], start=180, end=360, fill=c, width=2)
        d.rounded_rectangle([1, size // 2, 4, size - 3], radius=1, fill=c)
        d.rounded_rectangle([size - 5, size // 2, size - 2, size - 3], radius=1, fill=c)
    else:
        d.ellipse([3, 3, size - 4, size - 4], outline=c, width=2)
        d.ellipse([size // 2 - 1, size // 2 - 1, size // 2 + 1, size // 2 + 1], fill=c)
    return img


def render_strip(devices, light, threshold):
    th = THEMES["light" if light else "dark"]
    font = _font(12)

    items = []
    if not devices:
        items.append({"kind": None, "text": "未发现设备", "color": th["dim"], "dim": True})
    else:
        for d in devices:
            # 用 shown 而不是 level：level 是原始读数，低电量时会抖，
            # 直接画到条上数字会一直闪。
            v = d.shown if d.shown is not None else d.level
            if v is None:
                text, color = "?", th["dim"]
            elif d.is_live and v <= threshold:
                text, color = "%d%%" % v, th["low"]
            elif d.is_live:
                text, color = "%d%%" % v, th["text"]
            else:
                text, color = "%d%%" % v, th["dim"]
            items.append({"kind": d.kind(), "text": text, "color": color,
                          "dim": not d.is_live})

    probe = ImageDraw.Draw(Image.new("RGB", (8, 8)))
    widths = []
    for it in items:
        box = probe.textbbox((0, 0), it["text"], font=font)
        tw = box[2] - box[0]
        widths.append((14 + 5 if it["kind"] else 0) + tw)

    total = PAD_X * 2 + sum(widths) + GAP * max(0, len(items) - 1)
    total = max(total, 54)
    img = Image.new("RGB", (total, STRIP_H), (1, 2, 3))

    # 圆角蒙版先 4 倍渲染再缩，最后二值化：边缘不产生半透明像素，
    # 否则透明色键会和抗锯齿混出一圈暗边。
    ss = 4
    mask = Image.new("L", (total * ss, STRIP_H * ss), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [0, 0, total * ss - 1, STRIP_H * ss - 1], radius=STRIP_RADIUS * ss, fill=255,
    )
    mask = mask.resize((total, STRIP_H), Image.LANCZOS)
    mask = mask.point(lambda v: 255 if v >= 128 else 0)
    img.paste(Image.new("RGB", (total, STRIP_H), th["bg"][:3]), (0, 0), mask)

    d = ImageDraw.Draw(img)
    x = PAD_X
    for it, w in zip(items, widths):
        item_x = x
        if it["kind"]:
            g = _glyph(it["kind"], 14, th["glyph_dim"] if it["dim"] else th["glyph"])
            img.paste(g, (x, (STRIP_H - 14) // 2), g)
            x += 14 + 5
        box = d.textbbox((0, 0), it["text"], font=font)
        d.text((x - box[0], (STRIP_H - (box[3] - box[1])) / 2.0 - box[1] - 1),
               it["text"], font=font, fill=it["color"])
        x = item_x + w + GAP

    return img


# --------------------------------------------------------------------------
# 电量条窗口
# --------------------------------------------------------------------------


def _taskbar_rect():
    try:
        import win32gui
        h = win32gui.FindWindow("Shell_TrayWnd", None)
        if h:
            return win32gui.GetWindowRect(h)
    except Exception:
        pass
    return None


def _real_rect(hwnd):
    try:
        import win32gui
        return win32gui.GetWindowRect(hwnd) if hwnd else None
    except Exception:
        return None


# --------------------------------------------------------------------------
# 前台切换钩子
# --------------------------------------------------------------------------

EVENT_SYSTEM_FOREGROUND = 0x0003
WINEVENT_OUTOFCONTEXT = 0x0000

_WinEventProc = ctypes.WINFUNCTYPE(
    None,
    wintypes.HANDLE,    # HWINEVENTHOOK
    wintypes.DWORD,     # event
    wintypes.HWND,      # hwnd
    wintypes.LONG,      # idObject
    wintypes.LONG,      # idChild
    wintypes.DWORD,     # idEventThread
    wintypes.DWORD,     # dwmsEventTime
)


class ForegroundHook(threading.Thread):
    """监听前台窗口切换，一有变化就把电量条抬回最前。

    为什么需要它：任务栏自己也是 TopMost。点它的时候 Explorer 会把自己提到
    TopMost 层的最前面，把电量条压在下面。光靠 KEEP_TOP_MS 定时抬升总有一个
    空窗期，实测还有 50~120ms 能被看见。钩子是事件驱动，延迟通常在 20ms 内。

    钩子跑在自己的线程里、带自己的消息循环，不依赖 Tk 的消息泵——Tk 会不会分发
    这类钩子消息没有保证，独立消息循环更可靠。
    """

    MIN_GAP = 0.03      # 节流：30ms 内只抬一次，防止快速切窗口时回调风暴

    def __init__(self, on_foreground):
        threading.Thread.__init__(self, daemon=True)
        self._on_foreground = on_foreground
        # 回调对象必须自己持有：ctypes 不会替我们保活，被 GC 掉会直接崩进程
        self._proc = _WinEventProc(self._handle)
        self._last = 0.0
        self.ready = threading.Event()

    def run(self):
        u = ctypes.windll.user32
        try:
            hook = u.SetWinEventHook(
                EVENT_SYSTEM_FOREGROUND, EVENT_SYSTEM_FOREGROUND,
                None, self._proc, 0, 0, WINEVENT_OUTOFCONTEXT)
        except Exception as exc:
            _dbg("SetWinEventHook 异常 %r" % (exc,))
            self.ready.set()
            return
        self.ready.set()
        if not hook:
            _dbg("SetWinEventHook 返回 0，钩子不可用")
            return
        _dbg("前台切换钩子已注册")
        msg = wintypes.MSG()
        while u.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            u.TranslateMessage(ctypes.byref(msg))
            u.DispatchMessageW(ctypes.byref(msg))

    def _handle(self, hook, event, hwnd, obj, child, thread, when):
        now = time.time()
        if now - self._last < self.MIN_GAP:
            return
        self._last = now
        try:
            self._on_foreground()
        except Exception:
            pass


# --------------------------------------------------------------------------
# 自绘菜单面板
# --------------------------------------------------------------------------

FONT_ITEM = ("Microsoft YaHei UI", 9)
FONT_SECTION = ("Microsoft YaHei UI", 8)
FONT_CHECK = ("Segoe UI", 10, "bold")
FONT_CHIP = ("Microsoft YaHei UI", 8)


def _menu_colors(light):
    if light:
        return {"bg": "#fbfbfc", "fg": "#1a1a1e", "dim": "#8a8c94",
                "hover": "#eceef3", "line": "#d9dbe0", "accent": "#2f6feb",
                "on": "#ffffff"}
    return {"bg": "#242428", "fg": "#f0f0f2", "dim": "#92949c",
            "hover": "#32323a", "line": "#3b3b43", "accent": "#4d8bf5",
            "on": "#ffffff"}


def _round_rect(cv, x0, y0, x1, y1, r, **kw):
    """Canvas 没有圆角矩形，用平滑多边形凑一个。"""
    pts = [x0 + r, y0, x1 - r, y0, x1, y0, x1, y0 + r,
           x1, y1 - r, x1, y1, x1 - r, y1, x0 + r, y1,
           x0, y1, x0, y1 - r, x0, y0 + r, x0, y0]
    return cv.create_polygon(pts, smooth=True, **kw)


class MenuPanel(object):
    """自绘的右键菜单。

    为什么不用 tk.Menu：tk_popup() 会进入模态事件循环，把主线程卡在里面，
    于是 root.after() 排的轮询回调根本不会执行——"点别处关不掉"就是这么来的。
    这里改用 Toplevel + Canvas 自己画，主线程全程空闲，轮询才跑得动。
    """

    WIDTH = 218
    CHIP_W = 44
    CHIP_GAP = 5

    def __init__(self, app, strip):
        self.app = app
        self.strip = strip
        self.root = app.root
        self.c = _menu_colors(system_is_light())
        self.rows = []
        self._closed = False
        self._was_down = True          # 打开瞬间右键还按着，别当成新点击
        self._born = time.time()
        self._hover = None
        self._hwnd = 0

        self.win = tk.Toplevel(self.root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.configure(bg=self.c["line"])

        self._build()
        self.cv = tk.Canvas(self.win, width=self.WIDTH, height=self.height,
                            bg=self.c["bg"], bd=0, highlightthickness=0)
        self.cv.pack(padx=1, pady=1)
        self.cv.bind("<Motion>", self._on_motion)
        self.cv.bind("<Button-1>", self._on_click)
        self.cv.bind("<Button-3>", lambda e: self.close())
        self.win.bind("<Escape>", lambda e: self.close())

        self._draw()
        self._place()
        self._prime_keys()
        _dbg("panel 已建 rows=%d size=%s hwnd=%s rect=%s" % (
            len(self.rows), (self.win.winfo_width(), self.win.winfo_height()),
            self._hwnd, _real_rect(self._hwnd)))
        self.root.after(40, self._watch)

    # ---------- 构建 ----------

    def _build(self):
        s = self.app.settings
        rows = self.rows
        y = 4

        def add(kind, h=26, **kw):
            nonlocal y
            rows.append(dict(kind=kind, y0=y, y1=y + h, **kw))
            y += h

        dock = s.get("Dock")
        add("item", text="立即刷新", action=self.app.refresh_async)
        add("item", text="设备详情", action=self.app.show_details)
        add("sep", h=9)
        add("section", h=20, text="停靠方式")
        add("item", text="悬浮在任务栏上方", indent=1, check=(dock == "float"),
            action=lambda: self._run(self.app.set_dock, "float"))
        add("item", text="嵌入任务栏", indent=1, check=(dock == "taskbar"),
            action=lambda: self._run(self.app.set_dock, "taskbar"))
        add("sep", h=9)
        add("section", h=20, text="低电量提醒阈值")
        add("chips", h=30, options=(10, 20, 30, 40), value=s.get("Threshold"))
        add("item", text="弹窗提醒", indent=1, check=bool(s.get("Notify")),
            action=lambda: self._run(self.app.toggle_notify))
        add("sep", h=9)
        add("item", text="开机自动启动", check=bool(is_autostart_enabled()),
            action=lambda: self._run(self.app.toggle_autostart))
        add("sep", h=9)
        add("item", text="打开历史记录", action=self.app.open_history)
        add("item", text="退出", action=self.app.quit)
        self.height = y + 4

    # ---------- 绘制 ----------

    def _draw(self):
        cv, c = self.cv, self.c
        cv.delete("all")
        for r in self.rows:
            k, y0, y1 = r["kind"], r["y0"], r["y1"]
            mid = (y0 + y1) // 2
            if k == "sep":
                cv.create_line(12, mid, self.WIDTH - 12, mid, fill=c["line"])
            elif k == "section":
                cv.create_text(12, mid, text=r["text"], anchor="w",
                               fill=c["dim"], font=FONT_SECTION)
            elif k == "item":
                if self._hover is r:
                    _round_rect(cv, 4, y0 + 1, self.WIDTH - 4, y1 - 1, 5,
                                fill=c["hover"], outline="")
                indent = r.get("indent", 0)
                check = r.get("check")
                if check is None:
                    tx = 12 + indent * 14
                else:
                    cx = 10 + indent * 14
                    if check:
                        cv.create_text(cx, mid, text="\u2713", anchor="w",
                                       fill=c["accent"], font=FONT_CHECK)
                    tx = cx + 17
                cv.create_text(tx, mid, text=r["text"], anchor="w",
                               fill=c["fg"], font=FONT_ITEM)
            elif k == "chips":
                for i, opt in enumerate(r["options"]):
                    x0 = 12 + i * (self.CHIP_W + self.CHIP_GAP)
                    on = (opt == r["value"])
                    _round_rect(cv, x0, y0 + 2, x0 + self.CHIP_W, y1 - 2, 6,
                                fill=c["accent"] if on else c["bg"],
                                outline=c["accent"] if on else c["line"])
                    cv.create_text(x0 + self.CHIP_W / 2.0, mid, text="%d%%" % opt,
                                   fill=c["on"] if on else c["fg"],
                                   font=FONT_CHIP)

    # ---------- 交互 ----------

    def _row_at(self, y):
        for r in self.rows:
            if r["y0"] <= y < r["y1"]:
                return r
        return None

    def _chip_at(self, row, x):
        for i, opt in enumerate(row["options"]):
            x0 = 12 + i * (self.CHIP_W + self.CHIP_GAP)
            if x0 <= x <= x0 + self.CHIP_W:
                return opt
        return None

    def _on_motion(self, event):
        row = self._row_at(event.y)
        target = row if (row and row["kind"] == "item") else None
        if target is not self._hover:
            self._hover = target
            self._draw()

    def _on_click(self, event):
        row = self._row_at(event.y)
        if row is None:
            self.close()
            return
        if row["kind"] == "chips":
            opt = self._chip_at(row, event.x)
            if opt is not None:
                self._run(self.app.set_threshold, opt)
        elif row["kind"] == "item":
            self._run(row["action"])

    def _run(self, fn, *args):
        self.close()
        try:
            fn(*args)
        except Exception as exc:
            _dbg("菜单动作失败 %r" % (exc,))

    # ---------- 关闭判定 ----------

    def _prime_keys(self):
        """把 GetAsyncKeyState 的"新按下"标记清一次，免得起手就误判。"""
        u = ctypes.windll.user32
        u.GetAsyncKeyState(0x01)
        u.GetAsyncKeyState(0x02)

    def _inside_ours(self):
        pt = wintypes.POINT()
        ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
        for hwnd in (self._hwnd, getattr(self.strip, "_hwnd", 0)):
            if not hwnd:
                continue
            rect = _real_rect(hwnd)
            if not rect:
                continue
            l, t, r, b = rect
            if l <= pt.x <= r and t <= pt.y <= b:
                return True
        return False

    def _watch(self):
        """轮询全局鼠标状态：点在面板和电量条之外就收起。

        这里能跑起来的前提是主线程没有被 tk_popup 的模态循环占住。
        """
        if self._closed:
            return
        u = ctypes.windll.user32
        l = u.GetAsyncKeyState(0x01)
        r = u.GetAsyncKeyState(0x02)
        down = bool((l & 0x8000) or (r & 0x8000))
        fresh = bool((l & 0x0001) or (r & 0x0001))   # 上次轮询之后按下过
        young = (time.time() - self._born) < 0.25
        if not young and ((down and not self._was_down) or fresh):
            if not self._inside_ours():
                self.close()
                return
        self._was_down = down
        self.root.after(40, self._watch)

    # ---------- 定位 ----------

    def _place(self):
        self.win.update_idletasks()
        w = self.win.winfo_reqwidth()
        h = self.win.winfo_reqheight()
        sw = self.win.winfo_screenwidth()
        sh = self.win.winfo_screenheight()

        rect = _real_rect(getattr(self.strip, "_hwnd", 0))
        if rect:
            s_left, s_top, _, s_bottom = rect
        else:
            s_left, s_top, s_bottom = 10, 1000, 1030

        x = s_left
        y = s_top - h - 6          # 默认弹在电量条上方
        if y < 8:
            y = s_bottom + 6       # 上面没地方就弹到下面
        x = max(8, min(x, sw - w - 8))
        y = max(8, min(y, sh - h - 8))
        self.win.geometry("%dx%d+%d+%d" % (w, h, x, y))
        self.win.update_idletasks()

        hwnd = self.win.winfo_id()
        parent = ctypes.windll.user32.GetParent(hwnd)
        if parent:
            hwnd = parent
        self._hwnd = hwnd
        u = ctypes.windll.user32
        try:
            GWL_EXSTYLE, WS_EX_TOOLWINDOW = -20, 0x00000080
            style = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
            u.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_TOOLWINDOW)
        except Exception:
            pass
        SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x0010, 0x0040
        u.SetWindowPos(hwnd, ctypes.c_void_p(-1), int(x), int(y), int(w), int(h),
                       SWP_NOACTIVATE | SWP_SHOWWINDOW)

    def close(self):
        if self._closed:
            return
        self._closed = True
        _dbg("panel 关闭")
        try:
            self.win.destroy()
        except Exception:
            pass
        if getattr(self.strip, "_panel", None) is self:
            self.strip._panel = None


class Strip(object):
    def __init__(self, app):
        self.app = app
        self.root = app.root
        self.win = tk.Toplevel(self.root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.attributes("-transparentcolor", KEY_COLOR)
        self.win.configure(bg=KEY_COLOR)
        self.label = tk.Label(self.win, bd=0, highlightthickness=0, bg=KEY_COLOR)
        self.label.pack()
        self._photo = None
        self._dragging = False
        self._moved = False
        self._drag_off = (0, 0)
        # 只绑到 Toplevel 上：label 的 bindtags 里带着 toplevel，
        # 事件会冒泡上来；两边都绑会导致同一个回调被执行两次
        # （右键就会"开了立刻又关掉"）。
        self.win.bind("<Button-1>", self._on_press)
        self.win.bind("<B1-Motion>", self._on_drag)
        self.win.bind("<ButtonRelease-1>", self._on_release)
        self.win.bind("<Button-3>", self._on_menu)
        self._panel = None
        self.size = (0, 0)
        self._hwnd = 0
        # 前台一切换就立刻抬窗口，把"点任务栏后电量条被压住"的空窗期压到 20ms 内
        self._hook = ForegroundHook(self.bump)
        self._hook.start()
        self.root.after(80, self._prepare_window)
        self.root.after(KEEP_TOP_MS, self.keep_on_top)

    # ---------- 窗口属性 ----------

    def _prepare_window(self):
        """窗口映射后再设置扩展样式并重新定位。"""
        try:
            self.win.update_idletasks()
            hwnd = self.win.winfo_id()
            parent = ctypes.windll.user32.GetParent(hwnd)
            if parent:
                hwnd = parent
            self._hwnd = hwnd
            GWL_EXSTYLE = -20
            WS_EX_TOOLWINDOW = 0x00000080
            user32 = ctypes.windll.user32
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            # 只用 TOOLWINDOW（不进 Alt+Tab）。不能加 WS_EX_NOACTIVATE：
            # 窗口无法激活时，右键菜单收不到失焦事件，点别处也关不掉。
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_TOOLWINDOW)
        except Exception:
            pass
        self.apply_dock()

    # ---------- 菜单 ----------

    def _on_menu(self, event):
        _dbg("右键 x=%s y=%s 已有面板=%r" % (event.x_root, event.y_root, self._panel))
        # 已经开着就收起（右键当开关用）
        if self._panel is not None:
            self._panel.close()
            return
        try:
            self._panel = MenuPanel(self.app, self)
        except Exception as exc:
            _dbg("菜单打开失败 %r" % (exc,))
            self._panel = None

    # ---------- 拖动 ----------

    def _on_press(self, event):
        if self._panel is not None:
            self._panel.close()
        self._dragging = True
        self._moved = False
        self._drag_off = (event.x_root - self.win.winfo_x(),
                          event.y_root - self.win.winfo_y())

    def _on_drag(self, event):
        if not self._dragging or self.app.settings.get("Dock") == "taskbar":
            return
        self._moved = True
        self.win.geometry("+%d+%d" % (event.x_root - self._drag_off[0],
                                      event.y_root - self._drag_off[1]))

    def _on_release(self, event):
        self._dragging = False
        if self._moved:
            self.app.settings.set("PosX", self.win.winfo_x())
            self.app.settings.set("PosY", self.win.winfo_y())
        else:
            self.app.refresh_async()

    # ---------- 布局 ----------

    def apply_dock(self):
        dock = self.app.settings.get("Dock")
        rect = _taskbar_rect()
        w, h = self.size
        if not w:
            return
        hwnd = self._hwnd or self.win.winfo_id()
        _dbg("apply_dock dock=%s rect=%s size=%s hwnd=%s" % (
            dock, rect, (w, h), hwnd))
        try:
            if dock == "taskbar" and rect:
                # 不做 SetParent：Win11 的 XAML 任务栏会吞掉子窗口的鼠标消息，
                # 右键/拖动全失效。改为用 TopMost 窗口精确盖在任务栏那个位置，
                # 外观一致，但事件正常。
                bar_h = rect[3] - rect[1]
                x = rect[0] + 8
                y = rect[1] + max(0, (bar_h - h) // 2)
            else:
                px = self.app.settings.get("PosX")
                py = self.app.settings.get("PosY")
                if px is None or px < 0 or py is None or py < 0:
                    if rect:
                        px, py = rect[0] + 10, rect[1] - h - 8
                    else:
                        px, py = 10, 900
                x, y = px, py
            self._place(hwnd, x, y, w, h)
        except Exception as exc:
            _dbg("apply_dock 失败: %r" % (exc,))
        _dbg("  -> real=%s" % (_real_rect(self._hwnd),))

    def _place(self, hwnd, x, y, w, h):
        SWP_NOACTIVATE = 0x0010
        SWP_SHOWWINDOW = 0x0040
        ctypes.windll.user32.SetWindowPos(
            hwnd, ctypes.c_void_p(-1), int(x), int(y), int(w), int(h),
            SWP_NOACTIVATE | SWP_SHOWWINDOW,
        )

    def bump(self):
        """把窗口抬到 TopMost 层最前面。

        会被前台切换钩子调用（来自钩子线程），所以这里只能用 Win32 API，
        不能碰任何 tkinter 对象。hwnd 用 c_void_p 包一层，避免 64 位句柄被截断。
        """
        hwnd = self._hwnd
        if not hwnd:
            return
        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_NOACTIVATE = 0x0010
        ctypes.windll.user32.SetWindowPos(
            ctypes.c_void_p(hwnd), ctypes.c_void_p(-1), 0, 0, 0, 0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )

    def keep_on_top(self):
        """兜底：即使钩子没生效，也保证最多 KEEP_TOP_MS 后窗口回到最前。

        窗口已经压在别人上面时，这个调用在系统里是空操作（位置和 z-order 都没变，
        SetWindowPos 会直接返回），所以 150ms 一次的代价可以忽略。
        """
        if not self._hwnd:
            # 窗口还没准备好。这里必须继续排队，否则这个循环就断掉了。
            self.root.after(KEEP_TOP_MS, self.keep_on_top)
            return
        self.bump()
        self.root.after(KEEP_TOP_MS, self.keep_on_top)

    def render(self, devices):
        light = system_is_light()
        img = render_strip(devices, light, self.app.settings.get("Threshold"))
        self.size = img.size
        self._photo = ImageTk.PhotoImage(img)
        self.label.configure(image=self._photo)
        self.apply_dock()
        # 首次映射时 tkinter 可能丢弃位置，稍后再钉一次
        self.win.after(60, self.apply_dock)


# --------------------------------------------------------------------------
# 历史记录窗口
# --------------------------------------------------------------------------

LINE_COLORS = ("#3b82f6", "#10b981", "#f59e0b", "#ef4444",
               "#8b5cf6", "#06b6d4", "#ec4899")

FONT_AXIS = ("Microsoft YaHei UI", 8)
FONT_TIP = ("Microsoft YaHei UI", 9)
FONT_STAT = ("Microsoft YaHei UI", 9)
FONT_STAT_B = ("Microsoft YaHei UI", 9, "bold")


def _trim_stale(pts):
    """切掉设备重新配对之前留下的那段假数据。

    设备第一次被 WinRT 看到时，第一轮读到的是 PnP 缓存里的陈旧电量
    （实测是 100），十几秒后的第二轮才拿到真值（20）。两轮画在一起就是
    一条从 100 直落 20 的断崖，掉电速率会被算成每小时 40%。
    判据：相邻两点间隔不到 5 分钟、却掉了 30 个点以上。
    """
    for i in range(len(pts) - 1, 0, -1):
        dt = pts[i][0] - pts[i - 1][0]
        if dt < 300 and pts[i - 1][1] - pts[i][1] >= 30:
            return pts[i:]
    return pts


def _smooth_series(pts, window=7):
    """把曲线用滑动中位数压平，和电量条用同一套规则。

    CSV 里存的是原始读数，低电量时会在 17~21 之间来回跳，直接画出来是锯齿。
    中位数对上下抖动同时免疫，也不会像"只降不升"那样把曲线一路拖到最低点
    再锁死在那里。这里只影响画图和速率估算，不动原始文件。
    """
    if len(pts) < 5:
        return list(pts)
    out = []
    buf = []
    for t, v in pts:
        buf.append(v)
        if len(buf) > window:
            del buf[0]
        ordered = sorted(buf)
        out.append((t, ordered[len(ordered) // 2]))
    return out


def _seed_window(addr, n=7, max_age=1800):
    """从 history.csv 取该设备最近 n 个原始读数，给中位数窗口预热。

    只读文件尾部：要的是"刚刚过去的几分钟"，没必要扫全文件。
    读不到就返回空列表，让窗口自然填充（只是启动后要多等几轮）。

    max_age 限定只用这么秒以内的数据：程序关了几天再打开时，CSV 里最后
    几条可能早就过时了（期间鼠标一直放着也会自放电），拿它预热反而会
    让显示值从旧值慢慢爬，不如直接从当前读数开始。
    """
    key = "%012x" % addr
    try:
        with open(HISTORY_FILE, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - 8192))
            tail = f.read().decode("utf-8", "ignore")
    except OSError:
        return []
    out = []
    newest = None
    # 尾部可能从半行开始，第一行直接丢掉
    for line in tail.splitlines()[1:]:
        parts = line.split(",")
        if len(parts) < 4 or parts[1] != key:
            continue
        try:
            out.append(int(parts[3]))
            newest = parts[0]
        except ValueError:
            continue
    if newest is not None:
        try:
            ts = time.mktime(time.strptime(newest, "%Y-%m-%d %H:%M:%S"))
            if time.time() - ts > max_age:
                return []
        except (ValueError, OverflowError):
            return []
    return out[-n:]


def _load_history(days=7, limit=1500):
    """读 history.csv，按设备分组。

    返回 {addr: {"name": 名称, "pts": [(时间戳, 电量), ...]}}
    只取最近 days 天，单设备超过 limit 个点时按等间隔抽稀——
    否则跑上几周之后，画线和计算都会变慢。

    同一个名字只保留最后还在更新的那个地址：一台设备在系统里可能留下
    多条配对记录（地址不同、名字一样），各自的读数都会写进 CSV。
    不合并的话历史窗口里会出现两条同名曲线，其中一条是僵尸节点缓存
    的陈旧值（实测那条一直停在 100%），看起来就像电量在两条线之间跳。
    """
    if not os.path.exists(HISTORY_FILE):
        return {}
    cutoff = time.time() - days * 86400
    raw = {}
    try:
        with open(HISTORY_FILE, encoding="utf-8") as f:
            f.readline()
            for line in f:
                parts = line.rstrip("\r\n").split(",")
                if len(parts) < 4:
                    continue
                try:
                    ts = time.mktime(time.strptime(parts[0], "%Y-%m-%d %H:%M:%S"))
                    lvl = int(parts[3])
                except (ValueError, OverflowError):
                    continue
                if ts < cutoff:
                    continue
                name = parts[2] or parts[1]
                item = raw.setdefault(
                    (name.strip().lower(), parts[1]),
                    {"name": name, "pts": []})
                if parts[2]:
                    item["name"] = parts[2]
                item["pts"].append((ts, lvl))
    except OSError:
        return {}

    latest = {}
    for (nkey, addr), item in raw.items():
        if not item["pts"]:
            continue
        last = max(t for t, _ in item["pts"])
        if nkey not in latest or last > latest[nkey][0]:
            latest[nkey] = (last, addr)

    series = {}
    for (nkey, addr), item in raw.items():
        if nkey in latest and latest[nkey][1] == addr:
            series[addr] = item

    for v in series.values():
        v["pts"].sort()
        v["pts"] = _trim_stale(v["pts"])
        # 先在原始密度上平滑（窗口 7 ≈ 7 个采样 ≈ 7 分钟），再抽稀。
        # 反过来做的话，抽稀后 7 个点可能横跨好几个小时，会把真实掉电一起抹平。
        v["pts"] = _smooth_series(v["pts"])
        if len(v["pts"]) > limit:
            step = len(v["pts"]) // limit + 1
            v["pts"] = v["pts"][::step] + [v["pts"][-1]]
    return series


def _regress_rate(pts):
    """最小二乘斜率，返回每小时掉几个点（正数=掉电）。

    用它而不是"把相邻下降量累加"：后者会把读数抖动全当成真实掉电。
    实测过，±0.8% 的抖动能让 1.2%/小时 算成 2.1%/小时。
    """
    n = len(pts)
    if n < 3:
        return None
    t0 = pts[0][0]
    xs = [(t - t0) / 3600.0 for t, _ in pts]
    ys = [float(v) for _, v in pts]
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den = sum((x - mx) ** 2 for x in xs)
    if den <= 0:
        return None
    slope = -num / den
    return slope if slope > 0 else None


def _drain_rate(pts):
    """估算掉电速率，返回 (当前电量, 每小时掉几个点, 预计还能用几小时)。

    先试"最后一段连续不增"的区间——没有抖动时这个最贴合"最近一次充满之后
    用了多少"。设备刚充过电、或者读数抖动让最后一点比前一点高时，这段会退化
    成单点，这时退回最小二乘回归，用整段数据估平均速率。
    """
    if not pts:
        return None
    cur = pts[-1][1]

    i = len(pts) - 1
    while i > 0 and pts[i][1] <= pts[i - 1][1]:
        i -= 1
    seg = pts[i:]
    if len(seg) >= 3:
        hours = (seg[-1][0] - seg[0][0]) / 3600.0
        drop = seg[0][1] - seg[-1][1]
        if hours >= 0.3 and drop > 0:
            rate = drop / hours
            return cur, rate, cur / rate

    rate = _regress_rate(pts)
    if rate:
        return cur, rate, cur / rate
    return cur, None, None


class HistoryWindow(object):
    """电量历史：折线图 + 掉电速率估算。

    不用 matplotlib：那玩意会把 exe 从 33MB 撑到 60MB+，而这里只需要
    几条折线和一个坐标轴，Canvas 手绘足够了。
    """

    WIDTH = 660
    CW = 620          # 画布宽
    CH = 268          # 画布高
    PAD_L, PAD_R, PAD_T, PAD_B = 56, 20, 18, 38

    def __init__(self, app):
        self.app = app
        self.series = _load_history()
        self.alive = True
        self.t0 = self.t1 = 0

        light = system_is_light()
        self.c = {
            "bg": "#fbfbfc" if light else "#1e1e22",
            "canvas": "#ffffff" if light else "#26262b",
            "fg": "#1a1a1e" if light else "#f0f0f2",
            "dim": "#8a8c94" if light else "#92949c",
            "grid": "#e8eaee" if light else "#33333a",
            "line": "#d9dbe0" if light else "#3b3b43",
        }

        self.win = tk.Toplevel(app.root)
        self.win.title("电量历史")
        self.win.configure(bg=self.c["bg"])
        self.win.resizable(False, False)
        self.win.protocol("WM_DELETE_WINDOW", self.close)

        self._build()
        self._draw_chart()
        self._build_stats()

        self.win.update_idletasks()
        # 高度跟着设备数走，不然单设备时下面会空出一大块
        h = max(400, self.win.winfo_reqheight())
        sw = self.win.winfo_screenwidth()
        sh = self.win.winfo_screenheight()
        x = (sw - self.WIDTH) // 2
        y = max(20, (sh - h) // 2 - 60)
        self.win.geometry("%dx%d+%d+%d" % (self.WIDTH, h, x, y))
        self.win.lift()
        try:
            self.win.focus_force()
        except Exception:
            pass

    # ---------- 构建 ----------

    def _build(self):
        c = self.c
        head = tk.Frame(self.win, bg=c["bg"])
        head.pack(fill="x", padx=20, pady=(16, 6))
        tk.Label(head, text="电量历史", bg=c["bg"], fg=c["fg"],
                 font=("Microsoft YaHei UI", 12, "bold")).pack(side="left")
        span = self._span_text()
        if span:
            tk.Label(head, text=span, bg=c["bg"], fg=c["dim"],
                     font=FONT_AXIS).pack(side="right")

        self.cv = tk.Canvas(self.win, width=self.CW, height=self.CH,
                            bg=c["canvas"], bd=0, highlightthickness=1,
                            highlightbackground=c["line"])
        self.cv.pack(padx=20, pady=(0, 10))

        self.stats = tk.Frame(self.win, bg=c["bg"])
        self.stats.pack(fill="x", padx=22)

        foot = tk.Frame(self.win, bg=c["bg"])
        foot.pack(side="bottom", fill="x", padx=20, pady=14)
        tk.Button(foot, text="打开数据文件夹", command=self._open_folder,
                  relief="flat", bg=c["bg"], fg=c["dim"],
                  activebackground=c["grid"], activeforeground=c["fg"],
                  bd=0, font=FONT_AXIS, cursor="hand2").pack(side="left")
        tk.Button(foot, text="关闭", command=self.close, relief="flat",
                  bg=c["bg"], fg=c["fg"], activebackground=c["grid"],
                  activeforeground=c["fg"], bd=0, font=FONT_STAT,
                  cursor="hand2").pack(side="right")

    def _span_text(self):
        allts = [t for s in self.series.values() for t, _ in s["pts"]]
        if not allts:
            return ""
        a, b = min(allts), max(allts)
        h = (b - a) / 3600.0
        # 同一天就只显示时分，省得两遍日期看着啰嗦
        same_day = time.strftime("%Y%m%d", time.localtime(a)) == \
                   time.strftime("%Y%m%d", time.localtime(b))
        fmt = "%H:%M" if same_day else "%m-%d %H:%M"
        txt = time.strftime(fmt, time.localtime(a)) + " ~ " + \
              time.strftime(fmt, time.localtime(b))
        if h < 1:
            txt += "（%.0f 分钟）" % max(1, h * 60)
        elif h < 48:
            txt += "（%.1f 小时）" % h
        else:
            txt += "（%.1f 天）" % (h / 24)
        return txt

    # ---------- 绘图 ----------

    def _insufficient(self):
        pts_all = [p for s in self.series.values() for p in s["pts"]]
        if len(pts_all) < 6:
            return True
        if self.t1 - self.t0 < 3600:
            return True
        rates = [_drain_rate(s["pts"]) for s in self.series.values() if s["pts"]]
        return all(r and r[1] is None for r in rates)

    def _draw_chart(self):
        cv, c = self.cv, self.c
        cv.delete("all")
        W, H = self.CW, self.CH
        # 左右各留 7px：不然最后一个数据点的圆点会被画布边缘裁掉一半
        x0, x1 = self.PAD_L + 7, W - self.PAD_R - 7
        y0, y1 = self.PAD_T, H - self.PAD_B

        for v in (0, 25, 50, 75, 100):
            y = y1 - v / 100.0 * (y1 - y0)
            cv.create_line(x0, y, x1, y, fill=c["grid"])
            cv.create_text(x0 - 8, y, text="%d%%" % v, anchor="e",
                           fill=c["dim"], font=FONT_AXIS)

        allts = [t for s in self.series.values() for t, _ in s["pts"]]
        if not allts:
            cv.create_text(W / 2.0, H / 2.0, text="还没有任何历史记录",
                           fill=c["dim"], font=FONT_TIP)
            return

        t0, t1 = min(allts), max(allts)
        if t1 - t0 < 600:
            t1 = t0 + 600
        self.t0, self.t1 = t0, t1
        span = float(t1 - t0)

        def X(t):
            return x0 + (t - t0) / span * (x1 - x0)

        def Y(v):
            return y1 - v / 100.0 * (y1 - y0)

        fmt = "%H:%M" if span < 86400 else "%m-%d %H:%M"
        for k in range(5):
            t = t0 + span * k / 4.0
            x = X(t)
            cv.create_line(x, y1, x, y1 + 4, fill=c["line"])
            # 首尾两个标签靠边对齐，否则会顶出画布被裁掉（"12-12 18:3"）
            anchor = "nw" if k == 0 else ("ne" if k == 4 else "n")
            cv.create_text(x, y1 + 12, text=time.strftime(fmt, time.localtime(t)),
                           anchor=anchor, fill=c["dim"], font=FONT_AXIS)

        ordered = sorted(self.series.items(), key=lambda kv: kv[1]["pts"][-1][0])
        for idx, (_key, s) in enumerate(ordered):
            pts = s["pts"]
            if not pts:
                continue
            col = LINE_COLORS[idx % len(LINE_COLORS)]
            coords = []
            for t, v in pts:
                coords.extend((X(t), Y(v)))
            if len(coords) >= 4:
                cv.create_line(*coords, fill=col, width=2)
            lx, ly = X(pts[-1][0]), Y(pts[-1][1])
            cv.create_oval(lx - 3, ly - 3, lx + 3, ly + 3,
                           fill=col, outline=c["canvas"], width=1)

        if self._insufficient():
            cv.create_text(W / 2.0, y0 + 22,
                           text="数据还不够，继续记录 24 小时后才能看出趋势",
                           fill=c["dim"], font=FONT_TIP)

    # ---------- 统计 ----------

    @staticmethod
    def _human(hours):
        if hours is None:
            return "?"
        if hours < 1:
            return "%d 分钟" % max(1, int(hours * 60))
        if hours < 48:
            return "%.1f 小时" % hours
        return "%.1f 天" % (hours / 24.0)

    def _build_stats(self):
        c = self.c
        for ch in self.stats.winfo_children():
            ch.destroy()
        if not self.series:
            tk.Label(self.stats, text="还没有历史记录，程序运行后会自动记录",
                     bg=c["bg"], fg=c["dim"], font=FONT_STAT).pack(anchor="w")
            return

        ordered = sorted(self.series.items(), key=lambda kv: kv[1]["pts"][-1][0])
        for idx, (_key, s) in enumerate(ordered):
            if not s["pts"]:
                continue
            col = LINE_COLORS[idx % len(LINE_COLORS)]
            row = tk.Frame(self.stats, bg=c["bg"])
            row.pack(fill="x", pady=2)
            tk.Label(row, text="\u25cf", bg=c["bg"], fg=col,
                     font=FONT_STAT).pack(side="left")
            tk.Label(row, text=s["name"], bg=c["bg"], fg=c["fg"],
                     font=FONT_STAT_B).pack(side="left", padx=(5, 12))
            cur, rate, left = _drain_rate(s["pts"])
            tk.Label(row, text="%d%%" % cur, bg=c["bg"], fg=c["fg"],
                     font=FONT_STAT_B).pack(side="left")
            if rate:
                tk.Label(row, text="每小时 %.1f%%" % rate, bg=c["bg"], fg=c["dim"],
                         font=FONT_STAT).pack(side="left", padx=(14, 0))
                tk.Label(row, text="预计还能用 " + self._human(left), bg=c["bg"],
                         fg=col, font=FONT_STAT_B).pack(side="left", padx=(14, 0))
            else:
                tk.Label(row, text="暂无掉电数据", bg=c["bg"], fg=c["dim"],
                         font=FONT_STAT).pack(side="left", padx=(14, 0))

    # ---------- 动作 ----------

    def _open_folder(self):
        try:
            os.makedirs(DATA_DIR, exist_ok=True)
            os.startfile(DATA_DIR)
        except Exception:
            pass

    def close(self):
        self.alive = False
        if getattr(self.app, "_history_win", None) is self:
            self.app._history_win = None
        try:
            self.win.destroy()
        except Exception:
            pass


# --------------------------------------------------------------------------
# 主应用
# --------------------------------------------------------------------------


class App(object):
    def __init__(self, dock_override=None):
        self.settings = Settings()
        if dock_override:
            self.settings.set("Dock", dock_override)
        self.devices = []
        self.last_logged = {}
        self._notified = set()
        self._busy = False
        # 每个地址最后一次真从 GATT 读到的电量。断开连接时 WinRT 拿不到值，
        # Device.level 会退回 PnP 里那个陈旧缓存（僵尸节点上是出厂时的 100%），
        # 显示出来就变成「电量在 100 和 20 之间跳」。这里用真值兜住。
        self._real = {}
        # 每个地址的平滑状态：[当前显示值, 连续上涨次数]
        self._smooth = {}

        self.root = tk.Tk()
        # Tk 的默认标题是 "tk"，会原样出现在任务管理器里，改掉
        self.root.title("WirelessBattery")
        # 不设的话标题栏上是 Tk 那只羽毛。用 iconphoto 而不是 iconbitmap：
        # 后者在 withdraw 的 root 上不生效，子窗口也就继承不到。
        # default=True 让之后新建的 Toplevel 也一起用这个图标。
        self._icon_photo = None
        _ico = os.path.join(RES_DIR, "icon.ico")
        if os.path.exists(_ico):
            try:
                _im = Image.open(_ico)
                _im = _im.resize((64, 64), Image.LANCZOS)
                self._icon_photo = ImageTk.PhotoImage(_im)
                self.root.iconphoto(True, self._icon_photo)
                _dbg("窗口图标已设置: %s" % _ico)
            except Exception as exc:
                _dbg("设置窗口图标失败 %r" % (exc,))
        else:
            _dbg("找不到图标文件 %s" % _ico)
        self.root.withdraw()
        self.strip = Strip(self)

        self.root.after(200, self.refresh_async)
        self.root.after(POLL_SECONDS * 1000, self._tick)

    # ---------- 刷新 ----------

    def _tick(self):
        self.refresh_async()
        self.root.after(POLL_SECONDS * 1000, self._tick)

    def refresh_async(self):
        if self._busy:
            return
        self._busy = True
        threading.Thread(target=self._refresh_worker, daemon=True).start()

    def _refresh_worker(self):
        try:
            devices = read_all_devices()
        except Exception:
            devices = []
        try:
            self.root.after(0, self._apply, devices)
        except Exception:
            pass

    # 平滑窗口长度（轮询次数，60 秒一轮 ≈ 7 分钟）。
    #
    # 为什么用中位数而不是"只降不升"：这只鼠标的 0x2A19 是固件按电压估出来的，
    # 实测在 17~21 之间反复横跳（见 history.csv 12:09 之后那一段）。
    # 之前用"比当前低就采信、比当前高要攒够 5 点"，结果抖动的最低点 17 被当成
    # 真值一路采信，之后回升最多只有 4 点、永远攒不够 5，显示值就永久卡在 17
    # ——而真实电量一直是 20 左右。重启后重新采信当前读数，又跳回 21。
    # 这才是"电量自己跳上跳下"的根因：不是读数在变，是平滑算法把它往下棘轮锁死了。
    #
    # 中位数对上下抖动同时免疫，也不会单向下探；真掉电/真充电时整窗跟着平移，
    # 只滞后约半窗（3~4 个点），对 60 秒一轮的刷新完全可以接受。
    SMOOTH_WINDOW = 7

    def _organize(self, devices):
        """把原始读数整理成要显示的列表。

        三件事：断开时别退回陈旧缓存、同一台设备的僵尸节点合并、平滑抖动。
        """
        for d in devices:
            if d.connected is True and d.level is not None:
                self._real[d.addr] = d.level
            elif d.connected is False:
                prev = self._real.get(d.addr)
                if prev is not None:
                    d.level = prev

        devices = prune_devices(devices)

        for d in devices:
            if d.level is None or d.connected is not True:
                d.shown = d.level
                continue
            buf = self._smooth.get(d.addr)
            if buf is None:
                # 首次见到：用历史里最近的读数预热，启动瞬间就是稳定值。
                # 不预热的话窗口从空开始，前 7 分钟会跟着原始读数一起抖。
                buf = self._smooth[d.addr] = _seed_window(d.addr)
            buf.append(d.level)
            if len(buf) > self.SMOOTH_WINDOW:
                del buf[0]
            ordered = sorted(buf)
            d.shown = ordered[len(ordered) // 2]
        return devices

    def _apply(self, devices):
        self._busy = False
        try:
            devices = self._organize(devices)
        except Exception as exc:
            _dbg("整理设备列表失败 %r" % (exc,))
        self.devices = devices
        _dbg("读到 %d 个设备: %s" % (
            len(devices),
            [(d.name, d.level, d.shown, d.connected) for d in devices]))
        try:
            self.strip.render(devices)
        except Exception:
            pass
        log_history(devices, self.last_logged)
        self._check_low(devices)

    def _check_low(self, devices):
        if not self.settings.get("Notify"):
            return
        th = self.settings.get("Threshold")
        for d in devices:
            if not d.is_live or d.shown is None:
                continue
            key = (d.addr, d.shown)
            if d.shown <= th and key not in self._notified:
                self._notified.add(key)
                self._toast("%s 电量 %d%%" % (d.name or "设备", d.shown),
                            "建议现在充电")

    def _toast(self, title, body):
        try:
            t = tk.Toplevel(self.root)
            t.overrideredirect(True)
            t.attributes("-topmost", True)
            light = system_is_light()
            bg = "#fafafa" if light else "#1e1e20"
            fg = "#1a1a1e" if light else "#f0f0f2"
            t.configure(bg=bg)
            tk.Label(t, text=title, bg=bg, fg=fg,
                     font=("Microsoft YaHei UI", 10, "bold")).pack(
                anchor="w", padx=14, pady=(10, 0))
            tk.Label(t, text=body, bg=bg, fg=fg,
                     font=("Microsoft YaHei UI", 9)).pack(
                anchor="w", padx=14, pady=(2, 10))
            t.update_idletasks()
            sw, sh = t.winfo_screenwidth(), t.winfo_screenheight()
            w, h = t.winfo_width(), t.winfo_height()
            rect = _taskbar_rect()
            bottom = rect[1] if rect else sh
            t.geometry("+%d+%d" % (sw - w - 20, bottom - h - 16))
            t.after(8000, t.destroy)
        except Exception:
            pass

    # ---------- 菜单动作 ----------

    def set_dock(self, mode):
        self.settings.set("Dock", mode)
        self.strip.apply_dock()

    def set_threshold(self, value):
        self.settings.set("Threshold", value)
        self.strip.render(self.devices)

    def toggle_notify(self):
        self.settings.set("Notify", 0 if self.settings.get("Notify") else 1)
        # 重新武装提醒：从关到开时应该允许再弹一次
        self._notified.clear()

    def toggle_autostart(self):
        set_autostart(not is_autostart_enabled())

    def open_history(self):
        """打开电量历史窗口。已经开着就把它提到前面，不重复开。"""
        w = getattr(self, "_history_win", None)
        if w is not None and w.alive:
            try:
                w.win.deiconify()
                w.win.lift()
                w.win.focus_force()
            except Exception:
                pass
            return
        try:
            self._history_win = HistoryWindow(self)
        except Exception as exc:
            _dbg("历史窗口打开失败 %r" % (exc,))

    def show_details(self):
        win = tk.Toplevel(self.root)
        win.title("设备详情")
        win.attributes("-topmost", True)
        win.resizable(False, False)
        light = system_is_light()
        bg = "#fafafa" if light else "#1e1e20"
        fg = "#1a1a1e" if light else "#f0f0f2"
        win.configure(bg=bg)
        if not self.devices:
            tk.Label(win, text="未发现带电池的蓝牙设备", bg=bg, fg=fg,
                     font=("Microsoft YaHei UI", 10)).pack(padx=24, pady=20)
        for d in self.devices:
            frame = tk.Frame(win, bg=bg)
            frame.pack(fill="x", padx=18, pady=6)
            state = "已连接" if d.connected else ("未连接" if d.connected is False else "未知")
            lvl = "?" if d.level is None else "%d%%" % d.level
            tk.Label(frame, text=d.name or "未命名设备", bg=bg, fg=fg,
                     font=("Microsoft YaHei UI", 10, "bold")).pack(anchor="w")
            tk.Label(frame, text="%s · %s · 更新于 %s" % (
                lvl, state, time.strftime("%H:%M:%S", time.localtime(d.updated))),
                bg=bg, fg="#8a8c94", font=("Microsoft YaHei UI", 9)).pack(anchor="w")
        tk.Button(win, text="关闭", command=win.destroy, relief="flat",
                  bg=bg, fg=fg).pack(pady=(6, 12))

    def quit(self):
        try:
            self.root.quit()
            self.root.destroy()
        except Exception:
            pass

    def run(self):
        self.root.mainloop()


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------


def detach_if_console():
    """被 python.exe / pyw.exe 这类控制台宿主拉起时，改用 pythonw 重启后退出。

    判断依据是解释器文件名而不是 GetConsoleWindow()：后者在没有可见控制台时
    也可能返回 0，不可靠。
    """
    if "--no-detach" in sys.argv:
        return False
    if FROZEN:
        # 打包后的 exe 本身就是 GUI 子系统，不存在控制台可脱离
        return False
    exe = sys.executable
    if os.path.basename(exe).lower() == "pythonw.exe":
        return False
    pyw = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if not os.path.exists(pyw):
        return False
    args = [pyw, os.path.abspath(__file__)] + [
        a for a in sys.argv[1:] if a != "--no-detach"
    ]
    try:
        subprocess.Popen(args, creationflags=0x00000008 | 0x08000000, close_fds=True)
        _dbg("已脱离控制台，改用 %s" % pyw)
        return True
    except Exception as exc:
        _dbg("脱离失败 %r" % (exc,))
        return False


def single_instance():
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW(None, False, "WirelessBattery_SingleInstance")
        err = ctypes.get_last_error()
        _dbg("single_instance err=%s" % err)
        return err != 183
    except Exception as exc:
        _dbg("single_instance 异常 %r" % (exc,))
        return True


def diag():
    raw = read_all_devices()
    devices = prune_devices(raw)
    print("%-26s %-14s %-6s %-8s %s" % ("名称", "地址", "电量", "连接", "类型"))
    if not devices:
        print("（未发现带电池属性的蓝牙设备）")
    for d in devices:
        conn = {True: "已连接", False: "未连接", None: "未知"}[d.connected]
        print("%-26s %-14s %-6s %-8s %s" % (
            (d.name or "?")[:24], "%012x" % d.addr,
            "?" if d.level is None else "%d%%" % d.level, conn, d.kind()))
    print("")
    if len(raw) > len(devices):
        print("已忽略 %d 条未连接的重复配对记录：" % (len(raw) - len(devices)))
        shown = {(d.addr, d.iid) for d in devices}
        for d in raw:
            if (d.addr, d.iid) not in shown:
                print("  %-24s %012x  %s" % (
                    (d.name or "?")[:22], d.addr,
                    "?" if d.level is None else "%d%%" % d.level))
        print("")
    print("WinRT 可用:", WINRT_OK)
    return 0


def render_preview(outdir):
    """用假数据渲染电量条，便于检查多设备排版。"""
    os.makedirs(outdir, exist_ok=True)
    mocks = []
    for name, lvl, conn in (
        ("MCHOSE G3 A", 100, True),
        ("Keychron K8", 62, True),
        ("Baseus Bowie D05", 18, True),
        ("XL-002", 45, False),
    ):
        d = Device("", name, 0, lvl)
        d.connected = conn
        d.level = lvl
        mocks.append(d)

    for tag, devices in (("single", mocks[:1]), ("multi", mocks)):
        for light in (False, True):
            img = render_strip(devices, light, 20)
            name = "strip_%s_%s.png" % (tag, "light" if light else "dark")
            img.resize((img.width * 3, img.height * 3), 0).save(
                os.path.join(outdir, name))
    print("预览已生成到", outdir)
    return 0


def main(argv):
    _dbg("main 启动 argv=%r exe=%s" % (argv, sys.executable))
    _dbg("frozen=%s WinRT 可用=%s BASE_DIR=%s" % (FROZEN, WINRT_OK, BASE_DIR))
    if "--render" in argv:
        i = argv.index("--render")
        out = argv[i + 1] if len(argv) > i + 1 else os.path.join(BASE_DIR, "_preview")
        return render_preview(out)
    if "--diag" in argv:
        return diag()
    if detach_if_console():
        return 0
    if not single_instance():
        return 0
    dock = None
    if "--dock" in argv:
        i = argv.index("--dock")
        if len(argv) > i + 1:
            dock = argv[i + 1]
    App(dock_override=dock).run()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except SystemExit:
        raise
    except Exception:
        import traceback
        try:
            with open(os.path.join(BASE_DIR, "error.log"), "a", encoding="utf-8") as f:
                f.write("%s\n%s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"),
                                      traceback.format_exc()))
        except Exception:
            pass
        raise
