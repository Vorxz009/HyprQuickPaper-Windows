from __future__ import annotations

import ctypes
import importlib
import sys
from ctypes import wintypes
from functools import lru_cache
from pathlib import Path
from typing import Optional, Protocol, Tuple, Union, cast


WM_SETICON = 0x0080
ICON_SMALL = 0
ICON_BIG = 1
IMAGE_ICON = 1
LR_DEFAULTCOLOR = 0x0000
SM_CXICON = 11
SM_CYICON = 12
SM_CXSMICON = 49
SM_CYSMICON = 50

_GDIP_OK = 0
_IS_WINDOWS = sys.platform == "win32"

IconHandles = Tuple[int, int]
PathInput = Union[str, Path]


class _GI(Protocol):
    def require_version(self, namespace: str, version: str) -> None: ...


class _Win32Surface(Protocol):
    @staticmethod
    def get_handle(surface: object) -> object: ...


class _GdkWin32(Protocol):
    Win32Surface: _Win32Surface


class _GIRepository(Protocol):
    GdkWin32: _GdkWin32


class _GdiplusStartupInput(ctypes.Structure):
    _fields_ = [
        ("GdiplusVersion", wintypes.UINT),
        ("DebugEventCallback", ctypes.c_void_p),
        ("SuppressBackgroundThread", wintypes.BOOL),
        ("SuppressExternalCodecs", wintypes.BOOL),
    ]


@lru_cache(maxsize=None)
def _enum_windows_proc_type():
    return ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


@lru_cache(maxsize=None)
def _user32() -> ctypes.CDLL:
    library = ctypes.WinDLL("user32")

    library.GetSystemMetrics.argtypes = (ctypes.c_int,)
    library.GetSystemMetrics.restype = ctypes.c_int

    library.CopyImage.argtypes = (
        wintypes.HANDLE,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    )
    library.CopyImage.restype = wintypes.HANDLE

    library.DestroyIcon.argtypes = (wintypes.HICON,)
    library.DestroyIcon.restype = wintypes.BOOL

    library.IsWindow.argtypes = (wintypes.HWND,)
    library.IsWindow.restype = wintypes.BOOL

    library.EnumThreadWindows.argtypes = (
        wintypes.DWORD,
        _enum_windows_proc_type(),
        wintypes.LPARAM,
    )
    library.EnumThreadWindows.restype = wintypes.BOOL

    library.GetWindowTextLengthW.argtypes = (wintypes.HWND,)
    library.GetWindowTextLengthW.restype = ctypes.c_int

    library.GetWindowTextW.argtypes = (
        wintypes.HWND,
        wintypes.LPWSTR,
        ctypes.c_int,
    )
    library.GetWindowTextW.restype = ctypes.c_int

    library.SendMessageW.argtypes = (
        wintypes.HWND,
        wintypes.UINT,
        wintypes.WPARAM,
        wintypes.LPARAM,
    )
    library.SendMessageW.restype = ctypes.c_ssize_t

    return library


@lru_cache(maxsize=None)
def _kernel32() -> ctypes.CDLL:
    library = ctypes.WinDLL("kernel32")
    library.GetCurrentThreadId.argtypes = ()
    library.GetCurrentThreadId.restype = wintypes.DWORD
    return library


@lru_cache(maxsize=None)
def _shell32() -> ctypes.CDLL:
    library = ctypes.WinDLL("shell32")
    library.SetCurrentProcessExplicitAppUserModelID.argtypes = (wintypes.LPCWSTR,)
    library.SetCurrentProcessExplicitAppUserModelID.restype = ctypes.HRESULT
    return library


@lru_cache(maxsize=None)
def _gdiplus() -> ctypes.CDLL:
    library = ctypes.WinDLL("gdiplus")

    library.GdiplusStartup.argtypes = (
        ctypes.POINTER(ctypes.c_size_t),
        ctypes.POINTER(_GdiplusStartupInput),
        ctypes.c_void_p,
    )
    library.GdiplusStartup.restype = ctypes.c_int

    library.GdiplusShutdown.argtypes = (ctypes.c_size_t,)
    library.GdiplusShutdown.restype = None

    library.GdipCreateBitmapFromFile.argtypes = (
        wintypes.LPCWSTR,
        ctypes.POINTER(ctypes.c_void_p),
    )
    library.GdipCreateBitmapFromFile.restype = ctypes.c_int

    library.GdipCreateHICONFromBitmap.argtypes = (
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_void_p),
    )
    library.GdipCreateHICONFromBitmap.restype = ctypes.c_int

    library.GdipDisposeImage.argtypes = (ctypes.c_void_p,)
    library.GdipDisposeImage.restype = ctypes.c_int

    return library


def _existing_file(path_like: PathInput) -> Optional[Path]:
    try:
        path = Path(path_like).expanduser().resolve()
        return path if path.is_file() else None
    except (OSError, RuntimeError, ValueError):
        return None


def _valid_handle(value: object) -> Optional[int]:
    if isinstance(value, int) and not isinstance(value, bool) and value:
        return value
    return None


def _is_window(hwnd: int) -> bool:
    return bool(_user32().IsWindow(hwnd))


def _create_base_icon(path: Path) -> int:
    gdiplus = _gdiplus()
    token = ctypes.c_size_t(0)
    startup_input = _GdiplusStartupInput(1, None, False, False)
    if gdiplus.GdiplusStartup(ctypes.byref(token), ctypes.byref(startup_input), None) != _GDIP_OK:
        return 0

    bitmap = ctypes.c_void_p()
    icon = ctypes.c_void_p()
    try:
        if gdiplus.GdipCreateBitmapFromFile(str(path), ctypes.byref(bitmap)) != _GDIP_OK:
            return 0
        if not bitmap.value:
            return 0

        if gdiplus.GdipCreateHICONFromBitmap(bitmap, ctypes.byref(icon)) != _GDIP_OK:
            if icon.value:
                _user32().DestroyIcon(icon.value)
            return 0
        return int(icon.value or 0)
    finally:
        if bitmap.value:
            gdiplus.GdipDisposeImage(bitmap)
        gdiplus.GdiplusShutdown(token)


def _scaled_icon(user32: ctypes.CDLL, source: int, width_metric: int, height_metric: int) -> int:
    width = max(1, int(user32.GetSystemMetrics(width_metric)))
    height = max(1, int(user32.GetSystemMetrics(height_metric)))
    return int(user32.CopyImage(source, IMAGE_ICON, width, height, LR_DEFAULTCOLOR) or 0)


def set_process_app_id(app_id: str) -> None:
    if not _IS_WINDOWS:
        return

    try:
        _shell32().SetCurrentProcessExplicitAppUserModelID(app_id)
    except (AttributeError, OSError):
        pass


def load_png_hicons(icon_path: PathInput) -> Optional[IconHandles]:
    if not _IS_WINDOWS:
        return None

    path = _existing_file(icon_path)
    if path is None:
        return None

    try:
        user32 = _user32()
        base_icon = _create_base_icon(path)
    except (AttributeError, OSError):
        return None
    if not base_icon:
        return None

    big_icon = 0
    small_icon = 0
    result: Optional[IconHandles] = None
    try:
        big_icon = _scaled_icon(user32, base_icon, SM_CXICON, SM_CYICON)
        small_icon = _scaled_icon(user32, base_icon, SM_CXSMICON, SM_CYSMICON)
        if big_icon and small_icon:
            result = (big_icon, small_icon)
        else:
            result = (base_icon, base_icon)
    finally:
        kept: set[int] = set(result) if result is not None else set()
        for handle in {base_icon, big_icon, small_icon}:
            if handle and handle not in kept:
                user32.DestroyIcon(handle)
    return result


def find_window_handle(title: str) -> Optional[int]:
    if not _IS_WINDOWS:
        return None

    user32 = _user32()
    thread_id = _kernel32().GetCurrentThreadId()
    matched_hwnd: Optional[int] = None

    def callback(hwnd: int, _lparam: int) -> bool:
        nonlocal matched_hwnd
        length = int(user32.GetWindowTextLengthW(hwnd))
        if length <= 0:
            return True

        buffer = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buffer, length + 1)
        if buffer.value == title:
            matched_hwnd = int(hwnd)
            return False

        return True

    enum_proc = _enum_windows_proc_type()(callback)
    user32.EnumThreadWindows(thread_id, enum_proc, 0)
    return matched_hwnd


def _get_gdk_win32_handle(window: object) -> Optional[int]:
    get_surface = getattr(window, "get_surface", None)
    if not callable(get_surface):
        return None

    surface = get_surface()
    if surface is None:
        return None

    get_handle = getattr(surface, "get_handle", None)
    if callable(get_handle):
        handle = _valid_handle(get_handle())
        if handle:
            return handle

    try:
        gi = cast(_GI, importlib.import_module("gi"))
        gi.require_version("GdkWin32", "4.0")
        repository = cast(
            _GIRepository,
            importlib.import_module("gi.repository"),
        )
    except (ImportError, ValueError):
        return None

    try:
        return _valid_handle(repository.GdkWin32.Win32Surface.get_handle(surface))
    except (AttributeError, TypeError):
        return None


def set_hwnd_icons(hwnd: int, big_hicon: int, small_hicon: int) -> None:
    if not _IS_WINDOWS or not hwnd:
        return

    user32 = _user32()
    if not user32.IsWindow(hwnd):
        return

    user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, big_hicon)
    user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, small_hicon)


def destroy_hicons(icons: Optional[IconHandles]) -> None:
    if not _IS_WINDOWS or icons is None:
        return

    user32 = _user32()
    for handle in set(icons):
        if handle:
            user32.DestroyIcon(handle)


def apply_window_icon(
    window: object,
    icon_path: PathInput,
    title: str,
) -> Optional[IconHandles]:
    if not _IS_WINDOWS:
        return None

    hwnd = _get_gdk_win32_handle(window)
    if not hwnd or not _is_window(hwnd):
        hwnd = find_window_handle(title)
    if not hwnd:
        return None

    icons = load_png_hicons(icon_path)
    if icons is None:
        return None

    set_hwnd_icons(hwnd, icons[0], icons[1])
    return icons
