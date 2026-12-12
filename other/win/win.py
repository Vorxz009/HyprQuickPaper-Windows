"""Windows integration: wallpaper, global hotkey daemon and process helpers."""

import csv
import ctypes
import ctypes.wintypes as wt
import functools
import os
import shutil
import subprocess
import sys
import tempfile
import time
import winreg
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Optional

from other.common import (
    APP_DIR,
    DAEMON_PID_FILE,
    LOCAL_APP_DIR,
    WALLPAPER_STYLES,
    load_config,
    log,
)

SPI_SETDESKWALLPAPER = 0x0014
SPIF_UPDATEINIFILE = 0x0001
SPIF_SENDCHANGE = 0x0002

MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008

PROCESS_TERMINATE = 0x0001
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SYNCHRONIZE = 0x00100000
STILL_ACTIVE = 259
EVENT_MODIFY_STATE = 0x0002
WAIT_OBJECT_0 = 0x00000000

DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000

ERROR_ALREADY_EXISTS = 183
MUTEX_NAME = "Local\\HyprQuickPaperPicker"
PICKER_TOGGLE_EVENT_NAME = "Local\\HyprQuickPaperPickerToggle"
PICKER_ACTIVATE_EVENT_NAME = "Local\\HyprQuickPaperPickerActivate"
DESKTOP_SHELL_ROOT = r"Software\Classes\DesktopBackground\Shell"
PERSONALIZE_KEY = DESKTOP_SHELL_ROOT + r"\Personalize"
HYPRQUICKPAPER_MENU_KEY = DESKTOP_SHELL_ROOT + r"\HyprQuickPaper"
BUILTIN_PERSONALIZE_KEY = r"DesktopBackground\Shell\Personalize"
MANAGED_MENU_MARKER = "HyprQuickPaperManaged"
PERSONALIZE_FALLBACK_LABEL = "Personalizar"
HYPRQUICKPAPER_MENU_LABEL = "Cambiar fondo de pantalla"
COPIED_PERSONALIZE_VALUES = frozenset({"", "MUIVerb", "Icon", "Position"})
SHELL_ASSOC_CHANGED = 0x08000000
SHELL_NOTIFY_IDLIST = 0x0000

WCA_ACCENT_POLICY = 19
ACCENT_ENABLE_ACRYLICBLURBEHIND = 4
ACRYLIC_BACKDROP_TINT = 0xB63D3125

WH_KEYBOARD_LL = 13
WM_KEYDOWN = 0x0100
WM_KEYUP = 0x0101
WM_SYSKEYDOWN = 0x0104
WM_SYSKEYUP = 0x0105
VK_SHIFT = 0x10
VK_CONTROL = 0x11
VK_MENU = 0x12
VK_LWIN = 0x5B
VK_RWIN = 0x5C
VK_LSHIFT = 0xA0
VK_RSHIFT = 0xA1
VK_LCONTROL = 0xA2
VK_RCONTROL = 0xA3
VK_LMENU = 0xA4
VK_RMENU = 0xA5
LLKHF_INJECTED = 0x10
WM_APP_OPEN_PICKER = 0x8000 + 1
WM_APP_CLOSE_PICKER = 0x8000 + 2
GA_ROOT = 2
GW_HWNDNEXT = 2
GW_HWNDPREV = 3
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
SWP_NOOWNERZORDER = 0x0200

KEY_STATE_DOWN = 0x8000
WALLPAPER_ENGINE_IMAGES = ("wallpaper64.exe", "wallpaper32.exe")
DETACHED_FLAGS = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_user32.GetForegroundWindow.argtypes = []
_user32.GetForegroundWindow.restype = wt.HWND
_user32.GetAncestor.argtypes = [wt.HWND, wt.UINT]
_user32.GetAncestor.restype = wt.HWND
_user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
_user32.GetClassNameW.restype = ctypes.c_int
_user32.FindWindowW.argtypes = [wt.LPCWSTR, wt.LPCWSTR]
_user32.FindWindowW.restype = wt.HWND
_user32.GetWindow.argtypes = [wt.HWND, wt.UINT]
_user32.GetWindow.restype = wt.HWND
_user32.SetWindowPos.argtypes = [
    wt.HWND,
    wt.HWND,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    ctypes.c_int,
    wt.UINT,
]
_user32.SetWindowPos.restype = wt.BOOL
_user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), wt.HWND, wt.UINT, wt.UINT]
_user32.GetMessageW.restype = ctypes.c_int
_user32.MessageBoxW.argtypes = [wt.HWND, wt.LPCWSTR, wt.LPCWSTR, wt.UINT]
_user32.MessageBoxW.restype = ctypes.c_int
_user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
_user32.GetAsyncKeyState.restype = ctypes.c_short
_user32.SystemParametersInfoW.argtypes = [wt.UINT, wt.UINT, ctypes.c_wchar_p, wt.UINT]
_user32.SystemParametersInfoW.restype = wt.BOOL

_keep_alive: list[int] = []
_picker_toggle_event: Optional[int] = None
_picker_activate_event: Optional[int] = None


_NATIVE_HOTKEY_CALLBACK = ctypes.WINFUNCTYPE(None, ctypes.c_void_p)
_NATIVE_OPEN_CALLBACK = ctypes.WINFUNCTYPE(None, ctypes.c_void_p, ctypes.c_int)
_NATIVE_CLOSE_CALLBACK = ctypes.WINFUNCTYPE(None, ctypes.c_void_p)


def _configure_native_library(library: Any) -> Any:
    library.hqp_last_error.argtypes = []
    library.hqp_last_error.restype = ctypes.c_char_p
    library.hqp_set_wallpaper.argtypes = [ctypes.c_wchar_p, ctypes.c_int]
    library.hqp_set_wallpaper.restype = ctypes.c_int
    library.hqp_wallpaper_engine_is_running.argtypes = []
    library.hqp_wallpaper_engine_is_running.restype = ctypes.c_int
    library.hqp_set_wallpaper_engine.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
    ]
    library.hqp_set_wallpaper_engine.restype = ctypes.c_int
    library.hqp_close_wallpaper_engine_wallpapers.argtypes = [ctypes.c_wchar_p]
    library.hqp_close_wallpaper_engine_wallpapers.restype = ctypes.c_int
    library.hqp_set_acrylic_backdrop.argtypes = [ctypes.c_size_t, wt.DWORD]
    library.hqp_set_acrylic_backdrop.restype = ctypes.c_int
    library.hqp_show_message_box.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        wt.UINT,
    ]
    library.hqp_show_message_box.restype = None
    library.hqp_is_desktop_foreground.argtypes = []
    library.hqp_is_desktop_foreground.restype = ctypes.c_int
    library.hqp_is_window_foreground.argtypes = [ctypes.c_size_t]
    library.hqp_is_window_foreground.restype = ctypes.c_int
    library.hqp_place_window_behind_apps.argtypes = [ctypes.c_size_t]
    library.hqp_place_window_behind_apps.restype = ctypes.c_int
    library.hqp_parse_hotkey.argtypes = [
        ctypes.c_wchar_p,
        ctypes.POINTER(wt.UINT),
        ctypes.POINTER(wt.UINT),
        wt.UINT,
        ctypes.POINTER(wt.UINT),
    ]
    library.hqp_parse_hotkey.restype = ctypes.c_int
    library.hqp_process_image.argtypes = [wt.DWORD, wt.LPWSTR, wt.UINT]
    library.hqp_process_image.restype = ctypes.c_int
    library.hqp_is_process_alive.argtypes = [wt.DWORD]
    library.hqp_is_process_alive.restype = ctypes.c_int
    library.hqp_terminate_process.argtypes = [wt.DWORD, wt.DWORD]
    library.hqp_terminate_process.restype = ctypes.c_int
    library.hqp_request_picker_toggle.argtypes = [wt.DWORD]
    library.hqp_request_picker_toggle.restype = ctypes.c_int
    library.hqp_request_picker_activation.argtypes = [wt.DWORD]
    library.hqp_request_picker_activation.restype = ctypes.c_int
    library.hqp_picker_ipc_start.argtypes = []
    library.hqp_picker_ipc_start.restype = ctypes.c_int
    library.hqp_picker_consume_toggle.argtypes = []
    library.hqp_picker_consume_toggle.restype = ctypes.c_int
    library.hqp_picker_consume_activation.argtypes = []
    library.hqp_picker_consume_activation.restype = ctypes.c_int
    library.hqp_hotkey_create.argtypes = [
        wt.UINT,
        ctypes.POINTER(wt.UINT),
        wt.UINT,
        _NATIVE_HOTKEY_CALLBACK,
        ctypes.c_void_p,
        ctypes.c_int,
    ]
    library.hqp_hotkey_create.restype = ctypes.c_void_p
    library.hqp_hotkey_start.argtypes = [ctypes.c_void_p]
    library.hqp_hotkey_start.restype = ctypes.c_int
    library.hqp_hotkey_stop.argtypes = [ctypes.c_void_p]
    library.hqp_hotkey_stop.restype = None
    library.hqp_hotkey_destroy.argtypes = [ctypes.c_void_p]
    library.hqp_hotkey_destroy.restype = None
    library.hqp_hotkey_daemon_run.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_wchar_p,
        _NATIVE_OPEN_CALLBACK,
        _NATIVE_CLOSE_CALLBACK,
        ctypes.c_void_p,
    ]
    library.hqp_hotkey_daemon_run.restype = ctypes.c_int
    return library


def _load_native_library() -> Any | None:
    if sys.platform != "win32":
        return None

    source_dir = Path(__file__).resolve().parent / "win32"
    source = source_dir / "windows.cpp"
    header = source_dir / "windows.hpp"
    if not source.is_file() or not header.is_file():
        return None

    bitness = ctypes.sizeof(ctypes.c_void_p) * 8
    output_dir = Path(tempfile.gettempdir()) / "HyprQuickPaper" / "native"
    output = output_dir / f"windows_integration_{bitness}.dll"

    if output.is_file() and output.stat().st_mtime >= max(
        source.stat().st_mtime,
        header.stat().st_mtime,
    ):
        try:
            library = _configure_native_library(
                ctypes.WinDLL(str(output), use_last_error=True)
            )
            log("Native C++ Win32 backend loaded.")
            return library
        except (OSError, AttributeError) as exc:
            log(f"Could not load the native Win32 library: {exc}")

    compiler = shutil.which("cl.exe") or shutil.which("cl")
    build_command = None
    if compiler:
        object_file = output_dir / "windows.obj"
        build_command = [
            compiler,
            "/nologo",
            "/LD",
            "/EHsc",
            "/std:c++17",
            "/O2",
            str(source),
            f"/Fo{object_file}",
            "/link",
            "user32.lib",
            "advapi32.lib",
            f"/OUT:{output}",
        ]

    if build_command is not None:
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
            result = subprocess.run(
                build_command,
                cwd=str(output_dir),
                capture_output=True,
                text=True,
                timeout=90,
                check=False,
            )
            if result.returncode == 0 and output.is_file():
                library = _configure_native_library(
                    ctypes.WinDLL(str(output), use_last_error=True)
                )
                log("Native C++ Win32 backend compiled and loaded.")
                return library
            detail = (result.stderr or result.stdout).strip()
            log(f"Native Win32 build failed; using Python fallback. {detail}")
        except (OSError, subprocess.SubprocessError, AttributeError) as exc:
            log(f"Native Win32 build failed; using Python fallback. {exc}")
    else:
        log("No compatible C++ compiler found; using Python Win32 fallback.")

    return None


_native: Any | None = _load_native_library()


def _native_error() -> str:
    if _native is None:
        return "Native Win32 integration is unavailable."
    value = _native.hqp_last_error()
    return value.decode("utf-8", errors="replace") if value else ""


class _AccentPolicy(ctypes.Structure):
    _fields_ = [
        ("AccentState", wt.DWORD),
        ("AccentFlags", wt.DWORD),
        ("GradientColor", wt.DWORD),
        ("AnimationId", wt.DWORD),
    ]


class _WindowCompositionAttributeData(ctypes.Structure):
    _fields_ = [
        ("Attribute", ctypes.c_int),
        ("Data", ctypes.c_void_p),
        ("SizeOfData", ctypes.c_size_t),
    ]


@functools.cache
def _composition_function():
    function = _user32.SetWindowCompositionAttribute
    function.argtypes = [
        wt.HWND,
        ctypes.POINTER(_WindowCompositionAttributeData),
    ]
    function.restype = wt.BOOL
    return function


def set_acrylic_backdrop(hwnd: int, tint: int = ACRYLIC_BACKDROP_TINT) -> bool:
    """Apply Windows Acrylic behind a Tk top-level window, best-effort.

    Tk's ``-transparentcolor`` creates the keyed surface needed for its
    transparent corners. On Windows 11 this lets the DWM backdrop blur show
    through while preserving the app's existing canvas layout.
    """
    if _native is not None:
        return bool(
            _native.hqp_set_acrylic_backdrop(
                ctypes.c_size_t(int(hwnd)),
                wt.DWORD(int(tint) & 0xFFFFFFFF),
            )
        )

    try:
        policy = _AccentPolicy(
            ACCENT_ENABLE_ACRYLICBLURBEHIND,
            2,
            int(tint) & 0xFFFFFFFF,
            0,
        )
        data = _WindowCompositionAttributeData(
            WCA_ACCENT_POLICY,
            ctypes.addressof(policy),
            ctypes.sizeof(policy),
        )
        return bool(_composition_function()(wt.HWND(int(hwnd)), ctypes.byref(data)))
    except Exception as exc:
        log(f"Could not enable Acrylic backdrop: {exc}")
        return False


class KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", wt.DWORD),
        ("scanCode", wt.DWORD),
        ("flags", wt.DWORD),
        ("time", wt.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


HOOKPROC = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t,
    ctypes.c_int,
    wt.WPARAM,
    wt.LPARAM,
)

_user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, ctypes.c_void_p, wt.DWORD]
_user32.SetWindowsHookExW.restype = ctypes.c_void_p
_user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wt.WPARAM, wt.LPARAM]
_user32.CallNextHookEx.restype = ctypes.c_ssize_t
_user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
_user32.UnhookWindowsHookEx.restype = wt.BOOL
_user32.PostThreadMessageW.argtypes = [wt.DWORD, wt.UINT, wt.WPARAM, wt.LPARAM]
_user32.PostThreadMessageW.restype = wt.BOOL

_kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
_kernel32.GetModuleHandleW.restype = ctypes.c_void_p
_kernel32.GetCurrentThreadId.argtypes = []
_kernel32.GetCurrentThreadId.restype = wt.DWORD
_kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wt.BOOL, wt.BOOL, ctypes.c_wchar_p]
_kernel32.CreateEventW.restype = wt.HANDLE
_kernel32.OpenEventW.argtypes = [wt.DWORD, wt.BOOL, ctypes.c_wchar_p]
_kernel32.OpenEventW.restype = wt.HANDLE
_kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, wt.BOOL, ctypes.c_wchar_p]
_kernel32.CreateMutexW.restype = wt.HANDLE
_kernel32.SetEvent.argtypes = [wt.HANDLE]
_kernel32.SetEvent.restype = wt.BOOL
_kernel32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
_kernel32.WaitForSingleObject.restype = wt.DWORD
_kernel32.CloseHandle.argtypes = [wt.HANDLE]
_kernel32.CloseHandle.restype = wt.BOOL
_kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
_kernel32.OpenProcess.restype = wt.HANDLE
_kernel32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
_kernel32.GetExitCodeProcess.restype = wt.BOOL
_kernel32.TerminateProcess.argtypes = [wt.HANDLE, wt.UINT]
_kernel32.TerminateProcess.restype = wt.BOOL
_kernel32.QueryFullProcessImageNameW.argtypes = [
    wt.HANDLE,
    wt.DWORD,
    wt.LPWSTR,
    ctypes.POINTER(wt.DWORD),
]
_kernel32.QueryFullProcessImageNameW.restype = wt.BOOL


class LowLevelHotkey:
    """Global key chord via WH_KEYBOARD_LL, including multi-key chords."""

    _MODIFIER_GROUPS = (
        (MOD_CONTROL, (VK_CONTROL, VK_LCONTROL, VK_RCONTROL)),
        (MOD_SHIFT, (VK_SHIFT, VK_LSHIFT, VK_RSHIFT)),
        (MOD_ALT, (VK_MENU, VK_LMENU, VK_RMENU)),
        (MOD_WIN, (VK_LWIN, VK_RWIN)),
    )
    _MODIFIER_KEYS = frozenset(key for _bit, keys in _MODIFIER_GROUPS for key in keys)
    _KEY_DOWN_MESSAGES = (WM_KEYDOWN, WM_SYSKEYDOWN)
    _KEY_UP_MESSAGES = (WM_KEYUP, WM_SYSKEYUP)

    def __init__(
        self,
        modifiers: int,
        keys: int | Iterable[int] | None,
        callback: Callable[[], object],
        allow_injected: bool = False,
    ) -> None:
        self.modifiers = modifiers
        if keys is None:
            self.keys: tuple[int, ...] = ()
        elif isinstance(keys, int):
            self.keys = (keys,)
        else:
            self.keys = tuple(keys)
        self.callback = callback
        self.allow_injected = allow_injected
        self._down: set[int] = set()
        self._swallow_keyups: set[int] = set()
        self._combo_active = False
        self._modifier_chord_pending = False
        self._modifier_chord_interrupted = False
        self._hook = None
        self._proc = HOOKPROC(self._handle)
        self._native_handle = None
        self._native_callback = None
        if _native is not None:
            native_callback: Callable[[int | None], None] = (
                lambda _context: self._fire()
            )
            self._native_callback = _NATIVE_HOTKEY_CALLBACK(native_callback)
            key_array = (wt.UINT * len(self.keys))(*self.keys)
            self._native_handle = _native.hqp_hotkey_create(
                wt.UINT(self.modifiers),
                key_array,
                wt.UINT(len(self.keys)),
                self._native_callback,
                None,
                int(self.allow_injected),
            )
            if not self._native_handle:
                log(
                    "Could not create a native keyboard hook; "
                    f"using the Python hook instead: {_native_error()}"
                )

    def start(self) -> bool:
        if self._native_handle and _native is not None:
            return bool(_native.hqp_hotkey_start(self._native_handle))

        module = _kernel32.GetModuleHandleW(None)
        self._hook = _user32.SetWindowsHookExW(
            WH_KEYBOARD_LL,
            self._proc,
            module,
            0,
        )
        return bool(self._hook)

    def stop(self) -> None:
        if self._native_handle and _native is not None:
            _native.hqp_hotkey_stop(self._native_handle)
            return
        if self._hook:
            _user32.UnhookWindowsHookEx(self._hook)
            self._hook = None

    def __del__(self) -> None:
        try:
            if self._native_handle and _native is not None:
                _native.hqp_hotkey_destroy(self._native_handle)
                self._native_handle = None
            else:
                self.stop()
        except Exception:
            pass

    def _matches(self) -> bool:
        for bit, keys in self._MODIFIER_GROUPS:
            active = any(key in self._down for key in keys)
            if bool(self.modifiers & bit) != active:
                return False
        return True

    def _key_chord_matches(self) -> bool:
        return all(key in self._down for key in self.keys)

    def _chord_matches(self) -> bool:
        return self._matches() and self._key_chord_matches()

    def _modifier_down(self) -> bool:
        return any(self._is_modifier_key(key) for key in self._down)

    def _non_modifier_down(self) -> bool:
        return any(not self._is_modifier_key(key) for key in self._down)

    @classmethod
    def _is_modifier_key(cls, key: int) -> bool:
        return key in cls._MODIFIER_KEYS

    def _fire(self) -> None:
        try:
            self.callback()
        except Exception as exc:
            log(f"Hotkey callback failed: {exc}")

    def _resynchronize(self, current: int) -> None:
        stale = [
            key
            for key in self._down
            if key != current
            and key not in self._swallow_keyups
            and not _user32.GetAsyncKeyState(key) & KEY_STATE_DOWN
        ]
        if not stale:
            return

        self._down.difference_update(stale)
        if not self._modifier_down():
            self._modifier_chord_pending = False
            self._modifier_chord_interrupted = False
        if not self._chord_matches():
            self._combo_active = False

    def _on_key_down(self, key: int, injected: bool) -> bool:
        self._down.add(key)

        if not self.keys and not self._is_modifier_key(key):
            if self._modifier_down():
                self._modifier_chord_interrupted = True
        elif (
            not self.keys
            and self._modifier_chord_pending
            and not self._matches()
        ):
            self._modifier_chord_interrupted = True

        if key in self._swallow_keyups:
            return True

        is_trigger_key = (
            key == self.keys[-1] if self.keys else self._is_modifier_key(key)
        )
        if not (
            is_trigger_key
            and (self.allow_injected or not injected)
            and self._chord_matches()
            and not self._combo_active
        ):
            return False

        self._combo_active = True
        if not self.keys:
            self._modifier_chord_pending = True
            self._modifier_chord_interrupted = (
                self._modifier_chord_interrupted or self._non_modifier_down()
            )
            return False

        self._fire()
        self._swallow_keyups.add(key)
        return True

    def _on_key_up(self, key: int) -> bool:
        self._down.discard(key)

        if not self.keys and self._modifier_chord_pending:
            if not self._is_modifier_key(key):
                self._modifier_chord_interrupted = True

            if not self._modifier_down():
                should_fire = (
                    not self._modifier_chord_interrupted
                    and not self._non_modifier_down()
                )
                self._modifier_chord_pending = False
                self._modifier_chord_interrupted = False
                self._combo_active = False
                if should_fire:
                    self._fire()
        elif not self._chord_matches():
            self._combo_active = False
            if not self._modifier_down():
                self._modifier_chord_interrupted = False

        if key in self._swallow_keyups:
            self._swallow_keyups.discard(key)
            return True
        return False

    def _handle(self, n_code: int, w_param: int, l_param: int) -> int:
        try:
            if n_code == 0:
                is_down = w_param in self._KEY_DOWN_MESSAGES
                if is_down or w_param in self._KEY_UP_MESSAGES:
                    info = ctypes.cast(
                        l_param, ctypes.POINTER(KBDLLHOOKSTRUCT)
                    ).contents
                    key = info.vkCode
                    self._resynchronize(key)
                    if is_down:
                        swallow = self._on_key_down(
                            key, bool(info.flags & LLKHF_INJECTED)
                        )
                    else:
                        swallow = self._on_key_up(key)
                    if swallow:
                        return 1
        except Exception as exc:
            log(f"Keyboard hook error: {exc}")

        return _user32.CallNextHookEx(None, n_code, w_param, l_param)


def set_wallpaper(
    path: str | os.PathLike[str],
    style: str = "fill",
) -> bool:
    try:
        wallpaper_path = os.path.abspath(os.fsdecode(os.fspath(path)))
    except (TypeError, ValueError, OSError) as exc:
        raise ValueError(f"Ruta de fondo no válida: {path!r}: {exc}") from exc

    if not os.path.isfile(wallpaper_path):
        raise FileNotFoundError(f"No existe el archivo de fondo: {wallpaper_path}")

    if _native is not None:
        style_index = {
            "fill": 0,
            "fit": 1,
            "stretch": 2,
            "center": 3,
            "tile": 4,
            "span": 5,
        }.get(str(style).casefold(), 0)
        if not _native.hqp_set_wallpaper(wallpaper_path, style_index):
            raise OSError(_native_error() or "Windows could not set the wallpaper.")
        log(f"Desktop wallpaper applied through the native backend: {wallpaper_path}")
        return True

    wallpaper_style, tile = WALLPAPER_STYLES.get(style, WALLPAPER_STYLES["fill"])

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Control Panel\Desktop",
            0,
            winreg.KEY_SET_VALUE,
        ) as key:
            winreg.SetValueEx(key, "WallpaperStyle", 0, winreg.REG_SZ, wallpaper_style)
            winreg.SetValueEx(key, "TileWallpaper", 0, winreg.REG_SZ, tile)
    except OSError as exc:
        log(f"Could not update wallpaper style: {exc}")

    ctypes.set_last_error(0)
    result = _user32.SystemParametersInfoW(
        SPI_SETDESKWALLPAPER,
        0,
        wallpaper_path,
        SPIF_UPDATEINIFILE | SPIF_SENDCHANGE,
    )

    if not result:
        error_code = ctypes.get_last_error()
        detail = (
            ctypes.FormatError(error_code).strip()
            if error_code
            else "Windows no proporcionó detalles"
        )
        message = (
            "Windows no pudo aplicar el fondo "
            f"'{wallpaper_path}' (WinError {error_code}: {detail})"
        )
        log(message)
        raise OSError(message)

    log(f"Desktop wallpaper applied: {wallpaper_path}")
    return True


def wallpaper_engine_is_running(
    executable: str | os.PathLike[str] | None = None,
) -> bool:
    """Check whether either Wallpaper Engine control process is running."""
    if _native is not None:
        return bool(_native.hqp_wallpaper_engine_is_running())

    try:
        result = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=5,
            creationflags=CREATE_NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False

    running = {
        row[0].casefold() for row in csv.reader(result.stdout.splitlines()) if row
    }
    return any(name in running for name in WALLPAPER_ENGINE_IMAGES)


def set_wallpaper_engine(
    executable: str | os.PathLike[str],
    wallpaper_path: str | os.PathLike[str],
) -> bool:
    """Tell Wallpaper Engine to display an installed project or media file."""
    executable = os.path.abspath(os.fspath(executable))
    wallpaper_path = os.path.abspath(os.fspath(wallpaper_path))

    if not os.path.isfile(executable):
        raise FileNotFoundError(
            f"No se encuentra Wallpaper Engine: {executable}"
        )
    if not os.path.isfile(wallpaper_path):
        raise FileNotFoundError(
            f"No se encuentra el proyecto de Wallpaper Engine: {wallpaper_path}"
        )

    if _native is not None:
        if not _native.hqp_set_wallpaper_engine(executable, wallpaper_path):
            raise RuntimeError(
                _native_error() or "Wallpaper Engine rechazó el fondo."
            )
        return True

    engine_dir = os.path.dirname(executable)
    try:
        if not wallpaper_engine_is_running(executable):
            subprocess.Popen(
                [executable],
                cwd=engine_dir,
                creationflags=DETACHED_FLAGS,
                close_fds=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            deadline = time.monotonic() + 20
            while not wallpaper_engine_is_running(executable):
                if time.monotonic() >= deadline:
                    raise TimeoutError(
                        "Wallpaper Engine no inició dentro del tiempo esperado"
                    )
                time.sleep(0.4)

        result = subprocess.run(
            [executable, "-control", "openWallpaper", "-file", wallpaper_path],
            cwd=engine_dir,
            creationflags=CREATE_NO_WINDOW,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=15,
            check=False,
        )
        if result.returncode != 0:
            detail = (result.stderr or result.stdout).strip()
            raise RuntimeError(
                "Wallpaper Engine rechazó el fondo "
                f"(código {result.returncode}): {detail or 'sin detalles'}"
            )
        return True
    except (OSError, subprocess.SubprocessError) as exc:
        log(f"Could not open Wallpaper Engine wallpaper: {exc}")
        raise


def close_wallpaper_engine_wallpapers(
    executable: str | os.PathLike[str],
) -> bool:
    """Close active Wallpaper Engine desktops before applying a still image."""
    executable = os.path.abspath(os.fspath(executable))

    if not os.path.isfile(executable) or not wallpaper_engine_is_running(executable):
        return True

    if _native is not None:
        return bool(_native.hqp_close_wallpaper_engine_wallpapers(executable))

    try:
        result = subprocess.run(
            [executable, "-control", "closeWallpaper"],
            cwd=os.path.dirname(executable),
            creationflags=CREATE_NO_WINDOW,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=5,
            check=False,
        )
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError) as exc:
        log(f"Could not close Wallpaper Engine wallpaper: {exc}")
        return False


def _pythonw() -> str:
    executable = sys.executable or "pythonw.exe"

    if os.path.basename(executable).lower() == "python.exe":
        candidate = os.path.join(os.path.dirname(executable), "pythonw.exe")
        if os.path.exists(candidate):
            return candidate

    return executable


def _app_command(*arguments: str) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, *arguments]
    return [_pythonw(), str(APP_DIR / "app.py"), *arguments]


def _desktop_picker_command() -> str:
    return subprocess.list2cmdline(
        _app_command("--hotkey-open", "--desktop-focus")
    )


def _notify_shell_association_changed() -> None:
    try:
        shell32 = ctypes.WinDLL("shell32")
        notify = shell32.SHChangeNotify
        notify.argtypes = (
            ctypes.c_long,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_void_p,
        )
        notify.restype = None
        notify(SHELL_ASSOC_CHANGED, SHELL_NOTIFY_IDLIST, None, None)
    except (AttributeError, OSError):
        pass


def _registry_value(root: int, path: str, name: str) -> object | None:
    import winreg

    try:
        with winreg.OpenKey(root, path) as key:
            return winreg.QueryValueEx(key, name)[0]
    except FileNotFoundError:
        return None


def _context_menu_key_exists(path: str) -> bool:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path):
            return True
    except FileNotFoundError:
        return False


def _context_menu_is_managed(path: str) -> bool:
    import winreg

    return (
        _registry_value(
            winreg.HKEY_CURRENT_USER,
            path,
            MANAGED_MENU_MARKER,
        )
        is not None
    )


def _builtin_personalize_values() -> dict[str, tuple[str, int]]:
    import winreg

    values: dict[str, tuple[str, int]] = {}
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, BUILTIN_PERSONALIZE_KEY) as key:
            index = 0
            while True:
                try:
                    name, data, kind = winreg.EnumValue(key, index)
                except OSError:
                    break
                if name in COPIED_PERSONALIZE_VALUES and isinstance(data, str):
                    values[name] = (data, kind)
                index += 1
    except FileNotFoundError:
        pass
    return values


def _write_context_menu_command(
    path: str,
    command: str,
    *,
    delegate_override: bool,
) -> None:
    import winreg

    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER,
        path + r"\command",
        0,
        winreg.KEY_SET_VALUE,
    ) as key:
        winreg.SetValueEx(key, "", 0, winreg.REG_SZ, command)
        if delegate_override:
            winreg.SetValueEx(key, "DelegateExecute", 0, winreg.REG_SZ, "")


def install_personalize_override() -> None:
    """Route the built-in desktop Personalize command to the wallpaper picker."""
    import winreg

    if _context_menu_key_exists(PERSONALIZE_KEY) and not _context_menu_is_managed(
        PERSONALIZE_KEY
    ):
        raise FileExistsError(
            "Ya existe una personalización del menú Personalizar que no pertenece a HyprQuickPaper."
        )

    _delete_managed_context_menu_key(HYPRQUICKPAPER_MENU_KEY)
    values = _builtin_personalize_values()
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER,
        PERSONALIZE_KEY,
        0,
        winreg.KEY_SET_VALUE,
    ) as key:
        for name, (data, kind) in values.items():
            winreg.SetValueEx(key, name, 0, kind, data)
        if "" not in values and "MUIVerb" not in values:
            winreg.SetValueEx(
                key,
                "",
                0,
                winreg.REG_SZ,
                PERSONALIZE_FALLBACK_LABEL,
            )
        winreg.SetValueEx(key, MANAGED_MENU_MARKER, 0, winreg.REG_DWORD, 1)

    _write_context_menu_command(
        PERSONALIZE_KEY,
        _desktop_picker_command(),
        delegate_override=True,
    )
    _notify_shell_association_changed()


def install_desktop_context_menu_entry() -> None:
    """Add a separate HyprQuickPaper item to the desktop context menu."""
    import winreg

    if _context_menu_key_exists(HYPRQUICKPAPER_MENU_KEY) and not _context_menu_is_managed(
        HYPRQUICKPAPER_MENU_KEY
    ):
        raise FileExistsError(
            "Ya existe una entrada HyprQuickPaper del menú que no pertenece a esta instalación."
        )

    _delete_managed_context_menu_key(PERSONALIZE_KEY)
    with winreg.CreateKeyEx(
        winreg.HKEY_CURRENT_USER,
        HYPRQUICKPAPER_MENU_KEY,
        0,
        winreg.KEY_SET_VALUE,
    ) as key:
        winreg.SetValueEx(
            key,
            "MUIVerb",
            0,
            winreg.REG_SZ,
            HYPRQUICKPAPER_MENU_LABEL,
        )
        winreg.SetValueEx(key, MANAGED_MENU_MARKER, 0, winreg.REG_DWORD, 1)

    _write_context_menu_command(
        HYPRQUICKPAPER_MENU_KEY,
        _desktop_picker_command(),
        delegate_override=False,
    )
    _notify_shell_association_changed()


def _delete_managed_context_menu_key(path: str) -> bool:
    import winreg

    if not _context_menu_is_managed(path):
        return False

    for key_path in (path + r"\command", path):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key_path)
        except FileNotFoundError:
            pass
    return True


def uninstall_desktop_context_menu() -> list[str]:
    removed = [
        path
        for path in (PERSONALIZE_KEY, HYPRQUICKPAPER_MENU_KEY)
        if _delete_managed_context_menu_key(path)
    ]
    _notify_shell_association_changed()
    return removed


def desktop_context_menu_status() -> dict[str, object]:
    import winreg

    command_key = BUILTIN_PERSONALIZE_KEY + r"\command"
    effective_command = _registry_value(winreg.HKEY_CLASSES_ROOT, command_key, "")
    delegate = _registry_value(
        winreg.HKEY_CLASSES_ROOT,
        command_key,
        "DelegateExecute",
    )
    expected_command = _desktop_picker_command()
    override_installed = _context_menu_is_managed(PERSONALIZE_KEY)

    return {
        "override_instalado": override_installed,
        "entrada_propia_instalada": _context_menu_is_managed(HYPRQUICKPAPER_MENU_KEY),
        "comando_efectivo": effective_command,
        "delegate_execute_efectivo": delegate,
        "comando_esperado": expected_command,
        "personalizar_redirigido": (
            override_installed and effective_command == expected_command and not delegate
        ),
    }


def _is_alive(pid: int) -> bool:
    if _native is not None:
        return bool(_native.hqp_is_process_alive(wt.DWORD(pid)))

    handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False

    try:
        code = wt.DWORD()
        if not _kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == STILL_ACTIVE
    finally:
        _kernel32.CloseHandle(handle)


def _kill_pid(pid: int, timeout: float = 3.0) -> bool:
    if _native is not None:
        return bool(
            _native.hqp_terminate_process(
                wt.DWORD(pid),
                wt.DWORD(max(0, int(timeout * 1000))),
            )
        )

    handle = _kernel32.OpenProcess(PROCESS_TERMINATE | SYNCHRONIZE, False, pid)
    if not handle:
        return False

    try:
        if not _kernel32.TerminateProcess(handle, 0):
            return False
        _kernel32.WaitForSingleObject(handle, int(timeout * 1000))
        return True
    finally:
        _kernel32.CloseHandle(handle)


def _process_image(pid: int) -> str:
    if _native is not None:
        buffer = ctypes.create_unicode_buffer(32768)
        if _native.hqp_process_image(
            wt.DWORD(pid),
            buffer,
            wt.UINT(len(buffer)),
        ):
            return buffer.value
        return ""

    handle = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""

    try:
        buffer = ctypes.create_unicode_buffer(2048)
        size = wt.DWORD(len(buffer))
        if _kernel32.QueryFullProcessImageNameW(
            handle,
            0,
            buffer,
            ctypes.byref(size),
        ):
            return buffer.value
        return ""
    finally:
        _kernel32.CloseHandle(handle)


def _is_python_process(pid: int) -> bool:
    image = _process_image(pid).casefold()
    if getattr(sys, "frozen", False):
        return image == str(Path(sys.executable).resolve()).casefold()
    return image.endswith(("python.exe", "pythonw.exe"))


def read_daemon_pid() -> Optional[int]:
    try:
        return int(DAEMON_PID_FILE.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def stop_daemon() -> None:
    pid = read_daemon_pid()

    if (
        pid is not None
        and pid != os.getpid()
        and _is_alive(pid)
        and _is_python_process(pid)
    ):
        _kill_pid(pid)

    try:
        DAEMON_PID_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def spawn_daemon() -> None:
    LOCAL_APP_DIR.mkdir(parents=True, exist_ok=True)

    subprocess.Popen(
        _app_command("--daemon"),
        cwd=str(APP_DIR),
        creationflags=DETACHED_FLAGS,
        close_fds=True,
    )


def restart_daemon() -> None:
    stop_daemon()
    time.sleep(0.2)
    spawn_daemon()


def open_picker(focus_on_open: bool = True) -> None:
    handle = _kernel32.OpenEventW(
        EVENT_MODIFY_STATE,
        False,
        PICKER_TOGGLE_EVENT_NAME,
    )
    if handle:
        _kernel32.CloseHandle(handle)
        if not request_picker_activation(timeout=1.0):
            log("Picker is running but could not be activated.")
        return

    arguments = _app_command("--hotkey-open")
    if focus_on_open:
        arguments.append("--desktop-focus")

    try:
        process = subprocess.Popen(
            arguments,
            cwd=str(APP_DIR),
            creationflags=DETACHED_FLAGS,
            close_fds=True,
        )
        log(f"Picker process launched (pid {process.pid}).")
    except OSError as exc:
        log(f"Could not launch picker: {exc}")


def close_picker() -> bool:
    """Close the picker if it is open; never launch it."""
    return request_picker_toggle()


def _signal_event(name: str, timeout: float) -> bool:
    if _native is not None:
        timeout_ms = max(0, int(timeout * 1000))
        if name == PICKER_TOGGLE_EVENT_NAME:
            return bool(_native.hqp_request_picker_toggle(timeout_ms))
        if name == PICKER_ACTIVATE_EVENT_NAME:
            return bool(_native.hqp_request_picker_activation(timeout_ms))

    deadline = time.monotonic() + max(0.0, timeout)

    while True:
        handle = _kernel32.OpenEventW(EVENT_MODIFY_STATE, False, name)
        if handle:
            try:
                return bool(_kernel32.SetEvent(handle))
            finally:
                _kernel32.CloseHandle(handle)

        if time.monotonic() >= deadline:
            return False

        time.sleep(0.025)


def _consume_event(handle: Optional[int]) -> bool:
    if not handle:
        return False
    return _kernel32.WaitForSingleObject(handle, 0) == WAIT_OBJECT_0


def request_picker_toggle(timeout: float = 0.0) -> bool:
    """Ask an open picker to close through its named auto-reset event."""
    return _signal_event(PICKER_TOGGLE_EVENT_NAME, timeout)


def consume_picker_toggle() -> bool:
    """Return True when the open picker has been asked to close."""
    if _native is not None:
        return bool(_native.hqp_picker_consume_toggle())
    return _consume_event(_picker_toggle_event)


def request_picker_activation(timeout: float = 0.0) -> bool:
    """Ask the open picker to restore focus without closing it."""
    return _signal_event(PICKER_ACTIVATE_EVENT_NAME, timeout)


def consume_picker_activation() -> bool:
    """Return True when the open picker has been asked to restore focus."""
    if _native is not None:
        return bool(_native.hqp_picker_consume_activation())
    return _consume_event(_picker_activate_event)


def _create_picker_event(name: str, description: str) -> Optional[int]:
    handle = _kernel32.CreateEventW(None, False, False, name)
    if handle:
        _keep_alive.append(handle)
        return handle

    log(f"Could not create the picker {description} event.")
    return None


def single_instance_picker() -> Optional[int]:
    """Hold the picker mutex and create events, or activate the existing picker."""
    global _picker_toggle_event, _picker_activate_event

    if _native is not None:
        if _native.hqp_picker_ipc_start():
            return 1
        error = _native_error()
        if error:
            log(f"Could not acquire the native picker instance: {error}")
        return None

    ctypes.set_last_error(0)
    handle = _kernel32.CreateMutexW(None, False, MUTEX_NAME)

    if not handle:
        return None

    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        _kernel32.CloseHandle(handle)
        request_picker_activation(timeout=1.0)
        return None

    _picker_toggle_event = _create_picker_event(PICKER_TOGGLE_EVENT_NAME, "toggle")
    _picker_activate_event = _create_picker_event(
        PICKER_ACTIVATE_EVENT_NAME, "activation"
    )

    _keep_alive.append(handle)
    return handle


def message_box(
    message: str,
    title: str = "HyprQuickPaper",
    flags: int = 0x00000010,
) -> None:
    if _native is not None:
        _native.hqp_show_message_box(message, title, wt.UINT(flags))
        return
    try:
        _user32.MessageBoxW(None, message, title, flags)
    except Exception:
        pass


def _foreground_root() -> Optional[int]:
    foreground = _user32.GetForegroundWindow()
    if not foreground:
        return None
    return _user32.GetAncestor(foreground, GA_ROOT) or foreground


def is_desktop_foreground() -> bool:
    """Return whether the active top-level window is the Windows desktop."""
    if _native is not None:
        return bool(_native.hqp_is_desktop_foreground())

    root = _foreground_root()
    if root is None:
        return False

    class_name = ctypes.create_unicode_buffer(256)
    if not _user32.GetClassNameW(root, class_name, len(class_name)):
        return False

    return class_name.value in {"Progman", "WorkerW"}


def is_window_foreground(hwnd: int) -> bool:
    """Return whether a window or one of its child windows is foreground."""
    if _native is not None:
        return bool(_native.hqp_is_window_foreground(ctypes.c_size_t(int(hwnd))))
    root = _foreground_root()
    return root is not None and int(root) == int(hwnd)


def place_window_behind_apps(hwnd: int) -> bool:
    """Place a window above the desktop but below regular application windows."""
    if _native is not None:
        result = bool(_native.hqp_place_window_behind_apps(ctypes.c_size_t(int(hwnd))))
        if not result:
            log("Could not place the picker behind application windows.")
        return result

    desktop = _user32.FindWindowW("Progman", None)
    if not desktop:
        log("Could not locate the Windows desktop window.")
        return False

    insert_after = _user32.GetWindow(desktop, GW_HWNDPREV) or 0
    result = _user32.SetWindowPos(
        wt.HWND(int(hwnd)),
        insert_after,
        0,
        0,
        0,
        0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE | SWP_NOOWNERZORDER,
    )
    if not result:
        log("Could not place the picker behind application windows.")
        return False

    return True


_MODIFIERS = {
    "ctrl": MOD_CONTROL,
    "control": MOD_CONTROL,
    "alt": MOD_ALT,
    "shift": MOD_SHIFT,
    "win": MOD_WIN,
    "super": MOD_WIN,
    "meta": MOD_WIN,
    "cmd": MOD_WIN,
}

_NAMED_KEYS = {
    "space": 0x20,
    "tab": 0x09,
    "escape": 0x1B,
    "esc": 0x1B,
    "enter": 0x0D,
    "return": 0x0D,
    "insert": 0x2D,
    "delete": 0x2E,
    "del": 0x2E,
    "supr": 0x2E,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
}


def _parse_key(part: str) -> int:
    if part in _NAMED_KEYS:
        return _NAMED_KEYS[part]

    if len(part) == 1 and part.isascii() and part.isalnum():
        return ord(part.upper())

    if part.startswith("f") and part[1:].isascii() and part[1:].isdigit():
        number = int(part[1:])
        if 1 <= number <= 24:
            return 0x70 + number - 1

    if part.startswith("0x"):
        code = int(part, 16)
        if 1 <= code <= 0xFE:
            return code

    raise ValueError(f"Unknown hotkey part: {part}")


def parse_hotkey(value: object) -> tuple[int, tuple[int, ...]]:
    """Parse a hotkey chord into modifier flags and non-modifier keys."""
    if _native is not None:
        text = str(value or "").replace("-", "+").strip() or "win+w"
        modifiers = wt.UINT()
        key_count = wt.UINT()
        native_keys = (wt.UINT * 64)()
        if not _native.hqp_parse_hotkey(
            text,
            ctypes.byref(modifiers),
            native_keys,
            wt.UINT(len(native_keys)),
            ctypes.byref(key_count),
        ):
            raise ValueError(_native_error() or "Invalid hotkey configuration.")
        return int(modifiers.value), tuple(
            int(native_keys[index]) for index in range(key_count.value)
        )

    parts = [
        part.strip().lower()
        for part in str(value or "").replace("-", "+").split("+")
        if part.strip()
    ]

    if not parts:
        parts = ["win", "w"]

    modifiers = 0
    keys: list[int] = []

    for part in parts:
        if part in _MODIFIERS:
            modifiers |= _MODIFIERS[part]
        else:
            keys.append(_parse_key(part))

    if not modifiers:
        raise ValueError("Incluye al menos una tecla modificadora.")

    return modifiers, tuple(dict.fromkeys(keys))


def daemon_main() -> int:
    LOCAL_APP_DIR.mkdir(parents=True, exist_ok=True)

    current_pid = os.getpid()
    existing = read_daemon_pid()
    if (
        existing
        and existing != current_pid
        and _is_alive(existing)
        and _is_python_process(existing)
    ):
        return 0

    config = load_config()
    open_hotkey = config.get("hotkey", "win+w")
    close_hotkey = config.get("close_hotkey", "win+q")

    try:
        open_modifiers, open_keys = parse_hotkey(open_hotkey)
        close_modifiers, close_keys = parse_hotkey(close_hotkey)
    except ValueError as exc:
        log(f"Invalid hotkey configuration: {exc}")
        return 1

    if _native is not None:
        def native_open(_context: int | None, focus_on_open: int) -> None:
            try:
                open_picker(focus_on_open=bool(focus_on_open))
            except Exception as exc:
                log(f"Could not open the picker from a native hotkey: {exc}")

        def native_close(_context: int | None) -> None:
            try:
                close_picker()
            except Exception as exc:
                log(f"Could not close the picker from a native hotkey: {exc}")

        open_callback = _NATIVE_OPEN_CALLBACK(native_open)
        close_callback = _NATIVE_CLOSE_CALLBACK(native_close)
        try:
            DAEMON_PID_FILE.write_text(str(current_pid), encoding="utf-8")
            log(
                "Native global keyboard hooks registered "
                f"(open: {open_hotkey}; close: {close_hotkey})."
            )
            log(f"Hotkey daemon started (pid {current_pid}).")
            result = int(
                _native.hqp_hotkey_daemon_run(
                    str(open_hotkey),
                    str(close_hotkey),
                    open_callback,
                    close_callback,
                    None,
                )
            )
            if result != 0:
                detail = _native_error()
                log(f"Native hotkey daemon stopped with code {result}. {detail}")
                message_box(
                    f"No se pudieron activar los atajos globales.\n\n"
                    f"{detail or 'Comprueba la configuración de atajos.'}",
                    "HyprQuickPaper",
                )
            return result
        except OSError as exc:
            log(f"Native hotkey daemon failed: {exc}")
            return 1
        finally:
            try:
                if read_daemon_pid() == current_pid:
                    DAEMON_PID_FILE.unlink(missing_ok=True)
            except OSError:
                pass
            log("Hotkey daemon stopped.")

    thread_id = _kernel32.GetCurrentThreadId()

    def post_message(message_id: int) -> None:
        focus_on_open = message_id == WM_APP_OPEN_PICKER
        if not _user32.PostThreadMessageW(
            thread_id,
            message_id,
            int(focus_on_open),
            0,
        ):
            log(f"Could not post hotkey message {message_id}.")

    hooks: list[LowLevelHotkey] = []
    hook_definitions = (
        (close_modifiers, close_keys, WM_APP_CLOSE_PICKER, close_hotkey),
        (open_modifiers, open_keys, WM_APP_OPEN_PICKER, open_hotkey),
    )
    for modifiers, keys, message_id, hotkey_text in hook_definitions:
        hook = LowLevelHotkey(
            modifiers,
            keys,
            lambda message_id=message_id: post_message(message_id),
        )
        if not hook.start():
            for started in hooks:
                started.stop()
            log(f"Could not install the low-level keyboard hook for '{hotkey_text}'.")
            message_box(
                f"No se pudo activar el atajo global '{hotkey_text}'.\n\n"
                "Vuelve a abrir HyprQuickPaper para reiniciar el servicio.",
                "HyprQuickPaper",
            )
            return 1
        hooks.append(hook)

    message = wt.MSG()
    try:
        DAEMON_PID_FILE.write_text(str(current_pid), encoding="utf-8")
        log(
            "Global keyboard hooks registered "
            f"(open: {open_hotkey}; close: {close_hotkey})."
        )
        log(f"Hotkey daemon started (pid {current_pid}).")

        while _user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            if message.message == WM_APP_OPEN_PICKER:
                open_picker(focus_on_open=bool(message.wParam))
            elif message.message == WM_APP_CLOSE_PICKER:
                close_picker()
    except OSError as exc:
        log(f"Hotkey daemon failed: {exc}")
        return 1
    finally:
        for hook in hooks:
            hook.stop()
        try:
            if read_daemon_pid() == current_pid:
                DAEMON_PID_FILE.unlink(missing_ok=True)
        except OSError:
            pass
        log("Hotkey daemon stopped.")

    return 0
