"""Offline regression tests of the hybrid demo; AI replies are explicitly injected."""
import asyncio
import io
import json
from dataclasses import replace
from datetime import date, timedelta

import httpx
import pytest
from pypdf import PdfReader

from backend.app import risk_ai, risk_assessment, risk_judgment
from backend.app.risk_policy import build_report, classification, expected_years, weighted_score, DOCUMENTS
from backend.app.main import create_app
from backend.tests.test_api import make_settings
from backend.tests.auth_helpers import ReviewerClient
from evaluation.risk_demo_documents import documents, PROFILES

AS_OF = date(2026, 12, 29)
CATEGORIES = ["financial", "compliance_legal", "operational", "reputation"]


def sample_facts(profile, as_of):
    _, revenue, profit, cash, balance, rating, expiry, declaration = PROFILES[profile]
    slot_facts = {slot: {} for slot in DOCUMENTS}
    def add(slot, field, value, year=None, quote=None):
        slot_facts[slot][f"{field}:{year}" if year else field] = {
            "value": value, "evidence": {"slot":slot, "filename":slot+".pdf", "page":1, "chunk_id":slot+":1:1",
                                          "source":"pdf_text", "quote":quote or str(value)}}
    for i,year in enumerate(expected_years(as_of)):
        for name,val in zip(("current_assets","current_liabilities","interest_bearing_debt","equity"),balance):
            add("balance_sheet",name,val,year)
        add("profit_loss","revenue",revenue[i],year)
        add("profit_loss","net_profit",profit[i],year)
        add("cash_flow","operating_cash_flow",cash[i],year)
    add("credit_report","credit_rating",rating)
    add("credit_report","credit_date",(as_of-timedelta(days=40)).isoformat())
    add("insurance","insurance_expiry",(as_of+timedelta(days=expiry)).isoformat())
    statuses={"low":["clear","none",8,"clear","clear","none","positive"],
              "medium":["pending","pending",3,"concern","concern","concern","mixed"],
              "high":["material","material",1,"material","material","material","adverse"]}
    for key,val,quote in zip(("compliance","litigation","experience_years","continuity","performance","adverse_disclosure","references"),statuses[profile],declaration):
        add("risk_declaration",key,val,quote=quote)
    return slot_facts


def read_docs():
    return {slot:{"status":"read","filename":slot+".pdf"} for slot in DOCUMENTS}


def stub_ai(monkeypatch, scores, recommendation, *, change_scores=None, change_decision=None):
    """Inject model judgment, NOT expected risk scores derived by application code."""
    calls=[]
    async def generate(config,prompt,schema,*args,**kwargs):
        data=json.loads(prompt.split("JSON input:\n",1)[1])
        calls.append(data)
        if schema is risk_judgment.SCORE_SCHEMA:
            rows=[]
            for c in data["categories"]:
                # A grounded mock finding cites one actual permitted fact per source document.
                ids=list({ref.split("/")[0]:ref for ref in c["allowed_evidence_ids"]}.values())
                rows.append({"id":c["id"],"score":scores[c["id"]],"reasoning":"Mock category judgment",
                             "findings":[{"summary":"Mock finding","direction":"risk" if scores[c["id"]]>30 else "strength","evidence_ids":ids}],
                             "mitigations":[],"uncertainty":[]})
            raw={"categories":rows}
            if change_scores: change_scores(raw)
            return raw
        ids=[c["findings"][0]["evidence"][0]["evidence_id"] for c in data["categories"]]
        raw={"recommendation":recommendation,"reasoning":"Mock final judgment","conditions":["Resolve the reported issue"] if recommendation=="recommended_with_conditions" else [],
             "escalation_reasons":["Material context still uncertain"] if recommendation=="human_review_required" else [],
             "deviation_note":"","evidence_ids":ids}
        if change_decision: change_decision(raw)
        return raw
    monkeypatch.setattr(risk_judgment,"generate",generate)
    return calls


def test_python_financial_metrics_and_aggregation():
    report=build_report(sample_facts("low",AS_OF),read_docs(),AS_OF)
    metrics=report["financial_metrics"]
    last=metrics["by_financial_year"]["2026"]
    assert last["current_ratio"]==2.25
    assert last["debt_to_equity"]==0.375
    assert last["net_margin_percent"]==10
    assert metrics["revenue_cagr_percent"]==pytest.approx(22.4745)
    assert metrics["operating_cash_flow_nonpositive_years"]==0
    assert report["coverage"]==100 and not report["missing"]
    assert report["overall_score"] is None  # Python does not assign a risk score.
    assert weighted_score(dict(zip(CATEGORIES,[10,22,35,19])))==19.4
    assert classification(30)=="low" and classification(30.1)=="medium"
    assert classification(60)=="medium" and classification(60.1)=="high"
    with pytest.raises(ValueError): weighted_score({"financial":0})
    with pytest.raises(ValueError): weighted_score(dict(zip(CATEGORIES,[10,22,35,101])))


@pytest.mark.parametrize("profile,model_scores,expected_band,decision",[
    ("low", [12,21,10,25], "low","recommended"),
    ("medium",[50,65,44,36],"medium","recommended_with_conditions"),
    ("high",[92,78,83,68],"high","not_recommended"),
])
def test_model_owns_scores_and_final_decision(tmp_path,monkeypatch,profile,model_scores,expected_band,decision):
    scores=dict(zip(CATEGORIES,model_scores))
    calls=stub_ai(monkeypatch,scores,decision)
    result=asyncio.run(risk_judgment.assess_risk(make_settings(tmp_path),sample_facts(profile,AS_OF),read_docs(),AS_OF))
    assert result["classification"]==expected_band and result["decision"]["recommendation"]==decision
    assert result["decision"]["source"]=="gemini" and not result["provisional"]
    assert {c["id"]:c["score"] for c in result["categories"]}==scores
    assert len(calls)==2 and calls[1]["overall_score"]==weighted_score(scores)==result["overall_score"]
    assert calls[1]["as_of"] == AS_OF.isoformat()
    assert calls[1]["financial_metrics"] == result["financial_metrics"]
    assert calls[0]["financial_metrics"]["by_financial_year"]["2026"]["current_ratio"] is not None
    assert result["decision"]["evidence"]


@pytest.mark.parametrize("status",["missing","technical_failure","conflicting","wrong_document","identity_unconfirmed"])
def test_material_evidence_unavailable_escalates(tmp_path,monkeypatch,status):
    scores=dict.fromkeys(CATEGORIES,12)
    calls=stub_ai(monkeypatch,scores,"recommended")
    facts=sample_facts("low",AS_OF)
    docs=read_docs()
    if status=="missing":
        del docs["credit_report"]
        del facts["credit_report"]
    else:
        docs["credit_report"]["status"]=status
    result=asyncio.run(risk_judgment.assess_risk(make_settings(tmp_path),facts,docs,AS_OF))
    assert result["classification"]=="incomplete" and result["overall_score"] is None
    assert result["decision"]["recommendation"]=="human_review_required"
    assert result["coverage"]<100 and result["missing"]
    assert len(calls)==1 and all(c["id"]!="financial" for c in calls[0]["categories"])
    assert all(not ref.startswith("credit_report/") for ref in calls[0]["evidence"])


def test_stale_credit_and_invalid_amount_do_not_count():
    facts=sample_facts("low",AS_OF)
    facts["credit_report"]["credit_date"]["value"]="2020-01-01"
    facts["balance_sheet"]["current_assets:2026"]["value"]=-50
    result=build_report(facts,read_docs(),AS_OF)
    assert result["coverage"]<100
    assert any("365 days" in m for m in result["missing"])
    assert any("invalid current_assets" in m for m in result["missing"])


def test_nonpositive_equity_is_reported_not_fake_ratio():
    result=build_report(sample_facts("high",AS_OF),read_docs(),AS_OF)
    last=result["financial_metrics"]["by_financial_year"]["2026"]
    assert last["debt_to_equity"] is None and last["equity_inr"]==-1_000_000
    assert result["coverage"]==100


@pytest.mark.parametrize("bad",["out_of_range","missing_category","fake_citation","cross_category_citation","missing_document"])
def test_invalid_ai_score_response_never_finalizes(tmp_path,monkeypatch,bad):
    def change(raw):
        if bad=="out_of_range": raw["categories"][0]["score"]=101
        elif bad=="missing_category": raw["categories"].pop()
        elif bad=="fake_citation": raw["categories"][0]["findings"][0]["evidence_ids"]=["fake/doc"]
        elif bad=="cross_category_citation": raw["categories"][0]["findings"][0]["evidence_ids"].append("risk_declaration/references")
        elif bad=="missing_document": raw["categories"][0]["findings"][0]["evidence_ids"].pop()
    calls=stub_ai(monkeypatch,dict.fromkeys(CATEGORIES,20),"recommended",change_scores=change)
    result=asyncio.run(risk_judgment.assess_risk(make_settings(tmp_path),sample_facts("low",AS_OF),read_docs(),AS_OF))
    assert result["decision"]["recommendation"]=="human_review_required" and result["overall_score"] is None
    assert len(calls)==1


def test_material_ai_uncertainty_skips_final_decision(tmp_path,monkeypatch):
    calls=stub_ai(monkeypatch,dict.fromkeys(CATEGORIES,20),"recommended",
                  change_scores=lambda raw:raw["categories"][0]["uncertainty"].append("Conflicting liability note"))
    result=asyncio.run(risk_judgment.assess_risk(make_settings(tmp_path),sample_facts("low",AS_OF),read_docs(),AS_OF))
    assert result["decision"]["recommendation"]=="human_review_required"
    assert result["overall_score"] is None and len(calls)==1


def test_final_ai_may_escalate_even_when_score_available(tmp_path,monkeypatch):
    calls=stub_ai(monkeypatch,dict.fromkeys(CATEGORIES,20),"human_review_required")
    result=asyncio.run(risk_judgment.assess_risk(make_settings(tmp_path),sample_facts("low",AS_OF),read_docs(),AS_OF))
    assert result["overall_score"]==20 and result["decision"]["source"]=="gemini"
    assert result["decision"]["recommendation"]=="human_review_required" and len(calls)==2


@pytest.mark.parametrize("bad",["unconditional_high","missing_conditions","fake_citation","contradictory_uncertainty"])
def test_invalid_final_decision_escalates(tmp_path,monkeypatch,bad):
    scores=dict.fromkeys(CATEGORIES,90 if bad=="unconditional_high" else 50)
    decision="recommended" if bad=="unconditional_high" else "recommended_with_conditions"
    def change(raw):
        if bad=="unconditional_high": raw["deviation_note"]="Mock unsupported deviation"
        elif bad=="missing_conditions": raw["conditions"]=[]
        elif bad=="fake_citation": raw["evidence_ids"]=["fake/doc"]
        elif bad=="contradictory_uncertainty": raw["escalation_reasons"]=["Conflicting evidence"]
    stub_ai(monkeypatch,scores,decision,change_decision=change)
    result=asyncio.run(risk_judgment.assess_risk(make_settings(tmp_path),sample_facts("high",AS_OF),read_docs(),AS_OF))
    assert result["overall_score"] is not None
    assert result["decision"]["recommendation"]=="human_review_required" and result["decision"]["source"]=="system_escalation"


def test_ai_can_deviate_with_explanation(tmp_path,monkeypatch):
    stub_ai(monkeypatch,dict.fromkeys(CATEGORIES,20),"recommended_with_conditions",
            change_decision=lambda raw:raw.update(deviation_note="Mitigation of an identified material concern before engagement"))
    result=asyncio.run(risk_judgment.assess_risk(make_settings(tmp_path),sample_facts("low",AS_OF),read_docs(),AS_OF))
    assert result["classification"]=="low" and result["decision"]["recommendation"]=="recommended_with_conditions"


@pytest.mark.parametrize("stage",["category","decision"])
def test_provider_failure_escalates(tmp_path,monkeypatch,stage):
    stub_ai(monkeypatch,dict.fromkeys(CATEGORIES,12),"recommended")
    original=risk_judgment.generate
    async def broken(config,prompt,schema,**kw):
        if (stage=="category" and schema is risk_judgment.SCORE_SCHEMA) or (stage=="decision" and schema is risk_judgment.DECISION_SCHEMA):
            raise httpx.ReadTimeout("model timed out")
        return await original(config,prompt,schema,**kw)
    monkeypatch.setattr(risk_judgment,"generate",broken)
    result=asyncio.run(risk_judgment.assess_risk(make_settings(tmp_path),sample_facts("low",AS_OF),read_docs(),AS_OF))
    assert result["decision"]["recommendation"]=="human_review_required"
    assert (result["overall_score"] is None)==(stage=="category")


def test_citations_verified_and_conflicting_facts_excluded():
    chunks=risk_ai.make_chunks("credit_report","credit.pdf",[{"page":1,"source":"pdf_text","text":"Legal name: Demo Company\nRating: AA\nRating: B"}])
    cid=chunks[0]["id"]
    base={"document_type":"credit_report","entity":{"name":"Demo Company","chunk_id":cid,"quote":"Legal name: Demo Company"},"contradiction_detected":False}
    fact={"field":"credit_rating","year":None,"value":"AA","chunk_id":cid,"quote":"Rating: AA"}
    result,status,_=risk_ai.validate_facts({**base,"facts":[fact]},"credit_report","Demo Company",chunks,[2024,2025,2026])
    assert status=="read" and result["credit_rating"]["evidence"]["page"]==1
    fabricated={**fact,"quote":"Rating: AAA"}
    assert risk_ai.validate_facts({**base,"facts":[fabricated]},"credit_report","Demo Company",chunks,[])[0]=={}
    conflict={**fact,"quote":"Rating: B","value":"B"}
    facts,status,_=risk_ai.validate_facts({**base,"facts":[fact,conflict]},"credit_report","Demo Company",chunks,[])
    assert not facts and status=="conflicting"
    assert risk_ai.validate_facts({**base,"facts":[fact],"contradiction_detected":True},"credit_report","Demo Company",chunks,[])[1]=="conflicting"
    assert risk_ai.validate_facts({**base,"facts":[fact]},"credit_report","Other Vendor",chunks,[])[1]=="identity_unconfirmed"
    assert risk_ai.validate_facts({**base,"document_type":"insurance","facts":[fact]},"credit_report","Demo Company",chunks,[])[1]=="wrong_document"


def test_semantic_retrieval_then_keyword_fallback(tmp_path,monkeypatch):
    chunks=[{"id":"a","text":"General identity"},{"id":"b","text":"litigation disputes pending"},{"id":"c","text":"revenue turnover"}]
    async def embedding(config,texts,query):
        return [[0,1]] if query else [[0.7,0.7],[0,1],[1,0]]
    monkeypatch.setattr(risk_ai,"embed",embedding)
    retrieved,mode=asyncio.run(risk_ai.retrieve(make_settings(tmp_path),chunks,["litigation"],top_k=1))
    assert mode=="gemini_embeddings" and [c["id"] for c in retrieved]==["a","b"]
    async def broken(*args,**kwargs): raise httpx.ConnectError("offline")
    monkeypatch.setattr(risk_ai,"embed",broken)
    retrieved,mode=asyncio.run(risk_ai.retrieve(make_settings(tmp_path),chunks,["litigation"],top_k=1))
    assert mode=="keyword_fallback" and [c["id"] for c in retrieved]==["a","b"]


def test_extraction_from_actual_demo_pdf(tmp_path,monkeypatch):
    config=make_settings(tmp_path)
    vendor,pdfs=documents("low",AS_OF)
    text=PdfReader(io.BytesIO(pdfs["credit_report"])).pages[0].extract_text()
    assert vendor in text
    async def embed(*args,**kwargs): raise httpx.ConnectError("offline")
    async def generate(config,prompt,schema,*args,**kwargs):
        assert "Long-term issuer credit rating: AA" in prompt
        cid="credit_report:1:1"
        return {"document_type":"credit_report","entity":{"name":vendor,"quote":"Legal name: "+vendor,"chunk_id":cid},
                "contradiction_detected":False,
                "facts":[{"field":"credit_rating","year":None,"value":"AA","quote":"Long-term issuer credit rating: AA","chunk_id":cid}]}
    monkeypatch.setattr(risk_ai,"embed",embed)
    monkeypatch.setattr(risk_ai,"generate",generate)
    facts,doc=asyncio.run(risk_ai.extract_document(config,"credit_report",vendor,"credit.pdf",pdfs["credit_report"],expected_years(AS_OF)))
    assert doc["status"]=="read" and facts["credit_rating"]["value"]=="AA"


def test_vendor_risk_history_isolation_and_access(tmp_path,monkeypatch):
    config=replace(make_settings(tmp_path),mock_mode=False,gemini_api_key="fake-test-key")
    vendor,pdfs=documents("low",date.today())
    async def extracted(config,slot,vendor,filename,content,years):
        assert content.startswith(b"%PDF")
        return sample_facts("low",date.today())[slot], {"status":"read","retrieval":"test_fixture"}
    monkeypatch.setattr(risk_assessment,"extract_document",extracted)
    stub_ai(monkeypatch,dict.fromkeys(CATEGORIES,12),"recommended")
    with ReviewerClient(create_app(config)) as client:
        before=client.get("/api/submissions").json()
        assert client.get("/api/risk-assessments").status_code==404
        assert client.get("/api/vendor/risk-assessments").status_code==401
        client.post("/api/vendor/session").raise_for_status()
        files=[(slot,(slot+".pdf",data,"application/pdf")) for slot,data in pdfs.items()]
        data={"vendor_name":vendor}
        created=client.post("/api/vendor/risk-assessments",data=data,files=files)
        assert created.status_code==202,created.text
        aid=created.json()["id"]
        result=client.get("/api/vendor/risk-assessments/"+aid).json()
        assert result["status"]=="completed" and result["report"]["decision"]["recommendation"]=="recommended"
        assert len(client.get("/api/vendor/risk-assessments").json())==1
        assert client.get(f"/api/vendor/risk-assessments/{aid}/documents/balance_sheet").content==pdfs["balance_sheet"]
        assert client.get(f"/api/vendor/risk-assessments/{aid}/documents/balance_sheet").headers["content-disposition"].startswith("inline")
        review={"reviewer_name":"Reviewer","decision":"request_information","comments":"Need more evidence"}
        assert client.post(f"/api/vendor/risk-assessments/{aid}/review",json=review).status_code==404
        incomplete=client.post("/api/vendor/risk-assessments",data=data,files=[f for f in files if f[0]!="credit_report"])
        assert incomplete.status_code==202
        incomplete_id=incomplete.json()["id"]
        assert client.get(f"/api/vendor/risk-assessments/{incomplete_id}/documents/credit_report").status_code == 404
        assert client.get(f"/api/vendor/risk-assessments/{incomplete_id}").json()["report"]["decision"]["recommendation"]=="human_review_required"
        reviewed=client.post(f"/api/vendor/risk-assessments/{incomplete_id}/review",json=review)
        assert reviewed.status_code==404
        assert client.get("/api/submissions").json()==before
        token=client.cookies.get("zamp_vendor")
    with ReviewerClient(create_app(config)) as client:
        client.post("/api/vendor/session").raise_for_status()
        assert client.get("/api/vendor/risk-assessments").json()==[]
        assert client.get(f"/api/vendor/risk-assessments/{aid}").status_code==404
        assert client.get(f"/api/vendor/risk-assessments/{aid}/documents/balance_sheet").status_code==404
    with ReviewerClient(create_app(config)) as client:
        client.cookies.set("zamp_vendor",token,path="/api/vendor")
        assert len(client.get("/api/vendor/risk-assessments").json())==2


def test_financial_quote_numeric_containment():
    vendor="Demo Company"
    chunks=risk_ai.make_chunks("balance_sheet","balance.pdf",[{"page":1,"source":"pdf_text","text":"Legal name: Demo Company\nAll amounts in INR lakhs\nFY 2026 current assets: 90"}])
    cid=chunks[0]["id"]
    base={"document_type":"balance_sheet","entity":{"name":vendor,"chunk_id":cid,"quote":"Legal name: Demo Company"},"contradiction_detected":False}
    reading={"field":"current_assets","year":2026,"value":9_000_000,"chunk_id":cid,"quote":"FY 2026 current assets: 90"}
    facts,status,_=risk_ai.validate_facts({**base,"facts":[reading]},"balance_sheet",vendor,chunks,[2024,2025,2026])
    assert status=="read" and facts["current_assets:2026"]["value"]==9_000_000
    assert risk_ai.validate_facts({**base,"facts":[{**reading,"value":7_000_000}]},"balance_sheet",vendor,chunks,[2024,2025,2026])[0]=={}


def test_page_ocr_is_marked_and_cited(tmp_path,monkeypatch):
    from pypdf import PdfWriter
    pdf=PdfWriter()
    pdf.add_blank_page(width=100,height=100)
    stream=io.BytesIO()
    pdf.write(stream)
    async def generated(config,prompt,schema,pdf=None,tokens=8192):
        assert pdf.startswith(b"%PDF")
        return {"text":"Legal name: OCR Demo Company\nLong-term rating: AA"}
    monkeypatch.setattr(risk_ai,"generate",generated)
    pages=asyncio.run(risk_ai.read_pages(make_settings(tmp_path),stream.getvalue()))
    chunks=risk_ai.make_chunks("credit_report","scan.pdf",pages)
    ev=risk_ai.evidence_for({"chunk_id":chunks[0]["id"],"quote":"Long-term rating: AA"},{chunks[0]["id"]:chunks[0]})
    assert ev["source"]=="gemini_ocr" and ev["page"]==1


@pytest.mark.parametrize("slot,field,value,year,line,quote", [
    ("insurance", "insurance_expiry", "2028-01-01", None, "Expiry: 2025-01-01", None),
    ("credit_report", "credit_date", "2026-11-10", None, "Issued: 2023-11-10", None),
    ("credit_report", "credit_rating", "AA", None, "Rating: AA-", "Rating: AA"),
    ("risk_declaration", "experience_years", 9, None, "Experience: 2 years", None),
    ("profit_loss", "revenue", 10000, 2026, "FY 2024 revenue INR 10000", None),
    ("profit_loss", "net_profit", 10000, 2026, "FY 2026 profit INR -10000", "10000"),
    ("profit_loss", "net_profit", 2026, 2026, "FY 2026 profit INR -10000", None),
    ("profit_loss", "revenue", 10000, 2026, "FY 2026 revenue USD 10000", None),
])
def test_real_passage_does_not_validate_an_unsupported_value(slot, field, value, year, line, quote):
    chunks = risk_ai.make_chunks(slot, "source.pdf", [
        {"page": 1, "source": "pdf_text", "text": "Legal name: Demo Company\n" + line}])
    cid = chunks[0]["id"]
    raw = {"document_type": slot, "entity": {"name": "Demo Company", "chunk_id": cid, "quote": "Demo Company"},
           "contradiction_detected": False, "facts": [
               {"field": field, "value": value, "year": year, "quote": quote or line, "chunk_id": cid}]}
    assert not risk_ai.validate_facts(raw, slot, "Demo Company", chunks, [2026])[0]


def test_retrieval_is_local_even_when_chunk_ids_and_filenames_repeat(tmp_path, monkeypatch):
    async def offline(*args, **kwargs):
        raise httpx.ConnectError("offline")
    monkeypatch.setattr(risk_ai, "embed", offline)
    def retrieve(name, rating):
        pages = [{"page": i, "source": "pdf_text", "text": text} for i, text in enumerate(
            [f"Legal name: {name}", "Administrative notes", "Issuer rating: " + rating], 1)]
        chunks = risk_ai.make_chunks("credit_report", "same.pdf", pages)
        return asyncio.run(risk_ai.retrieve(make_settings(tmp_path), chunks, ["issuer rating"], top_k=1))[0]
    first = retrieve("Demo Company", "AA")
    second = retrieve("Demo Company Two", "B")
    assert [c["page"] for c in second] == [1, 3]
    ref = {"chunk_id": first[-1]["id"], "quote": first[-1]["text"]}
    assert risk_ai.evidence_for(ref, {c["id"]: c for c in second}) is None
    raw = {"document_type": "credit_report", "entity": {"name": "Demo Company",
           "chunk_id": second[0]["id"], "quote": "Demo Company"}, "contradiction_detected": False, "facts": []}
    assert risk_ai.validate_facts(raw, "credit_report", "Demo Company", second, [2026])[1] == "identity_unconfirmed"


def test_unconditional_recommendation_with_conditions_escalates(tmp_path, monkeypatch):
    stub_ai(monkeypatch, dict.fromkeys(CATEGORIES, 15), "recommended",
            change_decision=lambda raw: raw.update(conditions=["Renew coverage before work starts."]))
    report = asyncio.run(risk_judgment.assess_risk(make_settings(tmp_path), sample_facts("low", AS_OF), read_docs(), AS_OF))
    assert report["decision"]["recommendation"] == "human_review_required"


@pytest.mark.parametrize("quota, expected_calls", [(True, 1), (False, 2)])
def test_risk_retry_is_bounded_and_respects_quota(tmp_path, monkeypatch, quota, expected_calls):
    calls = []
    async def fail(*args):
        calls.append(1)
        if quota:
            httpx.Response(429, request=httpx.Request("POST", "https://example.test")).raise_for_status()
        raise httpx.ReadTimeout("network timeout")

    async def skip_delay(delay):
        assert 2 <= delay <= 2.5

    monkeypatch.setattr(risk_ai, "_generate_once", fail)
    monkeypatch.setattr(risk_ai, "_wait_before_retry", skip_delay)
    with pytest.raises(httpx.HTTPError):
        asyncio.run(risk_ai.generate(make_settings(tmp_path), "prompt", {}))
    assert len(calls) == expected_calls
