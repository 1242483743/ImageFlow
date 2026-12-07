"""Keep Windows move and resize behavior with a client-drawn toolbar."""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QAbstractButton

WM_NCCALCSIZE, WM_NCHITTEST = 0x0083, 0x0084
WM_NCACTIVATE = 0x0086
WM_GETMINMAXINFO = 0x0024
HTCLIENT, HTCAPTION = 1, 2
HTLEFT, HTRIGHT, HTTOP, HTTOPLEFT, HTTOPRIGHT = 10, 11, 12, 13, 14
HTBOTTOM, HTBOTTOMLEFT, HTBOTTOMRIGHT = 15, 16, 17
WS_CAPTION, WS_THICKFRAME, WS_SYSTEM_BUTTONS = 0x00C00000, 0x00040000, 0x000B0000
GWL_STYLE = -16


class MonitorInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("monitor", wintypes.RECT), ("work", wintypes.RECT),
                ("flags", wintypes.DWORD)]


class MinMaxInfo(ctypes.Structure):
    _fields_ = [(name, wintypes.POINT) for name in ("reserved", "max_size", "max_position", "min_track", "max_track")]


class WindowsFrame:
    def __init__(self, window):
        self.window = window
        self.ready = False

    def apply(self):
        if sys.platform != "win32" or self.ready:
            return
        api = self.api = ctypes.WinDLL("user32")
        api.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
        api.SetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.LONG)
        api.GetWindowRect.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.RECT))
        api.ScreenToClient.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.POINT))
        api.IsZoomed.argtypes = (wintypes.HWND,)
        api.IsIconic.argtypes = (wintypes.HWND,)
        api.DefWindowProcW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
        api.DefWindowProcW.restype = ctypes.c_ssize_t
        api.MonitorFromWindow.argtypes = (wintypes.HWND, wintypes.DWORD)
        api.MonitorFromWindow.restype = wintypes.HMONITOR
        api.GetMonitorInfoW.argtypes = (wintypes.HMONITOR, ctypes.POINTER(MonitorInfo))
        api.SetWindowPos.argtypes = (wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int, wintypes.UINT)
        handle = int(self.window.winId())
        self.ready = True
        style = api.GetWindowLongW(handle, GWL_STYLE)
        api.SetWindowLongW(handle, GWL_STYLE, (style & ~WS_CAPTION) | WS_THICKFRAME | WS_SYSTEM_BUTTONS)
        api.SetWindowPos(handle, None, 0, 0, 0, 0, 0x0037)

    def event(self, kind, address):
        if not self.ready or kind != b"windows_generic_MSG":
            return False, 0
        msg = wintypes.MSG.from_address(int(address))
        if msg.message == WM_GETMINMAXINFO:
            return self.maximize_to_work_area(msg), 0
        if msg.message == WM_NCCALCSIZE:
            return True, 0
        if msg.message == WM_NCACTIVATE and not self.api.IsIconic(msg.hWnd):
            # Keep the native activation state without painting over the toolbar.
            return True, self.api.DefWindowProcW(msg.hWnd, msg.message, msg.wParam, -1)
        if msg.message == WM_NCHITTEST:
            return True, self.hit_test(msg)
        return False, 0

    def maximize_to_work_area(self, msg):
        monitor = MonitorInfo(size=ctypes.sizeof(MonitorInfo))
        handle = self.api.MonitorFromWindow(msg.hWnd, 2)
        if not self.api.GetMonitorInfoW(handle, ctypes.byref(monitor)):
            return False
        limits = MinMaxInfo.from_address(msg.lParam)
        screen, work = monitor.monitor, monitor.work
        limits.max_position = wintypes.POINT(work.left - screen.left, work.top - screen.top)
        limits.max_size = wintypes.POINT(work.right - work.left, work.bottom - work.top)
        scale = self.window.devicePixelRatioF()
        limits.min_track = wintypes.POINT(round(self.window.minimumWidth() * scale),
                                         round(self.window.minimumHeight() * scale))
        return True

    def hit_test(self, msg):
        x = ctypes.c_short(msg.lParam & 0xffff).value
        y = ctypes.c_short((msg.lParam >> 16) & 0xffff).value
        rect = wintypes.RECT()
        self.api.GetWindowRect(msg.hWnd, ctypes.byref(rect))
        scale = self.window.devicePixelRatioF()
        edge = round(5 * scale)
        if not self.api.IsZoomed(msg.hWnd):
            left, right = x < rect.left + edge, x >= rect.right - edge
            top, bottom = y < rect.top + edge, y >= rect.bottom - edge
            if top:
                return HTTOPLEFT if left else HTTOPRIGHT if right else HTTOP
            if bottom:
                return HTBOTTOMLEFT if left else HTBOTTOMRIGHT if right else HTBOTTOM
            if left or right:
                return HTLEFT if left else HTRIGHT
        native_point = wintypes.POINT(x, y)
        self.api.ScreenToClient(msg.hWnd, ctypes.byref(native_point))
        client = QPoint(round(native_point.x / scale), round(native_point.y / scale))
        header = self.window.header
        if header.geometry().contains(client):
            target = header.childAt(header.mapFrom(self.window, client))
            if not isinstance(target, QAbstractButton):
                return HTCAPTION
        return HTCLIENT
