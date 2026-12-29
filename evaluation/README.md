# Vendor onboarding evaluation

This is a separate benchmark harness, not a development mode or a production API
feature. It exercises the real authenticated draft, upload, verification,
exception and revision endpoints in-process. Each scenario uses a fresh temporary
SQLite database and upload directory, a temporary reviewer credential, default AOP
rules and an outbox-only email setting. Existing reviewer sessions, vendor data,
uploads, and local AOP changes are not read or modified. No server needs to be running.

## Quick start (PowerShell)

From the repository root, with the existing Python environment active:

```powershell
python evaluation/run_evaluation.py
```

It generates a reusable synthetic dataset and runs the 20-case offline baseline.
The output prints the report directory. Open `report.md` in VS Code (Markdown
preview), `summary.json` for metrics, and `details.json` for individual expected vs
actual values, rule results, provider diagnostics, workflow assertions and failed
targets. All generated reports stay local and are Git-ignored.

Other useful commands:

```powershell
python evaluation/run_evaluation.py --list-cases
python evaluation/run_evaluation.py --generate-only
python evaluation/run_evaluation.py --case TC_012 --case TC_013
python evaluation/run_evaluation.py --strict
python -m pytest backend/tests evaluation/tests
```

The default completed run returns exit code 0 even with expectation failures
(the benchmark is designed to reveal them). `--strict` returns 1 if any scenario
fails; execution errors return 2 in both modes. The ordinary backend tests still
run independently.

## Live Gemini evaluation (uses API quota)

Use your existing `backend/.env` with `MOCK_MODE=false`,
`ENABLE_GEMINI_REVIEW=true`, `GEMINI_API_KEY` and `GEMINI_MODEL`.
Do not enter the API key into the command line. Start with one case:

```powershell
python evaluation/run_evaluation.py --mode live --case TC_001
```

To also test **blind bulk document classification** (the actual auto-classifier,
not filename hints), adding an extra provider request per input document:

```powershell
python evaluation/run_evaluation.py --mode live --case TC_001 --bulk
```

To run the entire live suite, explicitly opt in:

```powershell
python evaluation/run_evaluation.py --mode live --all
```

A full run normally needs **roughly 150 fresh document extraction requests**, plus
the existing bounded targeted field rereads and exception-advisory calls; bulk
classification adds about 143 more. Actual calls and tokens reported by the provider
are counted, including failed HTTP calls. Transient transport failures may add up to two retry requests per extraction call. No model fallback, token-budget change, or external email delivery has been introduced. There is no
automated cost estimate because model pricing and returned usage fields can vary.
A 503, quota error, unavailable extraction or malformed result is not scored as a success.

Offline mode injects fully labelled field readings into the real pipeline; it
doesn't pretend to run OCR or Gemini. The separate direct deterministic-rule
evaluation uses those same independent labels as input to the rule engine in
both modes. Live mode actually calls the currently configured model, then scores
the real extracted values and signals and the end-to-end decisions. Fresh
extraction metrics exclude inherited results. The optional bulk metric evaluates
classification without an expected slot; stage-two classification is measured
with its actual expected upload slot. These are different tasks.

## Dataset and coverage

`benchmark.py` is the version-controlled source of truth for the 20 scenarios,
visible field values, true classification, signal labels, expected checks and
decisions. `documents.py` renders the fictional documents locally. There are no
real vendor files or official logos. Documents are explicitly marked synthetic.
They aren't valid identity or banking credentials; IDs merely exercise the
app's syntax and checksum checks. Never submit them to a real service.

The first command generates
`evaluation/datasets/vendor-onboarding-v1/TC_001/documents/` and analogous
folders for every case, plus `expected.json`, correction files and a root
`manifest.json` with hashes. Generated files can be regenerated at any time
from the versioned source without asking anyone for new test documents. The
dataset fingerprint includes both scenario labels and rendered file hashes.
Use the same Python/Pillow versions when comparing across platforms; the raster
encoder can produce different bytes. If the fingerprint differs, first
establish a local baseline on that environment.

| Scenario | Cases | Principal expected checks |
|---|---|---|
| Complete packages | TC_001–003 | Required slots, all identifier formats, GST checksum/state/PAN linkage, dual GST evidence, name/holder checks, cross-document comparisons, positive duplicate checks, signatures/seals, cheque marking, MSME pair |
| Missing documents | TC_004–005 | Required bank letter and conditional MSME pair |
| Statutory identifiers | TC_006–008 | PAN mismatch, invalid GST checksum and support format, invalid CIN and mismatch |
| Banking | TC_009–010 | Wrong account and IFSC; exact identifier matching |
| Identity | TC_011–013 | Case/punctuation, legitimate corporate suffix abbreviation, genuinely different legal name with document-specific guidance |
| Signatures/stamps | TC_014–015 | Missing agreement signature and missing bank stamp |
| Document quality | TC_016–017 | Readable rotated/low-contrast scan, obscured PAN and no guessing |
| Classification | TC_018 | Correct content classification despite incorrect slot/filename |
| Revision lifecycle | TC_019–020 | Replacement/reuse, fresh rerun, immutable history and status-aware duplicate application |

The initial suite isn't exhaustive. It labels 43 stable rule targets (separate
document-specific checks count separately) and does not test every negative
branch. For example, address-level extraction isn't implemented in the current
schema; city/PIN-code matching cannot yet be measured. Further coverage should
include other invalid format branches, missing declaration fields, cross-vendor
shared accounts and uploaded file reuse, near-duplicate identities, mismatched
GST registrations across states, form and cheque signal failures, unusual file
security cases and non-default AOP policies (aliases, bank-letter age, and
policy/threshold changes). Existing unit tests cover some of these conditions.
The benchmark assesses the application's document consistency verification, not
government registry validation, identity authenticity, or digital signatures.

## Interpret the scores

- **Case pass**: all labelled deterministic and API decision/rule expectations,
  exception, integrity and workflow assertions (and live extraction / optional
  bulk assertions when enabled) match. Extra fail/review checks are failures.
- **Decision accuracy**: expected vs actual status; all completed initial and
  revision verifications count. Unfinished steps are reported separately.
- **Rule accuracy**: expected check statuses including penalties for unexpected
  fail/review checks. Critical mismatch detection is the fraction of explicitly
  labelled critical failures actually detected.
- **False rejection / unnecessary review / nonapproval**: denominators are the
  labelled valid verification steps. Unsafe approval denominator is the labelled
  non-approved steps.
- **Field accuracy**: only live mode; critical identifiers preserve leading
  zeros and exact characters, booleans retain type, GSTIN arrays ignore order,
  names normalize only case/whitespace. Known unreadable/absent requested
  critical fields are scored separately; an unavailable provider is a failure.
  Signature, stamp and cheque presence are scored separately, not interpreted
  as signature authenticity.
- **Exception resolution**: checks exact expected exception status/cause and
  requested document slots, plus report consistency with the actual rule
  matrix. AI advisory coverage is reported but free-text recommendation
  quality is **not** graded automatically.
- **Workflow**: verifies same case ID, document hashes/count, reuse vs fresh
  extraction, immutable parent result and duplicate preflight with no new AI
  extraction.
- **Performance**: in-process verification wall time including background
  completion; excludes frontend/user latency. Provider request count is measured
  at the HTTP boundary; token counts only include responses exposing usage.
  Offline runtime is not a real-world live processing benchmark.

Always inspect individual failures, coverage and execution errors. 20 synthetic
cases do not establish population accuracy or production readiness.

## Track improvements

A recorded initial offline summary is in
`baselines/offline-v1.json`. The 2026-12-29 baseline (the working-tree benchmark
against the existing application) found **18/20 scenarios passed**, 22/23
correct decisions, 9/9 critical mismatch checks detected, and 111/111 workflow
assertions. TC_012 marks an equivalent abbreviated company name as review;
TC_013 detects the different legal name but does not request the conflicting
PAN document. Both are intentionally preserved as failures.

For best comparisons, run a baseline on your own machine first. Then pass the
path of its summary after a targeted improvement:

```powershell
python evaluation/run_evaluation.py --compare evaluation/reports/<run-folder>/summary.json
```

Replace `<run-folder>` with the actual folder printed by the baseline. If the
fingerprint matches, you can also compare to the checked-in baseline:

```powershell
python evaluation/run_evaluation.py --compare evaluation/baselines/offline-v1.json
```

Comparison reports metrics and percentage-point changes, improved cases and
regressions. It requires the same mode, dataset fingerprint, case selection and
bulk setting. A live model change is allowed but is identified in the comparison.
Keep the original labels stable; when adding new scenarios or changing fixture
semantics, version the dataset and capture a separate baseline.

## Implementation files

- `benchmark.py`: case and label specification, independent fixture identifiers.
- `documents.py`: deterministic local PDF/scan generation and file hash manifest.
- `runner.py`: isolated FastAPI client, offline fixture and live HTTP instrumentation.
- `scoring.py`: stable rule ID mapping and ground-truth comparison.
- `reporting.py`: aggregated metrics, failure details, and baseline comparison.
- `run_evaluation.py`: CLI.
- `tests/`: renderer, scoring, isolation, revision and stubbed-provider regression tests.
