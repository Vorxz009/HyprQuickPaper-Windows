"""Thumbnail cache and color metadata generation for Windows.

Replacement for scripts/cache.sh + cache/metadata.py.  Only needs Pillow.
"""

import json
from pathlib import Path
from typing import Callable, cast

from PIL import Image, ImageFile, ImageOps

from wallpaper.colors import classify_rgb, dominant_rgb as extract_dominant_rgb, rgb_to_hex
from other.common import list_wallpapers, thumbnail_path

ImageFile.LOAD_TRUNCATED_IMAGES = True

THUMBNAIL_MAX_HEIGHT = 720
JPEG_QUALITY = 88

COLOR_METADATA_VERSION = 2


def flatten_image(image: Image.Image) -> Image.Image:
    """Composite transparency over black and return an RGB image."""
    if image.mode in ("RGBA", "LA", "P"):
        image = image.convert("RGBA")
        background = Image.new("RGB", image.size, (0, 0, 0))
        background.paste(image, mask=image.getchannel("A"))
        return background

    return image.convert("RGB")


def create_thumbnail(
    source: str | Path,
    destination: str | Path,
) -> None:
    with Image.open(source) as image:
        image = ImageOps.exif_transpose(image)
        image = flatten_image(image)
        image.thumbnail((100000, THUMBNAIL_MAX_HEIGHT), Image.Resampling.LANCZOS)
        image.save(destination, "JPEG", quality=JPEG_QUALITY, optimize=True)


def build_thumbnails(
    wallpaper_dir: str | Path,
    cache_dir: str | Path,
    should_stop: Callable[[], bool] | None = None,
) -> int:
    wallpaper_dir = Path(wallpaper_dir).expanduser()
    cache_dir = Path(cache_dir).expanduser()
    cache_dir.mkdir(parents=True, exist_ok=True)

    wallpapers = list_wallpapers(wallpaper_dir)
    names = {path.name for path in wallpapers}

    generated = 0

    for wallpaper in wallpapers:
        if should_stop is not None and should_stop():
            return generated

        destination = thumbnail_path(cache_dir, wallpaper.name)

        try:
            source_mtime = wallpaper.stat().st_mtime
            if (
                destination.is_file()
                and destination.stat().st_mtime >= source_mtime
            ):
                continue
        except OSError:
            continue

        try:
            create_thumbnail(wallpaper, destination)
            generated += 1
        except Exception:
            try:
                destination.unlink(missing_ok=True)
            except OSError:
                pass

    try:
        for cached in cache_dir.iterdir():
            if not cached.is_file() or not cached.name.endswith(".jpg"):
                continue
            source_name = cached.name[:-4]
            if source_name not in names:
                cached.unlink(missing_ok=True)
    except OSError:
        pass

    return generated


def dominant_rgb(image: Image.Image) -> tuple[int, int, int]:
    return extract_dominant_rgb(image)


def build_metadata(
    wallpaper_dir: str | Path,
    cache_dir: str | Path,
    should_stop: Callable[[], bool] | None = None,
) -> int:
    wallpaper_dir = Path(wallpaper_dir).expanduser()
    cache_dir = Path(cache_dir).expanduser()
    metadata_path = cache_dir / "metadata.json"

    data: dict[str, dict[str, object]] = {}
    try:
        with metadata_path.open("r", encoding="utf-8") as fh:
            loaded = cast(object, json.load(fh))
        if isinstance(loaded, dict):
            loaded_entries = cast(dict[object, object], loaded)
            for name, entry in loaded_entries.items():
                if isinstance(name, str) and isinstance(entry, dict):
                    entry_data = cast(dict[object, object], entry)
                    data[name] = {
                        str(key): value
                        for key, value in entry_data.items()
                    }
    except (OSError, ValueError):
        pass

    wallpapers = list_wallpapers(wallpaper_dir)
    filenames = {path.name for path in wallpapers}
    updated = 0

    for wallpaper in wallpapers:
        if should_stop is not None and should_stop():
            return updated

        name = wallpaper.name
        try:
            mtime = wallpaper.stat().st_mtime
        except OSError:
            continue

        entry = data.get(name)

        if (
            isinstance(entry, dict)
            and entry.get("mtime") == mtime
            and entry.get("color_version") == COLOR_METADATA_VERSION
        ):
            continue

        thumbnail = thumbnail_path(cache_dir, name)

        if not thumbnail.is_file():
            continue

        try:
            with Image.open(thumbnail) as image:
                red, green, blue = dominant_rgb(image.convert("RGB"))
        except Exception:
            continue

        data[name] = {
            "mtime": mtime,
            "color_version": COLOR_METADATA_VERSION,
            "dominant_color": rgb_to_hex(red, green, blue),
            "color_group": classify_rgb(red, green, blue),
        }
        updated += 1

    data = {
        name: entry
        for name, entry in data.items()
        if name in filenames
    }

    cache_dir.mkdir(parents=True, exist_ok=True)
    temporary_path = metadata_path.with_suffix(".json.tmp")
    temporary_path.write_text(
        json.dumps(data, indent=4) + "\n",
        encoding="utf-8",
    )
    temporary_path.replace(metadata_path)

    return updated


def process_all(
    wallpaper_dir: str | Path,
    cache_dir: str | Path,
    should_stop: Callable[[], bool] | None = None,
) -> None:
    build_thumbnails(wallpaper_dir, cache_dir, should_stop)
    build_metadata(wallpaper_dir, cache_dir, should_stop)
