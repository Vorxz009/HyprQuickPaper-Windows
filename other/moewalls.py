from __future__ import annotations

import html
import re
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from other.common import LOCAL_APP_DIR


SITE_URL = "https://moewalls.com"
SITE_HOST = "moewalls.com"
DOWNLOAD_HOST = "go.moewalls.com"
USER_AGENT = "HyprQuickPaper/2.0"
CACHE_DIR = LOCAL_APP_DIR / "search" / "moewalls"
MAX_PAGE_BYTES = 12 * 1024 * 1024
MAX_PREVIEW_BYTES = 32 * 1024 * 1024
MAX_WALLPAPER_BYTES = 1024 * 1024 * 1024
DOWNLOAD_TOKEN_PATTERN = re.compile(r"^[A-Za-z0-9_./+=-]{16,256}$")


@dataclass(frozen=True)
class MoewallsResult:
    wallpaper_id: str
    title: str
    page_url: str
    thumbnail_url: str
    thumbnail: Path


def _hostname(url: str) -> str:
    hostname = urlparse(url).hostname
    return hostname.casefold() if isinstance(hostname, str) else ""


def _request_bytes(
    url: str,
    *,
    referer: str | None = None,
    limit: int = MAX_PAGE_BYTES,
) -> tuple[bytes, str]:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    }
    if referer is not None:
        headers["Referer"] = referer
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=30) as response:
        final_url = response.geturl()
        final_host = _hostname(final_url)
        if final_host not in (SITE_HOST, DOWNLOAD_HOST):
            raise RuntimeError("Moewalls redirigió a un host no permitido.")
        data = response.read(limit + 1)
    if len(data) > limit:
        raise RuntimeError("La respuesta de Moewalls supera el límite permitido.")
    return data, final_url


def _attribute(tag: str, name: str) -> str:
    match = re.search(
        rf'\b{re.escape(name)}\s*=\s*(["\'])(.*?)\1',
        tag,
        re.IGNORECASE | re.DOTALL,
    )
    return html.unescape(match.group(2)).strip() if match else ""


def _preview_url(card: str) -> str:
    image_match = re.search(r"<img\b[^>]*>", card, re.IGNORECASE | re.DOTALL)
    if image_match is None:
        return ""
    image_tag = image_match.group(0)
    srcset = _attribute(image_tag, "srcset")
    variants = re.findall(
        r"([^\s,]+)\s+(\d+)w",
        srcset,
        re.IGNORECASE,
    )
    if variants:
        suitable = [
            (int(width), url)
            for url, width in variants
            if int(width) <= 900
        ]
        if suitable:
            return max(suitable, key=lambda variant: variant[0])[1]
    return _attribute(image_tag, "src")


def _download_preview(url: str, wallpaper_id: str) -> Path:
    if _hostname(url) != SITE_HOST:
        raise RuntimeError("Moewalls devolvió un host de miniatura no permitido.")

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    destination = CACHE_DIR / f"{wallpaper_id}-preview.jpg"
    if destination.is_file() and destination.stat().st_size:
        return destination

    data, _ = _request_bytes(
        url,
        referer=f"{SITE_URL}/",
        limit=MAX_PREVIEW_BYTES,
    )
    if not data:
        raise RuntimeError("Moewalls devolvió una miniatura vacía.")
    temporary = destination.with_suffix(".jpg.part")
    temporary.write_bytes(data)
    temporary.replace(destination)
    return destination


def search_moewalls(
    query: str,
    limit: int = 24,
) -> list[MoewallsResult]:
    normalized = " ".join(query.split())
    if not normalized:
        return []

    url = f"{SITE_URL}/?{urllib.parse.urlencode({'s': normalized})}"
    page_bytes, final_url = _request_bytes(url)
    page = page_bytes.decode("utf-8", "replace")
    article_pattern = re.compile(
        r"<article\b([^>]*)>(.*?)</article>",
        re.IGNORECASE | re.DOTALL,
    )
    card_link_pattern = re.compile(
        r"<a\b(?=[^>]*\bclass=[\"'][^\"']*\bg1-frame\b)[^>]*>",
        re.IGNORECASE | re.DOTALL,
    )

    pending: list[MoewallsResult] = []
    seen: set[str] = set()
    for article_match in article_pattern.finditer(page):
        article_tag, card = article_match.groups()
        post_id_match = re.search(r"\bpost-(\d+)\b", article_tag)
        link_match = card_link_pattern.search(card)
        if post_id_match is None or link_match is None:
            continue

        wallpaper_id = post_id_match.group(1)
        if wallpaper_id in seen:
            continue
        seen.add(wallpaper_id)

        link_tag = link_match.group(0)
        page_url = urllib.parse.urljoin(
            final_url,
            _attribute(link_tag, "href"),
        )
        if _hostname(page_url) != SITE_HOST:
            continue

        thumbnail_url = urllib.parse.urljoin(
            final_url,
            _preview_url(card),
        )
        if _hostname(thumbnail_url) != SITE_HOST:
            continue

        title = _attribute(link_tag, "title")
        if not title:
            title_match = re.search(
                r"<h[1-6]\b[^>]*>(.*?)</h[1-6]>",
                card,
                re.IGNORECASE | re.DOTALL,
            )
            title = (
                html.unescape(re.sub(r"<[^>]+>", "", title_match.group(1))).strip()
                if title_match
                else wallpaper_id
            )
        title = re.sub(r"\s+Live Wallpaper$", "", title, flags=re.IGNORECASE)

        pending.append(
            MoewallsResult(
                wallpaper_id=wallpaper_id,
                title=title,
                page_url=page_url,
                thumbnail_url=thumbnail_url,
                thumbnail=CACHE_DIR / f"{wallpaper_id}-preview.jpg",
            )
        )
        if len(pending) >= max(1, min(limit, 30)):
            break

    def cache_preview(result: MoewallsResult) -> MoewallsResult | None:
        try:
            preview = _download_preview(
                result.thumbnail_url,
                result.wallpaper_id,
            )
        except (OSError, RuntimeError, urllib.error.URLError):
            return None
        return MoewallsResult(
            wallpaper_id=result.wallpaper_id,
            title=result.title,
            page_url=result.page_url,
            thumbnail_url=result.thumbnail_url,
            thumbnail=preview,
        )

    with ThreadPoolExecutor(
        max_workers=8,
        thread_name_prefix="hqp-moewalls",
    ) as pool:
        return [
            result
            for result in pool.map(cache_preview, pending)
            if result is not None
        ]


def download_moewalls_wallpaper(result: MoewallsResult) -> Path:
    if not re.fullmatch(r"\d+", result.wallpaper_id):
        raise ValueError("El identificador de Moewalls no es válido.")
    if _hostname(result.page_url) != SITE_HOST:
        raise ValueError("La página de Moewalls no es válida.")

    detail_bytes, detail_url = _request_bytes(result.page_url)
    detail = detail_bytes.decode("utf-8", "replace")
    button_match = re.search(
        r"<a\b(?=[^>]*\bid=[\"']moe-download[\"'])[^>]*>",
        detail,
        re.IGNORECASE | re.DOTALL,
    )
    token = (
        urllib.parse.unquote(_attribute(button_match.group(0), "data-url"))
        if button_match
        else ""
    )
    if not DOWNLOAD_TOKEN_PATTERN.fullmatch(token):
        raise RuntimeError("Moewalls no proporcionó un enlace de descarga válido.")

    download_url = (
        f"https://{DOWNLOAD_HOST}/download.php?"
        f"{urllib.parse.urlencode({'video': token})}"
    )
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    destination = CACHE_DIR / f"{result.wallpaper_id}.mp4"
    if destination.is_file() and destination.stat().st_size:
        return destination

    temporary = destination.with_suffix(".mp4.part")
    request = urllib.request.Request(
        download_url,
        headers={
            "User-Agent": USER_AGENT,
            "Referer": detail_url,
            "Accept": "application/octet-stream,video/*,*/*;q=0.8",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            if _hostname(response.geturl()) != DOWNLOAD_HOST:
                raise RuntimeError(
                    "Moewalls redirigió la descarga a un host no permitido."
                )
            content_length = response.headers.get("Content-Length")
            if content_length and int(content_length) > MAX_WALLPAPER_BYTES:
                raise RuntimeError("El wallpaper supera el límite de 1 GB.")

            total = 0
            header = bytearray()
            with temporary.open("wb") as file:
                while chunk := response.read(1024 * 1024):
                    total += len(chunk)
                    if total > MAX_WALLPAPER_BYTES:
                        raise RuntimeError("El wallpaper supera el límite de 1 GB.")
                    if len(header) < 16:
                        header.extend(chunk[: 16 - len(header)])
                    file.write(chunk)

        if b"ftyp" not in header:
            raise RuntimeError("Moewalls no devolvió un archivo MP4 válido.")
        temporary.replace(destination)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise

    return destination
