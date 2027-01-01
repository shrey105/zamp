"""Private files accessed only after the existing API ownership checks."""
import logging
import os
import re
from functools import lru_cache

import httpx
from fastapi import HTTPException, Response
from fastapi.responses import FileResponse

from .db import hosted


@lru_cache(maxsize=1)
def client():
    url = os.environ["SUPABASE_URL"].rstrip("/")
    if not url.startswith("https://") and not url.startswith("http://127.0.0.1:"):
        raise RuntimeError("Use an HTTPS Supabase URL")
    key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    headers = {"apikey": key}
    if not key.startswith("sb_secret_"):
        headers["Authorization"] = "Bearer " + key
    return httpx.Client(base_url=url + "/storage/v1/", headers=headers, timeout=30)


def bucket():
    name = os.getenv("SUPABASE_BUCKET", "vendor-documents")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,62}", name):
        raise RuntimeError("Invalid storage bucket")
    return name


def check_bucket():
    result = client().get("bucket/" + bucket())
    if not result.is_success or result.json().get("public") is not False:
        raise RuntimeError("A reachable private Supabase bucket is required")


def object_key(path):
    key = ("risk_assessments/" + path.parent.name + "/" + path.name
           if path.parent.parent.name == "risk_assessments" else "onboarding/" + path.name)
    if not re.fullmatch(r"onboarding/[0-9a-f-]{36}|risk_assessments/[0-9a-f-]{36}/[a-z0-9_]+[.]pdf", key):
        raise ValueError("Invalid stored document key")
    return bucket() + "/" + key


def request(method, url, **kwargs):
    try:
        result = client().request(method, url, **kwargs)
    except httpx.HTTPError:
        raise HTTPException(503, "Document storage unavailable. Please retry.") from None
    if method == "GET" and (result.status_code == 404 or
                            (result.status_code == 400 and "not found" in result.text.lower())):
        raise FileNotFoundError("Stored document missing")
    if not result.is_success:
        raise HTTPException(503, "Document storage unavailable. Please retry.")
    return result.content


def save(path, content):
    if hosted():
        mime = ("application/pdf" if content.startswith(b"%PDF") else
                "image/png" if content.startswith(b"\x89PNG") else "image/jpeg")
        request("POST", "object/" + object_key(path), content=content,
                headers={"Content-Type": mime, "x-upsert": "false"})
    else:
        with path.open("xb") as output:
            output.write(content)


def read(path):
    if hosted():
        return request("GET", "object/authenticated/" + object_key(path))
    return path.read_bytes()


def discard(path):
    if hosted():
        try:
            request("DELETE", "object/" + object_key(path))
        except HTTPException:
            logging.warning("Could not remove an uncommitted storage object")
    else:
        path.unlink(missing_ok=True)


def preview(path, media_type, headers):
    if not hosted():
        if not path.is_file():
            raise HTTPException(404, "Document file not found")
        return FileResponse(path, media_type=media_type, headers=headers)
    try:
        return Response(read(path), media_type=media_type, headers=headers)
    except FileNotFoundError:
        raise HTTPException(404, "Document file not found") from None
