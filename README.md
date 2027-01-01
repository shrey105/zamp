# Zamp PS-2 Vendor Onboarding Verification Pipeline

A local-first vendor onboarding MVP with deterministic document checks, an append-only review trail, and an optional Gemini extraction/review path. By default, the application runs in mock mode and does not need an API key.

See [Render Free and Supabase Free deployment](RENDER.md) for hosted setup and the optional one-time import.

## Requirements

- Windows 10/11
- Python 3.11+
- Node.js 20+

## Setup (PowerShell)

From the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r backend\requirements.txt
Copy-Item backend\.env.example backend\.env
```

Before running the backend, set `REVIEWER_PASSWORD` in `backend/.env` to a unique password of at least 12 characters. Sign in with that password from **Reviewer sign in** at `/reviewer`. Vendors do not need the reviewer password. Do not commit it or reuse the Gemini API key.

If PowerShell blocks virtual-environment activation, run `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` in that terminal, then activate again.

In a second PowerShell terminal, install the frontend dependencies:

```powershell
Set-Location frontend
npm install
```

## Run the application

Start the backend from the repository root:

```powershell
.\.venv\Scripts\Activate.ps1
python -m uvicorn app.main:app --app-dir backend --reload --host 127.0.0.1 --port 8000
```

Start the frontend in another terminal:

```powershell
Set-Location frontend
npm run dev
```

Open <http://localhost:5173>. The Vite development server proxies `/api` requests to the backend at `http://127.0.0.1:8000`.

To seed the three synthetic review examples, sign in as a reviewer and use **Submissions → Seed demo data**. The direct API endpoint also requires a reviewer session:

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/demo/seed
```

The SQLite database and uploaded files are created locally under `backend\data` and `backend\uploads`.

## Vendor and reviewer demo experience

- The home page opens **My submissions** at `/vendor`. Start an application, upload documents individually or in bulk, confirm the proposed document types, and submit. Drafts and verification history remain accessible after refreshing or restarting the app.
- The vendor sees simple, real stage progress (received, reading, checking, preparing result, next steps), plain-language status and any requested corrections. Technical interruptions can be retried without re-uploading files. The vendor history can include previous verification revisions.
- The vendor portal uses a random HTTP-only, SameSite-Strict browser capability tied to roots created in that browser. It is not an email/PAN login. A clean browser or a cleared/expired cookie starts a separate empty portal; old reviewer-created cases are not claimed automatically. Scoped correction links still work independently.
- **Reviewer sign in** opens the password-protected workspace at `/reviewer`. Reviewers can see all cases, detailed reports, evidence, AI diagnostics, exception analysis, overrides, communications, and AOP learning. Vendor APIs return only a limited view of browser-owned cases, and cannot access reviewer-only operations.
- This is a local case-study demo, not production account management. No new external services or credentials are required.

## Reviewer workflows

- For a submission marked **Pending resubmit** or **Incomplete**, open its live run and generate a scoped resubmission link. The vendor portal only accepts the flagged document slots; previously accepted files and their extractions are reused in a new child submission. The child run exposes a before/after comparison.
- In **AOP rules**, draft a rule from a plain-English note. Mock mode uses a deterministic parser; live mode uses the configured Gemini model. Review the typed patch and regression replay before merging. Regressions require explicit acknowledgement, and a proposal cannot merge if the active AOP version changed since it was drafted.
- Use **Reviewer feedback** on a completed exception to save a disagreement without changing the decision. **Reviewer decision** also records the analysis when overriding a result. Gemini receives the finding codes, messages, decision and reviewer note. Leave sensitive identifiers out of the note. Mock mode labels its local classification as Demo.
- To try alias learning, choose a flagged legal name or bank holder and enter “I verified the flagged name as this vendor’s trading alias.” A single disputed name can become a vendor-specific draft. For ambiguous names use the verified alias fields on the decision form. New aliases require a valid source PAN. A feedback note such as “Require bank letters no older than 90 days” can propose a new or stricter age limit across vendors.
- Open **Review proposed learning**, inspect the scope and dry run, then **Approve and merge** or **Reject**. Run a new verification to see which checks passed using approved learning. History is preserved. Technical failures, extraction errors, policy deviations and unavailable analysis do not generate feedback drafts. Run `python -m pytest backend/tests/test_feedback.py` for an isolated demonstration without Gemini calls.
- Supported proposal operations cover verified name aliases, configured name/retry thresholds, bank-letter age, MSME document pairing, bank-letter trade names, agreement signatures, and CBRE-form stamps. Requests outside this configuration scope remain unsupported drafts.

## Gemini mode

Mock mode is intended for offline development and demos; it does not extract data from arbitrary uploaded documents. Use the seeded examples for an offline demo. To extract real uploads with Gemini, edit `backend\.env`, set `MOCK_MODE=false`, keep `ENABLE_GEMINI_REVIEW=true`, and provide `GEMINI_API_KEY`. Set `GEMINI_MODEL` to choose a model. Never commit `.env` or a real API key.

The Gemini integration is optional; deterministic validation remains authoritative and does not call an LLM for exact ID comparisons, checksums, or duplicate lookups.

## MVP limitations

The reviewer workspace requires a locally configured password and a persistent, expiring HTTP-only session cookie; vendor resubmission links grant only scoped access. This is a shared reviewer account, not production-grade per-user identity, RBAC, or antivirus scanning. Keep it bound to localhost and do not expose it to an untrusted network. Live Gemini document extraction and AOP drafting are optional; mock mode is the default.

## Tests

From the repository root with the virtual environment active:

```powershell
python -m pytest backend\tests
```

Run a frontend production build:

```powershell
Set-Location frontend
npm run typecheck
npm run build
```

## AI onboarding automation (feature branch)

### Walk through the new workflow

1. Start a new submission. Enter the declared contact and company details.
2. Use **Smart bulk upload** for separate PDF/JPG/PNG files or a combined PDF. In live mode, Gemini identifies document types and page ranges. The server checks that every page appears exactly once and splits the PDF into separate files. Preview the ranges, correct any types and confirm to save. **Keep PDF together** restores a single document that was split incorrectly. If the ranges are wrong, clear the batch and upload separate files. Each batch can contain up to 32 documents after splitting. Mock mode only offers filename hints.
3. Submit the package. The dashboard immediately opens the processing run (HTTP 202) and reads actual persisted lifecycle events every second. Review extraction/retry results, the rule matrix, and the recorded decision.
4. Review **Exception resolution**. Gemini may suggest a possible cause or an action for an existing failed/review check, but cannot change a rule, a decision, or a resubmission scope. Deterministic guidance is used if AI is disabled/unavailable.
5. Review **Vendor communication**. Correctable missing/invalid documents can automatically generate a scoped link and a personalized notification with the exact slots to replace. Cross-vendor duplicates and identity/banking mismatches go to reviewer attention instead of being automatically resolved. The actual email content is built from deterministic rules; Gemini may select a safe wording style, and its unrestricted proposals stay reviewer-facing.
6. Open the link in a separate window and upload the requested corrections. The child run is created immediately, reuses unchanged files and extractions, and shows its own live timeline. The vendor portal does not expose the reviewer dashboard link.

### Intelligent extraction retries

The extraction service checks PAN, GSTIN, CIN, Udyam, IFSC and account-number evidence against existing deterministic format functions. It makes a targeted second reading for missing/invalid identifiers; on images it can use a contrast-enhanced copy, while retaining the original file unchanged. The active AOP's GSTIN retry budget (0–2) is shared across GST documents, including retained retry history. Other supported slots get at most one retry. Each retry has a separate cache key and records the field readings, source, and recovery status. Already-valid values are not overwritten. The model must never construct a valid-looking identifier from a checksum or replace a valid mismatch. Unresolved extraction uncertainty goes to human review; deterministic hard failures remain authoritative.

### Vendor communications and follow-ups

### Vendor email setup

By default, `EMAIL_DELIVERY=outbox` records simulated messages in the reviewer report. The recipient is a contact for that application only. A shared inbox can receive updates for many vendors. Every revision uses its own submission reference, and the latest correction email lists only outstanding documents. Keep correction links private because they authorize document replacement.

For Gmail delivery, enable Google 2-Step Verification and [create an app password](https://myaccount.google.com/apppasswords). Set these values in your local `backend/.env` and restart the backend.

```dotenv
MOCK_MODE=false
EMAIL_DELIVERY=smtp
PUBLIC_APP_URL=https://your-demo-host.example
SMTP_HOST=smtp.gmail.com
SMTP_PORT=587
SMTP_USERNAME=your-address@gmail.com
SMTP_PASSWORD=your-app-password
SMTP_FROM=your-address@gmail.com
```

Replace the example URL with the reachable HTTPS frontend origin that serves the portal and proxies /api. SMTP requires HTTPS links and uses STARTTLS. Never commit credentials. Use synthetic documents for this demo. Set `EMAIL_DELIVERY=outbox` and restart to stop live delivery. Failed delivery is recorded on the submission and does not change the verification result.

An in-process worker checks the outbox and outstanding active tokens every minute while the server is running. It records one reminder after 48 hours and one escalation after five days if no child has been submitted. Duplicate notifications of the same decision/type are suppressed per submission. Simulated or successfully sent initial notices are eligible; no recipient, SMTP failure or unknown delivery is explicitly recorded instead of claiming delivery. The workflow does not automatically resend on an ambiguous SMTP outcome.

### Architecture and limits

- No LangGraph dependency is needed: the workflow uses typed FastAPI services, bounded conditional retry loops, and human-controlled AOP changes.
- `POST /api/ingestion/classify` returns suggestions; documents must still pass normal validation/extraction during submission. Mixed-document PDFs need manual splitting; AI slot suggestions are not accepted as verification.
- The frontend creates and saves a persistent draft, then starts asynchronous verification using `POST /api/submissions/{id}/verify`. Scoped uploads use `POST /api/resubmit/{token}?live=true`. The earlier submission API remains available to authenticated reviewers.
- SQLite stores `run_events`, `exception_reports`, and `vendor_messages`. The initial and scoped live jobs use FastAPI background tasks in one process, not a durable distributed queue. If the process restarts during a run, it marks the job interrupted and does not claim completion. Saved draft/revision files remain available for a reviewer to reopen and rerun; older legacy runs that never persisted their inputs may still need the missing files. Keep one server worker for this MVP.
- Live Gemini and SMTP need your own credentials. Tests exercise mocked model outputs, not real provider accuracy or mail delivery. Production use still requires authentication, access-controlled storage, malware scanning, consent, reliable queueing, and delivery reconciliation.

### Testing live document ingestion

1. In `backend/.env`, use `MOCK_MODE=false`, `ENABLE_GEMINI_REVIEW=true`, and a model enabled for your own API key (for example, `GEMINI_MODEL=gemini-3.1-flash-lite` if available).
2. Restart the backend, open **New submission**, and click **Test Gemini**. This makes one real request using a generated blank PDF and the same structured-output extraction endpoint; it does not send vendor documents or expose the API key.
3. Leave **Extract vendor declarations from the uploaded form** enabled and upload the completed CBRE vendor form and supporting files separately. The form is the independent source of declared details; supporting files are checked against it. Enter a contact email for notifications. You can reuse the same address for different vendors. The application checks syntax and the mail domain on submission without verifying mailbox ownership. In the result, expand **Vendor form declarations** and read the execution timeline.
4. HTTP errors, incomplete responses, and malformed model output are reported explicitly; unavailable evidence produces reviewer attention rather than fabricated identifier mismatches. Transient transport failures receive at most two additional attempts (2s and 4s exponential backoff with jitter; bounded Retry-After is respected). Permanent request/configuration failures and invalid model responses are not retried. No model fallback is performed. The existing bounded targeted field re-reading is retained. Document extraction still uses 400 output tokens; AOP drafting remains at 1200. The new prompt version ignores old extraction cache results, and uncertain/incomplete responses are not cached.

For ordinary repeated tests, reopen the existing vendor case from **Submissions**, then use **Rerun verification**; no new PDFs, database reset, or duplicate-rule bypass is necessary. Use isolated database/upload paths only when you deliberately need an independent clean test workspace. For example, add these lines to `backend/.env` (replace any existing entries), then restart the backend:

```dotenv
DATABASE_PATH=backend/data/test-run-01.sqlite3
UPLOAD_DIR=backend/uploads/test-run-01
```

Use a new suffix for another independent test. Remove these overrides to return to the normal database. Existing submissions are not reprocessed automatically.


## Vendor case lifecycle

- **New submission** immediately creates a SQLite-backed draft. Confirmed file selections and metadata changes autosave (wait for “Draft saved”; **Save draft** also saves explicitly). Unconfirmed bulk mappings and in-flight edits are not yet stored. Reopen drafts via **Submissions** or the saved URL.
- **Submissions** defaults to the latest revision of each case. Search by vendor name, PAN, contact email, or run ID. **All revisions** shows earlier decisions and documents. Use the same DATABASE_PATH and UPLOAD_DIR in every browser/terminal; reopening in another browser requires sign-in, not a new submission.
- **Replace documents** creates a draft revision of the same case, preserving the original run and file references. Remove or replace a specific saved file; new GST certificates are appended unless an existing one is explicitly removed. Verify the revision. Unchanged readable evidence is reused, not sent to Gemini again.
- **Reprocess failed documents** creates a same-case revision using the saved files, retains successful extraction checkpoints, and reads only failed or unfinished documents. Technical extraction failures are reported separately from business decisions; vendor correction links and automatic vendor notifications wait for recovery.
- **Rerun verification** creates a revision using all files already saved and explicitly bypasses the extraction cache. It uses the same bounded transport retry policy and does not change token budgets. Reopening interrupted and rejected cases requires the reviewer to record a reason. Approved cases are locked against ordinary replacement but authorized reviewers may explicitly rerun verification.
- Exact vendor-form hashes identify existing unfinished or completed cases before Gemini is called; after extraction, matching structurally valid PANs also flag candidate cases. A new matching application is retained as a **duplicate candidate**, excluded from vendor registration/normal cross-vendor checks, and shows the current matching case/status. No automatic merging or disclosure to unauthorized applicants occurs. If older versions of the application already created separate historical duplicate cases, those remain intact and can still trigger genuine duplicate checks; reviewers must review them rather than silently merge/delete them.
- The browser session uses a random cookie (HTTP-only, SameSite-Strict, seven-day expiry); only its hash and a credential-binding value are stored. Changing REVIEWER_PASSWORD invalidates old sessions. Use REVIEWER_COOKIE_SECURE=true for HTTPS only. Vendor tokens remain single-use for uploading their requested slots and can retrieve a limited status receipt until expiry, never reviewer records. Restarting the backend marks interrupted runs as failed while retaining saved inputs.
- This is a localhost MVP, not separate named reviewer accounts or multi-tenant authorization. Production use requires HTTPS, individual reviewer identity/roles, per-tenant access, security review and stronger operational controls.

### PDF upload safety

A PDF containing the recognized catalog-level C2PA Content Credentials manifest (as used by the synthetic test documents) can be accepted without rewriting its original bytes. The validator checks the narrow attachment structure and uncompressed JUMBF container shape; it does not authenticate the credential, verify a signature, or trust claims inside it. Other embedded files, executable actions, JavaScript, encrypted and malformed PDFs remain rejected. Upload errors identify the filename and document slot when available, and a failed draft upload does not remove the saved documents.

## Automated quality benchmark

The separate [evaluation framework](evaluation/README.md) generates 20 reusable
synthetic vendor cases, evaluates the existing authenticated workflow in isolated
databases, and reports decision/check accuracy, exceptions, revisions and (with
explicit live opt-in) Gemini extraction quality and provider usage. Run from the
repository root:

```powershell
python evaluation/run_evaluation.py
```

For the real extraction path start with `python evaluation/run_evaluation.py --mode live --case TC_001`.
It uses your existing Gemini configuration. The offline run never calls Gemini,
modifies your vendor database, or sends email.

## Repeating a demo

Set `ALLOW_DUPLICATE_DEMO_SUBMISSIONS=true` in the backend environment and restart the service. Choose **New application** for each run. This setting skips cross-application duplicate checks across all browser sessions, including matches against imported records. Each new run uses its own application ID, performs fresh extraction and applies the current approved AOP rules. This can increase Gemini usage. Checks within the application and browser access restrictions still apply.

Leave the flag unset or false for normal duplicate prevention. The older `ONBOARDING_DEMO_MODE` setting only makes similar names advisory.

## Standalone vendor risk assessment

Open **Risk assessment** in the vendor portal at `/vendor/risk`. Reports and PDFs belong to the browser session that created the assessment. Earlier reviewer-only records stay private.

See [RISK_ASSESSMENT.md](RISK_ASSESSMENT.md) for the hybrid AI/RAG workflow, reusable synthetic documents, autonomous recommendations and isolated live smoke tests.
