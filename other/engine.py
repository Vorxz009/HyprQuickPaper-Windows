"""Discover Wallpaper Engine projects and their local preview images."""

import hashlib
import json
import os
import re
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, cast


WORKSHOP_APP_ID = "431960"
ENGINE_EXECUTABLES: tuple[str, ...] = ("wallpaper64.exe", "wallpaper32.exe")
VIDEO_EXTENSIONS: frozenset[str] = frozenset(
    {".mp4", ".webm", ".avi", ".wmv", ".mov", ".m4v"}
)
IMAGE_EXTENSIONS: frozenset[str] = frozenset(
    {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
)
HTML_EXTENSIONS: frozenset[str] = frozenset({".html", ".htm"})
PREVIEW_NAMES: tuple[str, ...] = (
    "preview.jpg",
    "preview.png",
    "preview.webp",
    "preview.jpeg",
    "thumbnail.jpg",
    "thumbnail.png",
    "thumb.jpg",
    "thumb.png",
)

_LIBRARY_PATH_PATTERN = re.compile(r'"path"\s*"([^"]+)"', re.IGNORECASE)


def _path_identity(path: Path) -> str:
    try:
        return str(path.resolve()).casefold()
    except (OSError, RuntimeError):
        return str(path).casefold()


@dataclass(frozen=True)
class WallpaperItem:
    """One carousel item, backed by an image preview and an apply target."""

    preview: Path
    title: str
    source: Path
    engine_exe: Optional[Path] = None
    cache_key: str = ""

    @classmethod
    def local(cls, path: str | Path) -> "WallpaperItem":
        path = Path(path)
        return cls(path, path.stem, path, None, path.name)

    @classmethod
    def engine(
        cls,
        preview: str | Path,
        title: str,
        source: str | Path,
        executable: str | Path,
    ) -> "WallpaperItem":
        source = Path(source)
        digest = hashlib.sha1(
            _path_identity(source).encode("utf-8"), usedforsecurity=False
        ).hexdigest()[:14]
        return cls(
            Path(preview),
            title,
            source,
            Path(executable),
            f"engine_{digest}",
        )

    @property
    def name(self) -> str:
        return self.cache_key or self.preview.name

    @property
    def suffix(self) -> str:
        return self.preview.suffix

    @property
    def is_engine(self) -> bool:
        return self.engine_exe is not None

    def __fspath__(self) -> str:
        return os.fspath(self.preview)

    def __str__(self) -> str:
        return self.title


def steam_library_paths() -> list[Path]:
    roots: set[Path] = set()

    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            value, _ = winreg.QueryValueEx(key, "SteamPath")
            roots.add(Path(value))
    except (ImportError, OSError):
        pass

    for env_name in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        base = os.environ.get(env_name)
        if base:
            roots.add(Path(base) / "Steam")

    discovered = set(roots)
    for root in roots:
        manifest = root / "steamapps" / "libraryfolders.vdf"
        try:
            contents = manifest.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue

        for value in _LIBRARY_PATH_PATTERN.findall(contents):
            discovered.add(Path(value.replace("\\\\", "\\")))

    return sorted(discovered, key=lambda path: str(path).casefold())


def find_wallpaper_engine() -> tuple[Path | None, list[Path]]:
    libraries = steam_library_paths()

    for library in libraries:
        engine_dir = library / "steamapps" / "common" / "wallpaper_engine"
        for executable in ENGINE_EXECUTABLES:
            candidate = engine_dir / executable
            if candidate.is_file():
                return candidate, libraries

    return None, libraries


def _safe_project_path(project_root: Path, value: object) -> Path | None:
    if not value:
        return None

    try:
        candidate = (project_root / str(value)).resolve()
        if candidate.is_relative_to(project_root) and candidate.is_file():
            return candidate
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def _load_project_data(project_file: Path) -> dict[str, Any]:
    try:
        loaded = json.loads(project_file.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    if not isinstance(loaded, dict):
        return {}
    return cast(dict[str, Any], loaded)


def _first_file_with_suffix(directory: Path, suffixes: frozenset[str]) -> Path | None:
    try:
        return next(
            (
                path
                for path in sorted(directory.iterdir())
                if path.is_file() and path.suffix.casefold() in suffixes
            ),
            None,
        )
    except OSError:
        return None


def _largest_image(directory: Path) -> Path | None:
    try:
        candidates = [
            path
            for path in sorted(directory.iterdir())
            if path.is_file() and path.suffix.casefold() in IMAGE_EXTENSIONS
        ]
        return max(candidates, key=lambda path: path.stat().st_size, default=None)
    except OSError:
        return None


def _find_preview(
    project_dir: Path, project_root: Path, data: dict[str, Any]
) -> Path | None:
    declared: Iterable[object] = (data.get("preview"), *PREVIEW_NAMES)
    for name in declared:
        preview = _safe_project_path(project_root, name)
        if preview is not None:
            return preview
    return _largest_image(project_dir)


def _find_source(
    project_dir: Path,
    project_root: Path,
    project_file: Path,
    kind: str,
    data: dict[str, Any],
) -> Path | None:
    if kind == "video":
        source = _safe_project_path(project_root, data.get("file"))
        if source is not None and source.suffix.casefold() in VIDEO_EXTENSIONS:
            return source
        return _first_file_with_suffix(project_dir, VIDEO_EXTENSIONS)

    if kind == "web":
        source = _safe_project_path(project_root, data.get("file"))
        if source is None or source.suffix.casefold() not in HTML_EXTENSIONS:
            source = _safe_project_path(project_root, "index.html")
        return source

    if project_file.is_file():
        return project_file
    source = _safe_project_path(project_root, "scene.pkg")
    if source is None and kind != "scene":
        source = _safe_project_path(project_root, data.get("file"))
    return source


def _read_project(project_dir: Path) -> tuple[Path, str, Path] | None:
    project_file = project_dir / "project.json"
    data = _load_project_data(project_file)

    kind = str(data.get("type", "")).casefold()
    if kind == "application":
        return None

    try:
        project_root = project_dir.resolve()
    except (OSError, RuntimeError):
        return None

    preview = _find_preview(project_dir, project_root, data)
    if preview is None:
        return None

    source = _find_source(project_dir, project_root, project_file, kind, data)
    if source is None or not source.is_file():
        return None

    title = str(data.get("title") or project_dir.name).strip()
    return preview, title, source


def _project_roots(
    engine_dir: Path, libraries: Iterable[Path]
) -> Iterator[Path]:
    for library in libraries:
        yield library / "steamapps" / "workshop" / "content" / WORKSHOP_APP_ID

    projects = engine_dir / "projects"
    for name in ("myprojects", WORKSHOP_APP_ID, "backup", "defaultprojects", "workshop"):
        yield projects / name


def list_wallpaper_engine_items(
    executable: str | Path | None,
    libraries: Sequence[Path] | None = None,
) -> list[WallpaperItem]:
    if not executable:
        return []

    executable = Path(executable)
    libraries = list(libraries or steam_library_paths())

    items: list[WallpaperItem] = []
    seen: set[str] = set()
    for root in _project_roots(executable.parent, libraries):
        try:
            folders = [path for path in root.iterdir() if path.is_dir()]
        except OSError:
            continue

        for folder in folders:
            project = _read_project(folder)
            if project is None:
                continue

            preview, title, source = project
            identity = _path_identity(source)
            if identity in seen:
                continue
            seen.add(identity)
            items.append(WallpaperItem.engine(preview, title, source, executable))

    return sorted(items, key=lambda item: item.title.casefold())
