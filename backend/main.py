"""
Storefront Engagement FastAPI Backend
=====================================
Exposes the YOLOv8-pose + ByteTrack visitor attention pipeline as a REST API
with Server-Sent Events (SSE) for real-time progress streaming.

Routes:
  POST /api/analyze          – Upload video, start job, return job_id
  GET  /api/status/{job_id}  – Poll job status (JSON)
  GET  /api/stream/{job_id}  – SSE stream of live frame data
  GET  /api/jobs             – List all jobs (one row per uploaded video)
  DELETE /api/jobs/{job_id}  – Delete a job and its files
  GET  /api/download/{job_id}/{file} – Download results
  GET  /health               – Health check
"""

import asyncio
import base64
import io
import json
import os
import shutil
import tempfile
import time
import uuid
import zipfile
from pathlib import Path, PureWindowsPath
from typing import Optional

import cv2
import numpy as np
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel

def _load_env_file():
    """Read backend/.env into os.environ (real environment variables win)."""
    path = Path(__file__).with_name(".env")
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env_file()

# Import the processing pipeline
from identity import MEMORY_SEC
from processor import (process_video_job, process_places_job, analyze_places_job, load_tracks, read_setting,
                       JobStore, STAY_SEC, STOP_SEC)
import faces
import marks
import meta
import places
import serp
import stalls
from stalls_job import process_stalls_job, analyze_stalls_job
from listing import mall_visitor_count

# ── App setup ─────────────────────────────────────────────────
app = FastAPI(
    title="Storefront Engagement API",
    description="Visitor attention analysis for prerecorded video",
    version="2.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],   # In production: set to your Vercel URL
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Global job store (in-memory; for production use Redis)
jobs = JobStore()

# Output base directory
OUTPUT_BASE = Path(os.environ.get("OUTPUT_DIR", "/tmp/crowdvision_output"))
OUTPUT_BASE.mkdir(parents=True, exist_ok=True)

# Fields kept in <job_dir>/job.json so past jobs survive a restart
_PERSIST_SKIP = {"preview_frame", "frame_data", "recomputing", "live_places"}


def _save_job(job_id: str):
    job = jobs.get(job_id)
    if not job:
        return
    data = {k: v for k, v in job.items() if k not in _PERSIST_SKIP}
    (Path(job["job_dir"]) / "job.json").write_text(json.dumps(data), encoding="utf-8")


def _load_jobs():
    """Reload finished jobs from disk; a job that was mid-run at shutdown is marked as failed."""
    for meta in OUTPUT_BASE.glob("*/job.json"):
        try:
            data = json.loads(meta.read_text(encoding="utf-8"))
            # Paths are stored absolute; rebase them so a copied/moved data folder still works
            data["job_dir"] = str(meta.parent)
            if data.get("video_path"):
                data["video_path"] = str(meta.parent / PureWindowsPath(data["video_path"]).name)
            if data.get("status") not in ("done", "error"):
                data["status"], data["error"] = "error", "Interrupted by a server restart"
            jobs.create(meta.parent.name, data)
        except Exception:
            continue


_load_jobs()


# ── Routes ────────────────────────────────────────────────────

@app.get("/health")
async def health():
    """Health check endpoint."""
    try:
        import torch
        import ultralytics
        gpu = torch.cuda.is_available()
        return {
            "status": "ok",
            "gpu": gpu,
            "device": "cuda" if gpu else "cpu",
            "ultralytics": ultralytics.__version__,
            "torch": torch.__version__,
        }
    except Exception as e:
        return {"status": "ok", "note": str(e)}


@app.post("/api/analyze")
async def analyze_video(
    video: UploadFile = File(...),
    config: str = Form(default="{}"),
):
    """
    Upload a video file and start analysis.
    Returns a job_id for tracking progress.
    """
    # Validate file type
    allowed = {
        "video/mp4", "video/avi", "video/x-msvideo",
        "video/quicktime", "video/x-matroska", "video/webm",
        "application/octet-stream",  # some browsers send this for video
    }
    if video.content_type and video.content_type not in allowed:
        # Try extension check as fallback
        ext = Path(video.filename or "").suffix.lower()
        if ext not in {".mp4", ".avi", ".mov", ".mkv", ".webm"}:
            raise HTTPException(400, detail=f"Unsupported file type: {video.content_type}")

    # Parse config
    try:
        cfg = json.loads(config)
    except Exception:
        cfg = {}
    if not isinstance(cfg, dict):
        cfg = {}

    # Mall places mode: the marked shops are checked before anything is saved
    mode = cfg.get("mode") if cfg.get("mode") in ("places", "stalls") else "stand"
    if mode == "places":
        try:
            cfg["front_depth"] = read_setting(cfg, "front_depth", *places.FRONT_DEPTH)
            cfg["places"] = places.parse_places(cfg.get("places"), cfg["front_depth"])
        except ValueError as e:
            raise HTTPException(400, detail=str(e))
    elif mode == "stalls":   # open stalls: their own marks and settings, checked the same way
        try:
            cfg["zones"] = stalls.parse_zones(cfg.get("zones"))
            cfg["view"] = stalls.parse_view(cfg.get("view"))
            cfg["browse_sec"] = read_setting(cfg, "browse_sec", *stalls.BROWSE_SEC)
        except ValueError as e:
            raise HTTPException(400, detail=str(e))

    # Create job
    job_id = str(uuid.uuid4())[:8]
    job_dir = OUTPUT_BASE / job_id
    job_dir.mkdir(parents=True, exist_ok=True)

    # Save uploaded video
    video_path = job_dir / f"input{Path(video.filename or 'video.mp4').suffix}"
    with open(video_path, "wb") as f:
        content = await video.read()
        f.write(content)

    file_mb = len(content) / 1e6

    # Initialise job record
    jobs.create(job_id, {
        "status": "queued",
        "mode": mode,
        "progress": 0,
        "total_frames": 0,
        "processed_frames": 0,
        "fps": 0.0,
        "video_path": str(video_path),
        "job_dir": str(job_dir),
        "config": cfg,
        "file_mb": round(file_mb, 1),
        "filename": video.filename or "video",
        "created_at": time.time(),
    })

    # Start background processing
    asyncio.create_task(run_processing(job_id, str(video_path), job_dir, cfg))

    return {"job_id": job_id, "status": "queued", "file_mb": round(file_mb, 1)}


async def run_processing(job_id: str, video_path: str, job_dir: Path, config: dict):
    """Run the CV pipeline in a background task."""
    loop = asyncio.get_event_loop()
    places_mode = config.get("mode") in ("places", "stalls")   # neither saves face snapshots
    runner = {"places": process_places_job, "stalls": process_stalls_job}.get(config.get("mode"), process_video_job)
    try:
        await loop.run_in_executor(
            None,
            runner,
            job_id, video_path, str(job_dir), config, jobs
        )
    except Exception as e:
        jobs.update(job_id, {"status": "error", "error": str(e)})
    else:
        # Match the captured faces against the registry; never let this fail the job.
        # Mall places jobs save no face snapshots, so there is nothing to match.
        try:
            if not places_mode and (jobs.get(job_id) or {}).get("status") == "done":
                await loop.run_in_executor(None, faces.identify_job, job_dir)
        except Exception as e:
            print(f"[faces] matching failed for {job_id}: {e}")
    _save_job(job_id)


@app.get("/api/jobs")
async def list_jobs():
    """One summary row per uploaded video, newest first."""
    rows = []
    for job_id, job in jobs.all().items():
        viewers = job.get("viewers") or []
        stats = job.get("stats") or {}
        rows.append({
            "job_id":       job_id,
            "filename":     job.get("filename", "video"),
            "mode":         job.get("mode", "stand"),
            "created_at":   job.get("created_at", 0),
            "status":       job.get("status", "queued"),
            "progress":     job.get("progress", 0),
            "file_mb":      job.get("file_mb", 0),
            "duration_sec": stats.get("duration_sec"),
            "viewers":      len(viewers),
            "engaged":      sum(1 for v in viewers if v.get("behaviour") == "engaged"),
            "strong":       sum(1 for v in viewers if v.get("behaviour") == "strong"),
            "entered":      stats.get("entered"),
            "visitor_count": mall_visitor_count(job),
            "browsers":     stats.get("browsers") if job.get("mode") == "stalls" else None,
            "stall_people": stats.get("people") if job.get("mode") == "stalls" else None,
            "error":        job.get("error"),
        })
    rows.sort(key=lambda r: r["created_at"], reverse=True)
    return rows


@app.delete("/api/jobs/{job_id}")
async def delete_job(job_id: str):
    """Remove a job record and every file it produced."""
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, detail="Job not found")
    if job.get("status") in ("queued", "processing") or job.get("recomputing"):
        raise HTTPException(409, detail="Job is still processing")
    job_dir = Path(job["job_dir"]).resolve()
    if OUTPUT_BASE.resolve() in job_dir.parents:
        shutil.rmtree(job_dir, ignore_errors=True)
    jobs.delete(job_id)
    return {"deleted": job_id}


@app.post("/api/jobs/{job_id}/lookup/{person_id}")
async def lookup_person(job_id: str, person_id: int):
    """Run a SerpAPI Google Lens search on one captured snapshot and cache the result."""
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, detail="Job not found")
    job_dir = Path(job["job_dir"])
    if not (job_dir / "captures" / f"person_{person_id}.jpg").is_file():
        raise HTTPException(404, detail="No snapshot for that person")

    be_url = (os.environ.get("PUBLIC_URL") or os.environ.get("BACKEND_URL", "http://localhost:8000")).rstrip("/")
    if "localhost" in be_url or "127.0.0.1" in be_url:
        raise HTTPException(400, detail="Set PUBLIC_URL to a public tunnel/server URL so SerpAPI can fetch the snapshot")

    loop = asyncio.get_event_loop()
    try:
        result = await loop.run_in_executor(
            None, serp.lens_lookup, f"{be_url}/api/file/{job_id}/captures/person_{person_id}.jpg")
    except serp.SerpError as e:
        raise HTTPException(502, detail=str(e))

    out_dir = job_dir / "lookups"
    out_dir.mkdir(exist_ok=True)
    (out_dir / f"person_{person_id}.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


@app.post("/api/jobs/{job_id}/lookup/{person_id}/meta/{index}")
async def lookup_match_meta(job_id: str, person_id: int, index: int):
    """Fetch public metadata (account, caption, date) for one saved Lens match and cache it.

    Only links already saved in the lookup are fetched, never a URL supplied by the client."""
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, detail="Job not found")
    path = Path(job["job_dir"]) / "lookups" / f"person_{person_id}.json"
    if not path.is_file():
        raise HTTPException(404, detail="No lookup yet")
    doc = json.loads(path.read_text(encoding="utf-8"))
    matches = doc.get("visual_matches") or []
    if not 0 <= index < len(matches):
        raise HTTPException(404, detail="No such match")
    if not matches[index].get("meta"):
        loop = asyncio.get_event_loop()
        matches[index]["meta"] = await loop.run_in_executor(None, meta.page_metadata, matches[index]["link"])
        path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    return matches[index]["meta"]


@app.get("/api/jobs/{job_id}/lookup/{person_id}")
async def get_lookup(job_id: str, person_id: int):
    """Return the cached SerpAPI result for a snapshot, or null if none was run yet."""
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, detail="Job not found")
    path = Path(job["job_dir"]) / "lookups" / f"person_{person_id}.json"
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


@app.get("/api/registry")
async def list_registry():
    """Registered people (static data from registry/profiles.json) and the state of their photo."""
    loop = asyncio.get_event_loop()
    profiles = await loop.run_in_executor(None, faces.load_profiles)
    return [faces.public_profile(p) for p in profiles]


@app.post("/api/registry")
async def register_lead(
    name: str = Form(...),
    email: str = Form(""),
    phone: str = Form(""),
    role: str = Form(""),
    company: str = Form(""),
    photo: UploadFile = File(...),
):
    """Register one person with their photo (they have agreed to be recognised at the event)."""
    name = name.strip()
    if not name:
        raise HTTPException(400, detail="Name is required")
    data = await photo.read()
    if not data or len(data) > 15 * 1024 * 1024:
        raise HTTPException(400, detail="Attach a photo of up to 15 MB")
    loop = asyncio.get_event_loop()
    try:
        pid = await loop.run_in_executor(
            None, faces.add_profile, name[:120], email.strip()[:160], phone.strip()[:40],
            role.strip()[:120], company.strip()[:120], data)
    except ValueError as e:
        raise HTTPException(400, detail=str(e))
    profiles = await loop.run_in_executor(None, faces.load_profiles)
    return next(faces.public_profile(p) for p in profiles if p["id"] == pid)


@app.get("/api/registry/photo/{profile_id}")
async def registry_photo(profile_id: str):
    """Serve the registered photo of one person (only files named in the registry)."""
    for p in faces.load_profiles():
        if p["id"] == profile_id and p["photo"]:
            path = (faces.PHOTOS_DIR / p["photo"]).resolve()
            if faces.PHOTOS_DIR.resolve() in path.parents and path.is_file():
                # a replaced photo must show up straight away: make the browser re-check each time
                return FileResponse(str(path), headers={"Cache-Control": "no-cache"})
    raise HTTPException(404, detail="No photo")


@app.post("/api/jobs/{job_id}/identify")
async def identify_job(job_id: str):
    """(Re)match the captured snapshots of a finished job against the registry."""
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, detail="Job not found")
    if job.get("status") != "done":
        raise HTTPException(409, detail="Job is not finished")
    loop = asyncio.get_event_loop()
    try:
        return await loop.run_in_executor(None, faces.identify_job, Path(job["job_dir"]))
    except Exception as e:
        raise HTTPException(500, detail=f"Face matching failed: {e}")


@app.get("/api/jobs/{job_id}/identify")
async def get_identities(job_id: str):
    """The saved matching result of a job, or null if it has not been run."""
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, detail="Job not found")
    path = Path(job["job_dir"]) / "identities.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


# ── Shop marks remembered per video ───────────────────────────
# One JSON file per video fingerprint, apart from the jobs. A folder without a job.json is not read as a job.
MARKS_DIR = OUTPUT_BASE / "video_marks"


class VideoMarks(BaseModel):
    places: list
    settings: Optional[dict] = None
    filename: Optional[str] = None
    fingerprint: Optional[str] = None   # POST only: which video these marks belong to


def _marks_or_404(fp: str) -> dict:
    if not marks.valid_fingerprint(fp):
        raise HTTPException(400, detail="The video fingerprint must be 64 hex characters")
    found = marks.load(MARKS_DIR, fp)
    if found is None:
        raise HTTPException(404, detail="No marks saved for this video")
    return found


@app.head("/api/marks/{fingerprint}")
async def check_marks(fingerprint: str):
    """Cheap check: 200 when marks are saved for this video, 404 when not."""
    _marks_or_404(fingerprint)
    return Response(status_code=200)


@app.get("/api/marks/{fingerprint}")
async def get_marks(fingerprint: str):
    return _marks_or_404(fingerprint)


@app.post("/api/marks", status_code=201)
async def create_marks(body: VideoMarks):
    """Save marks for a video that has none. 409 when it already has some (use PUT to replace them)."""
    try:
        return marks.save(MARKS_DIR, body.fingerprint or "", body.places, body.settings, body.filename or "",
                          create_only=True)
    except FileExistsError:
        raise HTTPException(409, detail="Marks are already saved for this video")
    except ValueError as e:
        raise HTTPException(400, detail=str(e))


@app.put("/api/marks/{fingerprint}")
async def update_marks(fingerprint: str, body: VideoMarks):
    """Replace the marks saved for a video. The previous version is kept beside it as <fingerprint>.prev.json."""
    _marks_or_404(fingerprint)
    try:
        return marks.save(MARKS_DIR, fingerprint, body.places, body.settings, body.filename or "")
    except ValueError as e:
        raise HTTPException(400, detail=str(e))


class PlacesUpdate(BaseModel):
    places: list
    stay_sec: Optional[float] = None
    stop_sec: Optional[float] = None
    front_depth: Optional[float] = None


def _remember_marks(job: dict, raw_places: list, stay: float, stop: float, depth: float) -> bool:
    """
    Keep the marks a job was just adjusted to as the saved marks of its video, so uploading that video again
    restores them. The video is found by fingerprinting the file the job kept. Never raises: the adjusted
    result is already stored, and a marks file that cannot be written must not undo it.
    """
    try:
        marks.save(MARKS_DIR, marks.fingerprint_file(job["video_path"]), raw_places,
                   {"stay_sec": stay, "stop_sec": stop, "front_depth": depth}, job.get("filename") or "")
        return True
    except Exception as e:
        print(f"[marks] could not remember the adjusted marks of {job.get('filename')}: {e}")
        return False


@app.post("/api/jobs/{job_id}/recompute")
async def recompute_places(job_id: str, body: PlacesUpdate):
    """
    Apply new shop marks to a finished mall places job. The tracked people saved with the job are analysed
    again and the result files and annotated video are rewritten; nobody is detected a second time.
    """
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, detail="Job not found")
    if job.get("mode") != "places":
        raise HTTPException(400, detail="Only mall places jobs have shops to adjust")
    if job.get("status") != "done" or job.get("recomputing"):
        raise HTTPException(409, detail="The job is busy")
    job_dir = Path(job["job_dir"])
    if not (job_dir / "tracks.json").is_file():
        raise HTTPException(409, detail="This job was analysed before marks could be adjusted. Upload the video again.")
    try:
        # the attention strip depth: what was asked, else what the job was run with, else the default
        depth = read_setting({"front_depth": body.front_depth if body.front_depth is not None
                              else (job.get("config") or {}).get("front_depth", places.FRONT_DEPTH[0])},
                             "front_depth", *places.FRONT_DEPTH)
        shops = places.parse_places(body.places, depth)
        stats = job.get("stats") or {}
        asked = {"stay_sec": body.stay_sec if body.stay_sec is not None else stats.get("stay_sec", STAY_SEC[0]),
                 "stop_sec": body.stop_sec if body.stop_sec is not None else stats.get("stop_sec", STOP_SEC[0])}
        stay = read_setting(asked, "stay_sec", *STAY_SEC)
        stop = read_setting(asked, "stop_sec", *STOP_SEC)
        memory = read_setting({"memory_sec": stats.get("memory_sec", MEMORY_SEC[0])}, "memory_sec", *MEMORY_SEC)
    except ValueError as e:
        raise HTTPException(400, detail=str(e))

    settings = json.loads((job_dir / "place_metrics.json").read_text(encoding="utf-8")).get("settings", {})
    jobs.update(job_id, {"recomputing": True})
    loop = asyncio.get_event_loop()

    def run():   # the saved tracks are read here, off the event loop: for a long video the file is large
        analyze_places_job(job_id, job["video_path"], str(job_dir), shops, load_tracks(str(job_dir)),
                           stay, stop, memory, settings, stats, jobs)

    try:
        await loop.run_in_executor(None, run)
    except Exception as e:
        raise HTTPException(500, detail=f"Could not apply the new marks: {e}")
    finally:
        jobs.update(job_id, {"recomputing": False, "phase": "", "progress": 100})   # also after a failure: the old result stands
    jobs.update(job_id, {"config": {**(job.get("config") or {}), "places": shops, "stay_sec": stay, "stop_sec": stop,
                                                 "front_depth": depth}})
    _save_job(job_id)
    _remember_marks(job, body.places, stay, stop, depth)   # the edited marks come back when this video is uploaded again
    return _build_response(job_id, jobs.get(job_id))


# ── Open stalls: adjust the areas of a finished job, and areas remembered per video ──
class StallsUpdate(BaseModel):
    zones: list
    browse_sec: Optional[float] = None
    view: Optional[str] = None


@app.post("/api/jobs/{job_id}/recompute-stalls")
async def recompute_stalls(job_id: str, body: StallsUpdate):
    """New stall areas (or settings) for a finished open-stall job: the saved tracks are counted again."""
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, detail="Job not found")
    if job.get("mode") != "stalls":
        raise HTTPException(400, detail="Only open-stall jobs have stall areas to adjust")
    if job.get("status") != "done" or job.get("recomputing"):
        raise HTTPException(409, detail="The job is busy")
    job_dir = Path(job["job_dir"])
    if not (job_dir / "tracks.json").is_file():
        raise HTTPException(409, detail="The tracked people of this job are missing. Upload the video again.")
    stats = job.get("stats") or {}
    try:
        zones = stalls.parse_zones(body.zones)
        browse = read_setting({"browse_sec": body.browse_sec if body.browse_sec is not None
                               else stats.get("browse_sec", stalls.BROWSE_SEC[0])}, "browse_sec", *stalls.BROWSE_SEC)
        view = stalls.parse_view(body.view or stats.get("view"))
    except ValueError as e:
        raise HTTPException(400, detail=str(e))
    settings = json.loads((job_dir / "stall_metrics.json").read_text(encoding="utf-8")).get("settings", {})
    jobs.update(job_id, {"recomputing": True})
    loop = asyncio.get_event_loop()

    def run():
        analyze_stalls_job(job_id, job["video_path"], str(job_dir), zones, load_tracks(str(job_dir)),
                           browse, view, settings, stats, jobs)

    try:
        await loop.run_in_executor(None, run)
    except Exception as e:
        raise HTTPException(500, detail=f"Could not apply the new areas: {e}")
    finally:
        jobs.update(job_id, {"recomputing": False, "phase": "", "progress": 100})
    jobs.update(job_id, {"config": {**(job.get("config") or {}), "zones": zones, "browse_sec": browse, "view": view}})
    _save_job(job_id)
    try:   # the adjusted areas come back when this video is uploaded again
        _save_stall_marks(marks.fingerprint_file(job["video_path"]), zones, browse, view, job.get("filename") or "")
    except Exception as e:
        print(f"[stall marks] could not remember the adjusted areas: {e}")
    return _build_response(job_id, jobs.get(job_id))


STALL_MARKS_DIR = OUTPUT_BASE / "stall_marks"   # apart from the shop marks (video_marks), so neither touches the other


class StallMarks(BaseModel):
    zones: list
    browse_sec: Optional[float] = None
    view: Optional[str] = None
    filename: Optional[str] = None


def _save_stall_marks(fp: str, zones: list, browse_sec: Optional[float], view: Optional[str], filename: str) -> dict:
    if not marks.valid_fingerprint(fp):
        raise ValueError("The video fingerprint must be 64 hex characters")
    record = {"fingerprint": fp, "filename": str(filename or "")[:200], "zones": stalls.parse_zones(zones),
              "settings": {"browse_sec": read_setting({"browse_sec": browse_sec if browse_sec is not None
                                                       else stalls.BROWSE_SEC[0]}, "browse_sec", *stalls.BROWSE_SEC),
                           "view": stalls.parse_view(view)},
              "updated_at": time.time()}
    STALL_MARKS_DIR.mkdir(parents=True, exist_ok=True)
    path = STALL_MARKS_DIR / f"{fp}.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(record, indent=2), encoding="utf-8")
    tmp.replace(path)
    return record


@app.get("/api/stall-marks/{fingerprint}")
async def get_stall_marks(fingerprint: str):
    if not marks.valid_fingerprint(fingerprint):
        raise HTTPException(400, detail="The video fingerprint must be 64 hex characters")
    path = STALL_MARKS_DIR / f"{fingerprint}.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise HTTPException(404, detail="No stall areas saved for this video")


@app.put("/api/stall-marks/{fingerprint}")
async def put_stall_marks(fingerprint: str, body: StallMarks):
    try:
        return _save_stall_marks(fingerprint, body.zones, body.browse_sec, body.view, body.filename or "")
    except ValueError as e:
        raise HTTPException(400, detail=str(e))


@app.get("/api/status/{job_id}")
async def get_status(job_id: str):
    """Get current job status (poll endpoint)."""
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, detail="Job not found")
    return _build_response(job_id, job)


@app.get("/api/stream/{job_id}")
async def stream_status(job_id: str):
    """
    Server-Sent Events stream for real-time job updates.
    Frontend connects here and receives JSON updates every ~0.5s.
    """
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, detail="Job not found")

    async def event_generator():
        last_seen = None
        timeout_start = time.time()
        max_wait = 600  # 10 minutes max

        while True:
            job = jobs.get(job_id)
            if not job:
                break

            # the frame, the progress, the phase and how many shop events are confirmed so far
            live = job.get("live_places") or {}
            current = (job.get("processed_frames", 0), job.get("progress", 0), job.get("phase"),
                       len(live.get("events") or []))
            status = job.get("status", "queued")

            # Send update if anything the client shows changed OR status changed
            if current != last_seen or status in ("done", "error"):
                last_seen = current
                data = json.dumps(_build_response(job_id, job))
                yield f"data: {data}\n\n"
                timeout_start = time.time()  # reset timeout

            if status in ("done", "error"):
                break

            # Safety timeout
            if time.time() - timeout_start > max_wait:
                yield f"data: {json.dumps({'status': 'error', 'error': 'Processing timed out'})}\n\n"
                break

            await asyncio.sleep(0.5)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/download/{job_id}/{file_type}")
async def download_file(job_id: str, file_type: str, request: Request):
    """
    Download a result file.
    Video uses HTTP Range requests so <video> can seek without full download.
    """
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, detail="Job not found")
    if job.get("status") != "done":
        raise HTTPException(400, detail="Job not complete yet")

    job_dir = Path(job["job_dir"])

    if file_type == "zip":
        zip_path = job_dir / "results.zip"
        if not zip_path.exists():
            _build_zip(job_id, job_dir, job.get("filename", "video"))
        return FileResponse(str(zip_path), filename=f"storefront_{job_id}.zip",
                            media_type="application/zip",
                            headers={"Access-Control-Allow-Origin": "*"})

    original = next(iter(sorted(job_dir.glob("input.*"))), job_dir / "input.mp4")
    file_map = {
        "video":    (job_dir / "annotated.mp4",  "video/mp4"),
        "original": (original, {".webm": "video/webm", ".mov": "video/quicktime", ".mkv": "video/x-matroska",
                                ".avi": "video/x-msvideo"}.get(original.suffix.lower(), "video/mp4")),
        "csv":      (job_dir / {"places": "place_events.csv", "stalls": "stall_events.csv"}.get(job.get("mode"), "viewers.csv"),
                     "text/csv"),
    }
    item = file_map.get(file_type)
    if not item:
        raise HTTPException(404, detail="Unknown file type")

    path, media_type = item
    if not path.exists():
        raise HTTPException(404, detail=f"{file_type} not found — processing may not have completed yet")

    file_size = path.stat().st_size

    # ?download=1: send the whole file as an attachment, so the browser saves it instead of playing it.
    # The <video> player never passes it and keeps streaming with Range requests below.
    if request.query_params.get("download") == "1":
        name = job.get("filename") or f"video{path.suffix}"
        if file_type == "video":
            name = f"tracking_{Path(name).stem}.mp4"
        elif file_type == "csv":
            name = path.name
        return FileResponse(str(path), media_type=media_type, filename=name,
                            headers={"Access-Control-Allow-Origin": "*", "Cache-Control": "no-cache"})

    # Range request support — required for browser <video> tag seek/stream
    range_header = request.headers.get("range")
    if range_header and file_type in ("video", "original"):
        try:
            range_val = range_header.replace("bytes=", "")
            parts = range_val.split("-")
            start = int(parts[0])
            end   = int(parts[1]) if parts[1] else file_size - 1
        except Exception:
            start, end = 0, file_size - 1
        end    = min(end, file_size - 1)
        length = end - start + 1

        def iter_range():
            with open(path, "rb") as f:
                f.seek(start)
                remaining = length
                while remaining > 0:
                    data = f.read(min(65536, remaining))
                    if not data:
                        break
                    remaining -= len(data)
                    yield data

        return StreamingResponse(
            iter_range(), status_code=206, media_type=media_type,
            headers={
                "Content-Range":               f"bytes {start}-{end}/{file_size}",
                "Accept-Ranges":               "bytes",
                "Content-Length":              str(length),
                "Access-Control-Allow-Origin": "*",
                "Cache-Control":               "no-cache",
            },
        )

    return FileResponse(str(path), media_type=media_type,
        headers={
            "Accept-Ranges":               "bytes",
            "Content-Length":              str(file_size),
            "Access-Control-Allow-Origin": "*",
            "Cache-Control":               "no-cache",
        })


@app.get("/api/file/{job_id}/{filename:path}")
async def get_named_file(job_id: str, filename: str):
    """Serve a file from the job directory (CSV, JSON, captured snapshots)."""
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, detail="Job not found")
    job_dir = Path(job["job_dir"]).resolve()
    path = (job_dir / filename).resolve()
    if job_dir not in path.parents or not path.is_file() or path.name == "tracks.json":  # stay inside the job folder
        raise HTTPException(404, detail="File not found")
    return FileResponse(str(path))


# ── Helpers ───────────────────────────────────────────────────

def _build_response(job_id: str, job: dict) -> dict:
    """Build the response dict for a job."""
    job_dir = Path(job.get("job_dir", ""))
    be_url = os.environ.get("BACKEND_URL", "http://localhost:8000")

    resp = {
        "job_id":            job_id,
        "status":            job.get("status", "queued"),
        "phase":             job.get("phase"),
        "progress":          job.get("progress", 0),
        "total_frames":      job.get("total_frames", 0),
        "processed_frames":  job.get("processed_frames", 0),
        "fps":               job.get("fps", 0.0),
        "frame_data":        job.get("frame_data"),
        "preview_frame":     job.get("preview_frame"),
        "error":             job.get("error"),
        "filename":          job.get("filename"),
        "created_at":        job.get("created_at"),
        "mode":              job.get("mode", "stand"),
    }
    # Confirmed shop events so far. A full snapshot, replaced on every update, so a reconnect
    # cannot add the same entry twice. The finished job sends places_result instead.
    if job.get("status") != "done" and isinstance(job.get("live_places"), dict):
        resp["live_places"] = job["live_places"]

    if job.get("status") == "done":
        resp["stats"]  = job.get("stats")
        resp["annotated_video_url"] = f"{be_url}/api/download/{job_id}/video"
        video = job_dir / "annotated.mp4"
        if video.is_file():   # changes whenever the video is written again (new marks), so a browser never plays the old copy
            resp["annotated_video_url"] += f"?v={video.stat().st_mtime_ns}"
        if resp["mode"] == "places":
            resp["places_result"] = job.get("places_result")
            resp["events_url"]    = f"{be_url}/api/file/{job_id}/place_events.csv"
            resp["can_adjust"]    = (job_dir / "tracks.json").is_file()   # jobs from before marks could be adjusted have none
        elif resp["mode"] == "stalls":
            resp["stalls_result"] = job.get("stalls_result")
            resp["events_url"]    = f"{be_url}/api/file/{job_id}/stall_events.csv"
            resp["can_adjust"]    = (job_dir / "tracks.json").is_file()
        else:
            resp["viewers"] = job.get("viewers")
            resp["viewers_url"] = f"{be_url}/api/file/{job_id}/viewers.csv"
            if (job_dir / "captures" / "engaged.json").exists():
                resp["engaged_json_url"] = f"{be_url}/api/file/{job_id}/captures/engaged.json"

    return resp


def _build_zip(job_id: str, job_dir: Path, video_name: str):
    """Create a ZIP of all result files."""
    zip_path = job_dir / "results.zip"
    files_to_include = ["annotated.mp4", "viewers.csv", "place_events.csv", "place_metrics.json", "identity.json",
                        "stall_events.csv", "stall_metrics.json"]
    cap_dir = job_dir / "captures"
    if cap_dir.is_dir():
        files_to_include += [f"captures/{f.name}" for f in sorted(cap_dir.iterdir()) if f.is_file()]
    with zipfile.ZipFile(str(zip_path), "w", zipfile.ZIP_DEFLATED) as zf:
        for fname in files_to_include:
            fpath = job_dir / fname
            if fpath.exists():
                zf.write(str(fpath), arcname=f"storefront_{job_id}/{fname}")
