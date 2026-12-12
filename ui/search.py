from __future__ import annotations

import ctypes
from ctypes import wintypes
from pathlib import Path
from typing import Callable


_SearchEventCallback = ctypes.CFUNCTYPE(
    None,
    ctypes.c_int,
    ctypes.c_wchar_p,
)

class NativeSearchBar:
    TEXT_CHANGED = 1
    SUBMIT = 2
    CLOSE = 3
    CLEARED = 4

    def __init__(self) -> None:
        self._library: ctypes.CDLL | None = None
        self._callback: object | None = None
        self._created = False

    @property
    def created(self) -> bool:
        return self._created

    def create(
        self,
        parent: int,
        width: int,
        height: int,
        on_event: Callable[[int, str], None],
    ) -> None:
        library_path = self._find_library()
        if not _has_trusted_signature(library_path):
            raise RuntimeError(
                "The native search DLL has no trusted Authenticode signature; "
                "it was not loaded."
            )
        library = ctypes.CDLL(str(library_path))

        def dispatch(event: int, text: str | None) -> None:
            on_event(event, text or "")

        callback = _SearchEventCallback(dispatch)

        library.HGS_Create.argtypes = [
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            _SearchEventCallback,
        ]
        library.HGS_Create.restype = wintypes.BOOL
        library.HGS_Focus.argtypes = []
        library.HGS_Focus.restype = None
        library.HGS_Resize.argtypes = [ctypes.c_int, ctypes.c_int]
        library.HGS_Resize.restype = None
        library.HGS_Destroy.argtypes = []
        library.HGS_Destroy.restype = None
        library.HGS_GetLastError.argtypes = []
        library.HGS_GetLastError.restype = ctypes.c_wchar_p

        if not library.HGS_Create(
            wintypes.HWND(parent),
            width,
            height,
            callback,
        ):
            error = library.HGS_GetLastError() or "Unknown Direct3D error."
            raise RuntimeError(error)

        self._library = library
        self._callback = callback
        self._created = True

    def focus(self) -> None:
        if self._created and self._library is not None:
            self._library.HGS_Focus()

    def resize(self, width: int, height: int) -> None:
        if self._created and self._library is not None:
            self._library.HGS_Resize(width, height)

    def destroy(self) -> None:
        if self._created and self._library is not None:
            self._library.HGS_Destroy()
        self._created = False
        self._callback = None
        self._library = None

    @staticmethod
    def _find_library() -> Path:
        project_root = Path(__file__).resolve().parents[1]
        build_dir = project_root / "native" / "build"
        candidates = (
            build_dir / "Release" / "HyprQuickPaperNativeSearch.dll",
            build_dir / "Debug" / "HyprQuickPaperNativeSearch.dll",
            build_dir / "HyprQuickPaperNativeSearch.dll",
        )
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        raise FileNotFoundError(
            "Native search bar DLL was not found. Run install.bat "
            "or build the native/ CMake project."
        )


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", wintypes.DWORD),
        ("Data2", wintypes.WORD),
        ("Data3", wintypes.WORD),
        ("Data4", ctypes.c_ubyte * 8),
    ]


_WINTRUST_ACTION_GENERIC_VERIFY_V2 = _GUID(
    0x00AAC56B,
    0xCD44,
    0x11D0,
    (ctypes.c_ubyte * 8)(0x8C, 0xC2, 0x00, 0xC0, 0x4F, 0xC2, 0x95, 0xEE),
)


class _WINTRUST_FILE_INFO(ctypes.Structure):
    _fields_ = [
        ("cbStruct", wintypes.DWORD),
        ("pcwszFilePath", wintypes.LPCWSTR),
        ("hFile", wintypes.HANDLE),
        ("pgKnownSubject", ctypes.POINTER(_GUID)),
    ]


class _WINTRUST_DATA(ctypes.Structure):
    _fields_ = [
        ("cbStruct", wintypes.DWORD),
        ("pPolicyCallbackData", ctypes.c_void_p),
        ("pSIPClientData", ctypes.c_void_p),
        ("dwUIChoice", wintypes.DWORD),
        ("fdwRevocationChecks", wintypes.DWORD),
        ("dwUnionChoice", wintypes.DWORD),
        ("pFile", ctypes.POINTER(_WINTRUST_FILE_INFO)),
        ("dwStateAction", wintypes.DWORD),
        ("hWVTStateData", wintypes.HANDLE),
        ("pwszURLReference", wintypes.LPWSTR),
        ("dwProvFlags", wintypes.DWORD),
        ("dwUIContext", wintypes.DWORD),
        ("pSignatureSettings", ctypes.c_void_p),
    ]


def _has_trusted_signature(path: Path) -> bool:
    wintrust = ctypes.WinDLL("wintrust", use_last_error=True)
    verify_trust = wintrust.WinVerifyTrust
    verify_trust.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(_WINTRUST_DATA),
    ]
    verify_trust.restype = ctypes.c_long

    file_info = _WINTRUST_FILE_INFO(
        ctypes.sizeof(_WINTRUST_FILE_INFO),
        str(path),
        None,
        None,
    )
    trust_data = _WINTRUST_DATA(
        ctypes.sizeof(_WINTRUST_DATA),
        None,
        None,
        2,
        0,
        1,
        ctypes.pointer(file_info),
        0,
        None,
        None,
        0x1000,
        0,
        None,
    )
    return (
        verify_trust(
            None,
            ctypes.byref(_WINTRUST_ACTION_GENERIC_VERIFY_V2),
            ctypes.byref(trust_data),
        )
        == 0
    )
