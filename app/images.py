"""Photo preparation: decode, fix orientation, shrink to at most 800 px, re-encode."""

import io

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_SIDE = 800
JPEG_QUALITY = 85
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP", "MPO"}


class InvalidImage(ValueError):
    pass


def prepare_upload(data: bytes) -> bytes:
    """Return the photo as a JPEG no larger than MAX_SIDE on either side.

    Re-encoding also strips EXIF metadata such as GPS coordinates.
    """
    try:
        with Image.open(io.BytesIO(data)) as img:
            if img.format not in ALLOWED_FORMATS:
                raise InvalidImage("Upload a JPEG, PNG or WebP photo.")
            img = ImageOps.exif_transpose(img)
            img.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
            if img.mode in ("RGBA", "LA", "P"):
                img = img.convert("RGBA")
                background = Image.new("RGB", img.size, (255, 255, 255))
                background.paste(img, mask=img.getchannel("A"))
                img = background
            elif img.mode != "RGB":
                img = img.convert("RGB")
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=JPEG_QUALITY, optimize=True)
            return out.getvalue()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as exc:
        raise InvalidImage("That file is not a photo we can read.") from exc


def media_type(data: bytes) -> str:
    if data.startswith(b"\x89PNG"):
        return "image/png"
    return "image/jpeg"
