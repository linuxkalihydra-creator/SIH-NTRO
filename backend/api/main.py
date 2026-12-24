"""FastAPI service for uploaded Bitcoin investigation datasets (see docs/api.md).

The same routes are served at the root and under ``/api``. When the dashboard has
been built (``frontend/dist``), it is served from ``/`` by this process, so the
whole platform is one offline Python service with no Node.js at run time.

Files on the server are only read from ``data/`` (or the folders in ``$DATA_ROOTS``);
everything else has to be uploaded.
"""

from __future__ import annotations

import io
import logging
import os
import secrets
import threading
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from pydantic import BaseModel, Field
from starlette.middleware.gzip import GZipMiddleware
from starlette.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.staticfiles import StaticFiles

from backend import __version__
from backend.graph.neo4j_client import Neo4jClient, Neo4jUnavailableError
from backend.ingestion.dataset_store import DatasetStore, max_upload_mb
from backend.ingestion.service import load_dataset
from backend.monitoring.monitor import Monitor, load_alerts, load_state, newest_first
from backend.monitoring.sources import FolderSource, ReplaySource
from backend.pipeline.exports import safe_name, write_csv
from backend.pipeline.investigation import Investigation
from backend.pipeline.orchestrator import EXPORT_KINDS, AnalysisOrchestrator
from backend.pipeline.report import case_report

logger = logging.getLogger(__name__)
PROJECT_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_FILE = PROJECT_ROOT / "data" / "synthetic" / "transactions.csv"
EXAMPLE_SEEDS = EXAMPLE_FILE.with_name("seed_wallets.txt")
FOCUS_TYPES = "wallet|transaction|pattern|cluster|actor|ip"
ADMIN_KEY = os.getenv("ADMIN_KEY", "")  # for a public address: everybody may look, only browsers that opened /unlock?key=... may change anything
ADMIN_COOKIE = "admin_key"

app = FastAPI(title="Bitcoin Investigation Platform", version=__version__,
              description="Offline monitoring and analysis of Bitcoin transaction traffic: ingestion, network/blockchain correlation, ML detection and explainable leads.",
              docs_url=None, redoc_url=None)  # both default pages load their scripts from the internet; see api_reference below
# The UI is served from this process or from localhost during development; any local port is accepted.
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
# Lead lists, graphs and exports are repetitive JSON/CSV: compressing them cuts the payload about tenfold.
app.add_middleware(GZipMiddleware, minimum_size=2048)


def _may_change(request: Request) -> bool:
    return not ADMIN_KEY or secrets.compare_digest(request.cookies.get(ADMIN_COOKIE, "").encode(), ADMIN_KEY.encode())


class ViewOnly:
    """With ``$ADMIN_KEY`` set, refuses whatever could change something, before its body is read: nobody can fill the disk with an upload."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        answer = self.app
        if scope["type"] == "http" and scope["method"] not in ("GET", "HEAD", "OPTIONS") and not _may_change(Request(scope)):
            answer = JSONResponse({"detail": "This is a view-only demo: uploads, analyses, monitoring and changes are switched off."}, status_code=403)
        await answer(scope, receive, send)


app.add_middleware(ViewOnly)
router = APIRouter()


class AnalyzeRequest(BaseModel):
    dataset_id: str | None = None
    path: str | None = None
    seed_wallets: list[str] | None = None  # None: keep the seeds of the dataset's stored analysis, if it has one
    contamination: float = Field(0.05, gt=0, le=0.5)
    random_state: int = Field(42, ge=0, le=2**32 - 1)
    wait: bool = True  # False: start in the background and poll /datasets/{id}/progress


class SeedsRequest(BaseModel):
    seed_wallets: list[str] = Field(default_factory=list)


class IngestRequest(BaseModel):
    path: str


class MonitorRequest(BaseModel):
    """``replay``: play the dataset back in time order. ``folder``: watch the inbox, with the dataset (if any) as history."""

    mode: Literal["replay", "folder"]
    dataset_id: str | None = None
    seed_wallets: list[str] | None = None  # None: the seeds of the dataset's current analysis
    threshold: Literal["MEDIUM", "HIGH", "CRITICAL"] = "HIGH"
    history: float = Field(0.25, ge=0, le=0.95)
    batches: int = Field(10, ge=1, le=200)
    interval_seconds: float = Field(10.0, ge=0, le=86400)


CACHED_ANALYSES = max(1, int(os.getenv("CACHED_ANALYSES", "3")))  # analyses kept in memory; others are read back from disk
_cache: OrderedDict[str, tuple[float, Investigation]] = OrderedDict()
_cache_lock = threading.RLock()
_monitor: dict[str, Any] = {"dataset_id": None, "monitor": None}  # one capture is monitored at a time
_monitor_lock = threading.Lock()
_jobs: dict[str, dict[str, Any]] = {}
_jobs_lock = threading.Lock()


def _dataset_store() -> DatasetStore:
    store = getattr(app.state, "dataset_store", None)
    if store is None:
        store = DatasetStore(os.getenv("DATASET_STORE_DIR", "data/raw/uploads"))
        app.state.dataset_store = store
    return store


def _data_file(path: str) -> Path:
    """A file on this machine named in a request, if it lies in a folder the service may read."""
    roots = [Path(root).resolve() for root in os.getenv("DATA_ROOTS", str(PROJECT_ROOT / "data")).split(os.pathsep) if root]
    wanted = Path(path)
    resolved = (wanted if wanted.is_absolute() or wanted.exists() else PROJECT_ROOT / wanted).resolve()
    if not any(resolved.is_relative_to(root) for root in roots):
        raise HTTPException(status_code=403, detail="Only files below the data folder can be read by path; upload the file instead.")
    if not resolved.is_file():
        raise HTTPException(status_code=404, detail=f"Dataset not found: {path}")
    return resolved


def _active_monitor(dataset_id: str | None = None) -> Monitor | None:
    """The monitor that is running (for ``dataset_id``, if given)."""
    monitor = _monitor["monitor"]
    return monitor if monitor is not None and monitor.running and dataset_id in (None, _monitor["dataset_id"]) else None


def _current(metadata: dict[str, Any]) -> dict[str, Any]:
    """Metadata whose status still says "running" although the process that was working on it is gone is marked interrupted."""
    dataset_id = metadata["dataset_id"]
    status = metadata.get("analysis_status")
    with _jobs_lock:
        analysing = _jobs.get(dataset_id, {}).get("status") == "running"
    if (status == "monitoring" and not _active_monitor(dataset_id)) or (status == "running" and not analysing):
        analysed = _dataset_store().snapshot_path(dataset_id).exists()
        return {**metadata, "status": "ready" if analysed else "interrupted", "analysis_status": "completed" if analysed else "interrupted"}
    return metadata


def _metadata(dataset_id: str) -> dict[str, Any]:
    metadata = _dataset_store().get(dataset_id)
    if metadata is None:
        raise HTTPException(status_code=404, detail=f"Dataset not found: {dataset_id}")
    return _current(metadata)


def _remember(dataset_id: str, modified: float, investigation: Investigation) -> None:
    """Keep an analysis in memory, and only the most recently used ones (each takes some hundred MB for a large capture)."""
    with _cache_lock:
        _cache[dataset_id] = (modified, investigation)
        _cache.move_to_end(dataset_id)
        while len(_cache) > CACHED_ANALYSES:
            _cache.popitem(last=False)


def _investigation(dataset_id: str) -> Investigation:
    """The analysed dataset, restored from its snapshot once and then served from memory. A monitored one is always the latest."""
    _metadata(dataset_id)
    monitor = _active_monitor(dataset_id)
    if monitor is not None:
        if monitor.investigation is None:
            raise HTTPException(status_code=409, detail="The monitored capture has not been analysed yet; its first traffic is being processed.")
        return monitor.investigation
    store = _dataset_store()
    path = store.snapshot_path(dataset_id)
    if not path.exists():
        raise HTTPException(status_code=409, detail="Dataset has not been analysed yet")
    modified = path.stat().st_mtime
    with _cache_lock:
        cached = _cache.get(dataset_id)
        if cached and cached[0] == modified:
            _cache.move_to_end(dataset_id)
            return cached[1]
        snapshot = store.load_snapshot(dataset_id)
        seeds = store.load_seeds(dataset_id)
        if snapshot and seeds is not None:  # seeds changed since the analysis; from_snapshot re-scores with them
            snapshot["seeds"] = seeds
        try:
            investigation = Investigation.from_snapshot(snapshot or {})
        except (ValueError, KeyError) as exc:
            logger.info("Stored analysis of %s not usable: %s", dataset_id, exc)
            raise HTTPException(status_code=409, detail="The stored analysis was made by another version of this program. Analyse the dataset again; its seeds are kept.") from exc
        _remember(dataset_id, modified, investigation)
        return investigation


def _stored_seeds(dataset_id: str) -> list[str]:
    """The seeds of the stored analysis, also when that analysis is from another version and cannot be opened."""
    store = _dataset_store()
    seeds = store.load_seeds(dataset_id)
    if seeds is None:
        seeds = (store.load_snapshot(dataset_id) or {}).get("seeds")
    return [str(seed) for seed in seeds] if isinstance(seeds, list) else []


def _save(dataset_id: str, investigation: Investigation) -> None:
    store = _dataset_store()
    store.save_snapshot(dataset_id, investigation.to_snapshot())
    _remember(dataset_id, store.snapshot_path(dataset_id).stat().st_mtime, investigation)


def _overview(dataset_id: str, investigation: Investigation) -> dict[str, Any]:
    metadata = _metadata(dataset_id)
    return {
        "dataset_id": dataset_id,
        "filename": metadata.get("filename"),
        "analyzed_at": metadata.get("analyzed_at"),
        "processing_seconds": metadata.get("processing_seconds"),
        "stage_seconds": metadata.get("stage_seconds"),
        "graph_available": bool(metadata.get("graph_available", False)),
        "live": bool(metadata.get("live", False)),
        **{key: value for key, value in investigation.overview.items() if key not in ("processing_seconds", "graph_available")},
    }


def _not_found(kind: str, identifier: str) -> HTTPException:
    return HTTPException(status_code=404, detail=f"{kind} not found: {identifier}")


# ── datasets ────────────────────────────────────────────────────────────────
@router.get("/health")
def health(request: Request) -> dict[str, Any]:
    service = {"status": "ok", "version": __version__, "public": bool(ADMIN_KEY), "read_only": not _may_change(request), "max_upload_mb": max_upload_mb()}
    client = Neo4jClient()
    try:
        client.connect()
        return {**service, "graph_available": True, "graph_status": "Neo4j connectivity verified"}
    except Neo4jUnavailableError:
        return {**service, "graph_available": False, "graph_status": "Neo4j is not reachable (optional): analysis, leads and link graphs work without it"}
    finally:
        client.close()


@router.post("/ingest")
def ingest(request: IngestRequest) -> dict[str, Any]:
    """Validate a local dataset file without analysing it; returns the data-quality report."""
    try:
        records, summary = load_dataset(_data_file(request.path), include_summary=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"records": len(records), "summary": summary}


@router.post("/datasets")
def register_dataset(request: IngestRequest) -> dict[str, Any]:
    """Add a file that is already on this machine (below the data folder)."""
    try:
        return _dataset_store().register_file(_data_file(request.path))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/datasets/example", status_code=201)
def add_example() -> dict[str, Any]:
    """Add the synthetic capture that comes with the program (once), and name the illicit wallets already known in it."""
    if not EXAMPLE_FILE.is_file():
        raise HTTPException(status_code=404, detail="The example capture is not part of this installation; upload a file instead.")
    store = _dataset_store()
    size = EXAMPLE_FILE.stat().st_size
    metadata = next((known for known in store.list() if known.get("example") and known.get("size_bytes") == size), None)
    metadata = metadata or store.update(store.register_file(EXAMPLE_FILE)["dataset_id"], example=True)
    lines = EXAMPLE_SEEDS.read_text(encoding="utf-8").splitlines() if EXAMPLE_SEEDS.is_file() else []
    return {**_current(metadata), "seed_wallets": [line.strip() for line in lines if line.strip() and not line.startswith("#")]}


@router.post("/datasets/upload", status_code=201)
def upload_dataset(file: UploadFile = File(...)) -> dict[str, Any]:
    try:
        metadata = _dataset_store().register_upload(file.filename or "", file.file)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {key: metadata[key] for key in ("dataset_id", "filename", "format", "size_bytes", "status", "analysis_status", "created_at")}


@router.get("/datasets")
def datasets() -> list[dict[str, Any]]:
    return [_current(metadata) for metadata in _dataset_store().list()]


@router.get("/datasets/{dataset_id}")
def dataset(dataset_id: str) -> dict[str, Any]:
    return _metadata(dataset_id)


@router.delete("/datasets/{dataset_id}")
def delete_dataset(dataset_id: str) -> dict[str, Any]:
    """Remove a dataset with its stored analysis, outputs and (if reachable) its Neo4j graph."""
    _metadata(dataset_id)
    with _jobs_lock:
        if _jobs.get(dataset_id, {}).get("status") == "running":
            raise HTTPException(status_code=409, detail="The dataset is being analysed; wait for it to finish.")
    if _active_monitor(dataset_id):
        raise HTTPException(status_code=409, detail="The dataset is being monitored; stop the monitor first.")
    with _cache_lock:
        _cache.pop(dataset_id, None)
    _dataset_store().delete(dataset_id)
    client = Neo4jClient()
    try:
        client.connect()
        client.clear_dataset_graph(dataset_id)
    except Exception:  # Neo4j is optional
        pass
    finally:
        client.close()
    return {"dataset_id": dataset_id, "deleted": True}


def _run_analysis(dataset_id: str, metadata: dict[str, Any], request: AnalyzeRequest) -> dict[str, Any]:
    """Run the pipeline, store the result and keep the progress record up to date."""
    store = _dataset_store()
    started = time.time()

    def progress(stage: str, fraction: float) -> None:
        with _jobs_lock:
            _jobs[dataset_id] = {"status": "running", "stage": stage, "fraction": round(float(fraction), 3), "started_at": started, "error": None}

    progress("Starting", 0.0)
    store.update(dataset_id, status="analyzing", analysis_status="running", error_message=None)
    try:
        seeds = _stored_seeds(dataset_id) if request.seed_wallets is None else request.seed_wallets
        result = AnalysisOrchestrator(contamination=request.contamination, random_state=request.random_state).run(
            metadata["source_path"], output_dir=str(store.directory(dataset_id) / "processed"),
            dataset_id=dataset_id, seed_wallets=seeds, progress=progress,
        )
        progress("Saving the analysis", 0.98)
        mark = time.time()
        _save(dataset_id, result.investigation)
        stages = {**result.stage_seconds, "save": round(time.time() - mark, 2)}
        store.update(dataset_id, status="ready", analysis_status="completed", record_count=len(result.records), error_message=None,
                     analyzed_at=store._now(), processing_seconds=round(time.time() - started, 2), stage_seconds=stages,
                     graph_available=result.graph_available, rows=result.ingestion_statistics.get("rows"))
    except Exception as exc:
        store.update(dataset_id, status="failed", analysis_status="failed", error_message=str(exc))
        with _jobs_lock:
            _jobs[dataset_id] = {"status": "failed", "stage": "Failed", "fraction": 0.0, "started_at": started, "error": str(exc)}
        raise
    with _jobs_lock:
        _jobs[dataset_id] = {"status": "completed", "stage": "Done", "fraction": 1.0, "started_at": started, "error": None,
                             "seconds": round(time.time() - started, 1)}
    return {"dataset_id": dataset_id, "status": "completed", "overview": _overview(dataset_id, result.investigation), "warnings": result.warnings}


@router.post("/analyze")
def analyze(request: AnalyzeRequest) -> dict[str, Any]:
    """Run the full pipeline on a stored dataset (or a local path) and keep the analysis.

    With ``wait: false`` the analysis runs in the background; poll ``GET /datasets/{id}/progress``.
    """
    store = _dataset_store()
    if request.dataset_id:
        metadata = _metadata(request.dataset_id)
    elif request.path:
        try:
            metadata = store.register_file(_data_file(request.path))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    else:
        raise HTTPException(status_code=422, detail="dataset_id is required for analysis")
    dataset_id = metadata["dataset_id"]
    if _active_monitor(dataset_id):
        raise HTTPException(status_code=409, detail="This dataset is being monitored; it is analysed whenever traffic arrives.")
    with _jobs_lock:
        if _jobs.get(dataset_id, {}).get("status") == "running":
            raise HTTPException(status_code=409, detail="This dataset is already being analysed.")
        _jobs[dataset_id] = {"status": "running", "stage": "Queued", "fraction": 0.0, "started_at": time.time(), "error": None}
    if not request.wait:
        def worker() -> None:
            try:
                _run_analysis(dataset_id, metadata, request)
            except Exception:  # recorded in the progress record and the dataset metadata
                logger.exception("Background analysis of %s failed", dataset_id)

        threading.Thread(target=worker, name=f"analysis-{dataset_id}", daemon=True).start()
        return {"dataset_id": dataset_id, "status": "running"}
    try:
        return _run_analysis(dataset_id, metadata, request)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:  # pragma: no cover - broad guard for runtime failures
        raise HTTPException(status_code=500, detail=f"Pipeline failure: {exc}") from exc


@router.get("/datasets/{dataset_id}/progress")
def progress(dataset_id: str) -> dict[str, Any]:
    metadata = _metadata(dataset_id)
    with _jobs_lock:
        job = dict(_jobs.get(dataset_id) or {})
    if not job:
        status = {"completed": "completed", "failed": "failed"}.get(metadata.get("analysis_status"), "idle")
        return {"dataset_id": dataset_id, "status": status, "stage": "", "fraction": 1.0 if status == "completed" else 0.0, "elapsed_seconds": 0.0,
                "error": metadata.get("error_message")}
    return {"dataset_id": dataset_id, "status": job["status"], "stage": job["stage"], "fraction": job["fraction"],
            "elapsed_seconds": job.get("seconds", round(time.time() - job["started_at"], 1)), "error": job.get("error")}


def _refresh_graph_scores(dataset_id: str, rows: dict[str, list[dict[str, Any]]]) -> None:
    """Bring the Neo4j copy of the scores in line with a re-score, without holding up the request."""
    client = Neo4jClient()
    try:
        client.connect()
        client.update_scores(dataset_id, rows)
    except Exception as exc:  # Neo4j is optional; the stored analysis is the source of truth
        logger.warning("Scores of %s were not refreshed in Neo4j: %s", dataset_id, exc)
    finally:
        client.close()


@router.put("/datasets/{dataset_id}/seeds")
def update_seeds(dataset_id: str, request: SeedsRequest) -> dict[str, Any]:
    """Replace the seed wallets and re-run risk propagation and fusion (the models are not refitted)."""
    investigation = _investigation(dataset_id)
    with _cache_lock:
        unknown = investigation.rescore(request.seed_wallets)
        rows = Neo4jClient.score_rows(investigation) if _metadata(dataset_id).get("graph_available") else None
    monitor = _active_monitor(dataset_id)
    if monitor is not None:  # seeds that are not in the capture yet stay on the watchlist and alert when they appear
        monitor.set_seeds(request.seed_wallets)
    _dataset_store().save_seeds(dataset_id, investigation.seeds)  # the stored analysis is re-scored with them on load
    if rows is not None:
        threading.Thread(target=_refresh_graph_scores, args=(dataset_id, rows), name=f"graph-scores-{dataset_id}", daemon=True).start()
    return {"overview": _overview(dataset_id, investigation), "unknown_seeds": unknown}


# ── live monitoring ─────────────────────────────────────────────────────────
def _inbox() -> Path:
    return Path(os.getenv("MONITOR_INBOX", PROJECT_ROOT / "data" / "inbox"))


def _monitor_view(dataset_id: str) -> dict[str, Any]:
    """Status of the monitor of a dataset: the running one, or what the last run left behind."""
    monitor = _monitor["monitor"] if _monitor["dataset_id"] == dataset_id else None
    if monitor is not None:
        return {"dataset_id": dataset_id, "active": monitor.running, **monitor.status()}
    saved = load_state(_dataset_store().directory(dataset_id))
    if saved is None:
        raise HTTPException(status_code=404, detail="This dataset has not been monitored.")
    status = saved["status"]
    if status["state"] in ("starting", "running"):
        status = {**status, "state": "interrupted", "analysing": False, "stage": "", "seconds_to_next": None}
    return {"dataset_id": dataset_id, "active": False, **status}


@router.get("/monitor")
def monitor_overview() -> dict[str, Any]:
    """The monitor that is running, if any, and the folder that ``mode: folder`` watches."""
    dataset_id = _monitor["dataset_id"]
    return {"inbox": str(_inbox()), "active": _monitor_view(dataset_id) if _active_monitor() else None}


@router.post("/monitor", status_code=201)
def start_monitor(request: MonitorRequest) -> dict[str, Any]:
    """Start monitoring; returns its status with the id of the live dataset that is being filled.

    The dataset that serves as history is not changed: the monitor works on a live dataset of its own. Starting
    ``folder`` with a live dataset continues that one.
    """
    store = _dataset_store()
    base = _metadata(request.dataset_id) if request.dataset_id else None
    with _monitor_lock:
        if _active_monitor():
            raise HTTPException(status_code=409, detail="A capture is already being monitored; stop it first.")
        resume = request.mode == "folder" and base is not None and bool(base.get("live"))
        ledger: dict[str, Any] = {}
        if request.mode == "replay":
            if base is None:
                raise HTTPException(status_code=422, detail="Choose the dataset to play back.")
            try:
                source: FolderSource | ReplaySource = ReplaySource(base["source_path"], request.history, request.batches, request.interval_seconds)
            except (ValueError, OSError) as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            name = f"Replay of {base['filename']}"
        else:
            inbox = _inbox()
            inbox.mkdir(parents=True, exist_ok=True)
            if resume:
                ledger = (load_state(store.directory(base["dataset_id"])) or {}).get("ledger", {})
            source, name = FolderSource(inbox, ledger), base["filename"] if resume else f"Live capture from {inbox.name}"
        seeds = request.seed_wallets
        if seeds is None:
            try:
                seeds = list(_investigation(base["dataset_id"]).seeds) if base else []
            except HTTPException:  # not analysed yet, or by another version
                seeds = _stored_seeds(base["dataset_id"])
        if resume and request.seed_wallets is None:
            seeds = (load_state(store.directory(base["dataset_id"])) or {}).get("seeds", seeds)
        live = store.update(base["dataset_id"], status="monitoring", analysis_status="monitoring") if resume else store.register_live(name)
        dataset_id = live["dataset_id"]

        def finished(monitor: Monitor) -> None:
            """Keep the last analysis like any other, so the capture can be investigated after monitoring has ended."""
            if monitor.investigation is not None:
                _save(dataset_id, monitor.investigation)
                store.update(dataset_id, status="ready", analysis_status="completed", record_count=len(monitor.investigation.records), analyzed_at=store._now(),
                             processing_seconds=monitor.seconds, rows=monitor.builder.rows, error_message=monitor.error or None)
            else:
                store.update(dataset_id, status="failed" if monitor.error else "uploaded", analysis_status="failed" if monitor.error else "not_started",
                             error_message=monitor.error or None)

        monitor = Monitor(source, name=name, directory=store.directory(dataset_id), seeds=seeds, threshold=request.threshold, on_finish=finished,
                          baseline=base["source_path"] if request.mode == "folder" and base and not resume else None)
        _monitor.update(dataset_id=dataset_id, monitor=monitor)
        monitor.start()
    return _monitor_view(dataset_id)


@router.get("/monitor/{dataset_id}")
def monitor_status(dataset_id: str) -> dict[str, Any]:
    _metadata(dataset_id)
    return _monitor_view(dataset_id)


def _monitor_alerts(dataset_id: str) -> list[dict[str, Any]]:
    """All alerts of a monitored dataset, newest first."""
    _metadata(dataset_id)
    if _monitor["dataset_id"] == dataset_id and _monitor["monitor"] is not None:
        return _monitor["monitor"].recent_alerts(limit=1_000_000)
    return newest_first(load_alerts(_dataset_store().directory(dataset_id)))


@router.get("/monitor/{dataset_id}/alerts")
def monitor_alerts(dataset_id: str, after: int = Query(0, ge=0), limit: int = Query(200, ge=1, le=5000)) -> list[dict[str, Any]]:
    """What monitoring has raised, newest first. ``after``: only alerts with a higher id."""
    return [alert for alert in _monitor_alerts(dataset_id) if alert["id"] > after][:limit]


@router.get("/monitor/{dataset_id}/alerts.csv")
def monitor_alerts_csv(dataset_id: str) -> Response:
    columns = ("id", "raised_at", "capture_time", "kind", "level", "risk_score", "confidence", "focus_type", "focus_id", "wallets", "title", "ip", "country",
               "as_org", "ips", "received", "transactions", "first_activity", "last_activity")
    rows = [[alert.get(column, "") for column in columns] + [" | ".join(alert["reasons"]), " ".join(alert["addresses"])]
            for alert in sorted(_monitor_alerts(dataset_id), key=lambda alert: alert["id"])]
    return _csv("alerts.csv", [*columns, "reasons", "addresses"], rows)


@router.post("/monitor/{dataset_id}/stop")
def stop_monitor(dataset_id: str) -> dict[str, Any]:
    """Stop monitoring once the analysis that is running has finished; the capture stays as an analysed dataset."""
    monitor = _active_monitor(dataset_id)
    if monitor is None:
        raise HTTPException(status_code=409, detail="This dataset is not being monitored.")
    monitor.stop()
    return _monitor_view(dataset_id)


# ── overview & leads ────────────────────────────────────────────────────────
@router.get("/overview")
def overview(dataset_id: str = Query(...)) -> dict[str, Any]:
    return _overview(dataset_id, _investigation(dataset_id))


@router.get("/ingestion")
def ingestion_report(dataset_id: str = Query(...)) -> dict[str, Any]:
    """Data-quality report of the last analysis: rows read, rejected, repaired, column mapping."""
    return _investigation(dataset_id).ingestion


@router.get("/alerts")
def alerts(dataset_id: str = Query(...), limit: int = Query(200, ge=1, le=5000), level: str | None = None) -> list[dict[str, Any]]:
    return _investigation(dataset_id).wallet_alerts(limit, level)


@router.get("/alerts/transactions")
def transaction_alerts(dataset_id: str = Query(...), limit: int = Query(200, ge=1, le=5000), level: str | None = None) -> list[dict[str, Any]]:
    return _investigation(dataset_id).transaction_alerts(limit, level)


@router.get("/alerts/actors")
def actor_alerts(dataset_id: str = Query(...), limit: int = Query(200, ge=1, le=5000), level: str | None = None) -> list[dict[str, Any]]:
    return _investigation(dataset_id).actor_alerts(limit, level)


@router.get("/alerts/ips")
def ip_alerts(dataset_id: str = Query(...), limit: int = Query(200, ge=1, le=5000), level: str | None = None,
              include_relays: bool = False) -> list[dict[str, Any]]:
    return _investigation(dataset_id).ip_alerts(limit, level, include_relays)


@router.get("/patterns")
def patterns(dataset_id: str = Query(...), type: str | None = None) -> list[dict[str, Any]]:
    return _investigation(dataset_id).pattern_list(type)


@router.get("/clusters")
def clusters(dataset_id: str = Query(...)) -> list[dict[str, Any]]:
    return _investigation(dataset_id).clusters()


@router.get("/search")
def search(dataset_id: str = Query(...), q: str = Query(..., min_length=2), limit: int = Query(20, ge=1, le=100)) -> list[dict[str, Any]]:
    """Find wallets, transactions, IPs, actors and patterns by (part of) their identifier."""
    return _investigation(dataset_id).search(q, limit)


# ── detail ──────────────────────────────────────────────────────────────────
@router.get("/wallets/{wallet_id:path}")
def wallet(wallet_id: str, dataset_id: str = Query(...)) -> dict[str, Any]:
    investigation = _investigation(dataset_id)
    if wallet_id not in investigation.wallets.index:
        raise _not_found("Wallet", wallet_id)
    return investigation.wallet_detail(wallet_id)


@router.get("/transactions/{txid:path}")
def transaction(txid: str, dataset_id: str = Query(...)) -> dict[str, Any]:
    investigation = _investigation(dataset_id)
    if txid not in investigation.transactions.index:
        raise _not_found("Transaction", txid)
    return investigation.transaction_detail(txid)


@router.get("/actors/{actor_id}")
def actor(actor_id: str, dataset_id: str = Query(...)) -> dict[str, Any]:
    investigation = _investigation(dataset_id)
    if actor_id not in investigation.actor_frame.index:
        raise _not_found("Actor", actor_id)
    return investigation.actor_detail(actor_id)


@router.get("/ips/{ip:path}")
def ip_address_detail(ip: str, dataset_id: str = Query(...)) -> dict[str, Any]:
    investigation = _investigation(dataset_id)
    if ip not in investigation.ips.index:
        raise _not_found("IP", ip)
    return investigation.ip_detail(ip)


def _exists(investigation: Investigation, kind: str, identifier: str) -> bool:
    return {
        "wallet": lambda: identifier in investigation.wallets.index,
        "transaction": lambda: identifier in investigation.transactions.index,
        "pattern": lambda: identifier in investigation.patterns,
        "cluster": lambda: identifier in set(investigation.wallets["cluster_id"].astype(str)),
        "actor": lambda: identifier in investigation.actor_frame.index,
        "ip": lambda: identifier in investigation.ips.index,
    }[kind]()


# ── link analysis ───────────────────────────────────────────────────────────
@router.get("/graph")
def graph(dataset_id: str = Query(...), focus_type: str = Query(..., pattern=f"^({FOCUS_TYPES})$"), focus_id: str = Query(...),
          depth: int = Query(1, ge=1, le=3), mode: str = Query("neighbourhood", pattern="^(neighbourhood|downstream|upstream)$")) -> dict[str, Any]:
    """Link-analysis graph around one lead, built from the stored analysis (the same whether or not Neo4j is running)."""
    investigation = _investigation(dataset_id)
    if not _exists(investigation, focus_type, focus_id):
        raise _not_found(focus_type.capitalize(), focus_id)
    return investigation.graph(focus_type, focus_id, depth=depth, mode=mode)


# ── exports ─────────────────────────────────────────────────────────────────
def _csv(filename: str, header: list[str], rows: list[list[Any]]) -> Response:
    buffer = io.StringIO()
    write_csv(buffer, header, rows)
    return Response(content=buffer.getvalue(), media_type="text/csv; charset=utf-8", headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.get("/export/{kind}.csv")
def export_csv(kind: str, dataset_id: str = Query(...), limit: int = Query(5000, ge=1, le=50000)) -> Response:
    """Ranked leads as a spreadsheet. ``kind``: wallets | transactions | actors | ips | patterns."""
    if kind not in EXPORT_KINDS:
        raise HTTPException(status_code=404, detail=f"Unknown export: {kind}. Choose one of {', '.join(EXPORT_KINDS)}.")
    header, rows = _investigation(dataset_id).export_rows(kind, limit)
    return _csv(f"leads_{kind}.csv", header, rows)


@router.get("/report/case.html", response_class=HTMLResponse)
def case_report_html(dataset_id: str = Query(...), leads: int = Query(10, ge=1, le=100), actor_id: str | None = None) -> HTMLResponse:
    """Printable case report on the riskiest actors, or on one (``actor_id``)."""
    investigation = _investigation(dataset_id)
    if actor_id is not None and actor_id not in investigation.actor_frame.index:
        raise _not_found("Actor", actor_id)
    page = case_report(investigation, _metadata(dataset_id), leads, [actor_id] if actor_id else None)
    # The page needs no script and loads nothing; the policy makes sure text from the traffic cannot change that.
    return HTMLResponse(page, headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'", "X-Content-Type-Options": "nosniff"})


@router.get("/report/{kind}/{identifier:path}", response_class=PlainTextResponse)
def report(kind: str, identifier: str, dataset_id: str = Query(...)) -> PlainTextResponse:
    """Markdown evidence sheet for one wallet, transaction, actor or IP lead."""
    if kind not in ("wallet", "transaction", "actor", "ip"):
        raise HTTPException(status_code=404, detail="Reports exist for wallet, transaction, actor and ip leads.")
    investigation = _investigation(dataset_id)
    if not _exists(investigation, kind, identifier):
        raise _not_found(kind.capitalize(), identifier)
    return PlainTextResponse(investigation.report_markdown(kind, identifier), media_type="text/markdown; charset=utf-8",
                             headers={"Content-Disposition": f'attachment; filename="{kind}_{safe_name(identifier)}.md"'})


app.include_router(router)
app.include_router(router, prefix="/api", include_in_schema=False)


@app.get("/unlock", include_in_schema=False)
def unlock(request: Request, key: str = Query("")) -> RedirectResponse:
    """The owner of a view-only service opens this once with the key; from then on that browser may change things."""
    if not ADMIN_KEY or not secrets.compare_digest(key.encode(), ADMIN_KEY.encode()):
        raise HTTPException(status_code=403, detail="This key is not valid.")
    response = RedirectResponse("/", status_code=303)
    # Strict: a form on another website cannot use the permission of this browser.
    response.set_cookie(ADMIN_COOKIE, key, max_age=30 * 86400, httponly=True, samesite="strict", secure=request.url.scheme == "https")
    return response


# ── API reference (Swagger UI from the project, so that it needs no network) ──
app.mount("/docs/assets", StaticFiles(directory=Path(__file__).with_name("swagger")), name="docs-assets")


@app.get("/docs", include_in_schema=False)
def api_reference() -> HTMLResponse:
    page = get_swagger_ui_html(openapi_url="/openapi.json", title=f"{app.title}: API", swagger_js_url="/docs/assets/swagger-ui-bundle.js",
                               swagger_css_url="/docs/assets/swagger-ui.css", swagger_favicon_url="/favicon.svg",
                               swagger_ui_parameters={"validatorUrl": "none"})  # by default it would ask a public server to check the schema
    page.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data:"
    return page


# ── dashboard (served when it has been built) ───────────────────────────────
def _frontend_dist() -> Path | None:
    candidate = Path(os.getenv("FRONTEND_DIST", PROJECT_ROOT / "frontend" / "dist"))
    return candidate if (candidate / "index.html").is_file() else None


_dist = _frontend_dist()
if _dist is not None:
    if (_dist / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=_dist / "assets"), name="assets")

    @app.get("/", include_in_schema=False)
    def dashboard() -> FileResponse:
        return FileResponse(_dist / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/favicon.svg", include_in_schema=False)
    def favicon() -> FileResponse:
        return FileResponse(_dist / "favicon.svg") if (_dist / "favicon.svg").is_file() else FileResponse(_dist / "index.html")
else:
    @app.get("/", include_in_schema=False)
    def no_dashboard() -> RedirectResponse:
        return RedirectResponse("/docs")
