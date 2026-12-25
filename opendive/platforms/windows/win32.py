"""Thin ctypes bindings for the Win32 calls OpenDive uses (no pywin32 needed).

Importing this module is safe on every OS: the DLLs are loaded on Windows only, so the pure logic in this
package (key maps, coordinate maths, launcher index) can be unit-tested anywhere.
"""
from __future__ import annotations

import contextlib
import ctypes
import logging
import os
import sys
from ctypes import wintypes as wt
from dataclasses import dataclass

log = logging.getLogger("opendive.win32")

IS_WINDOWS = sys.platform == "win32"
WINFUNCTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)

LRESULT = ctypes.c_ssize_t
ULONG_PTR = ctypes.c_size_t
WNDPROC = WINFUNCTYPE(LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
WNDENUMPROC = WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
MONITORENUMPROC = WINFUNCTYPE(wt.BOOL, wt.HMONITOR, wt.HDC, ctypes.POINTER(wt.RECT), wt.LPARAM)

# ---- constants
SM_XVIRTUALSCREEN, SM_YVIRTUALSCREEN, SM_CXVIRTUALSCREEN, SM_CYVIRTUALSCREEN = 76, 77, 78, 79
SM_SWAPBUTTON = 23
MONITORINFOF_PRIMARY = 1
WS_POPUP, WS_VISIBLE, WS_CHILD, WS_BORDER = 0x80000000, 0x10000000, 0x40000000, 0x00800000
WS_EX_TOPMOST, WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW = 0x8, 0x20, 0x80
WS_EX_LAYERED, WS_EX_NOACTIVATE = 0x80000, 0x08000000
GWL_EXSTYLE = -20
HWND_TOPMOST, HWND_MESSAGE = -1, -3
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_SHOWWINDOW, SWP_NOOWNERZORDER = 0x1, 0x2, 0x10, 0x40, 0x200
SW_HIDE, SW_SHOWNORMAL, SW_MAXIMIZE, SW_SHOWNOACTIVATE, SW_MINIMIZE, SW_RESTORE = 0, 1, 3, 4, 6, 9
WDA_NONE, WDA_EXCLUDEFROMCAPTURE = 0x0, 0x11
ULW_ALPHA, AC_SRC_ALPHA = 0x2, 0x1
SRCCOPY, CAPTUREBLT = 0x00CC0020, 0x40000000
WM_DESTROY, WM_CLOSE, WM_QUIT, WM_SETTINGCHANGE = 0x2, 0x10, 0x12, 0x1A
WM_MOUSEACTIVATE, WM_SETFONT, WM_NULL = 0x21, 0x30, 0x0
WM_DISPLAYCHANGE, WM_INPUT, WM_KEYDOWN, WM_CHAR, WM_COMMAND, WM_TIMER = 0x7E, 0xFF, 0x100, 0x102, 0x111, 0x113
WM_MOUSEMOVE, WM_LBUTTONDOWN, WM_LBUTTONUP, WM_RBUTTONUP, WM_MOUSELEAVE = 0x200, 0x201, 0x202, 0x205, 0x2A3
WM_LBUTTONDBLCLK, WM_CONTEXTMENU = 0x203, 0x7B
WM_DPICHANGED, WM_HOTKEY, WM_USER, WM_APP = 0x2E0, 0x312, 0x400, 0x8000
WM_ACTIVATE, WM_KILLFOCUS, WM_CTLCOLOREDIT, WM_SETCURSOR, WM_QUERYENDSESSION = 0x6, 0x8, 0x133, 0x20, 0x11
MA_NOACTIVATE = 3
TME_LEAVE = 2
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_WIN, MOD_NOREPEAT = 0x1, 0x2, 0x4, 0x8, 0x4000
ERROR_HOTKEY_ALREADY_REGISTERED, ERROR_ALREADY_EXISTS = 1409, 183
INPUT_MOUSE, INPUT_KEYBOARD = 0, 1
KEYEVENTF_EXTENDEDKEY, KEYEVENTF_KEYUP, KEYEVENTF_UNICODE = 0x1, 0x2, 0x4
MOUSEEVENTF_MOVE, MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP = 0x1, 0x2, 0x4
MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP = 0x8, 0x10, 0x20, 0x40
MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, MOUSEEVENTF_WHEEL, MOUSEEVENTF_HWHEEL = 0x80, 0x100, 0x800, 0x1000
MOUSEEVENTF_VIRTUALDESK, MOUSEEVENTF_ABSOLUTE = 0x4000, 0x8000
WHEEL_DELTA = 120
RIDEV_INPUTSINK, RIDEV_REMOVE, RID_INPUT, RIM_TYPEKEYBOARD, RI_KEY_BREAK = 0x100, 0x1, 0x10000003, 1, 1
PROCESS_QUERY_LIMITED_INFORMATION, TOKEN_QUERY = 0x1000, 0x8
TOKEN_INTEGRITY_LEVEL, SECURITY_MANDATORY_HIGH_RID = 25, 0x3000
QS_ALLINPUT, MWMO_INPUTAVAILABLE, WAIT_TIMEOUT, PM_REMOVE = 0x4FF, 0x4, 0x102, 1
NIM_ADD, NIM_MODIFY, NIM_DELETE, NIF_MESSAGE, NIF_ICON, NIF_TIP, NIF_INFO = 0, 1, 2, 1, 2, 4, 16
MF_STRING, MF_GRAYED, MF_CHECKED, MF_SEPARATOR, MFT_RADIOCHECK = 0x0, 0x1, 0x8, 0x800, 0x200
TPM_RETURNCMD, TPM_RIGHTBUTTON, TPM_NONOTIFY = 0x100, 0x2, 0x80
IMAGE_ICON, LR_LOADFROMFILE, LR_DEFAULTSIZE, IDC_ARROW, IDC_HAND, IDI_APPLICATION = 1, 0x10, 0x40, 32512, 32649, 32512
DWMWA_CLOAKED, DWMWA_EXTENDED_FRAME_BOUNDS = 14, 9
SPI_GETFOREGROUNDLOCKTIMEOUT = 0x2000


# ---- structures
class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wt.LONG), ("dy", wt.LONG), ("mouseData", wt.DWORD), ("dwFlags", wt.DWORD),
                ("time", wt.DWORD), ("dwExtraInfo", ULONG_PTR)]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wt.WORD), ("wScan", wt.WORD), ("dwFlags", wt.DWORD), ("time", wt.DWORD),
                ("dwExtraInfo", ULONG_PTR)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT)]


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", wt.DWORD), ("u", _INPUTUNION)]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [("cbSize", wt.UINT), ("style", wt.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wt.HINSTANCE), ("hIcon", wt.HANDLE),
                ("hCursor", wt.HANDLE), ("hbrBackground", wt.HANDLE), ("lpszMenuName", wt.LPCWSTR),
                ("lpszClassName", wt.LPCWSTR), ("hIconSm", wt.HANDLE)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte), ("SourceConstantAlpha", ctypes.c_ubyte),
                ("AlphaFormat", ctypes.c_ubyte)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG), ("biPlanes", wt.WORD),
                ("biBitCount", wt.WORD), ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG), ("biClrUsed", wt.DWORD),
                ("biClrImportant", wt.DWORD)]


class MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("rcMonitor", wt.RECT), ("rcWork", wt.RECT), ("dwFlags", wt.DWORD),
                ("szDevice", wt.WCHAR * 32)]


class TRACKMOUSEEVENT(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("dwFlags", wt.DWORD), ("hwndTrack", wt.HWND), ("dwHoverTime", wt.DWORD)]


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [("usUsagePage", wt.USHORT), ("usUsage", wt.USHORT), ("dwFlags", wt.DWORD), ("hwndTarget", wt.HWND)]


class RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [("dwType", wt.DWORD), ("dwSize", wt.DWORD), ("hDevice", wt.HANDLE), ("wParam", wt.WPARAM)]


class RAWKEYBOARD(ctypes.Structure):
    _fields_ = [("MakeCode", wt.USHORT), ("Flags", wt.USHORT), ("Reserved", wt.USHORT), ("VKey", wt.USHORT),
                ("Message", wt.UINT), ("ExtraInformation", wt.ULONG)]


class RAWINPUT_KB(ctypes.Structure):
    _fields_ = [("header", RAWINPUTHEADER), ("keyboard", RAWKEYBOARD), ("_pad", ctypes.c_ubyte * 32)]


class RAWMOUSE(ctypes.Structure):
    _fields_ = [("usFlags", wt.USHORT), ("_align", wt.USHORT), ("usButtonFlags", wt.USHORT), ("usButtonData", wt.USHORT),
                ("ulRawButtons", wt.ULONG), ("lLastX", wt.LONG), ("lLastY", wt.LONG), ("ulExtraInformation", wt.ULONG)]


class RAWINPUT_MS(ctypes.Structure):
    _fields_ = [("header", RAWINPUTHEADER), ("mouse", RAWMOUSE), ("_pad", ctypes.c_ubyte * 32)]


class PAINTSTRUCT(ctypes.Structure):
    _fields_ = [("hdc", wt.HDC), ("fErase", wt.BOOL), ("rcPaint", wt.RECT), ("fRestore", wt.BOOL),
                ("fIncUpdate", wt.BOOL), ("rgbReserved", ctypes.c_ubyte * 32)]


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD), ("Data4", ctypes.c_ubyte * 8)]


class SYSTEM_POWER_STATUS(ctypes.Structure):
    _fields_ = [("ACLineStatus", wt.BYTE), ("BatteryFlag", ctypes.c_ubyte), ("BatteryLifePercent", ctypes.c_ubyte), ("SystemStatusFlag", wt.BYTE),
                ("BatteryLifeTime", wt.DWORD), ("BatteryFullLifeTime", wt.DWORD)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [("cbSize", wt.DWORD), ("hWnd", wt.HWND), ("uID", wt.UINT), ("uFlags", wt.UINT),
                ("uCallbackMessage", wt.UINT), ("hIcon", wt.HANDLE), ("szTip", wt.WCHAR * 128),
                ("dwState", wt.DWORD), ("dwStateMask", wt.DWORD), ("szInfo", wt.WCHAR * 256), ("uVersion", wt.UINT),
                ("szInfoTitle", wt.WCHAR * 64), ("dwInfoFlags", wt.DWORD), ("guidItem", GUID),
                ("hBalloonIcon", wt.HANDLE)]


user32 = gdi32 = kernel32 = shell32 = advapi32 = dwmapi = winmm = None

if IS_WINDOWS:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    winmm = ctypes.WinDLL("winmm")
    try:
        dwmapi = ctypes.WinDLL("dwmapi")
    except OSError:  # pragma: no cover
        dwmapi = None

    def _d(dll, name, res, *args):
        fn = getattr(dll, name)
        fn.restype, fn.argtypes = res, list(args)

    P = ctypes.POINTER
    _d(user32, "GetSystemMetrics", ctypes.c_int, ctypes.c_int)
    _d(user32, "SendInput", wt.UINT, wt.UINT, P(INPUT), ctypes.c_int)
    _d(user32, "GetCursorPos", wt.BOOL, P(wt.POINT))
    _d(user32, "SetCursorPos", wt.BOOL, ctypes.c_int, ctypes.c_int)
    _d(user32, "VkKeyScanExW", ctypes.c_short, wt.WCHAR, wt.HANDLE)
    _d(user32, "GetKeyboardLayout", wt.HANDLE, wt.DWORD)
    _d(user32, "MapVirtualKeyW", wt.UINT, wt.UINT, wt.UINT)
    _d(user32, "GetAsyncKeyState", ctypes.c_short, ctypes.c_int)
    _d(user32, "GetKeyState", ctypes.c_short, ctypes.c_int)
    _d(user32, "ToUnicodeEx", ctypes.c_int, wt.UINT, wt.UINT, ctypes.c_void_p, wt.LPWSTR, ctypes.c_int, wt.UINT, wt.HANDLE)
    _d(user32, "BeginPaint", wt.HDC, wt.HWND, P(PAINTSTRUCT))
    _d(user32, "EndPaint", wt.BOOL, wt.HWND, P(PAINTSTRUCT))
    _d(user32, "InvalidateRect", wt.BOOL, wt.HWND, wt.LPVOID, wt.BOOL)
    _d(user32, "FillRect", ctypes.c_int, wt.HDC, P(wt.RECT), wt.HANDLE)
    _d(user32, "DrawTextW", ctypes.c_int, wt.HDC, wt.LPCWSTR, ctypes.c_int, P(wt.RECT), wt.UINT)
    _d(user32, "GetForegroundWindow", wt.HWND)
    _d(user32, "SetForegroundWindow", wt.BOOL, wt.HWND)
    _d(user32, "AllowSetForegroundWindow", wt.BOOL, wt.DWORD)
    _d(user32, "GetWindow", wt.HWND, wt.HWND, wt.UINT)
    _d(user32, "SetFocus", wt.HWND, wt.HWND)
    _d(user32, "GetWindowThreadProcessId", wt.DWORD, wt.HWND, P(wt.DWORD))
    _d(user32, "GetWindowRect", wt.BOOL, wt.HWND, P(wt.RECT))
    _d(user32, "GetClientRect", wt.BOOL, wt.HWND, P(wt.RECT))
    _d(user32, "GetWindowTextW", ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
    _d(user32, "SetWindowTextW", wt.BOOL, wt.HWND, wt.LPCWSTR)
    _d(user32, "GetClassNameW", ctypes.c_int, wt.HWND, wt.LPWSTR, ctypes.c_int)
    _d(user32, "IsWindowVisible", wt.BOOL, wt.HWND)
    _d(user32, "IsWindow", wt.BOOL, wt.HWND)
    _d(user32, "IsIconic", wt.BOOL, wt.HWND)
    _d(user32, "IsZoomed", wt.BOOL, wt.HWND)
    _d(user32, "SendMessageTimeoutW", wt.LPARAM, wt.HWND, wt.UINT, wt.WPARAM, wt.LPCWSTR, wt.UINT, wt.UINT, wt.LPVOID)
    _d(user32, "ShowWindow", wt.BOOL, wt.HWND, ctypes.c_int)
    _d(user32, "EnumWindows", wt.BOOL, WNDENUMPROC, wt.LPARAM)
    _d(user32, "WindowFromPoint", wt.HWND, wt.POINT)
    _d(user32, "GetAncestor", wt.HWND, wt.HWND, wt.UINT)
    _d(user32, "EnumDisplayMonitors", wt.BOOL, wt.HDC, P(wt.RECT), MONITORENUMPROC, wt.LPARAM)
    _d(user32, "GetMonitorInfoW", wt.BOOL, wt.HMONITOR, P(MONITORINFOEXW))
    _d(user32, "RegisterClassExW", wt.ATOM, P(WNDCLASSEXW))
    _d(user32, "CreateWindowExW", wt.HWND, wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD, ctypes.c_int, ctypes.c_int,
       ctypes.c_int, ctypes.c_int, wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID)
    _d(user32, "DefWindowProcW", LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    _d(user32, "CallWindowProcW", LRESULT, ctypes.c_void_p, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    _d(user32, "GetWindowLongW", ctypes.c_long, wt.HWND, ctypes.c_int)
    _d(user32, "GetWindowRgnBox", ctypes.c_int, wt.HWND, ctypes.POINTER(wt.RECT))
    _d(user32, "MonitorFromWindow", wt.HMONITOR, wt.HWND, wt.DWORD)
    _d(user32, "SetPropW", wt.BOOL, wt.HWND, wt.LPCWSTR, wt.HANDLE)
    _d(user32, "GetPropW", wt.HANDLE, wt.HWND, wt.LPCWSTR)
    _d(user32, "OpenClipboard", wt.BOOL, wt.HWND)
    _d(user32, "CloseClipboard", wt.BOOL)
    _d(user32, "EmptyClipboard", wt.BOOL)
    _d(user32, "RegisterClipboardFormatW", wt.UINT, wt.LPCWSTR)
    _d(user32, "IsClipboardFormatAvailable", wt.BOOL, wt.UINT)
    _d(user32, "GetClipboardData", wt.HANDLE, wt.UINT)
    _d(user32, "SetClipboardData", wt.HANDLE, wt.UINT, wt.HANDLE)
    _d(user32, "LockWorkStation", wt.BOOL)
    _d(user32, "OpenInputDesktop", wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
    _d(user32, "CloseDesktop", wt.BOOL, wt.HANDLE)
    _d(user32, "SetWindowLongPtrW", ctypes.c_ssize_t, wt.HWND, ctypes.c_int, ctypes.c_void_p)
    _d(user32, "DestroyWindow", wt.BOOL, wt.HWND)
    _d(user32, "SetWindowPos", wt.BOOL, wt.HWND, wt.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.UINT)
    _d(user32, "UpdateLayeredWindow", wt.BOOL, wt.HWND, wt.HDC, P(wt.POINT), P(wt.SIZE), wt.HDC, P(wt.POINT),
       wt.COLORREF, P(BLENDFUNCTION), wt.DWORD)
    _d(user32, "PeekMessageW", wt.BOOL, P(wt.MSG), wt.HWND, wt.UINT, wt.UINT, wt.UINT)
    _d(user32, "GetMessageW", wt.BOOL, P(wt.MSG), wt.HWND, wt.UINT, wt.UINT)
    _d(user32, "TranslateMessage", wt.BOOL, P(wt.MSG))
    _d(user32, "DispatchMessageW", LRESULT, P(wt.MSG))
    _d(user32, "PostMessageW", wt.BOOL, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    _d(user32, "PostThreadMessageW", wt.BOOL, wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM)
    _d(user32, "SendMessageW", LRESULT, wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM)
    _d(user32, "RegisterWindowMessageW", wt.UINT, wt.LPCWSTR)
    _d(user32, "FindWindowExW", wt.HWND, wt.HWND, wt.HWND, wt.LPCWSTR, wt.LPCWSTR)
    _d(user32, "MsgWaitForMultipleObjectsEx", wt.DWORD, wt.DWORD, P(wt.HANDLE), wt.DWORD, wt.DWORD, wt.DWORD)
    _d(user32, "RegisterHotKey", wt.BOOL, wt.HWND, ctypes.c_int, wt.UINT, wt.UINT)
    _d(user32, "UnregisterHotKey", wt.BOOL, wt.HWND, ctypes.c_int)
    _d(user32, "RegisterRawInputDevices", wt.BOOL, P(RAWINPUTDEVICE), wt.UINT, wt.UINT)
    _d(user32, "GetRawInputData", wt.UINT, wt.HANDLE, wt.UINT, wt.LPVOID, P(wt.UINT), wt.UINT)
    _d(user32, "SetTimer", ctypes.c_size_t, wt.HWND, ctypes.c_size_t, wt.UINT, ctypes.c_void_p)
    _d(user32, "KillTimer", wt.BOOL, wt.HWND, ctypes.c_size_t)
    _d(user32, "TrackMouseEvent", wt.BOOL, P(TRACKMOUSEEVENT))
    _d(user32, "CreatePopupMenu", wt.HMENU)
    _d(user32, "AppendMenuW", wt.BOOL, wt.HMENU, wt.UINT, ctypes.c_size_t, wt.LPCWSTR)
    _d(user32, "TrackPopupMenu", wt.BOOL, wt.HMENU, wt.UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HWND, wt.LPVOID)
    _d(user32, "DestroyMenu", wt.BOOL, wt.HMENU)
    _d(user32, "LoadImageW", wt.HANDLE, wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT)
    _d(user32, "LoadIconW", wt.HANDLE, wt.HINSTANCE, ctypes.c_void_p)
    _d(user32, "LoadCursorW", wt.HANDLE, wt.HINSTANCE, ctypes.c_void_p)
    _d(user32, "SetCursor", wt.HANDLE, wt.HANDLE)
    _d(user32, "GetDC", wt.HDC, wt.HWND)
    _d(user32, "ReleaseDC", ctypes.c_int, wt.HWND, wt.HDC)
    _d(user32, "MessageBoxW", ctypes.c_int, wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.UINT)
    _d(gdi32, "CreateCompatibleDC", wt.HDC, wt.HDC)
    _d(gdi32, "DeleteDC", wt.BOOL, wt.HDC)
    _d(gdi32, "CreateDIBSection", wt.HBITMAP, wt.HDC, P(BITMAPINFOHEADER), wt.UINT, P(ctypes.c_void_p), wt.HANDLE, wt.DWORD)
    _d(gdi32, "SelectObject", wt.HANDLE, wt.HDC, wt.HANDLE)
    _d(gdi32, "DeleteObject", wt.BOOL, wt.HANDLE)
    _d(gdi32, "BitBlt", wt.BOOL, wt.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wt.HDC, ctypes.c_int,
       ctypes.c_int, wt.DWORD)
    _d(gdi32, "GdiFlush", wt.BOOL)
    _d(gdi32, "CreateSolidBrush", wt.HANDLE, wt.COLORREF)
    _d(gdi32, "SetTextColor", wt.COLORREF, wt.HDC, wt.COLORREF)
    _d(gdi32, "SetBkColor", wt.COLORREF, wt.HDC, wt.COLORREF)
    _d(gdi32, "CreateFontW", wt.HANDLE, *([ctypes.c_int] * 5), *([wt.DWORD] * 8), wt.LPCWSTR)
    _d(kernel32, "GetModuleHandleW", wt.HMODULE, wt.LPCWSTR)
    _d(kernel32, "GetCurrentThreadId", wt.DWORD)
    _d(kernel32, "GetTickCount", wt.DWORD)
    _d(kernel32, "GetCurrentProcess", wt.HANDLE)
    _d(kernel32, "GlobalAlloc", wt.HGLOBAL, wt.UINT, ctypes.c_size_t)
    _d(kernel32, "GlobalLock", wt.LPVOID, wt.HGLOBAL)
    _d(kernel32, "GlobalUnlock", wt.BOOL, wt.HGLOBAL)
    _d(kernel32, "GlobalFree", wt.HGLOBAL, wt.HGLOBAL)
    _d(kernel32, "TerminateProcess", wt.BOOL, wt.HANDLE, wt.UINT)
    _d(kernel32, "OpenProcess", wt.HANDLE, wt.DWORD, wt.BOOL, wt.DWORD)
    _d(kernel32, "CloseHandle", wt.BOOL, wt.HANDLE)
    _d(kernel32, "QueryFullProcessImageNameW", wt.BOOL, wt.HANDLE, wt.DWORD, wt.LPWSTR, P(wt.DWORD))
    _d(kernel32, "CreateMutexW", wt.HANDLE, wt.LPVOID, wt.BOOL, wt.LPCWSTR)
    _d(kernel32, "CreateEventW", wt.HANDLE, wt.LPVOID, wt.BOOL, wt.BOOL, wt.LPCWSTR)
    _d(kernel32, "SetEvent", wt.BOOL, wt.HANDLE)
    _d(kernel32, "GetSystemPowerStatus", wt.BOOL, P(SYSTEM_POWER_STATUS))
    _d(advapi32, "OpenProcessToken", wt.BOOL, wt.HANDLE, wt.DWORD, P(wt.HANDLE))
    _d(advapi32, "GetTokenInformation", wt.BOOL, wt.HANDLE, ctypes.c_int, wt.LPVOID, wt.DWORD, P(wt.DWORD))
    _d(advapi32, "GetSidSubAuthorityCount", P(ctypes.c_ubyte), wt.LPVOID)
    _d(advapi32, "GetSidSubAuthority", P(wt.DWORD), wt.LPVOID, wt.DWORD)
    _d(shell32, "Shell_NotifyIconW", wt.BOOL, wt.DWORD, P(NOTIFYICONDATAW))
    _d(shell32, "ShellExecuteW", wt.HINSTANCE, wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, wt.LPCWSTR, ctypes.c_int)


# ---- DPI, monitors

@dataclass(frozen=True)
class Monitor:
    x: int
    y: int
    w: int
    h: int
    scale: float = 1.0        # 1.0 = 96 dpi
    primary: bool = False
    name: str = ""


_dpi_done = False


def set_dpi_awareness() -> None:
    """Per-Monitor-V2, so every coordinate in the process is a physical pixel. Idempotent; call before any window."""
    global _dpi_done
    if not IS_WINDOWS or _dpi_done:
        return
    _dpi_done = True
    try:
        fn = user32.SetProcessDpiAwarenessContext
        fn.restype, fn.argtypes = wt.BOOL, [ctypes.c_void_p]
        if fn(ctypes.c_void_p(-4)) or fn(ctypes.c_void_p(-3)):
            return
        if ctypes.get_last_error() == 5:              # ERROR_ACCESS_DENIED: already set (by a manifest)
            return
    except AttributeError:
        pass
    try:
        ctypes.WinDLL("shcore").SetProcessDpiAwareness(2)
    except (OSError, AttributeError):
        user32.SetProcessDPIAware()


def monitor_scale(hmon) -> float:
    try:
        x, y = wt.UINT(96), wt.UINT(96)
        fn = ctypes.WinDLL("shcore").GetDpiForMonitor
        fn.argtypes = [wt.HMONITOR, ctypes.c_int, ctypes.POINTER(wt.UINT), ctypes.POINTER(wt.UINT)]
        if fn(hmon, 0, ctypes.byref(x), ctypes.byref(y)) == 0 and x.value:
            return x.value / 96.0
    except (OSError, AttributeError):
        pass
    return 1.0


def monitors() -> list[Monitor]:
    """All monitors, primary first, then left to right."""
    out: list[Monitor] = []

    def cb(hmon, _dc, _rc, _lp):
        mi = MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(mi)
        if user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            r = mi.rcMonitor
            out.append(Monitor(r.left, r.top, r.right - r.left, r.bottom - r.top, monitor_scale(hmon),
                               bool(mi.dwFlags & MONITORINFOF_PRIMARY), mi.szDevice))
        return True
    user32.EnumDisplayMonitors(None, None, MONITORENUMPROC(cb), 0)
    out.sort(key=lambda m: (not m.primary, m.x, m.y))
    return out


def primary_monitor() -> Monitor:
    ms = monitors()
    return ms[0] if ms else Monitor(0, 0, user32.GetSystemMetrics(0), user32.GetSystemMetrics(1), 1.0, True)


def work_area(hwnd) -> tuple[int, int, int, int]:
    """(x, y, w, h) of the monitor the window is on, without the taskbar."""
    mi = MONITORINFOEXW()
    mi.cbSize = ctypes.sizeof(mi)
    if not user32.GetMonitorInfoW(user32.MonitorFromWindow(hwnd, 2), ctypes.byref(mi)):
        return virtual_screen()
    r = mi.rcWork
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def virtual_screen() -> tuple[int, int, int, int]:
    g = user32.GetSystemMetrics
    return g(SM_XVIRTUALSCREEN), g(SM_YVIRTUALSCREEN), g(SM_CXVIRTUALSCREEN), g(SM_CYVIRTUALSCREEN)


def cursor_pos() -> tuple[int, int]:
    p = wt.POINT()
    user32.GetCursorPos(ctypes.byref(p))
    return int(p.x), int(p.y)


# ---- windows and processes

def window_text(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(512)
    user32.GetWindowTextW(hwnd, buf, 512)
    return buf.value


def window_class(hwnd) -> str:
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def window_pid(hwnd) -> int:
    pid = wt.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def process_exe(pid: int) -> str:
    """Lower-case executable name without path or '.exe' ('' if it cannot be read)."""
    h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return ""
    try:
        n = wt.DWORD(1024)
        buf = ctypes.create_unicode_buffer(1024)
        if kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)):
            return buf.value.rsplit("\\", 1)[-1].lower().removesuffix(".exe")
    finally:
        kernel32.CloseHandle(h)
    return ""


def window_rect(hwnd) -> tuple[int, int, int, int] | None:
    """(x, y, w, h) of the visible frame (without the invisible resize borders of Windows 10/11)."""
    r = wt.RECT()
    if dwmapi is not None and dwmapi.DwmGetWindowAttribute(
            wt.HWND(hwnd), wt.DWORD(DWMWA_EXTENDED_FRAME_BOUNDS), ctypes.byref(r), ctypes.sizeof(r)) == 0 and r.right > r.left:
        return r.left, r.top, r.right - r.left, r.bottom - r.top
    if user32.GetWindowRect(hwnd, ctypes.byref(r)):
        return r.left, r.top, r.right - r.left, r.bottom - r.top
    return None


def is_cloaked(hwnd) -> bool:
    """Hidden by the shell: suspended Store apps, windows on other virtual desktops."""
    v = wt.DWORD()
    return dwmapi is not None and dwmapi.DwmGetWindowAttribute(
        wt.HWND(hwnd), wt.DWORD(DWMWA_CLOAKED), ctypes.byref(v), ctypes.sizeof(v)) == 0 and v.value != 0


def top_windows() -> list[int]:
    """Visible, titled top-level windows of other processes, front to back."""
    out: list[int] = []
    me = os.getpid()

    def cb(hwnd, _lp):
        if user32.IsWindowVisible(hwnd) and window_text(hwnd) and not is_cloaked(hwnd) and window_pid(hwnd) != me:
            out.append(hwnd)
        return True
    user32.EnumWindows(WNDENUMPROC(cb), 0)
    return out


def locked() -> bool:
    """Lock screen or an administrator prompt: nobody can use the desktop now."""
    d = user32.OpenInputDesktop(0, False, 0x100)         # DESKTOP_SWITCHDESKTOP: refused for the secure desktop
    if d:
        user32.CloseDesktop(d)
    return not d


def integrity_level(pid: int | None = None) -> int:
    """Mandatory integrity RID of a process (0x2000 medium, 0x3000 high/admin); 0 when it cannot be read."""
    h = kernel32.GetCurrentProcess() if pid is None else kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not h:
        return 0
    tok = wt.HANDLE()
    try:
        if not advapi32.OpenProcessToken(h, TOKEN_QUERY, ctypes.byref(tok)):
            return 0
        n = wt.DWORD()
        buf = ctypes.create_string_buffer(256)
        if not advapi32.GetTokenInformation(tok, TOKEN_INTEGRITY_LEVEL, buf, 256, ctypes.byref(n)):
            return 0
        sid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
        cnt = advapi32.GetSidSubAuthorityCount(sid)[0]
        return int(advapi32.GetSidSubAuthority(sid, cnt - 1)[0])
    finally:
        if tok:
            kernel32.CloseHandle(tok)
        if pid is not None:
            kernel32.CloseHandle(h)


def is_admin_window(hwnd) -> bool:
    """True when `hwnd` belongs to a more privileged process than ours: Windows (UIPI) drops our input there."""
    if not hwnd:
        return False
    theirs = integrity_level(window_pid(hwnd))
    return theirs >= SECURITY_MANDATORY_HIGH_RID and theirs > integrity_level()


def bring_to_front(hwnd) -> bool:
    """SetForegroundWindow with the usual workaround: the caller must own the last input event."""
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, SW_RESTORE)
    if user32.GetForegroundWindow() == hwnd or user32.SetForegroundWindow(hwnd):
        return True
    nudge = INPUT(type=INPUT_MOUSE)                 # a zero-distance mouse event: no visible effect
    user32.SendInput(1, ctypes.byref(nudge), ctypes.sizeof(INPUT))
    user32.SetForegroundWindow(hwnd)
    return user32.GetForegroundWindow() == hwnd


# ---- bitmaps

class Dib:
    """A top-down 32-bit BGRA bitmap whose pixels are a numpy view. `with dib.dc() as dc:` selects it into a DC
    that belongs to the calling thread (memory DCs die with the thread that made them, bitmaps do not)."""

    def __init__(self, w: int, h: int):
        import numpy as np

        self.w, self.h = int(w), int(h)
        bi = BITMAPINFOHEADER(biSize=ctypes.sizeof(BITMAPINFOHEADER), biWidth=self.w, biHeight=-self.h, biPlanes=1,
                              biBitCount=32)
        bits = ctypes.c_void_p()
        self.bmp = gdi32.CreateDIBSection(None, ctypes.byref(bi), 0, ctypes.byref(bits), None, 0)
        if not self.bmp or not bits:
            raise OSError(f"CreateDIBSection({w}x{h}) failed")
        buf = (ctypes.c_ubyte * (self.w * self.h * 4)).from_address(bits.value)
        self.pixels = np.frombuffer(buf, np.uint8).reshape(self.h, self.w, 4)

    @contextlib.contextmanager
    def dc(self):
        dc = gdi32.CreateCompatibleDC(None)
        old = gdi32.SelectObject(dc, self.bmp)
        try:
            yield dc
        finally:
            gdi32.SelectObject(dc, old)
            gdi32.DeleteDC(dc)

    def close(self) -> None:
        self.pixels = None
        if self.bmp:
            gdi32.DeleteObject(self.bmp)
            self.bmp = None


def exclude_from_capture(hwnd) -> bool:
    """Keep a window out of screenshots (Windows 10 2004+). False when unsupported."""
    try:
        return bool(user32.SetWindowDisplayAffinity(wt.HWND(hwnd), wt.DWORD(WDA_EXCLUDEFROMCAPTURE)))
    except AttributeError:
        return False


def com_init() -> None:
    """Initialise COM on the calling thread (comtypes only does it on the thread that imports it first)."""
    import comtypes

    try:
        comtypes.CoInitializeEx(comtypes.COINIT_MULTITHREADED)
    except OSError:                       # already initialised in another mode: fine for everything we call
        pass
