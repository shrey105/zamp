"""Demo risk inputs and objective calculations. Category judgment belongs to Gemini."""
from __future__ import annotations

import math
from datetime import date
from typing import Any

POLICY_VERSION = "risk-hybrid-demo-v2"
DOCUMENTS = {
    "balance_sheet": ("Audited balance sheets", "Last 3 completed financial years"),
    "profit_loss": ("Profit and loss statements", "Last 3 completed financial years"),
    "cash_flow": ("Cash flow statements", "Last 3 completed financial years"),
    "credit_report": ("Credit report / rating", "Latest, issued within 12 months"),
    "insurance": ("Insurance certificate", "Current coverage and expiry date"),
    "risk_declaration": ("Vendor risk declaration", "Legal, compliance, operational and reputation disclosures"),
}
WEIGHTS = {"financial": 40, "compliance_legal": 25, "operational": 20, "reputation": 15}
FINANCIAL_FIELDS = {
    "balance_sheet": ["current_assets", "current_liabilities", "interest_bearing_debt", "equity"],
    "profit_loss": ["revenue", "net_profit"],
    "cash_flow": ["operating_cash_flow"],
}
# Labels are extracted facts, NOT scores. The accompanying quotations convey nuance.
QUALITATIVE_FIELDS = {
    "credit_report": {
        "credit_rating": "Explicit issuer/company long-term credit rating including +/- modifiers. Not an outlook or personal credit score.",
        "credit_date": "Credit report issue date in YYYY-MM-DD.",
    },
    "insurance": {
        "insurance_expiry": "Actual stated insurance policy expiry date in YYYY-MM-DD.",
    },
    "risk_declaration": {
        "compliance": "Regulatory compliance: clear (explicit no outstanding breaches), pending (unresolved notices/issues), material (explicit serious violation, penalty or suspension). Include severity and amount in the evidence quotation when available.",
        "litigation": "Litigation: none (explicit no disputes), pending (open dispute), material (explicit material dispute, adverse judgement or material liability). Include nature, size and status of the dispute in the quotation.",
        "experience_years": "Explicit years in relevant service/business. Do not estimate from general descriptions.",
        "continuity": "Operational continuity: clear (explicit continuity plan and no material disruption), concern (explicit limited capability or resolved disruption), material (explicit ongoing major disruption or inability to deliver).",
        "performance": "Past delivery performance: clear (explicit satisfactory history), concern (explicit isolated delays/issues), material (explicit recurring failures or contract termination).",
        "adverse_disclosure": "Adverse media, fraud, misconduct or sanctions disclosure: none (explicit no known adverse information), concern (reported unresolved allegation), material (explicit serious confirmed adverse event or sanction). Distinguish allegations from proven findings.",
        "references": "Reported customer references or complaints: positive (explicit satisfactory references), mixed (explicit mixed feedback/complaints), adverse (explicit serious or repeated negative references), unverified (explicitly listed customer references without stated feedback; cite the actual reference listing, never infer positive feedback).",
    },
}
ENUMS = {
    "compliance": {"clear", "pending", "material"},
    "litigation": {"none", "pending", "material"},
    "continuity": {"clear", "concern", "material"},
    "performance": {"clear", "concern", "material"},
    "adverse_disclosure": {"none", "concern", "material"},
    "references": {"positive", "mixed", "adverse", "unverified"},
}
CATEGORY_GUIDANCE = {
    "financial": "Interpret liquidity, leverage, net margin, revenue CAGR, operating cash flow trend, equity and recent credit rating together. As illustrative anchors, current ratio around 1.5 or greater and debt/equity around 1 or less may be reassuring; ratios below 1 and above 2 respectively may be concerning. Persistent losses, negative operating cash flow, negative equity, declining revenue and weak ratings matter. Credit rating is a supporting signal, not the final score. Context and trend matter more than any single threshold.",
    "compliance_legal": "Judge the nature, materiality and current status of compliance concerns and disputes, and insurance expiry. A minor pending contractual issue is not the same as a material judgement or serious breach. Do not claim independent verification.",
    "operational": "Judge relevant experience, continuity capability, and delivery track record. Consider severity, recurrence and whether disruption has resolved. Do not penalize size or experience alone.",
    "reputation": "Judge disclosed adverse information and reported customer references. Listed but unverified references are limited evidence, not positive feedback; explicitly disclose this uncertainty and recommend independent reference checks. Distinguish allegations from substantiated events. Self-disclosures are not external screening; a clean declaration is not proof that no adverse record exists.",
}


def expected_years(as_of: date) -> list[int]:
    latest = as_of.year if (as_of.month, as_of.day) >= (4, 1) else as_of.year - 1
    return [latest - 2, latest - 1, latest]


def number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return float(value) if math.isfinite(value) and abs(value) <= 1e20 else None
    except OverflowError:
        return None


def date_value(value: Any) -> date | None:
    try:
        return date.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def classification(score: float) -> str:
    return "low" if score <= 30 else "medium" if score <= 60 else "high"


def weighted_score(scores: dict[str, float]) -> float:
    if set(scores) != set(WEIGHTS) or any(number(s) is None or not 0 <= s <= 100 for s in scores.values()):
        raise ValueError("Four valid category scores are required")
    return round(sum(WEIGHTS[key] * scores[key] for key in WEIGHTS) / 100, 1)


def required_facts(years):
    financial = [(slot, f"{field}:{y}") for slot, fields in FINANCIAL_FIELDS.items() for y in years for field in fields]
    return {
        "financial": [*financial, ("credit_report", "credit_rating"), ("credit_report", "credit_date")],
        "compliance_legal": [("insurance", "insurance_expiry"), ("risk_declaration", "compliance"), ("risk_declaration", "litigation")],
        "operational": [("risk_declaration", k) for k in ("experience_years", "continuity", "performance")],
        "reputation": [("risk_declaration", k) for k in ("adverse_disclosure", "references")],
    }


def build_report(facts: dict, documents: dict, as_of: date) -> dict:
    """Calculate facts, coverage, and a safe incomplete state before the AI runs.

    Every available reading retains a stable reference. Missing data is never a
    score of zero; even strong partial evidence cannot drive an autonomous decision.
    """
    years = expected_years(as_of)
    last = years[-1]
    required = required_facts(years)

    def get(slot, field, year=None):
        return facts.get(slot, {}).get(f"{field}:{year}" if year is not None else field)

    def v(slot, field, year=None):
        fact = get(slot, field, year)
        return fact["value"] if fact else None

    def ratio(a, b, factor=1):
        if a is None or b is None or b <= 0:
            return None
        value = a / b * factor
        return round(value, 4) if math.isfinite(value) else None

    metrics = {}
    for year in years:
        ca, cl, debt, equity = [number(v("balance_sheet", f, year)) for f in FINANCIAL_FIELDS["balance_sheet"]]
        rev, profit = [number(v("profit_loss", f, year)) for f in FINANCIAL_FIELDS["profit_loss"]]
        metrics[str(year)] = {
            "current_ratio": ratio(ca, cl) if ca is not None and ca >= 0 else None,
            "debt_to_equity": ratio(debt, equity) if debt is not None and debt >= 0 else None,
            "net_margin_percent": ratio(profit, rev, 100),
            "operating_cash_flow_inr": number(v("cash_flow", "operating_cash_flow", year)),
            "equity_inr": equity,
            "revenue_inr": rev,
        }
    revenues = [number(v("profit_loss", "revenue", y)) for y in years]
    flows = [number(v("cash_flow", "operating_cash_flow", y)) for y in years]
    growth = (((revenues[-1] / revenues[0]) ** 0.5 - 1) * 100
              if all(r is not None and r > 0 for r in revenues) else None)
    growth = round(growth, 4) if growth is not None and math.isfinite(growth) else None
    credit_issued = date_value(v("credit_report", "credit_date"))
    insurance_expiry = date_value(v("insurance", "insurance_expiry"))
    credit_age = (as_of - credit_issued).days if credit_issued else None
    insurance_days = (insurance_expiry - as_of).days if insurance_expiry else None
    metrics = {
        "by_financial_year": metrics,
        "revenue_cagr_percent": growth,
        "operating_cash_flow_nonpositive_years": sum(x <= 0 for x in flows) if all(x is not None for x in flows) else None,
        "credit_report_age_days": credit_age,
        "insurance_days_remaining": insurance_days,
        "latest_financial_year": last,
        "notes": "Ratios undefined for non-positive denominators are null, not zero. Review the explicit source amounts.",
    }

    catalog = {}
    categories = []
    missing = []
    coverage = 0
    for category, pairs in required.items():
        unavailable = []
        ids = []
        for slot, key in pairs:
            fact = get(slot, key)
            if documents.get(slot, {}).get("status") != "read":
                unavailable.append(f"{DOCUMENTS[slot][0]}: {documents.get(slot, {}).get('status', 'missing')}")
                continue
            if not fact or fact.get("value") is None:
                unavailable.append(f"{DOCUMENTS[slot][0]}: {key.replace('_', ' ')} not supported")
                continue
            if slot == "credit_report" and (credit_age is None or not 0 <= credit_age <= 365):
                unavailable.append("Credit rating report is missing a valid issue date or is older than 365 days")
                continue
            if slot in FINANCIAL_FIELDS:
                amount = number(fact["value"])
                field = key.split(":")[0]
                if amount is None or (field in {"current_assets", "current_liabilities", "interest_bearing_debt", "revenue"} and amount < 0):
                    unavailable.append(f"{DOCUMENTS[slot][0]}: invalid {key}")
                    continue
            ref = f"{slot}/{key}"
            catalog[ref] = {"value": fact["value"], "evidence": fact["evidence"]}
            ids.append(ref)
        unavailable = list(dict.fromkeys(unavailable))
        missing.extend(unavailable)
        weight = WEIGHTS[category]
        coverage += weight * len(ids) / len(pairs)
        categories.append({"id": category, "weight": weight, "score": None,
                           "known": len(ids), "total": len(pairs), "available_evidence_ids": ids,
                           "reasoning": "", "findings": [], "mitigations": [],
                           "uncertainty": [], "missing": unavailable, "evidence": []})

    return {
        "policy_version": POLICY_VERSION, "as_of": as_of.isoformat(), "financial_years": years,
        "financial_metrics": metrics, "facts": facts, "evidence_catalog": catalog,
        "categories": categories, "overall_score": None, "classification": "incomplete",
        "provisional": True, "coverage": round(coverage, 1), "missing": list(dict.fromkeys(missing)),
        "decision": {"recommendation": "human_review_required", "source": "system_escalation",
                     "reasoning": "Material evidence is unavailable or an AI assessment has not been completed.",
                     "conditions": [], "escalation_reasons": list(dict.fromkeys(missing)), "evidence": []},
        "limitations": ["Illustrative, AI-generated scores; not an approved or validated CBRE risk model.",
                        "Evidence is supplied by the vendor, including self-declarations; no independent adverse-media, sanctions or litigation search.",
                        "Insurance expiry does not establish adequacy of coverage. The recommendation is a simulated vendor risk decision, not onboarding approval."],
    }
