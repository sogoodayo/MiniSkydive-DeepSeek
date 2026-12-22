# Modified in the MiniSkydive-DeepSeek fork on 2026-12-21 (localized UI, language selector, persistent text replies), 2026-12-22 (capture-visible overlay setting, dedicated drag handle, tabbed settings and conversation display options).
"""MiniSkydive Native Windows 10/11 Floating Companion & Click-Through Ink Overlay.

Zero Electron / zero heavy Qt dependency — runs directly on standard Python (`tkinter` + Win32 `ctypes` + `websockets` + `sounddevice`):
  - Full-screen click-through topmost overlay (`WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOPMOST`)
    for on-screen ink (`pen`, `marker`, `label`, `caption`, `clear`) with automatic smooth expiry
  - Draggable bottom-center dark floating bar (`Listening` / `Working` / `Paused`, Live Mic, Text bar, `Stop`)
  - Full `/v1/session` protocol client: 24 kHz live microphone streaming, change-gated screen streaming,
    on-demand `media.frame.request` (`fresh_frame`), and Win32 `SendInput` command execution
"""
from __future__ import annotations

import argparse
import asyncio
import ctypes
import io
import json
import os
import queue
import re
import struct
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from skydive_agent.actions.parser import parse_action_line
from skydive_agent.actions.windows_executor import (
    WindowsExecutor,
    capture_windows_screen,
    enable_windows_dpi_awareness,
    get_windows_primary_bounds,
    is_windows_admin_or_high_integrity,
    relaunch_windows_as_admin,
)
from skydive_agent.api.skydive_session import resample_pcm16
from skydive_agent.types import ScreenFrame

MEDIA_HEADER = struct.Struct(">BdI")
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_UNICODE_DASH_RE = re.compile(r"[\u2010-\u2015\u2212\ufe58\ufe63\uff0d]")
_NON_VISIBLE_ASCII_RE = re.compile(r"[^\x21-\x7e]+")


def _clean_ascii_field(raw: str) -> str:
    s = _UNICODE_DASH_RE.sub("-", raw or "").replace("：", ":").replace("／", "/").strip()
    return _NON_VISIBLE_ASCII_RE.sub("", s)


def _detect_dpi_scale(root: Any) -> float:
    """Detect active Windows monitor DPI scale factor (e.g. 1.0, 1.25, 1.5, 1.75, 2.0)."""
    try:
        fpix = getattr(root, "winfo_fpixels", None)
        if callable(fpix):
            dpi = float(fpix("1i"))
            if dpi > 40.0:
                return max(1.0, min(3.0, dpi / 96.0))
    except Exception:
        pass
    if sys.platform == "win32":
        try:
            get_dpi = getattr(ctypes.windll.user32, "GetDpiForSystem", None)  # type: ignore[attr-defined]
            if callable(get_dpi):
                dpi = float(get_dpi())
                if dpi > 40.0:
                    return max(1.0, min(3.0, dpi / 96.0))
        except Exception:
            pass
    return 1.0


def _ensure_loopback_no_proxy() -> None:
    for key in ("NO_PROXY", "no_proxy"):
        cur = os.environ.get(key, "")
        items = [x.strip() for x in cur.split(",") if x.strip()]
        changed = False
        for host in ("127.0.0.1", "localhost", "::1"):
            if host not in items:
                items.append(host)
                changed = True
        if changed:
            os.environ[key] = ",".join(items)


def _win_settings_path() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "MiniSkydive"
    else:
        base = Path.home() / ".config" / "miniskydive"
    return base / "settings.json"


def _load_saved_win_settings() -> dict[str, Any]:
    p = _win_settings_path()
    try:
        if p.is_file():
            # Accept both plain UTF-8 and UTF-8-with-BOM (some editors / PowerShell write a BOM).
            data = json.loads(p.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return {}


def _save_win_settings(data: dict[str, Any]) -> None:
    p = _win_settings_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        existing = _load_saved_win_settings()
        existing.update({k: v for k, v in data.items() if v is not None})
        p.write_text(json.dumps(existing, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as exc:
        print(f"[WIN-SETTINGS] Persist warning: {exc}", flush=True)


_UI_STRINGS: dict[str, dict[str, str]] = {
    "en": {
        "settings_title": "MiniSkydive Settings",
        "protocol": "Protocol / API Mode",
        "api_url": "Vision LLM Base URL / Realtime WS URL",
        "model": "Vision / Realtime Model ID",
        "api_key": "Vision LLM API Key (leave blank to keep existing)",
        "asr": "Speech Recognition (ASR)",
        "asr_local": "Local",
        "asr_remote": "Remote ASR API",
        "asr_key": "Remote ASR API Key (optional)",
        "target": "Control Target",
        "target_windows": "🪟 Windows Desktop",
        "target_android": "📱 Android Phone (ADB)",
        "language": "Language (interface & replies)",
        "cursor_on": "↖ Virtual AI Cursor ON",
        "cursor_off": "Virtual Cursor OFF",
        "overlay_capture": "Streaming / Screen Recording",
        "overlay_capture_on": "Show captions, ink & AI cursor in capture",
        "overlay_capture_off": "Hide overlay from capture (default)",
        "tab_api": "API & Model",
        "tab_speech": "Speech",
        "tab_control": "Control",
        "tab_interface": "Interface",
        "tab_conversation": "Conversation",
        "conversation_mode": "Reply display",
        "conversation_mode_main": "In main bar",
        "conversation_mode_dialog": "Separate dialog",
        "conversation_text_color": "Text color",
        "conversation_bg_color": "Background color",
        "conversation_bg_solid": "Solid background",
        "conversation_bg_transparent": "Transparent background",
        "conversation_stroke_color": "Text outline color",
        "conversation_stroke_width": "Outline width (0 = off)",
        "conversation_font_size": "Font size",
        "conversation_pick_text": "Choose text color",
        "conversation_pick_bg": "Choose background color",
        "conversation_pick_stroke": "Choose outline color",
        "conversation_hint": "Appearance options apply to the separate dialog. Selecting Separate dialog shows a draggable sample; hover over the dialog to reveal the drag, close, and resize icons.",
        "conversation_placeholder": "Conversation will appear here.",
        "conversation_preview_text": "Separate dialog",
        "offline_notice": "⚠ Local runtime is offline ({base}). Settings will be saved locally until backend starts.",
        "open_mirror": "Open Web Mirror",
        "restart_admin": "🛡 Restart as Admin",
        "save": "Save & Apply",
        "close": "Close",
        "uac_cancelled": "⚠ UAC elevation was cancelled or unavailable.",
        "offline_saved": "Saved locally — local runtime is offline ({base}). Please relaunch MiniSkydive.",
        "mic_unavailable": "Microphone unavailable — check Windows Privacy → Microphone settings.",
        "admin_target": "⚠ Target window is elevated (Windows UIPI blocked it). Please take over manually or click “Restart as Admin” in ⚙ settings.",
        "mic_on": "🎙 Mic ON",
        "mic_off": "🔇 Mic OFF",
        "stop": "■ Stop",
        "state_listening": "LISTENING",
        "state_paused": "PAUSED",
        "state_idle": "IDLE",
        "state_working": "WORKING",
        "state_thinking": "THINKING",
        "state_planning": "PLANNING",
        "state_search": "SEARCHING",
        "state_tool": "TOOL",
        "state_action": "ACTION",
        "state_offline": "OFFLINE",
        "state_connecting": "CONNECTING",
        "state_reconnecting": "RECONNECTING",
        "state_hearing": "HEARING",
    },
    "zh": {
        "settings_title": "MiniSkydive 设置",
        "protocol": "协议 / API 模式",
        "api_url": "视觉模型接口地址 / 实时 WebSocket 地址",
        "model": "视觉 / 实时模型 ID",
        "api_key": "视觉 LLM API Key（留空表示保持现有）",
        "asr": "语音识别 (ASR)",
        "asr_local": "本地",
        "asr_remote": "远程 ASR API",
        "asr_key": "远程 ASR API Key（可选）",
        "target": "控制目标",
        "target_windows": "🪟 Windows 桌面",
        "target_android": "📱 安卓手机 (ADB)",
        "language": "语言（界面与回复）",
        "cursor_on": "↖ 虚拟 AI 光标 开",
        "cursor_off": "虚拟光标 关",
        "overlay_capture": "直播 / 录屏显示",
        "overlay_capture_on": "在直播/录屏中显示对话字幕、画笔和 AI 光标",
        "overlay_capture_off": "不显示叠加层（默认，避免模型看到自身字幕）",
        "tab_api": "API / 模型",
        "tab_speech": "语音",
        "tab_control": "控制",
        "tab_interface": "界面",
        "tab_conversation": "对话显示",
        "conversation_mode": "回复显示位置",
        "conversation_mode_main": "主浮窗内",
        "conversation_mode_dialog": "独立对话框",
        "conversation_text_color": "文字颜色",
        "conversation_bg_color": "背景颜色",
        "conversation_bg_solid": "纯色背景",
        "conversation_bg_transparent": "透明背景",
        "conversation_stroke_color": "文字描边颜色",
        "conversation_stroke_width": "描边宽度（0=关闭）",
        "conversation_font_size": "字体大小",
        "conversation_pick_text": "选择文字颜色",
        "conversation_pick_bg": "选择背景颜色",
        "conversation_pick_stroke": "选择描边颜色",
        "conversation_hint": "外观选项作用于独立对话框。选择“独立对话框”会显示可拖动的示例；鼠标移到对话框上会显示拖拽、关闭和缩放图标。",
        "conversation_placeholder": "对话内容会显示在这里。",
        "conversation_preview_text": "独立对话框",
        "offline_notice": "⚠ 本地服务未连接（{base}）。设置会先保存在本地，等服务启动后生效。",
        "open_mirror": "打开网页控制台",
        "restart_admin": "🛡 以管理员身份重启",
        "save": "保存并应用",
        "close": "关闭",
        "uac_cancelled": "⚠ 管理员权限请求已取消或不可用。",
        "offline_saved": "已保存到本地——本地服务未连接（{base}）。请重新启动 MiniSkydive。",
        "mic_unavailable": "麦克风不可用，请检查 Windows 隐私设置中的麦克风权限。",
        "admin_target": "⚠ 目标窗口以管理员权限运行（被 Windows UIPI 拦截）。请手动接管，或在 ⚙ 设置中点击「以管理员身份重启」。",
        "mic_on": "🎙 麦克风开",
        "mic_off": "🔇 麦克风关",
        "stop": "■ 停止",
        "state_listening": "监听中",
        "state_paused": "已暂停",
        "state_idle": "空闲",
        "state_working": "处理中",
        "state_thinking": "思考中",
        "state_planning": "规划中",
        "state_search": "搜索中",
        "state_tool": "工具中",
        "state_action": "操作中",
        "state_offline": "离线",
        "state_connecting": "连接中",
        "state_reconnecting": "重连中",
        "state_hearing": "聆听中",
    },
}

_STATUS_TEXT_KEYS: dict[str, str] = {
    "listening": "state_listening",
    "paused": "state_paused",
    "idle": "state_idle",
    "working": "state_working",
    "thinking": "state_thinking",
    "planning": "state_planning",
    "search": "state_search",
    "searching": "state_search",
    "tool": "state_tool",
    "action": "state_action",
    "offline": "state_offline",
    "connecting": "state_connecting",
    "reconnecting": "state_reconnecting",
    "hearing": "state_hearing",
}


def _normalize_ui_language(value: Any) -> str:
    lang = str(value or "").strip().lower()
    if lang in {"zh", "zh-cn", "zh-hans", "chinese", "中文", "简体中文"}:
        return "zh"
    return "en"


def _ui_string(language: str, key: str, **kwargs: Any) -> str:
    table = _UI_STRINGS.get(_normalize_ui_language(language), _UI_STRINGS["en"])
    text = table.get(key)
    if text is None:
        text = _UI_STRINGS["en"].get(key, key)
    return text.format(**kwargs) if kwargs else text


def _compute_masked_screen_diff(prev_gray: np.ndarray | None, gray: np.ndarray) -> float:
    """Compute screen-change ratio while masking out the bottom taskbar & floating bar zone."""
    if prev_gray is None or prev_gray.shape != gray.shape:
        return 1.0
    h, w = gray.shape
    mask = np.ones((h, w), dtype=bool)
    # Mask bottom taskbar strip (bottom ~8%) and bottom-center MiniSkydive floating bar zone
    taskbar_y = max(1, int(h * 0.92))
    bar_y = max(1, int(h * 0.76))
    bar_x0 = int(w * 0.20)
    bar_x1 = int(w * 0.80)
    mask[taskbar_y:, :] = False
    mask[bar_y:, bar_x0:bar_x1] = False
    changed = (np.abs(gray - prev_gray) >= 14) & mask
    valid = int(np.sum(mask))
    return float(np.sum(changed)) / float(max(1, valid))

INK_PALETTE: dict[str, str] = {
    "coral": "#FF685C",
    "amber": "#FFB547",
    "gold": "#F5C451",
    "sky": "#38BDF8",
    "cyan": "#22D3EE",
    "mint": "#34D399",
    "emerald": "#10B981",
    "green": "#22C55E",
    "rose": "#F472B6",
    "pink": "#EC4899",
    "red": "#EF4444",
    "violet": "#A78BFA",
    "purple": "#9333EA",
    "blue": "#3B82F6",
    "orange": "#FB923C",
    "yellow": "#FACC15",
    "white": "#F8FAFC",
    "ink": "#162235",
    "black": "#111827",
    "gray": "#94A3B8",
    "grey": "#94A3B8",
    "brown": "#92400E",
}

TRANSPARENT_KEY = "#010203"


def _resolve_hex_color(name: str | None, default: str = "#FF685C") -> str:
    if not name:
        return default
    s = name.strip()
    if s.startswith("#") and len(s) == 7:
        return s
    return INK_PALETTE.get(s.lower(), default)


def _safe_hex_color(value: Any, default: str) -> str:
    s = str(value or "").strip()
    if len(s) == 7 and s.startswith("#") and all(c in "0123456789abcdefABCDEF" for c in s[1:]):
        return s.lower()
    return default


def _contrast_text_color(background: str) -> str:
    hexv = _safe_hex_color(background, "#111622")
    r, g, b = int(hexv[1:3], 16), int(hexv[3:5], 16), int(hexv[5:7], 16)
    luminance = 0.299 * r + 0.587 * g + 0.114 * b
    return "#0B1220" if luminance > 150 else "#F8FAFC"


def _clamp_int(value: Any, default: int, lo: int, hi: int) -> int:
    try:
        number = int(str(value).strip())
    except Exception:
        number = default
    return max(lo, min(hi, number))


def _make_win32_click_through(hwnd: int, *, exclude_from_capture: bool = True) -> None:
    """Apply `WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE` + colorkey.

    When ``exclude_from_capture`` is False the overlay is shown in screen captures
    (streaming / recording) instead of being excluded via WDA_EXCLUDEFROMCAPTURE.
    """
    if sys.platform != "win32" or not hwnd:
        return
    GWL_EXSTYLE = -20
    WS_EX_LAYERED = 0x00080000
    WS_EX_TRANSPARENT = 0x00000020
    WS_EX_TOOLWINDOW = 0x00000080
    WS_EX_NOACTIVATE = 0x08000000
    LWA_COLORKEY = 0x00000001
    WDA_NONE = 0x00000000
    WDA_EXCLUDEFROMCAPTURE = 0x00000011
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
    user32.SetWindowLongW(
        hwnd,
        GWL_EXSTYLE,
        style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE,
    )
    # Reinforce BGR colorkey for TRANSPARENT_KEY="#010203" -> 0x00030201
    if hasattr(user32, "SetLayeredWindowAttributes"):
        try:
            user32.SetLayeredWindowAttributes(hwnd, 0x00030201, 255, LWA_COLORKEY)
        except Exception:
            pass
    # Exclude HUD ink & Virtual AI Cursor from screen capture on Win10 2004+ / Win11 so VLM never sees its own cursor badge
    # (unless stream/recording mode is enabled, in which case the overlay stays visible to capture tools).
    if hasattr(user32, "SetWindowDisplayAffinity"):
        try:
            user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE if exclude_from_capture else WDA_NONE)
        except Exception:
            pass


class _XRectangle(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_short),
        ("y", ctypes.c_short),
        ("width", ctypes.c_ushort),
        ("height", ctypes.c_ushort),
    ]


def _collect_x11_window_chain(x11: Any, dpy: int, win_id: int) -> list[int]:
    x11.XQueryTree.argtypes = [
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.POINTER(ctypes.c_ulong),
        ctypes.POINTER(ctypes.c_ulong),
        ctypes.POINTER(ctypes.POINTER(ctypes.c_ulong)),
        ctypes.POINTER(ctypes.c_uint),
    ]
    x11.XQueryTree.restype = ctypes.c_int
    x11.XFree.argtypes = [ctypes.c_void_p]
    chain = [int(win_id)]
    cur = int(win_id)
    for _ in range(6):
        root_w = ctypes.c_ulong(0)
        parent_w = ctypes.c_ulong(0)
        children_p = ctypes.POINTER(ctypes.c_ulong)()
        nchildren = ctypes.c_uint(0)
        if not x11.XQueryTree(dpy, cur, ctypes.byref(root_w), ctypes.byref(parent_w), ctypes.byref(children_p), ctypes.byref(nchildren)):
            break
        if children_p:
            x11.XFree(children_p)
        pw = int(parent_w.value)
        rw = int(root_w.value)
        if not pw or pw == rw or pw in chain:
            break
        chain.append(pw)
        cur = pw
    return chain


def _sync_x11_overlay_shape(win_id: int, bboxes: list[tuple[int, int, int, int]]) -> None:
    """On X11 desktop simulations (Xvfb / WSLg), cut out `TRANSPARENT_KEY` and make input click-through via XShape."""
    if sys.platform == "win32" or not win_id:
        return
    try:
        x11 = ctypes.cdll.LoadLibrary("libX11.so.6")
        xext = ctypes.cdll.LoadLibrary("libXext.so.6")
        x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x11.XOpenDisplay.restype = ctypes.c_void_p
        x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        x11.XFlush.argtypes = [ctypes.c_void_p]
        xext.XShapeCombineRectangles.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.POINTER(_XRectangle),
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
        ]
        dpy = x11.XOpenDisplay(None)
        if not dpy:
            return
        try:
            targets = _collect_x11_window_chain(x11, dpy, int(win_id))
            rects: list[_XRectangle] = []
            for x0, y0, x1, y1 in bboxes:
                rx = max(0, int(x0) - 3)
                ry = max(0, int(y0) - 3)
                rw = max(1, int(x1 - x0) + 6)
                rh = max(1, int(y1 - y0) + 6)
                rects.append(_XRectangle(rx, ry, rw, rh))
            arr = (_XRectangle * len(rects))(*rects) if rects else None
            for target_xid in targets:
                # ShapeInput (2) = empty -> 100% click-through on X11 (matches Win32 WS_EX_TRANSPARENT)
                xext.XShapeCombineRectangles(dpy, target_xid, 2, 0, 0, None, 0, 0, 0)
                # ShapeBounding (0) = union of active canvas item bounding boxes
                if arr is not None:
                    xext.XShapeCombineRectangles(dpy, target_xid, 0, 0, 0, arr, len(rects), 0, 0)
                else:
                    xext.XShapeCombineRectangles(dpy, target_xid, 0, 0, 0, None, 0, 0, 0)
            x11.XFlush(dpy)
        finally:
            x11.XCloseDisplay(dpy)
    except Exception:
        pass


class MiniSkydiveWindowsClient:
    def __init__(
        self,
        ws_url: str,
        *,
        max_edge: int = 1280,
        tk_module: Any = None,
        owns_backend: bool = False,
        virtual_cursor: bool = True,
    ) -> None:
        enable_windows_dpi_awareness()
        if tk_module is None:
            import tkinter as tk_mod

            self.tk = tk_mod
        else:
            self.tk = tk_module
        self.ws_url = ws_url
        self.max_edge = max_edge
        self.owns_backend = bool(owns_backend)
        saved_init = _load_saved_win_settings()
        self.virtual_cursor_enabled = bool(saved_init.get("virtual_cursor", virtual_cursor))
        env_overlay_capture = os.environ.get("SKYDIVE_OVERLAY_CAPTURE", "").strip().lower() in {"1", "true", "yes", "on"}
        self.overlay_capture_visible = bool(saved_init.get("overlay_capture_visible", env_overlay_capture))
        saved_ui_lang = saved_init.get("ui_language") or saved_init.get("reply_language") or "en"
        self.ui_language = _normalize_ui_language(saved_ui_lang)
        self.conversation_display_mode = (
            "dialog"
            if str(saved_init.get("conversation_display_mode", "main")).strip().lower() == "dialog"
            else "main"
        )
        self.conversation_text_color = _safe_hex_color(saved_init.get("conversation_text_color"), "#F8FAFC")
        self.conversation_bg_color = _safe_hex_color(saved_init.get("conversation_bg_color"), "#0F172A")
        self.conversation_bg_transparent = bool(saved_init.get("conversation_bg_transparent", False))
        self.conversation_stroke_color = _safe_hex_color(saved_init.get("conversation_stroke_color"), "#0B1220")
        self.conversation_stroke_width = _clamp_int(saved_init.get("conversation_stroke_width", 0), 0, 0, 6)
        self.conversation_font_size = _clamp_int(saved_init.get("conversation_font_size", 16), 16, 8, 72)
        self.session_id: str = ""
        self.ui_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.out_queue: asyncio.Queue[tuple[str, Any]] | None = None
        self.net_loop: asyncio.AbstractEventLoop | None = None
        self._live_state_event: asyncio.Event | None = None
        self.stop_flag = threading.Event()

        self.live_on = True
        self.task_active = False
        self.status_label = "Connecting"
        self._reply_visible = False
        self._reply_expiry = 0.0
        self._last_reply_text = ""
        self._conv_window: Any = None
        self._conv_canvas: Any = None
        self._conv_text = ""
        self._conv_geometry: list[int] | None = None
        self._conv_drag: dict[str, Any] | None = None
        self._conv_visible = False
        self._conv_hovered = False
        self._conv_saved_geometry: tuple[int, int, int, int] | None = None
        self.executor = WindowsExecutor(coord_space="pixel")

        _, _, self.screen_w, self.screen_h = get_windows_primary_bounds()
        self.root = self.tk.Tk()
        self.root.title("MiniSkydive")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg="#111622")
        self.dpi_scale = _detect_dpi_scale(self.root)

        self._drag_origin = (0, 0)
        self._build_floating_bar()
        self._layout_floating_bar()
        self._build_overlay_window()

        self._ink_items: list[tuple[list[int], float]] = []
        self._caption_expiry: float = 0.0
        self._caption_ids: list[int] = []
        self._cursor_item_ids: list[int] = []
        self._cursor_pos: tuple[float, float] = (self.screen_w * 0.5, self.screen_h * 0.5)
        self._cursor_target: tuple[float, float] = self._cursor_pos
        self._cursor_verb: str = "move"
        self._cursor_expiry: float = 0.0

    def _sp(self, px: int) -> int:
        return max(1, int(round(px * self.dpi_scale)))

    def _t(self, key: str, **kwargs: Any) -> str:
        return _ui_string(self.ui_language, key, **kwargs)

    def _status_display(self, label: str) -> str:
        raw = str(label or "").strip()
        key = _STATUS_TEXT_KEYS.get(raw.lower())
        if key:
            return self._t(key)
        return (raw.upper() if self.ui_language == "en" else raw)[:12]

    def _mic_button_text(self) -> str:
        return self._t("mic_on" if self.live_on else "mic_off")

    def _apply_ui_language(self) -> None:
        """Refresh all localized widgets after the interface language changes."""
        self.stop_btn.configure(text=self._t("stop"))
        self.mic_btn.configure(text=self._mic_button_text())
        self._apply_status_badge(self.status_label)

    def _layout_floating_bar(self, *, reposition: bool = True) -> None:
        self.root.update_idletasks()
        req_w = int(getattr(self.top_row, "winfo_reqwidth", lambda: 0)() or 0)
        max_w = max(360, self.screen_w - self._sp(32))
        bar_w = min(max_w, max(self._sp(660), req_w + self._sp(180)))
        self.reply_lbl.configure(wraplength=max(self._sp(240), bar_w - self._sp(24)))
        self.root.update_idletasks()
        req_h = int(getattr(self.bar_frame, "winfo_reqheight", lambda: 0)() or 0)
        bar_h = max(self._sp(54), req_h + self._sp(8))
        if reposition:
            bx = max(16, (self.screen_w - bar_w) // 2)
            by = max(32, self.screen_h - bar_h - self._sp(64))
        else:
            try:
                cur_x = int(getattr(self.root, "winfo_x", lambda: 0)())
                cur_y = int(getattr(self.root, "winfo_y", lambda: 0)())
                cur_h = int(getattr(self.root, "winfo_height", lambda: bar_h)())
                bx = max(0, min(max(0, self.screen_w - bar_w), cur_x))
                by = max(0, min(max(0, self.screen_h - bar_h), cur_y + cur_h - bar_h))
            except Exception:
                bx = max(16, (self.screen_w - bar_w) // 2)
                by = max(32, self.screen_h - bar_h - self._sp(64))
        self.root.geometry(f"{bar_w}x{bar_h}+{bx}+{by}")

    def _build_floating_bar(self) -> None:
        tk = self.tk
        sp = self._sp
        bar = tk.Frame(self.root, bg="#111622", highlightthickness=1, highlightbackground="#2A3548")
        bar.pack(fill="both", expand=True)
        bar.bind("<ButtonPress-1>", self._on_drag_start)
        bar.bind("<B1-Motion>", self._on_drag_move)
        self.bar_frame = bar

        row = tk.Frame(bar, bg="#111622")
        row.pack(fill="x", expand=False)
        self.top_row = row

        # Dedicated drag area with a grip icon at the left of the main bar.
        self.drag_handle = tk.Label(
            row,
            text="⠿",
            fg="#94A3B8",
            bg="#1B2335",
            cursor="fleur",
            font=("Segoe UI Symbol", 11, "bold"),
            padx=sp(8),
            pady=sp(4),
        )
        self.drag_handle.pack(side="left", padx=(sp(6), sp(2)), pady=sp(7))
        self.drag_handle.bind("<ButtonPress-1>", self._on_drag_start)
        self.drag_handle.bind("<B1-Motion>", self._on_drag_move)
        self.drag_handle.bind("<Enter>", self._on_drag_handle_enter)
        self.drag_handle.bind("<Leave>", self._on_drag_handle_leave)

        self.dot_lbl = tk.Label(row, text="●", fg="#34D399", bg="#111622", font=("Segoe UI", 12, "bold"))
        self.dot_lbl.pack(side="left", padx=(sp(12), sp(4)))
        self.dot_lbl.bind("<ButtonPress-1>", self._on_drag_start)
        self.dot_lbl.bind("<B1-Motion>", self._on_drag_move)

        self.state_lbl = tk.Label(row, text=self._status_display(self.status_label), fg="#E2E8F0", bg="#111622", font=("Segoe UI", 9, "bold"), width=11, anchor="w")
        self.state_lbl.pack(side="left", padx=(0, sp(6)))
        self.state_lbl.bind("<ButtonPress-1>", self._on_drag_start)
        self.state_lbl.bind("<B1-Motion>", self._on_drag_move)

        # Pack right-side controls outside-in so left-to-right visual order is:
        #   [⠿] [● LISTENING] [entry] [■ Stop] [🎙 Mic ON] [⚙] [✕]
        self.clear_btn = tk.Button(
            row,
            text="✕",
            command=self._quit_app,
            bg="#1E293B",
            fg="#FDA4AF",
            activebackground="#334155",
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            padx=sp(8),
        )
        self.clear_btn.pack(side="right", padx=(sp(4), sp(12)), pady=sp(9))

        self.settings_btn = tk.Button(
            row,
            text="⚙",
            command=self._open_settings_dialog,
            bg="#1E293B",
            fg="#E2E8F0",
            activebackground="#334155",
            relief="flat",
            font=("Segoe UI", 10),
            padx=sp(8),
        )
        self.settings_btn.pack(side="right", padx=(sp(4), sp(2)), pady=sp(9))

        self.mic_btn = tk.Button(
            row,
            text=self._mic_button_text(),
            command=self._toggle_mic,
            bg="#1D4ED8",
            fg="#FFFFFF",
            activebackground="#2563EB",
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            padx=sp(9),
        )
        self.mic_btn.pack(side="right", padx=(sp(6), sp(2)), pady=sp(9))

        self.stop_btn = tk.Button(
            row,
            text=self._t("stop"),
            command=self._on_stop_clicked,
            bg="#EF4444",
            fg="#FFFFFF",
            activebackground="#DC2626",
            relief="flat",
            font=("Segoe UI", 9, "bold"),
            padx=sp(8),
        )

        self.entry = tk.Entry(
            row,
            bg="#1B2335",
            fg="#F8FAFC",
            insertbackground="#38BDF8",
            relief="flat",
            font=("Segoe UI", 10),
        )
        self.entry.pack(side="left", fill="x", expand=True, padx=sp(6), pady=sp(10), ipady=sp(4))
        self.entry.insert(0, "")
        self.entry.bind("<Return>", self._on_submit_text)
        self.entry.bind("<Escape>", lambda _e: self._on_stop_clicked())

        # Persistent text reply row (hidden until the assistant says something).
        # It lives inside the floating bar itself, so it stays visible even when the
        # capture-excluded full-screen overlay caption cannot be seen (e.g. remote desktop).
        self.reply_lbl = tk.Label(
            bar,
            text="",
            fg="#F8FAFC",
            bg="#111622",
            font=("Segoe UI", 10),
            anchor="w",
            justify="left",
        )

    def _show_reply(self, text: str) -> None:
        txt = text.strip()
        if not txt:
            return
        if len(txt) > 500:
            txt = txt[:499].rstrip() + "…"
        self.reply_lbl.configure(text=txt)
        if not self._reply_visible:
            self.reply_lbl.pack(side="top", fill="x", padx=self._sp(12), pady=(0, self._sp(8)))
            self._reply_visible = True
        self._reply_expiry = time.monotonic() + 30.0
        self._layout_floating_bar(reposition=False)

    def _hide_reply(self) -> None:
        if not self._reply_visible:
            return
        self.reply_lbl.pack_forget()
        self._reply_visible = False
        self._reply_expiry = 0.0
        self._layout_floating_bar(reposition=False)

    def _apply_conversation_display_settings(self, *, show_placeholder: bool = False) -> None:
        self._clear_caption()
        if self.conversation_display_mode == "dialog":
            self._hide_reply()
            text = self._last_reply_text
            if text:
                self._show_conversation_dialog(text, autofit=True)
            elif show_placeholder:
                if self._conv_visible and self._conv_text:
                    self._draw_conversation_dialog(autofit=True)
                else:
                    self._show_conversation_dialog(self._t("conversation_placeholder"), autofit=True)
            elif self._conv_window is not None and self._conv_visible:
                self._draw_conversation_dialog(autofit=False)
        else:
            self._hide_conversation_dialog()
            if self._last_reply_text:
                self._show_reply(self._last_reply_text)

    def _conv_call(self, name: str, *args: Any) -> bool:
        win = self._conv_window
        fn = getattr(win, name, None) if win is not None else None
        if not callable(fn):
            return False
        try:
            fn(*args)
            return True
        except Exception:
            return False

    def _hide_conversation_dialog(self) -> None:
        if self._conv_window is None:
            return
        self._conv_call("withdraw")
        self._conv_visible = False
        self._conv_hovered = False

    def _ensure_conversation_window(self) -> None:
        if self._conv_window is not None:
            return
        tk = self.tk
        saved = _load_saved_win_settings()
        default_w = self._sp(440)
        default_h = self._sp(220)
        max_w = max(self._sp(180), self.screen_w - self._sp(24))
        max_h = max(self._sp(100), self.screen_h - self._sp(24))
        w = _clamp_int(saved.get("conversation_dialog_width"), default_w, self._sp(160), max_w)
        h = _clamp_int(saved.get("conversation_dialog_height"), default_h, self._sp(90), max_h)
        x_raw = saved.get("conversation_dialog_x")
        y_raw = saved.get("conversation_dialog_y")
        x = None
        y = None
        try:
            if x_raw is not None and y_raw is not None:
                x = int(x_raw)
                y = int(y_raw)
        except Exception:
            x = None
            y = None
        if x is None or y is None:
            try:
                bx = int(getattr(self.root, "winfo_x", lambda: 0)())
                by = int(getattr(self.root, "winfo_y", lambda: 0)())
                bw = int(getattr(self.root, "winfo_width", lambda: self._sp(660))())
            except Exception:
                bx, by, bw = 0, self.screen_h, self._sp(660)
            x = bx + (bw - w) // 2
            y = by - h - self._sp(14)
        x = max(self._sp(8), min(max(self._sp(8), self.screen_w - w - self._sp(8)), int(x)))
        y = max(self._sp(8), min(max(self._sp(8), self.screen_h - h - self._sp(8)), int(y)))
        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        try:
            win.attributes("-topmost", True)
        except Exception:
            pass
        if sys.platform == "win32":
            try:
                win.attributes("-transparentcolor", TRANSPARENT_KEY)
            except Exception:
                pass
        try:
            win.attributes("-toolwindow", True)
        except Exception:
            pass
        win.geometry(f"{w}x{h}+{x}+{y}")
        canvas = tk.Canvas(win, bg=TRANSPARENT_KEY, highlightthickness=0, bd=0)
        canvas.pack(fill="both", expand=True)
        canvas.bind("<ButtonPress-1>", self._on_conv_press)
        canvas.bind("<B1-Motion>", self._on_conv_motion)
        canvas.bind("<ButtonRelease-1>", self._on_conv_release)
        canvas.bind("<Motion>", self._on_conv_hover)
        self._conv_window = win
        self._conv_canvas = canvas
        self._conv_geometry = [x, y, w, h]
        self._conv_visible = True
        self._conv_hovered = False
        self._conv_saved_geometry = (x, y, w, h)

    def _show_conversation_dialog(self, text: str, *, autofit: bool = True, force: bool = False) -> None:
        if not force and self.conversation_display_mode != "dialog":
            return
        self._ensure_conversation_window()
        self._conv_text = str(text or "").strip()
        if not self._conv_text:
            return
        self._conv_visible = True
        self._conv_call("deiconify")
        self._conv_call("lift")
        self._draw_conversation_dialog(autofit=autofit)
        self._update_conversation_hover()

    def _conv_pointer_inside(self) -> bool:
        if self._conv_geometry is None:
            return False
        pointer = getattr(self.root, "winfo_pointerxy", None)
        if not callable(pointer):
            return False
        try:
            px, py = pointer()
            px, py = int(px), int(py)
        except Exception:
            return False
        x, y, w, h = self._conv_geometry
        return x <= px < x + w and y <= py < y + h

    def _update_conversation_hover(self, *, force: bool = False) -> None:
        if self._conv_window is None or self._conv_geometry is None:
            return
        want = bool(self._conv_visible) and (self._conv_pointer_inside() or self._conv_drag is not None)
        if want != self._conv_hovered or force:
            self._conv_hovered = want
            self._draw_conversation_dialog(autofit=False)

    def _set_conv_cursor(self, cursor: str) -> None:
        canvas = self._conv_canvas
        if canvas is None:
            return
        try:
            canvas.configure(cursor=cursor)
        except Exception:
            try:
                canvas.configure(cursor="arrow")
            except Exception:
                pass

    def _conv_edge_at(self, x: int, y: int, w: int, h: int) -> str | None:
        border = max(4, self._sp(9))
        vertical = "n" if y <= border else "s" if y >= h - border else ""
        horizontal = "w" if x <= border else "e" if x >= w - border else ""
        if vertical and horizontal:
            return vertical + horizontal
        return vertical or horizontal or None

    def _conv_pick_key(self, exclude: set[str]) -> str:
        used = {str(c).lower() for c in exclude if c}
        for candidate in (TRANSPARENT_KEY, "#010204", "#010205", "#020304", "#030405", "#040506", "#050607"):
            if candidate.lower() not in used:
                return candidate
        for i in range(1, 128):
            candidate = f"#{i:02x}{i:02x}{(i * 3) % 256:02x}"
            if candidate.lower() not in used:
                return candidate
        return TRANSPARENT_KEY

    def _conv_close_hit(self, x: int, y: int, w: int, h: int) -> bool:
        return x >= w - self._sp(38) and y <= self._sp(38)

    def _conv_resize_hit(self, x: int, y: int, w: int, h: int) -> bool:
        return x >= w - self._sp(38) and y >= h - self._sp(38)

    def _conv_grip_hit(self, x: int, y: int, w: int, h: int) -> bool:
        return x <= self._sp(38) and y <= self._sp(38)

    def _on_conv_press(self, event: Any) -> None:
        if self._conv_geometry is None:
            return
        x = int(getattr(event, "x", 0))
        y = int(getattr(event, "y", 0))
        w = int(self._conv_geometry[2])
        h = int(self._conv_geometry[3])
        if self._conv_close_hit(x, y, w, h):
            self._hide_conversation_dialog()
            return
        if self._conv_resize_hit(x, y, w, h):
            edge: str | None = "se"
        elif self._conv_grip_hit(x, y, w, h):
            edge = None
        else:
            edge = self._conv_edge_at(x, y, w, h)
        self._conv_drag = {
            "mode": "resize" if edge else "move",
            "edge": edge,
            "x_root": int(getattr(event, "x_root", 0)),
            "y_root": int(getattr(event, "y_root", 0)),
            "x": int(self._conv_geometry[0]),
            "y": int(self._conv_geometry[1]),
            "w": w,
            "h": h,
        }

    def _on_conv_hover(self, event: Any) -> None:
        if self._conv_geometry is None:
            return
        x = int(getattr(event, "x", 0))
        y = int(getattr(event, "y", 0))
        w = int(self._conv_geometry[2])
        h = int(self._conv_geometry[3])
        if self._conv_close_hit(x, y, w, h):
            cursor = "hand2"
        else:
            edge = self._conv_edge_at(x, y, w, h)
            cursor = {
                "n": "size_ns",
                "s": "size_ns",
                "e": "size_we",
                "w": "size_we",
                "nw": "size_nw_se",
                "se": "size_nw_se",
                "ne": "size_ne_sw",
                "sw": "size_ne_sw",
            }.get(edge, "fleur")
        self._set_conv_cursor(cursor)

    def _on_conv_motion(self, event: Any) -> None:
        drag = self._conv_drag
        if not drag or self._conv_geometry is None:
            return
        dx = int(getattr(event, "x_root", 0)) - int(drag.get("x_root", 0))
        dy = int(getattr(event, "y_root", 0)) - int(drag.get("y_root", 0))
        x, y, w, h = int(drag["x"]), int(drag["y"]), int(drag["w"]), int(drag["h"])
        if drag.get("mode") == "move":
            nx, ny, nw, nh = x + dx, y + dy, w, h
            nx = max(0, min(max(0, self.screen_w - nw), nx))
            ny = max(0, min(max(0, self.screen_h - nh), ny))
        else:
            edge = str(drag.get("edge") or "")
            nx, ny, nw, nh = x, y, w, h
            if "e" in edge:
                nw = w + dx
            if "w" in edge:
                nx = x + dx
                nw = w - dx
            if "s" in edge:
                nh = h + dy
            if "n" in edge:
                ny = y + dy
                nh = h - dy
            min_w = self._sp(160)
            min_h = self._sp(80)
            if nw < min_w:
                if "w" in edge:
                    nx -= min_w - nw
                nw = min_w
            if nh < min_h:
                if "n" in edge:
                    ny -= min_h - nh
                nh = min_h
            nx = max(0, nx)
            ny = max(0, ny)
            if nx + nw > self.screen_w:
                nw = max(min_w, self.screen_w - nx)
            if ny + nh > self.screen_h:
                nh = max(min_h, self.screen_h - ny)
        self._conv_geometry = [nx, ny, nw, nh]
        self._conv_call("geometry", f"{nw}x{nh}+{nx}+{ny}")
        self._draw_conversation_dialog(autofit=False)

    def _on_conv_release(self, event: Any = None) -> None:
        if self._conv_drag is None:
            return
        self._conv_drag = None
        self._save_conv_geometry()
        self._update_conversation_hover(force=True)

    def _save_conv_geometry(self) -> None:
        if self._conv_geometry is None:
            return
        x, y, w, h = self._conv_geometry
        self._conv_saved_geometry = (x, y, w, h)
        _save_win_settings({
            "conversation_dialog_x": x,
            "conversation_dialog_y": y,
            "conversation_dialog_width": w,
            "conversation_dialog_height": h,
        })

    def _draw_conversation_dialog(self, *, autofit: bool = False) -> None:
        win = self._conv_window
        canvas = self._conv_canvas
        if win is None or canvas is None or self._conv_geometry is None:
            return
        x, y, w, h = (int(v) for v in self._conv_geometry)
        w = max(self._sp(120), w)
        h = max(self._sp(70), h)
        icon_color = _contrast_text_color(self.conversation_bg_color)
        transparent = bool(self.conversation_bg_transparent) and sys.platform == "win32"
        transparent_key = self._conv_pick_key({
            self.conversation_text_color,
            self.conversation_bg_color,
            self.conversation_stroke_color,
            icon_color,
            "#334155",
            "#475569",
        })
        if sys.platform == "win32":
            self._conv_call("attributes", "-transparentcolor", transparent_key)
        bg = transparent_key if transparent else self.conversation_bg_color
        try:
            canvas.configure(bg=bg)
            win.configure(bg=bg)
        except Exception:
            pass
        try:
            canvas.delete("all")
        except Exception:
            return
        pad = self._sp(12)
        header_h = self._sp(34)
        icon_font = ("Segoe UI Symbol", 11, "bold")
        show_handles = bool(self._conv_hovered or self._conv_drag is not None)
        if not transparent:
            try:
                canvas.create_rectangle(0, 0, w - 1, h - 1, outline="#334155", width=1)
            except Exception:
                pass
        elif show_handles:
            # A color-keyed transparent window is click-through in its transparent
            # pixels. Keep small opaque patches behind the grip, close and resize
            # controls so those affordances remain visible and usable.
            patch_fill = self.conversation_bg_color
            patch_edge = "#475569"
            patch_size = self._sp(32)
            inset = self._sp(4)
            try:
                for x0, y0, x1, y1 in (
                    (inset, inset, inset + patch_size, inset + patch_size),
                    (w - inset - patch_size, inset, w - inset, inset + patch_size),
                    (w - inset - patch_size, h - inset - patch_size, w - inset, h - inset),
                ):
                    canvas.create_rectangle(x0, y0, x1, y1, fill=patch_fill, outline=patch_edge, width=1)
            except Exception:
                pass
        if show_handles:
            try:
                canvas.create_text(pad, self._sp(8), text="⠿", anchor="nw", fill=icon_color, font=icon_font)
                canvas.create_text(w - pad, self._sp(8), text="✕", anchor="ne", fill=icon_color, font=("Segoe UI", 11, "bold"))
                canvas.create_text(w - pad, h - self._sp(8), text="◢", anchor="se", fill=icon_color, font=("Segoe UI Symbol", 9, "bold"))
            except Exception:
                pass
        top = header_h + self._sp(4)
        wrap = max(self._sp(60), w - pad * 2)
        font = ("Segoe UI", int(self.conversation_font_size))
        d = self._sp(int(self.conversation_stroke_width))
        text = self._conv_text
        try:
            if d > 0:
                for dx, dy in ((-d, 0), (d, 0), (0, -d), (0, d), (-d, -d), (d, d), (-d, d), (d, -d)):
                    canvas.create_text(
                        pad + dx,
                        top + dy,
                        text=text,
                        anchor="nw",
                        fill=self.conversation_stroke_color,
                        font=font,
                        width=wrap,
                        justify="left",
                    )
            main_id = canvas.create_text(
                pad,
                top,
                text=text,
                anchor="nw",
                fill=self.conversation_text_color,
                font=font,
                width=wrap,
                justify="left",
            )
        except Exception:
            return
        if autofit:
            try:
                bbox = canvas.bbox(main_id)
            except Exception:
                bbox = None
            if bbox and len(bbox) == 4:
                needed = int(bbox[3]) + self._sp(40)
                max_height = max(self._sp(70), self.screen_h - y - self._sp(8))
                needed = min(needed, max_height)
                if needed > h:
                    self._conv_geometry[3] = needed
                    self._conv_call("geometry", f"{w}x{needed}+{x}+{y}")
                    self._draw_conversation_dialog(autofit=False)
                    self._save_conv_geometry()

    def _refresh_overlay_platform_mask(self) -> None:
        ov = getattr(self, "overlay_win", None)
        if ov is None:
            return
        if sys.platform == "win32":
            hwnd = ctypes.windll.user32.GetParent(ov.winfo_id()) or ov.winfo_id()  # type: ignore[attr-defined]
            _make_win32_click_through(hwnd, exclude_from_capture=not self.overlay_capture_visible)
        elif ov.winfo_id():
            find_all = getattr(self.canvas, "find_all", None)
            bboxes: list[tuple[int, int, int, int]] = []
            if callable(find_all):
                for cid in find_all():
                    bb = self.canvas.bbox(cid)
                    if bb and len(bb) == 4:
                        bboxes.append((int(bb[0]), int(bb[1]), int(bb[2]), int(bb[3])))
            _sync_x11_overlay_shape(int(ov.winfo_id()), bboxes)

    def _build_overlay_window(self) -> None:
        tk = self.tk
        ov = tk.Toplevel(self.root)
        ov.overrideredirect(True)
        ov.attributes("-topmost", True)
        ov.geometry(f"{self.screen_w}x{self.screen_h}+0+0")
        ov.configure(bg=TRANSPARENT_KEY)
        if sys.platform == "win32":
            ov.wm_attributes("-transparentcolor", TRANSPARENT_KEY)
        self.canvas = tk.Canvas(ov, width=self.screen_w, height=self.screen_h, bg=TRANSPARENT_KEY, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        ov.update_idletasks()
        self.overlay_win = ov
        self._refresh_overlay_platform_mask()
        if callable(getattr(self.root, "after", None)):
            self.root.after(80, self._refresh_overlay_platform_mask)

    def _on_drag_start(self, event: Any) -> None:
        self._drag_origin = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())

    def _on_drag_move(self, event: Any) -> None:
        nx = event.x_root - self._drag_origin[0]
        ny = event.y_root - self._drag_origin[1]
        self.root.geometry(f"+{nx}+{ny}")

    def _on_drag_handle_enter(self, _event: Any = None) -> None:
        self.drag_handle.configure(fg="#F8FAFC", bg="#334155")

    def _on_drag_handle_leave(self, _event: Any = None) -> None:
        self.drag_handle.configure(fg="#94A3B8", bg="#1B2335")

    def _post_net(self, kind: str, payload: Any) -> None:
        if self.net_loop and self.out_queue and not self.net_loop.is_closed():
            self.net_loop.call_soon_threadsafe(self.out_queue.put_nowait, (kind, payload))

    def _on_submit_text(self, _event: Any = None) -> None:
        txt = self.entry.get().strip()
        if not txt:
            return
        self.entry.delete(0, "end")
        self._post_net("json", {"type": "input.text.append", "data": {"text": txt}})

    def _on_stop_clicked(self) -> None:
        self.clear_ink()
        self._post_net("json", {"type": "computer.input.nack", "data": {"scope": "user"}})

    def _wake_live_event(self) -> None:
        ev = self._live_state_event
        loop = self.net_loop
        if ev is not None and loop is not None and not loop.is_closed():
            try:
                loop.call_soon_threadsafe(ev.set)
            except Exception:
                pass

    def _apply_status_badge(self, lbl: str) -> None:
        self.status_label = lbl
        self.state_lbl.configure(text=self._status_display(lbl))
        low = lbl.lower()
        is_work = low in ("working", "action", "thinking", "planning", "search", "tool")
        if is_work:
            dot_col = "#38BDF8"
        elif low in ("offline", "reconnecting"):
            dot_col = "#EF4444"
        elif low in ("paused", "idle"):
            dot_col = "#94A3B8"
        else:
            dot_col = "#34D399"
        self.dot_lbl.configure(fg=dot_col)
        if is_work and not self.task_active:
            self.task_active = True
            self.stop_btn.pack(side="right", before=self.entry, padx=(self._sp(4), self._sp(2)), pady=self._sp(9))
        elif not is_work and self.task_active:
            self.task_active = False
            self.stop_btn.pack_forget()

    def _apply_live_state(self, on: bool, *, status_hint: str | None = None) -> None:
        self.live_on = bool(on)
        self.mic_btn.configure(
            text=self._mic_button_text(),
            bg="#1D4ED8" if self.live_on else "#334155",
        )
        if status_hint and not self.task_active:
            self._apply_status_badge(status_hint)
        self._wake_live_event()

    def _toggle_mic(self) -> None:
        new_on = not self.live_on
        self._apply_live_state(new_on, status_hint="Listening" if new_on else "Paused")
        self._post_net("json", {"type": "live.start" if new_on else "live.stop", "data": {}})

    def _request_owned_backend_shutdown(self) -> bool:
        if not self.owns_backend:
            return False
        http_base = self._http_base()
        body = json.dumps({"exclude_session": self.session_id}).encode("utf-8")
        req = urllib.request.Request(
            f"{http_base}/v1/shutdown",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with _NO_PROXY_OPENER.open(req, timeout=1.2) as resp:
                return int(getattr(resp, "status", 200)) == 200
        except Exception as exc:
            print(f"[WIN-QUIT] Backend shutdown notice: {exc}", flush=True)
            return False

    def _quit_app(self) -> None:
        self.stop_flag.set()
        self._wake_live_event()
        self._request_owned_backend_shutdown()
        self.root.destroy()

    def _http_base(self) -> str:
        base = self.ws_url.replace("wss://", "https://").replace("ws://", "http://")
        return base.split("/v1/")[0].rstrip("/")

    def _push_settings_to_backend(self, payload: dict[str, Any], device_target: str) -> tuple[bool, str]:
        http_base = self._http_base()
        try:
            req1 = urllib.request.Request(
                f"{http_base}/v1/config",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            _NO_PROXY_OPENER.open(req1, timeout=3.0).read()
            req2 = urllib.request.Request(
                f"{http_base}/v1/device",
                data=json.dumps({"device_target": device_target}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            _NO_PROXY_OPENER.open(req2, timeout=3.0).read()
            return True, ""
        except Exception as exc:
            err_msg = f"Saved locally, but local runtime is offline ({http_base}): {exc}"
            print(f"[WIN-SETTINGS] {err_msg}", flush=True)
            self.ui_queue.put(("status", "Offline"))
            self.ui_queue.put(("say", self._t("offline_saved", base=http_base)))
            return False, err_msg

    def _open_settings_dialog(self) -> None:
        tk = self.tk
        http_base = self._http_base()
        cfg_data: dict[str, Any] = {}
        dev_data: dict[str, Any] = {}
        backend_reachable = False
        try:
            with _NO_PROXY_OPENER.open(f"{http_base}/v1/config", timeout=2.0) as r:
                cfg_data = json.loads(r.read())
            with _NO_PROXY_OPENER.open(f"{http_base}/v1/device", timeout=2.0) as r:
                dev_data = json.loads(r.read())
            backend_reachable = True
        except Exception:
            saved_fallback = _load_saved_win_settings()
            cfg_data = {
                "url": saved_fallback.get("url", ""),
                "model": saved_fallback.get("model", ""),
                "reply_language": saved_fallback.get("reply_language", ""),
                "llm": {"dialect": saved_fallback.get("dialect", "deepseek")},
                "asr": {"mode": saved_fallback.get("asr_mode", "local")},
            }
            dev_data = {"configured_target": saved_fallback.get("device_target", "windows")}

        sp = self._sp

        def t(key: str, **kwargs: Any) -> str:
            return _ui_string(self.ui_language, key, **kwargs)

        win = tk.Toplevel(self.root)
        win.title(t("settings_title"))
        win.configure(bg="#111622")
        win.attributes("-topmost", True)
        if callable(getattr(win, "resizable", None)):
            win.resizable(True, True)
        # Build and measure the tabbed dialog while it is hidden, then show it once
        # fully laid out. This avoids a visible reflow on every tab measurement.
        withdraw = getattr(win, "withdraw", None)
        if callable(withdraw):
            withdraw()

        def add_field(parent: Any, label_txt: str, initial: str, *, secret: bool = False) -> Any:
            tk.Label(parent, text=label_txt, fg="#94A3B8", bg="#111622", font=("Segoe UI", 9, "bold"), anchor="w").pack(fill="x", padx=sp(18), pady=(sp(10), sp(2)))
            ent = tk.Entry(parent, bg="#1B2335", fg="#F8FAFC", insertbackground="#38BDF8", relief="flat", font=("Segoe UI", 10), show="•" if secret else "")
            ent.pack(fill="x", padx=sp(18), ipady=sp(4))
            if initial:
                ent.insert(0, initial)
            return ent

        def add_section(parent: Any, text: str) -> None:
            tk.Label(parent, text=text, fg="#94A3B8", bg="#111622", font=("Segoe UI", 9, "bold"), anchor="w").pack(fill="x", padx=sp(18), pady=(sp(10), sp(2)))

        def add_radio_row(parent: Any, choices: tuple[tuple[str, str], ...], var: Any) -> Any:
            row = tk.Frame(parent, bg="#111622")
            row.pack(fill="x", padx=sp(18))
            for label, value in choices:
                tk.Radiobutton(row, text=label, variable=var, value=value, bg="#111622", fg="#F8FAFC", selectcolor="#1E293B").pack(side="left", padx=(0, sp(10)))
            return row

        tab_bar = tk.Frame(win, bg="#111622")
        tab_bar.pack(fill="x", padx=sp(14), pady=(sp(10), 0))
        tab_container = tk.Frame(win, bg="#111622")
        tab_defs = (
            ("api", "tab_api"),
            ("speech", "tab_speech"),
            ("control", "tab_control"),
            ("interface", "tab_interface"),
            ("conversation", "tab_conversation"),
        )
        tab_frames: dict[str, Any] = {}
        for name, _key in tab_defs:
            tab_frames[name] = tk.Frame(tab_container, bg="#111622")
        tab_buttons: dict[str, Any] = {}
        current_tab = ["api"]

        def select_tab(name: str) -> None:
            for _n, frame in tab_frames.items():
                frame.pack_forget()
            tab_frames[name].pack(fill="both", expand=True)
            for _n, button in tab_buttons.items():
                selected = _n == name
                button.configure(
                    bg="#0284C7" if selected else "#1E293B",
                    fg="#FFFFFF" if selected else "#CBD5E1",
                )
            current_tab[0] = name

        for name, key in tab_defs:
            btn = tk.Button(
                tab_bar,
                text=t(key),
                command=lambda n=name: select_tab(n),
                bg="#1E293B",
                fg="#CBD5E1",
                activebackground="#334155",
                relief="flat",
                font=("Segoe UI", 9, "bold"),
                padx=sp(10),
                pady=sp(5),
            )
            btn.pack(side="left", padx=(0, sp(4)))
            tab_buttons[name] = btn

        api_tab = tab_frames["api"]
        speech_tab = tab_frames["speech"]
        control_tab = tab_frames["control"]
        interface_tab = tab_frames["interface"]
        conversation_tab = tab_frames["conversation"]

        llm_sec = cfg_data.get("llm") or {}
        asr_sec = cfg_data.get("asr") or {}

        # --- API / model ---
        dialect_var = tk.StringVar(value=str(llm_sec.get("dialect") or "deepseek"))
        add_section(api_tab, t("protocol"))
        dial_row = tk.Frame(api_tab, bg="#111622")
        dial_row.pack(fill="x", padx=sp(18))
        _known_default_urls = {
            "",
            "http://127.0.0.1:8000/v1",
            "wss://api.openai.com/v1/realtime",
            "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent",
        }
        _known_default_models = {"", "your-vision-model", "gpt-4o-realtime-preview", "gemini-2.0-flash-live-001"}
        url_e: Any = None
        mod_e: Any = None

        def _on_dialect_selected() -> None:
            if url_e is None or mod_e is None:
                return
            sel = dialect_var.get()
            cur_u = url_e.get().strip()
            cur_m = mod_e.get().strip()
            if sel == "openai_realtime":
                if cur_u in _known_default_urls:
                    url_e.delete(0, "end")
                    url_e.insert(0, "wss://api.openai.com/v1/realtime")
                if cur_m in _known_default_models:
                    mod_e.delete(0, "end")
                    mod_e.insert(0, "gpt-4o-realtime-preview")
            elif sel == "gemini_live":
                if cur_u in _known_default_urls:
                    url_e.delete(0, "end")
                    url_e.insert(0, "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent")
                if cur_m in _known_default_models:
                    mod_e.delete(0, "end")
                    mod_e.insert(0, "gemini-2.0-flash-live-001")
            else:
                if cur_u in _known_default_urls:
                    url_e.delete(0, "end")
                    url_e.insert(0, "http://127.0.0.1:8000/v1")

        tk.Radiobutton(dial_row, text="HTTP VLM", variable=dialect_var, value="deepseek", command=_on_dialect_selected, bg="#111622", fg="#F8FAFC", selectcolor="#1E293B").pack(side="left")
        tk.Radiobutton(dial_row, text="OpenAI Realtime", variable=dialect_var, value="openai_realtime", command=_on_dialect_selected, bg="#111622", fg="#F8FAFC", selectcolor="#1E293B").pack(side="left", padx=sp(10))
        tk.Radiobutton(dial_row, text="Gemini Live", variable=dialect_var, value="gemini_live", command=_on_dialect_selected, bg="#111622", fg="#F8FAFC", selectcolor="#1E293B").pack(side="left")

        url_e = add_field(api_tab, t("api_url"), str(llm_sec.get("base_url") or cfg_data.get("url") or "http://127.0.0.1:8000/v1"))
        mod_e = add_field(api_tab, t("model"), str(llm_sec.get("model") or cfg_data.get("model") or ""))
        key_e = add_field(api_tab, t("api_key"), "", secret=True)

        # --- Speech ---
        asr_mode_var = tk.StringVar(value=str(asr_sec.get("mode") or "local"))
        add_section(speech_tab, t("asr"))
        add_radio_row(speech_tab, ((t("asr_local"), "local"), (t("asr_remote"), "http")), asr_mode_var)
        asr_key_e = add_field(speech_tab, t("asr_key"), "", secret=True)

        # --- Control / overlay ---
        tgt_var = tk.StringVar(value="android" if dev_data.get("configured_target") == "android" else "windows")
        add_section(control_tab, t("target"))
        add_radio_row(control_tab, ((t("target_windows"), "windows"), (t("target_android"), "android")), tgt_var)

        vcur_var = tk.StringVar(value="1" if self.virtual_cursor_enabled else "0")
        vcur_row = tk.Frame(control_tab, bg="#111622")
        vcur_row.pack(fill="x", padx=sp(18), pady=(sp(8), 0))
        tk.Radiobutton(vcur_row, text=t("cursor_on"), variable=vcur_var, value="1", bg="#111622", fg="#38BDF8", selectcolor="#1E293B").pack(side="left")
        tk.Radiobutton(vcur_row, text=t("cursor_off"), variable=vcur_var, value="0", bg="#111622", fg="#94A3B8", selectcolor="#1E293B").pack(side="left", padx=12)

        # Streaming / recording visibility: the full-screen caption overlay is hidden from
        # screen-capture APIs by default (so the VLM never sees its own captions). Enable
        # this to let OBS / Bilibili LiveHime display capture include the dialogue captions.
        oc_var = tk.StringVar(value="1" if self.overlay_capture_visible else "0")
        add_section(control_tab, t("overlay_capture"))
        oc_row = tk.Frame(control_tab, bg="#111622")
        oc_row.pack(fill="x", padx=sp(18))
        tk.Radiobutton(oc_row, text=t("overlay_capture_on"), variable=oc_var, value="1", bg="#111622", fg="#38BDF8", selectcolor="#1E293B", anchor="w", justify="left", wraplength=sp(520)).pack(anchor="w")
        tk.Radiobutton(oc_row, text=t("overlay_capture_off"), variable=oc_var, value="0", bg="#111622", fg="#94A3B8", selectcolor="#1E293B", anchor="w", justify="left", wraplength=sp(520)).pack(anchor="w", pady=(sp(3), 0))

        # --- Interface language ---
        ui_lang_choices = (("English", "en"), ("简体中文", "zh"))
        ui_lang_code_by_label = {label: code for label, code in ui_lang_choices}
        ui_lang_label_by_code = {code: label for label, code in ui_lang_choices}
        ui_lang_var = tk.StringVar(value=ui_lang_label_by_code.get(self.ui_language, "English"))
        add_section(interface_tab, t("language"))
        ui_lang_row = tk.Frame(interface_tab, bg="#111622")
        ui_lang_row.pack(fill="x", padx=sp(18))
        for _lang_label, _ in ui_lang_choices:
            tk.Radiobutton(
                ui_lang_row,
                text=_lang_label,
                variable=ui_lang_var,
                value=_lang_label,
                bg="#111622",
                fg="#F8FAFC",
                selectcolor="#1E293B",
            ).pack(side="left", padx=(0, sp(10)))

        # --- Conversation text display ---
        conv_mode_var = tk.StringVar(value=self.conversation_display_mode)
        add_section(conversation_tab, t("conversation_mode"))
        conv_mode_row = tk.Frame(conversation_tab, bg="#111622")
        conv_mode_row.pack(fill="x", padx=sp(18))
        conv_main_radio = tk.Radiobutton(
            conv_mode_row,
            text=t("conversation_mode_main"),
            variable=conv_mode_var,
            value="main",
            bg="#111622",
            fg="#F8FAFC",
            selectcolor="#1E293B",
        )
        conv_main_radio.pack(side="left")
        conv_dialog_radio = tk.Radiobutton(
            conv_mode_row,
            text=t("conversation_mode_dialog"),
            variable=conv_mode_var,
            value="dialog",
            bg="#111622",
            fg="#F8FAFC",
            selectcolor="#1E293B",
        )
        conv_dialog_radio.pack(side="left", padx=sp(10))

        conv_text_color_var = tk.StringVar(value=self.conversation_text_color)
        conv_bg_color_var = tk.StringVar(value=self.conversation_bg_color)
        conv_stroke_color_var = tk.StringVar(value=self.conversation_stroke_color)
        conv_bg_mode_var = tk.StringVar(value="1" if self.conversation_bg_transparent else "0")

        def add_color_row(parent: Any, label_key: str, var: Any, pick_key: str) -> Any:
            row = tk.Frame(parent, bg="#111622")
            row.pack(fill="x", padx=sp(18), pady=(sp(8), 0))
            tk.Label(row, text=t(label_key), fg="#94A3B8", bg="#111622", font=("Segoe UI", 9, "bold"), anchor="w").pack(side="left")
            button = tk.Button(row, text=var.get(), bg="#1E293B", fg="#F8FAFC", relief="flat", font=("Segoe UI", 9), padx=sp(10), pady=sp(3))
            button.pack(side="right")

            def refresh_button() -> None:
                color = _safe_hex_color(var.get(), "#F8FAFC")
                button.configure(text=color, bg=color, fg=_contrast_text_color(color))

            def choose_color() -> None:
                hexv = None
                try:
                    from tkinter import colorchooser
                    _rgb, picked = colorchooser.askcolor(color=var.get(), title=t(pick_key), parent=win)
                    hexv = picked
                except Exception:
                    hexv = None
                if hexv:
                    var.set(_safe_hex_color(hexv, var.get()))
                    refresh_button()

            button.configure(command=choose_color)
            refresh_button()
            return button

        add_color_row(conversation_tab, "conversation_text_color", conv_text_color_var, "conversation_pick_text")
        add_color_row(conversation_tab, "conversation_bg_color", conv_bg_color_var, "conversation_pick_bg")
        bg_mode_row = tk.Frame(conversation_tab, bg="#111622")
        bg_mode_row.pack(fill="x", padx=sp(18), pady=(sp(6), 0))
        tk.Radiobutton(bg_mode_row, text=t("conversation_bg_solid"), variable=conv_bg_mode_var, value="0", bg="#111622", fg="#F8FAFC", selectcolor="#1E293B").pack(side="left")
        tk.Radiobutton(bg_mode_row, text=t("conversation_bg_transparent"), variable=conv_bg_mode_var, value="1", bg="#111622", fg="#F8FAFC", selectcolor="#1E293B").pack(side="left", padx=sp(10))
        add_color_row(conversation_tab, "conversation_stroke_color", conv_stroke_color_var, "conversation_pick_stroke")

        def add_inline_entry(parent: Any, label_key: str, initial: str) -> Any:
            row = tk.Frame(parent, bg="#111622")
            row.pack(fill="x", padx=sp(18), pady=(sp(8), 0))
            tk.Label(row, text=t(label_key), fg="#94A3B8", bg="#111622", font=("Segoe UI", 9, "bold"), anchor="w").pack(side="left")
            ent = tk.Entry(row, bg="#1B2335", fg="#F8FAFC", insertbackground="#38BDF8", relief="flat", font=("Segoe UI", 10), width=6, justify="right")
            ent.pack(side="right", ipady=sp(3))
            ent.insert(0, initial)
            return ent

        conv_stroke_width_e = add_inline_entry(conversation_tab, "conversation_stroke_width", str(self.conversation_stroke_width))
        conv_font_size_e = add_inline_entry(conversation_tab, "conversation_font_size", str(self.conversation_font_size))
        tk.Label(
            conversation_tab,
            text=t("conversation_hint"),
            fg="#64748B",
            bg="#111622",
            font=("Segoe UI", 8),
            anchor="w",
            justify="left",
            wraplength=sp(540),
        ).pack(fill="x", padx=sp(18), pady=(sp(10), 0))

        # Selecting the separate-dialog mode previews it immediately so its position
        # and size can be chosen before Save & Apply.
        preview_state: dict[str, Any] = {"active": False, "snapshot": None}

        def _snapshot_conversation_state() -> dict[str, Any]:
            return {
                "text_color": self.conversation_text_color,
                "bg_color": self.conversation_bg_color,
                "bg_transparent": self.conversation_bg_transparent,
                "stroke_color": self.conversation_stroke_color,
                "stroke_width": self.conversation_stroke_width,
                "font_size": self.conversation_font_size,
                "dialog_visible": self._conv_visible,
                "dialog_text": self._conv_text,
            }

        def _ensure_conversation_preview_snapshot() -> None:
            if not preview_state["active"]:
                preview_state["snapshot"] = _snapshot_conversation_state()
                preview_state["active"] = True

        def _apply_conversation_preview_style() -> None:
            self.conversation_text_color = _safe_hex_color(conv_text_color_var.get(), self.conversation_text_color)
            self.conversation_bg_color = _safe_hex_color(conv_bg_color_var.get(), self.conversation_bg_color)
            self.conversation_bg_transparent = conv_bg_mode_var.get() == "1"
            self.conversation_stroke_color = _safe_hex_color(conv_stroke_color_var.get(), self.conversation_stroke_color)
            self.conversation_stroke_width = _clamp_int(conv_stroke_width_e.get(), self.conversation_stroke_width, 0, 6)
            self.conversation_font_size = _clamp_int(conv_font_size_e.get(), self.conversation_font_size, 8, 72)

        def _start_conversation_preview() -> None:
            _ensure_conversation_preview_snapshot()
            _apply_conversation_preview_style()
            self._show_conversation_dialog(self._t("conversation_preview_text"), autofit=True, force=True)

        def _on_conversation_mode_selected() -> None:
            if conv_mode_var.get() == "dialog":
                _start_conversation_preview()
            else:
                # Keep the original state until the dialog is closed without saving,
                # so selecting In main bar can hide the sample immediately.
                _ensure_conversation_preview_snapshot()
                self._hide_conversation_dialog()

        conv_main_radio.configure(command=_on_conversation_mode_selected)
        conv_dialog_radio.configure(command=_on_conversation_mode_selected)

        def _commit_conversation_preview() -> None:
            preview_state["active"] = False
            preview_state["snapshot"] = None

        def _restore_conversation_preview() -> None:
            if not preview_state["active"]:
                return
            snapshot = preview_state["snapshot"] or {}
            preview_state["active"] = False
            preview_state["snapshot"] = None
            self.conversation_text_color = _safe_hex_color(snapshot.get("text_color"), "#F8FAFC")
            self.conversation_bg_color = _safe_hex_color(snapshot.get("bg_color"), "#0F172A")
            self.conversation_bg_transparent = bool(snapshot.get("bg_transparent", False))
            self.conversation_stroke_color = _safe_hex_color(snapshot.get("stroke_color"), "#0B1220")
            self.conversation_stroke_width = _clamp_int(snapshot.get("stroke_width"), 0, 0, 6)
            self.conversation_font_size = _clamp_int(snapshot.get("font_size"), 16, 8, 72)
            dialog_text = str(snapshot.get("dialog_text") or "")
            if snapshot.get("dialog_visible") and dialog_text:
                self._show_conversation_dialog(dialog_text, autofit=False, force=True)
            else:
                self._conv_text = dialog_text
                self._hide_conversation_dialog()

        def _on_settings_close() -> None:
            _restore_conversation_preview()
            win.destroy()

        protocol = getattr(win, "protocol", None)
        if callable(protocol):
            try:
                protocol("WM_DELETE_WINDOW", _on_settings_close)
            except Exception:
                pass

        status_notice_lbl = tk.Label(
            win,
            text="" if backend_reachable else t("offline_notice", base=http_base),
            fg="#FCA5A5",
            bg="#111622",
            font=("Segoe UI", 8, "bold"),
            anchor="w",
            justify="left",
            wraplength=sp(520),
        )
        btn_row = tk.Frame(win, bg="#111622")

        def save_all() -> None:
            _commit_conversation_preview()
            clean_url = _clean_ascii_field(url_e.get())
            clean_model = _clean_ascii_field(mod_e.get())
            clean_key = _clean_ascii_field(key_e.get())
            clean_asr_key = _clean_ascii_field(asr_key_e.get())
            self.virtual_cursor_enabled = vcur_var.get() == "1"
            if not self.virtual_cursor_enabled:
                self._clear_virtual_cursor()
            self.overlay_capture_visible = oc_var.get() == "1"
            self._refresh_overlay_platform_mask()
            selected_lang = ui_lang_code_by_label.get(ui_lang_var.get(), "en")
            self.ui_language = _normalize_ui_language(selected_lang)
            self._apply_ui_language()
            self.conversation_display_mode = "dialog" if conv_mode_var.get() == "dialog" else "main"
            self.conversation_text_color = _safe_hex_color(conv_text_color_var.get(), "#F8FAFC")
            self.conversation_bg_color = _safe_hex_color(conv_bg_color_var.get(), "#0F172A")
            self.conversation_bg_transparent = conv_bg_mode_var.get() == "1"
            self.conversation_stroke_color = _safe_hex_color(conv_stroke_color_var.get(), "#0B1220")
            self.conversation_stroke_width = _clamp_int(conv_stroke_width_e.get(), self.conversation_stroke_width, 0, 6)
            self.conversation_font_size = _clamp_int(conv_font_size_e.get(), self.conversation_font_size, 8, 72)
            payload: dict[str, Any] = {
                "dialect": dialect_var.get(),
                "url": clean_url,
                "model": clean_model,
                "virtual_cursor": self.virtual_cursor_enabled,
                "reply_language": selected_lang,
                "asr": {"mode": asr_mode_var.get()},
            }
            if clean_key:
                payload["token"] = clean_key
            if clean_asr_key:
                payload["asr"]["api_key"] = clean_asr_key
            persist_rec: dict[str, Any] = {
                "dialect": dialect_var.get(),
                "url": clean_url,
                "model": clean_model,
                "asr_mode": asr_mode_var.get(),
                "device_target": tgt_var.get(),
                "virtual_cursor": self.virtual_cursor_enabled,
                "overlay_capture_visible": self.overlay_capture_visible,
                "reply_language": selected_lang,
                "ui_language": selected_lang,
                "conversation_display_mode": self.conversation_display_mode,
                "conversation_text_color": self.conversation_text_color,
                "conversation_bg_color": self.conversation_bg_color,
                "conversation_bg_transparent": self.conversation_bg_transparent,
                "conversation_stroke_color": self.conversation_stroke_color,
                "conversation_stroke_width": self.conversation_stroke_width,
                "conversation_font_size": self.conversation_font_size,
            }
            if clean_key:
                persist_rec["token"] = clean_key
            if clean_asr_key:
                persist_rec["asr_api_key"] = clean_asr_key
            _save_win_settings(persist_rec)
            self._apply_conversation_display_settings(show_placeholder=True)
            ok, err_msg = self._push_settings_to_backend(payload, tgt_var.get())
            if ok:
                win.destroy()
            else:
                status_notice_lbl.configure(text=f"⚠ {err_msg}")

        def _restart_as_admin() -> None:
            if relaunch_windows_as_admin():
                win.destroy()
                self._quit_app()
            else:
                status_notice_lbl.configure(text=t("uac_cancelled"))

        tk.Button(btn_row, text=t("open_mirror"), command=lambda: webbrowser.open(f"{http_base}/console"), bg="#1E293B", fg="#E2E8F0", relief="flat", padx=sp(10), pady=sp(5)).pack(side="left")
        if sys.platform == "win32" and not is_windows_admin_or_high_integrity():
            tk.Button(btn_row, text=t("restart_admin"), command=_restart_as_admin, bg="#334155", fg="#FDE047", relief="flat", padx=sp(10), pady=sp(5)).pack(side="left", padx=(sp(8), 0))
        tk.Button(btn_row, text=t("save"), command=save_all, bg="#0284C7", fg="#FFFFFF", relief="flat", font=("Segoe UI", 9, "bold"), padx=sp(14), pady=sp(5)).pack(side="right")
        tk.Button(btn_row, text=t("close"), command=_on_settings_close, bg="#1E293B", fg="#CBD5E1", relief="flat", padx=sp(10), pady=sp(5)).pack(side="right", padx=(0, sp(8)))

        # Keep the tabbed content expandable while the status and action buttons stay
        # pinned to the bottom of the dialog.
        btn_row.pack(side="bottom", fill="x", padx=sp(18), pady=sp(14))
        status_notice_lbl.pack(side="bottom", fill="x", padx=sp(18), pady=(sp(8), 0))
        tab_container.pack(fill="both", expand=True, padx=sp(14), pady=(sp(8), 0))
        select_tab("api")

        # Measure every tab so the dialog is tall enough for the largest one, even on
        # High-DPI displays.
        win.update_idletasks()
        max_req_w = 0
        max_req_h = 0
        for _name in tab_frames:
            select_tab(_name)
            win.update_idletasks()
            max_req_w = max(max_req_w, int(getattr(win, "winfo_reqwidth", lambda: 0)() or 0))
            max_req_h = max(max_req_h, int(getattr(win, "winfo_reqheight", lambda: 0)() or 0))
        select_tab("api")
        win.update_idletasks()
        max_w_screen = max(sp(380), self.screen_w - sp(40))
        max_h_screen = max(sp(320), self.screen_h - sp(40))
        dlg_w = min(max_w_screen, max(sp(620), max_req_w + sp(24)))
        dlg_h = min(max_h_screen, max(sp(450), max_req_h + sp(20)))
        dx = max(sp(16), (self.screen_w - dlg_w) // 2)
        dy = max(sp(16), (self.screen_h - dlg_h) // 2)
        win.geometry(f"{dlg_w}x{dlg_h}+{dx}+{dy}")
        if callable(getattr(win, "minsize", None)):
            win.minsize(
                min(dlg_w, max(sp(560), max_req_w + sp(24))),
                min(dlg_h, max(sp(420), max_req_h + sp(20))),
            )
        deiconify = getattr(win, "deiconify", None)
        if callable(deiconify):
            deiconify()
        if callable(getattr(win, "lift", None)):
            win.lift()

    def clear_ink(self) -> None:
        self.canvas.delete("all")
        self._ink_items.clear()
        self._caption_ids.clear()
        self._caption_expiry = 0.0
        self._cursor_item_ids.clear()
        self._cursor_expiry = 0.0

    def _clear_virtual_cursor(self) -> None:
        if self._cursor_item_ids:
            old_set = set(self._cursor_item_ids)
            for cid in self._cursor_item_ids:
                self.canvas.delete(cid)
            self._ink_items = [(ids, exp) for ids, exp in self._ink_items if not old_set.intersection(ids)]
            self._cursor_item_ids.clear()
        self._cursor_expiry = 0.0

    def _move_virtual_cursor(self, px: int, py: int, verb: str = "move") -> None:
        if not self.virtual_cursor_enabled:
            return
        tx = float(max(0, min(self.screen_w - 1, int(px))))
        ty = float(max(0, min(self.screen_h - 1, int(py))))
        self._cursor_target = (tx, ty)
        self._cursor_verb = verb
        self._cursor_expiry = time.monotonic() + 3.2
        self._render_virtual_cursor_step()

    def _render_virtual_cursor_step(self) -> None:
        if not self.virtual_cursor_enabled or self._cursor_expiry <= 0.0:
            return
        cx, cy = self._cursor_pos
        tx, ty = self._cursor_target
        nx = cx + (tx - cx) * 0.45
        ny = cy + (ty - cy) * 0.45
        if abs(tx - nx) < 1.0 and abs(ty - ny) < 1.0:
            nx, ny = tx, ty
        self._cursor_pos = (nx, ny)
        ix, iy = int(round(nx)), int(round(ny))

        if self._cursor_item_ids:
            old_set = set(self._cursor_item_ids)
            for cid in self._cursor_item_ids:
                self.canvas.delete(cid)
            self._ink_items = [(ids, exp) for ids, exp in self._ink_items if not old_set.intersection(ids)]
            self._cursor_item_ids.clear()

        is_click = self._cursor_verb in ("click", "double_click", "right_click", "drag")
        col = "#22D3EE" if is_click else "#38BDF8"
        # Vector pointer chevron + shaft using `create_line` + `"AI"` callout badge
        l1 = self.canvas.create_line(ix, iy, ix + 5, iy + 16, fill=col, width=3)
        l2 = self.canvas.create_line(ix, iy, ix + 15, iy + 6, fill=col, width=3)
        l3 = self.canvas.create_line(ix, iy, ix + 13, iy + 13, fill=col, width=2)
        tid = self.canvas.create_text(ix + 16, iy + 14, text="AI", fill="#FFFFFF", font=("Segoe UI", 8, "bold"), anchor="nw")
        bbox = self.canvas.bbox(tid) or (ix + 16, iy + 14, ix + 34, iy + 28)
        rid = self.canvas.create_rectangle(
            bbox[0] - 5, bbox[1] - 2, bbox[2] + 5, bbox[3] + 2,
            fill="#0284C7" if not is_click else "#0EA5E9",
            outline=col,
            width=1,
        )
        self.canvas.tag_lower(rid, tid)
        ids = [l1, l2, l3, rid, tid]
        self._cursor_item_ids = ids
        self._ink_items.append((ids, self._cursor_expiry))

    def _clear_caption(self) -> None:
        for cid in self._caption_ids:
            self.canvas.delete(cid)
        self._caption_ids.clear()
        self._caption_expiry = 0.0

    def _show_caption(self, text: str, ttl_ms: int = 6500) -> None:
        for cid in self._caption_ids:
            self.canvas.delete(cid)
        self._caption_ids.clear()
        if not text.strip():
            return
        cx = self.screen_w // 2
        cy = self.screen_h - 148
        tid = self.canvas.create_text(
            cx,
            cy,
            text=text.strip(),
            fill="#F8FAFC",
            font=("Segoe UI", 13, "bold"),
            width=min(760, self.screen_w - 120),
            justify="center",
        )
        bbox = self.canvas.bbox(tid) or (cx - 160, cy - 20, cx + 160, cy + 20)
        pad_x, pad_y = 20, 11
        rid = self.canvas.create_rectangle(
            bbox[0] - pad_x,
            bbox[1] - pad_y,
            bbox[2] + pad_x,
            bbox[3] + pad_y,
            fill="#0F172A",
            outline="#38BDF8",
            width=1,
        )
        self.canvas.tag_lower(rid, tid)
        self._caption_ids = [rid, tid]
        self._caption_expiry = time.monotonic() + max(2.0, min(20.0, ttl_ms / 1000.0))

    def _apply_ink(self, data: dict[str, Any]) -> None:
        shape = str(data.get("shape", "")).lower()
        if shape == "clear":
            self.clear_ink()
            return
        params = data.get("params") or {}
        raw_ttl = int(data.get("ttl_ms") or 10_000)
        eff_ttl_s = min(20.0, max(2.0, (raw_ttl if raw_ttl > 0 else 10_000) / 1000.0))
        expiry = time.monotonic() + eff_ttl_s

        if shape == "caption":
            self._show_caption(str(params.get("text", "")), int(eff_ttl_s * 1000))
            return

        color = _resolve_hex_color(data.get("color"), "#FFB547" if shape == "marker" else "#FF685C")
        fw = float(params.get("frame_w") or self.screen_w)
        fh = float(params.get("frame_h") or self.screen_h)

        if shape == "label":
            txt = str(params.get("text", "")).strip()
            if not txt:
                return
            nx = params.get("nx")
            ny = params.get("ny")
            if nx is not None and ny is not None:
                lx, ly = int(float(nx) * self.screen_w), int(float(ny) * self.screen_h)
            else:
                lx = int(float(params.get("x", 0)) / max(1.0, fw) * self.screen_w)
                ly = int(float(params.get("y", 0)) / max(1.0, fh) * self.screen_h)
            tid = self.canvas.create_text(lx, ly, text=txt, fill="#FFFFFF", font=("Segoe UI", 12, "bold"), anchor="nw")
            bbox = self.canvas.bbox(tid) or (lx, ly, lx + 80, ly + 24)
            rid = self.canvas.create_rectangle(
                bbox[0] - 10, bbox[1] - 5, bbox[2] + 10, bbox[3] + 5, fill="#111827", outline=color, width=2
            )
            self.canvas.tag_lower(rid, tid)
            self._extend_and_record([rid, tid], expiry)
            return

        npts = params.get("norm_points") or []
        pts: list[int] = []
        if npts:
            for pair in npts:
                if len(pair) >= 2:
                    pts.extend((int(float(pair[0]) * self.screen_w), int(float(pair[1]) * self.screen_h)))
        else:
            for pair in params.get("points") or []:
                if len(pair) >= 2:
                    pts.extend((
                        int(float(pair[0]) / max(1.0, fw) * self.screen_w),
                        int(float(pair[1]) / max(1.0, fh) * self.screen_h),
                    ))
        if len(pts) >= 4:
            width = max(2, int(round(float(params.get("width") or (22 if shape == "marker" else 5)))))
            lid = self.canvas.create_line(*pts, fill=color, width=width, capstyle="round", joinstyle="round", smooth=True)
            self._extend_and_record([lid], expiry)

    def _extend_and_record(self, ids: list[int], expiry: float) -> None:
        self._ink_items = [(old_ids, max(old_exp, expiry)) for old_ids, old_exp in self._ink_items]
        self._ink_items.append((ids, expiry))

    def _show_ripple(self, px: int, py: int) -> None:
        r = 18
        oid = self.canvas.create_oval(px - r, py - r, px + r, py + r, outline="#22D3EE", width=2)
        self._ink_items.append(([oid], time.monotonic() + 0.45))

    def _ui_tick(self) -> None:
        now = time.monotonic()
        # Drain incoming events from network thread
        while True:
            try:
                kind, payload = self.ui_queue.get_nowait()
            except queue.Empty:
                break
            if kind == "status":
                self._apply_status_badge(str(payload))
            elif kind == "live_state":
                if isinstance(payload, dict):
                    self._apply_live_state(bool(payload.get("on", False)), status_hint=payload.get("status_hint"))
                else:
                    self._apply_live_state(bool(payload), status_hint="Listening" if payload else "Paused")
            elif kind == "ink":
                self._apply_ink(payload)
            elif kind == "say":
                say_text = str(payload)
                if say_text.startswith("🎙"):
                    self._show_caption(say_text, 7000)
                else:
                    self._last_reply_text = say_text
                    if self.conversation_display_mode == "dialog":
                        # Assistant replies go only to the selected conversation display;
                        # do not also draw the temporary overlay caption box.
                        self._hide_reply()
                        self._show_conversation_dialog(say_text, autofit=True)
                    else:
                        self._hide_conversation_dialog()
                        self._show_reply(say_text)
            elif kind == "ripple":
                self._show_ripple(int(payload[0]), int(payload[1]))
            elif kind == "cursor":
                self._move_virtual_cursor(int(payload[0]), int(payload[1]), str(payload[2]))

        # Auto-expire on-screen drawings, virtual cursor & captions
        if self._ink_items:
            keep: list[tuple[list[int], float]] = []
            cursor_set = set(self._cursor_item_ids)
            for ids, exp in self._ink_items:
                if now >= exp:
                    for cid in ids:
                        self.canvas.delete(cid)
                    if cursor_set and cursor_set.intersection(ids):
                        self._cursor_item_ids.clear()
                        self._cursor_expiry = 0.0
                else:
                    keep.append((ids, exp))
            self._ink_items = keep

        if self._cursor_item_ids and now < self._cursor_expiry:
            cx, cy = self._cursor_pos
            tx, ty = self._cursor_target
            if abs(tx - cx) >= 1.0 or abs(ty - cy) >= 1.0:
                self._render_virtual_cursor_step()
        elif self._cursor_item_ids and now >= self._cursor_expiry:
            self._clear_virtual_cursor()

        if self._caption_ids and now >= self._caption_expiry:
            for cid in self._caption_ids:
                self.canvas.delete(cid)
            self._caption_ids.clear()

        if self._reply_visible and now >= self._reply_expiry:
            self._hide_reply()

        if sys.platform != "win32":
            self._refresh_overlay_platform_mask()

        if not self.stop_flag.is_set():
            if self._conv_window is not None:
                self._update_conversation_hover()
            self.root.after(40, self._ui_tick)

    def _hydrate_saved_settings_to_backend(self) -> None:
        saved = _load_saved_win_settings()
        if not saved:
            return
        http_base = self._http_base()
        cfg_payload: dict[str, Any] = {}
        if saved.get("dialect"):
            cfg_payload["dialect"] = str(saved["dialect"])
        if saved.get("url"):
            cfg_payload["url"] = _clean_ascii_field(str(saved["url"]))
        if saved.get("model"):
            cfg_payload["model"] = _clean_ascii_field(str(saved["model"]))
        if saved.get("token"):
            cfg_payload["token"] = _clean_ascii_field(str(saved["token"]))
        if "reply_language" in saved:
            cfg_payload["reply_language"] = str(saved["reply_language"])
        elif "ui_language" in saved:
            cfg_payload["reply_language"] = str(saved["ui_language"])
        if "virtual_cursor" in saved:
            cfg_payload["virtual_cursor"] = bool(saved["virtual_cursor"])
        asr_sec: dict[str, Any] = {}
        if saved.get("asr_mode"):
            asr_sec["mode"] = str(saved["asr_mode"])
        if saved.get("asr_api_key"):
            asr_sec["api_key"] = _clean_ascii_field(str(saved["asr_api_key"]))
        if asr_sec:
            cfg_payload["asr"] = asr_sec
        try:
            if cfg_payload:
                req1 = urllib.request.Request(
                    f"{http_base}/v1/config",
                    data=json.dumps(cfg_payload).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                _NO_PROXY_OPENER.open(req1, timeout=3.0).read()
            if saved.get("device_target"):
                req2 = urllib.request.Request(
                    f"{http_base}/v1/device",
                    data=json.dumps({"device_target": str(saved["device_target"])}).encode(),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                _NO_PROXY_OPENER.open(req2, timeout=3.0).read()
        except Exception as exc:
            print(f"[WIN-SETTINGS] Startup hydrate warning: {exc}", flush=True)

    async def _network_main(self) -> None:
        import websockets

        _ensure_loopback_no_proxy()
        self.net_loop = asyncio.get_running_loop()
        self.out_queue = asyncio.Queue()
        self._live_state_event = asyncio.Event()
        seq = 0
        t0 = time.monotonic()

        while not self.stop_flag.is_set():
            try:
                await asyncio.to_thread(self._hydrate_saved_settings_to_backend)
                async with websockets.connect(self.ws_url, max_size=24 * 1024 * 1024) as ws:
                    self.ui_queue.put(("status", "Listening" if self.live_on else "Paused"))
                    await ws.send(json.dumps({
                        "type": "session.create",
                        "id": "win_init",
                        "ts": 0.0,
                        "data": {
                            "client": "MiniSkydive-Windows/0.1",
                            "mode": "drive",
                            "modes": ["drive", "dry-run"],
                            "drive_consent": True,
                            "live": bool(self.live_on),
                            "capabilities": ["fresh_frame", "virtual_cursor"],
                            "displays": [{
                                "id": 1,
                                "width_pt": self.screen_w,
                                "height_pt": self.screen_h,
                                "scale": 1.0,
                                "origin": [0, 0],
                            }],
                        },
                    }))
                    if self.live_on:
                        await ws.send(json.dumps({"type": "live.start", "id": "win_live", "ts": 0.0, "data": {}}))
                    else:
                        await ws.send(json.dumps({"type": "live.stop", "id": "win_live_stop", "ts": 0.0, "data": {}}))

                    latest_sent_frame: dict[str, ScreenFrame | None] = {"frame": None}

                    async def sender_loop() -> None:
                        assert self.out_queue is not None
                        while not self.stop_flag.is_set():
                            kind, payload = await self.out_queue.get()
                            if kind == "json":
                                await ws.send(json.dumps(payload))
                            elif kind == "bytes":
                                await ws.send(payload)

                    async def screen_loop() -> None:
                        nonlocal seq
                        prev_gray: np.ndarray | None = None
                        last_emit = 0.0
                        while not self.stop_flag.is_set():
                            # When Live is paused, upload at most one silent baseline frame (`change_ratio=0.0`)
                            # so manual text tasks have an initial screen reference, then suspend passive capture
                            # until Live is resumed (on-demand `media.frame.request` remains active!).
                            if not self.live_on and latest_sent_frame["frame"] is not None:
                                prev_gray = None
                                assert self._live_state_event is not None
                                self._live_state_event.clear()
                                if not self.live_on and not self.stop_flag.is_set():
                                    try:
                                        await asyncio.wait_for(self._live_state_event.wait(), timeout=0.5)
                                    except TimeoutError:
                                        pass
                                continue
                            await asyncio.sleep(0.24)
                            try:
                                frame = await asyncio.to_thread(
                                    capture_windows_screen,
                                    max_edge=self.max_edge,
                                    jpeg_quality=58,
                                    seq=seq + 1,
                                )
                            except Exception:
                                continue
                            with Image.open(io.BytesIO(frame.jpeg_bytes)) as im:
                                gray = np.asarray(im.convert("L").resize((64, 36)), dtype=np.int16)
                            now = time.monotonic()
                            if not self.live_on:
                                ratio = 0.0
                            else:
                                ratio = _compute_masked_screen_diff(prev_gray, gray)
                                if prev_gray is not None and ratio < 0.005 and (now - last_emit) < 2.0:
                                    continue
                            prev_gray = gray
                            last_emit = now
                            seq += 1
                            latest_sent_frame["frame"] = frame
                            pkt = MEDIA_HEADER.pack(1, now - t0, seq) + frame.jpeg_bytes
                            await ws.send(pkt)
                            await ws.send(json.dumps({
                                "type": "media.frame.meta",
                                "data": {
                                    "seq": seq,
                                    "display": 1,
                                    "width": frame.width,
                                    "height": frame.height,
                                    "change_ratio": round(ratio, 4),
                                },
                            }))

                    async def mic_loop() -> None:
                        try:
                            import sounddevice as sd
                        except ImportError:
                            return
                        loop = asyncio.get_running_loop()
                        aud_seq = 0
                        # Probe compatible Windows WASAPI / DirectSound sample rates cleanly (24kHz -> device default -> 48k -> 44.1k -> 16k)
                        candidate_rates: list[int] = [24000]
                        try:
                            dev_info = sd.query_devices(kind="input")
                            if isinstance(dev_info, dict) and dev_info.get("default_samplerate"):
                                dr = int(round(float(dev_info["default_samplerate"])))
                                if dr > 0 and dr not in candidate_rates:
                                    candidate_rates.append(dr)
                        except Exception:
                            pass
                        for r_fallback in (48000, 44100, 16000):
                            if r_fallback not in candidate_rates:
                                candidate_rates.append(r_fallback)

                        warned_unavailable = False
                        while not self.stop_flag.is_set():
                            # Release OS microphone stream completely whenever Live is OFF / paused
                            if not self.live_on:
                                assert self._live_state_event is not None
                                self._live_state_event.clear()
                                if not self.live_on and not self.stop_flag.is_set():
                                    try:
                                        await asyncio.wait_for(self._live_state_event.wait(), timeout=0.5)
                                    except TimeoutError:
                                        pass
                                continue

                            audio_q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=48)

                            def cb(indata: Any, _frames: int, _time_info: Any, _status: Any) -> None:
                                if self.live_on and not self.stop_flag.is_set():
                                    data = bytes(indata)
                                    try:
                                        loop.call_soon_threadsafe(audio_q.put_nowait, data)
                                    except Exception:
                                        pass

                            opened_rate: int | None = None
                            last_exc: Exception | None = None
                            for rate_try in candidate_rates:
                                if not self.live_on or self.stop_flag.is_set():
                                    break
                                try:
                                    blk = max(256, int(round(rate_try * 0.04)))
                                    with sd.RawInputStream(samplerate=rate_try, blocksize=blk, channels=1, dtype="int16", callback=cb):
                                        opened_rate = rate_try
                                        warned_unavailable = False
                                        while self.live_on and not self.stop_flag.is_set():
                                            try:
                                                pcm = await asyncio.wait_for(audio_q.get(), timeout=0.12)
                                            except TimeoutError:
                                                continue
                                            if not self.live_on:
                                                break
                                            if opened_rate != 24000:
                                                pcm = resample_pcm16(pcm, opened_rate, 24000)
                                            aud_seq += 1
                                            pkt = MEDIA_HEADER.pack(2, time.monotonic() - t0, aud_seq) + pcm
                                            await ws.send(pkt)
                                    break
                                except asyncio.CancelledError:
                                    raise
                                except Exception as exc:
                                    last_exc = exc
                            if opened_rate is None and self.live_on and not self.stop_flag.is_set():
                                if not warned_unavailable:
                                    warned_unavailable = True
                                    print(f"[WIN-AUDIO] Microphone stream unavailable: {last_exc}", flush=True)
                                    self.ui_queue.put(("say", self._t("mic_unavailable")))
                                await asyncio.sleep(2.0)

                    tasks = [
                        asyncio.create_task(sender_loop()),
                        asyncio.create_task(screen_loop()),
                        asyncio.create_task(mic_loop()),
                    ]
                    try:
                        async for raw in ws:
                            if not isinstance(raw, str):
                                continue
                            msg = json.loads(raw)
                            etype = msg.get("type", "")
                            d = msg.get("data") or {}
                            if etype == "session.created":
                                self.session_id = str(d.get("session") or "")
                            elif etype == "live.state":
                                on_val = bool(d.get("on", False))
                                self.live_on = on_val
                                if self._live_state_event is not None:
                                    self._live_state_event.set()
                                self.ui_queue.put(("live_state", {"on": on_val, "status_hint": "Listening" if on_val else "Paused"}))
                            elif etype == "computer.label.updated":
                                lbl = d.get("detail") or d.get("label") or ("Listening" if self.live_on else "Paused")
                                if not self.live_on and str(lbl).lower() in ("idle", "listening"):
                                    lbl = "Paused"
                                self.ui_queue.put(("status", lbl))
                            elif etype == "live.activity":
                                if d.get("active"):
                                    self.ui_queue.put(("status", "Hearing"))
                            elif etype == "live.transcript":
                                t_txt = str(d.get("text") or "").strip()
                                if t_txt:
                                    self.ui_queue.put(("say", f"🎙 {t_txt}"))
                            elif etype == "ink.draw":
                                self.ui_queue.put(("ink", d))
                            elif etype == "say":
                                self.ui_queue.put(("say", d.get("text", "")))
                            elif etype == "cursor.move":
                                nx_val = d.get("nx")
                                ny_val = d.get("ny")
                                if isinstance(nx_val, (int, float)) and isinstance(ny_val, (int, float)):
                                    cx = int(float(nx_val) * self.screen_w)
                                    cy = int(float(ny_val) * self.screen_h)
                                    self.ui_queue.put(("cursor", (cx, cy, str(d.get("verb") or "move"))))
                            elif etype == "error":
                                err_msg = str(d.get("message") or "").strip()
                                if err_msg:
                                    self.ui_queue.put(("say", err_msg[:180]))
                            elif etype == "media.frame.request":
                                req_id = d.get("request_id", "")
                                try:
                                    seq += 1
                                    fresh = await asyncio.to_thread(
                                        capture_windows_screen,
                                        max_edge=self.max_edge,
                                        jpeg_quality=58,
                                        seq=seq,
                                    )
                                    latest_sent_frame["frame"] = fresh
                                    await ws.send(MEDIA_HEADER.pack(1, time.monotonic() - t0, seq) + fresh.jpeg_bytes)
                                    await ws.send(json.dumps({
                                        "type": "media.frame.result",
                                        "data": {"request_id": req_id, "ok": True, "seq": seq},
                                    }))
                                except Exception:
                                    await ws.send(json.dumps({
                                        "type": "media.frame.result",
                                        "data": {"request_id": req_id, "ok": False},
                                    }))
                            elif etype == "computer.commands":
                                results = []
                                for item in d.get("cmds") or []:
                                    cid = item.get("cmd_id", "")
                                    line = str(item.get("line", ""))
                                    # Wire lines from SkydiveAppSession are translated into frame pixels
                                    wire_norm = line.strip()
                                    if wire_norm.startswith("double "):
                                        wire_norm = "double_click " + wire_norm[7:]
                                    elif wire_norm.startswith("click ") and wire_norm.endswith(" right"):
                                        wire_norm = "right_click " + wire_norm[6:-6].strip()
                                    parsed = parse_action_line(wire_norm)
                                    ok, err = True, None
                                    t_exec0 = time.perf_counter()
                                    if parsed is not None:
                                        tgt = item.get("target")
                                        f_ref = latest_sent_frame["frame"]
                                        if tgt and f_ref and f_ref.width > 0:
                                            rx = int(float(tgt.get("x", 0)) / f_ref.width * self.screen_w)
                                            ry = int(float(tgt.get("y", 0)) / f_ref.height * self.screen_h)
                                            self.ui_queue.put(("cursor", (rx, ry, parsed.verb)))
                                            if parsed.verb in ("click", "double_click", "right_click", "drag"):
                                                self.ui_queue.put(("ripple", (rx, ry)))
                                        res = await self.executor.execute(parsed, latest_sent_frame["frame"])
                                        ok, err = res.ok, res.error
                                        if not ok and err and "Windows UIPI" in str(err):
                                            self.ui_queue.put(("say", self._t("admin_target")))
                                    exec_ms = round((time.perf_counter() - t_exec0) * 1000.0, 1)
                                    results.append({"cmd_id": cid, "ok": ok, "error": err, "exec_ms": exec_ms, "at": time.time()})
                                await ws.send(json.dumps({"type": "computer.command.results", "data": {"results": results}}))
                    finally:
                        for t in tasks:
                            t.cancel()
                        await asyncio.gather(*tasks, return_exceptions=True)
            except Exception:
                self.ui_queue.put(("status", "Offline"))
                await asyncio.sleep(1.5)

    def run(self) -> None:
        net_thread = threading.Thread(target=lambda: asyncio.run(self._network_main()), daemon=True)
        net_thread.start()
        self.root.after(40, self._ui_tick)
        self.root.mainloop()
        self.stop_flag.set()


class _HeadlessTkStub:
    """Minimal UI stub used when a minimal Python distribution lacks `_tkinter` (falls back to Edge/Browser `--app` UI)."""

    class _Widget:
        def __init__(self, *_a: Any, **_kw: Any) -> None:
            self._text = str(_kw.get("text", ""))
            self.config_kwargs: dict[str, Any] = dict(_kw)

        def pack(self, *_a: Any, **_kw: Any) -> None: pass
        def pack_forget(self) -> None: pass
        def bind(self, *_a: Any, **_kw: Any) -> None: pass
        def configure(self, **_kw: Any) -> None:
            self.config_kwargs.update(_kw)
            if "text" in _kw:
                self._text = str(_kw["text"])
        def title(self, *_a: Any) -> None: pass
        def overrideredirect(self, *_a: Any) -> None: pass
        def attributes(self, *_a: Any) -> None: pass
        def wm_attributes(self, *_a: Any) -> None: pass
        def geometry(self, *_a: Any) -> None: pass
        def update_idletasks(self) -> None: pass
        def winfo_id(self) -> int: return 0
        def winfo_x(self) -> int: return 0
        def winfo_y(self) -> int: return 0
        def insert(self, *_a: Any) -> None: pass
        def get(self) -> str: return self._text
        def delete(self, *_a: Any) -> None: self._text = ""
        def create_text(self, *_a: Any, **_kw: Any) -> int: return 1
        def create_rectangle(self, *_a: Any, **_kw: Any) -> int: return 2
        def create_line(self, *_a: Any, **_kw: Any) -> int: return 3
        def create_oval(self, *_a: Any, **_kw: Any) -> int: return 4
        def bbox(self, *_a: Any) -> tuple[int, int, int, int]: return (0, 0, 100, 24)
        def tag_lower(self, *_a: Any) -> None: pass

    class StringVar:
        def __init__(self, value: str = "") -> None: self._v = value
        def get(self) -> str: return self._v
        def set(self, v: str) -> None: self._v = v

    class Tk(_Widget):
        def __init__(self) -> None:
            super().__init__()
            self._stopped = False

        def after(self, ms: int, fn: Any) -> None:
            if not self._stopped:
                t = threading.Timer(ms / 1000.0, fn)
                t.daemon = True
                t.start()

        def mainloop(self) -> None:
            while not self._stopped:
                time.sleep(0.2)

        def destroy(self) -> None:
            self._stopped = True

    Toplevel = Frame = Label = Entry = Button = Radiobutton = Canvas = _Widget


def _load_tk_or_fallback(http_console_url: str) -> Any:
    try:
        import tkinter as tk

        return tk, False
    except Exception as exc:
        print(f"[WIN-UI] tkinter unavailable ({exc}); opening Web Console at {http_console_url}", flush=True)
        try:
            webbrowser.open(http_console_url)
        except Exception:
            pass
        return _HeadlessTkStub, True


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    ap = argparse.ArgumentParser(description="MiniSkydive Native Windows Companion")
    ap.add_argument("--url", default="ws://127.0.0.1:8790/v1/session")
    ap.add_argument("--max-edge", type=int, default=1280)
    ap.add_argument("--owns-backend", action="store_true", help="Shut down launcher-spawned local backend on Quit if no other sessions are active")
    args = ap.parse_args()
    http_console = args.url.replace("wss://", "https://").replace("ws://", "http://").split("/v1/")[0] + "/console"
    tk_mod, _ = _load_tk_or_fallback(http_console)
    MiniSkydiveWindowsClient(
        args.url,
        max_edge=args.max_edge,
        tk_module=tk_mod,
        owns_backend=bool(args.owns_backend),
    ).run()


if __name__ == "__main__":
    main()
