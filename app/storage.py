"""Photo storage: local folder in dev, S3-compatible bucket in prod.

Uploaded photos are re-encoded: orientation applied, resized to max 1280px,
saved as JPEG with no EXIF (so no GPS/location data survives)."""
from __future__ import annotations

import io
import secrets
from pathlib import Path

from PIL import Image, ImageOps

from .config import settings

MAX_SIDE = 1280
MAX_UPLOAD_BYTES = 12 * 1024 * 1024


class PhotoError(ValueError):
    pass


def process_photo(raw: bytes) -> bytes:
    if len(raw) > MAX_UPLOAD_BYTES:
        raise PhotoError("Photo is too big (max 12 MB).")
    try:
        img = Image.open(io.BytesIO(raw))
        img.load()
    except Exception as exc:  # noqa: BLE001
        raise PhotoError("That file doesn't look like a photo.") from exc
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    img.thumbnail((MAX_SIDE, MAX_SIDE))
    clean = Image.new(img.mode, img.size)
    clean.paste(img)  # copy pixels only: drops EXIF, XMP, ICC and other metadata
    out = io.BytesIO()
    clean.save(out, format="JPEG", quality=85, optimize=True)
    return out.getvalue()


class LocalStorage:
    def __init__(self, root: str):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def put(self, key: str, data: bytes) -> None:
        p = self.root / key
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)

    def get(self, key: str) -> bytes | None:
        p = self.root / key
        return p.read_bytes() if p.exists() else None

    def delete(self, key: str) -> None:
        p = self.root / key
        if p.exists():
            p.unlink()


class S3Storage:
    def __init__(self) -> None:
        import boto3

        self.bucket = settings.s3_bucket
        self.client = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint_url,
            region_name=settings.s3_region,
            aws_access_key_id=settings.s3_access_key_id,
            aws_secret_access_key=settings.s3_secret_access_key,
        )

    def put(self, key: str, data: bytes) -> None:
        self.client.put_object(Bucket=self.bucket, Key=key, Body=data, ContentType="image/jpeg")

    def get(self, key: str) -> bytes | None:
        try:
            return self.client.get_object(Bucket=self.bucket, Key=key)["Body"].read()
        except self.client.exceptions.NoSuchKey:
            return None

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=key)


_storage = None


def get_storage():
    global _storage
    if _storage is None:
        _storage = S3Storage() if settings.storage_backend == "s3" else LocalStorage(settings.upload_dir)
    return _storage


def reset_storage() -> None:
    global _storage
    _storage = None


def save_photo(group_id: int, raw: bytes) -> str:
    data = process_photo(raw)
    key = f"g{group_id}/{secrets.token_urlsafe(16)}.jpg"
    get_storage().put(key, data)
    return key
