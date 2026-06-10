"""FastAPI application: dashboard, deploy API and reverse proxy.

A single public URL serves everything:
    GET  /                      -> dashboard (upload UI)
    POST /api/deploy            -> upload a .zip and start it
    GET  /api/deployments       -> list deployments
    GET  /api/deployments/{id}/logs
    POST /api/deployments/{id}/stop
    POST /api/deployments/{id}/delete
    ANY  /d/{id}/...            -> reverse proxy into the running container
"""
from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path

import httpx
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response

from . import config, sandbox
from .deployer import DeployError, DeploymentManager

STATIC_DIR = Path(__file__).parent / "static"

app = FastAPI(title="Sandbox Hosting")
manager = DeploymentManager()

# Hop-by-hop headers that must not be forwarded by a proxy.
_HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailers", "transfer-encoding", "upgrade", "content-length", "host",
}


@app.on_event("startup")
async def _startup() -> None:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    app.state.docker_ok = sandbox.docker_available()
    if app.state.docker_ok:
        sandbox.ensure_network()
        app.state.egress_blocked = sandbox.ensure_egress_blocked()
    else:
        app.state.egress_blocked = False
    app.state.client = httpx.AsyncClient(timeout=30.0)
    app.state.reaper = asyncio.create_task(_reaper_loop())


@app.on_event("shutdown")
async def _shutdown() -> None:
    app.state.reaper.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await app.state.reaper
    await app.state.client.aclose()


async def _reaper_loop() -> None:
    while True:
        await asyncio.sleep(60)
        with contextlib.suppress(Exception):
            manager.reap_expired()


def _dep_public(dep) -> dict:
    return {
        "id": dep.id,
        "name": dep.name,
        "runtime": dep.runtime,
        "status": dep.status,
        "run_cmd": dep.run_cmd,
        "created_at": dep.created_at,
        "message": dep.message,
        "url": f"/d/{dep.id}/" if dep.status == "running" else None,
    }


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/healthz")
async def healthz() -> dict:
    return {
        "ok": True,
        "docker": app.state.docker_ok,
        "egress_blocked": app.state.egress_blocked,
        "running": manager.running_count(),
    }


@app.post("/api/deploy")
async def deploy(file: UploadFile = File(...), name: str = Form("")) -> JSONResponse:
    if not app.state.docker_ok:
        raise HTTPException(503, "Docker is not available on the host")
    filename = file.filename or ""
    if not filename.lower().endswith(".zip"):
        raise HTTPException(400, "Please upload a .zip file")
    data = await file.read()
    try:
        # Run the blocking build/run in a worker thread.
        dep = await asyncio.to_thread(manager.create, data, name or filename)
    except DeployError as exc:
        raise HTTPException(400, str(exc)) from exc
    return JSONResponse(_dep_public(dep))


@app.get("/api/deployments")
async def list_deployments() -> dict:
    return {"deployments": [_dep_public(d) for d in manager.list()]}


@app.get("/api/deployments/{dep_id}/logs")
async def get_logs(dep_id: str) -> dict:
    if not manager.get(dep_id):
        raise HTTPException(404, "Deployment not found")
    return {"logs": manager.logs(dep_id)}


@app.post("/api/deployments/{dep_id}/stop")
async def stop_deployment(dep_id: str) -> dict:
    if not manager.stop(dep_id):
        raise HTTPException(404, "Deployment not found")
    return {"ok": True}


@app.post("/api/deployments/{dep_id}/delete")
async def delete_deployment(dep_id: str) -> dict:
    if not manager.delete(dep_id):
        raise HTTPException(404, "Deployment not found")
    return {"ok": True}


@app.api_route(
    "/d/{dep_id}/{path:path}",
    methods=["GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS"],
)
async def proxy(dep_id: str, path: str, request: Request) -> Response:
    dep = manager.get(dep_id)
    if not dep:
        raise HTTPException(404, "Deployment not found")
    if dep.status != "running" or not dep.host_port:
        raise HTTPException(409, f"Deployment is not running (status: {dep.status})")

    url = f"http://127.0.0.1:{dep.host_port}/{path}"
    headers = {k: v for k, v in request.headers.items() if k.lower() not in _HOP_BY_HOP}
    body = await request.body()
    client: httpx.AsyncClient = app.state.client
    try:
        upstream = await client.request(
            request.method,
            url,
            params=request.query_params,
            headers=headers,
            content=body,
        )
    except httpx.ConnectError:
        raise HTTPException(502, "App is not listening yet. Check the logs.") from None
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"Upstream error: {exc}") from exc

    resp_headers = {
        k: v for k, v in upstream.headers.items() if k.lower() not in _HOP_BY_HOP
    }
    return Response(
        content=upstream.content,
        status_code=upstream.status_code,
        headers=resp_headers,
    )
