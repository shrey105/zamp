import io

import pytest
from PIL import Image, PngImagePlugin
from pypdf import PdfWriter
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, TextStringObject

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


def _box(kind: bytes, payload: bytes) -> bytes:
    return (8 + len(payload)).to_bytes(4, "big") + kind + payload


def credential_pdf(*, payload=None, extra_attachment=False, javascript=False, wrong_relationship=False):
    """Synthetic provenance-shaped fixture, not a signed/verified C2PA claim."""
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    if payload is None:
        description = _box(b"jumd", bytes.fromhex("6332706100110010800000aa00389b71") + b"\x03c2pa\x00")
        child_description = _box(b"jumd", bytes.fromhex("63326d6100110010800000aa00389b71") + b"\x03fixture\x00")
        payload = _box(b"jumb", description + _box(b"jumb", child_description + _box(b"cbor", b"\xa0")))
    stream = DecodedStreamObject()
    stream.set_data(payload)
    stream.update({NameObject("/Type"): NameObject("/EmbeddedFile"),
                   NameObject("/Subtype"): NameObject("/application/c2pa")})
    spec = DictionaryObject({
        NameObject("/Type"): NameObject("/Filespec"),
        NameObject("/Subtype"): TextStringObject("application/c2pa"),
        NameObject("/AFRelationship"): NameObject("/Data" if wrong_relationship else "/C2PA_Manifest"),
        NameObject("/F"): TextStringObject("Content Credentials"),
        NameObject("/UF"): TextStringObject("Content Credentials"),
        NameObject("/Desc"): TextStringObject("Content Credentials"),
        NameObject("/EF"): DictionaryObject({NameObject("/F"): writer._add_object(stream)}),
    })
    ref = writer._add_object(spec)
    writer._root_object.update({
        NameObject("/AF"): ArrayObject([ref]),
        NameObject("/Names"): DictionaryObject({
            NameObject("/EmbeddedFiles"): DictionaryObject({
                NameObject("/Names"): ArrayObject([TextStringObject("Content Credentials"), ref]),
            }),
        }),
    })
    if extra_attachment:
        writer.add_attachment("other.txt", b"arbitrary attachment")
    if javascript:
        writer.add_js("void(0)")
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def test_content_credentials_pdf_is_accepted_without_rewriting():
    content = credential_pdf()
    assert safe_file("correction.pdf", content).content == content


@pytest.mark.parametrize("options", [
    {"payload": b"not a C2PA manifest"},
    {"wrong_relationship": True},
    {"extra_attachment": True},
    {"javascript": True},
])
def test_c2pa_exception_does_not_allow_other_attachments_or_active_content(options):
    with pytest.raises(UnsafeUpload, match="active"):
        safe_file("unsafe.pdf", credential_pdf(**options))


def test_ordinary_attachment_still_rejected():
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.add_attachment("ordinary.txt", b"not provenance")
    output = io.BytesIO()
    writer.write(output)
    with pytest.raises(UnsafeUpload, match="active"):
        safe_file("attachment.pdf", output.getvalue())
