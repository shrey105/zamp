FROM node:22-bookworm-slim AS frontend
WORKDIR /ui
COPY frontend/package*.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim-bookworm
WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PORT=10000 \
    MOCK_MODE=false EMAIL_DELIVERY=outbox SUPABASE_DEPLOYMENT=true \
    REVIEWER_COOKIE_SECURE=true PUBLIC_DEMO_LIMITS=true FRONTEND_DIST=/app/dist
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/ ./backend/
COPY --from=frontend /ui/dist ./dist
EXPOSE 10000
CMD ["sh","-c","exec uvicorn backend.app.main:app --host 0.0.0.0 --port \"$PORT\" --workers 1 --no-access-log"]
