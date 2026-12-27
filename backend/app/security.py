from __future__ import annotations

import io
import re
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Protocol

from PIL import Image, ImageOps, UnidentifiedImageError
from pypdf import PdfReader
from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject


class UnsafeUpload(ValueError):
    """Raised when an uploaded file does not meet the content safety rules."""


class UploadTooLarge(UnsafeUpload):
    """Raised when an upload exceeds its configured byte limit."""


@dataclass(frozen=True)
class SafeFile:
    content: bytes
    media_type: str
    extension: str


class UploadLike(Protocol):
    file: BinaryIO


def read_upload_bytes(upload: UploadLike, max_bytes: int) -> bytes:
    """Read an UploadFile-like object in bounded chunks."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = upload.file.read(min(64 * 1024, max_bytes + 1 - total))
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise UploadTooLarge(f"File exceeds the {max_bytes}-byte upload limit")
        chunks.append(chunk)
    if not total:
        raise UnsafeUpload("Empty files are not accepted")
    return b"".join(chunks)


def _check_pdf(data: bytes, max_pages: int) -> None:
    if not data.startswith(b"%PDF-") or b"%%EOF" not in data[-2048:]:
        raise UnsafeUpload("File content is not a complete PDF")
    try:
        reader = PdfReader(io.BytesIO(data), strict=True)
        if reader.is_encrypted:
            raise UnsafeUpload("Encrypted PDFs are not accepted")
        if len(reader.pages) > max_pages:
            raise UnsafeUpload(f"PDF exceeds the {max_pages}-page limit")
        forbidden_keys = {
            "/OpenAction",
            "/AA",
            "/JavaScript",
            "/JS",
            "/Launch",
            "/EmbeddedFiles",
            "/EmbeddedFile",
            "/EF",
            "/FS",
            "/RichMedia",
            "/RichMediaContent",
            "/AF",
            "/FileAttachment",
            "/Sound",
            "/Movie",
        }
        visited: set[tuple[int, int]] = set()
        inspected = 0

        def has_active_content(value: object, depth: int = 0) -> bool:
            nonlocal inspected
            inspected += 1
            if depth > 50 or inspected > 20_000:
                raise UnsafeUpload("PDF structure exceeds safe inspection limits")
            if isinstance(value, IndirectObject):
                reference = (value.idnum, value.generation)
                if reference in visited:
                    return False
                visited.add(reference)
                return has_active_content(value.get_object(), depth + 1)
            if isinstance(value, DictionaryObject):
                if any(key in value for key in forbidden_keys):
                    return True
                if value.get("/S") in {"/JavaScript", "/Launch", "/SubmitForm", "/ImportData"}:
                    return True
                return any(has_active_content(item, depth + 1) for item in value.values())
            if isinstance(value, ArrayObject):
                return any(has_active_content(item, depth + 1) for item in value)
            return False

        if has_active_content(reader.trailer["/Root"]):
            raise UnsafeUpload("PDF contains active or embedded content")
    except UnsafeUpload:
        raise
    except Exception as exc:
        raise UnsafeUpload("PDF structure could not be safely parsed") from exc


def _check_and_sanitize_image(data: bytes, extension: str, max_pixels: int) -> bytes:
    expected_format = "JPEG" if extension in {".jpg", ".jpeg"} else "PNG"
    if expected_format == "JPEG" and not data.startswith(b"\xff\xd8\xff"):
        raise UnsafeUpload("File extension does not match image content")
    if expected_format == "PNG" and not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise UnsafeUpload("File extension does not match image content")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as image:
                if image.format != expected_format:
                    raise UnsafeUpload("File extension does not match image content")
                if getattr(image, "n_frames", 1) != 1:
                    raise UnsafeUpload("Animated or multi-frame images are not accepted")
                if image.width * image.height > max_pixels:
                    raise UnsafeUpload("Image dimensions exceed the configured pixel limit")
                image.verify()
            with Image.open(io.BytesIO(data)) as image:
                clean = ImageOps.exif_transpose(image)
                if expected_format == "JPEG":
                    clean = clean.convert("RGB")
                    output = io.BytesIO()
                    clean.save(output, format="JPEG", quality=95, optimize=True)
                else:
                    if clean.mode not in {"1", "L", "P", "RGB", "RGBA"}:
                        clean = clean.convert("RGBA")
                    output = io.BytesIO()
                    clean.save(output, format="PNG", optimize=True)
                return output.getvalue()
    except UnsafeUpload:
        raise
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise UnsafeUpload("Image is invalid or exceeds safe decoding limits") from exc


def inspect_and_sanitize(
    filename: str,
    data: bytes,
    *,
    max_bytes: int,
    max_pdf_pages: int,
    max_image_pixels: int,
) -> SafeFile:
    if not data:
        raise UnsafeUpload("Empty files are not accepted")
    if len(data) > max_bytes:
        raise UploadTooLarge(f"File exceeds the {max_bytes}-byte upload limit")
    suffix = Path(filename).suffix.lower()
    if suffix not in {".pdf", ".jpg", ".jpeg", ".png"}:
        raise UnsafeUpload("Only PDF, JPG, JPEG, and PNG files are accepted")
    if suffix == ".pdf":
        _check_pdf(data, max_pdf_pages)
        return SafeFile(data, "application/pdf", ".pdf")

    sanitized = _check_and_sanitize_image(data, suffix, max_image_pixels)
    if len(sanitized) > max_bytes:
        raise UploadTooLarge(f"Sanitized image exceeds the {max_bytes}-byte upload limit")
    mime_type = "image/jpeg" if suffix in {".jpg", ".jpeg"} else "image/png"
    return SafeFile(sanitized, mime_type, suffix)


def safe_original_filename(filename: str) -> str:
    """Store a display name only; never use a client filename as a filesystem path."""
    name = re.sub(r"[\x00-\x1f\x7f]", "", Path(filename.replace("\\", "/")).name).strip()
    return (name[:255] or "upload")
