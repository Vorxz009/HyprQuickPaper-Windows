import json
from pathlib import Path
from typing import Dict, Iterable, Optional, Union, cast

from PIL import Image

from wallpaper.colors import classify_rgb, dominant_rgb, rgb_to_hex


COLOR_METADATA_VERSION = 2


class MetadataStore:
    def __init__(self, path: Union[str, Path]) -> None:
        self.path = Path(path).expanduser()
        self.data: Dict[str, Dict[str, object]] = {}

    def load(self) -> Dict[str, Dict[str, object]]:
        if not self.path.is_file():
            self.data = {}
            return self.data

        try:
            with self.path.open("r", encoding="utf-8") as file:
                loaded_raw: object = json.load(file)
            if not isinstance(loaded_raw, dict):
                self.data = {}
                return self.data

            loaded: dict[object, object] = cast(
                dict[object, object],
                loaded_raw,
            )
            loaded_data: Dict[str, Dict[str, object]] = {}
            for filename_raw, entry_raw in loaded.items():
                if not isinstance(filename_raw, str):
                    continue
                if not isinstance(entry_raw, dict):
                    continue
                entry_object: dict[object, object] = cast(
                    dict[object, object],
                    entry_raw,
                )
                loaded_data[filename_raw] = {
                    str(key): value
                    for key, value in entry_object.items()
                }
            self.data = loaded_data
        except (OSError, json.JSONDecodeError):
            self.data = {}

        return self.data

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary_path = self.path.with_suffix(f"{self.path.suffix}.tmp")
        temporary_path.write_text(
            json.dumps(self.data, indent=4) + "\n",
            encoding="utf-8",
        )
        temporary_path.replace(self.path)

    def get(
        self,
        filename: str,
    ) -> Optional[Dict[str, object]]:
        return self.data.get(filename)

    def set(
        self,
        filename: str,
        mtime: float,
        dominant_color: str,
        color_group: Optional[str],
    ) -> None:
        self.data[filename] = {
            "mtime": mtime,
            "color_version": COLOR_METADATA_VERSION,
            "dominant_color": dominant_color,
            "color_group": color_group,
        }

    def is_current(self, filename: str, mtime: float) -> bool:
        entry = self.get(filename)
        return (
            entry is not None
            and entry.get("mtime") == mtime
            and entry.get("color_version") == COLOR_METADATA_VERSION
        )

    def update_from_thumbnail(
        self,
        wallpaper_path: Union[str, Path],
        thumbnail_path: Union[str, Path],
    ) -> bool:
        wallpaper_path = Path(wallpaper_path).expanduser()
        thumbnail_path = Path(thumbnail_path).expanduser()
        filename = wallpaper_path.name

        try:
            mtime = wallpaper_path.stat().st_mtime
        except OSError:
            return False

        if self.is_current(filename, mtime):
            return False
        if not thumbnail_path.is_file():
            return False

        try:
            with Image.open(thumbnail_path) as source:
                red, green, blue = dominant_rgb(source.convert("RGB"))
        except Exception:
            return False

        dominant_color = rgb_to_hex(red, green, blue)
        color_group = classify_rgb(red, green, blue)
        self.set(filename, mtime, dominant_color, color_group)
        return True

    def remove_missing(self, filenames: Iterable[str]) -> None:
        existing = set(filenames)
        self.data = {
            filename: entry
            for filename, entry in self.data.items()
            if filename in existing
        }
