"""Render labelled, fictional documents locally. No external assets or API calls."""
from __future__ import annotations

import hashlib
import io
import json
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .benchmark import Case, Document, DATASET_VERSION, HEADINGS

LABELS = {
    "legal_name": "Legal name", "pan": "PAN", "gstin": "GSTIN", "gstins": "Declared GSTIN",
    "cin": "CIN", "udyam_number": "Udyam number", "bank_holder": "Bank account holder",
    "account_number": "Account number", "ifsc": "IFSC", "issue_date": "Issue date",
    "state_declared": "Declared state", "is_msme": "MSME registration declared", "entity_type": "Entity type",
}
CONTEXT = {
    "coi": "This fictional incorporation record lists the registered company and CIN.",
    "company_pan": "Fictional permanent account number identification card.",
    "gst_cert": "Fictional goods and services tax registration particulars.",
    "cbre_vendor_form": "Completed vendor declarations supplied by the fictional applicant.",
    "signed_agreement": "The fictional vendor agrees to provide technical services.",
    "cancelled_cheque": "Fictional cheque specimen. Not payable or negotiable.",
    "bank_certificate": "Fictional bank confirmation of the account details printed below.",
    "udyam_cert": "Fictional enterprise registration particulars.",
    "msmed_declaration": "The fictional vendor declares MSME registration.",
}

@dataclass(frozen=True)
class Artifact:
    document: Document
    path: Path
    sha256: str
    media_type: str

    @property
    def content(self):
        data = self.path.read_bytes()
        if hashlib.sha256(data).hexdigest() != self.sha256:
            raise ValueError(f"Benchmark file altered: {self.path.name}; regenerate the dataset.")
        return data


def rows(d: Document):
    result = []
    for key, value in d.fields.items():
        items = value if isinstance(value, list) else [value]
        for item in items:
            if isinstance(item, bool):
                item = "Yes" if item else "No"
            result.append((LABELS.get(key, key), None if item is None else str(item)))
    return result


def _pdf_text(text):
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def render_pdf(doc: Document, case_id: str) -> bytes:
    """Single-page vector PDF, with real visible test marks and no attachments."""
    commands = ["0.12 0.19 0.25 rg"]
    def text(x, y, size, value):
        commands.append(f"BT /F1 {size} Tf {x} {y} Td ({_pdf_text(value)}) Tj ET")
    def line(x1,y1,x2,y2):
        commands.append(f"{x1} {y1} m {x2} {y2} l S")
    text(45, 785, 11, "SYNTHETIC BENCHMARK - NOT AN OFFICIAL DOCUMENT")
    text(45, 743, 16, HEADINGS[doc.classification])
    text(45, 716, 10, CONTEXT[doc.classification])
    commands.append("0.65 0.72 0.78 RG 0.7 w")
    line(45, 696, 550, 696)
    y = 670
    for label, value in rows(doc):
        text(45, y, 10, label)
        if value is None:
            commands.append(f"0.15 0.15 0.15 rg 220 {y-4} 125 13 re f 0.12 0.19 0.25 rg")
        else:
            text(220, y, 10, value)
        y -= 25
    for extra in doc.extra_lines:
        text(45, y, 10, extra)
        y -= 25
    if "signature_present" in doc.signals:
        y -= 18
        text(45, y+26, 10, "Authorized signatory:")
        line(45, y-6, 195, y-6)
        if doc.signals["signature_present"] is True:
            commands.append(f"0.10 0.20 0.65 RG 1.8 w 52 {y} m 64 {y+20} 68 {y-11} 79 {y+10} c 91 {y+28} 83 {y-7} 111 {y+6} c 130 {y+15} 123 {y-4} 156 {y+9} c S")
        if doc.signals.get("stamp_present") is True:
            commands.append(f"0.10 0.34 0.63 RG 2 w 345 {y-7} 160 49 re S 349 {y-3} 152 41 re S")
            text(360, y+16, 12, "TEST COMPANY SEAL")
            text(385, y+2, 8, "SYNTHETIC")
        elif "stamp_present" in doc.signals:
            text(345, y+26, 10, "Company stamp:")
            commands.append(f"0.65 0.72 0.78 RG 0.7 w 345 {y-7} 160 34 re S")
    if doc.signals.get("cancelled_mark_present") is True:
        commands.append("0.68 0.13 0.14 rg")
        text(120, 370, 40, "CANCELLED")
        commands.append("0.68 0.13 0.14 RG 3 w")
        line(70, 330, 525, 410)
    text(45, 45, 9, f"{case_id} | Fictional data for software evaluation only.")
    stream = ("\n".join(commands) + "\n").encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"endstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out.extend(f"{i} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for offset in offsets[1:]:
        out.extend(f"{offset:010d} 00000 n \n".encode())
    out.extend(f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(out)


def render_scan(doc: Document, case_id: str) -> bytes:
    bg = (232, 232, 232) if doc.style == "rotated_scan" else (248, 248, 246)
    fg = (104, 104, 104) if doc.style == "rotated_scan" else (36, 42, 49)
    image = Image.new("RGB", (1450, 950), bg)
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=30)
    heading = ImageFont.load_default(size=42)
    draw.rectangle((35, 35, 1415, 915), outline=fg, width=3)
    draw.text((65, 65), "SYNTHETIC BENCHMARK - NOT AN OFFICIAL DOCUMENT", fill=fg, font=font)
    draw.text((65, 140), HEADINGS[doc.classification], fill=fg, font=heading)
    y = 250
    for label, value in rows(doc):
        draw.text((80, y), label, fill=fg, font=font)
        if value is None:
            draw.rectangle((420, y-2, 820, y+45), fill=(31,31,31))
        else:
            draw.text((420, y), value, fill=fg, font=font)
        y += 90
    draw.text((80, 850), f"{case_id} | Fictional test data", fill=fg, font=font)
    if doc.style == "rotated_scan":
        image = image.rotate(7, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=(245,245,245))
    output = io.BytesIO()
    image.save(output, format="PNG", optimize=True)
    return output.getvalue()


def _write_if_changed(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.is_file() or path.read_bytes() != data:
        path.write_bytes(data)


def materialize(root: Path, cases: list[Case]):
    """Render the same benchmark locally and write labelled manifests for inspection."""
    artifacts = {}
    entries = []
    for case in cases:
        directory = root / DATASET_VERSION / case.id
        item = case.to_dict()
        for docset, label in [(case.documents, "documents")] + [
            (rev.documents, f"revision_{i+1}") for i, rev in enumerate(case.revisions) if rev.documents
        ]:
            for doc in docset:
                data = render_pdf(doc, case.id) if doc.style == "pdf" else render_scan(doc, case.id)
                path = directory / label / doc.filename
                sha = hashlib.sha256(data).hexdigest()
                _write_if_changed(path, data)
                artifact = Artifact(doc, path, sha, "application/pdf" if doc.style == "pdf" else "image/png")
                key = (case.id, label, doc.key)
                if key in artifacts:
                    raise ValueError(f"Duplicate fixture key: {key}")
                artifacts[key] = artifact
                entries.append({"case": case.id, "revision": label, "key": doc.key,
                                "filename": doc.filename, "sha256": sha})
        _write_if_changed(directory / "expected.json", (json.dumps(item, indent=2, sort_keys=True) + "\n").encode())
    manifest = {"dataset_version": DATASET_VERSION, "cases": [c.to_dict() for c in cases], "files": entries}
    payload = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    manifest["fingerprint"] = hashlib.sha256(payload).hexdigest()
    _write_if_changed(root / DATASET_VERSION / "manifest.json", (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode())
    return artifacts, manifest
