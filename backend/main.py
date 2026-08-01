"""FastAPI application: web UI + REST + live run stream."""
from __future__ import annotations

import json
import queue
import shutil
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

from fastapi import BackgroundTasks, FastAPI, Form, HTTPException, UploadFile, File
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .config import settings
from .llm import get_provider
from .models import RunConfig
from .pipeline import Pipeline, new_run_id
from .runner import PlaywrightRunner

app = FastAPI(title="AI Test Automation Platform", version="1.0.0")
app.add_middleware(
    CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"]
)

# ---------------------------------------------------------------------------
# In-memory run registry (runs themselves are persisted on disk)
# ---------------------------------------------------------------------------
class RunHandle:
    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        self.queue: "queue.Queue[dict]" = queue.Queue()
        self.events: List[dict] = []
        self.status = "queued"
        self.thread: Optional[threading.Thread] = None

    def emit(self, event: dict) -> None:
        self.events.append(event)
        if event.get("type") == "done":
            self.status = event.get("status", "done")
        self.queue.put(event)


RUNS: Dict[str, RunHandle] = {}
_lock = threading.Lock()


def _run_dir(run_id: str) -> Path:
    path = (settings.runs_dir / run_id).resolve()
    if not str(path).startswith(str(settings.runs_dir)):
        raise HTTPException(400, "Invalid run id")
    return path


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------
@app.get("/api/health")
def health() -> dict:
    provider = get_provider()
    runner = PlaywrightRunner()
    available = provider.available()
    return {
        "ok": True,
        "provider": provider.name,
        "model": provider.model,
        "llm_available": available,
        "llm_hint": (
            "Connected" if available else
            f"{provider.name} unreachable - the deterministic parser will be used"
        ),
        "node": runner.npm_available(),
        "playwright_deps": runner.deps_installed(),
        "browsers": runner.browsers_installed(),
        "browser": settings.browser,
        "headless": settings.headless,
    }


@app.post("/api/runs")
async def create_run(
    background: BackgroundTasks,
    base_url: str = Form(...),
    username: str = Form(""),
    password: str = Form(""),
    requirements: str = Form(""),
    browser: str = Form(""),
    headless: str = Form("true"),
    screenshots: str = Form("every-step"),
    dry_run: str = Form("false"),
    excel: Optional[UploadFile] = File(None),
) -> dict:
    base_url = base_url.strip()
    if not base_url:
        raise HTTPException(400, "A URL is required")
    if not base_url.startswith(("http://", "https://")):
        base_url = "https://" + base_url
    if not requirements.strip() and excel is None:
        raise HTTPException(400, "Provide requirements text, a spreadsheet, or both")

    run_id = new_run_id()
    run_dir = _run_dir(run_id)
    run_dir.mkdir(parents=True, exist_ok=True)

    excel_path: Optional[str] = None
    if excel is not None and excel.filename:
        if not excel.filename.lower().endswith((".xlsx", ".xlsm", ".xltx")):
            raise HTTPException(400, "Upload an .xlsx file")
        dest = run_dir / f"input-{Path(excel.filename).name}"
        with dest.open("wb") as fh:
            shutil.copyfileobj(excel.file, fh)
        excel_path = str(dest)

    config = RunConfig(
        base_url=base_url,
        username=username,
        password=password,
        requirements=requirements,
        excel_path=excel_path,
        headless=headless.lower() != "false",
        browser=(browser or settings.browser),
    )

    handle = RunHandle(run_id)
    with _lock:
        RUNS[run_id] = handle

    def worker() -> None:
        handle.status = "running"
        Pipeline(on_event=handle.emit).run(
            config, run_id=run_id, execute=dry_run.lower() != "true", screenshots=screenshots
        )

    thread = threading.Thread(target=worker, name=f"run-{run_id}", daemon=True)
    handle.thread = thread
    thread.start()

    return {"run_id": run_id, "stream": f"/api/runs/{run_id}/events"}


@app.get("/api/runs/{run_id}/events")
def stream_events(run_id: str) -> StreamingResponse:
    handle = RUNS.get(run_id)
    if handle is None:
        raise HTTPException(404, "Unknown run")

    def gen():
        # replay anything that happened before the client connected
        for event in list(handle.events):
            yield f"data: {json.dumps(event)}\n\n"
            if event.get("type") == "done":
                return
        last_ping = time.time()
        while True:
            try:
                event = handle.queue.get(timeout=1.0)
            except queue.Empty:
                if time.time() - last_ping > 15:
                    last_ping = time.time()
                    yield ": keep-alive\n\n"
                if handle.status not in {"queued", "running"}:
                    return
                continue
            yield f"data: {json.dumps(event)}\n\n"
            if event.get("type") == "done":
                return

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"},
    )


@app.get("/api/runs/{run_id}")
def get_run(run_id: str) -> JSONResponse:
    path = _run_dir(run_id) / "summary.json"
    if not path.exists():
        handle = RUNS.get(run_id)
        if handle is None:
            raise HTTPException(404, "Unknown run")
        return JSONResponse({"run_id": run_id, "status": handle.status, "events": handle.events[-50:]})
    return JSONResponse(json.loads(path.read_text(encoding="utf-8")))


@app.get("/api/runs")
def list_runs(limit: int = 25) -> List[dict]:
    out: List[dict] = []
    for d in sorted(settings.runs_dir.glob("*"), reverse=True):
        summary = d / "summary.json"
        if not summary.exists():
            continue
        try:
            data = json.loads(summary.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        out.append(
            {
                k: data.get(k)
                for k in ("run_id", "status", "base_url", "started_at", "total", "passed", "failed", "duration_ms")
            }
        )
        if len(out) >= limit:
            break
    return out


@app.delete("/api/runs/{run_id}")
def delete_run(run_id: str) -> dict:
    shutil.rmtree(_run_dir(run_id), ignore_errors=True)
    shutil.rmtree(settings.runner_dir / "tests" / run_id, ignore_errors=True)
    RUNS.pop(run_id, None)
    return {"deleted": run_id}


@app.get("/api/runs/{run_id}/report")
def get_report(run_id: str) -> FileResponse:
    path = _run_dir(run_id) / "report.html"
    if not path.exists():
        raise HTTPException(404, "Report not generated yet")
    return FileResponse(path, media_type="text/html")


@app.get("/api/runs/{run_id}/excel")
def get_excel(run_id: str) -> FileResponse:
    path = _run_dir(run_id) / "results.xlsx"
    if not path.exists():
        raise HTTPException(404, "Spreadsheet not generated yet")
    return FileResponse(
        path,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        filename=f"test-results-{run_id}.xlsx",
    )


@app.get("/api/runs/{run_id}/spec")
def get_spec(run_id: str) -> FileResponse:
    path = _run_dir(run_id) / "generated.spec.ts"
    if not path.exists():
        raise HTTPException(404, "Spec not generated yet")
    return FileResponse(path, media_type="text/plain")


# ---------------------------------------------------------------------------
# Static: run artifacts (report + screenshots) and the UI
# ---------------------------------------------------------------------------
app.mount("/runs", StaticFiles(directory=str(settings.runs_dir), html=True), name="runs")

if settings.frontend_dir.exists():
    app.mount("/static", StaticFiles(directory=str(settings.frontend_dir)), name="static")

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(settings.frontend_dir / "index.html")


def main() -> None:  # `python -m backend.main`
    import uvicorn

    uvicorn.run("backend.main:app", host="127.0.0.1", port=8000, reload=False)


if __name__ == "__main__":
    main()
