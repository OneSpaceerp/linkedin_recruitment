"""Posting helpers that need no frappe: image checks, image uploads and the token-refresh rule.

Images API (Marketing 202611): POST /rest/images?action=initializeUpload with the post author as
owner, PUT the bytes to the returned uploadUrl, then use the returned urn:li:image in the post.
JPG, PNG and GIF are accepted, below 36,152,320 pixels, and GIFs up to 250 frames.
"""

import io
import time
from datetime import timedelta

from .client import LinkedInAPIError

MAX_PIXELS = 36_152_320
MAX_GIF_FRAMES = 250
FORMATS = {"JPEG": "image/jpeg", "PNG": "image/png", "GIF": "image/gif"}
REFRESH_WINDOW = timedelta(days=1)


class ImageError(Exception):
    """An image cannot be posted. ``index`` is its 1-based row; the message is for people."""

    def __init__(self, index, name, message):
        self.index, self.name = index, name
        super().__init__(f"Image {index} ({name}): {message}")


def inspect_image(content):
    """(content_type, width, height, frames) for JPG/PNG/GIF bytes; raises ValueError otherwise."""
    if not content:
        raise ValueError("the file is empty")
    from PIL import Image  # Pillow ships with Frappe

    try:
        with Image.open(io.BytesIO(content)) as image:
            fmt = (image.format or "").upper()
            width, height = image.size
            frames = getattr(image, "n_frames", 1)
    except Exception as e:
        raise ValueError("the file is not a readable image") from e
    if fmt not in FORMATS:
        raise ValueError(f"{fmt or 'this format'} is not accepted; use JPG, PNG or GIF")
    if width * height >= MAX_PIXELS:
        raise ValueError(f"{width}x{height} is too large; LinkedIn accepts fewer than {MAX_PIXELS:,} pixels")
    if fmt == "GIF" and frames > MAX_GIF_FRAMES:
        raise ValueError(f"the GIF has {frames} frames; LinkedIn accepts at most {MAX_GIF_FRAMES}")
    return FORMATS[fmt], width, height, frames


def upload_images(client, token, owner, images, reference=None, wait_until_available=False, timeout=15,
                  sleep=time.sleep, clock=time.monotonic):
    """Upload every image before anything is posted. Returns [{'id', 'alt_text'}] in order.

    ``images`` are dicts with name, content (bytes) and alt_text. All images are checked first, so
    a bad file fails before any upload. The first LinkedIn error stops the run with ImageError.
    With ``wait_until_available`` (a token that can read images: organization accounts) each image
    is polled until LinkedIn reports AVAILABLE, for up to ``timeout`` seconds in all.
    """
    checked = []
    for index, image in enumerate(images, start=1):
        try:
            content_type = inspect_image(image.get("content"))[0]
        except ValueError as e:
            raise ImageError(index, image.get("name") or "?", str(e)) from e
        checked.append((index, image, content_type))

    uploaded = []
    for index, image, content_type in checked:
        name = image.get("name") or "?"
        try:
            upload_url, urn = client.initialize_image_upload(token, owner, reference=reference)
            client.upload_image(upload_url, token, image["content"], file_name=name, content_type=content_type,
                                reference=reference)
        except LinkedInAPIError as e:
            raise ImageError(index, name, f"LinkedIn did not accept the upload: {e}") from e
        uploaded.append({"id": urn, "alt_text": (image.get("alt_text") or "").strip(), "index": index, "name": name})

    if wait_until_available:
        deadline = clock() + timeout
        for item in uploaded:
            while True:
                try:
                    status = client.image_status(token, item["id"], reference=reference)
                except LinkedInAPIError:
                    break  # cannot read the status: let the post call decide
                if status == "AVAILABLE":
                    break
                if status == "PROCESSING_FAILED":
                    raise ImageError(item["index"], item["name"], "LinkedIn could not process the image")
                if clock() >= deadline:
                    break  # still processing; LinkedIn usually accepts the URN regardless
                sleep(1.5)
    return [{"id": i["id"], "alt_text": i["alt_text"]} for i in uploaded]


def token_action(expires_at, now, has_refresh_token, window=REFRESH_WINDOW):
    """What to do with a member token before a call: 'ok', 'refresh' or 'expired'.

    Refresh when it expires within ``window`` and a refresh token exists. Without one, a token
    that has not yet expired is still used; only an expired token is 'expired'."""
    if not expires_at or expires_at - now > window:
        return "ok"
    if has_refresh_token:
        return "refresh"
    return "ok" if expires_at > now else "expired"
