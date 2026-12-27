# Zamp PS-2 Vendor Onboarding Verification Pipeline

A local-first vendor onboarding MVP with deterministic document checks, an append-only review trail, and an optional Gemini extraction/review path. By default, the application runs in mock mode and does not need an API key.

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

To seed the three synthetic review examples, use the dashboard's **Seed demo data** button or call:

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/demo/seed
```

The SQLite database and uploaded files are created locally under `backend\data` and `backend\uploads`.

## Gemini mode

Mock mode is intended for offline development and demos; it does not extract data from arbitrary uploaded documents. Use the seeded examples for an offline demo. To extract real uploads with Gemini, edit `backend\.env`, set `MOCK_MODE=false`, keep `ENABLE_GEMINI_REVIEW=true`, and provide `GEMINI_API_KEY`. Set `GEMINI_MODEL` to choose a model. Never commit `.env` or a real API key.

The Gemini integration is optional; deterministic validation remains authoritative and does not call an LLM for exact ID comparisons, checksums, or duplicate lookups.

## MVP limitations

This prototype has no authentication or antivirus scanning. Keep it bound to localhost and do not expose it to an untrusted network. Live Gemini calls were not tested; mock mode is the default.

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
