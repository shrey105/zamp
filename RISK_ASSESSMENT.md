# AI-driven vendor risk assessment (case-study demo)

Risk assessment is available only in the vendor portal. Each browser sees its own assessments and documents. It never creates/updates onboarding submissions, approval decisions, AOP or reviewer-learning records. It uses existing authentication, PDF safety checks, Gemini configuration and SQLite, with a separate risk database and upload folder. No extra infrastructure or dependencies.

## Run and demonstrate

Start the same FastAPI and React app as described in README.md. To assess real documents, configure `MOCK_MODE=false`, `ENABLE_GEMINI_REVIEW=true`, `GEMINI_API_KEY`, and your supported `GEMINI_MODEL` in backend/.env. `RISK_EMBEDDING_MODEL` optionally overrides the default `gemini-embedding-001`.

Open the vendor portal at `/vendor`. Open **Risk assessment → New assessment**. Enter the vendor's exact legal name and upload one PDF per document type:

1. Audited balance sheets (three completed Indian financial years).
2. Profit and loss statements (three years).
3. Cash flow statements (three years).
4. Latest company credit report or long-term issuer rating (within 365 days).
5. Insurance certificate with expiry date.
6. Risk declaration covering compliance, litigation, relevant experience, business continuity, delivery performance, disclosed adverse information and customer references.

Combine multiple years within each financial PDF. Submit at least one document; incomplete submissions deliberately exercise the human-review path. The risk module keeps assessment history and source PDFs scoped to the vendor browser session. No existing vendor needs to be created first.

## AI / deterministic responsibilities

1. **Ingestion:** pypdf extracts text; Gemini OCR reads a page with insufficient extractable text. We retain filename, page, document slot, chunk ID and whether the reading came from OCR.
2. **Retrieval (RAG):** Gemini text embeddings and cosine similarity retrieve relevant chunks from credit, insurance and declaration documents. An isolated in-memory index is built per document, so another assessment cannot contribute evidence. If the embedding API is unavailable we use keyword retrieval and explicitly label it. Complete financial table context (bounded) is read rather than fragmenting financial data.
3. **Extraction:** Gemini reads the selected context into structured financial and qualitative facts with verbatim quotations. Python verifies quoted text exists in the selected chunk, document type, entity, expected years, supported numeric readings and conflicting records. This validation is not authentication or a semantic proof; OCR cites the transcription.
4. **Calculations:** Python computes annual current ratio, debt-to-equity, net profit margin, two-interval revenue CAGR, operating cash flow trend and count of non-positive years, credit report age, and insurance days remaining. Undefined ratios remain null. It does not turn these measurements into category risk scores.
5. **AI category judgment:** Gemini receives the available evidence, retrieved source passages and Python metrics, plus illustrative category guidance. The model supplies 0–100 category scores and evidence-linked risk/strength findings, reasoning, mitigations and material uncertainty. All category outputs are validated for range, unique category, and source IDs restricted to that category. Incomplete categories remain unscored.
6. **Weighted aggregation:** Python computes the weighted mean of all four valid AI category scores: financial 40%, compliance/legal 25%, operational 20%, reputation 15%. Lower scores mean lower risk; 0–30 low, above 30–60 medium, above 60–100 high. No overall score on material missing or contradictory evidence.
7. **AI final recommendation:** A separate Gemini call receives the actual Python-computed overall score and the validated findings. Gemini chooses recommended, recommended with conditions, not recommended, or human review required. Default guidance is low/recommended, medium/conditional, high/not recommended; justified deviations are permitted except unconditional recommendation for high risk. Conditions must be actionable and citations must be drawn from the scored findings. Only the AI assigns autonomous recommendations.
8. **Selective escalation:** Missing/stale/wrong-document evidence, unresolved contradictions, material AI uncertainty, malformed output or provider failure route to review, independent of any model confidence number. Available scores remain visible even if the final decision call fails. Escalated results identify unresolved evidence. Vendors cannot approve their own assessment. Any further human review takes place outside this demo.

The evidence coverage indicator measures the fraction of required fields supported in each category, weighted by category weight; it is not a calibrated AI confidence score.

## Demo tests and reusable documents

```powershell
python -m evaluation.risk_demo_documents --out backend/data/risk-demo
```

Every folder contains the appropriate legal name in vendor-name.txt and visibly synthetic PDFs. Dates follow the machine's date at generation.

| Profile | Expected demo band | Expected recommendation |
|---|---|---|
| low | Low | Recommended |
| medium | Medium | Recommended with conditions |
| high | High | Not recommended |
| incomplete | Incomplete (no credit report; no overall score) | Human review required |

Unlike the earlier deterministic scoring design, the precise scores are **not fixed**. The model should reason about the evidence. These are synthetic scenario targets, not real-world accuracy ground truth; deviations and provider failures must be reported transparently.

From repository root (uses the configured live Gemini API key, real extraction and RAG, temporary isolated SQLite databases, no actual emails):

```powershell
python -m evaluation.run_risk_evaluation --profile low --profile medium --profile high --profile incomplete --output backend/data/risk-live-report.json
```

If the API rate-limits consecutive assessments, append `--pause 60` to wait one minute between profiles. The reported processing times exclude these pauses. Risk generation retries a transient timeout or eligible network/server error once. HTTP 429 goes directly to review when a required reading or judgment is unavailable. The incomplete scenario requires successful reads for all five supplied PDFs and scores for the three unaffected categories, so an outage cannot count as a successful missing-credit demonstration.

For offline regressions and build:

```powershell
python -m pytest backend/tests/test_risk_assessment.py -q
python -m pytest backend/tests evaluation/tests -q
python evaluation/run_evaluation.py --mode offline
cd frontend
npm run build
```

Offline risk tests inject structured model outputs; they validate sourcing, numeric calculations, weighted aggregation, malformed AI responses, provider failure routes, vendor session isolation and persistence. They do not measure live extraction accuracy or AI judgment.

## Deliberate demo limitations

- Illustrative scoring guidance, not an approved CBRE model or externally validated risk rating. AI judgments can vary.
- Supplied documents/self-declarations only. No verified public sanctions, litigation, credit-bureau, or adverse-media search. Insurance coverage adequacy is not verified. The risk recommendation is a simulated decision, not onboarding approval.
- Current year-end assumption is March 31 and monetary inputs are INR. Numeric quote containment does not establish table semantics; verify units and years. OCR and retrieval may be imperfect.
- Existing provider configuration is unchanged. Risk-only structured output limits are sized for multi-year facts, findings and recommendation; no model fallback or new permanent dependencies.
- Single-process background jobs and persistence are sufficient for a demo; a server restart can interrupt a run. New risk assessments preserve old reports rather than updating an existing submission.
