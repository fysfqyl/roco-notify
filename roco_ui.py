#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""洛克王国：世界 —— 图形控制面板、鼠标穿透置顶迷你状态窗与屏幕红框校准层。"""

from __future__ import annotations

import ctypes
import os
import subprocess
import time
import tkinter as tk
from ctypes import wintypes
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageDraw, ImageFont, ImageTk

from roco_notify import (
    APP_DIR,
    DEFAULT_KEYWORDS,
    EVENT_DIR,
    IS_WINDOWS,
    LOG_FILE,
    AlertRecord,
    AppConfig,
    EngineStatus,
    Logger,
    MonitorEngine,
    prune_saved_events,
)


# ---------------------------------------------------------------------------
# Win32 窗口穿透、置顶与无焦点扩展样式辅助
# ---------------------------------------------------------------------------

GWL_EXSTYLE = -20
WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000

GA_ROOT = 2
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
HWND_TOPMOST = ctypes.c_void_p(-1)

if IS_WINDOWS:
    _u32 = ctypes.WinDLL("user32", use_last_error=True)
    _u32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    _u32.GetAncestor.restype = wintypes.HWND

    if ctypes.sizeof(ctypes.c_void_p) == 8:
        _GetWindowLongPtr = _u32.GetWindowLongPtrW
        _SetWindowLongPtr = _u32.SetWindowLongPtrW
        _LONG_PTR = ctypes.c_ssize_t
    else:
        _GetWindowLongPtr = _u32.GetWindowLongW
        _SetWindowLongPtr = _u32.SetWindowLongW
        _LONG_PTR = ctypes.c_long

    _GetWindowLongPtr.argtypes = [wintypes.HWND, ctypes.c_int]
    _GetWindowLongPtr.restype = _LONG_PTR
    _SetWindowLongPtr.argtypes = [wintypes.HWND, ctypes.c_int, _LONG_PTR]
    _SetWindowLongPtr.restype = _LONG_PTR

    _u32.SetWindowPos.argtypes = [
        wintypes.HWND,
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    _u32.SetWindowPos.restype = wintypes.BOOL


def get_toplevel_hwnd(widget: tk.Misc) -> int:
    """获取 Tkinter Toplevel 对应的真实 Win32 顶层窗口句柄（避免误拿内部子容器 HWND）。"""
    if not IS_WINDOWS:
        return 0
    raw_id = int(widget.winfo_id())
    root_hwnd = int(_u32.GetAncestor(raw_id, GA_ROOT) or 0)
    return root_hwnd if root_hwnd else raw_id


def apply_overlay_exstyle(widget: tk.Misc, click_through: bool = True) -> None:
    """为悬浮小窗/红框瞄准层应用 Win32 置顶、不占任务栏、不抢焦点及可选的 100% 鼠标穿透。"""
    if not IS_WINDOWS:
        return
    try:
        widget.update_idletasks()
        hwnd = get_toplevel_hwnd(widget)
        if not hwnd:
            return
        style = int(_GetWindowLongPtr(hwnd, GWL_EXSTYLE))
        style |= WS_EX_LAYERED | WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        if click_through:
            style |= WS_EX_TRANSPARENT
        else:
            style &= ~WS_EX_TRANSPARENT
        _SetWindowLongPtr(hwnd, GWL_EXSTYLE, style)
        _u32.SetWindowPos(
            hwnd,
            HWND_TOPMOST,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )
    except Exception:
        pass


def get_system_dpi() -> int:
    if not IS_WINDOWS:
        return 96
    try:
        _u32.GetDpiForSystem.restype = wintypes.UINT
        dpi = int(_u32.GetDpiForSystem())
        return dpi if 72 <= dpi <= 384 else 96
    except Exception:
        return 96


# ---------------------------------------------------------------------------
# 屏幕红框穿透瞄准层（用于在游戏画面上直接核对检测区位置）
# ---------------------------------------------------------------------------


class RoiAimOverlay:
    """在屏幕指定物理像素矩形上绘制鼠标穿透、不抢焦点的红色瞄准校准框。"""

    TRANSPARENT_KEY = "#010203"

    def __init__(self, master: tk.Tk):
        self.master = master
        self.win: tk.Toplevel | None = None
        self.canvas: tk.Canvas | None = None
        self._auto_hide_after: str | None = None
        self._pinned = False

    @property
    def is_pinned(self) -> bool:
        return self._pinned

    def set_pinned(self, pinned: bool, roi: tuple[int, int, int, int] | None) -> None:
        self._pinned = pinned
        if pinned and roi:
            self.show(roi, duration_ms=0)
        elif not pinned:
            self.hide()

    def show(self, roi: tuple[int, int, int, int], duration_ms: int = 3000) -> None:
        x1, y1, x2, y2 = roi
        w = max(40, x2 - x1)
        h = max(16, y2 - y1)
        pad = 6
        label_h = 26

        win_x = max(0, x1 - pad)
        win_y = max(0, y1 - pad - label_h)
        win_w = w + pad * 2
        win_h = h + pad * 2 + label_h

        if self.win is None or not self.win.winfo_exists():
            self.win = tk.Toplevel(self.master)
            self.win.withdraw()
            self.win.overrideredirect(True)
            self.win.attributes("-topmost", True)
            self.win.configure(bg=self.TRANSPARENT_KEY)
            try:
                self.win.attributes("-transparentcolor", self.TRANSPARENT_KEY)
            except tk.TclError:
                self.win.attributes("-alpha", 0.55)
            self.canvas = tk.Canvas(
                self.win,
                bg=self.TRANSPARENT_KEY,
                highlightthickness=0,
                bd=0,
            )
            self.canvas.pack(fill="both", expand=True)

        assert self.win is not None and self.canvas is not None
        self.win.geometry(f"{win_w}x{win_h}+{win_x}+{win_y}")
        self.canvas.delete("all")

        bx1 = x1 - win_x
        by1 = y1 - win_y
        bx2 = bx1 + w
        by2 = by1 + h

        # 顶部现代圆角胶囊尺寸提示标签（无 Emoji）
        tag_text = f"检测区域  {w} × {h} px"
        tag_w = max(172, len(tag_text) * 11 + 24)
        self.canvas.create_rectangle(bx1, max(0, by1 - 24), bx1 + tag_w, by1 - 2, fill="#4F46E5", outline="#4F46E5")
        self.canvas.create_text(
            bx1 + 12,
            by1 - 13,
            text=tag_text,
            anchor="w",
            fill="#FFFFFF",
            font=("Microsoft YaHei UI", 9, "bold"),
        )

        # 外发光深色描边 + 亮红主瞄准框（保证在亮色天空和暗色场景都清晰可见）
        self.canvas.create_rectangle(bx1 - 1, by1 - 1, bx2 + 1, by2 + 1, outline="#0F172A", width=5)
        self.canvas.create_rectangle(bx1, by1, bx2, by2, outline="#F43F5E", width=3)

        # 四角 L 形准星角标
        arm = min(18, max(8, h // 4))
        for (px, py, dx, dy) in (
            (bx1, by1, 1, 1),
            (bx2, by1, -1, 1),
            (bx1, by2, 1, -1),
            (bx2, by2, -1, -1),
        ):
            self.canvas.create_line(px, py, px + dx * arm, py, fill="#FACC15", width=3)
            self.canvas.create_line(px, py, px, py + dy * arm, fill="#FACC15", width=3)

        self.win.deiconify()
        self.win.lift()
        apply_overlay_exstyle(self.win, click_through=True)

        if self._auto_hide_after is not None:
            try:
                self.master.after_cancel(self._auto_hide_after)
            except Exception:
                pass
            self._auto_hide_after = None

        if duration_ms > 0 and not self._pinned:
            self._auto_hide_after = self.master.after(duration_ms, self.hide)

    def hide(self) -> None:
        if self._auto_hide_after is not None:
            try:
                self.master.after_cancel(self._auto_hide_after)
            except Exception:
                pass
            self._auto_hide_after = None
        if self.win is not None and self.win.winfo_exists():
            self.win.withdraw()

    def destroy(self) -> None:
        self.hide()
        if self.win is not None and self.win.winfo_exists():
            self.win.destroy()
        self.win = None


# ---------------------------------------------------------------------------
# 游戏角落“置顶迷你状态小窗”（默认鼠标穿透 + 触发时高亮脉冲闪烁）
# ---------------------------------------------------------------------------


class MiniStatusOverlay:
    """挂在屏幕角落的 4x 抗锯齿圆角胶囊状态窗：零 Emoji 矢量图标 + 100% 鼠标穿透防误触 + 告警脉冲闪烁。"""

    TRANSPARENT_KEY = "#010203"

    def __init__(self, master: tk.Tk, config: AppConfig, on_position_saved):
        self.master = master
        self.config = config
        self.on_position_saved = on_position_saved
        self.unlocked = False
        self._drag_offset = (0, 0)
        self._flash_toggle = False
        self._last_style_key: tuple | None = None
        self._capsule_photo: ImageTk.PhotoImage | None = None
        self._dpi_scale = get_system_dpi() / 96.0
        self._font_path = self._find_font()

        self.win = tk.Toplevel(master)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.configure(bg=self.TRANSPARENT_KEY)
        try:
            self.win.attributes("-transparentcolor", self.TRANSPARENT_KEY)
        except tk.TclError:
            pass
        self.win.attributes("-alpha", self.config.overlay_opacity)

        self.canvas = tk.Canvas(
            self.win,
            bg=self.TRANSPARENT_KEY,
            highlightthickness=0,
            bd=0,
        )
        self.canvas.pack(fill="both", expand=True)

        for w in (self.win, self.canvas):
            w.bind("<ButtonPress-1>", self._on_drag_start)
            w.bind("<B1-Motion>", self._on_drag_motion)
            w.bind("<ButtonRelease-1>", self._on_drag_end)

        self._place_initial()
        if self.config.overlay_enabled:
            self._render_capsule("waiting", "#FFFFFF", "#CBD5E1", "#64748B", "#334155", "洛克提醒 · 准备中")
            self.show()

    @staticmethod
    def _find_font() -> str | None:
        for candidate in (
            r"C:\Windows\Fonts\msyhbd.ttc",
            r"C:\Windows\Fonts\msyh.ttc",
            r"C:\Windows\Fonts\simhei.ttf",
        ):
            if Path(candidate).is_file():
                return candidate
        return None

    def _draw_vector_icon(self, draw: ImageDraw.ImageDraw, kind: str, cx: int, cy: int, r: int, color: str) -> None:
        """在 4x 超采样画布上绘制平滑矢量状态图标（严格遵循 UI/UX Pro Max 零 Emoji 规范）。"""
        sw = max(3, int(round(r * 0.24)))
        if kind == "monitoring":
            # 柔和呼吸光晕外圈 + 实心翡翠核
            draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=color, width=sw)
            inner = int(r * 0.56)
            draw.ellipse((cx - inner, cy - inner, cx + inner, cy + inner), fill=color)
        elif kind == "alert":
            # 铃铛轮廓 + 底部小圆点
            top_r = int(r * 0.62)
            draw.pieslice((cx - top_r, cy - r, cx + top_r, cy + top_r), 180, 360, fill=color)
            draw.rectangle((cx - top_r, cy - int(r * 0.22), cx + top_r, cy + int(r * 0.42)), fill=color)
            draw.rounded_rectangle((cx - r, cy + int(r * 0.34), cx + r, cy + int(r * 0.60)), radius=sw, fill=color)
            dot_r = max(4, int(r * 0.26))
            draw.ellipse((cx - dot_r, cy + int(r * 0.66), cx + dot_r, cy + int(r * 0.66) + dot_r * 2), fill=color)
        elif kind == "paused":
            # 双竖杠暂停图标
            bw = max(5, int(r * 0.34))
            bh = int(r * 0.85)
            gap = max(4, int(r * 0.24))
            draw.rounded_rectangle((cx - gap - bw, cy - bh, cx - gap, cy + bh), radius=bw // 2, fill=color)
            draw.rounded_rectangle((cx + gap, cy - bh, cx + gap + bw, cy + bh), radius=bw // 2, fill=color)
        elif kind == "move":
            # 四向拖拽十字箭头
            arm = int(r * 0.9)
            draw.line((cx - arm, cy, cx + arm, cy), fill=color, width=sw)
            draw.line((cx, cy - arm, cx, cy + arm), fill=color, width=sw)
            head = max(4, int(r * 0.32))
            draw.polygon([(cx, cy - arm - 2), (cx - head, cy - arm + head), (cx + head, cy - arm + head)], fill=color)
            draw.polygon([(cx, cy + arm + 2), (cx - head, cy + arm - head), (cx + head, cy + arm - head)], fill=color)
            draw.polygon([(cx - arm - 2, cy), (cx - arm + head, cy - head), (cx - arm + head, cy + head)], fill=color)
            draw.polygon([(cx + arm + 2, cy), (cx + arm - head, cy - head), (cx + arm - head, cy + head)], fill=color)
        else:
            # 待命空心环 + 中心点
            draw.ellipse((cx - r, cy - r, cx + r, cy + r), outline=color, width=sw)
            dot = max(4, int(r * 0.30))
            draw.ellipse((cx - dot, cy - dot, cx + dot, cy + dot), fill=color)

    def _render_capsule(
        self,
        icon_kind: str,
        bg_hex: str,
        border_hex: str,
        icon_hex: str,
        fg_hex: str,
        text: str,
    ) -> None:
        ss = 4  # 4 倍超采样，边缘彻底无锯齿
        font_px = max(12, int(round(13 * self._dpi_scale)))
        try:
            font = ImageFont.truetype(self._font_path, font_px * ss) if self._font_path else ImageFont.load_default()
        except Exception:
            font = ImageFont.load_default()

        probe = Image.new("RGB", (10, 10), (0, 0, 0))
        pdraw = ImageDraw.Draw(probe)
        tb = pdraw.textbbox((0, 0), text, font=font)
        text_w = max(40 * ss, tb[2] - tb[0])
        text_h = max(14 * ss, tb[3] - tb[1])

        pad_x = int(round(14 * self._dpi_scale)) * ss
        pad_y = int(round(9 * self._dpi_scale)) * ss
        icon_r = int(round(6.5 * self._dpi_scale)) * ss
        icon_gap = int(round(9 * self._dpi_scale)) * ss

        w_ss = pad_x + icon_r * 2 + icon_gap + text_w + pad_x
        h_ss = max(text_h + pad_y * 2, int(round(34 * self._dpi_scale)) * ss)
        margin = 2 * ss
        total_w = w_ss + margin * 2
        total_h = h_ss + margin * 2

        # 底色使用透明色键，圆角胶囊内部用实色绘制
        key_rgb = (1, 2, 3)
        img = Image.new("RGB", (total_w, total_h), key_rgb)
        draw = ImageDraw.Draw(img)

        radius = h_ss // 2
        border_w = max(2, int(round(1.6 * self._dpi_scale))) * ss
        draw.rounded_rectangle(
            (margin, margin, margin + w_ss - 1, margin + h_ss - 1),
            radius=radius,
            fill=bg_hex,
            outline=border_hex,
            width=border_w,
        )

        icon_cx = margin + pad_x + icon_r
        icon_cy = total_h // 2
        self._draw_vector_icon(draw, icon_kind, icon_cx, icon_cy, icon_r, icon_hex)

        tx = icon_cx + icon_r + icon_gap
        ty = (total_h - (tb[3] - tb[1])) // 2 - tb[1]
        draw.text((tx, ty), text, fill=fg_hex, font=font)

        final_w = max(40, total_w // ss)
        final_h = max(20, total_h // ss)
        # 生成高精度透明蒙版避免圆角边缘杂边
        mask_ss = Image.new("L", (total_w, total_h), 0)
        mdraw = ImageDraw.Draw(mask_ss)
        mdraw.rounded_rectangle((margin, margin, margin + w_ss - 1, margin + h_ss - 1), radius=radius, fill=255)
        small_img = img.resize((final_w, final_h), Image.Resampling.LANCZOS)
        small_mask = mask_ss.resize((final_w, final_h), Image.Resampling.LANCZOS)

        out = Image.new("RGB", (final_w, final_h), key_rgb)
        hard_mask = small_mask.point(lambda p: 255 if p >= 110 else 0)
        out.paste(small_img, (0, 0), hard_mask)

        self._capsule_photo = ImageTk.PhotoImage(out)
        self.canvas.configure(width=final_w, height=final_h)
        self.canvas.delete("all")
        self.canvas.create_image(0, 0, image=self._capsule_photo, anchor="nw")
        cur_x = self.win.winfo_x()
        cur_y = self.win.winfo_y()
        self.win.geometry(f"{final_w}x{final_h}+{cur_x}+{cur_y}")

    def _place_initial(self) -> None:
        sw = self.master.winfo_screenwidth()
        sh = self.master.winfo_screenheight()
        x = self.config.overlay_x if self.config.overlay_x is not None else max(20, sw - 310)
        y = self.config.overlay_y if self.config.overlay_y is not None else 36
        x = max(0, min(sw - 120, int(x)))
        y = max(0, min(sh - 40, int(y)))
        self.win.geometry(f"+{x}+{y}")

    def show(self) -> None:
        self.win.attributes("-alpha", self.config.overlay_opacity)
        self.win.deiconify()
        self.win.lift()
        apply_overlay_exstyle(self.win, click_through=not self.unlocked)

    def hide(self) -> None:
        self.win.withdraw()

    def set_enabled(self, enabled: bool) -> None:
        self.config.overlay_enabled = enabled
        if enabled:
            self._last_style_key = None
            self.show()
        else:
            self.hide()

    def set_unlocked(self, unlocked: bool) -> None:
        self.unlocked = unlocked
        self.canvas.configure(cursor="fleur" if unlocked else "")
        if self.config.overlay_enabled:
            self.show()
        self._last_style_key = None

    def set_opacity(self, opacity: float) -> None:
        self.config.overlay_opacity = max(0.50, min(0.98, opacity))
        try:
            self.win.attributes("-alpha", self.config.overlay_opacity)
            if self.config.overlay_enabled:
                apply_overlay_exstyle(self.win, click_through=not self.unlocked)
        except Exception:
            pass

    def _on_drag_start(self, event: tk.Event) -> None:
        if not self.unlocked:
            return
        self._drag_offset = (event.x_root - self.win.winfo_x(), event.y_root - self.win.winfo_y())

    def _on_drag_motion(self, event: tk.Event) -> None:
        if not self.unlocked:
            return
        nx = event.x_root - self._drag_offset[0]
        ny = event.y_root - self._drag_offset[1]
        self.win.geometry(f"+{nx}+{ny}")

    def _on_drag_end(self, _event: tk.Event) -> None:
        if not self.unlocked:
            return
        self.config.overlay_x = int(self.win.winfo_x())
        self.config.overlay_y = int(self.win.winfo_y())
        if self.on_position_saved:
            self.on_position_saved()

    def refresh(self, status: EngineStatus) -> None:
        if not self.config.overlay_enabled:
            return

        if self.unlocked:
            icon_kind = "move"
            bg_c, border_c, icon_c, fg_c = "#EEF2FF", "#4F46E5", "#4F46E5", "#1E1B4B"
            label_txt = "按住鼠标拖动小窗位置（完成后回主面板锁定）"
        elif status.state == "alerting":
            self._flash_toggle = not self._flash_toggle
            icon_kind = "alert"
            if self._flash_toggle:
                bg_c, border_c, icon_c, fg_c = "#DC2626", "#FEF08A", "#FEF08A", "#FFFFFF"
            else:
                bg_c, border_c, icon_c, fg_c = "#EA580C", "#FFFFFF", "#FFFFFF", "#FFFFFF"
            kws = " / ".join(status.last_alert_keywords) if status.last_alert_keywords else "关键词"
            snippet = status.last_alert_text[:18] + ("…" if len(status.last_alert_text) > 18 else "")
            label_txt = f"警告({kws})：{snippet}" if snippet else f"触发警告：{kws}！"
        elif status.state == "monitoring":
            icon_kind = "monitoring"
            bg_c, border_c, icon_c, fg_c = "#FFFFFF", "#10B981", "#059669", "#0F172A"
            cw, ch = status.client_size
            res_tag = f" {cw}×{ch}" if cw > 0 else ""
            label_txt = f"洛克提醒 · 监测中{res_tag} · 已响 {status.alert_count} 次"
        elif status.state == "paused_bg":
            icon_kind = "paused"
            bg_c, border_c, icon_c, fg_c = "#F8FAFC", "#CBD5E1", "#64748B", "#475569"
            label_txt = "洛克提醒 · 后台暂停"
        elif status.state == "paused_manual":
            icon_kind = "paused"
            bg_c, border_c, icon_c, fg_c = "#FFFBEB", "#F59E0B", "#D97706", "#92400E"
            label_txt = "洛克提醒 · 已手动暂停"
        elif status.state == "waiting_game":
            icon_kind = "waiting"
            bg_c, border_c, icon_c, fg_c = "#F8FAFC", "#CBD5E1", "#6366F1", "#334155"
            label_txt = "洛克提醒 · 等待游戏启动"
        else:
            icon_kind = "waiting"
            bg_c, border_c, icon_c, fg_c = "#EEF2FF", "#A5B4FC", "#4F46E5", "#312E81"
            label_txt = f"洛克提醒 · {status.state_label}"

        style_key = (icon_kind, bg_c, border_c, icon_c, fg_c, label_txt, self.unlocked)
        if style_key != self._last_style_key:
            self._last_style_key = style_key
            self._render_capsule(icon_kind, bg_c, border_c, icon_c, fg_c, label_txt)
            apply_overlay_exstyle(self.win, click_through=not self.unlocked)

    def destroy(self) -> None:
        if self.win.winfo_exists():
            self.win.destroy()


class NativeOverlayHost:
    """无主窗的原生 Win32 叠加层宿主（供现代 Web 桌面应用跨线程驱动穿透迷你小窗、屏幕红框与原生文件选择框）。"""

    def __init__(self, engine: MonitorEngine, config: AppConfig, on_shutdown_request=None):
        import queue as _queue

        self.engine = engine
        self.config = config
        self.on_shutdown_request = on_shutdown_request
        self._cmd_queue: _queue.Queue = _queue.Queue()
        self._closed = False

        self.root = tk.Tk()
        self.root.withdraw()
        self.aim_overlay = RoiAimOverlay(self.root)
        self.mini_overlay = MiniStatusOverlay(
            self.root,
            self.config,
            on_position_saved=lambda: self.config.save(),
        )

    def dispatch(self, action: str, payload: dict | None = None, wait: bool = False):
        """从 HTTP 线程安全派发指令到主线程 Tk 事件循环。"""
        import threading as _threading

        done_ev = _threading.Event() if wait else None
        box: dict = {"result": None}
        self._cmd_queue.put((action, payload or {}, done_ev, box))
        if done_ev is not None:
            done_ev.wait(timeout=120.0)
            return box["result"]
        return None

    def request_quit(self) -> None:
        self.dispatch("quit")

    def _process_commands(self) -> None:
        import queue as _queue

        while True:
            try:
                action, payload, done_ev, box = self._cmd_queue.get_nowait()
            except _queue.Empty:
                break
            try:
                if action == "flash_aim":
                    roi = payload.get("roi")
                    duration = int(payload.get("duration_ms", 3000))
                    if roi:
                        self.aim_overlay.show(tuple(roi), duration_ms=duration)
                elif action == "set_pin_aim":
                    pinned = bool(payload.get("pinned", False))
                    roi = payload.get("roi")
                    self.aim_overlay.set_pinned(pinned, tuple(roi) if roi else None)
                elif action == "hide_aim":
                    self.aim_overlay.set_pinned(False, None)
                elif action == "set_overlay_enabled":
                    self.mini_overlay.set_enabled(bool(payload.get("enabled", True)))
                elif action == "set_overlay_unlocked":
                    self.mini_overlay.set_unlocked(bool(payload.get("unlocked", False)))
                elif action == "set_overlay_opacity":
                    self.mini_overlay.set_opacity(float(payload.get("opacity", 0.88)))
                elif action == "choose_wav":
                    self.root.attributes("-topmost", True)
                    chosen = filedialog.askopenfilename(
                        title="选择自定义提示音 WAV 文件",
                        initialdir=str(APP_DIR),
                        filetypes=[("WAV 音频文件", "*.wav"), ("所有文件", "*.*")],
                    )
                    self.root.attributes("-topmost", False)
                    box["result"] = chosen or ""
                elif action == "quit":
                    self._shutdown()
                    return
            except Exception:
                pass
            finally:
                if done_ev is not None:
                    done_ev.set()

    def _tick(self) -> None:
        if self._closed:
            return
        self._process_commands()
        if self._closed:
            return
        st = self.engine.get_status()
        self.mini_overlay.refresh(st)
        if self.aim_overlay.is_pinned:
            roi = st.roi
            if roi == (0, 0, 0, 0):
                roi_calc, _ = self.engine.compute_current_target_roi()
                if roi_calc:
                    roi = roi_calc
            if roi != (0, 0, 0, 0):
                self.aim_overlay.show(roi, duration_ms=0)
        self.root.after(95, self._tick)

    def _shutdown(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.aim_overlay.destroy()
        except Exception:
            pass
        try:
            self.mini_overlay.destroy()
        except Exception:
            pass
        try:
            self.root.quit()
            self.root.destroy()
        except Exception:
            pass

    def run_forever(self) -> None:
        self.root.after(60, self._tick)
        self.root.mainloop()


# ---------------------------------------------------------------------------
# 桌面主控制面板（备用 Tkinter 降级界面）
# ---------------------------------------------------------------------------


class RocoMainApp:
    """洛克王国提醒助手备用 Tkinter 图形界面（当系统无 Edge/Chrome 时自动降级使用）。"""

    BG_PAGE = "#F1F5F9"
    BG_CARD = "#FFFFFF"
    BORDER_CARD = "#CBD5E1"
    TEXT_PRIMARY = "#0F172A"
    TEXT_SECONDARY = "#475569"
    ACCENT = "#2563EB"

    def __init__(self, root: tk.Tk, config: AppConfig, debug: bool = False, no_focus_check: bool = False):
        self.root = root
        self.config = config
        self.debug = debug
        self.no_focus_check = no_focus_check

        self._log_queue: list[str] = []
        self._log_lock = False
        self._preview_photo: ImageTk.PhotoImage | None = None
        self._history_photo: ImageTk.PhotoImage | None = None
        self._known_history_count = 0
        self._selected_record_preview: tuple[bytes, int, int, str] | None = None
        self._hero_flash = False

        self._configure_root()
        self._setup_styles()

        self.logger = Logger(echo=debug, callback=self._enqueue_log)
        self.engine = MonitorEngine(
            config=self.config,
            logger=self.logger,
            no_focus_check=no_focus_check,
            debug=debug,
        )

        self.aim_overlay = RoiAimOverlay(self.root)
        self.mini_overlay = MiniStatusOverlay(
            self.root,
            self.config,
            on_position_saved=lambda: self.config.save(),
        )

        self._build_layout()
        self._refresh_keyword_chips()
        self._update_wav_label()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.engine.start()
        self._schedule_tick()

    def _configure_root(self) -> None:
        dpi = get_system_dpi()
        scale_factor = dpi / 72.0
        try:
            self.root.tk.call("tk", "scaling", scale_factor)
        except Exception:
            pass

        self.root.title("洛克王国：世界 · 顶部警告提醒助手")
        self.root.configure(bg=self.BG_PAGE)

        dpi_ratio = dpi / 96.0
        win_w = int(round(920 * dpi_ratio))
        win_h = int(round(810 * dpi_ratio))
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        win_w = min(win_w, sw - 60)
        win_h = min(win_h, sh - 80)
        pos_x = max(20, (sw - win_w) // 2)
        pos_y = max(20, (sh - win_h) // 2 - 15)
        self.root.geometry(f"{win_w}x{win_h}+{pos_x}+{pos_y}")
        self.root.minsize(int(round(780 * dpi_ratio)), int(round(620 * dpi_ratio)))

    def _setup_styles(self) -> None:
        style = ttk.Style(self.root)
        if "clam" in style.theme_names():
            style.theme_use("clam")

        base_font = ("Microsoft YaHei UI", 9)
        bold_font = ("Microsoft YaHei UI", 9, "bold")

        style.configure(".", font=base_font, background=self.BG_CARD, foreground=self.TEXT_PRIMARY)
        style.configure("TFrame", background=self.BG_CARD)
        style.configure("Page.TFrame", background=self.BG_PAGE)
        style.configure("TLabel", background=self.BG_CARD, foreground=self.TEXT_PRIMARY, font=base_font)
        style.configure("Muted.TLabel", background=self.BG_CARD, foreground=self.TEXT_SECONDARY, font=("Microsoft YaHei UI", 8))
        style.configure("Section.TLabel", background=self.BG_CARD, foreground="#1E293B", font=("Microsoft YaHei UI", 10, "bold"))

        style.configure(
            "Primary.TButton",
            font=bold_font,
            background="#2563EB",
            foreground="#FFFFFF",
            borderwidth=0,
            focusthickness=0,
            padding=(12, 6),
        )
        style.map("Primary.TButton", background=[("active", "#1D4ED8"), ("pressed", "#1E40AF")])

        style.configure(
            "Secondary.TButton",
            font=base_font,
            background="#E2E8F0",
            foreground="#0F172A",
            borderwidth=0,
            focusthickness=0,
            padding=(10, 5),
        )
        style.map("Secondary.TButton", background=[("active", "#CBD5E1"), ("pressed", "#94A3B8")])

        style.configure(
            "Danger.TButton",
            font=bold_font,
            background="#EA580C",
            foreground="#FFFFFF",
            borderwidth=0,
            focusthickness=0,
            padding=(10, 5),
        )
        style.map("Danger.TButton", background=[("active", "#C2410C"), ("pressed", "#9A3412")])

        style.configure("TCheckbutton", background=self.BG_CARD, foreground=self.TEXT_PRIMARY, font=base_font)
        style.map("TCheckbutton", background=[("active", self.BG_CARD)])
        style.configure("TRadiobutton", background=self.BG_CARD, foreground=self.TEXT_PRIMARY, font=base_font)
        style.map("TRadiobutton", background=[("active", self.BG_CARD)])

        style.configure("TNotebook", background=self.BG_CARD, borderwidth=0)
        style.configure("TNotebook.Tab", font=bold_font, padding=(14, 6), background="#E2E8F0", foreground="#334155")
        style.map("TNotebook.Tab", background=[("selected", "#FFFFFF")], foreground=[("selected", "#2563EB")])

        style.configure(
            "Treeview",
            font=base_font,
            rowheight=26,
            background="#FFFFFF",
            fieldbackground="#FFFFFF",
            foreground=self.TEXT_PRIMARY,
            borderwidth=1,
        )
        style.configure("Treeview.Heading", font=bold_font, background="#F1F5F9", foreground="#334155", padding=(6, 4))
        style.map("Treeview", background=[("selected", "#DBEAFE")], foreground=[("selected", "#1E3A8A")])

    def _make_card(self, parent: tk.Misc, pady: tuple[int, int] = (0, 10)) -> tk.Frame:
        outer = tk.Frame(parent, bg=self.BORDER_CARD, padx=1, pady=1)
        outer.pack(fill="x", pady=pady)
        inner = tk.Frame(outer, bg=self.BG_CARD, padx=14, pady=10)
        inner.pack(fill="both", expand=True)
        return inner

    def _build_layout(self) -> None:
        self.hero_frame = tk.Frame(self.root, bg="#334155", padx=18, pady=12)
        self.hero_frame.pack(fill="x")

        hero_left = tk.Frame(self.hero_frame, bg="#334155")
        hero_left.pack(side="left", fill="x", expand=True)

        self.hero_title_lbl = tk.Label(
            hero_left,
            text="正在加载本地离线识别组件…",
            fg="#FFFFFF",
            bg="#334155",
            font=("Microsoft YaHei UI", 13, "bold"),
            anchor="w",
        )
        self.hero_title_lbl.pack(fill="x")

        self.hero_sub_lbl = tk.Label(
            hero_left,
            text="自动识别任意游戏窗口大小 · 切走自动暂停 · 切回自动巡检防漏报",
            fg="#E2E8F0",
            bg="#334155",
            font=("Microsoft YaHei UI", 9),
            anchor="w",
        )
        self.hero_sub_lbl.pack(fill="x", pady=(3, 0))

        hero_right = tk.Frame(self.hero_frame, bg="#334155")
        hero_right.pack(side="right")
        self._hero_containers = (self.hero_frame, hero_left, hero_right, self.hero_title_lbl, self.hero_sub_lbl)

        self.test_btn = tk.Button(
            hero_right,
            text="试听提示音",
            command=self._on_test_sound,
            bg="#FFFFFF",
            fg="#0F172A",
            activebackground="#E2E8F0",
            font=("Microsoft YaHei UI", 9, "bold"),
            relief="flat",
            padx=12,
            pady=6,
            cursor="hand2",
        )
        self.test_btn.pack(side="left", padx=(0, 8))

        self.pause_btn = tk.Button(
            hero_right,
            text="暂停监测",
            command=self._on_toggle_pause,
            bg="#F8FAFC",
            fg="#0F172A",
            activebackground="#E2E8F0",
            font=("Microsoft YaHei UI", 9, "bold"),
            relief="flat",
            padx=12,
            pady=6,
            cursor="hand2",
        )
        self.pause_btn.pack(side="left")

        body = ttk.Frame(self.root, style="Page.TFrame", padding=(14, 10, 14, 12))
        body.pack(fill="both", expand=True)

        preview_card = self._make_card(body, pady=(0, 10))

        p_head = ttk.Frame(preview_card)
        p_head.pack(fill="x", pady=(0, 6))
        ttk.Label(p_head, text="顶部通知检测区域实时画面（支持任意游戏窗口大小自适应跟随）", style="Section.TLabel").pack(side="left")

        self.tune_visible = False
        self.toggle_tune_btn = ttk.Button(
            p_head,
            text="展开区域微调",
            style="Secondary.TButton",
            command=self._on_toggle_roi_tuner,
        )
        self.toggle_tune_btn.pack(side="right", padx=(6, 0))

        self.pin_aim_var = tk.BooleanVar(value=False)
        self.pin_aim_chk = ttk.Checkbutton(
            p_head,
            text="持续显示屏幕红框",
            variable=self.pin_aim_var,
            command=self._on_toggle_pin_aim,
        )
        self.pin_aim_chk.pack(side="right", padx=(8, 4))

        ttk.Button(
            p_head,
            text="闪现屏幕红框 (3秒)",
            style="Primary.TButton",
            command=self._on_flash_aim_box,
        ).pack(side="right")

        self.preview_canvas = tk.Canvas(
            preview_card,
            height=68,
            bg="#0F172A",
            highlightthickness=1,
            highlightbackground="#94A3B8",
        )
        self.preview_canvas.pack(fill="x")

        self.metrics_lbl = ttk.Label(
            preview_card,
            text="状态机: 等待中  |  基线差: 0.00  |  变化面积: 0.0%  |  最近识别文字: （暂无）",
            style="Muted.TLabel",
        )
        self.metrics_lbl.pack(fill="x", pady=(5, 0))

        self.tuner_frame = tk.Frame(preview_card, bg="#F8FAFC", padx=10, pady=8, highlightbackground="#E2E8F0", highlightthickness=1)
        self._build_roi_tuner(self.tuner_frame)

        mid_row = tk.Frame(body, bg=self.BG_PAGE)
        mid_row.pack(fill="x", pady=(0, 10))
        mid_row.columnconfigure(0, weight=1, uniform="col")
        mid_row.columnconfigure(1, weight=1, uniform="col")

        left_outer = tk.Frame(mid_row, bg=self.BORDER_CARD, padx=1, pady=1)
        left_outer.grid(row=0, column=0, sticky="nsew", padx=(0, 5))
        left_card = tk.Frame(left_outer, bg=self.BG_CARD, padx=14, pady=10)
        left_card.pack(fill="both", expand=True)

        right_outer = tk.Frame(mid_row, bg=self.BORDER_CARD, padx=1, pady=1)
        right_outer.grid(row=0, column=1, sticky="nsew", padx=(5, 0))
        right_card = tk.Frame(right_outer, bg=self.BG_CARD, padx=14, pady=10)
        right_card.pack(fill="both", expand=True)

        self._build_left_settings(left_card)
        self._build_right_settings(right_card)

        bottom_outer = tk.Frame(body, bg=self.BORDER_CARD, padx=1, pady=1)
        bottom_outer.pack(fill="both", expand=True)
        bottom_card = tk.Frame(bottom_outer, bg=self.BG_CARD, padx=10, pady=8)
        bottom_card.pack(fill="both", expand=True)

        self._build_bottom_tabs(bottom_card)

    def _build_roi_tuner(self, parent: tk.Frame) -> None:
        top_bar = tk.Frame(parent, bg="#F8FAFC")
        top_bar.pack(fill="x", pady=(0, 4))
        tk.Label(
            top_bar,
            text="说明：拖动滑块时屏幕将自动显示穿透红框预览（基于任意窗口分辨率自动按比例生效）",
            bg="#F8FAFC",
            fg="#475569",
            font=("Microsoft YaHei UI", 8),
        ).pack(side="left")
        ttk.Button(top_bar, text="恢复默认自动区域", style="Secondary.TButton", command=self._on_reset_roi_adjust).pack(side="right")

        grid = tk.Frame(parent, bg="#F8FAFC")
        grid.pack(fill="x")
        for col in (1, 3):
            grid.columnconfigure(col, weight=1)

        self.var_off_x = tk.DoubleVar(value=self.config.roi_offset_x_pct)
        self.var_off_y = tk.DoubleVar(value=self.config.roi_offset_y_pct)
        self.var_scale_w = tk.DoubleVar(value=self.config.roi_width_scale)
        self.var_scale_h = tk.DoubleVar(value=self.config.roi_height_scale)

        self._add_slider_cell(grid, 0, 0, "水平偏移 (%)", self.var_off_x, -35.0, 35.0, self._on_roi_slider_changed)
        self._add_slider_cell(grid, 0, 2, "上下偏移 (%)", self.var_off_y, -15.0, 55.0, self._on_roi_slider_changed)
        self._add_slider_cell(grid, 1, 0, "宽度倍率 (×)", self.var_scale_w, 0.25, 1.35, self._on_roi_slider_changed)
        self._add_slider_cell(grid, 1, 2, "高度倍率 (×)", self.var_scale_h, 0.40, 3.00, self._on_roi_slider_changed)

    def _add_slider_cell(
        self,
        grid: tk.Frame,
        row: int,
        col: int,
        label_text: str,
        var: tk.DoubleVar,
        min_v: float,
        max_v: float,
        cmd,
    ) -> None:
        lbl = tk.Label(grid, text=f"{label_text}: {var.get():.2f}", bg="#F8FAFC", fg="#334155", font=("Microsoft YaHei UI", 8), width=16, anchor="w")
        lbl.grid(row=row, column=col, sticky="w", padx=(4, 4), pady=2)

        def on_slide(val_str: str) -> None:
            v = float(val_str)
            lbl.configure(text=f"{label_text}: {v:.2f}")
            cmd()

        sc = ttk.Scale(grid, from_=min_v, to=max_v, variable=var, orient="horizontal", command=on_slide)
        sc.grid(row=row, column=col + 1, sticky="ew", padx=(0, 10), pady=2)
        setattr(self, f"_lbl_slider_{row}_{col}", (lbl, label_text, var))

    def _build_left_settings(self, card: tk.Frame) -> None:
        ttk.Label(card, text="提醒关键词与识别灵敏度", style="Section.TLabel").pack(anchor="w")
        ttk.Label(card, text="顶部出现新横幅且包含以下任意一个词即触发提醒：", style="Muted.TLabel").pack(anchor="w", pady=(2, 6))

        self.chips_frame = tk.Frame(card, bg="#F8FAFC", padx=6, pady=6, highlightbackground="#E2E8F0", highlightthickness=1)
        self.chips_frame.pack(fill="x", pady=(0, 6))

        add_row = ttk.Frame(card)
        add_row.pack(fill="x", pady=(0, 10))
        self.kw_entry = ttk.Entry(add_row, font=("Microsoft YaHei UI", 9))
        self.kw_entry.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.kw_entry.bind("<Return>", lambda _e: self._on_add_keyword())
        ttk.Button(add_row, text="+ 添加关键词", style="Primary.TButton", command=self._on_add_keyword).pack(side="left", padx=(0, 4))
        ttk.Button(add_row, text="重置默认", style="Secondary.TButton", command=self._on_reset_keywords).pack(side="left")

        sens_row = ttk.Frame(card)
        sens_row.pack(fill="x", pady=(2, 6))
        ttk.Label(sens_row, text="画面灵敏度：").pack(side="left")
        self.sens_var = tk.StringVar(value=self.config.sensitivity)
        for val, text in (("low", "保守(防误触)"), ("normal", "标准(推荐)"), ("high", "灵敏(浅色快闪)")):
            ttk.Radiobutton(
                sens_row,
                text=text,
                value=val,
                variable=self.sens_var,
                command=self._on_sensitivity_changed,
            ).pack(side="left", padx=(6, 2))

        cool_row = ttk.Frame(card)
        cool_row.pack(fill="x", pady=(2, 0))
        ttk.Label(cool_row, text="连续响铃冷却：").pack(side="left")
        self.cooldown_map = {
            "每次新横幅都响 (0秒)": 0.0,
            "3 秒内不重复响铃": 3.0,
            "5 秒内不重复响铃": 5.0,
            "10 秒内不重复响铃": 10.0,
        }
        cur_cool_label = next(
            (k for k, v in self.cooldown_map.items() if abs(v - self.config.cooldown_seconds) < 0.5),
            "每次新横幅都响 (0秒)",
        )
        self.cool_combo = ttk.Combobox(
            cool_row,
            values=list(self.cooldown_map.keys()),
            state="readonly",
            width=22,
        )
        self.cool_combo.set(cur_cool_label)
        self.cool_combo.pack(side="left", padx=(6, 0))
        self.cool_combo.bind("<<ComboboxSelected>>", self._on_cooldown_changed)

    def _build_right_settings(self, card: tk.Frame) -> None:
        ttk.Label(card, text="声音、置顶迷你小窗与截图管理", style="Section.TLabel").pack(anchor="w")

        vol_row = ttk.Frame(card)
        vol_row.pack(fill="x", pady=(6, 4))
        self.vol_var = tk.IntVar(value=self.config.volume)
        self.vol_lbl = ttk.Label(vol_row, text=f"提示音量：{self.config.volume}%", width=15)
        self.vol_lbl.pack(side="left")
        vol_scale = ttk.Scale(
            vol_row,
            from_=0,
            to=100,
            orient="horizontal",
            variable=self.vol_var,
            command=self._on_volume_slide,
        )
        vol_scale.pack(side="left", fill="x", expand=True, padx=(4, 0))
        vol_scale.bind("<ButtonRelease-1>", lambda _e: self.config.save())

        wav_row = ttk.Frame(card)
        wav_row.pack(fill="x", pady=(2, 8))
        self.wav_name_lbl = ttk.Label(wav_row, text="铃声：内置清亮三连音", style="Muted.TLabel")
        self.wav_name_lbl.pack(side="left", fill="x", expand=True)
        ttk.Button(wav_row, text="更换 WAV…", style="Secondary.TButton", command=self._on_choose_wav).pack(side="left", padx=(4, 4))
        ttk.Button(wav_row, text="用回内置", style="Secondary.TButton", command=self._on_reset_wav).pack(side="left")

        ov_row = ttk.Frame(card)
        ov_row.pack(fill="x", pady=(2, 8))
        self.ov_enabled_var = tk.BooleanVar(value=self.config.overlay_enabled)
        ttk.Checkbutton(
            ov_row,
            text="显示游戏角落置顶迷你状态窗（鼠标穿透）",
            variable=self.ov_enabled_var,
            command=self._on_toggle_overlay_enabled,
        ).pack(side="left")

        self.unlock_ov_btn = ttk.Button(
            ov_row,
            text="解锁挪位置",
            style="Secondary.TButton",
            command=self._on_toggle_overlay_unlock,
        )
        self.unlock_ov_btn.pack(side="right")

        save_row = ttk.Frame(card)
        save_row.pack(fill="x", pady=(2, 0))
        ttk.Label(save_row, text="截图保存：").pack(side="left")
        self.save_mode_map = {
            "仅存提醒截图 (留最近50条)": "alert_only",
            "存全部识别截图 (排查用)": "all_ocr",
            "不存硬盘文件 (仅内存预览)": "none",
        }
        cur_save_label = next(
            (k for k, v in self.save_mode_map.items() if v == self.config.save_mode),
            "仅存提醒截图 (留最近50条)",
        )
        self.save_combo = ttk.Combobox(save_row, values=list(self.save_mode_map.keys()), state="readonly", width=22)
        self.save_combo.set(cur_save_label)
        self.save_combo.pack(side="left", padx=(2, 4))
        self.save_combo.bind("<<ComboboxSelected>>", self._on_save_mode_changed)

        ttk.Button(save_row, text="打开目录", style="Secondary.TButton", command=self._on_open_events_dir).pack(side="left", padx=(0, 3))
        ttk.Button(save_row, text="清空", style="Secondary.TButton", command=self._on_clear_events_dir).pack(side="left")

    def _build_bottom_tabs(self, card: tk.Frame) -> None:
        self.notebook = ttk.Notebook(card)
        self.notebook.pack(fill="both", expand=True)

        hist_tab = ttk.Frame(self.notebook, padding=(6, 6))
        self.notebook.add(hist_tab, text="触发提醒记录 (0)")

        self.hist_preview_canvas = tk.Canvas(
            hist_tab,
            height=50,
            bg="#0F172A",
            highlightthickness=1,
            highlightbackground="#CBD5E1",
        )
        self.hist_preview_canvas.pack(side="bottom", fill="x", pady=(6, 0))
        self.hist_preview_canvas.create_text(
            12,
            25,
            text="单击上方任意一条提醒记录，可在此回看当时的横幅抓拍画面",
            anchor="w",
            fill="#94A3B8",
            font=("Microsoft YaHei UI", 8),
        )

        tree_wrap = ttk.Frame(hist_tab)
        tree_wrap.pack(side="top", fill="both", expand=True)

        cols = ("time", "keywords", "attempt", "text")
        self.hist_tree = ttk.Treeview(tree_wrap, columns=cols, show="headings", selectmode="browse", height=4)
        self.hist_tree.heading("time", text="触发时间")
        self.hist_tree.heading("keywords", text="命中关键词")
        self.hist_tree.heading("attempt", text="识别轮次")
        self.hist_tree.heading("text", text="完整识别文字（单击可在下方查看抓拍画面，双击打开原图）")

        self.hist_tree.column("time", width=85, stretch=False, anchor="center")
        self.hist_tree.column("keywords", width=110, stretch=False, anchor="center")
        self.hist_tree.column("attempt", width=80, stretch=False, anchor="center")
        self.hist_tree.column("text", width=520, stretch=True, anchor="w")

        tree_scroll = ttk.Scrollbar(tree_wrap, orient="vertical", command=self.hist_tree.yview)
        self.hist_tree.configure(yscrollcommand=tree_scroll.set)
        self.hist_tree.pack(side="left", fill="both", expand=True)
        tree_scroll.pack(side="right", fill="y")

        self.hist_tree.bind("<<TreeviewSelect>>", self._on_history_select)
        self.hist_tree.bind("<Double-1>", self._on_history_double_click)

        log_tab = ttk.Frame(self.notebook, padding=(6, 6))
        self.notebook.add(log_tab, text="实时运行日志")

        log_bar = ttk.Frame(log_tab)
        log_bar.pack(fill="x", pady=(0, 4))
        ttk.Label(log_bar, text=f"日志文件：{LOG_FILE}", style="Muted.TLabel").pack(side="left")
        ttk.Button(log_bar, text="清空面板显示", style="Secondary.TButton", command=self._on_clear_log_view).pack(side="right")

        log_wrap = ttk.Frame(log_tab)
        log_wrap.pack(fill="both", expand=True)

        self.log_text = tk.Text(
            log_wrap,
            height=8,
            bg="#0F172A",
            fg="#E2E8F0",
            insertbackground="#FFFFFF",
            font=("Consolas", 9),
            relief="flat",
            padx=10,
            pady=8,
            state="disabled",
            wrap="word",
        )
        log_scroll = ttk.Scrollbar(log_wrap, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        log_scroll.pack(side="right", fill="y")

        self.log_text.tag_configure("alert", foreground="#FDBA74", font=("Consolas", 9, "bold"))
        self.log_text.tag_configure("ok", foreground="#6EE7B7")
        self.log_text.tag_configure("muted", foreground="#94A3B8")
        self.log_text.tag_configure("err", foreground="#FCA5A5", font=("Consolas", 9, "bold"))

    def _enqueue_log(self, line: str) -> None:
        self._log_queue.append(line)

    def _flush_logs_to_ui(self) -> None:
        if not self._log_queue:
            return
        batch = self._log_queue[:]
        self._log_queue.clear()

        self.log_text.configure(state="normal")
        for line in batch:
            tag = ""
            if "[提醒" in line:
                tag = "alert"
            elif "[监测中]" in line or "已自动适配" in line or "就绪" in line:
                tag = "ok"
            elif "[错误" in line or "[致命" in line:
                tag = "err"
            elif "[暂停]" in line or "[等待]" in line or "[忽略]" in line:
                tag = "muted"
            self.log_text.insert("end", line + "\n", (tag,) if tag else ())

        line_count = int(self.log_text.index("end-1c").split(".")[0])
        if line_count > 500:
            self.log_text.delete("1.0", f"{line_count - 450}.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _on_test_sound(self) -> None:
        self.engine.test_sound()

    def _on_toggle_pause(self) -> None:
        now_paused = not self.engine.is_manual_paused()
        self.engine.set_manual_paused(now_paused)
        self.pause_btn.configure(text="恢复监测" if now_paused else "暂停监测")

    def _on_flash_aim_box(self) -> None:
        roi, game = self.engine.compute_current_target_roi()
        if roi is None:
            messagebox.showinfo(
                "未找到游戏窗口",
                "当前未找到可见的《洛克王国：世界》窗口。\n\n请先打开游戏并确保不要最小化，再点击闪现红框核对位置。",
                parent=self.root,
            )
            return
        self.aim_overlay.show(roi, duration_ms=3000)

    def _on_toggle_pin_aim(self) -> None:
        pinned = bool(self.pin_aim_var.get())
        roi, _ = self.engine.compute_current_target_roi()
        if pinned and roi is None:
            self.pin_aim_var.set(False)
            messagebox.showinfo("未找到游戏窗口", "请先打开游戏窗口并保持可见，再开启持续显示屏幕红框。", parent=self.root)
            return
        self.aim_overlay.set_pinned(pinned, roi)

    def _on_toggle_roi_tuner(self) -> None:
        self.tune_visible = not self.tune_visible
        if self.tune_visible:
            self.tuner_frame.pack(fill="x", pady=(8, 0))
            self.toggle_tune_btn.configure(text="收起区域微调")
        else:
            self.tuner_frame.pack_forget()
            self.toggle_tune_btn.configure(text="展开区域微调")

    def _on_roi_slider_changed(self) -> None:
        self.config.roi_offset_x_pct = round(float(self.var_off_x.get()), 2)
        self.config.roi_offset_y_pct = round(float(self.var_off_y.get()), 2)
        self.config.roi_width_scale = round(float(self.var_scale_w.get()), 2)
        self.config.roi_height_scale = round(float(self.var_scale_h.get()), 2)
        self.config.save()
        self.engine.notify_config_changed(roi_changed=True)
        roi, _ = self.engine.compute_current_target_roi()
        if roi is not None:
            self.aim_overlay.show(roi, duration_ms=2200)

    def _on_reset_roi_adjust(self) -> None:
        self.var_off_x.set(0.0)
        self.var_off_y.set(0.0)
        self.var_scale_w.set(1.0)
        self.var_scale_h.set(1.0)
        for r, c in ((0, 0), (0, 2), (1, 0), (1, 2)):
            lbl, text, var = getattr(self, f"_lbl_slider_{r}_{c}")
            lbl.configure(text=f"{text}: {var.get():.2f}")
        self._on_roi_slider_changed()

    def _refresh_keyword_chips(self) -> None:
        for child in self.chips_frame.winfo_children():
            child.destroy()
        for kw in self.config.keywords:
            chip = tk.Frame(self.chips_frame, bg="#DBEAFE", padx=8, pady=3, highlightbackground="#93C5FD", highlightthickness=1)
            chip.pack(side="left", padx=(0, 6), pady=2)
            tk.Label(chip, text=kw, bg="#DBEAFE", fg="#1E3A8A", font=("Microsoft YaHei UI", 9, "bold")).pack(side="left")
            del_btn = tk.Label(
                chip,
                text=" ✕",
                bg="#DBEAFE",
                fg="#2563EB",
                font=("Microsoft YaHei UI", 8, "bold"),
                cursor="hand2",
            )
            del_btn.pack(side="left")
            del_btn.bind("<Button-1>", lambda _e, target=kw: self._on_remove_keyword(target))

    def _on_add_keyword(self) -> None:
        val = self.kw_entry.get().strip()
        if not val:
            return
        if val in self.config.keywords:
            self.kw_entry.delete(0, "end")
            return
        self.config.keywords.append(val)
        self.config.save()
        self.kw_entry.delete(0, "end")
        self._refresh_keyword_chips()
        self.logger(f"[设置] 已添加提醒关键词：“{val}”（当前共 {len(self.config.keywords)} 个）")

    def _on_remove_keyword(self, kw: str) -> None:
        if len(self.config.keywords) <= 1:
            messagebox.showwarning("保留至少一个关键词", "请至少保留 1 个提醒关键词。", parent=self.root)
            return
        if kw in self.config.keywords:
            self.config.keywords.remove(kw)
            self.config.save()
            self._refresh_keyword_chips()
            self.logger(f"[设置] 已移除关键词：“{kw}”")

    def _on_reset_keywords(self) -> None:
        self.config.keywords = list(DEFAULT_KEYWORDS)
        self.config.save()
        self._refresh_keyword_chips()
        self.logger(f"[设置] 已恢复默认关键词：{ '、'.join(DEFAULT_KEYWORDS) }")

    def _on_sensitivity_changed(self) -> None:
        self.config.sensitivity = self.sens_var.get()
        self.config.save()
        self.engine.notify_config_changed()
        self.logger(f"[设置] 检测灵敏度已切换为：{self.config.sensitivity}")

    def _on_cooldown_changed(self, _event=None) -> None:
        label = self.cool_combo.get()
        self.config.cooldown_seconds = self.cooldown_map.get(label, 0.0)
        self.config.save()
        self.logger(f"[设置] 连续响铃冷却已设为：{label}")

    def _on_volume_slide(self, val_str: str) -> None:
        vol = int(round(float(val_str)))
        self.config.volume = vol
        self.vol_lbl.configure(text=f"提示音量：{vol}%")

    def _update_wav_label(self) -> None:
        p = self.config.custom_wav_path
        if p and Path(p).is_file():
            name = Path(p).name
            if len(name) > 22:
                name = name[:19] + "…"
            self.wav_name_lbl.configure(text=f"铃声：{name}")
        else:
            self.wav_name_lbl.configure(text="铃声：内置清亮三连音")

    def _on_choose_wav(self) -> None:
        chosen = filedialog.askopenfilename(
            parent=self.root,
            title="选择自定义提示音 WAV 文件",
            initialdir=str(APP_DIR),
            filetypes=[("WAV 音频文件", "*.wav"), ("所有文件", "*.*")],
        )
        if not chosen:
            return
        self.config.custom_wav_path = chosen
        self.config.save()
        self._update_wav_label()
        self.logger(f"[设置] 已更换自定义提示音：{chosen}")
        self.engine.test_sound()

    def _on_reset_wav(self) -> None:
        self.config.custom_wav_path = ""
        self.config.save()
        self._update_wav_label()
        self.logger("[设置] 已恢复为内置清亮三连音。")

    def _on_toggle_overlay_enabled(self) -> None:
        enabled = bool(self.ov_enabled_var.get())
        self.mini_overlay.set_enabled(enabled)
        self.config.save()

    def _on_toggle_overlay_unlock(self) -> None:
        if not self.config.overlay_enabled:
            self.ov_enabled_var.set(True)
            self.mini_overlay.set_enabled(True)
        new_unlocked = not self.mini_overlay.unlocked
        self.mini_overlay.set_unlocked(new_unlocked)
        if new_unlocked:
            self.unlock_ov_btn.configure(text="锁定小窗穿透", style="Danger.TButton")
        else:
            self.unlock_ov_btn.configure(text="解锁挪位置", style="Secondary.TButton")
            self.config.save()

    def _on_save_mode_changed(self, _event=None) -> None:
        label = self.save_combo.get()
        self.config.save_mode = self.save_mode_map.get(label, "alert_only")
        self.config.save()
        self.logger(f"[设置] 截图保存策略已更新：{label}")

    def _on_open_events_dir(self) -> None:
        EVENT_DIR.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(EVENT_DIR))
        except Exception as exc:
            messagebox.showerror("打开失败", str(exc), parent=self.root)

    def _on_clear_events_dir(self) -> None:
        if not EVENT_DIR.is_dir():
            messagebox.showinfo("已清爽", "截图目录当前为空。", parent=self.root)
            return
        files = [p for p in EVENT_DIR.iterdir() if p.is_file() and p.suffix.lower() in (".bmp", ".png")]
        if not files:
            messagebox.showinfo("已清爽", "截图目录当前没有截图文件。", parent=self.root)
            return
        if not messagebox.askyesno("确认清空截图", f"确定要删除 events 目录下的全部 {len(files)} 张历史截图吗？", parent=self.root):
            return
        prune_saved_events(0)
        for f in files:
            if f.exists():
                try:
                    f.unlink()
                except OSError:
                    pass
        self.logger(f"[清理] 已清空 events 截图目录（共删除 {len(files)} 个文件）。")

    def _on_clear_log_view(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _on_history_select(self, _event=None) -> None:
        sel = self.hist_tree.selection()
        if not sel:
            return
        idx = self.hist_tree.index(sel[0])
        records = self.engine.get_history()
        if 0 <= idx < len(records):
            rec = records[idx]
            if rec.rgb_preview and rec.preview_w > 0 and rec.preview_h > 0:
                self._render_rgb_on_canvas(
                    self.hist_preview_canvas,
                    rec.rgb_preview,
                    rec.preview_w,
                    rec.preview_h,
                    attr_name="_history_photo",
                    badge_text=f"[{rec.timestamp}] 命中：{ '/'.join(rec.keywords) }",
                )

    def _on_history_double_click(self, _event=None) -> None:
        sel = self.hist_tree.selection()
        if not sel:
            return
        idx = self.hist_tree.index(sel[0])
        records = self.engine.get_history()
        if 0 <= idx < len(records):
            path_str = records[idx].trigger_path
            if path_str and Path(path_str).is_file():
                try:
                    os.startfile(path_str)
                except Exception:
                    pass
            else:
                messagebox.showinfo("未保存磁盘原图", "该条记录未写入磁盘文件（可在上方查看内存抓拍缩略图）。", parent=self.root)

    def _render_rgb_on_canvas(
        self,
        canvas: tk.Canvas,
        rgb_bytes: bytes,
        img_w: int,
        img_h: int,
        attr_name: str,
        badge_text: str = "",
    ) -> None:
        cw = max(120, canvas.winfo_width())
        ch = max(36, canvas.winfo_height())
        try:
            pil_img = Image.frombytes("RGB", (img_w, img_h), rgb_bytes)
            scale = min(cw / img_w, ch / img_h)
            tw = max(1, int(round(img_w * scale)))
            th = max(1, int(round(img_h * scale)))
            pil_resized = pil_img.resize((tw, th), Image.Resampling.BILINEAR)
            photo = ImageTk.PhotoImage(pil_resized)
            setattr(self, attr_name, photo)
            canvas.delete("all")
            canvas.create_image(cw // 2, ch // 2, image=photo, anchor="center")
            if badge_text:
                canvas.create_rectangle(6, 6, 6 + len(badge_text) * 10 + 18, 26, fill="#0F172A", outline="#334155")
                canvas.create_text(14, 16, text=badge_text, anchor="w", fill="#F8FAFC", font=("Microsoft YaHei UI", 8, "bold"))
        except Exception:
            pass

    def _set_hero_theme(self, bg_color: str, title_text: str, sub_text: str) -> None:
        for w in self._hero_containers:
            if w.cget("bg") != bg_color:
                w.configure(bg=bg_color)
        if self.hero_title_lbl.cget("text") != title_text:
            self.hero_title_lbl.configure(text=title_text)
        if self.hero_sub_lbl.cget("text") != sub_text:
            self.hero_sub_lbl.configure(text=sub_text)

    def _schedule_tick(self) -> None:
        self._tick()
        self.root.after(90, self._schedule_tick)

    def _tick(self) -> None:
        self._flush_logs_to_ui()
        st = self.engine.get_status()

        self.mini_overlay.refresh(st)
        if self.aim_overlay.is_pinned and st.roi != (0, 0, 0, 0):
            self.aim_overlay.show(st.roi, duration_ms=0)

        cw, ch = st.client_size
        rw = st.roi[2] - st.roi[0]
        rh = st.roi[3] - st.roi[1]
        res_info = (
            f"游戏画面分辨率：{cw}×{ch}（自动跟随）  |  检测框：{rw}×{rh} px  |  本次累计提醒：{st.alert_count} 次"
            if cw > 0
            else f"支持任意游戏窗口大小或无边框全屏自动识别  |  本次累计提醒：{st.alert_count} 次"
        )

        if st.state == "alerting":
            self._hero_flash = not self._hero_flash
            bg = "#DC2626" if self._hero_flash else "#D97706"
            kws = " / ".join(st.last_alert_keywords)
            self._set_hero_theme(bg, f"警告触发（命中：{kws}）！", f"识别内容：“{st.last_alert_text}”  |  {res_info}")
        elif st.state == "monitoring":
            self._set_hero_theme("#0F766E", "正在实时监测顶部通知", res_info)
        elif st.state == "paused_bg":
            self._set_hero_theme("#475569", "已自动暂停（游戏当前不在前台）", f"点击切回《洛克王国：世界》窗口后立即恢复并自动巡检  |  {res_info}")
        elif st.state == "paused_manual":
            self._set_hero_theme("#64748B", "已手动暂停监测", "点击右上角“恢复监测”按钮重新开启")
        elif st.state == "waiting_game":
            self._set_hero_theme("#334155", "等待《洛克王国：世界》启动…", "可先开本助手再开游戏；检测到游戏窗口进入前台后将自动开始")
        elif st.state == "error":
            self._set_hero_theme("#991B1B", "识别组件加载异常", st.error_message)
        else:
            self._set_hero_theme("#3730A3", f"{st.state_label}", res_info)

        if st.preview_rgb and st.preview_w > 0 and st.preview_h > 0:
            badge = "后台已暂停（保留切出前最后一帧）" if st.state == "paused_bg" else ""
            self._render_rgb_on_canvas(
                self.preview_canvas,
                st.preview_rgb,
                st.preview_w,
                st.preview_h,
                attr_name="_preview_photo",
                badge_text=badge,
            )
        elif not self._preview_photo:
            self.preview_canvas.delete("all")
            pw = max(200, self.preview_canvas.winfo_width())
            ph = max(40, self.preview_canvas.winfo_height())
            self.preview_canvas.create_text(
                pw // 2,
                ph // 2,
                text="切入《洛克王国：世界》游戏窗口后，此处将实时显示顶部通知区画面",
                fill="#94A3B8",
                font=("Microsoft YaHei UI", 9),
            )

        ocr_short = st.last_ocr_text if st.last_ocr_text else "（暂无）"
        if len(ocr_short) > 42:
            ocr_short = ocr_short[:40] + "…"
        self.metrics_lbl.configure(
            text=(
                f"状态机: {st.phase}  |  相对基线亮度差: {st.mad_anchor:.2f}  |  "
                f"变化像素面积: {st.changed_frac:.1%}  |  帧间运动: {st.mad_prev:.2f}  |  最近识别: {ocr_short}"
            )
        )

        records = self.engine.get_history()
        if st.alert_count != self._known_history_count:
            self._known_history_count = st.alert_count
            self.notebook.tab(0, text=f"触发提醒记录 ({len(records)})")
            for item_id in self.hist_tree.get_children():
                self.hist_tree.delete(item_id)
            for idx, rec in enumerate(records):
                iid = self.hist_tree.insert(
                    "",
                    "end",
                    values=(rec.timestamp, " / ".join(rec.keywords), f"第 {rec.attempt} 轮", rec.text),
                )
                if idx == 0:
                    self.hist_tree.selection_set(iid)
            if records:
                first = records[0]
                if first.rgb_preview:
                    self._render_rgb_on_canvas(
                        self.hist_preview_canvas,
                        first.rgb_preview,
                        first.preview_w,
                        first.preview_h,
                        attr_name="_history_photo",
                        badge_text=f"[{first.timestamp}] 最新触发：{ '/'.join(first.keywords) }",
                    )

    def _on_close(self) -> None:
        try:
            self.aim_overlay.destroy()
        except Exception:
            pass
        try:
            self.mini_overlay.destroy()
        except Exception:
            pass
        try:
            self.config.save()
        except Exception:
            pass
        try:
            self.engine.stop()
        except Exception:
            pass
        self.root.destroy()


def launch_ui(config: AppConfig | None = None, debug: bool = False, no_focus_check: bool = False) -> int:
    cfg = config if config is not None else AppConfig.load()
    root = tk.Tk()
    _app = RocoMainApp(root, config=cfg, debug=debug, no_focus_check=no_focus_check)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(launch_ui())
