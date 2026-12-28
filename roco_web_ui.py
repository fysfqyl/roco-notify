#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""洛克王国：世界 —— 基于 Fluent 2 / Soft UI Evolution 的现代桌面 Web 应用界面。

架构说明：
  - 纯离线本机 HTTP+JSON 微服务（Python 标准库，仅监听 127.0.0.1 随机空闲端口，0MB 额外依赖）。
  - 自动以 Windows 10/11 内置 Edge --app 独立无地址栏应用窗口打开，点 × 立即干净退出全部进程。
  - 原生 Win32 穿透迷你悬浮窗、屏幕红框瞄准层与系统 WAV 文件对话框由主线程 NativeOverlayHost 驱动。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import io
import json
import os
import shutil
import subprocess
import threading
import time
from collections import deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from PIL import Image

from roco_notify import (
    APP_DIR,
    DEFAULT_KEYWORDS,
    EVENT_DIR,
    LOG_DIR,
    LOG_FILE,
    AppConfig,
    Logger,
    MonitorEngine,
    compute_roi,
    prune_saved_events,
    roi_to_adjust,
)
from roco_ui import NativeOverlayHost


# ---------------------------------------------------------------------------
# 查找本机 Edge / Chrome（支持独立无地址栏 --app 桌面窗口模式）
# ---------------------------------------------------------------------------


def find_app_browser() -> str | None:
    candidates: list[str] = []
    for env_key in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA"):
        base = os.environ.get(env_key)
        if base:
            candidates.append(os.path.join(base, "Microsoft", "Edge", "Application", "msedge.exe"))
    for env_key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        base = os.environ.get(env_key)
        if base:
            candidates.append(os.path.join(base, "Google", "Chrome", "Application", "chrome.exe"))

    for path in candidates:
        if os.path.isfile(path):
            return path
    for cmd in ("msedge", "chrome"):
        found = shutil.which(cmd)
        if found:
            return found
    return None


# ---------------------------------------------------------------------------
# 内联纯离线 Fluent 2 / Soft UI Evolution 单页前端（零外网 CDN、零 Emoji 图标）
# ---------------------------------------------------------------------------

INDEX_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>洛克王国：世界 · 顶部警告提醒助手</title>
<style>
  :root {
    --bg-page: #F4F6FB;
    --bg-card: #FFFFFF;
    --bg-subtle: #F8FAFC;
    --bg-muted: #EEF2F6;
    --border-card: #E2E8F0;
    --border-strong: #CBD5E1;

    --primary: #4F46E5;
    --primary-hover: #4338CA;
    --primary-soft: #EEF2FF;
    --primary-border: #C7D2FE;

    --success: #059669;
    --success-soft: #ECFDF5;
    --success-border: #A7F3D0;
    --success-text: #065F46;

    --warning: #D97706;
    --warning-soft: #FFFBEB;
    --warning-border: #FDE68A;
    --warning-text: #92400E;

    --danger: #DC2626;
    --danger-hover: #B91C1C;
    --danger-soft: #FEF2F2;
    --danger-border: #FECACA;
    --danger-text: #991B1B;

    --text-primary: #0F172A;
    --text-secondary: #475569;
    --text-muted: #64748B;

    --radius-card: 16px;
    --radius-control: 10px;
    --radius-pill: 999px;
    --shadow-card: 0 1px 2px rgba(15, 23, 42, 0.04), 0 6px 20px rgba(15, 23, 42, 0.035);
    --shadow-hover: 0 4px 14px rgba(79, 70, 229, 0.12);
    --transition: 170ms cubic-bezier(0.2, 0.8, 0.2, 1);
  }

  * { box-sizing: border-box; }

  html, body {
    margin: 0;
    padding: 0;
    min-height: 100%;
    font-family: "Segoe UI Variable", "Segoe UI", "Microsoft YaHei UI", system-ui, -apple-system, sans-serif;
    font-size: 13.5px;
    line-height: 1.5;
    color: var(--text-primary);
    background:
      radial-gradient(ellipse 68% 36% at 14% 0%, rgba(99, 102, 241, 0.10), transparent 60%),
      radial-gradient(ellipse 52% 32% at 88% 0%, rgba(16, 185, 129, 0.08), transparent 55%),
      var(--bg-page);
    -webkit-font-smoothing: antialiased;
    user-select: none;
  }

  input, textarea, .selectable { user-select: text; }

  button, input, select {
    font-family: inherit;
    font-size: inherit;
  }

  button:focus-visible, input:focus-visible, select:focus-visible, [tabindex]:focus-visible {
    outline: 2px solid var(--primary);
    outline-offset: 2px;
  }

  .app-shell {
    max-width: 1040px;
    margin: 0 auto;
    padding: 16px 18px 20px;
    display: flex;
    flex-direction: column;
    gap: 14px;
  }

  /* 顶部状态栏卡片 */
  .hero-bar {
    background: rgba(255, 255, 255, 0.92);
    backdrop-filter: blur(12px);
    border: 1px solid var(--border-card);
    border-radius: var(--radius-card);
    box-shadow: var(--shadow-card);
    padding: 14px 18px;
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    transition: border-color var(--transition), background var(--transition), box-shadow var(--transition);
  }
  .hero-bar.state-monitoring {
    border-color: var(--success-border);
    background: linear-gradient(95deg, rgba(236, 253, 245, 0.92) 0%, #FFFFFF 45%);
  }
  .hero-bar.state-alerting {
    border-color: #F87171;
    background: linear-gradient(95deg, #FEF2F2 0%, #FFF7ED 55%, #FFFFFF 100%);
    box-shadow: 0 0 0 3px rgba(239, 68, 68, 0.14), var(--shadow-card);
  }
  .hero-bar.state-paused_manual {
    border-color: var(--warning-border);
    background: linear-gradient(95deg, rgba(255, 251, 235, 0.9) 0%, #FFFFFF 45%);
  }

  .hero-left {
    display: flex;
    align-items: center;
    gap: 13px;
    min-width: 0;
  }

  .status-orb {
    width: 42px;
    height: 42px;
    border-radius: 13px;
    display: flex;
    align-items: center;
    justify-content: center;
    flex-shrink: 0;
    background: var(--primary-soft);
    color: var(--primary);
    border: 1px solid var(--primary-border);
    position: relative;
  }
  .hero-bar.state-monitoring .status-orb {
    background: var(--success-soft);
    color: var(--success);
    border-color: var(--success-border);
  }
  .hero-bar.state-monitoring .status-orb::after {
    content: "";
    position: absolute;
    inset: -3px;
    border-radius: 15px;
    border: 2px solid rgba(16, 185, 129, 0.35);
    animation: pulseRing 2.2s ease-out infinite;
  }
  .hero-bar.state-alerting .status-orb {
    background: var(--danger);
    color: #FFFFFF;
    border-color: var(--danger);
    animation: alertPulse 0.9s ease-in-out infinite;
  }
  .hero-bar.state-paused_bg .status-orb {
    background: var(--bg-muted);
    color: var(--text-secondary);
    border-color: var(--border-strong);
  }
  .hero-bar.state-paused_manual .status-orb {
    background: var(--warning-soft);
    color: var(--warning);
    border-color: var(--warning-border);
  }

  @keyframes pulseRing {
    0% { transform: scale(0.95); opacity: 0.75; }
    75%, 100% { transform: scale(1.16); opacity: 0; }
  }
  @keyframes alertPulse {
    0%, 100% { transform: scale(1); }
    50% { transform: scale(1.06); }
  }

  .hero-text { min-width: 0; }
  .hero-title-row {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }
  .hero-title {
    margin: 0;
    font-size: 16px;
    font-weight: 700;
    letter-spacing: -0.01em;
    color: var(--text-primary);
  }
  .status-pill {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 2px 9px;
    border-radius: var(--radius-pill);
    font-size: 11.5px;
    font-weight: 600;
    background: var(--bg-muted);
    color: var(--text-secondary);
    font-variant-numeric: tabular-nums;
  }
  .status-pill.live { background: var(--success-soft); color: var(--success-text); }
  .status-pill.alert { background: var(--danger-soft); color: var(--danger-text); }
  .status-pill.warn { background: var(--warning-soft); color: var(--warning-text); }

  .hero-sub {
    margin-top: 3px;
    font-size: 12.5px;
    color: var(--text-secondary);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    font-variant-numeric: tabular-nums;
  }

  .hero-actions {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-shrink: 0;
  }

  /* 通用按钮体系 */
  .btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    padding: 7px 13px;
    border-radius: var(--radius-control);
    border: 1px solid var(--border-strong);
    background: #FFFFFF;
    color: var(--text-primary);
    font-size: 13px;
    font-weight: 600;
    cursor: pointer;
    white-space: nowrap;
    transition: background var(--transition), border-color var(--transition), color var(--transition), box-shadow var(--transition);
  }
  .btn:hover { background: var(--bg-subtle); border-color: #94A3B8; }
  .btn:active { background: var(--bg-muted); }

  .btn-primary {
    background: var(--primary);
    border-color: var(--primary);
    color: #FFFFFF;
  }
  .btn-primary:hover { background: var(--primary-hover); border-color: var(--primary-hover); box-shadow: var(--shadow-hover); }
  .btn-primary:active { background: #3730A3; }

  .btn-soft {
    background: var(--primary-soft);
    border-color: var(--primary-border);
    color: var(--primary);
  }
  .btn-soft:hover { background: #E0E7FF; border-color: #A5B4FC; }

  .btn-danger-solid {
    background: var(--danger);
    border-color: var(--danger);
    color: #FFFFFF;
  }
  .btn-danger-solid:hover { background: var(--danger-hover); border-color: var(--danger-hover); }

  .btn-sm {
    padding: 5px 10px;
    font-size: 12px;
    border-radius: 8px;
  }

  .icon {
    width: 16px;
    height: 16px;
    flex-shrink: 0;
    stroke: currentColor;
    fill: none;
    stroke-width: 1.85;
    stroke-linecap: round;
    stroke-linejoin: round;
  }
  .icon-lg { width: 20px; height: 20px; }
  .icon-sm { width: 14px; height: 14px; }

  /* Bento 卡片基础容器 */
  .card {
    background: var(--bg-card);
    border: 1px solid var(--border-card);
    border-radius: var(--radius-card);
    box-shadow: var(--shadow-card);
    padding: 15px 18px;
  }
  .card-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    margin-bottom: 11px;
    flex-wrap: wrap;
  }
  .card-title {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    font-size: 14px;
    font-weight: 700;
    color: var(--text-primary);
    margin: 0;
  }
  .card-title-icon {
    width: 28px;
    height: 28px;
    border-radius: 8px;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    background: var(--primary-soft);
    color: var(--primary);
  }
  .card-tools {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }

  /* 现代开关 Switch */
  .switch-wrap {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    cursor: pointer;
    font-size: 12.5px;
    font-weight: 500;
    color: var(--text-secondary);
  }
  .switch-input {
    position: absolute;
    opacity: 0;
    width: 0;
    height: 0;
  }
  .switch-track {
    width: 36px;
    height: 20px;
    border-radius: 999px;
    background: #CBD5E1;
    position: relative;
    transition: background var(--transition);
    flex-shrink: 0;
  }
  .switch-track::after {
    content: "";
    position: absolute;
    top: 2px;
    left: 2px;
    width: 16px;
    height: 16px;
    border-radius: 50%;
    background: #FFFFFF;
    box-shadow: 0 1px 3px rgba(15, 23, 42, 0.2);
    transition: transform var(--transition);
  }
  .switch-input:checked + .switch-track { background: var(--primary); }
  .switch-input:checked + .switch-track::after { transform: translateX(16px); }
  .switch-input:focus-visible + .switch-track { outline: 2px solid var(--primary); outline-offset: 2px; }

  /* 实时检测区画面预览框 */
  .preview-stage {
    position: relative;
    height: 78px;
    border-radius: 12px;
    background: #0F172A;
    border: 1px solid #CBD5E1;
    overflow: hidden;
    display: flex;
    align-items: center;
    justify-content: center;
  }
  .preview-stage img {
    max-width: 100%;
    max-height: 100%;
    object-fit: contain;
    display: none;
  }
  .preview-placeholder {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    color: #94A3B8;
    font-size: 12.5px;
  }
  .preview-badge {
    position: absolute;
    left: 8px;
    top: 8px;
    padding: 2px 9px;
    border-radius: var(--radius-pill);
    background: rgba(15, 23, 42, 0.78);
    color: #F8FAFC;
    font-size: 11px;
    font-weight: 600;
    display: none;
    backdrop-filter: blur(4px);
  }

  .telemetry-strip {
    margin-top: 9px;
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 8px 16px;
    font-size: 12px;
    color: var(--text-secondary);
    font-variant-numeric: tabular-nums;
  }
  .telemetry-item {
    display: inline-flex;
    align-items: center;
    gap: 5px;
  }
  .telemetry-val {
    font-weight: 600;
    color: var(--text-primary);
  }

  /* 展开区域微调面板（滑条 + 精确数值输入框 + 比例/像素双模式切换） */
  .tuner-panel {
    margin-top: 12px;
    padding: 13px 14px;
    border-radius: 12px;
    background: var(--bg-subtle);
    border: 1px solid var(--border-card);
    display: none;
  }
  .tuner-panel.open {
    display: block;
    animation: fadeSlide 180ms ease-out;
  }
  @keyframes fadeSlide {
    from { opacity: 0; transform: translateY(-4px); }
    to { opacity: 1; transform: translateY(0); }
  }

  .tuner-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    margin-bottom: 12px;
    flex-wrap: wrap;
  }
  .segmented {
    display: inline-flex;
    padding: 3px;
    border-radius: 10px;
    background: var(--bg-muted);
    border: 1px solid var(--border-card);
    gap: 2px;
  }
  .seg-btn {
    border: none;
    background: transparent;
    color: var(--text-secondary);
    font-size: 12px;
    font-weight: 600;
    padding: 5px 11px;
    border-radius: 7px;
    cursor: pointer;
    transition: background var(--transition), color var(--transition), box-shadow var(--transition);
  }
  .seg-btn.active {
    background: #FFFFFF;
    color: var(--primary);
    box-shadow: 0 1px 3px rgba(15, 23, 42, 0.08);
  }

  .tuner-grid {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 11px 18px;
  }
  .tuner-field {
    display: flex;
    flex-direction: column;
    gap: 5px;
  }
  .tuner-field-top {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }
  .tuner-label {
    font-size: 12.5px;
    font-weight: 600;
    color: var(--text-primary);
  }
  .tuner-range-hint {
    font-size: 11px;
    color: var(--text-muted);
    font-variant-numeric: tabular-nums;
  }

  .tuner-control-row {
    display: flex;
    align-items: center;
    gap: 10px;
  }

  /* 精致步进数字输入框（支持键盘直接填数字 + ±步进） */
  .num-stepper {
    display: inline-flex;
    align-items: center;
    background: #FFFFFF;
    border: 1px solid var(--border-strong);
    border-radius: 9px;
    overflow: hidden;
    flex-shrink: 0;
    transition: border-color var(--transition), box-shadow var(--transition);
  }
  .num-stepper:focus-within {
    border-color: var(--primary);
    box-shadow: 0 0 0 3px rgba(79, 70, 229, 0.14);
  }
  .num-stepper.invalid {
    border-color: var(--danger);
    box-shadow: 0 0 0 3px rgba(220, 38, 38, 0.14);
  }
  .step-btn {
    width: 24px;
    height: 28px;
    border: none;
    background: var(--bg-subtle);
    color: var(--text-secondary);
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    font-weight: 700;
    transition: background var(--transition), color var(--transition);
  }
  .step-btn:hover { background: var(--primary-soft); color: var(--primary); }
  .num-input {
    width: 64px;
    height: 28px;
    border: none;
    background: transparent;
    text-align: center;
    font-size: 12.5px;
    font-weight: 600;
    color: var(--text-primary);
    font-variant-numeric: tabular-nums;
    padding: 0 4px;
  }
  .num-input:focus { outline: none; }
  .num-unit {
    padding: 0 7px 0 2px;
    font-size: 11.5px;
    font-weight: 600;
    color: var(--text-muted);
    background: transparent;
  }
  .field-error {
    font-size: 11px;
    color: var(--danger);
    min-height: 15px;
    display: none;
  }
  .field-error.show { display: block; }

  .tuner-foot {
    margin-top: 10px;
    padding-top: 9px;
    border-top: 1px dashed var(--border-card);
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 11.5px;
    color: var(--text-muted);
    flex-wrap: wrap;
    gap: 8px;
    font-variant-numeric: tabular-nums;
  }

  /* 自定义现代圆润 Range 滑条 */
  input[type="range"].slider {
    -webkit-appearance: none;
    appearance: none;
    width: 100%;
    height: 6px;
    border-radius: 999px;
    background: #DCE3EE;
    outline: none;
    cursor: pointer;
  }
  input[type="range"].slider::-webkit-slider-thumb {
    -webkit-appearance: none;
    appearance: none;
    width: 16px;
    height: 16px;
    border-radius: 50%;
    background: #FFFFFF;
    border: 2.5px solid var(--primary);
    box-shadow: 0 1px 4px rgba(15, 23, 42, 0.22);
    cursor: pointer;
    transition: transform 140ms ease, box-shadow 140ms ease;
  }
  input[type="range"].slider::-webkit-slider-thumb:hover {
    transform: scale(1.12);
    box-shadow: 0 0 0 4px rgba(79, 70, 229, 0.16);
  }

  /* 中部双列 Bento 设置区 */
  .bento-two-col {
    display: grid;
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 14px;
  }

  .chips-box {
    min-height: 44px;
    padding: 7px 9px;
    border-radius: 11px;
    background: var(--bg-subtle);
    border: 1px solid var(--border-card);
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 7px;
    margin-bottom: 9px;
  }
  .chip {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 4px 10px;
    border-radius: var(--radius-pill);
    background: var(--primary-soft);
    border: 1px solid var(--primary-border);
    color: #312E81;
    font-size: 12.5px;
    font-weight: 600;
  }
  .chip-del {
    border: none;
    background: transparent;
    color: var(--primary);
    width: 18px;
    height: 18px;
    border-radius: 50%;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    cursor: pointer;
    padding: 0;
    transition: background var(--transition), color var(--transition);
  }
  .chip-del:hover { background: var(--primary); color: #FFFFFF; }

  .input-row {
    display: flex;
    align-items: center;
    gap: 7px;
    margin-bottom: 12px;
  }
  .text-input {
    flex: 1;
    min-width: 0;
    height: 34px;
    padding: 0 11px;
    border-radius: var(--radius-control);
    border: 1px solid var(--border-strong);
    background: #FFFFFF;
    color: var(--text-primary);
    font-size: 13px;
    transition: border-color var(--transition), box-shadow var(--transition);
  }
  .text-input:focus {
    outline: none;
    border-color: var(--primary);
    box-shadow: 0 0 0 3px rgba(79, 70, 229, 0.14);
  }

  .setting-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 7px 0;
    border-top: 1px solid #F1F5F9;
  }
  .setting-row:first-of-type { border-top: none; padding-top: 2px; }
  .setting-label {
    font-size: 12.5px;
    font-weight: 600;
    color: var(--text-secondary);
    white-space: nowrap;
  }

  .select-input {
    height: 32px;
    padding: 0 10px;
    border-radius: 9px;
    border: 1px solid var(--border-strong);
    background: #FFFFFF;
    color: var(--text-primary);
    font-size: 12.5px;
    font-weight: 500;
    cursor: pointer;
  }

  .vol-group {
    display: flex;
    align-items: center;
    gap: 10px;
    flex: 1;
  }
  .vol-num {
    width: 40px;
    text-align: right;
    font-size: 12.5px;
    font-weight: 700;
    color: var(--primary);
    font-variant-numeric: tabular-nums;
  }

  .wav-name {
    flex: 1;
    min-width: 0;
    font-size: 12px;
    color: var(--text-muted);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  /* 底部历史记录 & 日志双标签页 */
  .tabs-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    margin-bottom: 10px;
  }
  .tab-pane { display: none; }
  .tab-pane.active { display: block; }

  .table-wrap {
    max-height: 175px;
    overflow-y: auto;
    border: 1px solid var(--border-card);
    border-radius: 11px;
  }
  table.hist-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 12.5px;
  }
  table.hist-table th {
    position: sticky;
    top: 0;
    background: var(--bg-subtle);
    color: var(--text-secondary);
    font-weight: 600;
    text-align: left;
    padding: 8px 11px;
    border-bottom: 1px solid var(--border-card);
    z-index: 1;
  }
  table.hist-table td {
    padding: 8px 11px;
    border-bottom: 1px solid #F1F5F9;
    color: var(--text-primary);
    vertical-align: middle;
  }
  table.hist-table tbody tr {
    cursor: pointer;
    transition: background 120ms ease;
  }
  table.hist-table tbody tr:hover { background: #F8FAFC; }
  table.hist-table tbody tr.selected { background: var(--primary-soft); }

  .kw-tag {
    display: inline-block;
    padding: 1px 8px;
    border-radius: var(--radius-pill);
    background: var(--danger-soft);
    color: var(--danger-text);
    font-size: 11.5px;
    font-weight: 600;
  }
  .empty-state {
    padding: 26px 12px;
    text-align: center;
    color: var(--text-muted);
    font-size: 12.5px;
  }

  .hist-snap-bar {
    margin-top: 9px;
    height: 54px;
    border-radius: 10px;
    background: #0F172A;
    border: 1px solid var(--border-card);
    display: flex;
    align-items: center;
    justify-content: center;
    position: relative;
    overflow: hidden;
  }
  .hist-snap-bar img {
    max-width: 100%;
    max-height: 100%;
    object-fit: contain;
    display: none;
  }

  .log-console {
    height: 220px;
    overflow-y: auto;
    border-radius: 11px;
    background: #0F172A;
    color: #E2E8F0;
    padding: 10px 13px;
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 12px;
    line-height: 1.55;
  }
  .log-line { word-break: break-all; }
  .log-line.alert { color: #FDBA74; font-weight: 600; }
  .log-line.ok { color: #6EE7B7; }
  .log-line.err { color: #FCA5A5; font-weight: 600; }
  .log-line.muted { color: #94A3B8; }

  /* 轻提示 Toast */
  .toast {
    position: fixed;
    right: 20px;
    bottom: 18px;
    padding: 9px 14px;
    border-radius: 10px;
    background: #0F172A;
    color: #F8FAFC;
    font-size: 12.5px;
    font-weight: 600;
    box-shadow: 0 8px 24px rgba(15, 23, 42, 0.2);
    opacity: 0;
    transform: translateY(8px);
    pointer-events: none;
    transition: opacity 180ms ease, transform 180ms ease;
    z-index: 999;
  }
  .toast.show { opacity: 1; transform: translateY(0); }

  @media (max-width: 780px) {
    .bento-two-col, .tuner-grid { grid-template-columns: 1fr; }
    .hero-bar { flex-direction: column; align-items: stretch; }
    .hero-actions { justify-content: flex-end; }
  }
  @media (prefers-reduced-motion: reduce) {
    *, *::before, *::after { animation: none !important; transition: none !important; }
  }
</style>
</head>
<body>
<div class="app-shell">
  <!-- 1. 顶部动态状态总控条 -->
  <header id="heroBar" class="hero-bar">
    <div class="hero-left">
      <div id="statusOrb" class="status-orb" aria-hidden="true">
        <svg class="icon icon-lg" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>
      </div>
      <div class="hero-text">
        <div class="hero-title-row">
          <h1 id="heroTitle" class="hero-title">正在连接离线识别引擎…</h1>
          <span id="alertCountPill" class="status-pill">本次已提醒 0 次</span>
        </div>
        <div id="heroSub" class="hero-sub">支持任意游戏窗口分辨率自动适配 · 切走暂停 · 切回首帧原图直读防漏报</div>
      </div>
    </div>
    <div class="hero-actions">
      <button id="btnTestSound" class="btn" type="button">
        <svg class="icon" viewBox="0 0 24 24"><polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5"/><path d="M15.54 8.46a5 5 0 0 1 0 7.07"/><path d="M19.07 4.93a10 10 0 0 1 0 14.14"/></svg>
        试听提示音
      </button>
      <button id="btnTogglePause" class="btn btn-primary" type="button">
        <svg id="pauseIcon" class="icon" viewBox="0 0 24 24"><rect x="6" y="4" width="4" height="16" rx="1"/><rect x="14" y="4" width="4" height="16" rx="1"/></svg>
        <span id="pauseText">暂停监测</span>
      </button>
    </div>
  </header>

  <!-- 2. Bento 卡片：实时检测区预览与精准微调 -->
  <section class="card">
    <div class="card-head">
      <h2 class="card-title">
        <span class="card-title-icon" aria-hidden="true">
          <svg class="icon" viewBox="0 0 24 24"><path d="M3 7V5a2 2 0 0 1 2-2h2"/><path d="M17 3h2a2 2 0 0 1 2 2v2"/><path d="M21 17v2a2 2 0 0 1-2 2h-2"/><path d="M7 21H5a2 2 0 0 1-2-2v-2"/><rect x="7" y="9" width="10" height="6" rx="1"/></svg>
        </span>
        顶部通知检测区域实时画面
      </h2>
      <div class="card-tools">
        <button id="btnFlashAim" class="btn btn-soft btn-sm" type="button">
          <svg class="icon icon-sm" viewBox="0 0 24 24"><circle cx="12" cy="12" r="8"/><line x1="12" y1="2" x2="12" y2="6"/><line x1="12" y1="18" x2="12" y2="22"/><line x1="2" y1="12" x2="6" y2="12"/><line x1="18" y1="12" x2="22" y2="12"/></svg>
          闪现屏幕红框 (3秒)
        </button>
        <label class="switch-wrap">
          <input id="chkPinAim" class="switch-input" type="checkbox" />
          <span class="switch-track"></span>
          <span>持续显示红框</span>
        </label>
        <button id="btnToggleTuner" class="btn btn-sm" type="button" aria-expanded="false">
          <svg class="icon icon-sm" viewBox="0 0 24 24"><line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/><line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/><line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/><line x1="1" y1="14" x2="7" y2="14"/><line x1="9" y1="8" x2="15" y2="8"/><line x1="17" y1="16" x2="23" y2="16"/></svg>
          <span id="tunerBtnLabel">展开区域微调</span>
        </button>
      </div>
    </div>

    <div class="preview-stage">
      <img id="livePreviewImg" alt="顶部通知区实时截屏" />
      <div id="livePreviewEmpty" class="preview-placeholder">
        <svg class="icon" viewBox="0 0 24 24"><rect x="2" y="4" width="20" height="16" rx="2"/><circle cx="12" cy="12" r="3"/></svg>
        <span>切入《洛克王国：世界》游戏窗口前台后，此处将实时呈现顶部通知画面</span>
      </div>
      <div id="livePreviewBadge" class="preview-badge"></div>
    </div>

    <div class="telemetry-strip">
      <span class="telemetry-item">状态机: <span id="mPhase" class="telemetry-val">CLEAR</span></span>
      <span class="telemetry-item">基线亮度差: <span id="mMad" class="telemetry-val">0.00</span></span>
      <span class="telemetry-item">变化面积: <span id="mFrac" class="telemetry-val">0.0%</span></span>
      <span class="telemetry-item">帧间运动: <span id="mPrev" class="telemetry-val">0.00</span></span>
      <span class="telemetry-item" style="min-width:0;max-width:420px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
        最近识别: <span id="mOcr" class="telemetry-val selectable">（暂无）</span>
      </span>
    </div>

    <!-- 精确数值 + 滑条双向联动区域微调面板 -->
    <div id="tunerPanel" class="tuner-panel">
      <div class="tuner-header">
        <div class="segmented" role="tablist" aria-label="区域微调输入模式">
          <button id="modeRatioBtn" class="seg-btn active" type="button" data-mode="ratio">按比例精确微调 (% / ×)</button>
          <button id="modePixelBtn" class="seg-btn" type="button" data-mode="pixel">按当前窗口像素 (px)</button>
        </div>
        <button id="btnResetRoi" class="btn btn-sm" type="button">
          <svg class="icon icon-sm" viewBox="0 0 24 24"><path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/></svg>
          恢复默认自动区域
        </button>
      </div>

      <!-- 模式 A：比例微调 -->
      <div id="tunerRatioGrid" class="tuner-grid">
        <div class="tuner-field" data-key="roi_offset_x_pct" data-min="-35" data-max="35" data-step="0.25" data-dec="2">
          <div class="tuner-field-top">
            <label class="tuner-label" for="num_off_x">水平偏移</label>
            <span class="tuner-range-hint">-35% ~ +35%</span>
          </div>
          <div class="tuner-control-row">
            <input id="rng_off_x" class="slider" type="range" min="-35" max="35" step="0.25" value="0" />
            <div class="num-stepper">
              <button class="step-btn" type="button" data-dir="-1" aria-label="减少水平偏移">−</button>
              <input id="num_off_x" class="num-input" type="text" inputmode="decimal" value="0.00" />
              <span class="num-unit">%</span>
              <button class="step-btn" type="button" data-dir="1" aria-label="增加水平偏移">+</button>
            </div>
          </div>
          <div class="field-error"></div>
        </div>

        <div class="tuner-field" data-key="roi_offset_y_pct" data-min="-15" data-max="55" data-step="0.25" data-dec="2">
          <div class="tuner-field-top">
            <label class="tuner-label" for="num_off_y">上下偏移</label>
            <span class="tuner-range-hint">-15% ~ +55%</span>
          </div>
          <div class="tuner-control-row">
            <input id="rng_off_y" class="slider" type="range" min="-15" max="55" step="0.25" value="0" />
            <div class="num-stepper">
              <button class="step-btn" type="button" data-dir="-1" aria-label="减少上下偏移">−</button>
              <input id="num_off_y" class="num-input" type="text" inputmode="decimal" value="0.00" />
              <span class="num-unit">%</span>
              <button class="step-btn" type="button" data-dir="1" aria-label="增加上下偏移">+</button>
            </div>
          </div>
          <div class="field-error"></div>
        </div>

        <div class="tuner-field" data-key="roi_width_scale" data-min="0.25" data-max="1.35" data-step="0.02" data-dec="2">
          <div class="tuner-field-top">
            <label class="tuner-label" for="num_scale_w">宽度倍率</label>
            <span class="tuner-range-hint">0.25× ~ 1.35×</span>
          </div>
          <div class="tuner-control-row">
            <input id="rng_scale_w" class="slider" type="range" min="0.25" max="1.35" step="0.02" value="1" />
            <div class="num-stepper">
              <button class="step-btn" type="button" data-dir="-1" aria-label="减少宽度倍率">−</button>
              <input id="num_scale_w" class="num-input" type="text" inputmode="decimal" value="1.00" />
              <span class="num-unit">×</span>
              <button class="step-btn" type="button" data-dir="1" aria-label="增加宽度倍率">+</button>
            </div>
          </div>
          <div class="field-error"></div>
        </div>

        <div class="tuner-field" data-key="roi_height_scale" data-min="0.40" data-max="3.00" data-step="0.05" data-dec="2">
          <div class="tuner-field-top">
            <label class="tuner-label" for="num_scale_h">高度倍率</label>
            <span class="tuner-range-hint">0.40× ~ 3.00×</span>
          </div>
          <div class="tuner-control-row">
            <input id="rng_scale_h" class="slider" type="range" min="0.40" max="3.00" step="0.05" value="1" />
            <div class="num-stepper">
              <button class="step-btn" type="button" data-dir="-1" aria-label="减少高度倍率">−</button>
              <input id="num_scale_h" class="num-input" type="text" inputmode="decimal" value="1.00" />
              <span class="num-unit">×</span>
              <button class="step-btn" type="button" data-dir="1" aria-label="增加高度倍率">+</button>
            </div>
          </div>
          <div class="field-error"></div>
        </div>
      </div>

      <!-- 模式 B：当前窗口客户区像素微调 -->
      <div id="tunerPixelGrid" class="tuner-grid" style="display:none;">
        <div class="tuner-field" data-px="rel_x">
          <div class="tuner-field-top">
            <label class="tuner-label" for="num_px_x">左边距 X（相对游戏画面）</label>
            <span id="hint_px_x" class="tuner-range-hint">4 ~ 1800 px</span>
          </div>
          <div class="tuner-control-row">
            <input id="rng_px_x" class="slider" type="range" min="4" max="1800" step="1" value="212" />
            <div class="num-stepper">
              <button class="step-btn" type="button" data-dir="-1" aria-label="减少左边距">−</button>
              <input id="num_px_x" class="num-input" type="text" inputmode="numeric" value="212" />
              <span class="num-unit">px</span>
              <button class="step-btn" type="button" data-dir="1" aria-label="增加左边距">+</button>
            </div>
          </div>
          <div class="field-error"></div>
        </div>

        <div class="tuner-field" data-px="rel_y">
          <div class="tuner-field-top">
            <label class="tuner-label" for="num_px_y">顶边距 Y（相对游戏画面）</label>
            <span id="hint_px_y" class="tuner-range-hint">2 ~ 900 px</span>
          </div>
          <div class="tuner-control-row">
            <input id="rng_px_y" class="slider" type="range" min="2" max="900" step="1" value="128" />
            <div class="num-stepper">
              <button class="step-btn" type="button" data-dir="-1" aria-label="减少顶边距">−</button>
              <input id="num_px_y" class="num-input" type="text" inputmode="numeric" value="128" />
              <span class="num-unit">px</span>
              <button class="step-btn" type="button" data-dir="1" aria-label="增加顶边距">+</button>
            </div>
          </div>
          <div class="field-error"></div>
        </div>

        <div class="tuner-field" data-px="roi_w">
          <div class="tuner-field-top">
            <label class="tuner-label" for="num_px_w">检测框宽度 W</label>
            <span id="hint_px_w" class="tuner-range-hint">120 ~ 1900 px</span>
          </div>
          <div class="tuner-control-row">
            <input id="rng_px_w" class="slider" type="range" min="120" max="1900" step="2" value="1496" />
            <div class="num-stepper">
              <button class="step-btn" type="button" data-dir="-1" aria-label="减少宽度">−</button>
              <input id="num_px_w" class="num-input" type="text" inputmode="numeric" value="1496" />
              <span class="num-unit">px</span>
              <button class="step-btn" type="button" data-dir="1" aria-label="增加宽度">+</button>
            </div>
          </div>
          <div class="field-error"></div>
        </div>

        <div class="tuner-field" data-px="roi_h">
          <div class="tuner-field-top">
            <label class="tuner-label" for="num_px_h">检测框高度 H</label>
            <span id="hint_px_h" class="tuner-range-hint">20 ~ 400 px</span>
          </div>
          <div class="tuner-control-row">
            <input id="rng_px_h" class="slider" type="range" min="20" max="400" step="1" value="80" />
            <div class="num-stepper">
              <button class="step-btn" type="button" data-dir="-1" aria-label="减少高度">−</button>
              <input id="num_px_h" class="num-input" type="text" inputmode="numeric" value="80" />
              <span class="num-unit">px</span>
              <button class="step-btn" type="button" data-dir="1" aria-label="增加高度">+</button>
            </div>
          </div>
          <div class="field-error"></div>
        </div>
      </div>

      <div class="tuner-foot">
        <span id="tunerLiveSummary">当前换算区域：相对画面 X=212, Y=128 · 尺寸 1496×80 px（自动按比例适配任意分辨率）</span>
        <span>技巧：在数字框内直接输入后按 Enter 立即生效，按 ↑/↓ 微调（Shift+↑/↓ 10倍步进）</span>
      </div>
    </div>
  </section>

  <!-- 3. 中部双列 Bento 设置区 -->
  <div class="bento-two-col">
    <!-- 左卡：提醒关键词与检测参数 -->
    <section class="card">
      <div class="card-head">
        <h2 class="card-title">
          <span class="card-title-icon" aria-hidden="true">
            <svg class="icon" viewBox="0 0 24 24"><path d="M20.59 13.41l-7.17 7.17a2 2 0 0 1-2.83 0L2 12V2h10l8.59 8.59a2 2 0 0 1 0 2.82z"/><line x1="7" y1="7" x2="7.01" y2="7"/></svg>
          </span>
          提醒关键词与灵敏度
        </h2>
        <button id="btnResetKw" class="btn btn-sm" type="button">恢复默认词</button>
      </div>

      <div id="chipsBox" class="chips-box" aria-label="当前生效的提醒关键词"></div>

      <div class="input-row">
        <input id="kwInput" class="text-input" type="text" placeholder="输入关键词后回车添加（例如：已满、拥挤）" />
        <button id="btnAddKw" class="btn btn-primary btn-sm" type="button" style="height:34px;padding:0 13px;">
          <svg class="icon icon-sm" viewBox="0 0 24 24"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>
          添加
        </button>
      </div>

      <div class="setting-row">
        <span class="setting-label">画面检测灵敏度</span>
        <div id="sensGroup" class="segmented" role="radiogroup" aria-label="检测灵敏度">
          <button class="seg-btn" type="button" data-sens="low">保守</button>
          <button class="seg-btn active" type="button" data-sens="normal">标准 (推荐)</button>
          <button class="seg-btn" type="button" data-sens="high">灵敏</button>
        </div>
      </div>

      <div class="setting-row">
        <label class="setting-label" for="selCooldown">连续响铃冷却</label>
        <select id="selCooldown" class="select-input">
          <option value="0">每次新横幅都响 (0秒)</option>
          <option value="3">3 秒内不重复响铃</option>
          <option value="5">5 秒内不重复响铃</option>
          <option value="10">10 秒内不重复响铃</option>
        </select>
      </div>
    </section>

    <!-- 右卡：声音、置顶迷你小窗与截图管理 -->
    <section class="card">
      <div class="card-head">
        <h2 class="card-title">
          <span class="card-title-icon" aria-hidden="true">
            <svg class="icon" viewBox="0 0 24 24"><path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/></svg>
          </span>
          提示音、迷你悬浮窗与截图
        </h2>
      </div>

      <div class="setting-row">
        <label class="setting-label" for="rngVol">提示音音量</label>
        <div class="vol-group">
          <input id="rngVol" class="slider" type="range" min="0" max="100" step="1" value="85" />
          <span id="volVal" class="vol-num">85%</span>
        </div>
      </div>

      <div class="setting-row">
        <span class="setting-label">提醒铃声</span>
        <span id="wavName" class="wav-name">内置清亮三连音</span>
        <button id="btnChooseWav" class="btn btn-sm" type="button">更换 WAV</button>
        <button id="btnResetWav" class="btn btn-sm" type="button">内置</button>
      </div>

      <div class="setting-row">
        <label class="switch-wrap" style="color:var(--text-primary);font-weight:600;">
          <input id="chkOverlay" class="switch-input" type="checkbox" checked />
          <span class="switch-track"></span>
          <span>游戏角落置顶迷你小窗（穿透）</span>
        </label>
        <button id="btnUnlockOverlay" class="btn btn-sm" type="button">
          <svg class="icon icon-sm" viewBox="0 0 24 24"><polyline points="5 9 2 12 5 15"/><polyline points="9 5 12 2 15 5"/><polyline points="15 19 12 22 9 19"/><polyline points="19 9 22 12 19 15"/><line x1="2" y1="12" x2="22" y2="12"/><line x1="12" y1="2" x2="12" y2="22"/></svg>
          <span id="unlockLabel">解锁挪位置</span>
        </button>
      </div>

      <div class="setting-row">
        <label class="setting-label" for="selSaveMode">截图策略</label>
        <select id="selSaveMode" class="select-input" style="flex:1;min-width:0;">
          <option value="alert_only">仅存提醒截图 (留最近50条)</option>
          <option value="all_ocr">存全部识别截图 (排查用)</option>
          <option value="none">不写硬盘文件 (仅内存预览)</option>
        </select>
        <button id="btnOpenEvents" class="btn btn-sm" type="button">目录</button>
        <button id="btnClearEvents" class="btn btn-sm" type="button">清空</button>
      </div>
    </section>
  </div>

  <!-- 4. 底部 Bento 卡片：触发历史与实时日志 -->
  <section class="card">
    <div class="tabs-head">
      <div class="segmented" role="tablist">
        <button id="tabHistBtn" class="seg-btn active" type="button" data-tab="hist">触发提醒记录 (<span id="histCount">0</span>)</button>
        <button id="tabLogBtn" class="seg-btn" type="button" data-tab="logs">实时运行日志</button>
      </div>
      <span id="tabRightHint" style="font-size:12px;color:var(--text-muted);">单击记录在下方回看抓拍图，双击打开原图</span>
    </div>

    <div id="paneHist" class="tab-pane active">
      <div class="table-wrap">
        <table class="hist-table">
          <thead>
            <tr>
              <th style="width:92px;">时间</th>
              <th style="width:128px;">命中关键词</th>
              <th style="width:82px;">轮次</th>
              <th>识别文字内容</th>
            </tr>
          </thead>
          <tbody id="histBody">
            <tr><td colspan="4" class="empty-state">本次运行尚未触发警告提醒</td></tr>
          </tbody>
        </table>
      </div>
      <div class="hist-snap-bar">
        <img id="histSnapImg" alt="历史触发抓拍图" />
        <span id="histSnapEmpty" class="preview-placeholder" style="font-size:12px;">单击上方提醒记录可在此回看当时的顶部横幅抓拍画面</span>
        <span id="histSnapBadge" class="preview-badge"></span>
      </div>
    </div>

    <div id="paneLogs" class="tab-pane">
      <div id="logConsole" class="log-console selectable"></div>
    </div>
  </section>
</div>

<div id="toast" class="toast" role="status" aria-live="polite"></div>

<script>
(() => {
  const $ = (id) => document.getElementById(id);

  let latestState = null;
  let tunerMode = 'ratio';
  let selectedHistIdx = 0;
  let lastPreviewSeq = -1;
  let lastAlertCount = -1;
  let lastLogCount = -1;
  let toastTimer = null;
  let isShuttingDown = false;

  const ICONS = {
    monitoring: '<svg class="icon icon-lg" viewBox="0 0 24 24"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg>',
    alerting: '<svg class="icon icon-lg" viewBox="0 0 24 24"><path d="M18 8A6 6 0 0 0 6 8c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/></svg>',
    paused_bg: '<svg class="icon icon-lg" viewBox="0 0 24 24"><rect x="6" y="4" width="4" height="16" rx="1"/><rect x="14" y="4" width="4" height="16" rx="1"/></svg>',
    paused_manual: '<svg class="icon icon-lg" viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><rect x="9" y="9" width="6" height="6" rx="1"/></svg>',
    waiting: '<svg class="icon icon-lg" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>',
    pause: '<rect x="6" y="4" width="4" height="16" rx="1"/><rect x="14" y="4" width="4" height="16" rx="1"/>',
    play: '<polygon points="6 4 20 12 6 20 6 4"/>'
  };

  function showToast(msg) {
    const el = $('toast');
    el.textContent = msg;
    el.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove('show'), 2200);
  }

  async function postAction(action, payload = {}) {
    try {
      const resp = await fetch('/api/action', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action, ...payload })
      });
      const data = await resp.json();
      if (data && data.message) showToast(data.message);
      await pollState();
      return data;
    } catch (err) {
      return null;
    }
  }

  // ---- 顶部按钮与基础控件 ----
  $('btnTestSound').addEventListener('click', () => postAction('test_sound'));
  $('btnTogglePause').addEventListener('click', () => postAction('toggle_pause'));
  $('btnFlashAim').addEventListener('click', () => postAction('flash_aim'));
  $('chkPinAim').addEventListener('change', (e) => postAction('set_pin_aim', { pinned: e.target.checked }));

  $('btnToggleTuner').addEventListener('click', () => {
    const panel = $('tunerPanel');
    const isOpen = panel.classList.toggle('open');
    $('btnToggleTuner').setAttribute('aria-expanded', String(isOpen));
    $('tunerBtnLabel').textContent = isOpen ? '收起区域微调' : '展开区域微调';
  });

  // ---- 比例 / 像素模式切换 ----
  function switchTunerMode(mode) {
    tunerMode = mode;
    $('modeRatioBtn').classList.toggle('active', mode === 'ratio');
    $('modePixelBtn').classList.toggle('active', mode === 'pixel');
    $('tunerRatioGrid').style.display = mode === 'ratio' ? 'grid' : 'none';
    $('tunerPixelGrid').style.display = mode === 'pixel' ? 'grid' : 'none';
    if (latestState) syncTunerInputs(latestState, true);
  }
  $('modeRatioBtn').addEventListener('click', () => switchTunerMode('ratio'));
  $('modePixelBtn').addEventListener('click', () => switchTunerMode('pixel'));
  $('btnResetRoi').addEventListener('click', () => {
    clearAllFieldErrors();
    postAction('reset_roi');
  });

  function setFieldError(fieldEl, msg) {
    const stepper = fieldEl.querySelector('.num-stepper');
    const errEl = fieldEl.querySelector('.field-error');
    if (msg) {
      stepper.classList.add('invalid');
      errEl.textContent = msg;
      errEl.classList.add('show');
    } else {
      stepper.classList.remove('invalid');
      errEl.textContent = '';
      errEl.classList.remove('show');
    }
  }

  function clearAllFieldErrors() {
    document.querySelectorAll('.tuner-field').forEach((f) => setFieldError(f, ''));
  }

  // ---- 比例微调四项双向绑定（滑条 + 直接输入数字 + ±步进 + 键盘↑↓） ----
  document.querySelectorAll('#tunerRatioGrid .tuner-field').forEach((field) => {
    const key = field.dataset.key;
    const min = parseFloat(field.dataset.min);
    const max = parseFloat(field.dataset.max);
    const step = parseFloat(field.dataset.step);
    const dec = parseInt(field.dataset.dec, 10);
    const rng = field.querySelector('input[type="range"]');
    const num = field.querySelector('.num-input');

    const commitRatio = (val, showAim = true) => {
      const clamped = Math.max(min, Math.min(max, val));
      const fixed = Number(clamped.toFixed(dec));
      rng.value = String(fixed);
      num.value = fixed.toFixed(dec);
      setFieldError(field, '');
      postAction('set_roi_ratio', { [key]: fixed, preview_aim: showAim });
    };

    rng.addEventListener('input', () => {
      const v = parseFloat(rng.value);
      num.value = v.toFixed(dec);
      setFieldError(field, '');
      postAction('set_roi_ratio', { [key]: v, preview_aim: true });
    });

    const validateAndCommitInput = () => {
      const raw = num.value.trim();
      const v = Number(raw);
      if (raw === '' || Number.isNaN(v)) {
        setFieldError(field, `请输入有效数字（${min} ~ ${max}）`);
        return;
      }
      if (v < min || v > max) {
        setFieldError(field, `数值需在 ${min} ~ ${max} 之间`);
        return;
      }
      commitRatio(v, true);
    };

    num.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        validateAndCommitInput();
      } else if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
        e.preventDefault();
        const cur = Number(num.value);
        const base = Number.isNaN(cur) ? parseFloat(rng.value) : cur;
        const delta = (e.key === 'ArrowUp' ? 1 : -1) * step * (e.shiftKey ? 10 : 1);
        commitRatio(base + delta, true);
      }
    });
    num.addEventListener('blur', validateAndCommitInput);

    field.querySelectorAll('.step-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        const dir = parseInt(btn.dataset.dir, 10);
        const cur = Number(num.value);
        const base = Number.isNaN(cur) ? parseFloat(rng.value) : cur;
        commitRatio(base + dir * step, true);
      });
    });
  });

  // ---- 像素微调四项双向绑定（当前窗口 X / Y / W / H） ----
  function getPixelBounds() {
    const refW = (latestState && latestState.pixel_roi && latestState.pixel_roi.ref_w) ? latestState.pixel_roi.ref_w : 1920;
    const refH = (latestState && latestState.pixel_roi && latestState.pixel_roi.ref_h) ? latestState.pixel_roi.ref_h : 1080;
    return {
      rel_x: { min: 4, max: Math.max(20, refW - 84), step: 2 },
      rel_y: { min: 2, max: Math.max(20, refH - 22), step: 1 },
      roi_w: { min: 80, max: Math.max(120, refW - 8), step: 4 },
      roi_h: { min: 16, max: Math.max(40, Math.floor(refH / 2)), step: 2 },
    };
  }

  function readAllPixelValues(overrideKey, overrideVal) {
    const vals = {
      rel_x: Math.round(Number($('num_px_x').value) || 0),
      rel_y: Math.round(Number($('num_px_y').value) || 0),
      roi_w: Math.round(Number($('num_px_w').value) || 120),
      roi_h: Math.round(Number($('num_px_h').value) || 24),
    };
    if (overrideKey !== undefined) vals[overrideKey] = Math.round(overrideVal);
    return vals;
  }

  document.querySelectorAll('#tunerPixelGrid .tuner-field').forEach((field) => {
    const pxKey = field.dataset.px;
    const rng = field.querySelector('input[type="range"]');
    const num = field.querySelector('.num-input');

    const commitPixel = (val) => {
      const b = getPixelBounds()[pxKey];
      const clamped = Math.round(Math.max(b.min, Math.min(b.max, val)));
      rng.value = String(clamped);
      num.value = String(clamped);
      setFieldError(field, '');
      const payload = readAllPixelValues(pxKey, clamped);
      postAction('set_roi_pixels', { ...payload, preview_aim: true });
    };

    rng.addEventListener('input', () => {
      const v = parseInt(rng.value, 10);
      num.value = String(v);
      setFieldError(field, '');
      const payload = readAllPixelValues(pxKey, v);
      postAction('set_roi_pixels', { ...payload, preview_aim: true });
    });

    const validateAndCommitPx = () => {
      const b = getPixelBounds()[pxKey];
      const raw = num.value.trim();
      const v = Number(raw);
      if (raw === '' || Number.isNaN(v)) {
        setFieldError(field, `请输入整数像素（${b.min} ~ ${b.max}）`);
        return;
      }
      if (v < b.min || v > b.max) {
        setFieldError(field, `像素范围需在 ${b.min} ~ ${b.max} px`);
        return;
      }
      commitPixel(v);
    };

    num.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        validateAndCommitPx();
      } else if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
        e.preventDefault();
        const cur = Number(num.value);
        const base = Number.isNaN(cur) ? parseInt(rng.value, 10) : cur;
        const delta = (e.key === 'ArrowUp' ? 1 : -1) * (e.shiftKey ? 10 : 1);
        commitPixel(base + delta);
      }
    });
    num.addEventListener('blur', validateAndCommitPx);

    field.querySelectorAll('.step-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        const dir = parseInt(btn.dataset.dir, 10);
        const cur = Number(num.value);
        const base = Number.isNaN(cur) ? parseInt(rng.value, 10) : cur;
        commitPixel(base + dir * 2);
      });
    });
  });

  // ---- 关键词、灵敏度、声音与悬浮窗设置 ----
  const addKw = () => {
    const val = $('kwInput').value.trim();
    if (!val) return;
    $('kwInput').value = '';
    postAction('add_keyword', { keyword: val });
  };
  $('btnAddKw').addEventListener('click', addKw);
  $('kwInput').addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); addKw(); } });
  $('btnResetKw').addEventListener('click', () => postAction('reset_keywords'));

  $('sensGroup').querySelectorAll('.seg-btn').forEach((btn) => {
    btn.addEventListener('click', () => postAction('set_sensitivity', { sensitivity: btn.dataset.sens }));
  });
  $('selCooldown').addEventListener('change', (e) => postAction('set_cooldown', { seconds: parseFloat(e.target.value) }));

  $('rngVol').addEventListener('input', (e) => {
    $('volVal').textContent = `${e.target.value}%`;
  });
  $('rngVol').addEventListener('change', (e) => postAction('set_volume', { volume: parseInt(e.target.value, 10) }));
  $('btnChooseWav').addEventListener('click', () => postAction('choose_wav'));
  $('btnResetWav').addEventListener('click', () => postAction('reset_wav'));

  $('chkOverlay').addEventListener('change', (e) => postAction('set_overlay_enabled', { enabled: e.target.checked }));
  $('btnUnlockOverlay').addEventListener('click', () => postAction('toggle_overlay_unlock'));

  $('selSaveMode').addEventListener('change', (e) => postAction('set_save_mode', { save_mode: e.target.value }));
  $('btnOpenEvents').addEventListener('click', () => postAction('open_events_dir'));
  $('btnClearEvents').addEventListener('click', () => {
    if (confirm('确定要清空 events 目录下的全部历史抓拍截图吗？')) {
      postAction('clear_events_dir');
    }
  });

  // ---- 底部双标签切换 ----
  function switchBottomTab(tab) {
    $('tabHistBtn').classList.toggle('active', tab === 'hist');
    $('tabLogBtn').classList.toggle('active', tab === 'logs');
    $('paneHist').classList.toggle('active', tab === 'hist');
    $('paneLogs').classList.toggle('active', tab === 'logs');
    $('tabRightHint').textContent = tab === 'hist'
      ? '单击记录在下方回看抓拍图，双击打开原图'
      : '日志文件自动写入 logs\\roco_notify.log';
  }
  $('tabHistBtn').addEventListener('click', () => switchBottomTab('hist'));
  $('tabLogBtn').addEventListener('click', () => switchBottomTab('logs'));

  // ---- 同步引擎状态与界面渲染（不打断正在输入的数字框） ----
  function syncTunerInputs(data, force = false) {
    const cfg = data.config;
    const px = data.pixel_roi;
    const activeEl = document.activeElement;

    const ratioPairs = [
      ['rng_off_x', 'num_off_x', cfg.roi_offset_x_pct, 2],
      ['rng_off_y', 'num_off_y', cfg.roi_offset_y_pct, 2],
      ['rng_scale_w', 'num_scale_w', cfg.roi_width_scale, 2],
      ['rng_scale_h', 'num_scale_h', cfg.roi_height_scale, 2],
    ];
    ratioPairs.forEach(([rId, nId, val, dec]) => {
      const rEl = $(rId);
      const nEl = $(nId);
      if (force || (activeEl !== rEl && activeEl !== nEl)) {
        rEl.value = String(val);
        nEl.value = Number(val).toFixed(dec);
      }
    });

    if (px) {
      const b = getPixelBounds();
      const pxPairs = [
        ['rng_px_x', 'num_px_x', 'hint_px_x', px.rel_x, b.rel_x],
        ['rng_px_y', 'num_px_y', 'hint_px_y', px.rel_y, b.rel_y],
        ['rng_px_w', 'num_px_w', 'hint_px_w', px.roi_w, b.roi_w],
        ['rng_px_h', 'num_px_h', 'hint_px_h', px.roi_h, b.roi_h],
      ];
      pxPairs.forEach(([rId, nId, hId, val, bound]) => {
        const rEl = $(rId);
        const nEl = $(nId);
        rEl.min = String(bound.min);
        rEl.max = String(bound.max);
        $(hId).textContent = `${bound.min} ~ ${bound.max} px`;
        if (force || (activeEl !== rEl && activeEl !== nEl)) {
          rEl.value = String(val);
          nEl.value = String(val);
        }
      });
      const srcNote = px.is_live
        ? `当前游戏画面 ${px.ref_w}×${px.ref_h}`
        : `未开游戏，按标准 ${px.ref_w}×${px.ref_h} 预览换算`;
      $('tunerLiveSummary').textContent = `${srcNote} → 相对画面 X=${px.rel_x}, Y=${px.rel_y} · 尺寸 ${px.roi_w}×${px.roi_h} px（自适应比例保存）`;
    }
  }

  function renderKeywords(kws) {
    const box = $('chipsBox');
    const sig = kws.join('\u0001');
    if (box.dataset.sig === sig) return;
    box.dataset.sig = sig;
    box.innerHTML = '';
    kws.forEach((kw) => {
      const chip = document.createElement('span');
      chip.className = 'chip';
      const txt = document.createElement('span');
      txt.textContent = kw;
      const btn = document.createElement('button');
      btn.className = 'chip-del';
      btn.type = 'button';
      btn.title = `删除关键词“${kw}”`;
      btn.setAttribute('aria-label', `删除关键词 ${kw}`);
      btn.innerHTML = '<svg class="icon icon-sm" viewBox="0 0 24 24"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>';
      btn.addEventListener('click', () => postAction('remove_keyword', { keyword: kw }));
      chip.appendChild(txt);
      chip.appendChild(btn);
      box.appendChild(chip);
    });
  }

  function renderHistory(history) {
    $('histCount').textContent = String(history.length);
    const tbody = $('histBody');
    if (!history.length) {
      tbody.innerHTML = '<tr><td colspan="4" class="empty-state">本次运行尚未触发警告提醒</td></tr>';
      $('histSnapImg').style.display = 'none';
      $('histSnapEmpty').style.display = 'inline-flex';
      $('histSnapBadge').style.display = 'none';
      return;
    }
    tbody.innerHTML = '';
    history.forEach((rec, idx) => {
      const tr = document.createElement('tr');
      if (idx === selectedHistIdx) tr.classList.add('selected');
      tr.innerHTML = `
        <td style="font-variant-numeric:tabular-nums;color:var(--text-secondary);">${rec.timestamp}</td>
        <td><span class="kw-tag">${rec.keywords.join(' / ')}</span></td>
        <td style="color:var(--text-secondary);">第 ${rec.attempt} 轮</td>
        <td class="selectable">${rec.text.replace(/</g, '&lt;')}</td>
      `;
      tr.addEventListener('click', () => {
        selectedHistIdx = idx;
        renderHistory(history);
        showHistorySnap(idx, rec);
      });
      tr.addEventListener('dblclick', () => postAction('open_history_image', { index: idx }));
      tbody.appendChild(tr);
    });
    const curIdx = Math.min(selectedHistIdx, history.length - 1);
    showHistorySnap(curIdx, history[curIdx]);
  }

  function showHistorySnap(idx, rec) {
    if (!rec || !rec.has_preview) return;
    const img = $('histSnapImg');
    img.src = `/api/history/${idx}.jpg?ts=${encodeURIComponent(rec.timestamp)}_${lastAlertCount}`;
    img.style.display = 'block';
    $('histSnapEmpty').style.display = 'none';
    const badge = $('histSnapBadge');
    badge.textContent = `[${rec.timestamp}] 命中：${rec.keywords.join(' / ')}`;
    badge.style.display = 'block';
  }

  function renderLogs(logs) {
    const box = $('logConsole');
    const atBottom = (box.scrollHeight - box.scrollTop - box.clientHeight) < 32;
    box.innerHTML = '';
    logs.forEach((line) => {
      const div = document.createElement('div');
      let cls = 'log-line';
      if (line.includes('[提醒')) cls += ' alert';
      else if (line.includes('[监测中]') || line.includes('已自动适配') || line.includes('就绪')) cls += ' ok';
      else if (line.includes('[错误') || line.includes('[致命')) cls += ' err';
      else if (line.includes('[暂停]') || line.includes('[等待]') || line.includes('[忽略]')) cls += ' muted';
      div.className = cls;
      div.textContent = line;
      box.appendChild(div);
    });
    if (atBottom) box.scrollTop = box.scrollHeight;
  }

  function updateUI(data) {
    latestState = data;
    const st = data.status;
    const cfg = data.config;

    // 1. 顶部英雄状态条
    const hero = $('heroBar');
    hero.className = `hero-bar state-${st.state}`;
    const orb = $('statusOrb');
    const pill = $('alertCountPill');
    pill.textContent = `本次已提醒 ${st.alert_count} 次`;
    pill.className = 'status-pill' + (st.state === 'alerting' ? ' alert' : st.state === 'monitoring' ? ' live' : st.state === 'paused_manual' ? ' warn' : '');

    const cw = st.client_size[0], ch = st.client_size[1];
    const rw = st.roi[2] - st.roi[0], rh = st.roi[3] - st.roi[1];
    const resStr = cw > 0
      ? `游戏画面 ${cw}×${ch}（自动跟随） · 检测框 ${rw}×${rh} px`
      : '支持任意游戏窗口大小与无边框全屏自动识别';

    if (st.state === 'alerting') {
      orb.innerHTML = ICONS.alerting;
      $('heroTitle').textContent = `警告触发（命中：${st.last_alert_keywords.join(' / ')}）`;
      $('heroSub').textContent = `识别内容：“${st.last_alert_text}” · ${resStr}`;
    } else if (st.state === 'monitoring') {
      orb.innerHTML = ICONS.monitoring;
      $('heroTitle').textContent = '正在实时监测顶部通知';
      $('heroSub').textContent = `${resStr} · 切回首帧自动巡检防漏报已启用`;
    } else if (st.state === 'paused_bg') {
      orb.innerHTML = ICONS.paused_bg;
      $('heroTitle').textContent = '后台自动暂停（游戏不在前台）';
      $('heroSub').textContent = `切回《洛克王国：世界》后立即自动恢复并巡检 · ${resStr}`;
    } else if (st.state === 'paused_manual') {
      orb.innerHTML = ICONS.paused_manual;
      $('heroTitle').textContent = '已手动暂停监测';
      $('heroSub').textContent = '点击右侧“恢复监测”按钮重新开启监测';
    } else if (st.state === 'waiting_game') {
      orb.innerHTML = ICONS.waiting;
      $('heroTitle').textContent = '等待《洛克王国：世界》启动…';
      $('heroSub').textContent = '支持先开助手后开游戏，游戏窗口进入前台后将自动开始监测';
    } else {
      orb.innerHTML = ICONS.waiting;
      $('heroTitle').textContent = st.state_label || '初始化中…';
      $('heroSub').textContent = resStr;
    }

    // 暂停按钮状态
    const isManualPaused = Boolean(data.manual_paused);
    $('pauseIcon').innerHTML = isManualPaused ? ICONS.play : ICONS.pause;
    $('pauseText').textContent = isManualPaused ? '恢复监测' : '暂停监测';
    $('btnTogglePause').className = isManualPaused ? 'btn btn-primary' : 'btn';

    // 2. 实时画面预览与指标
    if (data.preview_seq > 0 && data.preview_seq !== lastPreviewSeq) {
      lastPreviewSeq = data.preview_seq;
      const img = $('livePreviewImg');
      img.src = `/api/preview.jpg?seq=${data.preview_seq}`;
      img.style.display = 'block';
      $('livePreviewEmpty').style.display = 'none';
    }
    const badge = $('livePreviewBadge');
    if (st.state === 'paused_bg' && lastPreviewSeq > 0) {
      badge.textContent = '后台暂停（保留切出前最后一帧）';
      badge.style.display = 'block';
    } else {
      badge.style.display = 'none';
    }

    $('mPhase').textContent = st.phase;
    $('mMad').textContent = st.mad_anchor.toFixed(2);
    $('mFrac').textContent = `${(st.changed_frac * 100).toFixed(1)}%`;
    $('mPrev').textContent = st.mad_prev.toFixed(2);
    $('mOcr').textContent = st.last_ocr_text || '（暂无）';

    // 3. 同步设置项
    $('chkPinAim').checked = Boolean(data.aim_pinned);
    renderKeywords(cfg.keywords);
    $('sensGroup').querySelectorAll('.seg-btn').forEach((b) => {
      b.classList.toggle('active', b.dataset.sens === cfg.sensitivity);
    });
    if (document.activeElement !== $('selCooldown')) {
      $('selCooldown').value = String(Math.round(cfg.cooldown_seconds));
    }
    if (document.activeElement !== $('rngVol')) {
      $('rngVol').value = String(cfg.volume);
      $('volVal').textContent = `${cfg.volume}%`;
    }
    $('wavName').textContent = data.wav_display_name || '内置清亮三连音';
    $('chkOverlay').checked = Boolean(cfg.overlay_enabled);

    const unlocked = Boolean(data.overlay_unlocked);
    $('unlockLabel').textContent = unlocked ? '锁定小窗穿透' : '解锁挪位置';
    $('btnUnlockOverlay').className = unlocked ? 'btn btn-danger-solid btn-sm' : 'btn btn-sm';

    if (document.activeElement !== $('selSaveMode')) {
      $('selSaveMode').value = cfg.save_mode;
    }

    syncTunerInputs(data, false);

    // 4. 触发历史与实时日志
    if (st.alert_count !== lastAlertCount || (data.history.length > 0 && lastAlertCount === -1)) {
      lastAlertCount = st.alert_count;
      selectedHistIdx = 0;
      renderHistory(data.history);
    }
    if (data.log_seq !== lastLogCount) {
      lastLogCount = data.log_seq;
      renderLogs(data.logs);
    }
  }

  let isPolling = false;
  async function pollState() {
    if (isShuttingDown || isPolling) return;
    isPolling = true;
    const ctrl = new AbortController();
    const timer = setTimeout(() => ctrl.abort(), 3000);
    try {
      const resp = await fetch('/api/state', { cache: 'no-store', signal: ctrl.signal });
      if (!resp.ok) return;
      const data = await resp.json();
      updateUI(data);
    } catch (_e) {
      // 超时或后端已退出时静默跳过，下个周期自动恢复
    } finally {
      clearTimeout(timer);
      isPolling = false;
    }
  }

  // 切回主窗口或从后台恢复可见时立即刷新一次状态与画面
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && !isShuttingDown) {
      pollState();
    }
  });
  window.addEventListener('focus', () => {
    if (!isShuttingDown) pollState();
  });

  // 窗口关闭时立即通知后端干净退出
  window.addEventListener('pagehide', () => {
    isShuttingDown = true;
    try { navigator.sendBeacon('/api/shutdown', '{}'); } catch (_e) {}
  });
  window.addEventListener('beforeunload', () => {
    isShuttingDown = true;
    try { navigator.sendBeacon('/api/shutdown', '{}'); } catch (_e) {}
  });

  // 心跳与状态轮询
  setInterval(() => {
    if (!isShuttingDown) fetch('/api/heartbeat', { method: 'POST', keepalive: true }).catch(() => {});
  }, 1500);
  setInterval(pollState, 220);
  pollState();
})();
</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# 桌面 Web 控制器与本地 HTTP 微服务
# ---------------------------------------------------------------------------


class WebAppController:
    """桥接 MonitorEngine、NativeOverlayHost 与前端 HTTP API 的核心状态控制器。"""

    def __init__(
        self,
        config: AppConfig,
        debug: bool = False,
        no_focus_check: bool = False,
    ):
        self.config = config
        self.debug = debug
        self.no_focus_check = no_focus_check

        self._lock = threading.Lock()
        self._logs: deque[str] = deque(maxlen=260)
        self._log_seq = 0
        self._preview_seq = 0
        self._last_preview_id: int = 0
        self._preview_jpeg: bytes = b""
        self._aim_pinned = False
        self._overlay_unlocked = False
        self._client_connected = False
        self._last_heartbeat = time.monotonic()
        self._shutdown_requested = threading.Event()

        self.logger = Logger(echo=debug, callback=self._on_log_line)
        self.engine = MonitorEngine(
            config=self.config,
            logger=self.logger,
            no_focus_check=no_focus_check,
            debug=debug,
        )
        self.overlay_host: NativeOverlayHost | None = None

    def _on_log_line(self, line: str) -> None:
        with self._lock:
            self._logs.append(line)
            self._log_seq += 1

    def touch_heartbeat(self) -> None:
        with self._lock:
            self._client_connected = True
            self._last_heartbeat = time.monotonic()

    def request_shutdown(self) -> None:
        self._shutdown_requested.set()
        if self.overlay_host is not None:
            self.overlay_host.request_quit()

    def _compute_pixel_roi_info(self, st) -> dict[str, Any]:
        """返回当前游戏画面（或默认 1920×1080 基准）下的检测框相对像素坐标。"""
        roi_live, game = self.engine.compute_current_target_roi()
        if game is not None and roi_live is not None:
            cl, ct, cr, cb = game.client_rect
            ref_w, ref_h = cr - cl, cb - ct
            x1, y1, x2, y2 = roi_live
            return {
                "is_live": True,
                "ref_w": ref_w,
                "ref_h": ref_h,
                "rel_x": x1 - cl,
                "rel_y": y1 - ct,
                "roi_w": x2 - x1,
                "roi_h": y2 - y1,
            }
        ref_w, ref_h = 1920, 1080
        x1, y1, x2, y2 = compute_roi((0, 0, ref_w, ref_h), self.config.roi_adjust())
        return {
            "is_live": False,
            "ref_w": ref_w,
            "ref_h": ref_h,
            "rel_x": x1,
            "rel_y": y1,
            "roi_w": x2 - x1,
            "roi_h": y2 - y1,
        }

    def get_preview_jpeg(self) -> bytes:
        st = self.engine.get_status()
        if st.preview_rgb and st.preview_w > 0 and st.preview_h > 0:
            raw_id = id(st.preview_rgb)
            with self._lock:
                if raw_id == self._last_preview_id and self._preview_jpeg:
                    return self._preview_jpeg
            try:
                img = Image.frombytes("RGB", (st.preview_w, st.preview_h), st.preview_rgb)
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=86)
                jpg = buf.getvalue()
                with self._lock:
                    self._last_preview_id = raw_id
                    self._preview_jpeg = jpg
                    self._preview_seq += 1
                return jpg
            except Exception:
                pass
        with self._lock:
            return self._preview_jpeg

    def get_history_jpeg(self, idx: int) -> bytes:
        records = self.engine.get_history()
        if 0 <= idx < len(records):
            rec = records[idx]
            if rec.rgb_preview and rec.preview_w > 0 and rec.preview_h > 0:
                try:
                    img = Image.frombytes("RGB", (rec.preview_w, rec.preview_h), rec.rgb_preview)
                    buf = io.BytesIO()
                    img.save(buf, format="JPEG", quality=88)
                    return buf.getvalue()
                except Exception:
                    pass
        return b""

    def build_state_payload(self) -> dict[str, Any]:
        self.touch_heartbeat()
        st = self.engine.get_status()
        if st.preview_rgb and id(st.preview_rgb) != self._last_preview_id:
            self.get_preview_jpeg()

        records = self.engine.get_history()
        hist_list = [
            {
                "timestamp": r.timestamp,
                "keywords": list(r.keywords),
                "text": r.text,
                "attempt": r.attempt,
                "has_preview": bool(r.rgb_preview),
                "has_file": bool(r.trigger_path and Path(r.trigger_path).is_file()),
            }
            for r in records
        ]

        wav_path = self.config.custom_wav_path
        wav_name = Path(wav_path).name if (wav_path and Path(wav_path).is_file()) else "内置清亮三连音"

        with self._lock:
            logs_copy = list(self._logs)
            log_seq = self._log_seq
            preview_seq = self._preview_seq
            aim_pinned = self._aim_pinned
            ov_unlocked = self._overlay_unlocked

        return {
            "status": {
                "state": st.state,
                "state_label": st.state_label,
                "game_title": st.game_title,
                "client_size": list(st.client_size),
                "roi": list(st.roi),
                "phase": st.phase,
                "mad_anchor": st.mad_anchor,
                "changed_frac": st.changed_frac,
                "mad_prev": st.mad_prev,
                "alert_count": st.alert_count,
                "last_ocr_text": st.last_ocr_text,
                "last_alert_keywords": list(st.last_alert_keywords),
                "last_alert_text": st.last_alert_text,
            },
            "config": {
                "keywords": list(self.config.keywords),
                "sensitivity": self.config.sensitivity,
                "volume": self.config.volume,
                "cooldown_seconds": self.config.cooldown_seconds,
                "roi_offset_x_pct": self.config.roi_offset_x_pct,
                "roi_offset_y_pct": self.config.roi_offset_y_pct,
                "roi_width_scale": self.config.roi_width_scale,
                "roi_height_scale": self.config.roi_height_scale,
                "overlay_enabled": self.config.overlay_enabled,
                "save_mode": self.config.save_mode,
            },
            "pixel_roi": self._compute_pixel_roi_info(st),
            "manual_paused": self.engine.is_manual_paused(),
            "aim_pinned": aim_pinned,
            "overlay_unlocked": ov_unlocked,
            "wav_display_name": wav_name,
            "preview_seq": preview_seq,
            "history": hist_list,
            "logs": logs_copy,
            "log_seq": log_seq,
        }

    def handle_action(self, body: dict[str, Any]) -> dict[str, Any]:
        action = str(body.get("action", ""))
        host = self.overlay_host

        if action == "test_sound":
            self.engine.test_sound()
            return {"ok": True}

        if action == "toggle_pause":
            paused = not self.engine.is_manual_paused()
            self.engine.set_manual_paused(paused)
            return {"ok": True, "message": "已暂停监测" if paused else "已恢复监测"}

        if action == "flash_aim":
            roi, _ = self.engine.compute_current_target_roi()
            if roi is None:
                return {"ok": False, "message": "未检测到可见的游戏窗口，请先打开《洛克王国：世界》"}
            if host:
                host.dispatch("flash_aim", {"roi": roi, "duration_ms": 3000})
            return {"ok": True, "message": "已在游戏窗口对应位置闪现红框（3秒）"}

        if action == "set_pin_aim":
            pinned = bool(body.get("pinned", False))
            roi, _ = self.engine.compute_current_target_roi()
            if pinned and roi is None:
                with self._lock:
                    self._aim_pinned = False
                return {"ok": False, "message": "请先打开游戏窗口后再开启持续红框"}
            with self._lock:
                self._aim_pinned = pinned
            if host:
                host.dispatch("set_pin_aim", {"pinned": pinned, "roi": roi})
            return {"ok": True}

        if action == "set_roi_ratio":
            for key in ("roi_offset_x_pct", "roi_offset_y_pct", "roi_width_scale", "roi_height_scale"):
                if key in body:
                    setattr(self.config, key, float(body[key]))
            self.config.sanitize()
            self.config.save()
            self.engine.notify_config_changed(roi_changed=True)
            if body.get("preview_aim") and host:
                roi, _ = self.engine.compute_current_target_roi()
                if roi:
                    host.dispatch("flash_aim", {"roi": roi, "duration_ms": 2200})
            return {"ok": True}

        if action == "set_roi_pixels":
            st = self.engine.get_status()
            px_info = self._compute_pixel_roi_info(st)
            ref_size = (px_info["ref_w"], px_info["ref_h"])
            adj = roi_to_adjust(
                ref_size,
                float(body.get("rel_x", px_info["rel_x"])),
                float(body.get("rel_y", px_info["rel_y"])),
                float(body.get("roi_w", px_info["roi_w"])),
                float(body.get("roi_h", px_info["roi_h"])),
            )
            self.config.roi_offset_x_pct = adj.offset_x_pct
            self.config.roi_offset_y_pct = adj.offset_y_pct
            self.config.roi_width_scale = adj.width_scale
            self.config.roi_height_scale = adj.height_scale
            self.config.save()
            self.engine.notify_config_changed(roi_changed=True)
            if body.get("preview_aim") and host:
                roi, _ = self.engine.compute_current_target_roi()
                if roi:
                    host.dispatch("flash_aim", {"roi": roi, "duration_ms": 2200})
            return {"ok": True}

        if action == "reset_roi":
            self.config.roi_offset_x_pct = 0.0
            self.config.roi_offset_y_pct = 0.0
            self.config.roi_width_scale = 1.0
            self.config.roi_height_scale = 1.0
            self.config.save()
            self.engine.notify_config_changed(roi_changed=True)
            if host:
                roi, _ = self.engine.compute_current_target_roi()
                if roi:
                    host.dispatch("flash_aim", {"roi": roi, "duration_ms": 2000})
            return {"ok": True, "message": "已恢复默认自适应检测区域"}

        if action == "add_keyword":
            kw = str(body.get("keyword", "")).strip()
            if kw and kw not in self.config.keywords:
                self.config.keywords.append(kw)
                self.config.save()
                self.logger(f"[设置] 已添加关键词：“{kw}”")
                return {"ok": True, "message": f"已添加关键词“{kw}”"}
            return {"ok": True}

        if action == "remove_keyword":
            kw = str(body.get("keyword", "")).strip()
            if len(self.config.keywords) <= 1:
                return {"ok": False, "message": "至少需要保留 1 个提醒关键词"}
            if kw in self.config.keywords:
                self.config.keywords.remove(kw)
                self.config.save()
                self.logger(f"[设置] 已移除关键词：“{kw}”")
            return {"ok": True}

        if action == "reset_keywords":
            self.config.keywords = list(DEFAULT_KEYWORDS)
            self.config.save()
            self.logger(f"[设置] 已恢复默认关键词：{'、'.join(DEFAULT_KEYWORDS)}")
            return {"ok": True, "message": "已恢复默认关键词"}

        if action == "set_sensitivity":
            sens = str(body.get("sensitivity", "normal"))
            self.config.sensitivity = sens
            self.config.sanitize()
            self.config.save()
            self.engine.notify_config_changed()
            self.logger(f"[设置] 检测灵敏度已切换为：{self.config.sensitivity}")
            return {"ok": True}

        if action == "set_cooldown":
            self.config.cooldown_seconds = float(body.get("seconds", 0.0))
            self.config.sanitize()
            self.config.save()
            self.logger(f"[设置] 连续响铃冷却已设为：{self.config.cooldown_seconds:.0f} 秒")
            return {"ok": True}

        if action == "set_volume":
            self.config.volume = int(body.get("volume", 85))
            self.config.sanitize()
            self.config.save()
            return {"ok": True}

        if action == "choose_wav":
            if host is None:
                return {"ok": False, "message": "当前环境不支持文件选择器"}
            chosen = host.dispatch("choose_wav", {}, wait=True)
            if chosen:
                self.config.custom_wav_path = str(chosen)
                self.config.save()
                self.logger(f"[设置] 已更换自定义铃声：{chosen}")
                self.engine.test_sound()
                return {"ok": True, "message": f"已更换铃声：{Path(chosen).name}"}
            return {"ok": True}

        if action == "reset_wav":
            self.config.custom_wav_path = ""
            self.config.save()
            self.logger("[设置] 已恢复为内置清亮三连音。")
            return {"ok": True, "message": "已恢复内置清亮三连音"}

        if action == "set_overlay_enabled":
            enabled = bool(body.get("enabled", True))
            self.config.overlay_enabled = enabled
            self.config.save()
            if host:
                host.dispatch("set_overlay_enabled", {"enabled": enabled})
            return {"ok": True}

        if action == "toggle_overlay_unlock":
            with self._lock:
                self._overlay_unlocked = not self._overlay_unlocked
                unlocked = self._overlay_unlocked
            if unlocked and not self.config.overlay_enabled:
                self.config.overlay_enabled = True
                self.config.save()
                if host:
                    host.dispatch("set_overlay_enabled", {"enabled": True})
            if host:
                host.dispatch("set_overlay_unlocked", {"unlocked": unlocked})
            return {
                "ok": True,
                "message": "小窗已解锁：请用鼠标拖动到游戏顺眼角落，完成后点锁定" if unlocked else "小窗已恢复 100% 鼠标穿透并记住位置",
            }

        if action == "set_save_mode":
            self.config.save_mode = str(body.get("save_mode", "alert_only"))
            self.config.sanitize()
            self.config.save()
            self.logger(f"[设置] 截图保存策略已更新为：{self.config.save_mode}")
            return {"ok": True}

        if action == "open_events_dir":
            EVENT_DIR.mkdir(parents=True, exist_ok=True)
            try:
                os.startfile(str(EVENT_DIR))
            except Exception:
                pass
            return {"ok": True}

        if action == "clear_events_dir":
            if not EVENT_DIR.is_dir():
                return {"ok": True, "message": "截图目录当前为空"}
            files = [p for p in EVENT_DIR.iterdir() if p.is_file() and p.suffix.lower() in (".bmp", ".png")]
            prune_saved_events(0)
            for f in files:
                if f.exists():
                    try:
                        f.unlink()
                    except OSError:
                        pass
            self.logger(f"[清理] 已清空 events 目录（删除 {len(files)} 个文件）。")
            return {"ok": True, "message": f"已清空 {len(files)} 张历史截图"}

        if action == "open_history_image":
            idx = int(body.get("index", 0))
            records = self.engine.get_history()
            if 0 <= idx < len(records):
                p = records[idx].trigger_path
                if p and Path(p).is_file():
                    try:
                        os.startfile(p)
                        return {"ok": True}
                    except Exception:
                        pass
            return {"ok": False, "message": "该条记录无本地磁盘原图（可在下方缩略图预览）"}

        return {"ok": False, "message": f"未知操作：{action}"}


def _make_handler(controller: WebAppController):
    class RocoRequestHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args) -> None:
            return

        def _send_bytes(self, data: bytes, content_type: str, status: int = 200) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(data)
            except OSError:
                pass

        def _send_json(self, obj: dict[str, Any], status: int = 200) -> None:
            raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self._send_bytes(raw, "application/json; charset=utf-8", status=status)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            if path in ("/", "/index.html"):
                self._send_bytes(INDEX_HTML.encode("utf-8"), "text/html; charset=utf-8")
                return
            if path == "/api/state":
                self._send_json(controller.build_state_payload())
                return
            if path == "/api/preview.jpg":
                jpg = controller.get_preview_jpeg()
                if jpg:
                    self._send_bytes(jpg, "image/jpeg")
                else:
                    self.send_response(HTTPStatus.NO_CONTENT)
                    self.end_headers()
                return
            if path.startswith("/api/history/") and path.endswith(".jpg"):
                idx_str = path[len("/api/history/") : -len(".jpg")]
                try:
                    jpg = controller.get_history_jpeg(int(idx_str))
                except ValueError:
                    jpg = b""
                if jpg:
                    self._send_bytes(jpg, "image/jpeg")
                else:
                    self.send_response(HTTPStatus.NO_CONTENT)
                    self.end_headers()
                return
            self.send_error(HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path
            length = int(self.headers.get("Content-Length", "0") or "0")
            raw_body = self.rfile.read(length) if length > 0 else b"{}"
            if path == "/api/heartbeat":
                controller.touch_heartbeat()
                self._send_json({"ok": True})
                return
            if path == "/api/shutdown":
                self._send_json({"ok": True})
                threading.Thread(target=controller.request_shutdown, daemon=True).start()
                return
            if path == "/api/action":
                try:
                    body = json.loads(raw_body.decode("utf-8"))
                except Exception:
                    body = {}
                result = controller.handle_action(body if isinstance(body, dict) else {})
                self._send_json(result)
                return
            self.send_error(HTTPStatus.NOT_FOUND)

    return RocoRequestHandler


def _app_window_exists(title_keyword: str = "洛克王国：世界 · 顶部警告提醒助手") -> bool:
    """检查独立桌面主窗口是否依然存在（无论最小化或被全屏游戏遮挡，只要未关闭即返回 True）。"""
    if os.name != "nt":
        return True
    try:
        u32 = ctypes.WinDLL("user32", use_last_error=True)
        u32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        u32.GetWindowTextLengthW.restype = ctypes.c_int
        u32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        u32.GetWindowTextW.restype = ctypes.c_int
        u32.IsWindowVisible.argtypes = [wintypes.HWND]
        u32.IsWindowVisible.restype = wintypes.BOOL
        found = False
        proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def cb(hwnd: int, _lparam: int) -> bool:
            nonlocal found
            try:
                if not u32.IsWindowVisible(hwnd):
                    return True
                length = u32.GetWindowTextLengthW(hwnd)
                if length <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(length + 1)
                u32.GetWindowTextW(hwnd, buf, len(buf))
                if title_keyword in buf.value:
                    found = True
                    return False
            except Exception:
                pass
            return True

        u32.EnumWindows(proc_type(cb), 0)
        return found
    except Exception:
        return True


def launch_web_ui(
    config: AppConfig | None = None,
    debug: bool = False,
    no_focus_check: bool = False,
) -> int:
    """启动本地离线 HTTP 服务、Edge 独立桌面窗口与原生 Win32 穿透悬浮窗。"""
    browser_exe = find_app_browser()
    if not browser_exe:
        raise RuntimeError("未找到本机 Edge 或 Chrome 浏览器用于渲染独立应用窗口。")

    cfg = config if config is not None else AppConfig.load()
    controller = WebAppController(config=cfg, debug=debug, no_focus_check=no_focus_check)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(controller))
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/"

    http_thread = threading.Thread(target=server.serve_forever, name="RocoWebServer", daemon=True)
    http_thread.start()

    # 主线程初始化原生 Win32 穿透悬浮窗与红框瞄准层宿主
    overlay_host = NativeOverlayHost(controller.engine, cfg)
    controller.overlay_host = overlay_host
    controller.engine.start()

    # 以独立 App Profile 拉起无地址栏桌面应用窗口，并禁用后台遮挡/最小化节流，彻底防止切屏冻结
    profile_dir = LOG_DIR / ".app_profile"
    profile_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        browser_exe,
        f"--app={url}",
        f"--user-data-dir={profile_dir}",
        "--window-size=990,850",
        "--disable-extensions",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-timer-throttling",
        "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding",
        "--disable-features=CalculateNativeWinOcclusion",
    ]
    creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    browser_proc = subprocess.Popen(cmd, creationflags=creation_flags)

    # 生命周期守护线程：不再因 JS 心跳被浏览器节流而误杀后端！
    # 仅在以下情况才触发退出：
    #   1) 用户关闭窗口触发前端 /api/shutdown 信标（0.1 秒秒退）；
    #   2) 浏览器窗口已彻底消失（连续多次检测既无独立主进程也无对应主窗口，且无近期心跳）。
    def watchdog() -> None:
        started_at = time.monotonic()
        seen_window = False
        missing_streak = 0
        while not controller._shutdown_requested.is_set():
            time.sleep(0.8)
            now = time.monotonic()
            win_alive = _app_window_exists()
            if win_alive:
                seen_window = True
                missing_streak = 0
                continue

            proc_alive = browser_proc.poll() is None
            with controller._lock:
                connected = controller._client_connected
                hb_age = now - controller._last_heartbeat

            if (seen_window or connected) and not win_alive and not proc_alive and hb_age >= 2.5:
                missing_streak += 1
                if missing_streak >= 3:
                    controller.logger("[系统] 检测到主控制面板窗口已关闭，正在干净退出后台监测。")
                    controller.request_shutdown()
                    break
            elif not seen_window and not connected and not proc_alive and (now - started_at) >= 25.0:
                controller.request_shutdown()
                break
            else:
                missing_streak = 0

    threading.Thread(target=watchdog, name="RocoAppWatchdog", daemon=True).start()

    try:
        overlay_host.run_forever()
    finally:
        controller._shutdown_requested.set()
        try:
            cfg.save()
        except Exception:
            pass
        try:
            controller.engine.stop()
        except Exception:
            pass
        try:
            server.shutdown()
            server.server_close()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(launch_web_ui())
