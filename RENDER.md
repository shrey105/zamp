# Render Free + Supabase Free

Use synthetic documents. Render serves React and FastAPI at one HTTPS origin. No disk or separate frontend service is required.

## 1. Supabase

1. Create a Free project. Save the database password. Choose a region near your Render service.
2. Under Storage create a **private** bucket named `vendor-documents`. Leave public access off and allow PDF, JPEG and PNG uploads up to at least 10 MiB each. No client access policies are needed.
3. Open **Connect ? Session pooler**. Copy the PostgreSQL URI for port **5432**. Substitute the percent-encoded database password and append `?sslmode=require`. Use the exact hostname and username shown. The application uses session settings, so do not select transaction pooling.
4. Copy the project URL and a backend-only key from Project Settings ? API Keys. Use a secret key (`sb_secret_...`) or legacy `service_role`. Never put either key in Vite variables. The app creates a private `zamp` schema automatically. Keep it out of the Data API exposed schemas.

## 2. Optional import before the first deployment

Skip this step to start empty. The importer requires a new destination without a `zamp` schema. Stop the local app, back up both SQLite files and uploads, and use the current database format. Only upload data you are authorized to transfer.

In a temporary local terminal, set `SUPABASE_DEPLOYMENT=true`, `DATABASE_URL`, `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` and `SUPABASE_BUCKET` from below. Keep the original local `DATABASE_PATH` and `UPLOAD_DIR` in backend/.env. From the repository root with the local virtual environment activated run

```sh
python -m pip install -r backend/requirements.txt
python -m backend.app.import_supabase
```

Close that terminal afterward. The importer reads SQLite in read-only mode, copies the linked files, checks their contents and imports the histories, AOP versions, feedback, tokens, outbox and risk records. It excludes reviewer login sessions. It does not copy browser cookies. A localhost vendor cannot reopen imported private history from a new Render browser session. Reviewers retain access to imported onboarding submissions. Existing links in old message bodies retain their original host. New links use the deployment URL.

## 3. Render

Create **New ? Web Service** using the GitHub branch containing these files. Choose **Docker**, **Free**, root directory blank, Dockerfile `./Dockerfile`, build context `.`, Docker Command blank, health check `/api/health`. No persistent disk. The image runs one Uvicorn worker on `0.0.0.0:$PORT`.

Set the following in Render Environment. Replace placeholders and keep secrets out of version control.

```dotenv
DATABASE_URL=postgresql://postgres.PROJECT_REF:ENCODED_PASSWORD@POOLER_HOST:5432/postgres?sslmode=require
SUPABASE_URL=https://PROJECT_REF.supabase.co
SUPABASE_SERVICE_ROLE_KEY=<backend-only key>
SUPABASE_BUCKET=vendor-documents
GEMINI_API_KEY=<live Gemini API key>
GEMINI_MODEL=gemini-3.1-flash-lite
RISK_EMBEDDING_MODEL=gemini-embedding-001
REVIEWER_PASSWORD=<random password of at least 12 characters>
```

The Docker image and app already supply these settings. Keep them in effect.

```dotenv
SUPABASE_DEPLOYMENT=true
MOCK_MODE=false
ENABLE_GEMINI_REVIEW=true
EMAIL_DELIVERY=outbox
REVIEWER_COOKIE_SECURE=true
PUBLIC_DEMO_LIMITS=true
REVIEWER_DEMO_MODE=false
ONBOARDING_DEMO_MODE=false
```

For repeat demo uploads set `ONBOARDING_DEMO_MODE=true`. Leave `PUBLIC_APP_URL` unset for Render's automatic `RENDER_EXTERNAL_URL`, or set it to your custom HTTPS origin. Do not copy local SMTP credentials. Hosted notifications are simulated and saved in PostgreSQL. Local development keeps SQLite, filesystem uploads and optional SMTP by default.

Deploy and check `/api/health` for `ok` and `gemini`. This checks both table sets. Private bucket access is checked at startup. Open `/vendor`, reload `/vendor/risk/new`, sign in at `/reviewer` and confirm a synthetic draft survives a redeploy.

## Free demo constraints

Render Free can sleep when idle. Keep the page open while processing and avoid deploying mid-verification. Background jobs and scheduled follow-ups cannot run during sleep. Supabase free storage and egress are limited. Gemini usage is billed or quota-limited separately. Set provider quotas. The single worker allows 120 writes/minute and 30 AI-related requests/hour shared across visitors, resetting on restart. One request can make multiple model calls. Upload defaults are 10 MiB/file, 100 pages/PDF, 20 megapixels/image and 50 MiB/request including form overhead. Use small batches on the free instance.

[Render Free](https://render.com/docs/free) ? [Supabase connection modes](https://supabase.com/docs/guides/database/connecting-to-postgres) ? [Private buckets](https://supabase.com/docs/guides/storage/buckets/fundamentals) ? [Supabase API keys](https://supabase.com/docs/guides/api/api-keys)
