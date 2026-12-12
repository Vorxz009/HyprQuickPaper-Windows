"""Color classification (ported from the original wallpaper/color.py)."""

from functools import lru_cache
from colorsys import rgb_to_hsv
from PIL import Image

from other.common import COLOR_ORDER, COLOR_VALUES


_LAB_DELTA = 6 / 29
_LAB_DELTA_CUBED = _LAB_DELTA ** 3
_LAB_SLOPE = 1 / (3 * _LAB_DELTA ** 2)
_LAB_OFFSET = 4 / 29
_WHITE_X = 0.95047
_WHITE_Z = 1.08883

_GRAY_CHROMA_LIMITS: tuple[tuple[float, float], ...] = (
    (15.0, 4.0 * 4.0),
    (30.0, 6.0 * 6.0),
    (70.0, 9.0 * 9.0),
    (float("inf"), 11.0 * 11.0),
)


def _clamp_channel(value: float) -> int:
    return max(0, min(255, int(value)))


def rgb_to_hex(red: int, green: int, blue: int) -> str:
    return (
        f"#{_clamp_channel(red):02X}"
        f"{_clamp_channel(green):02X}"
        f"{_clamp_channel(blue):02X}"
    )


def srgb_to_linear(value: float) -> float:
    value /= 255.0

    if value <= 0.04045:
        return value / 12.92

    return ((value + 0.055) / 1.055) ** 2.4


def _lab_f(value: float) -> float:
    if value > _LAB_DELTA_CUBED:
        return value ** (1 / 3)
    return value * _LAB_SLOPE + _LAB_OFFSET


def rgb_to_lab(red: float, green: float, blue: float) -> tuple[float, float, float]:
    red = srgb_to_linear(red)
    green = srgb_to_linear(green)
    blue = srgb_to_linear(blue)

    x = (red * 0.4124564 + green * 0.3575761 + blue * 0.1804375) / _WHITE_X
    y = red * 0.2126729 + green * 0.7151522 + blue * 0.0721750
    z = (red * 0.0193339 + green * 0.1191920 + blue * 0.9503041) / _WHITE_Z

    fx = _lab_f(x)
    fy = _lab_f(y)
    fz = _lab_f(z)

    return (116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz))


def _hex_to_rgb(value: str) -> tuple[int, int, int]:
    digits = value.strip().removeprefix("#")

    if len(digits) == 3:
        digits = "".join(character * 2 for character in digits)
    if len(digits) != 6:
        raise ValueError(f"Invalid hex color: {value!r}")

    return (int(digits[0:2], 16), int(digits[2:4], 16), int(digits[4:6], 16))


_GROUP_LAB: dict[str, tuple[float, float, float]] = {
    name: rgb_to_lab(*_hex_to_rgb(COLOR_VALUES[name]))
    for name in COLOR_ORDER
}

_CHROMATIC_GROUPS: tuple[tuple[str, tuple[float, float, float]], ...] = tuple(
    (name, _GROUP_LAB[name]) for name in COLOR_ORDER if name != "gray"
)


def _is_gray(lightness: float, chroma_squared: float) -> bool:
    for lightness_limit, chroma_limit_squared in _GRAY_CHROMA_LIMITS:
        if lightness < lightness_limit:
            return chroma_squared < chroma_limit_squared
    return False


@lru_cache(maxsize=65536)
def classify_rgb(red: int, green: int, blue: int) -> str | None:
    lightness, a, b = rgb_to_lab(red, green, blue)

    if _is_gray(lightness, a * a + b * b):
        return "gray"

    hue, saturation, value = rgb_to_hsv(
        red / 255.0,
        green / 255.0,
        blue / 255.0,
    )
    hue_degrees = hue * 360.0

    if saturation >= 0.12 and value >= 0.08:
        if hue_degrees < 15.0 or hue_degrees >= 345.0:
            return "red"
        if hue_degrees < 35.0:
            return "orange"
        if hue_degrees < 65.0:
            return "yellow"
        if hue_degrees < 165.0:
            return "green"
        if hue_degrees < 205.0:
            return "cyan"
        if hue_degrees < 250.0:
            return "blue"
        if hue_degrees < 285.0:
            return "purple"
        return "pink"

    best_group = None
    best_distance = float("inf")

    for name, (group_l, group_a, group_b) in _CHROMATIC_GROUPS:
        dl = lightness - group_l
        da = a - group_a
        db = b - group_b
        distance = dl * dl + da * da + db * db

        if distance < best_distance:
            best_distance = distance
            best_group = name

    return best_group


def dominant_rgb(image: Image.Image) -> tuple[int, int, int]:
    if image.width <= 0 or image.height <= 0:
        return 0, 0, 0

    sample = image.convert("RGB")
    sample.thumbnail((192, 192), Image.Resampling.LANCZOS)
    quantized = sample.quantize(
        colors=12,
        method=Image.Quantize.MEDIANCUT,
        dither=Image.Dither.NONE,
    )
    palette = quantized.getpalette()
    histogram = quantized.histogram()

    if palette is None:
        return 0, 0, 0

    candidates: list[tuple[float, int, int, int]] = []
    total_pixels = sum(histogram)

    for index, count in enumerate(histogram):
        if count <= 0:
            continue
        offset = index * 3
        if offset + 2 >= len(palette):
            continue
        red = palette[offset]
        green = palette[offset + 1]
        blue = palette[offset + 2]
        _lab_lightness, lab_a, lab_b = rgb_to_lab(red, green, blue)
        chroma = (lab_a * lab_a + lab_b * lab_b) ** 0.5
        proportion = count / total_pixels
        neutral = classify_rgb(red, green, blue) == "gray"

        if neutral:
            score = proportion * 0.65
        else:
            score = proportion * (0.90 + min(chroma / 60.0, 0.25))

        candidates.append((score, red, green, blue))

    if not candidates:
        return 0, 0, 0

    _score, red, green, blue = max(candidates, key=lambda item: item[0])
    return red, green, blue
