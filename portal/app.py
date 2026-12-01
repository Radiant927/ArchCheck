"""Same-origin portal: serves the chat page and proxies /invocations.

The runtime API key never reaches the browser. Deploy this on a small ECS (or
FunctionGraph) and point RUNTIME_URL at the AgentArts runtime endpoint.
"""
import os
import re
import uuid
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask

APP_DIR = Path(__file__).resolve().parent
STATIC = APP_DIR / "static"

RUNTIME_URL = (os.environ.get("RUNTIME_URL") or "").rstrip("/")
RUNTIME_API_KEY = os.environ.get("RUNTIME_API_KEY") or ""
PORTAL_TOKEN = os.environ.get("PORTAL_TOKEN") or ""
TIMEOUT = float(os.environ.get("RUNTIME_TIMEOUT_S", "120"))

# 3D viewer: an OBS static-site URL in production, the repo copy for local dev.
VIEWER_BASE = (os.environ.get("VIEWER_BASE") or "").strip()
VIEWER_DIR = Path(os.environ.get("VIEWER_DIR")
                  or (APP_DIR.parent / "web" / "viewer"))
LOCAL_VIEWER = VIEWER_DIR.is_dir()

SESSION_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")

app = FastAPI(title="ArchCheck · AgentArts Portal")

if LOCAL_VIEWER and not VIEWER_BASE:
    app.mount("/viewer", StaticFiles(directory=str(VIEWER_DIR)), name="viewer")


def _session_id(request: Request, body: dict) -> str:
    sid = request.headers.get("X-Session-Id") or body.get("session_id") or ""
    if SESSION_RE.match(sid):
        return sid
    return "s-" + uuid.uuid4().hex[:24]


def _check_token(request: Request) -> None:
    if PORTAL_TOKEN and request.headers.get("X-Portal-Token") != PORTAL_TOKEN:
        raise HTTPException(status_code=401, detail="invalid portal token")


@app.get("/")
def index():
    return FileResponse(STATIC / "chat.html")


@app.get("/api/config")
def config():
    return {
        "ok": True,
        "runtime_configured": bool(RUNTIME_URL and RUNTIME_API_KEY),
        "token_required": bool(PORTAL_TOKEN),
        "viewer_base": VIEWER_BASE or ("/viewer/index.html" if LOCAL_VIEWER else ""),
    }


@app.get("/api/health")
def health():
    return {"ok": True, "runtime_configured": bool(RUNTIME_URL and RUNTIME_API_KEY)}


@app.post("/api/invoke")
async def invoke(request: Request):
    _check_token(request)
    if not RUNTIME_URL or not RUNTIME_API_KEY:
        return JSONResponse(
            {"ok": False, "error": "runtime_not_configured",
             "message": "Set RUNTIME_URL and RUNTIME_API_KEY on the portal."},
            status_code=503,
        )
    try:
        body = await request.json()
    except ValueError:
        return JSONResponse({"ok": False, "error": "invalid_json"}, status_code=400)

    sid = _session_id(request, body)
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {RUNTIME_API_KEY}",
        "X-Hw-Agentarts-Session-Id": sid,
    }
    if body.get("stream"):
        client = httpx.AsyncClient(timeout=None)
        upstream_request = client.build_request(
            "POST", RUNTIME_URL, json=body, headers=headers
        )
        try:
            upstream = await client.send(upstream_request, stream=True)
        except httpx.RequestError as exc:
            await client.aclose()
            return JSONResponse(
                {"ok": False, "error": "upstream_unreachable", "message": str(exc)},
                status_code=502,
            )

        async def cleanup():
            await upstream.aclose()
            await client.aclose()

        return StreamingResponse(
            upstream.aiter_raw(),
            status_code=upstream.status_code,
            media_type=upstream.headers.get("content-type", "text/event-stream"),
            background=BackgroundTask(cleanup),
        )

    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            upstream = await client.post(RUNTIME_URL, json=body, headers=headers)
    except httpx.RequestError as exc:
        return JSONResponse(
            {"ok": False, "error": "upstream_unreachable", "message": str(exc)},
            status_code=502,
        )
    try:
        data = upstream.json()
    except ValueError:
        return JSONResponse(
            {"ok": False, "error": "bad_upstream", "message": upstream.text[:500]},
            status_code=502,
        )
    return JSONResponse(data, status_code=upstream.status_code)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORTAL_PORT", "8081")))
