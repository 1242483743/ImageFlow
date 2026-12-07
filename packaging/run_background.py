"""Launch a Windows verification process on a desktop that stays out of view."""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from ctypes import wintypes
from uuid import uuid4


class StartupInfo(ctypes.Structure):
    _fields_ = [
        ("size", wintypes.DWORD), ("reserved", wintypes.LPWSTR), ("desktop", wintypes.LPWSTR),
        ("title", wintypes.LPWSTR),
        *((name, wintypes.DWORD) for name in ("x", "y", "width", "height", "cols", "rows", "fill", "flags")),
        ("show", wintypes.WORD), ("reserved_bytes", wintypes.WORD), ("reserved_data", wintypes.LPVOID),
        ("stdin", wintypes.HANDLE), ("stdout", wintypes.HANDLE), ("stderr", wintypes.HANDLE),
    ]


class ProcessInfo(ctypes.Structure):
    _fields_ = [("process", wintypes.HANDLE), ("thread", wintypes.HANDLE),
                ("process_id", wintypes.DWORD), ("thread_id", wintypes.DWORD)]


def run(arguments):
    user = ctypes.WinDLL("user32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    user.CreateDesktopW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPVOID,
                                   wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID)
    user.CreateDesktopW.restype = wintypes.HANDLE
    user.CloseDesktop.argtypes = (wintypes.HANDLE,)
    kernel.CreateProcessW.argtypes = (wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.LPVOID, wintypes.LPVOID,
                                     wintypes.BOOL, wintypes.DWORD, wintypes.LPVOID, wintypes.LPCWSTR,
                                     ctypes.POINTER(StartupInfo), ctypes.POINTER(ProcessInfo))
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)

    name = "ImageFlow-QA-" + uuid4().hex
    desktop = user.CreateDesktopW(name, None, None, 0, 0x01FF, None)
    if not desktop:
        raise ctypes.WinError(ctypes.get_last_error())
    os.environ["IMAGEFLOW_QA_DESKTOP"] = name
    try:
        startup = StartupInfo(size=ctypes.sizeof(StartupInfo), desktop=name)
        process = ProcessInfo()
        command = ctypes.create_unicode_buffer(subprocess.list2cmdline(arguments))
        if not kernel.CreateProcessW(arguments[0], command, None, None, False, 0x08000000,
                                     None, None, ctypes.byref(startup), ctypes.byref(process)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            kernel.WaitForSingleObject(process.process, 0xFFFFFFFF)
            status = wintypes.DWORD()
            if not kernel.GetExitCodeProcess(process.process, ctypes.byref(status)):
                raise ctypes.WinError(ctypes.get_last_error())
            return status.value
        finally:
            kernel.CloseHandle(process.thread)
            kernel.CloseHandle(process.process)
    finally:
        user.CloseDesktop(desktop)


if __name__ == "__main__":
    raise SystemExit(run(sys.argv[1:]))
