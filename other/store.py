from __future__ import annotations

import html
import json
import os
import re
import urllib.parse
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from other.common import LOCAL_APP_DIR


WORKSHOP_APP_ID = "431960"
WORKSHOP_URL = "https://steamcommunity.com/workshop/browse/"
STORE_CACHE_DIR = LOCAL_APP_DIR / "search" / "wallpaper-engine-store"
USER_AGENT = "HyprQuickPaper/2.0"


@dataclass(frozen=True)
class WorkshopResult:
    wallpaper_id: str
    title: str
    thumbnail_url: str
    workshop_url: str
    thumbnail: Path


def _download_preview(url: str, wallpaper_id: str) -> Path:
    STORE_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    destination = STORE_CACHE_DIR / f"{wallpaper_id}.jpg"
    if destination.is_file():
        return destination

    request = urllib.request.Request(
        url,
        headers={"User-Agent": USER_AGENT},
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        data = response.read()
    if not data:
        raise RuntimeError("Steam devolvió una vista previa vacía.")
    destination.write_bytes(data)
    return destination


def search_wallpaper_engine_store(
    query: str,
    limit: int = 24,
) -> list[WorkshopResult]:
    normalized = " ".join(query.strip().split())
    if not normalized:
        return []

    parameters = urllib.parse.urlencode(
        {
            "appid": WORKSHOP_APP_ID,
            "searchtext": normalized,
            "browsesort": "textsearch",
            "section": "readytouseitems",
            "actualsort": "textsearch",
            "p": 1,
            "numperpage": max(1, min(limit, 30)),
        },
    )
    request = urllib.request.Request(
        f"{WORKSHOP_URL}?{parameters}",
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html",
        },
    )

    with urllib.request.urlopen(request, timeout=30) as response:
        page = response.read().decode("utf-8", "replace")

    seen: set[str] = set()
    cards: list[WorkshopResult] = []

    id_pattern = re.compile(
        r'sharedfiles/filedetails/\?id=(\d+)',
        re.IGNORECASE,
    )
    for id_match in id_pattern.finditer(page):
        wallpaper_id = id_match.group(1)
        if wallpaper_id in seen:
            continue
        seen.add(wallpaper_id)

        block_start = max(0, id_match.start() - 4000)
        block_end = min(len(page), id_match.start() + 4000)
        block = page[block_start:block_end]

        title = ""
        title_pattern = re.compile(
            rf'<a[^>]+href="[^"]*sharedfiles/filedetails/\?id={re.escape(wallpaper_id)}[^"]*"[^>]*>(.*?)</a>',
            re.IGNORECASE | re.DOTALL,
        )
        for title_match in title_pattern.finditer(block):
            visible_title = re.sub(
                r"<[^>]+>",
                " ",
                title_match.group(1),
            )
            visible_title = html.unescape(
                re.sub(r"\s+", " ", visible_title)
            ).strip()
            if visible_title:
                title = visible_title
                break

        if not title:
            title_match = re.search(
                r'<img[^>]+alt="([^"]*)"[^>]*>',
                block,
                re.IGNORECASE,
            )
            if title_match:
                title = html.unescape(title_match.group(1)).strip()
        if not title:
            title = f"Wallpaper Engine {wallpaper_id}"

        thumbnail_url = ""
        position = id_match.start() - block_start
        image_matches = list(
            re.finditer(
                r'<img[^>]+src="([^"]+)"[^>]*>',
                block,
                re.IGNORECASE,
            )
        )
        image_match = next(
            (
                match
                for match in image_matches
                if match.start() >= position
            ),
            image_matches[0] if image_matches else None,
        )
        if image_match is not None:
            thumbnail_url = html.unescape(image_match.group(1))
        if not thumbnail_url:
            continue
        workshop_url = (
            f"https://steamcommunity.com/sharedfiles/filedetails/?id={wallpaper_id}"
        )
        cards.append(
            WorkshopResult(
                wallpaper_id=wallpaper_id,
                title=title,
                thumbnail_url=thumbnail_url,
                workshop_url=workshop_url,
                thumbnail=STORE_CACHE_DIR / f"{wallpaper_id}.jpg",
            )
        )
        if len(cards) >= limit:
            break

    def cache_preview(result: WorkshopResult) -> WorkshopResult | None:
        try:
            thumbnail = _download_preview(
                result.thumbnail_url,
                result.wallpaper_id,
            )
        except (OSError, RuntimeError, urllib.error.URLError):
            return None
        return WorkshopResult(
            wallpaper_id=result.wallpaper_id,
            title=result.title,
            thumbnail_url=result.thumbnail_url,
            workshop_url=result.workshop_url,
            thumbnail=thumbnail,
        )

    with ThreadPoolExecutor(max_workers=8, thread_name_prefix="hqp-workshop") as pool:
        cards = [
            result
            for result in pool.map(cache_preview, cards)
            if result is not None
        ]

    if cards:
        return cards

    fallback_ids = re.findall(
        r'sharedfiles/filedetails/\?id=(\d+)',
        page,
        re.IGNORECASE,
    )
    for wallpaper_id in dict.fromkeys(fallback_ids):
        cards.append(
            WorkshopResult(
                wallpaper_id=wallpaper_id,
                title=f"Wallpaper Engine {wallpaper_id}",
                thumbnail_url="",
                workshop_url=(
                    f"https://steamcommunity.com/sharedfiles/filedetails/?id={wallpaper_id}"
                ),
                thumbnail=STORE_CACHE_DIR / f"{wallpaper_id}.jpg",
            )
        )
        if len(cards) >= limit:
            break
    return cards


def open_in_store(result: WorkshopResult) -> None:
    uri = f"steam://openurl/{result.workshop_url}"
    os.startfile(uri)


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        description="Busca fondos en la tienda de Wallpaper Engine.",
    )
    parser.add_argument("query")
    parser.add_argument("--limit", type=int, default=24)
    arguments = parser.parse_args(argv)
    results = search_wallpaper_engine_store(
        arguments.query,
        limit=arguments.limit,
    )
    print(
        json.dumps(
            [
                {
                    "wallpaper_id": result.wallpaper_id,
                    "title": result.title,
                    "workshop_url": result.workshop_url,
                    "thumbnail": str(result.thumbnail),
                }
                for result in results
            ],
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
