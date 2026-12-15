"""Screen reader accessibility helpers for NVDA, JAWS for Windows, and Windows UIA."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wintypes
import glob
import os
import sys
import threading
from pathlib import Path
from typing import Callable, Optional

import wx


# Windows UIA constants for UiaRaiseNotificationEvent
_NOTIFICATION_KIND_ACTION_COMPLETED = 2
_NOTIFICATION_PROCESSING_MOST_RECENT = 1
_NOTIFICATION_PROCESSING_CURRENT_THEN_MOST_RECENT = 2


def _is_process_running(target_exe_lower: str) -> bool:
    """Check running processes via Toolhelp32Snapshot without spawning subprocesses."""
    if os.name != "nt":
        return False

    TH32CS_SNAPPROCESS = 0x00000002

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.windll.kernel32
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == wintypes.HANDLE(-1).value:
        return False
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            return False
        while True:
            if entry.szExeFile.lower() == target_exe_lower:
                return True
            if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                break
        return False
    finally:
        kernel32.CloseHandle(snap)


class ScreenReaderAnnouncer:
    """Speaks live status updates to NVDA, JAWS for Windows, or Windows UIA."""

    def __init__(self, frame: wx.Window) -> None:
        self._frame = frame
        self.enabled: bool = True
        self._lock = threading.Lock()

        self._jfw_dll = None
        self._nvda_dll = None
        self._uia_dll = None
        self._uia_ready = False

        self._init_backends()

    def _init_backends(self) -> None:
        if os.name != "nt":
            return

        # 1. JAWS jfwapi.dll (search installed JAWS folders, newest first)
        jaws_candidates = sorted(
            glob.glob(r"C:\Program Files\Freedom Scientific\JAWS\*\jfwapi.dll"),
            reverse=True,
        )
        for dll_path in jaws_candidates:
            try:
                dll = ctypes.WinDLL(dll_path)
                dll.JFWSayString.argtypes = [wintypes.LPCWSTR, wintypes.BOOL]
                dll.JFWSayString.restype = wintypes.BOOL
                self._jfw_dll = dll
                break
            except Exception:
                continue

        # 2. NVDA controller client DLL (if bundled or on PATH / NVDA dir)
        exe_dir = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
        nvda_candidates = [
            exe_dir / "nvdaControllerClient64.dll",
            Path(__file__).resolve().parent / "nvdaControllerClient64.dll",
            Path(r"C:\Program Files\NVDA\nvdaControllerClient64.dll"),
            Path(r"C:\Program Files (x86)\NVDA\nvdaControllerClient64.dll"),
        ]
        for p in nvda_candidates:
            if p.exists():
                try:
                    dll = ctypes.WinDLL(str(p))
                    dll.nvdaController_testIfRunning.restype = ctypes.c_ulong
                    dll.nvdaController_speakText.argtypes = [wintypes.LPCWSTR]
                    dll.nvdaController_speakText.restype = ctypes.c_ulong
                    dll.nvdaController_cancelSpeech.restype = ctypes.c_ulong
                    self._nvda_dll = dll
                    break
                except Exception:
                    continue

        # 3. Windows UI Automation Notification API (Windows 10/11 built-in; works with NVDA & JAWS)
        try:
            uia = ctypes.windll.UIAutomationCore
            uia.UiaHostProviderFromHwnd.argtypes = [wintypes.HWND, ctypes.POINTER(ctypes.c_void_p)]
            uia.UiaHostProviderFromHwnd.restype = ctypes.c_long
            uia.UiaRaiseNotificationEvent.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.LPCWSTR,
                wintypes.LPCWSTR,
            ]
            uia.UiaRaiseNotificationEvent.restype = ctypes.c_long
            self._uia_dll = uia
            self._uia_ready = True
        except Exception:
            self._uia_ready = False

    def detect_active_reader(self) -> str:
        """Return name of active screen reader if detected."""
        if _is_process_running("jfw.exe"):
            return "JAWS"
        if _is_process_running("nvda.exe"):
            return "NVDA"
        if _is_process_running("narrator.exe"):
            return "Narrator"
        return "UIA"

    def announce(self, text: str, interrupt: bool = True) -> None:
        """Speak text via JAWS, NVDA, or Windows UIA Notification."""
        if not self.enabled or not text or os.name != "nt":
            return

        clean = text.strip()
        if not clean:
            return

        with self._lock:
            # Prefer direct JAWS API when JAWS is actively running
            if self._jfw_dll is not None and _is_process_running("jfw.exe"):
                try:
                    if self._jfw_dll.JFWSayString(clean, bool(interrupt)):
                        return
                except Exception:
                    pass

            # Prefer direct NVDA controller DLL if available & NVDA running
            if self._nvda_dll is not None:
                try:
                    if self._nvda_dll.nvdaController_testIfRunning() == 0:
                        if interrupt:
                            self._nvda_dll.nvdaController_cancelSpeech()
                        if self._nvda_dll.nvdaController_speakText(clean) == 0:
                            return
                except Exception:
                    pass

            # Universal Windows 10/11 UIA Notification (heard by NVDA, JAWS, and Narrator)
            if self._uia_ready and self._uia_dll is not None:
                self._raise_uia_notification(clean, interrupt=interrupt)

    def _raise_uia_notification(self, text: str, interrupt: bool = True) -> None:
        try:
            hwnd = self._frame.GetHandle()
            if not hwnd:
                return
            provider = ctypes.c_void_p()
            hr = self._uia_dll.UiaHostProviderFromHwnd(wintypes.HWND(hwnd), ctypes.byref(provider))
            if hr != 0 or not provider.value:
                return
            try:
                proc_mode = (
                    _NOTIFICATION_PROCESSING_MOST_RECENT
                    if interrupt
                    else _NOTIFICATION_PROCESSING_CURRENT_THEN_MOST_RECENT
                )
                self._uia_dll.UiaRaiseNotificationEvent(
                    provider,
                    _NOTIFICATION_KIND_ACTION_COMPLETED,
                    proc_mode,
                    text,
                    "SoundTubePlayerStatus",
                )
            finally:
                # Release IUnknown (vtable index 2 on x64 COM)
                self._release_com_ptr(provider)
        except Exception:
            pass

    @staticmethod
    def _release_com_ptr(ptr: ctypes.c_void_p) -> None:
        if not ptr.value:
            return
        try:
            vtable = ctypes.cast(ptr.value, ctypes.POINTER(ctypes.c_void_p))
            release_fn_type = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
            release_fn = release_fn_type(vtable[2])
            release_fn(ptr.value)
        except Exception:
            pass


class CustomValueAccessible(wx.Accessible):
    """Exposes human-readable Name, Value, and Description to MSAA/UIA screen readers."""

    def __init__(
        self,
        win: wx.Window,
        name_fn: Optional[Callable[[], str]] = None,
        value_fn: Optional[Callable[[], str]] = None,
        desc_fn: Optional[Callable[[], str]] = None,
    ) -> None:
        super().__init__(win)
        self._name_fn = name_fn
        self._value_fn = value_fn
        self._desc_fn = desc_fn

    def GetName(self, childId: int):
        if childId == 0 and self._name_fn is not None:
            return (wx.ACC_OK, self._name_fn())
        return (wx.ACC_NOT_IMPLEMENTED, "")

    def GetValue(self, childId: int):
        if childId == 0 and self._value_fn is not None:
            return (wx.ACC_OK, self._value_fn())
        return (wx.ACC_NOT_IMPLEMENTED, "")

    def GetDescription(self, childId: int):
        if childId == 0 and self._desc_fn is not None:
            return (wx.ACC_OK, self._desc_fn())
        return (wx.ACC_NOT_IMPLEMENTED, "")
