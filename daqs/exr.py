"""PFM I/O plus display-referred exports (PNG / optional EXR).

Why PFM for chunk state: pbrt's default EXR output is **half** float
(``Film "rgb" "savefp16" true`` is the default), which is lossy for
accumulation and makes bit-exact tests impossible.  PFM is 32-bit float,
needs no third-party reader, and pbrt writes it directly via
``--outfile x.pfm``.

PFM stores scanlines bottom-to-top.  Everything in this module is top-down
(the numpy convention); the flip happens exactly once, here.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import numpy as np

Header = tuple[int, int, int, float, int]  # channels, width, height, scale, offset

_HEADER_RE = re.compile(rb"^(P[Ff])\s+(\d+)\s+(\d+)\s+([-+0-9.eE]+)\s")


class PfmError(ValueError):
    """Malformed or truncated PFM data."""


def parse_header(data: bytes) -> Header:
    match = _HEADER_RE.match(data)
    if not match:
        raise PfmError("not a PFM file (bad magic or header)")
    magic, width, height, scale = match.groups()
    channels = 3 if magic == b"PF" else 1
    w, h = int(width), int(height)
    if w <= 0 or h <= 0:
        raise PfmError(f"invalid PFM dimensions {w}x{h}")
    return channels, w, h, float(scale), match.end()


def read_pfm_bytes(data: bytes) -> np.ndarray:
    """Decode PFM bytes into a top-down ``(h, w, c)`` float32 array."""
    channels, width, height, scale, offset = parse_header(data)
    count = width * height * channels
    end = offset + 4 * count
    if len(data) < end:
        raise PfmError(
            f"truncated PFM: expected {end} bytes, got {len(data)} "
            f"({width}x{height}x{channels})"
        )
    dtype = "<f4" if scale < 0 else ">f4"
    flat = np.frombuffer(data, dtype=dtype, count=count, offset=offset)
    image = flat.reshape(height, width, channels)[::-1]
    if abs(scale) != 1.0:
        image = image * np.float32(abs(scale))
    return np.ascontiguousarray(image, dtype=np.float32)


def pfm_size(data: bytes) -> tuple[int, int]:
    _, width, height, _, _ = parse_header(data)
    return width, height


def write_pfm_bytes(image: np.ndarray) -> bytes:
    """Encode a top-down ``(h, w, 3)`` (or ``(h, w)``) image as PFM bytes."""
    array = np.asarray(image)
    if array.ndim == 2:
        array = array[:, :, None]
    if array.ndim != 3 or array.shape[2] not in (1, 3):
        raise PfmError(f"PFM expects 1 or 3 channels, got shape {array.shape}")
    height, width, channels = array.shape
    magic = "PF" if channels == 3 else "Pf"
    header = f"{magic}\n{width} {height}\n-1.000000\n".encode("ascii")
    rows = np.ascontiguousarray(array[::-1], dtype="<f4").tobytes()
    return header + rows


def read_pfm(path: str | os.PathLike[str]) -> np.ndarray:
    return read_pfm_bytes(Path(path).read_bytes())


def write_pfm(path: str | os.PathLike[str], image: np.ndarray) -> None:
    Path(path).write_bytes(write_pfm_bytes(image))


# ---------------------------------------------------------------------------
# Display / deliverables
# ---------------------------------------------------------------------------

def luminance(image: np.ndarray) -> np.ndarray:
    return (
        0.2126 * image[..., 0]
        + 0.7152 * image[..., 1]
        + 0.0722 * image[..., 2]
    )


def suggest_exposure(image: np.ndarray, percentile: float = 99.5) -> float:
    """Pick an exposure that keeps the bright end of the frame in range."""
    values = luminance(np.clip(image, 0, None))
    high = float(np.percentile(values, percentile))
    if not np.isfinite(high) or high <= 1e-8:
        return 1.0
    return 0.75 / high


def tonemap(
    image: np.ndarray,
    exposure: float | None = None,
    method: str = "aces",
) -> np.ndarray:
    """Linear RGB -> display-referred sRGB in [0, 1]."""
    rgb = np.clip(np.asarray(image, dtype=np.float64), 0.0, None)
    if exposure is None:
        exposure = suggest_exposure(rgb)
    x = rgb * exposure
    if method == "aces":
        y = (x * (2.51 * x + 0.03)) / (x * (2.43 * x + 0.59) + 0.14)
    elif method == "reinhard":
        y = x / (1.0 + x)
    elif method == "none":
        y = x
    else:
        raise ValueError(f"unknown tonemap method {method!r}")
    y = np.clip(y, 0.0, 1.0)
    return np.where(y <= 0.0031308, 12.92 * y, 1.055 * np.power(y, 1 / 2.4) - 0.055)


def save_png(
    path: str | os.PathLike[str],
    image: np.ndarray,
    exposure: float | None = None,
    method: str = "aces",
) -> float:
    """Write an 8-bit sRGB PNG.  Returns the exposure used."""
    from PIL import Image

    if exposure is None:
        exposure = suggest_exposure(image)
    srgb = tonemap(image, exposure=exposure, method=method)
    data = np.clip(np.round(srgb * 255.0), 0, 255).astype(np.uint8)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(data, mode="RGB").save(path)
    return exposure


def save_exr(path: str | os.PathLike[str], image: np.ndarray) -> bool:
    """Write a 32-bit float EXR if OpenImageIO is importable.  Else False."""
    try:
        import OpenImageIO as oiio  # type: ignore
    except ImportError:
        return False
    array = np.ascontiguousarray(np.asarray(image, dtype=np.float32))
    height, width = array.shape[:2]
    spec = oiio.ImageSpec(width, height, array.shape[2], oiio.FLOAT)
    out = oiio.ImageOutput.create(str(path))
    if out is None:
        return False
    out.open(str(path), spec)
    out.write_image(array)
    out.close()
    return True


def rmse(a: np.ndarray, b: np.ndarray) -> float:
    diff = np.asarray(a, dtype=np.float64) - np.asarray(b, dtype=np.float64)
    return float(np.sqrt(np.mean(diff * diff)))


def psnr(a: np.ndarray, b: np.ndarray, peak: float | None = None) -> float:
    error = rmse(a, b)
    if error == 0.0:
        return float("inf")
    if peak is None:
        peak = float(np.max(np.asarray(b, dtype=np.float64)))
        peak = max(peak, 1e-6)
    return float(20.0 * np.log10(peak / error))
