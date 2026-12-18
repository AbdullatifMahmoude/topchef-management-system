from io import BytesIO
from typing import NamedTuple
from urllib.parse import unquote, urlsplit
from uuid import uuid4

from fastapi import HTTPException
from PIL import Image, ImageOps, UnidentifiedImageError

from app.core.config import settings
from app.core.logging import logger

MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMAGE_PIXELS = 24_000_000


class ProductImage(NamedTuple):
    url: str
    public_id: str


def credentials() -> dict[str, str]:
    value = settings.CLOUDINARY_URL
    try:
        url = urlsplit(value.get_secret_value() if value else "")
        if url.scheme == "cloudinary" and url.hostname and url.username and url.password:
            return {"cloud_name": url.hostname, "api_key": unquote(url.username), "api_secret": unquote(url.password)}
    except ValueError:
        pass
    raise HTTPException(503, "رفع الصور يحتاج إعداد Cloudinary على السيرفر")


def normalize_image(raw: bytes) -> BytesIO:
    try:
        with Image.open(BytesIO(raw), formats=["JPEG", "PNG", "WEBP"]) as original:
            if original.width * original.height > MAX_IMAGE_PIXELS:
                raise HTTPException(413, "أبعاد الصورة كبيرة جدًا")
            if getattr(original, "is_animated", False):
                raise HTTPException(422, "اختر صورة ثابتة للصنف")
            image = ImageOps.exif_transpose(original)
            image.thumbnail((1200, 1200))
            mode = "RGBA" if "A" in image.getbands() or "transparency" in image.info else "RGB"
            image = image.convert(mode)
            image.info.clear()
            result = BytesIO()
            image.save(result, "WEBP", quality=84)
            result.seek(0)
            return result
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, ValueError) as exc:
        raise HTTPException(422, "اختر صورة JPEG أو PNG أو WebP سليمة") from exc


def upload_image(product_id: int, raw: bytes, options: dict[str, str]) -> ProductImage:
    from cloudinary import exceptions, uploader

    prepared = normalize_image(raw)
    public_id = f"top-chef/menu/{product_id}/{uuid4().hex}"
    try:
        result = uploader.upload(prepared, public_id=public_id, resource_type="image", format="webp",
                                 overwrite=False, timeout=15, **options)
    except exceptions.Error as exc:
        logger.warning("Product image upload failed product_id=%s error_type=%s", product_id, type(exc).__name__)
        raise HTTPException(502, "تعذّر رفع الصورة على Cloudinary") from exc

    url = result.get("secure_url") or ""
    parsed = urlsplit(url)
    if (result.get("public_id") != public_id or len(url) > 1024 or parsed.scheme != "https"
            or parsed.netloc != "res.cloudinary.com" or not parsed.path.startswith(f"/{options['cloud_name']}/image/upload/")):
        remove_image(product_id, public_id, options)
        raise HTTPException(502, "رد Cloudinary على رفع الصورة غير صالح")
    return ProductImage(url, public_id)


def remove_image(product_id: int, public_id: str | None, options: dict[str, str]) -> None:
    if not public_id or not public_id.startswith(f"top-chef/menu/{product_id}/"):
        return
    from cloudinary import exceptions, uploader

    try:
        result = uploader.destroy(public_id, resource_type="image", invalidate=True, timeout=8, **options)
        if result.get("result") not in {"ok", "not found"}:
            logger.warning("Product image cleanup incomplete product_id=%s asset=%s", product_id, public_id)
    except exceptions.Error as exc:
        logger.warning("Product image cleanup failed product_id=%s asset=%s error_type=%s",
                       product_id, public_id, type(exc).__name__)
