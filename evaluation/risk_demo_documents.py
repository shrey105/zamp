"""Create reusable, clearly fictional risk assessment PDFs. No provider calls.

Run from the repo root: python -m evaluation.risk_demo_documents --out backend/data/risk-demo
"""
from __future__ import annotations

import argparse
from datetime import date, timedelta
from pathlib import Path

from backend.app.risk_policy import expected_years

PROFILES = {
    "low": ("Demo Alder Facilities Private Limited", [10_000_000, 12_000_000, 15_000_000], [800_000, 1_000_000, 1_500_000],
            [900_000, 1_000_000, 1_200_000], (9_000_000, 4_000_000, 3_000_000, 8_000_000), "AA", 180,
            ["Regulatory compliance: No outstanding breaches, notices or penalties.",
             "Litigation: No open disputes or material legal liabilities.",
             "Relevant service experience: 8 years.",
             "Operational continuity: Continuity plan in place; no material disruption.",
             "Delivery performance: Satisfactory delivery history without material issues.",
             "Adverse information: No known allegations, fraud, misconduct or sanctions.",
             "Customer references: Satisfactory customer references reported."]),
    "medium": ("Demo Birch Services Private Limited", [10_000_000, 10_100_000, 10_400_000], [200_000, 100_000, 300_000],
               [300_000, -50_000, 100_000], (6_000_000, 5_000_000, 7_000_000, 5_000_000), "BBB", 20,
               ["Regulatory compliance: One unresolved regulatory notice, no material penalty.",
                "Litigation: One pending non-material contract dispute.",
                "Relevant service experience: 3 years.",
                "Operational continuity: Limited backup capacity; prior disruption resolved.",
                "Delivery performance: Isolated delivery delays reported.",
                "Adverse information: Unresolved non-material allegation disclosed.",
                "Customer references: Mixed feedback and isolated complaints reported."]),
    "high": ("Demo Cedar Technical Private Limited", [12_000_000, 9_000_000, 6_000_000], [-100_000, -400_000, -600_000],
             [-500_000, -300_000, -600_000], (2_000_000, 6_000_000, 9_000_000, -1_000_000), "B", -30,
             ["Regulatory compliance: Serious regulatory violation and material penalty disclosed.",
              "Litigation: Material adverse judgement and material legal liability disclosed.",
              "Relevant service experience: 1 year.",
              "Operational continuity: Major ongoing operational disruption and inability to deliver.",
              "Delivery performance: Repeated delivery failures and contract termination reported.",
              "Adverse information: Serious confirmed misconduct and sanction disclosed.",
              "Customer references: Repeated serious complaints and adverse references reported."]),
}

def pdf(title: str, vendor: str, lines: list[str]) -> bytes:
    """Readable single-page vector PDF, with visible synthetic markers."""
    def esc(s): return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    commands = ["0.13 0.23 0.2 rg"]
    def text(x,y,size,value):
        commands.append(f"BT /F1 {size} Tf {x} {y} Td ({esc(value)}) Tj ET")
    text(40, 790, 11, "SYNTHETIC DEMO - NOT A REAL FINANCIAL OR LEGAL DOCUMENT")
    text(40, 750, 19, title)
    text(40, 718, 12, "Legal name: " + vendor)
    commands.append("0.6 0.7 0.65 RG 40 702 m 555 702 l S")
    y = 675
    for line in lines:
        text(40, y, 10, line)
        y -= 23
    text(40, 40, 9, "Fictional vendor and fictional data for software testing only.")
    stream = ("\n".join(commands) + "\n").encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"endstream",
    ]
    out = bytearray(b"%PDF-1.4\n"); offsets = []
    for i, obj in enumerate(objects, 1):
        offsets.append(len(out))
        out.extend(f"{i} 0 obj\n".encode()+obj+b"\nendobj\n")
    xref = len(out)
    out.extend(b"xref\n0 6\n0000000000 65535 f \n")
    for offset in offsets: out.extend(f"{offset:010d} 00000 n \n".encode())
    out.extend(f"trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return bytes(out)

def documents(profile: str, as_of: date):
    vendor, revenue, profit, flow, balance, rating, insurance_days, declaration = PROFILES[profile]
    years = expected_years(as_of)
    # Explicitly repeat the units and year on every row; no implied conversions.
    def amounts(label, values):
        return [f"FY ending 31 March {year}: {label}: INR {amount}" for year, amount in zip(years, values)]
    balance_lines = ["All values in INR rupees. Financial year ends 31 March."]
    for label, latest in zip(("Current assets", "Current liabilities", "Interest-bearing debt", "Total equity"), balance):
        balance_lines += amounts(label, [latest, latest, latest])
    return vendor, {
        "balance_sheet": pdf("Audited Balance Sheets (fictional)", vendor, balance_lines),
        "profit_loss": pdf("Profit and Loss Statements", vendor, ["All amounts in INR rupees.", *amounts("Revenue", revenue), *amounts("Net profit", profit)]),
        "cash_flow": pdf("Cash Flow Statements", vendor, ["All amounts in INR rupees.", *amounts("Operating cash flow", flow)]),
        "credit_report": pdf("Company Credit Rating Report", vendor, [f"Issue date: {(as_of-timedelta(days=40)).isoformat()}", f"Long-term issuer credit rating: {rating}"]),
        "insurance": pdf("Insurance Certificate", vendor, ["Coverage: Business liability (sample only).", f"Policy expiry date: {(as_of+timedelta(days=insurance_days)).isoformat()}"]),
        "risk_declaration": pdf("Vendor Risk Declaration", vendor, declaration),
    }

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("backend/data/risk-demo"))
    args = parser.parse_args()
    for profile in ("low","medium","high","incomplete"):
        vendor, docs = documents("low" if profile == "incomplete" else profile, date.today())
        if profile == "incomplete": docs.pop("credit_report")
        folder = args.out / profile
        folder.mkdir(parents=True, exist_ok=True)
        for slot, data in docs.items(): (folder / f"{slot}.pdf").write_bytes(data)
        (folder / "vendor-name.txt").write_text(vendor+"\n", encoding="utf-8")
        print(f"{profile}: {vendor} ({len(docs)} PDFs) — {folder}")
if __name__ == "__main__":
    main()
