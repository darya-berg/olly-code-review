from __future__ import annotations

from io import BytesIO
from pathlib import Path
from threading import Lock
from urllib.parse import urlparse

import warnings

from olly.safe_media import MAX_IMAGE_PIXELS, public_photo_url, read_local_image, read_public_image

from olly.models import Listing


_MEDIA_BUILD_LOCK = Lock()


def build_listing_photo_payload(listing: Listing) -> str | bytes | None:
    # The bot can process several users at once. Bound decoded-image memory per process.
    with _MEDIA_BUILD_LOCK:
        return _build_listing_photo_payload(listing)


def _build_listing_photo_payload(listing: Listing) -> str | bytes | None:
    photo_urls = _collect_photo_urls(listing)
    if not photo_urls:
        return None

    if len(photo_urls) == 1:
        return _build_single_photo_payload(photo_urls[0])

    collage = _build_collage(photo_urls[:4])
    return collage or _build_single_photo_payload(photo_urls[0])


def _collect_photo_urls(listing: Listing) -> list[str]:
    urls: list[str] = []
    for url in [listing.photo_url, *listing.photo_urls]:
        if url and not _is_card_screenshot(url) and url not in urls:
            urls.append(url)
    return urls


def _is_card_screenshot(value: str) -> bool:
    path = urlparse(value).path if _is_web_url(value) else value
    return Path(path).name.endswith("_card.png")


def _build_collage(photo_urls: list[str]) -> bytes | None:
    try:
        from PIL import Image
    except ImportError:
        return None

    images: list[Image.Image] = []
    for url in photo_urls:
        image = _load_image(url)
        if image is not None:
            images.append(image)

    if len(images) < 2:
        return None

    canvas_size = 1200
    gap = 8
    tile_size = (canvas_size - gap) // 2
    canvas = Image.new("RGB", (canvas_size, canvas_size), "white")

    positions = [
        (0, 0),
        (tile_size + gap, 0),
        (0, tile_size + gap),
        (tile_size + gap, tile_size + gap),
    ]

    for image, position in zip(images[:4], positions):
        canvas.paste(_cover_resize(image, tile_size, tile_size), position)

    output = BytesIO()
    canvas.save(output, format="JPEG", quality=88, optimize=True)
    return output.getvalue()


def _cover_resize(image, width: int, height: int):
    from PIL import ImageOps
    # Crop before resizing so extreme aspect ratios cannot allocate a huge intermediate image.
    return ImageOps.fit(image, (width, height))


def _build_single_photo_payload(photo_url: str) -> str | bytes | None:
    # A lone public URL is fetched by Telegram, not by this server.
    if _is_web_url(photo_url):
        return photo_url if public_photo_url(photo_url) else None
    image = _load_image(photo_url)
    if image is None:
        return None
    output = BytesIO()
    image.save(output, format="JPEG", quality=88)
    return output.getvalue()


def _load_image(photo_url: str):
    try:
        from PIL import Image
        data = read_public_image(photo_url) if _is_web_url(photo_url) else read_local_image(photo_url)
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data), formats=["JPEG", "PNG", "WEBP"]) as image:
                if image.width * image.height > MAX_IMAGE_PIXELS:
                    return None
                return image.convert("RGB")
    except Exception:
        return None


def _is_web_url(value: str) -> bool:
    return urlparse(value).scheme in {"http", "https"}
