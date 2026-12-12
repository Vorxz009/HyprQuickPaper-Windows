"""Shared configuration and constants for HyprQuickPaper Windows."""

import json
import os
import sys
from pathlib import Path
from typing import Any, cast

LOCAL_APP_DIR = Path(
    os.environ.get("LOCALAPPDATA")
    or (Path.home() / "AppData" / "Local")
) / "HyprQuickPaper"
APP_DIR: Path = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parents[1]
)
CONFIG_FILE: Path = (
    LOCAL_APP_DIR / "config.json"
    if getattr(sys, "frozen", False)
    else APP_DIR / "config" / "config.json"
)
CACHE_DIR = LOCAL_APP_DIR / "cache"
LOG_FILE = LOCAL_APP_DIR / "app.log"
DAEMON_PID_FILE = LOCAL_APP_DIR / "daemon.pid"

EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}

COLOR_ORDER = [
    "red",
    "orange",
    "yellow",
    "green",
    "cyan",
    "blue",
    "purple",
    "pink",
    "gray",
]

COLOR_VALUES = {
    "red": "#E53935",
    "orange": "#FB8C00",
    "yellow": "#FDD835",
    "green": "#43A047",
    "cyan": "#00ACC1",
    "blue": "#1E88E5",
    "purple": "#8E24AA",
    "pink": "#D81B60",
    "gray": "#9E9E9E",
}

WALLPAPER_STYLES = {
    "fill": ("10", "0"),
    "fit": ("6", "0"),
    "stretch": ("2", "0"),
    "center": ("0", "0"),
    "tile": ("0", "1"),
}


def default_config() -> dict[str, Any]:
    return {
        "wallpaper_path": str(Path.home() / "Pictures"),
        "cache_path": str(CACHE_DIR),
        "number_of_pictures": 7,
        "panel_height": 500,
        "spacing": 4.0,
        "shear": 0.3,
        "horizontal_scale": 1.6,
        "vertical_scale": 1.1,
        "border_color": "#4B4B50",
        "filter_opacity": 60,
        "settings_opacity": 88,
        "cache_batch_size": 20,
        "hotkey": "win+w",
        "close_hotkey": "win+q",
        "wallpaper_style": "fill",
        "search_provider": "codex",
        "codex_search_enabled": True,
        "claude_search_enabled": True,
        "wallpaper_engine_store_enabled": True,
        "moewalls_search_enabled": True,
    }


def load_config() -> dict[str, Any]:
    config = default_config()

    try:
        with CONFIG_FILE.open("r", encoding="utf-8") as fh:
            saved = json.load(fh)
        if isinstance(saved, dict):
            config.update(cast(dict[str, Any], saved))
            config.pop("wallpaperflare_search_enabled", None)
    except (OSError, ValueError):
        pass

    return config


def save_config(config: dict[str, Any]) -> None:
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_FILE.with_suffix(".json.tmp")
    tmp.write_text(
        json.dumps(config, indent=4, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    tmp.replace(CONFIG_FILE)


def load_metadata(cache_dir: str | Path | None = None) -> dict[str, Any]:
    cache_dir = Path(
        cache_dir or cast(str | Path, load_config()["cache_path"])
    ).expanduser()
    path = cache_dir / "metadata.json"

    try:
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            return cast(dict[str, Any], data)
    except (OSError, ValueError):
        pass

    return {}


def list_wallpapers(directory: str | Path) -> list[Path]:
    directory = Path(directory).expanduser()

    try:
        return sorted(
            (
                path
                for path in directory.iterdir()
                if path.is_file() and path.suffix.lower() in EXTENSIONS
            ),
            key=lambda path: path.name.casefold(),
        )
    except OSError:
        return []


def thumbnail_path(cache_dir: str | Path, filename: str) -> Path:
    """Cache file for a wallpaper thumbnail (always JPEG)."""
    return Path(cache_dir) / (filename + ".jpg")


def log(message: str) -> None:
    try:
        LOCAL_APP_DIR.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(message.rstrip() + "\n")
    except OSError:
        pass
