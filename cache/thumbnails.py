import sys
from pathlib import Path
from typing import Iterable, Union

from cache.cache import create_thumbnail, process_all
from other.common import thumbnail_path

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png"}
THUMBNAIL_HEIGHT = 500


def generate_thumbnails(
    wallpapers: Iterable[Union[str, Path]],
    cache_dir: Union[str, Path],
) -> None:
    cache_dir = Path(cache_dir).expanduser()
    cache_dir.mkdir(parents=True, exist_ok=True)

    for wallpaper in wallpapers:
        wallpaper = Path(wallpaper)
        destination = thumbnail_path(cache_dir, wallpaper.name)

        try:
            if (
                destination.is_file()
                and destination.stat().st_mtime >= wallpaper.stat().st_mtime
            ):
                continue
            create_thumbnail(wallpaper, destination)
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"Failed to create thumbnail for {wallpaper}: {exc}", file=sys.stderr)


def process_directory(
    wallpaper_dir: Union[str, Path],
    cache_dir: Union[str, Path],
) -> None:
    wallpaper_dir = Path(wallpaper_dir).expanduser()
    cache_dir = Path(cache_dir).expanduser()
    try:
        process_all(wallpaper_dir, cache_dir)
    except OSError as exc:
        raise OSError(
            f"Cannot process wallpaper directory {wallpaper_dir}: {exc}"
        ) from exc


def main():
    if len(sys.argv) != 3:
        print(
            "Usage: python -m cache.thumbnails /path/to/wallpapers /path/to/cache",
            file=sys.stderr,
        )
        return 1

    try:
        process_directory(sys.argv[1], sys.argv[2])
    except OSError as exc:
        print(exc, file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
