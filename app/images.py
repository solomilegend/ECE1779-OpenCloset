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


# --- Outfit collage (Discord DMs) -----------------------------------------------------------

TILE = 360          # px, square area per item photo
LABEL_H = 44        # px, caption strip under each photo
GAP = 16            # px, padding around and between tiles
BACKGROUND = (244, 244, 241)


def _fit_text(draw, text: str, font, width: int) -> str:
    if draw.textlength(text, font=font) <= width:
        return text
    while text and draw.textlength(text + "…", font=font) > width:
        text = text[:-1]
    return text + "…"


def outfit_collage(tiles: list[tuple[bytes, str]]) -> bytes:
    """Side-by-side JPEG of the outfit's photos with a caption under each.

    tiles: (image bytes, caption) per item, in display order. Transparent cutouts are
    flattened onto the light background. JPEG keeps a 4-item outfit around 100-200 KB.
    """
    from PIL import ImageDraw, ImageFont

    width = GAP + len(tiles) * (TILE + GAP)
    height = GAP + TILE + LABEL_H + GAP
    canvas = Image.new("RGB", (width, height), BACKGROUND)
    draw = ImageDraw.Draw(canvas)
    font = ImageFont.load_default(size=22)
    for index, (data, caption) in enumerate(tiles):
        left = GAP + index * (TILE + GAP)
        with Image.open(io.BytesIO(data)) as photo:
            photo = ImageOps.exif_transpose(photo).convert("RGBA")
            photo.thumbnail((TILE, TILE), Image.Resampling.LANCZOS)
            x = left + (TILE - photo.width) // 2
            y = GAP + (TILE - photo.height) // 2
            canvas.paste(photo, (x, y), photo)
        text = _fit_text(draw, caption, font, TILE)
        text_x = left + (TILE - draw.textlength(text, font=font)) / 2
        draw.text((text_x, GAP + TILE + 10), text, fill=(40, 40, 45), font=font)
    out = io.BytesIO()
    canvas.save(out, format="JPEG", quality=85, optimize=True)
    return out.getvalue()
