"""Local reviewer workspace access; scoped vendor links are separate bearer capabilities."""
import hashlib
import hmac
import secrets
import time
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .db import connect, transaction

COOKIE = "zamp_reviewer"
TTL = 7 * 24 * 60 * 60


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def install_auth(application, config):
    # Only the reviewer password is configured locally. No default password or mock-mode bypass.
    attempts = []  # local single-process rate limit; no secrets recorded

    def configured():
        minimum = 3 if config.reviewer_demo_mode else 12
        return len(config.reviewer_password) >= minimum

    def authenticated(request):
        token = request.cookies.get(COOKIE)
        if not configured() or not token or len(token) > 256:
            return False
        with connect(config.database_path) as connection:
            row = connection.execute("SELECT credential_hash,expires_at FROM reviewer_sessions WHERE token_hash=?",
                                     (digest(token),)).fetchone()
        return bool(row and row["expires_at"] > time.time() and
                    hmac.compare_digest(row["credential_hash"], hmac.new(config.reviewer_password.encode(),token.encode(),hashlib.sha256).hexdigest()))

    @application.middleware("http")
    async def protect(request: Request, call_next):
        path = request.url.path.rstrip("/")
        if not path.startswith("/api/"):
            return await call_next(request)
        # Use the browser's same-origin signal plus explicit origin checks. Vite proxies
        # localhost:5173 to :8000 (Host may be rewritten by a proxy).
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            origin = request.headers.get("origin")
            trusted = {request.url.netloc, urlsplit(config.public_app_url).netloc}
            if request.headers.get("sec-fetch-site") == "cross-site" or (origin and urlsplit(origin).netloc not in trusted):
                return JSONResponse({"detail": "Cross-origin request refused"}, 403)
        public = path in {"/api/health", "/api/auth/session", "/api/auth/login", "/api/auth/logout"}
        scoped = path.startswith("/api/resubmit/") and (len(path.split("/")) == 4 or
            (len(path.split("/")) == 5 and path.endswith("/receipt") and request.method == "GET"))
        vendor_portal = path.startswith("/api/vendor/")
        if not public and not scoped and not vendor_portal:
            if not configured():
                return JSONResponse({"detail": "Set REVIEWER_PASSWORD (at least 12 characters) in backend/.env and restart."}, 503)
            if not authenticated(request):
                return JSONResponse({"detail": "Reviewer sign-in required"}, 401)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @application.get("/api/auth/session")
    def session(request: Request):
        return {"authenticated": authenticated(request), "configured": configured()}

    class Login(BaseModel):
        password: str = Field(max_length=512)

    @application.post("/api/auth/login")
    def login(payload: Login, request: Request):
        if not configured():
            return JSONResponse({"detail": "Configure REVIEWER_PASSWORD first (at least 12 characters)."}, 503)
        now = time.time()
        attempts[:] = [t for t in attempts if t > now - 60]
        if len(attempts) >= 10:
            return JSONResponse({"detail": "Too many attempts; wait one minute."}, 429)
        if not hmac.compare_digest(digest(payload.password), digest(config.reviewer_password)):
            attempts.append(now)
            return JSONResponse({"detail": "Invalid reviewer password"}, 401)
        attempts.clear()
        token = secrets.token_urlsafe(32)
        with transaction(config.database_path) as connection:
            connection.execute("DELETE FROM reviewer_sessions WHERE expires_at<=?", (int(now),))
            old = request.cookies.get(COOKIE)
            if old:
                connection.execute("DELETE FROM reviewer_sessions WHERE token_hash=?", (digest(old),))
            connection.execute("INSERT INTO reviewer_sessions VALUES(?,?,?)",
                               (digest(token), hmac.new(config.reviewer_password.encode(),token.encode(),hashlib.sha256).hexdigest(), int(now) + TTL))
        response = JSONResponse({"authenticated": True, "configured": True})
        response.set_cookie(COOKIE, token, max_age=TTL, httponly=True, secure=config.reviewer_cookie_secure,
                            samesite="strict", path="/")
        return response

    @application.post("/api/auth/logout")
    def logout(request: Request):
        token = request.cookies.get(COOKIE)
        if token:
            with transaction(config.database_path) as connection:
                connection.execute("DELETE FROM reviewer_sessions WHERE token_hash=?", (digest(token),))
        response = JSONResponse({"authenticated": False})
        response.delete_cookie(COOKIE, path="/", httponly=True, secure=config.reviewer_cookie_secure, samesite="strict")
        return response
