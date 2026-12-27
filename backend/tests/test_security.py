import io

import pytest
from PIL import Image, PngImagePlugin
from pypdf import PdfWriter
from pypdf.generic import NameObject, TextStringObject

from backend.app.security import UnsafeUpload, inspect_and_sanitize


def safe_file(filename: str, content: bytes, *, cap: int = 1024 * 1024):
    return inspect_and_sanitize(
        filename,
        content,
        max_bytes=cap,
        max_pdf_pages=10,
        max_image_pixels=1_000_000,
    )


def test_rejects_extension_magic_mismatch_and_oversized_content() -> None:
    with pytest.raises(UnsafeUpload, match="extension"):
        safe_file("not-an-image.png", b"%PDF-1.7")
    with pytest.raises(UnsafeUpload, match="upload limit"):
        safe_file("large.png", b"\x89PNG\r\n\x1a\n" + b"x" * 20, cap=10)


def test_image_metadata_is_stripped_during_sanitization() -> None:
    image = Image.new("RGB", (2, 2), "white")
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("private", "personal metadata")
    stream = io.BytesIO()
    image.save(stream, format="PNG", pnginfo=metadata)

    safe = safe_file("image.png", stream.getvalue())
    assert safe.media_type == "image/png"
    assert b"personal metadata" not in safe.content


def test_rejects_active_pdf_content() -> None:
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer._root_object.update({NameObject("/OpenAction"): TextStringObject("execute")})
    stream = io.BytesIO()
    writer.write(stream)

    with pytest.raises(UnsafeUpload, match="active"):
        safe_file("active.pdf", stream.getvalue())
