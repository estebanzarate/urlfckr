"""Classification and metadata of images and PDF documents."""

from __future__ import annotations

import hashlib
import io
from pathlib import PurePosixPath
from urllib.parse import urlsplit

from PIL import ExifTags, Image
from pypdf import PdfReader

IMAGE_EXTENSIONS = frozenset({
    ".avif", ".bmp", ".gif", ".ico", ".jpeg", ".jpg", ".png", ".svg", ".tif", ".tiff", ".webp",
})
MAX_VALUE_LENGTH = 500
EXIF_IFD, GPS_IFD = 0x8769, 0x8825
USER_COMMENT = 0x9286
WINDOWS_TAGS = range(0x9C9B, 0x9CA0)


def classify(url: str, content_type: str = "") -> str:
    """Return 'pdf', 'image' or an empty string for a URL."""
    suffix = PurePosixPath(urlsplit(url).path).suffix.lower()
    if content_type.startswith("application/pdf") or suffix == ".pdf":
        return "pdf"
    if content_type.startswith("image/") or suffix in IMAGE_EXTENSIONS:
        return "image"
    return ""


def _text(value: object) -> str:
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    return str(value).replace("\x00", "")[:MAX_VALUE_LENGTH]


def _exif_text(tag: int, value: object) -> str:
    if tag == USER_COMMENT and isinstance(value, bytes):
        encoding = "utf-16" if value.startswith(b"UNICODE") else "utf-8"
        value = value[8:].decode(encoding, errors="replace")
    elif tag in WINDOWS_TAGS and isinstance(value, (bytes, tuple)):
        value = bytes(value).decode("utf-16-le", errors="replace")
    return _text(value).strip()


def _coordinates(gps: dict) -> str:
    """Return 'latitude,longitude' in decimal degrees, or an empty string."""
    try:
        latitude, longitude = (
            sum(float(part) / 60 ** index for index, part in enumerate(gps[tag])) for tag in (2, 4)
        )
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return ""
    latitude *= -1 if str(gps.get(1, "")).upper().startswith("S") else 1
    longitude *= -1 if str(gps.get(3, "")).upper().startswith("W") else 1
    if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
        return ""
    return f"{latitude:.6f},{longitude:.6f}"


def _pdf_metadata(data: bytes) -> dict[str, str]:
    reader = PdfReader(io.BytesIO(data), strict=False)
    found = {"Format": _text(reader.pdf_header)}
    if reader.is_encrypted:
        found["Encrypted"] = "yes"
        reader.decrypt("")
    found["Pages"] = str(len(reader.pages))
    for key, value in (reader.metadata or {}).items():
        found[key.lstrip("/")] = _text(value)
    return found


def _image_metadata(data: bytes) -> dict[str, str]:
    with Image.open(io.BytesIO(data)) as image:
        found = {"Format": str(image.format), "Dimensions": f"{image.width} x {image.height}", "Mode": image.mode}
        for key, value in image.info.items():
            if isinstance(value, str) or key == "comment":
                found[str(key)] = _text(value)
        exif = image.getexif()
        sections = (
            (exif, ExifTags.TAGS),
            (exif.get_ifd(EXIF_IFD), ExifTags.TAGS),
            (exif.get_ifd(GPS_IFD), ExifTags.GPSTAGS),
        )
        for values, names in sections:
            for tag, value in values.items():
                if tag not in (EXIF_IFD, GPS_IFD):
                    found[names.get(tag, f"Tag {tag}")] = _exif_text(tag, value)
        if location := _coordinates(exif.get_ifd(GPS_IFD)):
            found["Location"] = location
    return found


def extract_metadata(data: bytes) -> dict[str, str]:
    """Return the metadata of a PDF or image held in memory."""
    found = {"Size": f"{len(data):,} bytes", "SHA-256": hashlib.sha256(data).hexdigest()}
    try:
        found |= _pdf_metadata(data) if data.startswith(b"%PDF-") else _image_metadata(data)
    except Exception as error:
        found["Note"] = f"No embedded metadata could be read ({type(error).__name__})"
    return found
