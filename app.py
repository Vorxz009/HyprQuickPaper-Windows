#!/usr/bin/env python3
"""HyprQuickPaper for Windows.

A native Windows port of https://github.com/hugo-sants/hyprquickpaper-gnome

Uses Python's standard library, Pillow and NumPy (no GTK, bash, jq or ImageMagick).
Wallpapers are applied through the Win32 API and global hotkeys are detected
with low-level Windows keyboard hooks.

Usage:
    pythonw app.py            open the picker
    pythonw app.py --daemon   run the global-hotkey background service
"""

from __future__ import annotations

import ctypes
import hashlib
import http.server
import json
import math
import queue
import re
import shutil
import sys
import threading
import traceback
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING, Any, Callable, Protocol, cast

import tkinter as tk

from other.common import (
    COLOR_ORDER,
    COLOR_VALUES,
    CACHE_DIR,
    CONFIG_FILE,
    LOG_FILE,
    load_config,
    load_metadata,
    list_wallpapers,
    log as _log,
    save_config,
    thumbnail_path,
)

log: Callable[[str], None] = cast(Callable[[str], None], _log)
from other.engine import (
    WallpaperItem,
    find_wallpaper_engine,
    list_wallpaper_engine_items,
)
from ui.search import NativeSearchBar

if TYPE_CHECKING:
    from PIL import Image, ImageOps, ImageTk
    from PIL.Image import Image as PILImage
else:
    try:
        from PIL import Image, ImageOps, ImageTk
    except ImportError:  # pragma: no cover - handled with a Windows message box
        Image = None
        ImageOps = None
        ImageTk = None


class _RemoteSearchResult(Protocol):
    wallpaper_id: str
    title: str
    width: int
    height: int
    target: Path
    thumbnail: Path | None


def _matches_wallpaper_name(query: str, title: str) -> bool:  # pyright: ignore[reportUnusedFunction]
    query_words = re.findall(r"\w+", query.casefold())
    title_words = re.findall(r"\w+", title.casefold())
    return bool(query_words) and all(
        any(word in title_word for title_word in title_words)
        for word in query_words
    )


def _search_with_planner(
    query: str,
    provider: str,
) -> tuple[str, list[_RemoteSearchResult]]:
    if provider == "codex":
        from other.codex import codex

        module = codex
        planner_error = codex.PlannerError
        login_command = "codex login"
        label = "Codex"
        executable: str | None = codex.find_executable()
    elif provider == "claude":
        from other.claude import claude

        module = claude
        planner_error = claude.PlannerError
        login_command = "claude auth login"
        label = "Claude"
        executable = shutil.which("claude")
    else:
        raise RuntimeError(f"Asistente de búsqueda no válido: {provider}.")

    if executable is None:
        other_provider = "Claude" if provider == "codex" else "Codex"
        raise RuntimeError(
            f"{label} CLI no está disponible en el PATH. "
            f"Verifica la instalación o selecciona {other_provider} en "
            "Ajustes > General > Wallpaper search."
        )

    try:
        authenticated = module.is_authenticated(executable)
    except Exception as exc:
        if not isinstance(exc, planner_error):
            raise
        log(f"Could not verify planner '{provider}' authentication: {exc}")
        raise RuntimeError(
            f"No se pudo verificar la sesión de {label}: {exc}"
        ) from exc

    if not authenticated:
        raise RuntimeError(
            f"{label} no tiene una sesión iniciada. "
            f"Ejecuta `{login_command}` en una terminal."
        )

    try:
        _, results = module.search_wallpapers(
            query,
            provider=provider,
            page=1,
            limit=24,
        )
    except Exception as exc:
        if not isinstance(exc, planner_error):
            raise
        log(f"Selected planner '{provider}' failed: {exc}")
        raise RuntimeError(
            f"No se pudo completar la búsqueda con {label}: {exc}"
        ) from exc
    return provider, cast(list[_RemoteSearchResult], results)


FONT = "Segoe UI"
FONT_ICON = "Segoe UI Symbol"

TRANSPARENT = "#010203"

bar_bg = "#293640"
bar_bg_hover = "#3E505D"
ICON_COLOR = "#E6E6E6"
ICON_COLOR_ACTIVE = "#FFFFFF"

panel_bg = "#202A33"
panel_row_bg = "#293640"
TEXT = "#EDF2F5"
SUBTEXT = "#AAB7C0"
border = "#4B5D69"
surface_edge = "#637985"
surface_highlight = "#91A7B4"

button_bg = "#34434E"
button_active_bg = "#465A66"

FILTER_HEIGHT = 64
FILTER_GAP = 32
BAR_HEIGHT = 48
SEARCH_BAR_HEIGHT = 64
SEARCH_BAR_RADIUS = 19
SEARCH_BUTTON_SIZE = 36
BAR_TOP = 16
BAR_ITEM = 32
BAR_GAP = 12
BAR_PADDING = 8

BASE_CACHE_LIMIT = 32

KEY_RGB = tuple(int(TRANSPARENT[i : i + 2], 16) for i in (1, 3, 5))


def _set_window_attribute(
    window: tk.Misc,
    option: str,
    value: str | float,
) -> None:
    window.tk.call("wm", "attributes", str(window), option, value)


def _lift_window(window: tk.Misc) -> None:
    window.tk.call("raise", str(window))


def _create_canvas_image(
    canvas: tk.Canvas,
    x: float,
    y: float,
    image: ImageTk.PhotoImage,
    anchor: str = "center",
    tags: str | None = None,
) -> int:
    options: tuple[object, ...] = (
        "-image",
        str(image),
        "-anchor",
        anchor,
    )
    if tags is not None:
        options += ("-tags", tags)
    return int(canvas.tk.call(str(canvas), "create", "image", x, y, *options))


def _canvas_yview(
    canvas: tk.Canvas,
    *args: str | int,
) -> tuple[float, float] | None:
    if args:
        canvas.tk.call(str(canvas), "yview", *args)
        return None
    result: tuple[float, float] = canvas.tk.call(str(canvas), "yview")
    return result


def _flatten_on_key(image: PILImage) -> PILImage:
    """Composite an RGBA image over the chroma-key colour.

    Tk composites RGBA photos against black, which would leave big black
    blocks around the sheared tiles.  Flattening against the exact
    transparentcolour value makes those areas transparent again.
    """
    background = Image.new("RGB", image.size, KEY_RGB)

    if image.mode == "RGBA":
        background.paste(image, mask=image.getchannel("A"))
    else:
        background.paste(image.convert("RGB"))

    return background


def _render_tile_image(
    image: PILImage,
    width: float,
    height: float,
    shear: float,
) -> PILImage:
    """Render a wallpaper to the card bounds and clip its slanted edges."""
    from PIL import ImageDraw

    target_w = max(1, int(round(width)))
    target_h = max(1, int(round(height)))
    shear_offset = max(0.0, float(shear)) * target_h
    output_w = max(1, int(round(target_w + shear_offset)))

    scale = max(output_w / image.width, target_h / image.height)
    new_w = max(output_w, int(math.ceil(image.width * scale)))
    new_h = max(target_h, int(math.ceil(image.height * scale)))
    resized = image.resize((new_w, new_h), Image.Resampling.LANCZOS)
    crop_left = (new_w - output_w) // 2
    crop_top = (new_h - target_h) // 2
    tile = resized.crop(
        (crop_left, crop_top, crop_left + output_w, crop_top + target_h)
    ).convert("RGBA")

    antialias = 3
    mask = Image.new("L", (output_w * antialias, target_h * antialias), 0)
    draw = ImageDraw.Draw(mask)
    offset = shear_offset * antialias
    draw.polygon(
        [
            (round(offset), 0),
            (round(offset + target_w * antialias), 0),
            (target_w * antialias, target_h * antialias),
            (0, target_h * antialias),
        ],
        fill=255,
    )
    tile.putalpha(mask.resize((output_w, target_h), Image.Resampling.LANCZOS))
    return tile


def _enable_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return
    except Exception:
        pass

    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def _report_exception(
    exc_type: type[BaseException],
    exc_value: BaseException,
    exc_traceback: TracebackType | None,
) -> None:
    text = "".join(
        traceback.format_exception(exc_type, exc_value, exc_traceback)
    )
    log(text)

    try:
        from other.win.win import message_box

        message_box(
            "HyprQuickPaper encontró un error:\n\n"
            f"{exc_value}\n\n"
            "Los detalles se guardaron en:\n"
            f"{LOG_FILE}",
            "HyprQuickPaper",
            0x00000010,
        )
    except Exception:
        pass


def _round_rect(
    canvas: tk.Canvas,
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    radius: float,
    **options: Any,
) -> int:
    radius = max(0, min(radius, (x1 - x0) / 2.0, (y1 - y0) / 2.0))
    points = [
        x0 + radius,
        y0,
        x1 - radius,
        y0,
        x1,
        y0,
        x1,
        y0 + radius,
        x1,
        y1 - radius,
        x1,
        y1,
        x1 - radius,
        y1,
        x0 + radius,
        y1,
        x0,
        y1,
        x0,
        y1 - radius,
        x0,
        y0 + radius,
        x0,
        y0,
    ]
    return canvas.create_polygon(points, smooth=True, **options)


def _parse_hex_color(color: object) -> tuple[int, int, int] | None:
    try:
        value = str(color).strip().lstrip("#")
        if len(value) == 3:
            value = "".join(character * 2 for character in value)
        if len(value) != 6:
            return None
        return (
            int(value[0:2], 16),
            int(value[2:4], 16),
            int(value[4:6], 16),
        )
    except (TypeError, ValueError):
        return None


def _mix_hex(first: str, second: str, amount: float) -> str:
    first_rgb = _parse_hex_color(first)
    second_rgb = _parse_hex_color(second)
    if first_rgb is None or second_rgb is None:
        return first
    amount = max(0.0, min(1.0, float(amount)))
    channels = tuple(
        round(left * (1.0 - amount) + right * amount)
        for left, right in zip(first_rgb, second_rgb)
    )
    return "#%02X%02X%02X" % channels


def _render_acrylic_surface(
    width: float,
    height: float,
    radius: float,
    base: str,
    accent: str,
) -> ImageTk.PhotoImage | None:
    """Create a softly tinted, reflective Acrylic surface for Tk canvases."""
    if Image is None or ImageTk is None:
        return None

    from PIL import ImageDraw, ImageFilter

    scale = 2
    width = max(2, int(round(width)))
    height = max(2, int(round(height)))
    scaled_width = width * scale
    scaled_height = height * scale
    base_rgb = _parse_hex_color(base) or (37, 45, 55)
    accent_rgb = _parse_hex_color(accent) or (112, 145, 176)

    surface = Image.new("RGBA", (scaled_width, scaled_height))
    draw = ImageDraw.Draw(surface)
    for y in range(scaled_height):
        progress = y / max(1, scaled_height - 1)
        sheen = 0.13 * (1.0 - progress) + 0.015
        color = tuple(
            round(channel * (1.0 - sheen) + 255 * sheen)
            for channel in base_rgb
        )
        draw.line((0, y, scaled_width, y), fill=(*color, 238))

    glow = Image.new("RGBA", (scaled_width, scaled_height), (0, 0, 0, 0))
    glow_draw = ImageDraw.Draw(glow)
    glow_draw.ellipse(
        (
            scaled_width * 0.44,
            scaled_height * 0.22,
            scaled_width * 1.12,
            scaled_height * 1.8,
        ),
        fill=(*accent_rgb, 32),
    )
    glow = glow.filter(ImageFilter.GaussianBlur(max(3, height * 0.24)))
    surface = Image.alpha_composite(surface, glow)

    reflection = Image.new("RGBA", (scaled_width, scaled_height), (0, 0, 0, 0))
    reflection_draw = ImageDraw.Draw(reflection)
    reflection_draw.ellipse(
        (
            -scaled_width * 0.14,
            -scaled_height * 1.05,
            scaled_width * 0.88,
            scaled_height * 0.48,
        ),
        fill=(255, 255, 255, 24),
    )
    reflection = reflection.filter(
        ImageFilter.GaussianBlur(max(2, height * 0.12))
    )
    surface = Image.alpha_composite(surface, reflection)

    mask = Image.new("L", (scaled_width, scaled_height), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, scaled_width - 1, scaled_height - 1),
        radius=max(1, int(radius * scale)),
        fill=255,
    )
    surface.putalpha(mask)
    surface = surface.resize((width, height), Image.Resampling.LANCZOS)
    return ImageTk.PhotoImage(_flatten_on_key(surface))


class Picker:
    def __init__(self, root: tk.Tk, focus_on_open: bool = True) -> None:
        self.root = root
        self.focus_on_open = focus_on_open
        self._desktop_layer_ready = True
        self.config = load_config()
        if self.config.get("search_provider") not in ("codex", "claude"):
            self.config["search_provider"] = "codex"
        for key in (
            "codex_search_enabled",
            "claude_search_enabled",
            "wallpaper_engine_store_enabled",
            "moewalls_search_enabled",
        ):
            if not isinstance(self.config.get(key), bool):
                self.config[key] = True

        self.wallpaper_dir = Path(self.config["wallpaper_path"]).expanduser()
        self.cache_dir = Path(self.config["cache_path"]).expanduser()

        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            self.cache_dir = CACHE_DIR
            self.config["cache_path"] = str(self.cache_dir)
            try:
                self.cache_dir.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass

        self.metadata = load_metadata(self.cache_dir)
        self._wallpaper_accent_cache: dict[str, str] = {}
        self._surface_accent: str | None = None
        self._acrylic_tint = 0xA03D3125
        self._surface_theme_job: str | None = None
        self._bar_surface_photos: list[ImageTk.PhotoImage] = []
        self._settings_surface_photo: ImageTk.PhotoImage | None = None
        self.wallpaper_engine_executable, self.steam_libraries = (
            find_wallpaper_engine()
        )
        self.wallpaper_engine_items = list_wallpaper_engine_items(
            self.wallpaper_engine_executable,
            self.steam_libraries,
        )
        self.filter_opacity = max(
            0, min(100, int(self.config.get("filter_opacity", 60)))
        )
        self.settings_opacity = max(
            0, min(100, int(self.config.get("settings_opacity", 88)))
        )
        if self.wallpaper_engine_executable:
            self.wallpaper_engine_status = (
                f"Detectado: {len(self.wallpaper_engine_items)} fondos compatibles"
            )
            from other.win.win import wallpaper_engine_is_running

            self._engine_preview_active = wallpaper_engine_is_running(
                self.wallpaper_engine_executable
            )
        else:
            self.wallpaper_engine_status = "No detectado"
            self._engine_preview_active = False

        self._preview_job: str | None = None
        self._last_preview_key: str | None = None
        self._preview_requested_key: str | None = None
        self._preview_close_key: str | None = None
        self._preview_requests: queue.Queue[WallpaperItem] = queue.Queue(maxsize=1)
        self._preview_results: queue.Queue[
            tuple[WallpaperItem, bool, str | None]
        ] = queue.Queue()
        self._preview_poll_job: str | None = None
        self.all_wallpapers: list[WallpaperItem] = []
        self.wallpapers: list[WallpaperItem] = []

        self.active_color: str | None = None
        self.active_query: str = ""

        self.search_mode = False
        self.search_entry: tk.Entry | None = None
        self.search_placeholder: tk.Label | None = None
        self._native_search_bar: NativeSearchBar | None = None
        self._native_search_active = False
        self._search_entry_window: int | None = None
        self._search_bar_hovered = False
        self._search_button_hovered = False
        self._search_bar_pressed = False
        self.search_var: tk.StringVar | None = None
        self.search_job: str | None = None
        self.remote_search_job: str | None = None
        self._search_pristine = False
        self._remote_search_token = 0
        self._remote_searching = False
        self._remote_search_query = ""
        self._remote_search_failed_query = ""
        self._remote_auth_notice_shown = False
        self._remote_wallpapers: list[WallpaperItem] = []
        self._remote_items: dict[str, tuple[str, Any]] = {}
        self._remote_downloads: dict[str, Path] = {}
        self._remote_download_pending: dict[str, int] = {}
        self._remote_download_token = 0
        self._remote_results: queue.Queue[
            tuple[str, int, str, str, Any, str | None]
        ] = queue.Queue()
        self._remote_poll_job: str | None = None

        self.settings_visible = False
        self.settings_frame: tk.Toplevel | None = None
        self._settings_pages: dict[str, tk.Frame] = {}
        self._settings_tabs: dict[str, tk.Button] = {}
        self._settings_canvas: tk.Canvas | None = None
        self._settings_inner: tk.Frame | None = None
        self._draft: dict[str, Any] = {}

        self.count_visible = max(1, int(self.config.get("number_of_pictures", 7)))
        self.panel_height = float(self.config.get("panel_height", 500))
        self.spacing = float(self.config.get("spacing", 4.0))
        self.shear_abs = abs(float(self.config.get("shear", 0.3)))
        self.horizontal_scale = float(self.config.get("horizontal_scale", 1.6))
        self.vertical_scale = float(self.config.get("vertical_scale", 1.1))
        self.horizontal_expand = self.horizontal_scale - 1.0
        self.vertical_expand = self.vertical_scale - 1.0
        self.border_color = self._safe_color(
            self.config.get("border_color", "#4B4B50"), "#4B4B50"
        )

        self.selected_index = 0
        self.visual_selection = 0.0
        self.target_selection = 0.0
        self.content_x = 0.0
        self.target_x = 0.0
        self._anim_job = None

        self.area_w = 1920
        self.area_h = 678
        self.panel_y = 0.0
        self.panel_h = 0.0
        self.tile_width = 0.0
        self.step = 0.0

        self._base_cache: dict[
            tuple[str, int, int, int],
            tuple[PILImage, ImageTk.PhotoImage],
        ] = {}
        self._base_order: list[tuple[str, int, int, int]] = []
        self._scaled_photo_cache: dict[
            tuple[str, int, int, int],
            ImageTk.PhotoImage,
        ] = {}
        self._scaled_photo_order: list[tuple[str, int, int, int]] = []
        self._drag_draw_job: str | None = None
        self._focus_restore_job: str | None = None
        self._frame_photos: list[ImageTk.PhotoImage] = []
        self._bar_hits: list[
            tuple[float, float, float, float, str, str | None]
        ] = []

        self._press_point: tuple[int, int] | None = None
        self._drag_start_x: int | None = None
        self._drag_content_x = 0.0
        self._dragging = False
        self._bar_press: tuple[str, str | None] | None = None

        self._closing = False
        self._window_icon_handles: tuple[int, int] | None = None
        self._window_icon_photo: tk.PhotoImage | None = None
        self._toggle_poll_job: str | None = None
        self._cache_token = 0
        self._cache_thread: threading.Thread | None = None
        self.filter_canvas: tk.Canvas
        self.filter_window: tk.Toplevel | None = None

        self.setup_window()
        self.root.bind("<Map>", self._on_window_map, add="+")
        self.root.after(250, self._apply_window_icon)
        from other.win.win import place_window_behind_apps

        assert self.filter_window is not None
        self._desktop_layer_ready = all(
            place_window_behind_apps(window.winfo_id())
            for window in (self.root, self.filter_window)
        )
        if not self._desktop_layer_ready and not self.focus_on_open:
            self.root.withdraw()
            self.filter_window.withdraw()

        self.root.update_idletasks()
        self.recalc_layout()

        self.refresh_wallpapers(initial=True)
        self._update_surface_theme(redraw=False)
        self.install_bindings()

        self.draw_bar()
        self.draw_tiles()

        threading.Thread(
            target=self._wallpaper_preview_worker,
            daemon=True,
        ).start()
        self._preview_poll_job = self.root.after(50, self._poll_preview_results)
        self._remote_poll_job = self.root.after(50, self._poll_remote_results)
        self.root.after(250, self.start_cache_worker)
        self._preview_job = self.root.after(
            250,
            self._apply_current_wallpaper_preview,
        )
        self.root.after(120, self._initial_focus)
        self._toggle_poll_job = self.root.after(100, self._poll_toggle_event)

    def setup_window(self) -> None:
        self.root.overrideredirect(True)
        self.root.title("HyprQuickPaper")
        icon_path = Path(__file__).resolve().parent / "assets" / "hyprquickpaper.png"
        try:
            self._window_icon_photo = tk.PhotoImage(
                master=self.root,
                file=str(icon_path),
            )
            self.root.iconphoto(True, self._window_icon_photo)
        except tk.TclError as exc:
            log(f"Could not load the application icon: {exc}")
        self.root.configure(bg=TRANSPARENT)

        self.transparent = True

        try:
            _set_window_attribute(self.root, "-transparentcolor", TRANSPARENT)
        except Exception:
            self.transparent = False
            self.root.configure(bg="#101010")

        background = TRANSPARENT if self.transparent else "#101010"

        self.canvas = tk.Canvas(
            self.root,
            bg=background,
            highlightthickness=0,
            bd=0,
            takefocus=1,
        )
        self.canvas.pack(fill="both", expand=True)

        if self.transparent:
            self._apply_acrylic(self.root)

        self.root.protocol("WM_DELETE_WINDOW", self.quit)
        self.apply_window_geometry()
        self.setup_filter_window()

    def _on_window_map(self, _event: tk.Event) -> None:
        if self._window_icon_handles is None:
            self.root.after_idle(self._apply_window_icon)

    def _apply_window_icon(self) -> None:
        if sys.platform != "win32" or self._window_icon_handles is not None:
            return

        try:
            from ui.window_icon import apply_window_icon

            self._window_icon_handles = apply_window_icon(
                self.root,
                Path(__file__).resolve().parent / "assets" / "hyprquickpaper.png",
                "HyprQuickPaper",
            )
        except Exception as exc:
            log(f"Could not apply the window icon: {exc}")

    def setup_filter_window(self) -> None:
        self.filter_window = tk.Toplevel(self.root)
        self.filter_window.overrideredirect(True)
        self.filter_window.configure(bg=TRANSPARENT)
        _set_window_attribute(
            self.filter_window,
            "-alpha",
            max(0.05, self.filter_opacity / 100.0),
        )
        try:
            _set_window_attribute(
                self.filter_window,
                "-transparentcolor",
                TRANSPARENT,
            )
        except tk.TclError:
            pass

        self.filter_canvas = tk.Canvas(
            self.filter_window,
            bg=TRANSPARENT,
            highlightthickness=0,
            bd=0,
            takefocus=0,
        )
        self.filter_canvas.pack(fill="both", expand=True)
        self.filter_canvas.bind("<ButtonPress-1>", self._on_filter_press)
        self.filter_canvas.bind("<ButtonRelease-1>", self._on_filter_release)
        self.filter_canvas.bind("<MouseWheel>", self.on_wheel)
        self.filter_canvas.bind("<Enter>", self._update_search_hover, add="+")
        self.filter_canvas.bind("<Motion>", self._update_search_hover, add="+")
        self.filter_canvas.bind(
            "<Leave>",
            lambda _event: self.root.after_idle(self._update_search_hover),
            add="+",
        )
        self._apply_acrylic(self.filter_window)

    def _apply_acrylic(self, window: tk.Tk | tk.Toplevel) -> None:
        try:
            window.update_idletasks()
            from other.win.win import set_acrylic_backdrop

            set_acrylic_backdrop(
                window.winfo_id(),
                tint=self._acrylic_tint,
            )
        except Exception as exc:
            log(f"Could not initialize Acrylic window backdrop: {exc}")

    def _selected_wallpaper_accent(self) -> str:
        if not self.wallpapers:
            return "#7897B8"

        item = self.wallpapers[self.selected_index % len(self.wallpapers)]
        cached = self._wallpaper_accent_cache.get(item.name)
        if cached:
            return cached

        accent = self.metadata.get(item.name, {}).get("dominant_color")
        if _parse_hex_color(accent) is None:
            source = item.preview
            cached_thumbnail = thumbnail_path(self.cache_dir, item.name)
            if cached_thumbnail.is_file():
                source = cached_thumbnail
            try:
                with Image.open(source) as image:
                    image = ImageOps.exif_transpose(image).convert("RGB")
                    image.thumbnail((48, 48), Image.Resampling.LANCZOS)
                    from cache.cache import dominant_rgb

                    accent = "#%02X%02X%02X" % dominant_rgb(image)
            except Exception:
                accent = "#7897B8"

        if _parse_hex_color(accent) is None:
            accent = "#7897B8"
        self._wallpaper_accent_cache[item.name] = accent
        return accent

    def _update_surface_theme(self, redraw: bool = True) -> None:
        global bar_bg, bar_bg_hover, panel_bg, panel_row_bg
        global border, surface_edge, surface_highlight, button_bg, button_active_bg

        self._surface_theme_job = None
        accent = self._selected_wallpaper_accent()
        if accent == self._surface_accent:
            return

        self._surface_accent = accent
        bar_bg = _mix_hex("#252B33", accent, 0.34)
        bar_bg_hover = _mix_hex("#303943", accent, 0.40)
        panel_bg = _mix_hex("#1D2229", accent, 0.29)
        panel_row_bg = _mix_hex("#282F37", accent, 0.33)
        border = _mix_hex("#414C57", accent, 0.32)
        surface_edge = _mix_hex("#A6B9C8", accent, 0.35)
        surface_highlight = _mix_hex("#F7FBFF", accent, 0.16)
        button_bg = _mix_hex("#323A43", accent, 0.34)
        button_active_bg = _mix_hex("#46535F", accent, 0.42)

        acrylic_rgb = _parse_hex_color(_mix_hex("#26313D", accent, 0.42))
        if acrylic_rgb is None:
            acrylic_rgb = (38, 49, 61)
        red, green, blue = acrylic_rgb
        self._acrylic_tint = (0xA0 << 24) | (blue << 16) | (green << 8) | red

        if self.search_entry is not None:
            try:
                self.search_entry.configure(bg=bar_bg)
                if self.search_placeholder is not None:
                    self.search_placeholder.configure(bg=bar_bg)
            except tk.TclError:
                pass

        for window in (self.root, self.filter_window, self.settings_frame):
            if window is not None:
                self._apply_acrylic(window)

        if redraw:
            self.draw_bar()

    def _position_filter_window(
        self,
        width: int,
        height: int = BAR_HEIGHT,
    ) -> None:
        if self.filter_window is None:
            return

        screen_x = max(0, (self.area_w - int(width)) // 2)
        screen_y = self.root.winfo_rooty() + BAR_TOP
        self.filter_window.geometry(
            f"{int(width)}x{height}+{screen_x}+{screen_y}"
        )
        self.filter_canvas.configure(width=int(width), height=height)

    def apply_window_geometry(self) -> None:
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()

        height = math.ceil(
            FILTER_HEIGHT + self.panel_height * self.vertical_scale + FILTER_GAP * 2
        )
        height = min(height, screen_h)
        y = max(0, (screen_h - height) // 2)

        self.root.geometry(f"{screen_w}x{height}+0+{y}")

    def recalc_layout(self) -> None:
        width = self.canvas.winfo_width()
        height = self.canvas.winfo_height()

        if width <= 1:
            width = self.root.winfo_screenwidth()
        if height <= 1:
            height = self.root.winfo_screenheight()

        self.area_w = width
        self.area_h = height

        available_height = height - FILTER_HEIGHT
        self.panel_h = min(self.panel_height, available_height)
        self.panel_y = (
            FILTER_HEIGHT
            + FILTER_GAP
            + (available_height - FILTER_GAP * 2 - self.panel_h) / 2.0
        )

        self.tile_width = max(1.0, width / self.count_visible - 10.0)
        self.step = self.tile_width + self.spacing

    def on_configure(self, event: tk.Event) -> None:
        if event.width == self.area_w and event.height == self.area_h:
            return

        self.recalc_layout()
        self._base_cache.clear()
        self._base_order.clear()

        if self.settings_visible:
            return

        self.ensure_visible(self.target_selection)
        self.draw_bar()
        self.draw_tiles()

    def _initial_focus(self, force: bool = False) -> None:
        if force:
            self.focus_on_open = True
        if not force and not self.focus_on_open:
            return

        if not self._can_raise_picker():
            return

        try:
            self.root.update_idletasks()
            self.draw_bar()
            _lift_window(self.root)
            if self.filter_window is not None and not self.settings_visible:
                _lift_window(self.filter_window)
            self.root.focus_force()
            self.canvas.focus_set()
        except Exception:
            pass

    def _can_raise_picker(self) -> bool:
        if self.focus_on_open:
            return True

        if not self._desktop_layer_ready:
            return False

        from other.win.win import is_desktop_foreground, is_window_foreground

        if is_desktop_foreground() or is_window_foreground(self.root.winfo_id()):
            return True

        return (
            self.filter_window is not None
            and is_window_foreground(self.filter_window.winfo_id())
        )

    def _on_window_focus(self, _event: tk.Event | None = None) -> None:
        if self._closing:
            return

        if self._focus_restore_job is not None:
            return

        try:
            self._focus_restore_job = self.root.after_idle(
                self._restore_canvas_focus
            )
        except tk.TclError:
            self._focus_restore_job = None

    def _restore_canvas_focus(self) -> None:
        self._focus_restore_job = None
        if self._closing or self.settings_visible:
            return

        if self.search_mode and self._native_search_active:
            return

        if (
            self.search_entry is not None
            and self.root.focus_get() is self.search_entry
        ):
            return

        try:
            if self.root.focus_get() is not self.canvas:
                self.canvas.focus_set()
        except tk.TclError:
            pass

    def available_colors(self) -> list[str]:
        found: set[str] = set()

        for path in self.all_wallpapers:
            if path.is_engine:
                continue
            group = self.metadata.get(path.name, {}).get("color_group")
            if group:
                found.add(group)

        return [name for name in COLOR_ORDER if name in found]

    def refresh_wallpapers(self, initial: bool = False) -> None:
        local_wallpapers = [
            WallpaperItem.local(path)
            for path in list_wallpapers(self.wallpaper_dir)
        ]
        self.all_wallpapers = (
            local_wallpapers
            + list(self.wallpaper_engine_items)
            + list(self._remote_wallpapers)
        )
        self._apply_filter(reset=not initial)

        if initial:
            if self.wallpapers:
                self.selected_index = min(
                    self.count_visible // 2,
                    len(self.wallpapers) - 1,
                )
                self.visual_selection = float(self.selected_index)
                self.target_selection = float(self.selected_index)

                if self.step > 0:
                    item_center = self.selected_index * self.step + self.tile_width / 2.0
                    self.content_x = item_center - self.area_w / 2.0
                    self.target_x = self.content_x

    def _apply_filter(self, reset: bool = True) -> None:
        if self.active_query:
            query = self.active_query.casefold().strip()
            if query == self._remote_search_query.casefold().strip():
                self.wallpapers = list(self._remote_wallpapers)
            else:
                self.wallpapers = []
        elif self.active_color is not None:
            self.wallpapers = [
                path
                for path in self.all_wallpapers
                if path.name not in self._remote_items
                if not path.is_engine
                if self.metadata.get(path.name, {}).get("color_group")
                == self.active_color
            ]
        else:
            self.wallpapers = [
                path
                for path in self.all_wallpapers
                if path.name not in self._remote_items
            ]

        if reset:
            self._reset_selection()

    def _selection_changed(self) -> None:
        self._preview_close_key = None
        if self._surface_theme_job is not None:
            try:
                self.root.after_cancel(self._surface_theme_job)
            except Exception:
                pass
        self._surface_theme_job = self.root.after(45, self._update_surface_theme)

        if self._preview_job is not None:
            try:
                self.root.after_cancel(self._preview_job)
            except Exception:
                pass
            self._preview_job = None
        if self.wallpapers:
            selected = self.wallpapers[self.selected_index % len(self.wallpapers)]
            if selected.name in self._remote_items:
                return
        self._preview_job = self.root.after(140, self._apply_current_wallpaper_preview)

    def _apply_wallpaper_item(self, item: WallpaperItem) -> bool:
        from other.win.win import (
            close_wallpaper_engine_wallpapers,
            set_wallpaper,
            set_wallpaper_engine,
        )

        if item.is_engine:
            if item.engine_exe is None:
                return False
            applied = set_wallpaper_engine(item.engine_exe, item.source)
            if applied:
                self._engine_preview_active = True
            return applied

        if self._engine_preview_active and self.wallpaper_engine_executable:
            if not close_wallpaper_engine_wallpapers(
                self.wallpaper_engine_executable
            ):
                log(
                    "Wallpaper Engine did not confirm closeWallpaper; "
                    "continuing with the static wallpaper apply."
                )
            self._engine_preview_active = False

        style = self.config.get("wallpaper_style", "fill")
        try:
            return set_wallpaper(item.preview, style)
        except OSError as original_error:
            if item.preview.suffix.casefold() == ".bmp":
                raise

            try:
                from cache.cache import flatten_image

                cache_key = hashlib.sha1(
                    str(item.preview.resolve()).casefold().encode("utf-8")
                ).hexdigest()
                target = self.cache_dir / f"{cache_key}.wallpaper.bmp"
                target.parent.mkdir(parents=True, exist_ok=True)
                source_mtime = item.preview.stat().st_mtime_ns
                needs_conversion = (
                    not target.is_file()
                    or target.stat().st_mtime_ns < source_mtime
                )
                if needs_conversion:
                    with Image.open(item.preview) as image:
                        image = ImageOps.exif_transpose(image)
                        image = flatten_image(image).convert("RGB")
                        image.save(target, "BMP")
                return set_wallpaper(target, style)
            except Exception as bmp_error:
                raise RuntimeError(
                    f"Windows rechazó el archivo original ({original_error}) "
                    f"y también el BMP convertido ({bmp_error})"
                ) from bmp_error

    def _apply_current_wallpaper_preview(self) -> None:
        self._preview_job = None
        if self._closing or not self.wallpapers:
            return

        item = self.wallpapers[self.selected_index % len(self.wallpapers)]
        if item.name in self._remote_items:
            return
        self._queue_wallpaper_preview(item)

    def _queue_wallpaper_preview(self, item: WallpaperItem) -> None:
        if (
            self._closing
            or item.name == self._last_preview_key
            or item.name == self._preview_requested_key
        ):
            return

        try:
            self._preview_requests.put_nowait(item)
        except queue.Full:
            try:
                self._preview_requests.get_nowait()
            except queue.Empty:
                pass
            self._preview_requests.put_nowait(item)

        self._preview_requested_key = item.name

    def _wallpaper_preview_worker(self) -> None:
        while True:
            item = self._preview_requests.get()
            if self._closing:
                continue

            try:
                applied = self._apply_wallpaper_item(item)
                error = None
            except Exception as exc:
                applied = False
                log(traceback.format_exc())
                error = f"{type(exc).__name__}: {exc}"

            if not applied and error is None:
                error = (
                    "Windows o Wallpaper Engine rechazó el archivo. "
                    f"Consulta el registro: {LOG_FILE}"
                )

            self._preview_results.put((item, applied, error))

    def _poll_preview_results(self) -> None:
        self._preview_poll_job = None
        if self._closing:
            return

        while True:
            try:
                item, applied, error = self._preview_results.get_nowait()
            except queue.Empty:
                break

            if error is not None:
                log(error)

            if self._preview_requested_key == item.name:
                self._preview_requested_key = None

            if applied:
                self._last_preview_key = item.name
            else:
                log(f"Could not preview wallpaper: {item.title}")

            if self._preview_close_key == item.name:
                self._preview_close_key = None
                if applied:
                    self.quit()
                    return

                from other.win.win import message_box

                detail = f"\n\nDetalle: {error}" if error else ""
                message_box(
                    "No se pudo aplicar el fondo de pantalla:\n"
                    f"{item.title}{detail}",
                    "HyprQuickPaper",
                )

        self._preview_poll_job = self.root.after(
            50,
            self._poll_preview_results,
        )

    def _reset_selection(self) -> None:
        self.selected_index = 0
        self.visual_selection = 0.0
        self.target_selection = 0.0
        self.content_x = 0.0
        self.target_x = 0.0

        if self.wallpapers:
            self.ensure_visible(0)

    def apply_color_filter(self, color_group: str | None) -> None:
        self.active_color = color_group
        self.active_query = ""
        self._apply_filter(reset=True)
        self._selection_changed()
        self.draw_bar()
        self.draw_tiles()

    def apply_search_filter(self, query: str) -> None:
        self.active_query = query
        self._apply_filter(reset=True)
        self._selection_changed()
        self.draw_bar()
        self.draw_tiles()

    def start_cache_worker(self) -> None:
        from cache.cache import process_all

        self._cache_token += 1
        token = self._cache_token

        def worker() -> None:
            try:
                process_all(
                    self.wallpaper_dir,
                    self.cache_dir,
                    should_stop=lambda: self._cache_token != token
                    or self._closing,
                )
            except Exception:
                log(traceback.format_exc())

        self._cache_thread = threading.Thread(target=worker, daemon=True)
        self._cache_thread.start()

        self.root.after(400, lambda: self._poll_cache(token))

    def _poll_cache(self, token: int) -> None:
        if self._closing or token != self._cache_token:
            return

        if self._cache_thread is not None and self._cache_thread.is_alive():
            self.root.after(400, lambda: self._poll_cache(token))
            return

        self.metadata = load_metadata(self.cache_dir)

        self._update_surface_theme(redraw=False)

        if self.active_color is not None:
            self._apply_filter(reset=True)

        self.draw_bar()
        self.draw_tiles()

    def draw_bar(self) -> None:
        canvas = self.filter_canvas
        filter_window = self.filter_window
        assert filter_window is not None
        if self.search_mode and self._native_search_active:
            canvas.delete("all")
        else:
            canvas.delete("bar")
        self._bar_surface_photos = []
        self._bar_hits = []

        if self.settings_visible:
            filter_window.withdraw()
            return

        if not self._desktop_layer_ready and not self.focus_on_open:
            filter_window.withdraw()
            return

        should_raise = self._can_raise_picker()
        filter_window.deiconify()
        if should_raise:
            _lift_window(filter_window)
        else:
            from other.win.win import place_window_behind_apps

            if not place_window_behind_apps(filter_window.winfo_id()):
                filter_window.withdraw()

        if self.search_mode and self._native_search_active:
            total_width = min(580, max(1, round(self.area_w * 0.9)))
            self._position_filter_window(total_width, SEARCH_BAR_HEIGHT)
            if self._native_search_bar is not None:
                self._native_search_bar.resize(total_width, SEARCH_BAR_HEIGHT)
        elif self.search_mode:
            self._draw_search_bar()
        else:
            self._draw_filter_bar()

    def _draw_filter_bar(self) -> None:
        canvas = self.filter_canvas

        items: list[tuple[str, str | None]] = [("settings", None), ("all", None)]
        for color in self.available_colors():
            items.append(("color", color))
        items.append(("search", None))

        count = len(items)
        total_width = (
            BAR_PADDING * 2
            + count * BAR_ITEM
            + (count - 1) * BAR_GAP
        )
        self._position_filter_window(total_width)
        x0 = 0
        y0 = 0

        surface_photo = _render_acrylic_surface(
            total_width,
            BAR_HEIGHT,
            BAR_HEIGHT / 2.0,
            bar_bg,
            self._surface_accent or "#7897B8",
        )
        if surface_photo is not None:
            self._bar_surface_photos.append(surface_photo)
            _create_canvas_image(
                canvas,
                x0,
                y0,
                image=surface_photo,
                anchor="nw",
                tags="bar",
            )

        _round_rect(
            canvas,
            x0,
            y0,
            x0 + total_width,
            y0 + BAR_HEIGHT,
            BAR_HEIGHT / 2.0,
            fill="" if surface_photo is not None else bar_bg,
            outline=surface_edge,
            width=1,
            tags="bar",
        )
        canvas.create_line(
            20,
            2,
            total_width - 20,
            2,
            fill=surface_highlight,
            width=1,
            tags="bar",
        )
        canvas.create_line(
            max(36, total_width * 0.32),
            BAR_HEIGHT - 3,
            min(total_width - 24, total_width * 0.68),
            BAR_HEIGHT - 3,
            fill=surface_edge,
            width=1,
            tags="bar",
        )

        for position, (kind, value) in enumerate(items):
            bx = x0 + BAR_PADDING + position * (BAR_ITEM + BAR_GAP)
            by = y0 + (BAR_HEIGHT - BAR_ITEM) / 2.0
            self._bar_hits.append(
                (bx, by, bx + BAR_ITEM, by + BAR_ITEM, kind, value)
            )
            self._draw_bar_item(kind, value, bx, by)

    def _draw_bar_item(
        self,
        kind: str,
        value: Any,
        bx: float,
        by: float,
    ) -> None:
        canvas = self.filter_canvas
        size = BAR_ITEM
        cx = bx + size / 2.0
        cy = by + size / 2.0

        if kind == "color":
            active = self.active_color == value
            fill = COLOR_VALUES.get(value, "#9E9E9E")
            inset = 2
            _round_rect(
                canvas,
                bx + inset,
                by + inset,
                bx + size - inset,
                by + size - inset,
                8,
                fill=fill,
                outline="#FFFFFF" if active else "",
                width=2 if active else 0,
                tags="bar",
            )
            return

        if kind == "settings":
            _round_rect(
                canvas,
                bx + 2,
                by + 2,
                bx + size - 2,
                by + size - 2,
                7,
                fill=bar_bg_hover,
                outline=surface_edge,
                width=1,
                tags="bar",
            )
            canvas.create_text(
                cx,
                cy,
                text="\u2699",
                fill=ICON_COLOR,
                font=(FONT_ICON, 16),
                tags="bar",
            )
            return

        if kind == "all":
            if self.active_color is None:
                _round_rect(
                    canvas,
                    bx + 1,
                    by + 1,
                    bx + size - 1,
                    by + size - 1,
                    7,
                    fill="",
                    outline=ICON_COLOR,
                    width=1,
                    tags="bar",
                )
            gap = 2
            block = 6
            offset_x = cx - block - gap / 2.0
            offset_y = cy - block - gap / 2.0

            for row in range(2):
                for column in range(2):
                    left = offset_x + column * (block + gap)
                    top = offset_y + row * (block + gap)
                    canvas.create_rectangle(
                        left,
                        top,
                        left + block,
                        top + block,
                        fill="",
                        outline=ICON_COLOR,
                        width=1,
                        tags="bar",
                    )
            return

        if kind == "search":
            _round_rect(
                canvas,
                bx + 2,
                by + 2,
                bx + size - 2,
                by + size - 2,
                7,
                fill=bar_bg_hover,
                outline=surface_edge,
                width=1,
                tags="bar",
            )
            radius = 6
            canvas.create_oval(
                cx - radius,
                cy - radius,
                cx + radius - 1,
                cy + radius - 1,
                outline=ICON_COLOR,
                width=2,
                tags="bar",
            )
            canvas.create_line(
                cx + radius - 1,
                cy + radius - 1,
                cx + radius + 4,
                cy + radius + 4,
                fill=ICON_COLOR,
                width=2,
                capstyle="round",
                tags="bar",
            )
            return

        if kind == "back":
            _round_rect(
                canvas,
                bx + 2,
                by + 2,
                bx + size - 2,
                by + size - 2,
                7,
                fill=bar_bg_hover,
                outline=surface_edge,
                width=1,
                tags="bar",
            )
            canvas.create_line(
                [
                    cx + 3,
                    cy - 7,
                    cx - 4,
                    cy,
                    cx + 3,
                    cy + 7,
                ],
                fill=ICON_COLOR,
                width=2,
                capstyle="round",
                joinstyle="round",
                tags="bar",
            )
            return

        if kind == "close":
            canvas.create_line(
                cx - 6,
                cy - 6,
                cx + 6,
                cy + 6,
                fill=ICON_COLOR,
                width=2,
                capstyle="round",
                tags="bar",
            )
            canvas.create_line(
                cx + 6,
                cy - 6,
                cx - 6,
                cy + 6,
                fill=ICON_COLOR,
                width=2,
                capstyle="round",
                tags="bar",
            )

    def _draw_search_bar(self) -> None:
        canvas = self.filter_canvas
        total_width = min(580, max(1, round(self.area_w * 0.9)))
        search_height = SEARCH_BAR_HEIGHT
        self._position_filter_window(total_width, search_height)

        accent = self._surface_accent or "#7897B8"
        search_focused = self.root.focus_get() is self.search_entry
        highlighted = self._search_bar_hovered or search_focused
        radius = (
            25
            if self._search_bar_pressed
            else 22
            if highlighted
            else SEARCH_BAR_RADIUS
        )
        search_edge = _mix_hex(
            "#E8F0F5" if highlighted else "#8997A1",
            accent,
            0.12,
        )
        search_shine = _mix_hex(
            "#FFFFFF" if highlighted else "#B8C2CA",
            accent,
            0.08,
        )
        x0 = 0
        y0 = 0

        surface_photo = _render_acrylic_surface(
            total_width,
            search_height,
            radius,
            bar_bg,
            accent,
        )
        if surface_photo is not None:
            self._bar_surface_photos.append(surface_photo)
            _create_canvas_image(
                canvas,
                x0,
                y0,
                image=surface_photo,
                anchor="nw",
                tags="bar",
            )

        _round_rect(
            canvas,
            x0 + 2,
            y0 + 2,
            x0 + total_width - 2,
            y0 + search_height - 1,
            radius - 1,
            fill=TRANSPARENT,
            outline=_mix_hex("#111820", accent, 0.08),
            width=2,
            tags="bar",
        )
        _round_rect(
            canvas,
            x0 + 1,
            y0 + 1,
            x0 + total_width - 1,
            y0 + search_height - 2,
            radius,
            fill=TRANSPARENT,
            outline=search_edge,
            width=2 if highlighted else 1,
            tags="bar",
        )
        canvas.create_line(
            19,
            2,
            total_width - 19,
            2,
            fill=search_shine,
            width=2 if highlighted else 1,
            capstyle="round",
            tags="bar",
        )
        for offset, strength in ((3, 0.18), (4, 0.12), (5, 0.07)):
            canvas.create_line(
                24,
                offset,
                total_width - 24,
                offset,
                fill=_mix_hex(bar_bg, "#FFFFFF", strength),
                width=1,
                capstyle="round",
                tags="bar",
            )
        canvas.create_line(
            24,
            search_height - 3,
            total_width - 24,
            search_height - 3,
            fill=_mix_hex("#4A5660", accent, 0.12),
            width=1,
            tags="bar",
        )

        clear_x = total_width - 19 - SEARCH_BUTTON_SIZE
        button_y = y0 + (search_height - SEARCH_BUTTON_SIZE) / 2.0
        button_center_x = clear_x + SEARCH_BUTTON_SIZE / 2.0
        button_center_y = button_y + SEARCH_BUTTON_SIZE / 2.0
        icon_x = x0 + 19
        icon_y = y0 + search_height / 2.0
        entry_x = x0 + 19 + 21 + 14
        entry_width = max(1, clear_x - entry_x - 14)

        if self._search_button_hovered:
            button_bg = _mix_hex(bar_bg, "#FFFFFF", 0.30)
            _round_rect(
                canvas,
                clear_x,
                button_y,
                clear_x + SEARCH_BUTTON_SIZE,
                button_y + SEARCH_BUTTON_SIZE,
                11,
                fill=button_bg,
                outline=_mix_hex(bar_bg, "#FFFFFF", 0.45),
                width=1,
                tags="bar",
            )
            canvas.create_line(
                button_center_x - 5,
                button_center_y - 5,
                button_center_x + 5,
                button_center_y + 5,
                fill="#FFFFFF",
                width=2,
                capstyle="round",
                tags="bar",
            )
            canvas.create_line(
                button_center_x + 5,
                button_center_y - 5,
                button_center_x - 5,
                button_center_y + 5,
                fill="#FFFFFF",
                width=2,
                capstyle="round",
                tags="bar",
            )

        self._bar_hits.append(
            (
                clear_x,
                button_y,
                clear_x + SEARCH_BUTTON_SIZE,
                button_y + SEARCH_BUTTON_SIZE,
                "close_search",
                None,
            )
        )
        canvas.create_oval(
            icon_x + 8,
            icon_y - 5,
            icon_x + 17,
            icon_y + 4,
            outline=ICON_COLOR,
            width=1,
            tags="bar",
        )
        canvas.create_line(
            icon_x + 15,
            icon_y + 3,
            icon_x + 20,
            icon_y + 8,
            fill=ICON_COLOR,
            width=1,
            tags="bar",
        )

        if self.search_entry is not None:
            if self._search_entry_window is None:
                self._search_entry_window = canvas.create_window(
                    entry_x,
                    y0 + search_height / 2.0,
                    anchor="w",
                    window=self.search_entry,
                    width=entry_width,
                    height=30,
                    tags="search_entry",
                )
            else:
                canvas.coords(
                    self._search_entry_window,
                    entry_x,
                    y0 + search_height / 2.0,
                )
                canvas.itemconfigure(
                    self._search_entry_window,
                    width=entry_width,
                    height=30,
                )
            canvas.tag_raise(self._search_entry_window)

    def draw_tiles(self, *, allow_render: bool = True) -> None:
        canvas = self.canvas
        canvas.delete("tile")
        self._frame_photos = []

        if self.settings_visible:
            return

        if not self.wallpapers:
            canvas.create_text(
                self.area_w / 2.0,
                self.area_h / 2.0,
                text=(
                    "No se encontraron fondos de pantalla en:\n"
                    f"{self.wallpaper_dir}\n\n"
                    "Cambia la carpeta desde el panel de ajustes (\u2699)."
                ),
                fill=SUBTEXT,
                font=(FONT, 12),
                justify="center",
                tags="tile",
            )
            return

        if self.tile_width <= 0:
            self.recalc_layout()

        visible_range = self.count_visible // 2 + 2
        center = int(math.floor(self.visual_selection))
        visual_center = round(self.visual_selection)
        extra_half = self.tile_width * self.horizontal_expand / 2.0
        margin = self.tile_width * 0.25
        wallpaper_count = len(self.wallpapers)

        entries: list[tuple[float, int, WallpaperItem, float, bool]] = []

        for index in range(center - visible_range, center + visible_range + 1):
            real_index = index % wallpaper_count
            path = self.wallpapers[real_index]
            x = index * self.step - self.content_x

            if index < visual_center:
                x -= extra_half
            elif index > visual_center:
                x += extra_half

            if x > self.area_w + margin:
                continue
            if x + self.tile_width < -margin:
                continue

            distance = abs(index - self.visual_selection)
            entries.append((distance, index, path, x, index == visual_center))

        entries.sort(key=lambda entry: -entry[0])

        for distance, index, path, x, selected in entries:
            self._draw_tile(
                distance,
                index,
                path,
                x,
                selected,
                allow_render=allow_render,
            )

    def _draw_tile(
        self,
        distance: float,
        index: int,
        path: WallpaperItem,
        x: float,
        selected: bool,
        *,
        allow_render: bool = True,
    ) -> None:
        canvas = self.canvas

        progress = max(0.0, 1.0 - distance)
        scaled_width = self.tile_width * (
            1.0 + self.horizontal_expand * progress
        )
        scaled_height = self.panel_h * (1.0 + self.vertical_expand * progress)

        shear_offset = self.shear_abs * scaled_height

        left = (
            x
            + self.tile_width / 2.0
            - scaled_width / 2.0
            - shear_offset / 2.0
        )
        top = self.panel_y + self.panel_h / 2.0 - scaled_height / 2.0
        right = left + scaled_width
        bottom = top + scaled_height

        image_is_scaled = (
            abs(scaled_width - self.tile_width) >= 0.004
            or abs(scaled_height - self.panel_h) >= 0.004
        )
        render_image = allow_render or image_is_scaled
        base = self._get_base(path, allow_render=allow_render)
        photo: ImageTk.PhotoImage | None = None
        if base is not None:
            if not image_is_scaled:
                photo = base[1]
            else:
                photo = self._get_scaled_photo(
                    path,
                    base[0],
                    scaled_width,
                    scaled_height,
                    allow_render=render_image,
                    render_step=1 if allow_render else 8,
                )

        if photo is None:
            canvas.create_polygon(
                left + shear_offset,
                top,
                right + shear_offset,
                top,
                right,
                bottom,
                left,
                bottom,
                fill="#2E2E2E",
                outline="",
                tags="tile",
            )
        else:
            expected_width = max(1, int(round(scaled_width + shear_offset)))
            expected_height = max(1, int(round(scaled_height)))
            _create_canvas_image(
                canvas,
                left + (expected_width - photo.width()) / 2.0,
                top + (expected_height - photo.height()) / 2.0,
                image=photo,
                anchor="nw",
                tags="tile",
            )

        if selected:
            canvas.create_polygon(
                [
                    left + shear_offset,
                    top,
                    right + shear_offset,
                    top,
                    right,
                    bottom,
                    left,
                    bottom,
                ],
                fill="",
                outline=self.border_color,
                width=4,
                tags="tile",
            )

    def _get_scaled_photo(
        self,
        path: WallpaperItem,
        source_image: PILImage,
        width: float,
        height: float,
        *,
        allow_render: bool = True,
        render_step: int = 1,
    ) -> ImageTk.PhotoImage | None:
        step = max(1, int(render_step))
        target_width = max(step, int(round(width / step)) * step)
        target_height = max(step, int(round(height / step)) * step)
        key = (
            str(path.preview),
            target_width,
            target_height,
            int(round(self.shear_abs * 1000)),
        )
        photo = self._scaled_photo_cache.get(key)
        if photo is not None:
            if key in self._scaled_photo_order:
                self._scaled_photo_order.remove(key)
            self._scaled_photo_order.append(key)
            self._frame_photos.append(photo)
            return photo

        if not allow_render:
            return None

        rendered = _render_tile_image(
            source_image,
            target_width,
            target_height,
            self.shear_abs,
        )
        photo = ImageTk.PhotoImage(rendered)
        self._scaled_photo_cache[key] = photo
        self._scaled_photo_order.append(key)
        self._frame_photos.append(photo)

        while len(self._scaled_photo_order) > 28:
            oldest = self._scaled_photo_order.pop(0)
            self._scaled_photo_cache.pop(oldest, None)

        return photo

    def _get_base(
        self,
        path: WallpaperItem,
        *,
        allow_render: bool = True,
    ) -> tuple[PILImage, ImageTk.PhotoImage] | None:
        key = (
            path.name,
            int(round(self.tile_width)),
            int(round(self.panel_h)),
            int(round(self.shear_abs * 1000)),
        )

        cached = self._base_cache.get(key)

        if cached is not None:
            if key in self._base_order:
                self._base_order.remove(key)
            self._base_order.append(key)
            return cached

        if not allow_render:
            return None

        from cache.cache import flatten_image

        source = thumbnail_path(self.cache_dir, path.name)

        if path.is_engine or not source.is_file():
            source = path.preview

        try:
            target_w = max(1, int(round(self.tile_width)))
            target_h = max(1, int(round(self.panel_h)))
            max_render_w = math.ceil(
                target_w * max(1.0, self.horizontal_scale)
                + self.shear_abs
                * target_h
                * max(1.0, self.vertical_scale)
            )
            max_render_h = math.ceil(
                target_h * max(1.0, self.vertical_scale)
            )
            decode_size = (
                max(1, max_render_w * 2),
                max(1, max_render_h * 2),
            )

            with Image.open(source) as image:
                try:
                    image.draft("RGB", decode_size)
                except Exception:
                    pass

                image = ImageOps.exif_transpose(image)
                image = flatten_image(image).convert("RGB")
                image.thumbnail(decode_size, Image.Resampling.LANCZOS)

            rendered = _render_tile_image(
                image,
                target_w,
                target_h,
                self.shear_abs,
            )
            photo = ImageTk.PhotoImage(rendered)
            entry = (image.copy(), photo)
        except Exception:
            return None

        self._base_cache[key] = entry
        self._base_order.append(key)

        while len(self._base_order) > BASE_CACHE_LIMIT:
            oldest = self._base_order.pop(0)
            if oldest == key:
                continue
            evicted = self._base_cache.pop(oldest, None)
            if evicted is not None:
                self._frame_photos.append(evicted[1])

        return entry

    def start_animation(self) -> None:
        if self._anim_job is None and not self._closing:
            self._anim_job = self.root.after(16, self._animate)

    def stop_animation(self) -> None:
        if self._anim_job is not None:
            try:
                self.root.after_cancel(self._anim_job)
            except Exception:
                pass
            self._anim_job = None

    def _animate(self) -> None:
        self._anim_job = None

        if self._closing:
            return

        scroll_delta = self.target_x - self.content_x
        selection_delta = self.target_selection - self.visual_selection

        scroll_done = abs(scroll_delta) < 0.5
        selection_done = abs(selection_delta) < 0.01

        if scroll_done:
            self.content_x = self.target_x
        else:
            self.content_x += scroll_delta * 0.15

        if selection_done:
            self.visual_selection = self.target_selection
        else:
            self.visual_selection += selection_delta * 0.22

        self.draw_tiles(allow_render=scroll_done and selection_done)

        if scroll_done and selection_done:
            self.normalize_visual_position()
            return

        self._anim_job = self.root.after(16, self._animate)

    def normalize_visual_position(self) -> None:
        if not self.wallpapers or self.step <= 0:
            return

        count = len(self.wallpapers)

        if abs(self.visual_selection) < count:
            return

        offset = math.floor(self.visual_selection / count) * count

        self.visual_selection -= offset
        self.target_selection -= offset

        shift = offset * self.step
        self.content_x -= shift
        self.target_x -= shift

        self.draw_tiles()

    def set_target_scroll(self, value: float, animate: bool = True) -> None:
        self.target_x = float(value)

        if not animate:
            self.content_x = self.target_x
            self.draw_tiles()
            return

        self.start_animation()

    def ensure_visible(self, index: float) -> None:
        if self.tile_width <= 0 or self.area_w <= 0:
            self.recalc_layout()

        item_center = index * self.step + self.tile_width / 2.0
        viewport_center = self.area_w / 2.0

        self.set_target_scroll(item_center - viewport_center)

    def set_selection(self, index: int) -> None:
        if not self.wallpapers:
            return

        count = len(self.wallpapers)
        new_index = index % count
        delta = new_index - self.selected_index

        if delta > count / 2:
            delta -= count
        elif delta < -count / 2:
            delta += count

        self.selected_index = new_index
        self.target_selection += delta
        self._selection_changed()
        self.draw_bar()
        self.start_animation()
        self.ensure_visible(self.target_selection)

    def move_selection(self, amount: int) -> None:
        if not self.wallpapers:
            return

        self.selected_index = (self.selected_index + amount) % len(self.wallpapers)
        self.target_selection += amount
        self._selection_changed()
        self.draw_bar()
        self.start_animation()
        self.ensure_visible(self.target_selection)

    def activate_current(self) -> None:
        if not self.wallpapers:
            return

        if self.selected_index >= len(self.wallpapers):
            self.selected_index = 0

        item = self.wallpapers[self.selected_index]
        if self._preview_job is not None:
            try:
                self.root.after_cancel(self._preview_job)
            except Exception:
                pass
            self._preview_job = None

        remote = self._remote_items.get(item.name)
        if remote is not None:
            provider, result = remote
            cached_path = self._remote_downloads.get(item.name)
            if cached_path is not None and cached_path.is_file():
                if provider == "moewalls":
                    self._apply_moewalls_wallpaper(item, cached_path)
                else:
                    self._apply_downloaded_remote(item, cached_path)
            else:
                self._preview_close_key = item.name
                self._start_remote_download(item, provider, result)
            return

        self._preview_close_key = item.name
        self._queue_wallpaper_preview(item)
        if (
            self._last_preview_key == item.name
            and self._preview_requested_key is None
        ):
            self.quit()

    def install_bindings(self) -> None:
        filter_window = self.filter_window
        assert filter_window is not None
        self.canvas.bind("<Configure>", self.on_configure)
        self.canvas.bind("<ButtonPress-1>", self.on_press)
        self.canvas.bind("<B1-Motion>", self.on_motion)
        self.canvas.bind("<MouseWheel>", self.on_wheel)
        self.canvas.bind("<KeyPress>", self.on_key, add="+")
        self.filter_canvas.bind("<KeyPress>", self.on_key, add="+")
        filter_window.bind("<KeyPress>", self.on_key, add="+")

        self.root.bind("<FocusIn>", self._on_window_focus, add="+")
        self.root.bind_all("<ButtonRelease-1>", self.on_release, add="+")
        self.root.bind_all("<KeyPress>", self.on_key)
        for sequence in ("<KeyPress-j>", "<KeyPress-J>", "<KeyPress-k>", "<KeyPress-K>"):
            self.root.bind_all(sequence, self._on_horizontal_key)

    def _on_horizontal_key(self, event: tk.Event) -> None | str:
        if self.settings_visible:
            return None

        if self.search_mode and self._native_search_active:
            return None

        if (
            self.search_entry is not None
            and self.root.focus_get() is self.search_entry
        ):
            return None

        key = (event.keysym or event.char or "").lower()
        if key == "j":
            self.move_selection(1)
        elif key == "k":
            self.move_selection(-1)
        else:
            return None
        return "break"

    def _bar_hit(self, x: float, y: float) -> tuple[str, str | None] | None:
        for x0, y0, x1, y1, kind, value in self._bar_hits:
            if x0 <= x <= x1 and y0 <= y <= y1:
                return (kind, value)
        return None

    def _update_search_hover(self, _event: tk.Event | None = None) -> None:
        if not self.search_mode:
            return

        try:
            pointer_x, pointer_y = self.filter_canvas.winfo_pointerxy()
            x = pointer_x - self.filter_canvas.winfo_rootx()
            y = pointer_y - self.filter_canvas.winfo_rooty()
            hovered = (
                0 <= x < self.filter_canvas.winfo_width()
                and 0 <= y < self.filter_canvas.winfo_height()
            )
            button_hovered = self._bar_hit(x, y) == ("close_search", None)
        except tk.TclError:
            return

        if (
            hovered == self._search_bar_hovered
            and button_hovered == self._search_button_hovered
        ):
            return

        self._search_bar_hovered = hovered
        self._search_button_hovered = button_hovered
        self.filter_canvas.configure(cursor="hand2" if button_hovered else "")
        self.draw_bar()

    def _on_search_focus_change(self, _event: tk.Event) -> None:
        if self.search_mode:
            self.draw_bar()

    def _set_search_pressed(self, pressed: bool) -> None:
        if self.search_mode and self._search_bar_pressed != pressed:
            self._search_bar_pressed = pressed
            self.draw_bar()

    def _on_filter_press(self, event: tk.Event) -> str:
        self._bar_press = self._bar_hit(event.x, event.y)
        self._set_search_pressed(True)
        if not self.settings_visible:
            self.root.focus_force()
            self.canvas.focus_set()
        return "break"

    def _on_filter_release(self, event: tk.Event) -> str:
        hit = self._bar_hit(event.x, event.y)
        if hit is not None and hit == self._bar_press:
            self._handle_bar_action(hit)
            if not self.search_mode and not self.settings_visible:
                self.root.after_idle(self._restore_canvas_focus)
        self._set_search_pressed(False)
        self._bar_press = None
        return "break"

    def on_press(self, event: tk.Event) -> None:
        if self.settings_visible:
            return

        self._press_point = (event.x, event.y)

        try:
            self.root.focus_force()
        except Exception:
            pass
        self.canvas.focus_set()

        if event.y < FILTER_HEIGHT:
            self._drag_start_x = None
            return

        try:
            self.canvas.grab_set()
        except tk.TclError:
            pass

        self._bar_press = None
        self._drag_start_x = event.x
        self._drag_content_x = self.content_x
        self._dragging = False

    def on_motion(self, event: tk.Event) -> None:
        if self.settings_visible:
            return

        if self._drag_start_x is None:
            return

        offset = event.x - self._drag_start_x

        if abs(offset) > 4:
            self._dragging = True

        if self._dragging:
            self.stop_animation()
            self.content_x = self._drag_content_x - offset
            self.target_x = self.content_x
            if self._drag_draw_job is None:
                self._drag_draw_job = self.root.after(16, self._draw_drag_frame)

    def _draw_drag_frame(self) -> None:
        self._drag_draw_job = None
        if self._dragging and not self.settings_visible:
            self.draw_tiles(allow_render=False)

    def on_release(self, event: tk.Event) -> None:
        try:
            self.canvas.grab_release()
        except tk.TclError:
            pass

        if self.settings_visible:
            return

        if event.widget is self.canvas:
            canvas_x, canvas_y = event.x, event.y
        else:
            try:
                canvas_x = event.x_root - self.canvas.winfo_rootx()
                canvas_y = event.y_root - self.canvas.winfo_rooty()
            except (AttributeError, tk.TclError):
                canvas_x, canvas_y = event.x, event.y

        if self._bar_press is not None:
            if event.widget is self.filter_canvas:
                hit_x, hit_y = event.x, event.y
            else:
                try:
                    hit_x = event.x_root - self.filter_canvas.winfo_rootx()
                    hit_y = event.y_root - self.filter_canvas.winfo_rooty()
                except (AttributeError, tk.TclError):
                    hit_x, hit_y = event.x, event.y
            hit = self._bar_hit(hit_x, hit_y)

            if hit is not None and hit == self._bar_press:
                self._handle_bar_action(hit)

            self._bar_press = None
            self._press_point = None
            return

        if self._drag_start_x is None:
            return

        moved = abs(canvas_x - self._drag_start_x)
        was_dragging = self._dragging
        if was_dragging:
            self.content_x = self._drag_content_x - (
                canvas_x - self._drag_start_x
            )
            self.target_x = self.content_x

        if self._drag_draw_job is not None:
            try:
                self.root.after_cancel(self._drag_draw_job)
            except Exception:
                pass
            self._drag_draw_job = None

        self._drag_start_x = None
        self._dragging = False
        self._press_point = None

        if moved > 8:
            if was_dragging and self.step > 0 and self.wallpapers:
                self.draw_tiles(allow_render=False)
                centered_index = round(
                    (self.content_x + self.area_w / 2.0 - self.tile_width / 2.0)
                    / self.step
                )
                self.selected_index = centered_index % len(self.wallpapers)
                self.target_selection = float(centered_index)
                self.visual_selection = float(centered_index)
                self._selection_changed()
                self.draw_bar()
                self.ensure_visible(self.target_selection)
                self.root.after_idle(self._restore_canvas_focus)
            return

        index = self.point_to_index(canvas_x, canvas_y)

        if index is None:
            return

        self.set_selection(index)
        self.activate_current()

    def _handle_bar_action(self, hit: tuple[str, Any]) -> None:
        kind, value = hit

        if kind == "settings":
            self.show_settings()
        elif kind == "all":
            self.apply_color_filter(None)
        elif kind == "color":
            self.apply_color_filter(value)
        elif kind == "search":
            self.open_search()
        elif kind == "close_search":
            self.close_search()

    def point_to_index(self, x: float, y: float) -> int | None:
        if not self.wallpapers:
            return None

        if self.panel_y <= y <= self.panel_y + self.panel_h:
            local_x = x + self.content_x
            index = math.floor(local_x / self.step)
            inside_x = local_x - index * self.step

            if inside_x <= self.tile_width:
                return index % len(self.wallpapers)

        return None

    def on_wheel(self, event: tk.Event) -> None:
        if self.settings_visible:
            return

        if event.delta > 0:
            self.move_selection(-1)
        elif event.delta < 0:
            self.move_selection(1)

    def on_key(self, event: tk.Event) -> None | str:
        key = (event.keysym or event.char or "").lower()

        if self.settings_visible:
            if key == "escape":
                self.hide_settings()
                return "break"
            return None

        if self.search_mode and self._native_search_active:
            return None

        if (
            self.search_entry is not None
            and self.root.focus_get() is self.search_entry
        ):
            return None

        if key in ("j", "right"):
            self.move_selection(1)
        elif key in ("k", "left"):
            self.move_selection(-1)
        elif key == "d":
            self.move_selection(self.count_visible)
        elif key == "u":
            self.move_selection(-self.count_visible)
        elif key in ("return", "kp_enter", "space"):
            self.activate_current()
        elif key == "escape":
            self.quit()
        elif key in ("slash", "question"):
            self.open_search()
        else:
            return None

        return "break"

    def open_search(self) -> None:
        if self.search_mode:
            return

        self.search_mode = True
        self._remote_search_failed_query = ""
        self._remote_auth_notice_shown = False
        self._search_entry_window = None
        self._search_bar_hovered = False
        self._search_button_hovered = False
        self._search_bar_pressed = False
        self._native_search_active = False
        self._native_search_bar = None
        self.search_entry = None
        self.search_placeholder = None

        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", self._on_search_changed)

        self.filter_canvas.delete("all")
        self._bar_surface_photos = []
        self._bar_hits = []

        total_width = min(580, max(1, round(self.area_w * 0.9)))
        self._position_filter_window(total_width, SEARCH_BAR_HEIGHT)
        assert self.filter_window is not None
        self.filter_window.update_idletasks()

        native_search = NativeSearchBar()
        try:
            native_search.create(
                self.filter_canvas.winfo_id(),
                total_width,
                SEARCH_BAR_HEIGHT,
                self._on_native_search_event,
            )
        except (OSError, RuntimeError) as exc:
            log(
                "Could not start the native search bar; "
                f"using the Tkinter bar: {type(exc).__name__}: {exc}"
            )
            native_search.destroy()
            self._create_tk_search_entry()
        else:
            self._native_search_bar = native_search
            self._native_search_active = True

        self._search_pristine = True
        self.draw_bar()

        if self._native_search_active and self._native_search_bar is not None:
            self._native_search_bar.focus()
        elif self.search_entry is not None:
            try:
                self.search_entry.focus_force()
            except Exception:
                pass

    def _create_tk_search_entry(self) -> None:
        assert self.search_var is not None
        self.search_entry = tk.Entry(
            self.filter_canvas,
            textvariable=self.search_var,
            bg=bar_bg,
            fg="#F3F3F3",
            insertbackground="#F3F3F3",
            relief="flat",
            bd=0,
            highlightthickness=0,
            font=(FONT, 11),
        )
        self.search_entry.bind("<KeyPress>", self._on_search_key)
        self.search_entry.bind("<Escape>", self._on_search_key)
        self.search_entry.bind("<Return>", self._on_search_key)
        self.search_entry.bind("<KP_Enter>", self._on_search_key)
        self.search_entry.bind("<Enter>", self._update_search_hover, add="+")
        self.search_entry.bind("<Motion>", self._update_search_hover, add="+")
        self.search_entry.bind(
            "<Leave>",
            lambda _event: self.root.after_idle(self._update_search_hover),
            add="+",
        )
        self.search_entry.bind(
            "<ButtonPress-1>",
            lambda _event: self._set_search_pressed(True),
            add="+",
        )
        self.search_entry.bind(
            "<ButtonRelease-1>",
            lambda _event: self._set_search_pressed(False),
            add="+",
        )
        self.search_entry.bind("<FocusIn>", self._on_search_focus_change, add="+")
        self.search_entry.bind("<FocusOut>", self._on_search_focus_change, add="+")

        self.search_placeholder = tk.Label(
            self.search_entry,
            text="Search wallpapers",
            bg=bar_bg,
            fg=SUBTEXT,
            font=(FONT, 11),
            bd=0,
            anchor="w",
        )
        self.search_placeholder.place(x=4, rely=0.5, anchor="w")
        self.search_placeholder.bind(
            "<Button-1>",
            self._focus_search_entry_from_placeholder,
        )

    def _on_native_search_event(self, event: int, text: str) -> None:
        if not self.search_mode or self.search_var is None:
            return

        if event == NativeSearchBar.TEXT_CHANGED:
            self._search_pristine = False
            self.search_var.set(text)
        elif event == NativeSearchBar.CLEARED:
            self._search_pristine = False
            self.search_var.set("")
        elif event == NativeSearchBar.SUBMIT:
            self._search_pristine = False
            self.search_var.set(text)
            self.root.after_idle(self._submit_search)
        elif event == NativeSearchBar.CLOSE:
            self.root.after_idle(self.close_search)

    def close_search(self) -> None:
        if not self.search_mode:
            return

        if self.search_job is not None:
            try:
                self.root.after_cancel(self.search_job)
            except Exception:
                pass
            self.search_job = None
        if self.remote_search_job is not None:
            try:
                self.root.after_cancel(self.remote_search_job)
            except Exception:
                pass
            self.remote_search_job = None

        self.search_mode = False
        self._search_bar_hovered = False
        self._search_button_hovered = False
        self._search_bar_pressed = False
        self._search_pristine = False
        self._remote_search_token += 1
        self._remote_searching = False
        self._preview_close_key = None

        if self._native_search_bar is not None:
            self._native_search_bar.destroy()
            self._native_search_bar = None
        self._native_search_active = False

        if self.search_entry is not None:
            self.search_entry.destroy()
            self.search_entry = None
        self.search_placeholder = None
        self.filter_canvas.delete("search_entry")
        self._search_entry_window = None

        self.search_var = None
        self.active_query = ""

        self._apply_filter(reset=True)
        self._selection_changed()
        self.draw_bar()
        self.draw_tiles()
        self.canvas.focus_set()

    def _on_search_changed(self, *_args: str) -> None:
        self._update_search_placeholder()
        if self._search_pristine:
            return

        if (
            self.search_var is not None
            and self.search_var.get().strip().casefold()
            != self._remote_search_failed_query
        ):
            self._remote_search_failed_query = ""

        if self.search_job is not None:
            try:
                self.root.after_cancel(self.search_job)
            except Exception:
                pass
        if self.remote_search_job is not None:
            try:
                self.root.after_cancel(self.remote_search_job)
            except Exception:
                pass
            self.remote_search_job = None

        self.search_job = self.root.after(150, self._run_search)

    def _update_search_placeholder(self) -> None:
        if self.search_placeholder is None or self.search_var is None:
            return
        if self.search_var.get():
            self.search_placeholder.place_forget()
        else:
            self.search_placeholder.place(x=4, rely=0.5, anchor="w")

    def _focus_search_entry_from_placeholder(self, _event: tk.Event) -> str:
        if self.search_entry is not None:
            self.search_entry.focus_set()
        return "break"

    def _run_search(self) -> None:
        self.search_job = None

        if self.search_var is None:
            return

        query = self.search_var.get().strip()
        self.apply_search_filter(query)
        if not query or self._remote_searching:
            return

        normalized_query = query.casefold()
        if normalized_query in {
            self._remote_search_query.casefold().strip(),
            self._remote_search_failed_query,
        }:
            return

        if self.remote_search_job is not None:
            try:
                self.root.after_cancel(self.remote_search_job)
            except Exception:
                pass
        self.remote_search_job = self.root.after(
            450, self._start_remote_search
        )

    def _start_remote_search(self) -> None:
        if self.search_var is None or self._search_pristine:
            return

        if self.remote_search_job is not None:
            try:
                self.root.after_cancel(self.remote_search_job)
            except Exception:
                pass
        self.remote_search_job = None
        query = self.search_var.get().strip()
        if not query:
            return
        if self._remote_searching:
            return

        if self.search_job is not None:
            try:
                self.root.after_cancel(self.search_job)
            except Exception:
                pass
            self.search_job = None

        self.apply_search_filter(query)

        self._remote_search_token += 1
        token = self._remote_search_token
        selected_provider = str(self.config.get("search_provider", "codex"))
        self._remote_searching = True
        self._preview_close_key = None
        self.draw_bar()

        def worker() -> None:
            codex_enabled = bool(
                self.config.get("codex_search_enabled", True)
            )
            claude_enabled = bool(
                self.config.get("claude_search_enabled", True)
            )
            store_enabled = bool(
                self.config.get("wallpaper_engine_store_enabled", True)
            )
            moewalls_enabled = bool(
                self.config.get("moewalls_search_enabled", True)
            )
            ai_providers = [
                provider
                for provider in ("codex", "claude")
                if (
                    provider == "codex"
                    and codex_enabled
                    or provider == "claude"
                    and claude_enabled
                )
            ]
            if selected_provider in ai_providers:
                ai_providers.remove(selected_provider)
                ai_providers.insert(0, selected_provider)

            last_error: Exception | None = None
            direct_results: list[tuple[str, Any]] = []
            if moewalls_enabled:
                try:
                    from other.moewalls import search_moewalls

                    results = search_moewalls(query, limit=24)
                    direct_results.extend(
                        ("moewalls", result)
                        for result in results
                    )
                except Exception as exc:
                    log(traceback.format_exc())
                    last_error = exc

            if store_enabled:
                try:
                    from other.store import search_wallpaper_engine_store

                    results = [
                        result
                        for result in search_wallpaper_engine_store(
                            query,
                            limit=24,
                        )
                        if isinstance(
                            getattr(result, "thumbnail", None),
                            Path,
                        )
                        and result.thumbnail.is_file()
                    ]
                    direct_results.extend(
                        ("wallpaper_engine_store", result)
                        for result in results
                    )
                except Exception as exc:
                    log(traceback.format_exc())
                    last_error = exc

            if direct_results:
                self._remote_results.put(
                    (
                        "search",
                        token,
                        "combined",
                        query,
                        direct_results,
                        None,
                    )
                )
                return

            for provider in ai_providers:
                try:
                    provider_name, results = _search_with_planner(
                        query,
                        provider,
                    )
                    if results:
                        self._remote_results.put(
                            ("search", token, provider_name, query, results, None)
                        )
                        return
                except Exception as exc:
                    log(traceback.format_exc())
                    last_error = exc

            if (
                last_error is None
                and (moewalls_enabled or store_enabled or ai_providers)
            ):
                self._remote_results.put(
                    ("search", token, "combined", query, [], None)
                )
                return

            provider = selected_provider if ai_providers else (
                "moewalls"
                if moewalls_enabled
                else "wallpaper_engine_store"
            )
            error = str(last_error) if last_error is not None else (
                "Todas las fuentes de búsqueda están desactivadas."
            )
            self._remote_results.put(
                ("search", token, provider, query, None, error)
            )

        threading.Thread(target=worker, daemon=True).start()

    def _start_remote_download(
        self,
        item: WallpaperItem,
        provider: str,
        result: Any,
    ) -> None:
        if provider == "moewalls" and self.wallpaper_engine_executable is None:
            from other.win.win import message_box

            self._preview_close_key = None
            message_box(
                "Para aplicar wallpapers animados de Moewalls necesitas "
                "Wallpaper Engine.",
                "HyprQuickPaper",
            )
            return

        key = item.name
        if key in self._remote_download_pending:
            return

        self._remote_download_token += 1
        token = self._remote_download_token
        self._remote_download_pending[key] = token
        self.draw_bar()

        def worker() -> None:
            try:
                if provider == "wallpaper_engine_store":
                    from other.store import open_in_store

                    open_in_store(result)
                    path = getattr(result, "thumbnail", None)
                    self._remote_results.put(
                        (
                            "download",
                            token,
                            provider,
                            key,
                            path,
                            None,
                        )
                    )
                    return
                elif provider == "moewalls":
                    from other.moewalls import download_moewalls_wallpaper

                    path = download_moewalls_wallpaper(result)
                    self._remote_results.put(
                        ("download", token, provider, key, path, None)
                    )
                    return
                elif provider == "codex":
                    from other.codex import codex as search_module
                else:
                    from other.claude import claude as search_module

                path = search_module.download_wallpaper(result)
                self._remote_results.put(
                    ("download", token, provider, key, path, None)
                )
            except Exception as exc:
                log(traceback.format_exc())
                self._remote_results.put(
                    (
                        "download",
                        token,
                        provider,
                        key,
                        None,
                        f"{type(exc).__name__}: {exc}",
                    )
                )

        threading.Thread(target=worker, daemon=True).start()

    def _apply_downloaded_remote(
        self,
        item: WallpaperItem,
        path: Path,
    ) -> None:
        full_item = WallpaperItem(path, item.title, path, None, item.name)
        self._preview_close_key = item.name
        self._queue_wallpaper_preview(full_item)
        if (
            self._last_preview_key == item.name
            and self._preview_requested_key is None
        ):
            self._preview_close_key = None
            self.quit()

    def _apply_moewalls_wallpaper(
        self,
        item: WallpaperItem,
        path: Path,
    ) -> bool:
        executable = self.wallpaper_engine_executable
        if executable is None:
            from other.win.win import message_box

            message_box(
                "Para aplicar wallpapers animados de Moewalls necesitas "
                "Wallpaper Engine.",
                "HyprQuickPaper",
            )
            self._preview_close_key = None
            return False

        try:
            applied = self._apply_wallpaper_item(
                WallpaperItem.engine(
                    preview=item.preview,
                    title=item.title,
                    source=path,
                    executable=executable,
                )
            )
            if not applied:
                raise RuntimeError("Wallpaper Engine no confirmó el wallpaper.")
        except (OSError, RuntimeError) as exc:
            from other.win.win import message_box

            message_box(
                f"No se pudo aplicar el wallpaper animado de Moewalls:\n{exc}",
                "HyprQuickPaper",
            )
            self._preview_close_key = None
            return False

        self._preview_close_key = None
        self.quit()
        return True

    def _poll_remote_results(self) -> None:
        self._remote_poll_job = None
        if self._closing:
            return

        while True:
            try:
                kind, token, provider, key_or_query, payload, error = (
                    self._remote_results.get_nowait()
                )
            except queue.Empty:
                break

            if kind == "search":
                if token != self._remote_search_token:
                    continue

                if (
                    not self.search_mode
                    or self.search_var is None
                    or self.search_var.get().strip().casefold()
                    != key_or_query.casefold()
                ):
                    self._remote_searching = False
                    self.draw_bar()
                    if (
                        self.search_mode
                        and self.search_var is not None
                        and self.search_job is None
                    ):
                        self.search_job = self.root.after_idle(
                            self._run_search
                        )
                    continue

                self._remote_searching = False
                if error is not None:
                    self.draw_bar()
                    self._remote_search_failed_query = (
                        key_or_query.casefold()
                    )
                    error_text = error.casefold()
                    is_auth_error = (
                        "codex login" in error_text
                        or "claude auth login" in error_text
                    )
                    if not is_auth_error or not self._remote_auth_notice_shown:
                        from other.win.win import message_box

                        message_box(
                            "No se pudo buscar wallpapers con "
                            f"{provider.title()}:\n\n{error}",
                            "HyprQuickPaper",
                        )
                    if is_auth_error:
                        self._remote_auth_notice_shown = True
                    continue

                query = key_or_query
                self._remote_search_failed_query = ""
                self._remote_auth_notice_shown = False
                results = (
                    cast(list[Any], payload)
                    if isinstance(payload, list)
                    else []
                )
                remote_items: list[WallpaperItem] = []
                remote_map: dict[str, tuple[str, Any]] = {}
                if provider in (
                    "combined",
                    "wallpaper_engine_store",
                    "moewalls",
                ):
                    if provider == "combined":
                        source_results: list[tuple[str, Any]] = []
                        for entry in results:
                            if not isinstance(entry, tuple):
                                continue
                            entry = cast(tuple[Any, ...], entry)
                            if len(entry) != 2:
                                continue
                            source, result = entry
                            if (
                                isinstance(source, str)
                                and source
                                in ("wallpaper_engine_store", "moewalls")
                            ):
                                source_results.append((source, result))
                    else:
                        source_results = [
                            (provider, result)
                            for result in results
                        ]

                    for source, result in source_results:
                        wallpaper_id = str(
                            getattr(result, "wallpaper_id", "")
                        ).strip()
                        thumbnail = getattr(result, "thumbnail", None)
                        if not wallpaper_id:
                            continue
                        if isinstance(thumbnail, str):
                            thumbnail = Path(thumbnail)
                        if not isinstance(thumbnail, Path):
                            continue
                        if not thumbnail.is_file():
                            continue
                        title = str(
                            getattr(result, "title", wallpaper_id)
                        ).strip()
                        item_key = f"{source}_{wallpaper_id}"
                        remote_items.append(
                            WallpaperItem(
                                thumbnail,
                                title,
                                thumbnail,
                                None,
                                item_key,
                            )
                        )
                        remote_map[item_key] = (source, result)
                    self._remote_wallpapers = remote_items
                    self._remote_items = remote_map
                    self._remote_search_query = query
                    self.active_color = None
                    self.active_query = query
                    self.refresh_wallpapers()
                    self._selection_changed()
                    self.draw_bar()
                    self.draw_tiles()
                    continue

                for result in results:
                    thumbnail = getattr(result, "thumbnail", None)
                    if thumbnail is None:
                        continue

                    wallpaper_id = str(getattr(result, "wallpaper_id", ""))
                    if not wallpaper_id:
                        continue
                    item_key = f"wallhaven_{provider}_{wallpaper_id}"
                    title = str(getattr(result, "title", "")).strip()
                    if not title:
                        title = wallpaper_id
                    width = int(getattr(result, "width", 0) or 0)
                    height = int(getattr(result, "height", 0) or 0)
                    if width and height:
                        title = f"{title} ({width} × {height})"

                    remote_items.append(
                        WallpaperItem(
                            Path(thumbnail),
                            title,
                            Path(getattr(result, "target")),
                            None,
                            item_key,
                        )
                    )
                    remote_map[item_key] = (provider, result)

                self._remote_wallpapers = remote_items
                self._remote_items = remote_map
                self._remote_search_query = query
                self.active_color = None
                self.active_query = query
                self.refresh_wallpapers()
                self._selection_changed()
                self.draw_bar()
                self.draw_tiles()
                continue

            if kind == "download":
                if self._remote_download_pending.get(key_or_query) != token:
                    continue
                del self._remote_download_pending[key_or_query]
                self.draw_bar()

                if error is not None:
                    if self._preview_close_key == key_or_query:
                        self._preview_close_key = None
                        from other.win.win import message_box

                        message_box(
                            "No se pudo descargar el wallpaper:\n"
                            f"{error}",
                            "HyprQuickPaper",
                        )
                    continue

                path = Path(payload)
                if provider == "wallpaper_engine_store":
                    self._preview_close_key = None
                    continue
                self._remote_downloads[key_or_query] = path
                if self._preview_close_key != key_or_query:
                    continue

                if provider == "moewalls":
                    remote_item = next(
                        (
                            candidate
                            for candidate in self._remote_wallpapers
                            if candidate.name == key_or_query
                        ),
                        None,
                    )
                    if remote_item is None:
                        self._preview_close_key = None
                        continue
                    self._apply_moewalls_wallpaper(remote_item, path)
                    continue

                remote = self._remote_items.get(key_or_query)
                if remote is None:
                    self._preview_close_key = None
                    continue
                title = next(
                    (
                        candidate.title
                        for candidate in self._remote_wallpapers
                        if candidate.name == key_or_query
                    ),
                    key_or_query,
                )
                self._apply_downloaded_remote(
                    WallpaperItem(
                        path,
                        title,
                        path,
                        None,
                        key_or_query,
                    ),
                    path,
                )

        self._remote_poll_job = self.root.after(50, self._poll_remote_results)

    def _on_search_key(self, event: tk.Event) -> None | str:
        key = (event.keysym or "").lower()

        if key == "escape":
            self.close_search()
            return "break"

        if key in ("return", "kp_enter"):
            self._submit_search()
            return "break"

        if self._search_pristine:
            if key in {
                "shift_l",
                "shift_r",
                "control_l",
                "control_r",
                "alt_l",
                "alt_r",
                "caps_lock",
                "num_lock",
            }:
                return None
            if key in ("backspace", "delete"):
                return "break"
            if key in (
                "left",
                "right",
                "home",
                "end",
                "tab",
                "up",
                "down",
                "prior",
                "next",
            ):
                return None

            self._search_pristine = False
            search_entry = self.search_entry
            if search_entry is not None:
                search_entry.delete(0, "end")
                search_entry.configure(fg="#F3F3F3")
            if self.search_placeholder is not None:
                self.search_placeholder.place_forget()

        return None

    def _submit_search(self) -> None:
        query = (
            self.search_var.get().strip()
            if self.search_var is not None and not self._search_pristine
            else ""
        )
        if query and (
            query.casefold() == self._remote_search_query.casefold().strip()
            and bool(self._remote_wallpapers)
        ):
            self.activate_current()
        elif query:
            self.apply_search_filter(query)
            if self.wallpapers:
                self.activate_current()
            elif not self._remote_searching:
                self._start_remote_search()
        else:
            self.activate_current()

    def _safe_color(self, value: str, fallback: str) -> str:
        try:
            self.root.winfo_rgb(value)
            return value
        except Exception:
            return fallback

    def show_settings(self) -> None:
        if self.settings_visible:
            return

        self.settings_visible = True
        self.stop_animation()
        if self._preview_job is not None:
            try:
                self.root.after_cancel(self._preview_job)
            except Exception:
                pass
            self._preview_job = None
        if self.filter_window is not None:
            self.filter_window.withdraw()
        self.canvas.delete("all")

        self._draft = {
            "number_of_pictures": self.count_visible,
            "panel_height": self.panel_height,
            "spacing": self.spacing,
            "shear": self.shear_abs,
            "horizontal_scale": self.horizontal_scale,
            "vertical_scale": self.vertical_scale,
            "border_color": self.border_color,
            "wallpaper_path": str(self.wallpaper_dir),
            "hotkey": self.config.get("hotkey", "win+w"),
            "close_hotkey": self.config.get("close_hotkey", "win+q"),
            "wallpaper_style": self.config.get("wallpaper_style", "fill"),
            "search_provider": self.config.get("search_provider", "codex"),
            "codex_search_enabled": bool(
                self.config.get("codex_search_enabled", True)
            ),
            "claude_search_enabled": bool(
                self.config.get("claude_search_enabled", True)
            ),
            "wallpaper_engine_store_enabled": bool(
                self.config.get("wallpaper_engine_store_enabled", True)
            ),
            "moewalls_search_enabled": bool(
                self.config.get("moewalls_search_enabled", True)
            ),
            "filter_opacity": self.filter_opacity,
            "settings_opacity": self.settings_opacity,
        }

        self._build_settings_frame()

        try:
            self.root.bind_all("<MouseWheel>", self._scroll_settings)
        except Exception:
            pass

    def _build_settings_frame(self) -> None:
        if self.settings_frame is not None:
            self.settings_frame.destroy()

        width = 640
        height = 575
        x = max(0, (self.root.winfo_screenwidth() - width) // 2)
        y = max(0, (self.root.winfo_screenheight() - height) // 2)

        frame = tk.Toplevel(self.root)
        frame.overrideredirect(True)
        frame.geometry(f"{width}x{height}+{x}+{y}")
        frame.configure(bg=TRANSPARENT)
        _set_window_attribute(
            frame,
            "-alpha",
            max(0.05, self.settings_opacity / 100.0),
        )
        try:
            _set_window_attribute(frame, "-transparentcolor", TRANSPARENT)
        except tk.TclError:
            pass
        self.settings_frame = frame

        background = tk.Canvas(
            frame,
            bg=TRANSPARENT,
            highlightthickness=0,
            bd=0,
            takefocus=0,
        )
        background.place(x=0, y=0, relwidth=1, relheight=1)
        self._settings_surface_photo = _render_acrylic_surface(
            width - 2,
            height - 2,
            14,
            panel_bg,
            self._surface_accent or "#7897B8",
        )
        if self._settings_surface_photo is not None:
            _create_canvas_image(
                background,
                1,
                1,
                image=self._settings_surface_photo,
                anchor="nw",
            )
        _round_rect(
            background,
            1,
            1,
            width - 1,
            height - 1,
            14,
            fill="" if self._settings_surface_photo is not None else panel_bg,
            outline=surface_edge,
            width=1,
        )
        _round_rect(
            background,
            4,
            4,
            width - 4,
            height - 4,
            12,
            fill="",
            outline=_mix_hex(surface_highlight, panel_bg, 0.55),
            width=1,
        )
        background.create_line(
            20,
            2,
            width - 20,
            2,
            fill=surface_highlight,
            width=1,
        )
        background.create_line(
            40,
            4,
            width - 40,
            4,
            fill=surface_edge,
            width=1,
        )

        header = tk.Frame(frame, bg=panel_bg)
        header.place(x=12, y=9, width=616, height=42)

        tabs = tk.Frame(header, bg=panel_bg)
        tabs.place(relx=0.5, rely=0.5, anchor="center")

        self._settings_tabs = {}

        for name, label in (
            ("general", "⚙  General"),
            ("appearance", "⚒  Appearance"),
        ):
            button = tk.Button(
                tabs,
                text=label,
                command=lambda page=name: self._show_settings_page(page),
                bg=panel_bg,
                fg=TEXT,
                activebackground=panel_row_bg,
                activeforeground=TEXT,
                relief="flat",
                bd=0,
                padx=12,
                pady=6,
                font=(FONT, 9, "bold"),
                cursor="hand2",
            )
            button.pack(side="left", padx=2)
            self._settings_tabs[name] = button

        close_button = tk.Button(
            header,
            text="×",
            command=self.hide_settings,
            bg=button_bg,
            fg=SUBTEXT,
            activebackground=button_active_bg,
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            width=2,
            padx=2,
            pady=2,
            font=(FONT, 10),
            cursor="hand2",
        )
        close_button.place(relx=1.0, rely=0.5, x=-3, anchor="e")

        body = tk.Frame(frame, bg=panel_bg)
        body.place(x=1, y=52, width=638, height=496)

        scroll_canvas = tk.Canvas(
            body,
            bg=panel_bg,
            highlightthickness=0,
            bd=0,
        )
        scroll_canvas.pack(side="left", fill="both", expand=True)

        scrollbar = tk.Scrollbar(
            body,
            orient="vertical",
            command=lambda *args: _canvas_yview(scroll_canvas, *args),
            bg=panel_bg,
            troughcolor=panel_bg,
            activebackground=button_active_bg,
            width=7,
            relief="flat",
            bd=0,
            highlightthickness=0,
        )
        scrollbar.pack(side="right", fill="y", padx=(0, 4))
        scroll_canvas.configure(yscrollcommand=scrollbar.set)

        inner = tk.Frame(scroll_canvas, bg=panel_bg)
        inner_window = scroll_canvas.create_window(
            (0, 0), window=inner, anchor="nw"
        )

        inner.bind(
            "<Configure>",
            lambda _event: scroll_canvas.configure(
                scrollregion=scroll_canvas.bbox("all")
            ),
        )
        scroll_canvas.bind(
            "<Configure>",
            lambda event: scroll_canvas.itemconfigure(
                inner_window, width=event.width
            ),
        )

        self._settings_canvas = scroll_canvas
        self._settings_inner = inner

        self._settings_pages = {
            "general": self._build_general_page(inner),
            "appearance": self._build_appearance_page(inner),
        }

        self._show_settings_page("appearance")
        self._apply_acrylic(frame)
        _lift_window(frame)
        frame.focus_force()

    def _scroll_settings(self, event: tk.Event) -> str:
        canvas = self._settings_canvas
        inner = self._settings_inner

        if canvas is None or inner is None:
            return "break"

        if inner.winfo_height() <= canvas.winfo_height():
            return "break"

        canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
        return "break"

    def _show_settings_page(self, name: str) -> None:
        self._active_settings_page = name
        for page_name, page in self._settings_pages.items():
            if page_name == name:
                page.pack(fill="both", expand=True)
            else:
                page.pack_forget()

        canvas = self._settings_canvas
        if canvas is not None:
            canvas.yview_moveto(0)

        for tab_name, button in self._settings_tabs.items():
            if tab_name == name:
                button.configure(bg=panel_row_bg, fg=TEXT)
            else:
                button.configure(bg=panel_bg, fg=SUBTEXT)

    @staticmethod
    def _section(parent: tk.Misc, title: str) -> tk.Label:
        label = tk.Label(
            parent,
            text=title,
            bg=panel_bg,
            fg=TEXT,
            font=(FONT, 13, "bold"),
            anchor="w",
        )
        label.pack(fill="x", padx=52, pady=(12, 7))
        return label

    def _settings_group(self, parent: tk.Misc, row_count: int) -> list[tk.Frame]:
        row_height = 68
        height = row_count * row_height
        group = tk.Canvas(
            parent,
            bg=panel_bg,
            height=height,
            highlightthickness=0,
            bd=0,
        )
        group.pack(fill="x", padx=52)
        background: list[int] = [_round_rect(
            group,
            1,
            1,
            300,
            height - 1,
            10,
            fill=panel_row_bg,
            outline=surface_edge,
            width=1,
        )]

        rows: list[tk.Frame] = []
        windows: list[int] = []
        for index in range(row_count):
            row = tk.Frame(group, bg=panel_row_bg, height=row_height)
            row.pack_propagate(False)
            rows.append(row)
            inset = 8 if index in (0, row_count - 1) else 1
            windows.append(
                group.create_window(
                    inset,
                    index * row_height + 1,
                    anchor="nw",
                    window=row,
                    width=280,
                    height=row_height - 1,
                )
            )

        separators: list[int] = []
        for index in range(1, row_count):
            separators.append(
                group.create_line(
                    8,
                    index * row_height,
                    300,
                    index * row_height,
                    fill=border,
                    width=1,
                )
            )

        highlight = group.create_line(
            16,
            2,
            284,
            2,
            fill=surface_highlight,
            width=1,
        )

        def resize(event: tk.Event) -> None:
            if event.width <= 1:
                return
            group.delete(background[0])
            background[0] = _round_rect(
                group,
                1,
                1,
                event.width - 1,
                height - 1,
                10,
                fill=panel_row_bg,
                outline=surface_edge,
                width=1,
            )
            group.tag_lower(background[0])
            for index, window in enumerate(windows):
                inset = 8 if index in (0, row_count - 1) else 1
                group.coords(window, inset, index * row_height + 1)
                group.itemconfigure(
                    window,
                    width=max(1, event.width - inset * 2),
                )
            for index, line in enumerate(separators, start=1):
                group.coords(
                    line,
                    8,
                    index * row_height,
                    event.width - 8,
                    index * row_height,
                )
            group.coords(highlight, 16, 2, max(16, event.width - 16), 2)

        group.bind("<Configure>", resize)
        return rows

    @staticmethod
    def _row(frame: tk.Frame, title: str, subtitle: str) -> tk.Frame:
        left = tk.Frame(frame, bg=panel_row_bg)
        left.pack(side="left", fill="both", expand=True, padx=14, pady=10)

        tk.Label(
            left,
            text=title,
            bg=panel_row_bg,
            fg=TEXT,
            font=(FONT, 10),
            anchor="w",
        ).pack(fill="x")

        subtitle_label = tk.Label(
            left,
            text=subtitle,
            bg=panel_row_bg,
            fg=SUBTEXT,
            font=(FONT, 9),
            anchor="w",
            justify="left",
            wraplength=390,
        )
        subtitle_label.pack(fill="x")

        frame._subtitle_label = subtitle_label  # type: ignore[attr-defined]
        return frame

    def _build_appearance_page(self, parent: tk.Frame) -> tk.Frame:
        from tkinter import colorchooser

        settings_frame = self.settings_frame
        assert settings_frame is not None
        page = tk.Frame(parent, bg=panel_bg)

        self._section(page, "Layout")
        rows = self._settings_group(page, 3)
        self._numeric_row(
            rows[0], "number_of_pictures", "Visible wallpapers",
            "Number of wallpaper positions shown in the carousel.", 3, 15, 1, 0,
        )
        self._numeric_row(
            rows[1], "spacing", "Spacing",
            "Distance between wallpaper previews.", 0, 50, 1, 0,
        )
        self._numeric_row(
            rows[2], "shear", "Shear",
            "Diagonal perspective applied to the previews.", 0.0, 1.0, 0.05, 2,
        )

        self._section(page, "Carousel scaling")
        rows = self._settings_group(page, 2)
        self._numeric_row(
            rows[0], "horizontal_scale", "Horizontal expansion",
            "Additional width applied to the selected wallpaper.", 1.0, 3.0, 0.05, 2,
        )
        self._numeric_row(
            rows[1], "vertical_scale", "Vertical expansion",
            "Additional height applied to the selected wallpaper.", 1.0, 3.0, 0.05, 2,
        )

        self._section(page, "Selected wallpaper")
        rows = self._settings_group(page, 1)
        color_row = self._row(
            rows[0],
            "Border color",
            "Color of the selected wallpaper border.",
        )
        color_button = tk.Canvas(
            color_row,
            width=34,
            height=34,
            bg=panel_row_bg,
            highlightthickness=0,
            bd=0,
            cursor="hand2",
        )
        color_button.pack(side="right", padx=14)

        color_patch = _round_rect(
            color_button,
            2,
            2,
            32,
            32,
            8,
            fill=self._draft["border_color"],
            outline="",
        )

        def choose_color(_event: tk.Event | None = None) -> None:
            _rgb, value = colorchooser.askcolor(
                color=self._draft["border_color"],
                parent=settings_frame,
                title="Border color",
            )
            if value:
                self._draft["border_color"] = value
                color_button.itemconfigure(color_patch, fill=value)

        color_button.bind("<Button-1>", choose_color)

        self._section(page, "Transparency")
        rows = self._settings_group(page, 2)
        self._numeric_row(
            rows[0], "filter_opacity", "Filter",
            "Controls the opacity of the wallpaper filter.", 0, 100, 5, 0,
        )
        self._numeric_row(
            rows[1], "settings_opacity", "Settings panel",
            "Controls the opacity of the settings panel.", 0, 100, 5, 0,
        )

        return page

    def _build_general_page(self, parent: tk.Frame) -> tk.Frame:
        page = tk.Frame(parent, bg=panel_bg)

        self._section(page, "Wallpaper")
        rows = self._settings_group(page, 2)
        path_row = self._row(
            rows[0],
            "Wallpaper directory",
            str(self._draft["wallpaper_path"]),
        )
        choose_button = tk.Button(
            path_row,
            text="Choose",
            command=lambda: self._choose_wallpaper_folder(path_row),
            bg=button_bg,
            fg=TEXT,
            activebackground=button_active_bg,
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            padx=14,
            pady=5,
            font=(FONT, 9),
            cursor="hand2",
        )
        choose_button.pack(side="right", padx=14)
        self._row(
            rows[1],
            "Wallpaper Engine",
            self.wallpaper_engine_status,
        )

        self._section(page, "Keyboard")
        rows = self._settings_group(page, 2)
        hotkey_row = self._row(
            rows[0],
            "Open picker",
            "Press Win and W to open the picker.",
        )
        hotkey_entry = tk.Entry(
            hotkey_row,
            bg=button_bg,
            fg=TEXT,
            insertbackground=TEXT,
            relief="flat",
            bd=0,
            width=16,
            font=(FONT, 10),
        )
        hotkey_entry.insert(0, self._draft["hotkey"])
        hotkey_entry.pack(side="right", padx=14)

        def update_hotkey(_event: tk.Event | None = None) -> None:
            self._draft["hotkey"] = hotkey_entry.get().strip().lower()

        hotkey_entry.bind("<FocusOut>", update_hotkey)
        hotkey_entry.bind("<KeyRelease>", update_hotkey)

        close_hotkey_row = self._row(
            rows[1],
            "Close picker",
            "Press Win and Q to close the picker.",
        )
        close_hotkey_entry = tk.Entry(
            close_hotkey_row,
            bg=button_bg,
            fg=TEXT,
            insertbackground=TEXT,
            relief="flat",
            bd=0,
            width=16,
            font=(FONT, 10),
        )
        close_hotkey_entry.insert(0, self._draft["close_hotkey"])
        close_hotkey_entry.pack(side="right", padx=14)

        def update_close_hotkey(_event: tk.Event | None = None) -> None:
            self._draft["close_hotkey"] = close_hotkey_entry.get().strip().lower()

        close_hotkey_entry.bind("<FocusOut>", update_close_hotkey)
        close_hotkey_entry.bind("<KeyRelease>", update_close_hotkey)

        self._section(page, "Wallpaper search")
        rows = self._settings_group(page, 5)
        search_row = self._row(
            rows[0],
            "Search assistant",
            "Choose which assistant plans remote wallpaper searches.",
        )
        provider_button = tk.Menubutton(
            search_row,
            text=(
                "Claude"
                if self._draft["search_provider"] == "claude"
                else "Codex"
            ),
            bg=button_bg,
            fg=TEXT,
            activebackground=button_active_bg,
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            padx=14,
            pady=5,
            font=(FONT, 9),
            cursor="hand2",
            direction="below",
        )
        provider_menu = tk.Menu(
            provider_button,
            tearoff=False,
            bg=button_bg,
            fg=TEXT,
            activebackground=button_active_bg,
            activeforeground=TEXT,
            relief="flat",
            bd=0,
        )

        def select_provider(provider: str) -> None:
            self._draft["search_provider"] = provider
            provider_button.configure(text=provider.capitalize())

        for provider in ("codex", "claude"):
            provider_menu.add_command(
                label=provider.capitalize(),
                command=lambda selected=provider: select_provider(selected),
            )
        provider_button.configure(menu=provider_menu)
        provider_button.pack(side="right", padx=14)

        def add_search_toggle(
            row_index: int,
            title: str,
            subtitle: str,
            config_key: str,
        ) -> None:
            toggle_row = self._row(
                rows[row_index],
                title,
                subtitle,
            )
            variable = tk.BooleanVar(
                value=bool(self._draft.get(config_key, True))
            )

            def update_toggle(*_args: object) -> None:
                self._draft[config_key] = bool(variable.get())

            variable.trace_add("write", update_toggle)
            toggle = tk.Checkbutton(
                toggle_row,
                text="",
                variable=variable,
                onvalue=True,
                offvalue=False,
                bg=panel_row_bg,
                activebackground=panel_row_bg,
                selectcolor=button_bg,
                highlightthickness=0,
                bd=0,
                relief="flat",
                cursor="hand2",
            )
            toggle.pack(side="right", padx=14)

        add_search_toggle(
            1,
            "Codex search",
            "Use Codex to plan and search remote wallpapers.",
            "codex_search_enabled",
        )
        add_search_toggle(
            2,
            "Claude search",
            "Use Claude to plan and search remote wallpapers.",
            "claude_search_enabled",
        )
        add_search_toggle(
            3,
            "Wallpaper Engine Workshop",
            "Search Steam Workshop for Wallpaper Engine wallpapers.",
            "wallpaper_engine_store_enabled",
        )
        add_search_toggle(
            4,
            "Moewalls",
            "Search and apply animated wallpapers through Wallpaper Engine.",
            "moewalls_search_enabled",
        )

        self._section(page, "Settings")
        rows = self._settings_group(page, 1)
        reset_row = self._row(
            rows[0],
            "Reset settings",
            "Restore all appearance settings to their default values.",
        )
        reset_button = tk.Button(
            reset_row,
            text="Reset",
            command=self._reset_appearance,
            bg=button_bg,
            fg=TEXT,
            activebackground=button_active_bg,
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            padx=14,
            pady=5,
            font=(FONT, 9),
            cursor="hand2",
        )
        reset_button.pack(side="right", padx=14)

        return page

    def _numeric_row(
        self,
        parent: tk.Frame,
        key: str,
        title: str,
        subtitle: str,
        minimum: float,
        maximum: float,
        step: float,
        digits: int,
    ) -> None:
        frame = parent
        self._row(frame, title, subtitle)

        control = tk.Frame(frame, bg=panel_row_bg)
        control.pack(side="right", padx=14)

        def format_value(value: float) -> str:
            return f"{value:.{digits}f}" if digits else str(int(value))

        value_label = tk.Label(
            control,
            text=format_value(self._draft[key]),
            bg=panel_row_bg,
            fg=TEXT,
            font=(FONT, 9),
            width=6,
            anchor="e",
        )
        value_label.pack(side="left", padx=(0, 8))

        def update(delta: float) -> None:
            current = float(self._draft[key])
            new_value = max(minimum, min(maximum, current + delta))
            self._draft[key] = new_value
            value_label.configure(text=format_value(new_value))
            if key == "filter_opacity" and self.filter_window is not None:
                _set_window_attribute(
                    self.filter_window,
                    "-alpha",
                    max(0.05, new_value / 100.0),
                )
            elif key == "settings_opacity" and self.settings_frame is not None:
                _set_window_attribute(
                    self.settings_frame,
                    "-alpha",
                    max(0.05, new_value / 100.0),
                )

        def step_button(symbol: str, delta: float) -> tk.Canvas:
            button = tk.Canvas(
                control,
                width=32,
                height=32,
                bg=panel_row_bg,
                highlightthickness=0,
                bd=0,
                cursor="hand2",
            )
            circle = button.create_oval(
                1,
                1,
                31,
                31,
                fill=button_bg,
            )
            button.create_text(
                16,
                16,
                text=symbol,
                fill=TEXT,
                font=(FONT, 12),
            )
            button.bind("<Enter>", lambda _event: button.itemconfigure(
                circle, fill=button_active_bg
            ))
            button.bind("<Leave>", lambda _event: button.itemconfigure(
                circle, fill=button_bg
            ))
            button.bind("<ButtonRelease-1>", lambda _event: update(delta))
            button.pack(side="left", padx=2)
            return button

        step_button("−", -step)
        step_button("+", step)

    def _choose_wallpaper_folder(self, row: tk.Misc) -> None:
        from tkinter import filedialog

        settings_frame = self.settings_frame
        assert settings_frame is not None
        folder = filedialog.askdirectory(
            parent=settings_frame,
            initialdir=self._draft["wallpaper_path"],
            title="Elegir carpeta de fondos de pantalla",
        )

        if folder:
            self._draft["wallpaper_path"] = folder

            label = getattr(row, "_subtitle_label", None)
            if label is not None:
                label.configure(text=folder)

    def _reset_appearance(self) -> None:
        active_page = getattr(self, "_active_settings_page", "general")
        defaults: dict[str, Any] = {
            "number_of_pictures": 7,
            "panel_height": 500,
            "spacing": 4.0,
            "shear": 0.3,
            "horizontal_scale": 1.6,
            "vertical_scale": 1.1,
            "border_color": "#4B4B50",
            "filter_opacity": 60,
            "settings_opacity": 88,
        }

        self._draft.update(defaults)
        self.filter_opacity = 60
        self.settings_opacity = 88
        assert self.filter_window is not None
        assert self.settings_frame is not None
        _set_window_attribute(self.filter_window, "-alpha", 0.60)
        _set_window_attribute(self.settings_frame, "-alpha", 0.88)
        self._build_settings_frame()
        self._show_settings_page(active_page)

    def _restart_hotkey_service(self) -> None:
        from tkinter import messagebox

        settings_frame = self.settings_frame
        assert settings_frame is not None
        try:
            from other.win.win import restart_daemon

            restart_daemon()
            messagebox.showinfo(
                "HyprQuickPaper",
                "El servicio del atajo global se reinició.",
                parent=settings_frame,
            )
        except Exception as exc:
            messagebox.showerror(
                "HyprQuickPaper",
                f"No se pudo reiniciar el servicio:\n{exc}",
                parent=settings_frame,
            )

    def hide_settings(self) -> None:
        if not self.settings_visible:
            return

        settings_frame = self.settings_frame
        assert settings_frame is not None
        from tkinter import messagebox
        from other.win.win import parse_hotkey, restart_daemon

        new_config = dict(self.config)
        new_config.update(
            {
                "number_of_pictures": int(self._draft["number_of_pictures"]),
                "panel_height": float(self._draft["panel_height"]),
                "spacing": float(self._draft["spacing"]),
                "shear": abs(float(self._draft["shear"])),
                "horizontal_scale": float(self._draft["horizontal_scale"]),
                "vertical_scale": float(self._draft["vertical_scale"]),
                "border_color": self._draft["border_color"],
                "wallpaper_path": self._draft["wallpaper_path"],
                "hotkey": self._draft["hotkey"],
                "close_hotkey": self._draft["close_hotkey"],
                "wallpaper_style": self._draft["wallpaper_style"],
                "search_provider": self._draft["search_provider"],
                "codex_search_enabled": bool(
                    self._draft["codex_search_enabled"]
                ),
                "claude_search_enabled": bool(
                    self._draft["claude_search_enabled"]
                ),
                "wallpaper_engine_store_enabled": bool(
                    self._draft["wallpaper_engine_store_enabled"]
                ),
                "moewalls_search_enabled": bool(
                    self._draft["moewalls_search_enabled"]
                ),
                "filter_opacity": int(self._draft["filter_opacity"]),
                "settings_opacity": int(self._draft["settings_opacity"]),
            }
        )

        try:
            parse_hotkey(new_config["hotkey"])
            parse_hotkey(new_config["close_hotkey"])
        except ValueError as exc:
            messagebox.showerror(
                "HyprQuickPaper",
                f"Atajo no válido: {exc}",
                parent=settings_frame,
            )
            return

        old_path = str(self.wallpaper_dir)
        old_hotkey = self.config.get("hotkey", "win+w")
        old_close_hotkey = self.config.get("close_hotkey", "win+q")

        self.config = new_config
        save_config(self.config)

        self.count_visible = max(1, int(new_config["number_of_pictures"]))
        self.panel_height = float(new_config["panel_height"])
        self.spacing = float(new_config["spacing"])
        self.shear_abs = abs(float(new_config["shear"]))
        self.horizontal_scale = float(new_config["horizontal_scale"])
        self.vertical_scale = float(new_config["vertical_scale"])
        self.horizontal_expand = self.horizontal_scale - 1.0
        self.vertical_expand = self.vertical_scale - 1.0
        self.border_color = self._safe_color(
            new_config["border_color"], "#4B4B50"
        )
        self.filter_opacity = max(0, min(100, int(new_config["filter_opacity"])))
        self.settings_opacity = max(
            0, min(100, int(new_config["settings_opacity"]))
        )
        if self.filter_window is not None:
            _set_window_attribute(
                self.filter_window,
                "-alpha",
                max(0.05, self.filter_opacity / 100.0),
            )

        self.settings_visible = False

        try:
            self.root.unbind_all("<MouseWheel>")
        except Exception:
            pass

        self._settings_canvas = None
        self._settings_inner = None

        if self.settings_frame is not None:
            self.settings_frame.destroy()
            self.settings_frame = None

        self.apply_window_geometry()
        self.root.update_idletasks()
        self.recalc_layout()
        self._base_cache.clear()
        self._base_order.clear()

        if new_config["wallpaper_path"] != old_path:
            self.wallpaper_dir = Path(new_config["wallpaper_path"]).expanduser()
            self.refresh_wallpapers(initial=True)
            self.start_cache_worker()
        else:
            self._apply_filter(reset=False)

        if (
            new_config["hotkey"] != old_hotkey
            or new_config["close_hotkey"] != old_close_hotkey
        ):
            try:
                restart_daemon()
            except Exception:
                log(traceback.format_exc())

        self.draw_bar()
        self.draw_tiles()
        self._selection_changed()

        self.canvas.focus_set()
        if self.filter_window is not None:
            _lift_window(self.filter_window)

    def _poll_toggle_event(self) -> None:
        self._toggle_poll_job = None
        if self._closing:
            return

        from other.win.win import consume_picker_activation, consume_picker_toggle

        if consume_picker_toggle():
            self.quit()
            return

        if consume_picker_activation():
            self._initial_focus(force=True)

        self._toggle_poll_job = self.root.after(100, self._poll_toggle_event)

    def quit(self) -> None:
        if self._closing:
            return

        self._closing = True
        self._cache_token += 1
        self._remote_search_token += 1
        self.stop_animation()

        if self._native_search_bar is not None:
            self._native_search_bar.destroy()
            self._native_search_bar = None
            self._native_search_active = False

        if self._toggle_poll_job is not None:
            try:
                self.root.after_cancel(self._toggle_poll_job)
            except Exception:
                pass
            self._toggle_poll_job = None

        if self._preview_poll_job is not None:
            try:
                self.root.after_cancel(self._preview_poll_job)
            except Exception:
                pass
            self._preview_poll_job = None

        if self._remote_poll_job is not None:
            try:
                self.root.after_cancel(self._remote_poll_job)
            except Exception:
                pass
            self._remote_poll_job = None

        if self._window_icon_handles is not None:
            try:
                from ui.window_icon import destroy_hicons

                destroy_hicons(self._window_icon_handles)
            except Exception as exc:
                log(f"Could not release the window icon: {exc}")
            self._window_icon_handles = None

        try:
            self.root.destroy()
        except Exception:
            pass


def _desktop_context_menu_main(action: str) -> int:
    from other.win.win import (
        desktop_context_menu_status,
        install_desktop_context_menu_entry,
        install_personalize_override,
        uninstall_desktop_context_menu,
    )

    try:
        if action == "install":
            install_personalize_override()
            print("Override de 'Personalizar' instalado para el usuario actual.")
        elif action == "add-entry":
            install_desktop_context_menu_entry()
            print("Entrada de HyprQuickPaper añadida al menú del escritorio.")
        elif action == "uninstall":
            removed = uninstall_desktop_context_menu()
            print("Entradas administradas eliminadas:" if removed else "No había entradas que eliminar.")
            for path in removed:
                print(f"  HKCU\\{path}")
        elif action != "status":
            print(
                "Uso: app.py --desktop-menu "
                "{install|add-entry|uninstall|status}",
                file=sys.stderr,
            )
            return 2

        for name, value in desktop_context_menu_status().items():
            print(f"{name}: {value}")
    except OSError as exc:
        print(f"Error de registro: {exc}", file=sys.stderr)
        return 1

    return 0


HOOK_PORT = 47824


class _CodexHookHandler(http.server.BaseHTTPRequestHandler):
    server_version = "HyprQuickPaperHook/1.0"

    def do_POST(self) -> None:
        if self.path != "/event":
            self.send_error(404)
            return
        if self.headers.get("Origin"):
            self.send_error(403)
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0"))
            if content_length < 1 or content_length > 4096:
                self.send_error(413)
                return
            payload_raw: object = json.loads(
                self.rfile.read(content_length).decode("utf-8")
            )
            if not isinstance(payload_raw, dict):
                raise ValueError("El evento debe ser un objeto JSON.")
            payload: dict[str, object] = cast(
                dict[str, object],
                payload_raw,
            )
            event_name_value: object = payload.get("hook_event_name")
            if (
                not isinstance(event_name_value, str)
                or re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", event_name_value)
                is None
            ):
                raise ValueError("El nombre del evento no es válido.")
            event_name: str = event_name_value
        except (json.JSONDecodeError, ValueError):
            self.send_error(400)
            return

        log(f"Codex hook event: {event_name}")
        body = json.dumps({"ok": True}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path != "/health":
            self.send_error(404)
            return
        body = json.dumps({"ok": True, "name": "HyprQuickPaper"}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        return


def _start_codex_hook_bridge() -> http.server.ThreadingHTTPServer | None:
    try:
        server = http.server.ThreadingHTTPServer(
            ("127.0.0.1", HOOK_PORT),
            _CodexHookHandler,
        )
        threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.2},
            daemon=True,
            name="hqp-codex-hook",
        ).start()
        return server
    except OSError as exc:
        log(f"Codex hook bridge could not start: {exc}")
        return None


def main() -> int:
    if "--desktop-menu" in sys.argv:
        option_index = sys.argv.index("--desktop-menu")
        if option_index + 1 >= len(sys.argv):
            print(
                "Uso: app.py --desktop-menu "
                "{install|add-entry|uninstall|status}",
                file=sys.stderr,
            )
            return 2
        return _desktop_context_menu_main(sys.argv[option_index + 1])

    if "--daemon" in sys.argv:
        from other.win.win import daemon_main

        return daemon_main()

    _enable_dpi_awareness()
    from ui.window_icon import set_process_app_id

    set_process_app_id("HyprQuickPaper")

    if Image is None:
        from other.win.win import message_box

        message_box(
            "Falta la librería Pillow.\n\n"
            "Instálala con:\n"
            "    pip install pillow\n\n"
            "o vuelve a ejecutar install.bat.",
            "HyprQuickPaper",
        )
        return 1

    if not CONFIG_FILE.exists():
        save_config(load_config())

    from other.win.win import single_instance_picker

    if single_instance_picker() is None:
        return 0

    focus_on_open = "--no-focus" not in sys.argv

    sys.excepthook = _report_exception

    _hook_server = _start_codex_hook_bridge()

    root = tk.Tk()
    root.report_callback_exception = _report_exception

    Picker(root, focus_on_open=focus_on_open)
    root.mainloop()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
