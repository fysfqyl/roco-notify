#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""洛克王国：世界 —— 顶部警告通知声音与桌面提醒助手（Windows）。

核心特性：
  1. 实时自动识别任意游戏窗口大小与分辨率（基于 GetClientRect 真实渲染客户区 + UMG 顶部居中比例），
     兼容 720p/1080p/2K/4K、带鱼屏、自由拉伸窗口化与无边框全屏，仅读取屏幕像素，安全无注入。
  2. 仅在游戏处于前台时监测，切走自动暂停；切回前台同一帧立即同步窗口坐标并执行一次原图直读巡检，
     彻底解决切回时横幅已在画面上被吞入基线及“黑白状态反转”导致的漏报问题。
  3. 状态机双信号过滤 + 门限二次复核 + SHOWING 阶跃重触发与超时自愈，杜绝微小光影误锁卡死。
  4. 异步独立线程离线 OCR（RapidOCR）+ 音量独立可控提示音 + 默认启动双窗口图形界面。
"""

from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import queue
import struct
import sys
import threading
import time
import wave
from collections import deque
from ctypes import wintypes
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable


APP_DIR = Path(__file__).resolve().parent
RUNTIME_DIR = APP_DIR / "runtime"
VENDOR_DIR = APP_DIR / "vendor"
ALERT_WAV = APP_DIR / "alert.wav"
CONFIG_FILE = APP_DIR / "config.json"
LOG_DIR = APP_DIR / "logs"
EVENT_DIR = APP_DIR / "events"
LOG_FILE = LOG_DIR / "roco_notify.log"
ACTIVE_SCALED_WAV = LOG_DIR / "_active_alert.wav"

# 确保便携版 runtime 与 vendor 路径以及 Tcl/Tk 库路径就绪
for _extra_path in (str(APP_DIR), str(VENDOR_DIR), str(RUNTIME_DIR / "Lib")):
    if os.path.isdir(_extra_path) and _extra_path not in sys.path:
        sys.path.insert(0, _extra_path)

if (RUNTIME_DIR / "tcl" / "tcl8.6").is_dir():
    os.environ.setdefault("TCL_LIBRARY", str(RUNTIME_DIR / "tcl" / "tcl8.6"))
if (RUNTIME_DIR / "tcl" / "tk8.6").is_dir():
    os.environ.setdefault("TK_LIBRARY", str(RUNTIME_DIR / "tcl" / "tk8.6"))

# 基准参考分辨率（基于 1920×1080 纯游戏客户区校准）：
# 在 1920×1080 客户区下，顶部宽警告横幅水平居中，宽约 1496px（占 77.9%），
# 纵向位于 y=128..208（高 80px，中心约在 15.56% 高度处）。
# 游戏窗口大小任意变化时，按实际客户区尺寸 + UMG 顶部居中缩放规则动态换算！
REF_CLIENT_W = 1920.0
REF_CLIENT_H = 1080.0
BASE_ROI_WIDTH_RATIO = 1496.0 / REF_CLIENT_W    # 约 0.7792
BASE_ROI_TOP_RATIO = 128.0 / REF_CLIENT_H       # 约 0.1185
BASE_ROI_HEIGHT_RATIO = 80.0 / REF_CLIENT_H     # 约 0.0741

DEFAULT_KEYWORDS = ["过多", "清理"]

IS_WINDOWS = os.name == "nt"


if IS_WINDOWS:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", wintypes.DWORD),
            ("biWidth", wintypes.LONG),
            ("biHeight", wintypes.LONG),
            ("biPlanes", wintypes.WORD),
            ("biBitCount", wintypes.WORD),
            ("biCompression", wintypes.DWORD),
            ("biSizeImage", wintypes.DWORD),
            ("biXPelsPerMeter", wintypes.LONG),
            ("biYPelsPerMeter", wintypes.LONG),
            ("biClrUsed", wintypes.DWORD),
            ("biClrImportant", wintypes.DWORD),
        ]

    class BITMAPINFO(ctypes.Structure):
        _fields_ = [
            ("bmiHeader", BITMAPINFOHEADER),
            ("bmiColors", wintypes.DWORD * 3),
        ]

    gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
    gdi32.CreateCompatibleDC.restype = wintypes.HDC
    gdi32.CreateDIBSection.argtypes = [
        wintypes.HDC,
        ctypes.POINTER(BITMAPINFO),
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.HANDLE,
        wintypes.DWORD,
    ]
    gdi32.CreateDIBSection.restype = wintypes.HBITMAP
    gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
    gdi32.SelectObject.restype = wintypes.HGDIOBJ
    gdi32.BitBlt.argtypes = [
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.HDC,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.DWORD,
    ]
    gdi32.BitBlt.restype = wintypes.BOOL
    gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
    gdi32.DeleteObject.restype = wintypes.BOOL
    gdi32.DeleteDC.argtypes = [wintypes.HDC]
    gdi32.DeleteDC.restype = wintypes.BOOL

    user32.GetDC.argtypes = [wintypes.HWND]
    user32.GetDC.restype = wintypes.HDC
    user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
    user32.ReleaseDC.restype = ctypes.c_int
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    user32.GetClientRect.restype = wintypes.BOOL
    user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    user32.ClientToScreen.restype = wintypes.BOOL
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.IsIconic.argtypes = [wintypes.HWND]
    user32.IsIconic.restype = wintypes.BOOL
    user32.GetForegroundWindow.restype = wintypes.HWND


def enable_dpi_awareness() -> None:
    """开启 Per-Monitor DPI V2 感知，保证高分屏缩放下窗口坐标与物理像素 1:1 对齐。"""
    if not IS_WINDOWS:
        return
    try:
        user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))  # PER_MONITOR_AWARE_V2
        return
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass
    try:
        user32.SetProcessDPIAware()
    except Exception:
        pass


def configure_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    if IS_WINDOWS:
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.SetConsoleTitleW.argtypes = [wintypes.LPCWSTR]
            kernel32.SetConsoleTitleW.restype = wintypes.BOOL
            kernel32.SetConsoleTitleW("洛克王国：世界 · 顶部通知提醒助手")
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 用户配置持久化
# ---------------------------------------------------------------------------


@dataclass
class RoiAdjust:
    """用户在自动适配基础上叠加的微调参数。"""

    offset_x_pct: float = 0.0   # 水平中心偏移（占客户区宽度百分比 -35 ~ +35）
    offset_y_pct: float = 0.0   # 垂直位置偏移（占客户区高度百分比 -15 ~ +55）
    width_scale: float = 1.0    # 检测框宽度缩放（0.25 ~ 1.35）
    height_scale: float = 1.0   # 检测框高度缩放（0.40 ~ 3.00）

    def clamped(self) -> "RoiAdjust":
        return RoiAdjust(
            offset_x_pct=max(-35.0, min(35.0, float(self.offset_x_pct))),
            offset_y_pct=max(-15.0, min(55.0, float(self.offset_y_pct))),
            width_scale=max(0.25, min(1.35, float(self.width_scale))),
            height_scale=max(0.40, min(3.00, float(self.height_scale))),
        )


@dataclass
class AppConfig:
    keywords: list[str] = field(default_factory=lambda: list(DEFAULT_KEYWORDS))
    sensitivity: str = "normal"          # low / normal / high
    volume: int = 85                     # 0 ~ 100
    custom_wav_path: str = ""            # 空字符串代表使用内置清亮三连音
    cooldown_seconds: float = 0.0        # 连续提醒最小间隔秒数（0 表示每次新横幅都响）
    roi_offset_x_pct: float = 0.0
    roi_offset_y_pct: float = 0.0
    roi_width_scale: float = 1.0
    roi_height_scale: float = 1.0
    overlay_enabled: bool = True         # 是否显示游戏角落置顶迷你状态小窗
    overlay_x: int | None = None
    overlay_y: int | None = None
    overlay_opacity: float = 0.88
    save_mode: str = "alert_only"        # alert_only / all_ocr / none
    max_saved_events: int = 50           # 最多保留最近多少次事件截图

    def roi_adjust(self) -> RoiAdjust:
        return RoiAdjust(
            offset_x_pct=self.roi_offset_x_pct,
            offset_y_pct=self.roi_offset_y_pct,
            width_scale=self.roi_width_scale,
            height_scale=self.roi_height_scale,
        ).clamped()

    def sanitize(self) -> None:
        cleaned_kw = []
        for kw in self.keywords:
            s = str(kw).strip()
            if s and s not in cleaned_kw:
                cleaned_kw.append(s)
        self.keywords = cleaned_kw if cleaned_kw else list(DEFAULT_KEYWORDS)
        if self.sensitivity not in TUNINGS:
            self.sensitivity = "normal"
        self.volume = max(0, min(100, int(self.volume)))
        self.cooldown_seconds = max(0.0, min(30.0, float(self.cooldown_seconds)))
        adj = self.roi_adjust()
        self.roi_offset_x_pct = adj.offset_x_pct
        self.roi_offset_y_pct = adj.offset_y_pct
        self.roi_width_scale = adj.width_scale
        self.roi_height_scale = adj.height_scale
        self.overlay_opacity = max(0.50, min(0.98, float(self.overlay_opacity)))
        if self.save_mode not in ("alert_only", "all_ocr", "none"):
            self.save_mode = "alert_only"
        self.max_saved_events = max(5, min(500, int(self.max_saved_events)))

    @classmethod
    def load(cls, path: Path = CONFIG_FILE) -> "AppConfig":
        cfg = cls()
        if path.is_file():
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    valid_fields = {f for f in cls.__dataclass_fields__}
                    filtered = {k: v for k, v in raw.items() if k in valid_fields}
                    cfg = cls(**filtered)
            except Exception:
                pass
        cfg.sanitize()
        return cfg

    def save(self, path: Path = CONFIG_FILE) -> None:
        self.sanitize()
        try:
            tmp = path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(asdict(self), ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(path)
        except OSError:
            pass


class Logger:
    """线程安全日志记录器：同时写入文件并回调 UI 日志面板。"""

    def __init__(self, echo: bool = True, callback: Callable[[str], None] | None = None):
        self.echo = echo
        self.callback = callback
        self._lock = threading.Lock()
        LOG_DIR.mkdir(parents=True, exist_ok=True)

    def __call__(self, message: str) -> None:
        now = datetime.now()
        stamp = now.strftime("%H:%M:%S")
        line = f"[{stamp}] {message}"
        with self._lock:
            if self.echo and sys.stdout is not None:
                try:
                    print(line, flush=True)
                except Exception:
                    pass
            try:
                with open(LOG_FILE, "a", encoding="utf-8") as fh:
                    fh.write(now.strftime("%Y-%m-%d ") + line + "\n")
            except OSError:
                pass
        cb = self.callback
        if cb is not None:
            try:
                cb(line)
            except Exception:
                pass


# ---------------------------------------------------------------------------
# 窗口定位与任意分辨率自适应检测区换算
# ---------------------------------------------------------------------------


def _window_title(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(max(length + 1, 2))
    user32.GetWindowTextW(hwnd, buf, len(buf))
    return buf.value


def _window_class(hwnd: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, len(buf))
    return buf.value


def _is_game_window(hwnd: int, title: str | None = None) -> bool:
    """Unreal 引擎游戏的窗口类固定为 UnrealWindow。"""
    if title is None:
        title = _window_title(hwnd)
    return "洛克王国" in title and _window_class(hwnd) == "UnrealWindow"


@dataclass(frozen=True)
class GameWindow:
    hwnd: int
    title: str
    window_rect: tuple[int, int, int, int]  # 窗口外框（含标题栏和系统阴影边框）
    client_rect: tuple[int, int, int, int]  # 纯游戏渲染画面在屏幕上的精确物理像素矩形

    @property
    def rect(self) -> tuple[int, int, int, int]:
        return self.client_rect

    @property
    def client_size(self) -> tuple[int, int]:
        return self.client_rect[2] - self.client_rect[0], self.client_rect[3] - self.client_rect[1]


def query_window_geometry(hwnd: int) -> GameWindow | None:
    """读取指定游戏窗口的最新外框与真实渲染客户区屏幕坐标。"""
    if not IS_WINDOWS or not hwnd:
        return None
    if not user32.IsWindow(hwnd) or not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
        return None
    wrect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(wrect)):
        return None
    crect = wintypes.RECT()
    pt = wintypes.POINT(0, 0)
    if (
        user32.GetClientRect(hwnd, ctypes.byref(crect))
        and (crect.right - crect.left) >= 320
        and (crect.bottom - crect.top) >= 200
        and user32.ClientToScreen(hwnd, ctypes.byref(pt))
    ):
        client_screen = (
            int(pt.x),
            int(pt.y),
            int(pt.x + crect.right - crect.left),
            int(pt.y + crect.bottom - crect.top),
        )
    else:
        client_screen = (int(wrect.left), int(wrect.top), int(wrect.right), int(wrect.bottom))

    cw, ch = client_screen[2] - client_screen[0], client_screen[3] - client_screen[1]
    if cw < 320 or ch < 200:
        return None
    title = _window_title(hwnd).strip()
    return GameWindow(
        hwnd=int(hwnd),
        title=title,
        window_rect=(int(wrect.left), int(wrect.top), int(wrect.right), int(wrect.bottom)),
        client_rect=client_screen,
    )


def find_game_windows() -> list[GameWindow]:
    if not IS_WINDOWS:
        return []
    found: list[GameWindow] = []
    proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def callback(hwnd: int, _lparam: int) -> bool:
        try:
            if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                return True
            title = _window_title(hwnd)
            if not _is_game_window(hwnd, title):
                return True
            info = query_window_geometry(int(hwnd))
            if info is not None:
                found.append(info)
        except Exception:
            pass
        return True

    user32.EnumWindows(proc_type(callback), 0)
    found.sort(key=lambda item: item.client_size[0] * item.client_size[1], reverse=True)
    return found


def locate_game(preferred_hwnd: int | None = None) -> GameWindow | None:
    """优先快速查询已绑定窗口句柄的最新尺寸，失效时重新枚举查找。"""
    if preferred_hwnd:
        fast = query_window_geometry(preferred_hwnd)
        if fast is not None and _is_game_window(preferred_hwnd, fast.title):
            return fast
    windows = find_game_windows()
    return windows[0] if windows else None


def compute_roi(
    client_rect: tuple[int, int, int, int],
    adjust: RoiAdjust | None = None,
) -> tuple[int, int, int, int]:
    """根据游戏当前实际渲染分辨率自适应计算顶部通知检测区域。

    采用 Unreal Engine UMG 顶部居中（Top-Center）DPI 缩放模型：
      - 在任意 16:9 分辨率（720p / 900p / 1080p / 2K / 4K / 任意拉伸窗口）下等比缩放；
      - 在 21:9 超宽带鱼屏下保持顶部水平居中且按短边比例缩放，不会把两侧无关风景框入；
      - 在窄比例窗口下自动钳制于客户区内部，并叠加用户的百分比偏移与缩放微调。
    """
    adj = (adjust or RoiAdjust()).clamped()
    left, top, right, bottom = client_rect
    cw = max(320, right - left)
    ch = max(200, bottom - top)

    # Unreal UMG 默认按 Shortest Side（相对 1920×1080）缩放顶部横幅
    ui_scale = min(cw / REF_CLIENT_W, ch / REF_CLIENT_H)
    ref_w = REF_CLIENT_W * BASE_ROI_WIDTH_RATIO * ui_scale * adj.width_scale
    ref_h = REF_CLIENT_H * BASE_ROI_HEIGHT_RATIO * ui_scale * adj.height_scale
    ref_top = REF_CLIENT_H * BASE_ROI_TOP_RATIO * ui_scale

    roi_w = int(round(min(cw - 16, max(120.0, ref_w))))
    roi_h = int(round(min(max(24, ch // 2), max(20.0, ref_h))))

    center_x = left + cw * (0.5 + adj.offset_x_pct / 100.0)
    top_y = top + ref_top + ch * (adj.offset_y_pct / 100.0)

    x1 = int(round(center_x - roi_w / 2.0))
    x1 = max(left + 4, min(right - roi_w - 4, x1))
    x2 = x1 + roi_w

    y1 = int(round(top_y))
    y1 = max(top + 2, min(bottom - roi_h - 2, y1))
    y2 = y1 + roi_h

    return validate_roi((x1, y1, x2, y2))


def roi_to_adjust(
    client_size: tuple[int, int],
    rel_x: float,
    rel_y: float,
    roi_w: float,
    roi_h: float,
) -> RoiAdjust:
    """将游戏客户区内的相对像素区域 (rel_x, rel_y, roi_w, roi_h) 精确反算为自适应比例 RoiAdjust。"""
    cw = max(320.0, float(client_size[0]))
    ch = max(200.0, float(client_size[1]))
    ui_scale = min(cw / REF_CLIENT_W, ch / REF_CLIENT_H)
    base_w = max(1.0, REF_CLIENT_W * BASE_ROI_WIDTH_RATIO * ui_scale)
    base_h = max(1.0, REF_CLIENT_H * BASE_ROI_HEIGHT_RATIO * ui_scale)
    base_top = REF_CLIENT_H * BASE_ROI_TOP_RATIO * ui_scale

    safe_w = max(80.0, min(cw - 8.0, float(roi_w)))
    safe_h = max(16.0, min(ch / 2.0, float(roi_h)))
    width_scale = safe_w / base_w
    height_scale = safe_h / base_h

    center_rel_x = float(rel_x) + safe_w / 2.0
    offset_x_pct = (center_rel_x / cw - 0.5) * 100.0
    offset_y_pct = ((float(rel_y) - base_top) / ch) * 100.0

    return RoiAdjust(
        offset_x_pct=round(offset_x_pct, 3),
        offset_y_pct=round(offset_y_pct, 3),
        width_scale=round(width_scale, 4),
        height_scale=round(height_scale, 4),
    ).clamped()


def game_is_foreground() -> tuple[bool, int]:
    """返回 (游戏是否处于前台, 当前前台窗口句柄)。"""
    if not IS_WINDOWS:
        return False, 0
    try:
        hwnd = int(user32.GetForegroundWindow() or 0)
        if not hwnd:
            return False, 0
        return _is_game_window(hwnd), hwnd
    except Exception:
        return False, 0


def validate_roi(roi: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    x1, y1, x2, y2 = (int(v) for v in roi)
    w, h = x2 - x1, y2 - y1
    if not (80 <= w <= 6000 and 12 <= h <= 800):
        raise ValueError(f"检测框区域尺寸超出合理范围：{w}×{h}（宽应在 80~6000，高应在 12~800）")
    return x1, y1, x2, y2


class ScreenCapture:
    """用 GDI BitBlt 抓取屏幕上的一块矩形，仅依赖系统 DLL。"""

    def __init__(self, roi: tuple[int, int, int, int]):
        if not IS_WINDOWS:
            raise RuntimeError("此脚本仅支持 Windows。")
        self.roi = validate_roi(roi)
        self.x, self.y, self.x2, self.y2 = self.roi
        self.w, self.h = self.x2 - self.x, self.y2 - self.y
        self.n = self.w * self.h
        self._screen_dc = None
        self._mem_dc = None
        self._bitmap = None
        self._old_bitmap = None
        self._bits = ctypes.c_void_p()
        self._build()

    def _build(self) -> None:
        self._screen_dc = user32.GetDC(None)
        if not self._screen_dc:
            raise OSError("无法获取屏幕设备上下文（GetDC 失败）。")
        self._mem_dc = gdi32.CreateCompatibleDC(self._screen_dc)
        if not self._mem_dc:
            self.close()
            raise OSError("CreateCompatibleDC 失败。")
        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = self.w
        bmi.bmiHeader.biHeight = -self.h  # 负数：自顶向下像素顺序
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB
        self._bitmap = gdi32.CreateDIBSection(
            self._screen_dc, ctypes.byref(bmi), 0, ctypes.byref(self._bits), None, 0
        )
        if not self._bitmap or not self._bits.value:
            self.close()
            raise OSError("CreateDIBSection 失败。")
        self._old_bitmap = gdi32.SelectObject(self._mem_dc, self._bitmap)

    def grab(self) -> bytes | None:
        if not self._mem_dc:
            return None
        ok = gdi32.BitBlt(
            self._mem_dc,
            0,
            0,
            self.w,
            self.h,
            self._screen_dc,
            self.x,
            self.y,
            0x00CC0020,  # SRCCOPY
        )
        if not ok:
            return None
        return ctypes.string_at(self._bits.value, self.n * 4)

    def close(self) -> None:
        try:
            if self._mem_dc and self._old_bitmap:
                gdi32.SelectObject(self._mem_dc, self._old_bitmap)
        except Exception:
            pass
        try:
            if self._bitmap:
                gdi32.DeleteObject(self._bitmap)
        except Exception:
            pass
        try:
            if self._mem_dc:
                gdi32.DeleteDC(self._mem_dc)
        except Exception:
            pass
        try:
            if self._screen_dc:
                user32.ReleaseDC(None, self._screen_dc)
        except Exception:
            pass
        self._mem_dc = self._screen_dc = self._bitmap = self._old_bitmap = None
        self._bits = ctypes.c_void_p()

    def __enter__(self) -> "ScreenCapture":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()


def decode_bgra(raw: bytes, n: int) -> tuple[bytearray, bytearray]:
    """使用 NumPy 向量化加速将 BGRA 解码为紧凑 RGB 与亮度数组（比纯 Python 循环快 30 倍以上）。"""
    try:
        import numpy as np

        arr = np.frombuffer(raw, dtype=np.uint8).reshape(n, 4)
        rgb_arr = np.ascontiguousarray(arr[:, 2::-1])  # BGR -> RGB
        b = arr[:, 0].astype(np.uint16)
        g = arr[:, 1].astype(np.uint16)
        r = arr[:, 2].astype(np.uint16)
        gray_arr = ((r * 77 + g * 150 + b * 29) >> 8).astype(np.uint8)
        return bytearray(rgb_arr.tobytes()), bytearray(gray_arr.tobytes())
    except Exception:
        rgb = bytearray(n * 3)
        gray = bytearray(n)
        j = 0
        k = 0
        for i in range(n):
            b = raw[j]
            g = raw[j + 1]
            r = raw[j + 2]
            rgb[k] = r
            rgb[k + 1] = g
            rgb[k + 2] = b
            gray[i] = (r * 77 + g * 150 + b * 29) >> 8
            j += 4
            k += 3
        return rgb, gray


# ---------------------------------------------------------------------------
# 加固版通知检测状态机（防吞横幅 + 防黑白反转 + 防 SHOWING 卡死）
# ---------------------------------------------------------------------------


@dataclass
class Reading:
    event: str | None
    phase: str
    mad_prev: float
    mad_anchor: float
    changed_frac: float
    changed_cols_frac: float
    elapsed_candidate: float = 0.0


@dataclass(frozen=True)
class Tuning:
    mad_on: float
    frac_on: float
    color_threshold: int
    alpha: float
    mad_off: float
    frac_off: float
    calm_threshold: float = 2.1
    settle_frames: int = 2
    settle_timeout: float = 1.0
    frac_max: float = 0.75
    cols_max: float = 0.98
    clear_frames: int = 2
    warmup_frames: int = 2
    showing_max_seconds: float = 8.5     # 防止静态偏差无限卡死在 SHOWING
    retrigger_mad: float = 4.2           # SHOWING 期间新横幅无缝顶替旧横幅的阶跃阈值


TUNINGS: dict[str, Tuning] = {
    "low": Tuning(
        mad_on=8.0, frac_on=0.16, color_threshold=22, alpha=0.10,
        mad_off=1.80, frac_off=0.040, calm_threshold=0.75, settle_timeout=2.0,
        retrigger_mad=5.2,
    ),
    "normal": Tuning(
        mad_on=6.0, frac_on=0.12, color_threshold=18, alpha=0.09,
        mad_off=1.50, frac_off=0.035, calm_threshold=0.85, settle_timeout=2.0,
        retrigger_mad=4.2,
    ),
    "high": Tuning(
        mad_on=4.60, frac_on=0.075, color_threshold=15, alpha=0.075,
        mad_off=1.20, frac_off=0.028, calm_threshold=1.05, settle_timeout=2.1,
        retrigger_mad=3.4,
    ),
}


class NotificationDetector:
    """基线与瞬时变化双信号 + 门限复核 + 阶跃重触发与超时自愈状态机。"""

    def __init__(self, width: int, height: int, sensitivity: str = "normal"):
        self.w = width
        self.h = height
        self.n = width * height
        self.tuning = TUNINGS.get(sensitivity, TUNINGS["normal"])
        self.reset()

    def set_sensitivity(self, sensitivity: str) -> None:
        if sensitivity in TUNINGS:
            self.tuning = TUNINGS[sensitivity]

    def reset(self) -> None:
        self.anchor_rgb: list[float] | None = None
        self.anchor_gray: list[float] | None = None
        self.last_gray: bytearray | None = None
        self.showing_gray: bytearray | None = None
        self.contaminated_gray: bytearray | None = None
        self.phase = "CLEAR"
        self.warmup = self.tuning.warmup_frames
        self.calm_count = 0
        self.retrigger_calm = 0
        self.candidate_start = 0.0
        self.showing_start = 0.0
        self.vanish_start = 0.0
        self.contaminated_start = 0.0
        self.last_event: str | None = None
        self.show_peak_mad = 0.0
        self.show_peak_frac = 0.0

    def mark_contaminated_baseline(self, gray: bytearray, now: float) -> None:
        """当切回首帧原图直读发现屏幕上已有警告横幅时调用：
        拒绝将该带横幅画面当作干净基线，转入 WAIT_CLEAN 等待该横幅消失后再建基线，
        彻底避免该横幅消失时把纯背景反判为新横幅（黑白反转）。
        """
        self.anchor_rgb = None
        self.anchor_gray = None
        self.contaminated_gray = bytearray(gray)
        self.contaminated_start = now
        self.calm_count = 0
        self.phase = "WAIT_CLEAN"

    def _set_anchor(self, rgb: bytearray | list[int], gray: bytearray | list[int]) -> None:
        self.anchor_rgb = [float(v) for v in rgb]
        self.anchor_gray = [float(v) for v in gray]

    def _adapt_anchor(self, rgb: bytearray, gray: bytearray, alpha: float) -> None:
        ar = self.anchor_rgb
        ag = self.anchor_gray
        if ar is None or ag is None:
            self._set_anchor(rgb, gray)
            return
        one_minus = 1.0 - alpha
        for i in range(self.n):
            ag[i] = ag[i] * one_minus + gray[i] * alpha
        for i in range(self.n * 3):
            ar[i] = ar[i] * one_minus + rgb[i] * alpha

    @staticmethod
    def _mean_abs_diff(a: bytearray, b: bytearray, n: int) -> float:
        try:
            import numpy as np

            aa = np.frombuffer(a, dtype=np.uint8)
            bb = np.frombuffer(b, dtype=np.uint8)
            return float(np.mean(np.abs(aa.astype(np.int16) - bb.astype(np.int16))))
        except Exception:
            total = 0
            for i in range(n):
                d = a[i] - b[i]
                total += d if d >= 0 else -d
            return total / max(1, n)

    def feed(self, rgb: bytearray, gray: bytearray, now: float) -> Reading:
        t = self.tuning
        n = self.n
        w = self.w
        h = self.h

        mad_prev = 0.0 if self.last_gray is None else self._mean_abs_diff(gray, self.last_gray, n)

        # 特殊恢复态：切回游戏瞬间已有横幅，等待该横幅消退并稳定后再建干净基线
        if self.phase == "WAIT_CLEAN":
            ref = self.contaminated_gray
            diff_from_banner = 0.0 if ref is None else self._mean_abs_diff(gray, ref, n)
            waited = now - self.contaminated_start
            # 当画面相对那条已有横幅发生了显著变化且当前帧间趋于稳定，或超时 6 秒，重建干净基线
            if (diff_from_banner >= max(3.0, t.mad_off * 2.0) and mad_prev < t.calm_threshold) or waited >= 6.0:
                self.calm_count += 1
                if self.calm_count >= 2 or waited >= 6.0:
                    self._set_anchor(rgb, gray)
                    self.contaminated_gray = None
                    self.phase = "CLEAR"
                    self.calm_count = 0
                    self.warmup = 0
                    self.last_gray = gray
                    return Reading("CLEARED", self.phase, mad_prev, 0.0, 0.0, 0.0)
            else:
                self.calm_count = 0
            self.last_gray = gray
            return Reading(None, "WAIT_CLEAN", mad_prev, diff_from_banner, 0.0, 0.0)

        if self.anchor_rgb is None or self.anchor_gray is None:
            self._set_anchor(rgb, gray)
            self.last_gray = gray
            self.phase = "CLEAR"
            self.warmup = t.warmup_frames
            return Reading("RESET", self.phase, mad_prev, 0.0, 0.0, 0.0)

        # 计算相对基线的亮度差、颜色变化面积与列覆盖率（优先用 NumPy 加速）
        try:
            import numpy as np

            rgb_np = np.frombuffer(rgb, dtype=np.uint8).reshape(h, w, 3).astype(np.float32)
            gray_np = np.frombuffer(gray, dtype=np.uint8).astype(np.float32)
            ar_np = np.asarray(self.anchor_rgb, dtype=np.float32).reshape(h, w, 3)
            ag_np = np.asarray(self.anchor_gray, dtype=np.float32)

            mad_anchor = float(np.mean(np.abs(gray_np - ag_np)))
            max_c = np.max(np.abs(rgb_np - ar_np), axis=2)
            mask = max_c > t.color_threshold
            changed_frac = float(np.mean(mask))
            cols_frac = float(np.mean(np.any(mask, axis=0)))
        except Exception:
            ar = self.anchor_rgb
            ag = self.anchor_gray
            total_anchor = 0.0
            changed = 0
            cols = bytearray(w)
            color_limit = t.color_threshold
            idx = 0
            k = 0
            for _y in range(h):
                for x in range(w):
                    gd = gray[idx] - ag[idx]
                    total_anchor += gd if gd >= 0 else -gd
                    dr = abs(rgb[k] - ar[k])
                    dg = abs(rgb[k + 1] - ar[k + 1])
                    db = abs(rgb[k + 2] - ar[k + 2])
                    m = dr if dr >= dg else dg
                    if db > m:
                        m = db
                    if m > color_limit:
                        changed += 1
                        cols[x] = 1
                    idx += 1
                    k += 3
            mad_anchor = total_anchor / n
            changed_frac = changed / n
            cols_frac = sum(cols) / w

        event: str | None = None
        elapsed = 0.0
        anomaly = (
            mad_anchor >= t.mad_on
            and changed_frac >= t.frac_on
            and changed_frac <= t.frac_max
            and cols_frac <= t.cols_max
        )

        if self.warmup > 0:
            # 若在热身帧期间突然弹出极明显的横幅，不把它吸进基线，直接转入候选确认！
            if anomaly and mad_prev < t.calm_threshold * 2.5:
                self.warmup = 0
                self.phase = "CANDIDATE"
                self.candidate_start = now
                self.calm_count = 1 if mad_prev < t.calm_threshold else 0
                self.last_gray = gray
                return Reading("CANDIDATE", self.phase, mad_prev, mad_anchor, changed_frac, cols_frac)
            self._adapt_anchor(rgb, gray, 0.28)
            self.warmup -= 1
            self.last_gray = gray
            return Reading(None, "WARMUP", mad_prev, mad_anchor, changed_frac, cols_frac)

        if self.phase == "CLEAR":
            if anomaly:
                self.phase = "CANDIDATE"
                self.candidate_start = now
                self.calm_count = 0
                event = "CANDIDATE"
            else:
                alpha = t.alpha
                if mad_anchor > t.mad_on * 0.65 and changed_frac < t.frac_on * 1.2:
                    alpha = min(0.24, t.alpha * 2.6)
                self._adapt_anchor(rgb, gray, alpha)

        elif self.phase == "CANDIDATE":
            elapsed = now - self.candidate_start
            if changed_frac < t.frac_off and mad_anchor < t.mad_off:
                self.phase = "CLEAR"
                self.calm_count = 0
                self._adapt_anchor(rgb, gray, 0.35)
                event = "DISMISSED"
            else:
                if mad_prev < t.calm_threshold:
                    self.calm_count += 1
                else:
                    self.calm_count = 0

                if self.calm_count >= t.settle_frames:
                    # 关键修复：确认进入 SHOWING 时必须复核 mad_on 与 frac_on 门槛！
                    # 防止瞬时光影回落到 1.6~3.0 后误入 SHOWING 并卡死状态机。
                    if (
                        elapsed <= t.settle_timeout
                        and mad_anchor >= t.mad_on * 0.88
                        and changed_frac >= t.frac_on * 0.85
                        and changed_frac <= t.frac_max
                        and cols_frac <= t.cols_max
                    ):
                        self.phase = "SHOWING"
                        self.calm_count = 0
                        self.retrigger_calm = 0
                        self.showing_start = now
                        self.showing_gray = bytearray(gray)
                        self.show_peak_mad = mad_anchor
                        self.show_peak_frac = changed_frac
                        event = "ALERT"
                    elif mad_anchor < t.mad_on * 0.88 or changed_frac < t.frac_on * 0.85:
                        # 已回落到触发线以下且画面稳定：只是短暂飞虫/光影波动，吸收回 CLEAR
                        self.phase = "CLEAR"
                        self.calm_count = 0
                        self._adapt_anchor(rgb, gray, 0.35)
                        event = "DISMISSED"
                    else:
                        self.phase = "REJECTED"
                        self.calm_count = 0
                        event = "REJECTED"
                elif elapsed > t.settle_timeout:
                    self.phase = "REJECTED"
                    self.calm_count = 0
                    event = "REJECTED_TIMEOUT"

        elif self.phase == "SHOWING":
            if mad_anchor > self.show_peak_mad:
                self.show_peak_mad = mad_anchor
            if changed_frac > self.show_peak_frac:
                self.show_peak_frac = changed_frac

            clearly_gone = changed_frac < t.frac_off and mad_anchor < t.mad_off
            dropped_from_peak = (
                mad_anchor < self.show_peak_mad * 0.64
                and changed_frac < self.show_peak_frac * 0.70
            )
            if clearly_gone or dropped_from_peak:
                self.calm_count += 1
                self.retrigger_calm = 0
                if self.calm_count >= t.clear_frames:
                    self.phase = "VANISHING"
                    self.calm_count = 0
                    self.showing_gray = None
                    self.vanish_start = now
                    event = "VANISHING"
            else:
                self.calm_count = 0
                # 关键修复 A：检测 SHOWING 期间是否有一条新横幅无缝顶替了上一条横幅！
                if self.showing_gray is not None:
                    mad_showing = self._mean_abs_diff(gray, self.showing_gray, n)
                    if mad_showing >= t.retrigger_mad and mad_prev < t.calm_threshold:
                        self.retrigger_calm += 1
                        if self.retrigger_calm >= 2 and anomaly:
                            self.retrigger_calm = 0
                            self.showing_start = now
                            self.showing_gray = bytearray(gray)
                            self.show_peak_mad = mad_anchor
                            self.show_peak_frac = changed_frac
                            event = "ALERT"
                    else:
                        self.retrigger_calm = 0

                # 关键修复 B：最长驻留超时自愈，防止背景永久改变（如切换地图/常驻 UI）导致卡死
                if event is None and (now - self.showing_start) >= t.showing_max_seconds and mad_prev < t.calm_threshold:
                    self.phase = "CLEAR"
                    self.calm_count = 0
                    self.retrigger_calm = 0
                    self.showing_gray = None
                    self.show_peak_mad = 0.0
                    self.show_peak_frac = 0.0
                    self._set_anchor(rgb, gray)
                    event = "SHOWING_TIMEOUT_RESET"

        elif self.phase == "VANISHING":
            reappeared = (
                mad_anchor >= max(5.5, t.mad_on * 1.6)
                and changed_frac >= max(0.08, t.frac_on * 1.8)
                and cols_frac <= t.cols_max
            )
            if reappeared:
                self.phase = "CANDIDATE"
                self.candidate_start = now
                self.calm_count = 0
                self.show_peak_mad = 0.0
                self.show_peak_frac = 0.0
                event = "CANDIDATE"
            else:
                self._adapt_anchor(rgb, gray, 0.45)
                if mad_prev < t.calm_threshold:
                    self.calm_count += 1
                elif self.calm_count > 0:
                    self.calm_count -= 1
                vanish_elapsed = now - self.vanish_start
                if self.calm_count >= 3 or (vanish_elapsed >= 0.75 and mad_prev < t.calm_threshold * 3.0):
                    self.phase = "CLEAR"
                    self.calm_count = 0
                    self.show_peak_mad = 0.0
                    self.show_peak_frac = 0.0
                    self._set_anchor(rgb, gray)
                    event = "CLEARED"

        elif self.phase == "REJECTED":
            if mad_prev < t.calm_threshold:
                self.calm_count += 1
            else:
                self.calm_count = 0
            if self.calm_count >= 3:
                self.phase = "CLEAR"
                self.calm_count = 0
                self._set_anchor(rgb, gray)
                event = "BASE_RESET"

        self.last_gray = gray
        self.last_event = event
        return Reading(event, self.phase, mad_prev, mad_anchor, changed_frac, cols_frac, elapsed)


# ---------------------------------------------------------------------------
# 离线文字识别（原图直读优先 + 前景分离与高对比度增强多路兜底）
# ---------------------------------------------------------------------------


# (模式, 前景阈值, 上采样倍数)
# 模式 "raw": 直接用原始画面（完全不受基线残影或刚切回未稳影响，首帧命中率极高！）
# 模式 "fg":  用弹出前基线抠出变化前景（消除复杂背景干扰）
# 模式 "clahe": 局部对比度增强原图（应对半透明淡入初期的浅色字）
OCR_VARIANTS: tuple[tuple[str, int, float], ...] = (
    ("raw", 0, 1.8),
    ("fg", 10, 2.0),
    ("clahe", 0, 2.0),
    ("fg", 6, 2.0),
    ("fg", 16, 2.0),
)


def matched_keywords(text: str, keywords: list[str] | tuple[str, ...] | None = None) -> list[str]:
    """返回 OCR 文本里命中的关键词列表。"""
    if not text:
        return []
    kw_list = keywords if keywords is not None else DEFAULT_KEYWORDS
    return [kw for kw in kw_list if kw and kw in text]


class KeywordRecognizer:
    """本机离线 RapidOCR 封装。"""

    def __init__(self) -> None:
        import cv2
        import numpy as np
        from rapidocr_onnxruntime import RapidOCR

        self.cv2 = cv2
        self.np = np
        self.engine = RapidOCR(intra_op_num_threads=2, inter_op_num_threads=1)
        warm = np.zeros((96, 480, 3), dtype=np.uint8)
        cv2.putText(warm, "WARM UP 12345", (12, 62), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (255, 255, 255), 2, cv2.LINE_AA)
        self.engine(warm)

    def _prepare_image(
        self,
        rgb: bytes | bytearray,
        anchor_rgb: list[float] | None,
        w: int,
        h: int,
        mode: str,
        threshold: int,
    ):
        np = self.np
        cv2 = self.cv2
        arr = np.frombuffer(rgb, dtype=np.uint8).reshape(h, w, 3)
        if mode == "fg" and anchor_rgb is not None and len(anchor_rgb) == w * h * 3:
            anchor = np.asarray(anchor_rgb, dtype=np.float32).reshape(h, w, 3)
            diff = np.max(np.abs(arr.astype(np.float32) - anchor), axis=2)
            iso = np.zeros_like(arr)
            mask = diff > threshold
            iso[mask] = arr[mask]
            bgr = np.ascontiguousarray(iso[:, :, ::-1])
        elif mode == "clahe":
            bgr = np.ascontiguousarray(arr[:, :, ::-1])
            lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB)
            l_ch, a_ch, b_ch = cv2.split(lab)
            clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(8, 4))
            l_eq = clahe.apply(l_ch)
            bgr = cv2.cvtColor(cv2.merge((l_eq, a_ch, b_ch)), cv2.COLOR_LAB2BGR)
        else:
            bgr = np.ascontiguousarray(arr[:, :, ::-1])
        return bgr

    def read_banner(
        self,
        rgb: bytes | bytearray,
        anchor_rgb: list[float] | None,
        w: int,
        h: int,
        attempt: int = 0,
    ) -> str:
        """返回去掉空白后的识别文字；识别不到时返回空字符串。"""
        mode, threshold, scale = OCR_VARIANTS[min(max(0, attempt), len(OCR_VARIANTS) - 1)]
        image = self._prepare_image(rgb, anchor_rgb, w, h, mode, threshold)
        if scale != 1.0:
            image = self.cv2.resize(image, None, fx=scale, fy=scale, interpolation=self.cv2.INTER_CUBIC)
        result, _elapsed = self.engine(image)
        if not result:
            return ""
        raw = "".join(str(item[1]) for item in result if len(item) >= 2)
        return "".join(raw.split())


# ---------------------------------------------------------------------------
# 声音合成、独立音量缩放播放与截图滚动管理
# ---------------------------------------------------------------------------


def ensure_alert_wav() -> None:
    """生成清晰的“叮-叮-当”三连音警报（约 2.7 秒）。"""
    if ALERT_WAV.exists() and ALERT_WAV.stat().st_size > 1000:
        return
    sr = 44100
    duration = 2.75
    buf = [0.0] * int(sr * duration)
    bursts = [
        (0.00, 1174.66, 0.50, 0.050),
        (0.16, 1174.66, 0.50, 0.050),
        (0.32, 1567.98, 1.02, 0.120),
        (0.86, 1174.66, 0.50, 0.050),
        (1.02, 1174.66, 0.50, 0.050),
        (1.18, 1567.98, 1.00, 0.120),
        (1.72, 1318.51, 0.50, 0.050),
        (1.88, 1318.51, 0.50, 0.050),
        (2.04, 1760.00, 1.05, 0.170),
    ]
    for start, freq, gain, tau in bursts:
        if gain > 0.5:
            gain = 1.02
        i0 = int(start * sr)
        count = min(int((tau * 6.5) * sr), len(buf) - i0)
        for j in range(count):
            tt = j / sr
            attack = min(1.0, tt / 0.004)
            envelope = attack * math.exp(-tt / tau)
            phase = 2.0 * math.pi * freq * tt
            tone = math.sin(phase) + 0.32 * math.sin(2.0 * phase) + 0.10 * math.sin(3.0 * phase)
            buf[i0 + j] += gain * envelope * tone * 0.44
    peak = max(1e-9, max(abs(v) for v in buf))
    scale = min(1.0, 0.86 / peak)
    frames = bytearray()
    for v in buf:
        sample = int(max(-1.0, min(1.0, v * scale)) * 32767)
        frames += struct.pack("<h", sample)
    ALERT_WAV.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(ALERT_WAV), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(bytes(frames))


class AudioPlayer:
    """支持 0%~100% 独立音量调节与自定义 WAV 文件的播放器（不修改系统全局音量）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cached_key: tuple[str, int, float] | None = None
        LOG_DIR.mkdir(parents=True, exist_ok=True)

    def _prepare_scaled_wav(self, src_path: Path, volume: int) -> Path:
        vol = max(0, min(100, int(volume)))
        if vol >= 99:
            return src_path
        try:
            mtime = src_path.stat().st_mtime
        except OSError:
            return src_path

        key = (str(src_path), vol, mtime)
        if self._cached_key == key and ACTIVE_SCALED_WAV.is_file():
            return ACTIVE_SCALED_WAV

        try:
            import numpy as np

            with wave.open(str(src_path), "rb") as rf:
                nch = rf.getnchannels()
                sw = rf.getsampwidth()
                fr = rf.getframerate()
                raw = rf.readframes(rf.getnframes())

            gain = vol / 100.0
            if sw == 2:
                samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) * gain
                out_bytes = np.clip(samples, -32768, 32767).astype(np.int16).tobytes()
            elif sw == 1:
                samples = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) * gain + 128.0
                out_bytes = np.clip(samples, 0, 255).astype(np.uint8).tobytes()
            elif sw == 4:
                samples = np.frombuffer(raw, dtype=np.int32).astype(np.float64) * gain
                out_bytes = np.clip(samples, -2147483648, 2147483647).astype(np.int32).tobytes()
            else:
                return src_path

            LOG_DIR.mkdir(parents=True, exist_ok=True)
            with wave.open(str(ACTIVE_SCALED_WAV), "wb") as wf:
                wf.setnchannels(nch)
                wf.setsampwidth(sw)
                wf.setframerate(fr)
                wf.writeframes(out_bytes)
            self._cached_key = key
            return ACTIVE_SCALED_WAV
        except Exception:
            return src_path

    def play(self, volume: int = 85, custom_wav: str = "", blocking: bool = False) -> None:
        vol = max(0, min(100, int(volume)))
        if vol <= 0:
            return
        with self._lock:
            try:
                import winsound

                ensure_alert_wav()
                target = Path(custom_wav) if custom_wav and Path(custom_wav).is_file() else ALERT_WAV
                play_path = self._prepare_scaled_wav(target, vol)
                flags = winsound.SND_FILENAME | winsound.SND_NODEFAULT
                if not blocking:
                    flags |= winsound.SND_ASYNC
                winsound.PlaySound(str(play_path), flags)
                return
            except Exception:
                pass
            try:
                import winsound

                if blocking:
                    winsound.Beep(1400, 450)
                else:
                    winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
            except Exception:
                pass

    def stop(self) -> None:
        try:
            import winsound

            winsound.PlaySound(None, winsound.SND_PURGE)
        except Exception:
            pass


_DEFAULT_PLAYER = AudioPlayer()


def play_alert(blocking: bool = False, volume: int = 100, custom_wav: str = "") -> None:
    _DEFAULT_PLAYER.play(volume=volume, custom_wav=custom_wav, blocking=blocking)


def stop_sound() -> None:
    _DEFAULT_PLAYER.stop()


def write_bmp(path: Path, width: int, height: int, bgra: bytes) -> None:
    """将 GDI 的 32 位 BGRA 数据存成标准自底向上（正高度）BMP，兼容所有图片查看器与 GDI+。"""
    stride = width * 4
    # 翻转为标准自底向上行序，提升 Windows 资源管理器缩略图与第三方库兼容性
    rows = [bgra[row_start : row_start + stride] for row_start in range(0, height * stride, stride)]
    bottom_up = b"".join(reversed(rows))
    file_header = b"BM" + struct.pack("<IHHI", 14 + 40 + len(bottom_up), 0, 0, 54)
    info_header = struct.pack("<IiiHHIIiiII", 40, width, height, 1, 32, 0, len(bottom_up), 0, 0, 0, 0)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(file_header + info_header + bottom_up)


def prune_saved_events(max_events: int) -> int:
    """滚动清理 events 目录，最多保留最近 max_events 次事件截图，返回删除的文件数。"""
    if not EVENT_DIR.is_dir():
        return 0
    files = sorted(
        (p for p in EVENT_DIR.iterdir() if p.is_file() and p.suffix.lower() in (".bmp", ".png")),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    # 每次事件最多包含 trigger + baseline 2 张图；按前缀时间戳分组统计
    groups: dict[str, list[Path]] = {}
    ordered_keys: list[str] = []
    for f in files:
        stem = f.stem
        for suffix in ("_trigger", "_baseline"):
            if stem.endswith(suffix):
                stem = stem[: -len(suffix)]
                break
        if stem not in groups:
            groups[stem] = []
            ordered_keys.append(stem)
        groups[stem].append(f)

    deleted = 0
    if len(ordered_keys) > max_events:
        for old_key in ordered_keys[max_events:]:
            for old_file in groups[old_key]:
                try:
                    old_file.unlink()
                    deleted += 1
                except OSError:
                    pass
    return deleted


# ---------------------------------------------------------------------------
# 后台监测引擎（供图形界面与 CLI 共用，异步 OCR 不阻塞采样和预览）
# ---------------------------------------------------------------------------


@dataclass
class AlertRecord:
    timestamp: str
    keywords: list[str]
    text: str
    attempt: int
    trigger_path: str = ""
    rgb_preview: bytes = b""
    preview_w: int = 0
    preview_h: int = 0


@dataclass
class EngineStatus:
    state: str = "loading"               # loading / error / paused_manual / waiting_game / paused_bg / monitoring / alerting
    state_label: str = "正在加载识别引擎…"
    game_title: str = ""
    client_size: tuple[int, int] = (0, 0)
    roi: tuple[int, int, int, int] = (0, 0, 0, 0)
    phase: str = "CLEAR"
    mad_anchor: float = 0.0
    changed_frac: float = 0.0
    mad_prev: float = 0.0
    alert_count: int = 0
    last_ocr_text: str = ""
    last_alert_keywords: list[str] = field(default_factory=list)
    last_alert_text: str = ""
    alert_flash_until: float = 0.0       # monotonic 时间戳：在此之前迷你小窗高亮闪烁
    preview_rgb: bytes = b""
    preview_w: int = 0
    preview_h: int = 0
    error_message: str = ""


@dataclass
class _OcrTask:
    session_id: int
    banner_id: int
    reason: str          # "banner" | "resume_scan"
    attempt: int
    rgb: bytes
    gray: bytes
    bgra: bytes
    baseline_bgra: bytes | None
    anchor_rgb: list[float] | None
    w: int
    h: int


class MonitorEngine:
    """线程化监测核心：12 FPS 画面采样 + 实时任意窗口大小跟随 + 独立线程 RapidOCR。"""

    def __init__(
        self,
        config: AppConfig,
        logger: Logger,
        manual_roi: tuple[int, int, int, int] | None = None,
        no_focus_check: bool = False,
        debug: bool = False,
        on_alert: Callable[[AlertRecord], None] | None = None,
    ):
        self.config = config
        self.log = logger
        self.manual_roi = validate_roi(manual_roi) if manual_roi else None
        self.no_focus_check = no_focus_check
        self.debug = debug
        self.on_alert = on_alert
        self.player = AudioPlayer()

        self._lock = threading.Lock()
        self._status = EngineStatus()
        self._history: deque[AlertRecord] = deque(maxlen=100)
        self._manual_paused = False
        self._force_recalc_roi = False
        self._stop_event = threading.Event()
        self._ocr_queue: queue.Queue[_OcrTask | None] = queue.Queue(maxsize=4)
        self._ocr_result_queue: queue.Queue[tuple[_OcrTask, str, float]] = queue.Queue()
        self._monitor_thread: threading.Thread | None = None
        self._ocr_thread: threading.Thread | None = None
        self._recognizer: KeywordRecognizer | None = None

    def start(self) -> None:
        if self._monitor_thread is not None and self._monitor_thread.is_alive():
            return
        self._stop_event.clear()
        self._monitor_thread = threading.Thread(target=self._run_loop, name="RocoMonitorLoop", daemon=True)
        self._monitor_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        try:
            self._ocr_queue.put_nowait(None)
        except queue.Full:
            pass
        self.player.stop()
        if self._monitor_thread is not None:
            self._monitor_thread.join(timeout=2.5)
        if self._ocr_thread is not None:
            self._ocr_thread.join(timeout=1.5)

    def set_manual_paused(self, paused: bool) -> None:
        with self._lock:
            self._manual_paused = paused
        self.log("[操作] 已手动暂停监测。" if paused else "[操作] 已恢复监测待命。")

    def is_manual_paused(self) -> bool:
        with self._lock:
            return self._manual_paused

    def notify_config_changed(self, roi_changed: bool = False) -> None:
        with self._lock:
            if roi_changed:
                self._force_recalc_roi = True

    def get_status(self) -> EngineStatus:
        with self._lock:
            return EngineStatus(
                state=self._status.state,
                state_label=self._status.state_label,
                game_title=self._status.game_title,
                client_size=self._status.client_size,
                roi=self._status.roi,
                phase=self._status.phase,
                mad_anchor=self._status.mad_anchor,
                changed_frac=self._status.changed_frac,
                mad_prev=self._status.mad_prev,
                alert_count=self._status.alert_count,
                last_ocr_text=self._status.last_ocr_text,
                last_alert_keywords=list(self._status.last_alert_keywords),
                last_alert_text=self._status.last_alert_text,
                alert_flash_until=self._status.alert_flash_until,
                preview_rgb=self._status.preview_rgb,
                preview_w=self._status.preview_w,
                preview_h=self._status.preview_h,
                error_message=self._status.error_message,
            )

    def get_history(self) -> list[AlertRecord]:
        with self._lock:
            return list(self._history)

    def test_sound(self) -> None:
        self.player.play(volume=self.config.volume, custom_wav=self.config.custom_wav_path, blocking=False)

    def compute_current_target_roi(self) -> tuple[tuple[int, int, int, int] | None, GameWindow | None]:
        """供 UI 的“屏幕红框校准”即时查询当前游戏窗口对应的检测框坐标（即使游戏在后台也可定位）。"""
        if self.manual_roi:
            return self.manual_roi, None
        game = locate_game()
        if game is None:
            return None, None
        return compute_roi(game.client_rect, self.config.roi_adjust()), game

    def _ocr_worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                task = self._ocr_queue.get(timeout=0.25)
            except queue.Empty:
                continue
            if task is None:
                break
            rec = self._recognizer
            if rec is None:
                continue
            started = time.perf_counter()
            try:
                anchor = None if task.reason == "resume_scan" else task.anchor_rgb
                attempt = 0 if task.reason == "resume_scan" else task.attempt
                text = rec.read_banner(task.rgb, anchor, task.w, task.h, attempt)
            except Exception as exc:
                text = ""
                self.log(f"[提示] 本次文字识别出错：{exc}")
            cost = time.perf_counter() - started
            self._ocr_result_queue.put((task, text, cost))

    def _submit_ocr(self, task: _OcrTask) -> bool:
        # 若队列已满，丢弃旧的未执行任务以保证最新帧优先识别
        while self._ocr_queue.qsize() >= 2:
            try:
                dropped = self._ocr_queue.get_nowait()
                if dropped is None:
                    self._ocr_queue.put_nowait(None)
                    return False
            except queue.Empty:
                break
        try:
            self._ocr_queue.put_nowait(task)
            return True
        except queue.Full:
            return False

    def _save_event_images(
        self,
        w: int,
        h: int,
        trigger_bgra: bytes,
        baseline_bgra: bytes | None,
        is_alert: bool,
    ) -> str:
        mode = self.config.save_mode
        if mode == "none":
            return ""
        if mode == "alert_only" and not is_alert:
            return ""
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
        trig_path = EVENT_DIR / f"{stamp}_trigger.bmp"
        base_path = EVENT_DIR / f"{stamp}_baseline.bmp"
        saved_str = ""
        try:
            write_bmp(trig_path, w, h, trigger_bgra)
            saved_str = str(trig_path)
            if baseline_bgra:
                write_bmp(base_path, w, h, baseline_bgra)
            prune_saved_events(self.config.max_saved_events)
        except Exception as exc:
            self.log(f"[提示] 保存截图失败：{exc}")
        return saved_str

    def _trigger_alert(
        self,
        matched: list[str],
        text: str,
        attempt_num: int,
        task: _OcrTask,
        last_alert_at: float,
    ) -> float:
        now_mono = time.monotonic()
        cooldown = self.config.cooldown_seconds
        in_cooldown = cooldown > 0 and (now_mono - last_alert_at) < cooldown

        saved_path = self._save_event_images(task.w, task.h, task.bgra, task.baseline_bgra, is_alert=True)
        stamp_hms = datetime.now().strftime("%H:%M:%S")

        with self._lock:
            self._status.alert_count += 1
            alert_idx = self._status.alert_count
            self._status.last_ocr_text = text
            self._status.last_alert_keywords = list(matched)
            self._status.last_alert_text = text
            self._status.alert_flash_until = now_mono + 4.5
            record = AlertRecord(
                timestamp=stamp_hms,
                keywords=list(matched),
                text=text,
                attempt=attempt_num,
                trigger_path=saved_path,
                rgb_preview=task.rgb,
                preview_w=task.w,
                preview_h=task.h,
            )
            self._history.appendleft(record)

        if not in_cooldown:
            self.player.play(volume=self.config.volume, custom_wav=self.config.custom_wav_path, blocking=False)
            last_alert_at = now_mono
            self.log(
                f"[提醒] 命中关键词“{'”/“'.join(matched)}”！（第 {alert_idx} 次，第 {attempt_num} 轮识别）"
                f" 内容：“{text}” 已播放提示音。"
            )
        else:
            self.log(
                f"[提醒-冷却静音] 命中“{'”/“'.join(matched)}”（距上次不足 {cooldown:.0f}s，仅闪烁不重复响铃）"
                f" 内容：“{text}”"
            )

        if self.on_alert is not None:
            try:
                self.on_alert(record)
            except Exception:
                pass
        return last_alert_at

    def _run_loop(self) -> None:
        self.log("=" * 64)
        self.log("洛克王国：世界 · 顶部通知提醒助手 已启动")
        self.log("说明：实时自适应任意游戏窗口大小，只读取屏幕像素做本机离线识别，安全无注入。")
        try:
            ensure_alert_wav()
        except Exception as exc:
            self.log(f"[警告] 生成默认提示音失败：{exc}")

        self.log("正在加载本机离线文字识别组件……")
        try:
            self._recognizer = KeywordRecognizer()
        except Exception as exc:
            msg = f"文字识别组件加载失败：{exc}"
            self.log(f"[错误] {msg}")
            with self._lock:
                self._status.state = "error"
                self._status.state_label = "OCR 组件加载失败"
                self._status.error_message = msg
            return

        self._ocr_thread = threading.Thread(target=self._ocr_worker_loop, name="RocoOcrWorker", daemon=True)
        self._ocr_thread.start()
        kw_str = "”或“".join(self.config.keywords)
        self.log(f"识别引擎就绪。当前提醒关键词：“{kw_str}”")

        cap: ScreenCapture | None = None
        detector: NotificationDetector | None = None
        game: GameWindow | None = None
        roi: tuple[int, int, int, int] | None = None
        session_active = False
        session_id = 0
        banner_id = 0
        resume_delay_frames = 0
        resume_scan_pending = False
        baseline_raw: bytes | None = None
        latest_raw: bytes | None = None
        latest_rgb: bytes = b""
        latest_gray: bytearray | None = None
        gate: dict | None = None
        last_rect_check = 0.0
        last_debug_at = 0.0
        last_alert_at = -999.0
        logged_waiting_game = False
        interval = 1.0 / 12.0
        next_sample = time.monotonic()

        def rebuild_pipeline(new_roi: tuple[int, int, int, int], reason_msg: str) -> bool:
            nonlocal cap, detector, roi, baseline_raw, gate
            try:
                new_cap = ScreenCapture(new_roi)
            except Exception as exc:
                self.log(f"[错误] 初始化截屏区域 {new_roi} 失败：{exc}")
                return False
            if cap is not None:
                cap.close()
            cap = new_cap
            roi = new_roi
            detector = NotificationDetector(cap.w, cap.h, self.config.sensitivity)
            baseline_raw = None
            gate = None
            if reason_msg:
                self.log(reason_msg)
            return True

        try:
            while not self._stop_event.is_set():
                now = time.monotonic()

                # 实时同步灵敏度与微调变更
                if detector is not None:
                    detector.set_sensitivity(self.config.sensitivity)

                with self._lock:
                    manual_paused = self._manual_paused
                    force_roi = self._force_recalc_roi
                    self._force_recalc_roi = False

                if manual_paused:
                    if session_active:
                        session_active = False
                        if detector is not None:
                            detector.reset()
                        gate = None
                    with self._lock:
                        self._status.state = "paused_manual"
                        self._status.state_label = "已手动暂停"
                    time.sleep(0.08)
                    next_sample = time.monotonic()
                    continue

                # 1. 检查游戏窗口是否存在以及是否在前台
                if self.no_focus_check:
                    focused = True
                    fg_hwnd = game.hwnd if game else 0
                else:
                    focused, fg_hwnd = game_is_foreground()

                # 当刚从后台切回前台、强制刷新 ROI 或每 0.25 秒定时检查窗口尺寸变化时，立即更新游戏窗口几何信息
                just_resumed = focused and not session_active
                if just_resumed or force_roi or now >= last_rect_check:
                    last_rect_check = now + (0.25 if focused else 0.8)
                    if self.manual_roi:
                        if roi != self.manual_roi or cap is None:
                            rebuild_pipeline(
                                self.manual_roi,
                                f"已应用手动检测区域：{self.manual_roi}（{self.manual_roi[2]-self.manual_roi[0]}×{self.manual_roi[3]-self.manual_roi[1]}）",
                            )
                    else:
                        prefer = fg_hwnd if (focused and fg_hwnd) else (game.hwnd if game else None)
                        current = locate_game(prefer)
                        if current is None:
                            if session_active or not logged_waiting_game:
                                self.log("[等待] 未检测到《洛克王国：世界》可见窗口，启动或恢复游戏窗口后将自动连接。")
                                logged_waiting_game = True
                            session_active = False
                            game = None
                            if detector is not None:
                                detector.reset()
                            gate = None
                            with self._lock:
                                self._status.state = "waiting_game"
                                self._status.state_label = "等待游戏启动…"
                                self._status.game_title = ""
                                self._status.client_size = (0, 0)
                            time.sleep(0.2)
                            next_sample = time.monotonic()
                            continue

                        logged_waiting_game = False
                        new_roi = compute_roi(current.client_rect, self.config.roi_adjust())
                        size_changed = game is None or current.client_size != game.client_size
                        if new_roi != roi or cap is None:
                            cw, ch = current.client_size
                            rw, rh = new_roi[2] - new_roi[0], new_roi[3] - new_roi[1]
                            msg = (
                                f"已自动适配游戏画面分辨率 {cw}×{ch} -> 检测区 ({new_roi[0]}, {new_roi[1]}) {rw}×{rh}"
                                if size_changed or roi is None
                                else f"检测到游戏窗口移动，已同步跟随到新坐标：({new_roi[0]}, {new_roi[1]}) {rw}×{rh}"
                            )
                            if not rebuild_pipeline(new_roi, msg):
                                time.sleep(0.2)
                                continue
                            if session_active:
                                # 在前台被拖动或改了分辨率：重新触发一次切回稳定与首帧原图巡检
                                session_id += 1
                                resume_delay_frames = 1
                                resume_scan_pending = True
                        game = current
                        with self._lock:
                            self._status.game_title = current.title
                            self._status.client_size = current.client_size
                            self._status.roi = new_roi

                # 2. 如果游戏不在前台：保持暂停待命
                if not focused:
                    if session_active:
                        session_active = False
                        session_id += 1
                        if detector is not None:
                            detector.reset()
                        baseline_raw = None
                        gate = None
                        self.log("[暂停] 游戏已切到后台，自动暂停监测；切回游戏后将自动恢复。")
                    # 清空后台前遗留的旧 OCR 结果
                    while not self._ocr_result_queue.empty():
                        try:
                            self._ocr_result_queue.get_nowait()
                        except queue.Empty:
                            break
                    with self._lock:
                        if game is None and not self.manual_roi:
                            self._status.state = "waiting_game"
                            self._status.state_label = "等待游戏启动…"
                        else:
                            self._status.state = "paused_bg"
                            self._status.state_label = "后台已暂停（切回游戏自动恢复）"
                            self._status.phase = "PAUSED"
                    time.sleep(0.04)
                    next_sample = time.monotonic()
                    continue

                if cap is None or detector is None:
                    time.sleep(0.05)
                    continue

                # 3. 刚切回游戏前台：开启新监测会话并安排切回首帧原图巡检！
                if not session_active:
                    session_active = True
                    session_id += 1
                    detector.reset()
                    baseline_raw = None
                    gate = None
                    # 跳过第 1 帧（约 80ms）避开系统窗口切换过渡残影，随后立即跑一次原图直读巡检
                    resume_delay_frames = 1
                    resume_scan_pending = True
                    next_sample = time.monotonic()
                    cw, ch = game.client_size if game else (cap.w, cap.h)
                    self.log(f"[监测中] 游戏已回到前台（画面 {cw}×{ch}），正在建立基线并检查当前顶部画面……")

                # 4. 处理异步 OCR 返回的识别结果（绝不阻塞采样帧率）
                while not self._ocr_result_queue.empty():
                    try:
                        done_task, text, cost = self._ocr_result_queue.get_nowait()
                    except queue.Empty:
                        break
                    if done_task.session_id != session_id:
                        continue

                    with self._lock:
                        if text:
                            self._status.last_ocr_text = text

                    matched = matched_keywords(text, self.config.keywords)

                    if done_task.reason == "resume_scan":
                        if self.debug:
                            self.log(f"[调试][切回巡检] 耗时 {cost:.2f}s，结果：“{text or '（无文字）'}”")
                        if matched:
                            # 切回瞬间屏幕上正好已有警告横幅！立即响铃并把基线标记为受污染，等待消退后再建干净基线
                            detector.mark_contaminated_baseline(bytearray(done_task.gray), time.perf_counter())
                            gate = {"id": done_task.banner_id, "state": "accepted", "attempts": 1, "next_at": 0.0, "last_text": text}
                            last_alert_at = self._trigger_alert(matched, text, 1, done_task, last_alert_at)
                        continue

                    # 常规横幅多轮识别结果
                    if gate is None or gate.get("id") != done_task.banner_id or gate.get("state") != "checking":
                        continue

                    gate["in_flight"] = False
                    gate["last_text"] = text
                    attempt_done = gate["attempts"]
                    if self.debug:
                        self.log(
                            f"[调试][OCR] 第 {attempt_done}/{len(OCR_VARIANTS)} 轮，耗时 {cost:.2f}s，结果：“{text or '（无文字）'}”"
                        )

                    if matched:
                        gate["state"] = "accepted"
                        last_alert_at = self._trigger_alert(matched, text, attempt_done, done_task, last_alert_at)
                    elif attempt_done >= len(OCR_VARIANTS):
                        gate["state"] = "ignored"
                        self._save_event_images(done_task.w, done_task.h, done_task.bgra, done_task.baseline_bgra, is_alert=False)
                        kw_now = "”或“".join(self.config.keywords)
                        self.log(f"[忽略] 横幅未包含“{kw_now}”。识别文字：“{text or '（无文字）'}”")
                    else:
                        gate["next_at"] = time.monotonic() + 0.05

                # 5. 按 12 FPS 节拍抓取屏幕检测区域
                now = time.monotonic()
                if now < next_sample:
                    time.sleep(min(0.015, next_sample - now))
                    continue
                next_sample += interval
                if next_sample < now - interval:
                    next_sample = now + interval

                raw = cap.grab()
                if raw is None:
                    time.sleep(0.08)
                    continue

                if resume_delay_frames > 0:
                    resume_delay_frames -= 1
                    continue

                rgb_ba, gray_ba = decode_bgra(raw, cap.n)
                latest_raw = raw
                latest_rgb = bytes(rgb_ba)
                latest_gray = gray_ba

                if baseline_raw is None and detector.phase == "CLEAR":
                    baseline_raw = bytes(raw)

                # 切回游戏后的第一帧有效画面：立即异步提交一次原图直读巡检！
                if resume_scan_pending:
                    resume_scan_pending = False
                    banner_id += 1
                    self._submit_ocr(
                        _OcrTask(
                            session_id=session_id,
                            banner_id=banner_id,
                            reason="resume_scan",
                            attempt=0,
                            rgb=latest_rgb,
                            gray=bytes(gray_ba),
                            bgra=bytes(raw),
                            baseline_bgra=None,
                            anchor_rgb=None,
                            w=cap.w,
                            h=cap.h,
                        )
                    )

                reading = detector.feed(rgb_ba, gray_ba, time.perf_counter())

                if reading.phase == "CLEAR" and reading.mad_anchor < 2.0:
                    # 保持一份干净安静的近期截图用于对比存档
                    baseline_raw = bytes(raw)

                if reading.event == "ALERT":
                    banner_id += 1
                    gate = {
                        "id": banner_id,
                        "state": "checking",
                        "attempts": 0,
                        "in_flight": False,
                        "next_at": 0.0,
                        "last_text": "",
                        "baseline_bgra": baseline_raw,
                    }
                    self.log(
                        f"[识别中] 检测到顶部新横幅（亮度差={reading.mad_anchor:.2f}，面积={reading.changed_frac:.1%}），正在识别文字……"
                    )
                elif reading.event == "CLEARED":
                    if gate is not None and gate.get("state") == "checking":
                        kw_now = "”或“".join(self.config.keywords)
                        self.log(
                            f"[忽略] 横幅已消退，期间未识别到“{kw_now}”（最后结果：“{gate.get('last_text') or '（无文字）'}”）。"
                        )
                    gate = None
                    self.log("[恢复] 顶部横幅已消退，继续监测。")
                elif reading.event == "SHOWING_TIMEOUT_RESET":
                    gate = None
                    if self.debug:
                        self.log("[自愈] 静态画面驻留超时，已自动刷新为新参考基线。")
                elif reading.event in ("REJECTED", "REJECTED_TIMEOUT") and self.debug:
                    self.log(f"[过滤] 判定为镜头或大面积背景运动（{reading.event}）。")

                # 6. 若当前横幅仍在显示且需要下一轮 OCR 识别，异步派发任务
                if (
                    gate is not None
                    and gate.get("state") == "checking"
                    and not gate.get("in_flight", False)
                    and reading.phase == "SHOWING"
                    and time.monotonic() >= gate.get("next_at", 0.0)
                    and latest_gray is not None
                ):
                    attempt_idx = gate["attempts"]
                    anchor_copy = list(detector.anchor_rgb) if detector.anchor_rgb is not None else None
                    submitted = self._submit_ocr(
                        _OcrTask(
                            session_id=session_id,
                            banner_id=gate["id"],
                            reason="banner",
                            attempt=attempt_idx,
                            rgb=latest_rgb,
                            gray=bytes(latest_gray),
                            bgra=bytes(latest_raw or raw),
                            baseline_bgra=gate.get("baseline_bgra"),
                            anchor_rgb=anchor_copy,
                            w=cap.w,
                            h=cap.h,
                        )
                    )
                    if submitted:
                        gate["attempts"] += 1
                        gate["in_flight"] = True

                # 7. 更新实时运行状态与画面预览供 UI 渲染
                now_mono = time.monotonic()
                with self._lock:
                    flashing = now_mono < self._status.alert_flash_until
                    self._status.state = "alerting" if flashing else "monitoring"
                    self._status.state_label = (
                        f"触发提醒：{ ' / '.join(self._status.last_alert_keywords) }"
                        if flashing
                        else "监测运行中"
                    )
                    self._status.phase = reading.phase
                    self._status.mad_anchor = reading.mad_anchor
                    self._status.changed_frac = reading.changed_frac
                    self._status.mad_prev = reading.mad_prev
                    self._status.preview_rgb = latest_rgb
                    self._status.preview_w = cap.w
                    self._status.preview_h = cap.h

                if self.debug and now_mono - last_debug_at >= 0.4:
                    last_debug_at = now_mono
                    self.log(
                        f"[调试] phase={reading.phase} mad={reading.mad_anchor:5.2f} "
                        f"frac={reading.changed_frac:5.1%} cols={reading.changed_cols_frac:4.0%} prev={reading.mad_prev:4.2f}"
                    )
        finally:
            if cap is not None:
                try:
                    cap.close()
                except Exception:
                    pass
            self.player.stop()
            with self._lock:
                total_alerts = self._status.alert_count
            self.log(f"监测已停止。本次共触发提醒 {total_alerts} 次。")


# ---------------------------------------------------------------------------
# CLI 入口与 UI 默认启动器
# ---------------------------------------------------------------------------


def print_window_info(config: AppConfig) -> int:
    windows = find_game_windows()
    if not windows:
        print("未找到标题含“洛克王国”的可见游戏窗口，请先启动游戏。")
        return 2
    for item in windows:
        roi = compute_roi(item.client_rect, config.roi_adjust())
        cw, ch = item.client_size
        print(f"窗口: {item.title}  hwnd={item.hwnd}")
        print(f"  -> 外框={item.window_rect}  真实游戏画面(客户区)={item.client_rect} ({cw}×{ch})")
        print(f"  -> 自适应检测区域: x={roi[0]}..{roi[2]}, y={roi[1]}..{roi[3]} ({roi[2]-roi[0]}×{roi[3]-roi[1]})")
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="洛克王国：世界 顶部警告通知提醒助手（默认启动图形界面；支持 --cli 命令行模式）。",
    )
    p.add_argument("--cli", action="store_true", help="使用纯命令行模式运行（不打开图形界面）")
    p.add_argument("--test", action="store_true", help="播放一次提示音并退出")
    p.add_argument("--debug", action="store_true", help="打印实时检测指标")
    p.add_argument("--sensitivity", choices=sorted(TUNINGS), default=None, help="覆盖灵敏度：low / normal / high")
    p.add_argument("--roi", nargs=4, type=int, metavar=("X1", "Y1", "X2", "Y2"), help="手动指定屏幕物理像素检测区域")
    p.add_argument("--no-focus-check", action="store_true", help="不检查游戏是否在前台（测试用）")
    p.add_argument("--list-windows", action="store_true", help="显示找到的游戏窗口分辨率和自动计算的检测区域")
    p.add_argument("--duration", type=float, default=0.0, help=argparse.SUPPRESS)
    return p


def run_cli(args: argparse.Namespace, config: AppConfig) -> int:
    log = Logger(echo=True)
    manual_roi = tuple(validate_roi(tuple(args.roi))) if args.roi else None
    engine = MonitorEngine(
        config=config,
        logger=log,
        manual_roi=manual_roi,
        no_focus_check=args.no_focus_check,
        debug=args.debug,
    )
    engine.start()
    started = time.monotonic()
    try:
        while True:
            time.sleep(0.2)
            st = engine.get_status()
            if st.state == "error":
                return 4
            if args.duration > 0 and (time.monotonic() - started) >= args.duration:
                break
    except KeyboardInterrupt:
        log("收到 Ctrl+C，正在停止……")
    finally:
        engine.stop()
    return 0


def main(argv: list[str] | None = None) -> int:
    configure_console()
    parser = build_parser()
    args = parser.parse_args(argv)
    if not IS_WINDOWS:
        print("此工具仅支持 Windows。")
        return 2
    enable_dpi_awareness()

    config = AppConfig.load()
    if args.sensitivity:
        config.sensitivity = args.sensitivity

    if args.test:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        print("正在播放提示音……")
        play_alert(blocking=True, volume=config.volume, custom_wav=config.custom_wav_path)
        return 0
    if args.list_windows:
        return print_window_info(config)

    if args.cli or args.duration > 0 or args.roi:
        return run_cli(args, config)

    # 默认优先启动全新 Fluent 2 / Soft UI 现代桌面应用界面；若环境不支持自动降级到原生 Tk 界面
    try:
        from roco_web_ui import launch_web_ui

        return launch_web_ui(config=config, debug=args.debug, no_focus_check=args.no_focus_check)
    except Exception as web_exc:
        Logger(echo=args.debug)(f"[提示] 现代桌面界面未能启动（{web_exc}），自动切换至备用本地界面。")
        try:
            from roco_ui import launch_ui

            return launch_ui(config=config, debug=args.debug, no_focus_check=args.no_focus_check)
        except Exception as exc:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            err_msg = f"图形界面启动失败：{exc}"
            Logger(echo=True)(f"[致命错误] {err_msg}")
            try:
                user32.MessageBoxW(
                    0,
                    f"{err_msg}\n\n请查看 logs\\roco_notify.log 了解详情。",
                    "洛克王国提醒助手 - 启动错误",
                    0x10,
                )
            except Exception:
                pass
            return 5


if __name__ == "__main__":
    raise SystemExit(main())
