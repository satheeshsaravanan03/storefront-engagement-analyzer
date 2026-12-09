"""
stalls_job.py
=============
The open-stall job: detect + track people (the same detector and tracker settings as the shop flow), then
stalls.analyze, the result files and a tracking video with the stall areas drawn on it.

Kept apart from processor.process_places_job so the shop-with-door flow is never touched; only its general
helpers (tracker settings, video writer, labels, saving tracks) are imported.
"""

import base64
import csv
import json
import time
import traceback
from collections import deque
from pathlib import Path
from typing import Dict

import cv2
import numpy as np

import stalls as stalls_mod
from processor import (MALL_MODELS, MALL_TRACKER, MALL_VIDEO_WIDTH, JobStore, csv_safe, draw_pill, load_tracks,
                       open_writer, read_setting, replace_file, save_tracks)

STALL_EVENT_FIELDS = ["label", "person_id", "event", "stall", "start_s", "end_s", "duration_s", "still_s",
                      "at_start", "at_end"]
# BGR, the same colours as the page's shop colours (#00C800, #008CFF, #C800C8, ...)
STALL_COLORS = [(0, 200, 0), (255, 140, 0), (200, 0, 200), (0, 180, 255), (255, 80, 80), (120, 200, 0),
                (0, 120, 255), (180, 180, 0)]
STAFF_COLOR = (150, 150, 150)
IGNORE_COLOR = (90, 90, 90)


def _zone_color(zones: list, z: dict) -> tuple:
    if z["kind"] == "staff":
        return STAFF_COLOR
    if z["kind"] == "ignore":
        return IGNORE_COLOR
    stalls = [s for s in zones if s["kind"] == "stall"]
    return STALL_COLORS[stalls.index(z) % len(STALL_COLORS)]


def draw_zones(frame: np.ndarray, zones: list, alpha: float = 0.18):
    """The marked areas, filled lightly with an outline and their name, on a frame of any size."""
    h, w = frame.shape[:2]
    overlay = frame.copy()
    polys = []
    for z in zones:
        pts = np.array([[int(x * w), int(y * h)] for x, y in z["area"]], dtype=np.int32)
        polys.append((z, pts))
        cv2.fillPoly(overlay, [pts], _zone_color(zones, z))
    cv2.addWeighted(overlay, alpha, frame, 1.0 - alpha, 0, frame)
    for z, pts in polys:
        color = _zone_color(zones, z)
        cv2.polylines(frame, [pts], True, color, 2, cv2.LINE_AA)
        top = pts[np.argmin(pts[:, 1])]
        name = z["name"] if z["kind"] == "stall" else ("Staff" if z["kind"] == "staff" else "Ignored")
        draw_pill(frame, name, top[0] - 10, top[1] - 4, color, 0.45, 0.85)


def preview_jpeg(frame: np.ndarray, boxes: list, zones: list, width: int = 640) -> str:
    sc = width / frame.shape[1]
    small = cv2.resize(frame, (width, max(1, int(frame.shape[0] * sc))))
    draw_zones(small, zones)
    for tid, x1, y1, x2, y2 in boxes:
        cv2.rectangle(small, (int(x1 * sc), int(y1 * sc)), (int(x2 * sc), int(y2 * sc)), (225, 225, 225), 1, cv2.LINE_AA)
    _, jpg = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 70])
    return base64.b64encode(jpg.tobytes()).decode()


def render_stalls_video(video_path: str, out_path: str, zones: list, res: dict, tracks: Dict[int, list],
                        fps: float, stride: int, on_progress=None):
    """
    The tracking video: the stall areas, every tracked person (staff in grey) and, while someone is browsing a
    stall, their box in that stall's colour with "browsing". It plays at normal speed on the analysed frames.
    """
    cap = cv2.VideoCapture(video_path)
    if not cap.isOpened():
        raise ValueError(f"Cannot open video: {video_path}")
    W, H = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    sc = min(1.0, MALL_VIDEO_WIDTH / max(W, H))
    size = (int(W * sc) // 2 * 2, int(H * sc) // 2 * 2)
    writer = open_writer(out_path, fps / stride, size)

    seen: Dict[int, list] = {}
    for tid, obs in tracks.items():
        for fid, x1, y1, x2, y2 in obs:
            seen.setdefault(fid, []).append((tid, x1, y1, x2, y2))
    stall_names = [z["name"] for z in zones if z["kind"] == "stall"]
    colors = {n: STALL_COLORS[i % len(STALL_COLORS)] for i, n in enumerate(stall_names)}
    browsing = stalls_mod.browsing_at(res["events"])
    person_of, roles, labels = res["person_of"], res["roles"], res["labels"]

    fid = 0
    while cap.grab():
        if fid % stride == 0:
            ok, frame = cap.retrieve()
            if not ok:
                break
            if frame.shape[1] != size[0] or frame.shape[0] != size[1]:
                frame = cv2.resize(frame, size, interpolation=cv2.INTER_AREA)
            draw_zones(frame, zones)
            t = fid / fps
            now_browsing = 0
            for tid, x1, y1, x2, y2 in seen.get(fid, []):
                pid = person_of.get(tid, tid)
                role = roles.get(tid, "customer")
                if role == "fixture":
                    continue
                p1, p2 = (int(x1 * sc), int(y1 * sc)), (int(x2 * sc), int(y2 * sc))
                at = next((n for n, spans in browsing.items() if any(s <= t <= e and p == pid for s, e, p in spans)), None)
                if role != "customer":
                    cv2.rectangle(frame, p1, p2, STAFF_COLOR, 1, cv2.LINE_AA)
                    draw_pill(frame, "staff" if role == "staff" else "ignored", p1[0], p1[1] - 16, (70, 70, 70), 0.35, 0.6)
                elif at:
                    now_browsing += 1
                    cv2.rectangle(frame, p1, p2, colors[at], 2, cv2.LINE_AA)
                    draw_pill(frame, f"{labels.get(pid, '')} browsing", p1[0], p1[1] - 16, colors[at], 0.4, 0.85)
                else:
                    cv2.rectangle(frame, p1, p2, (225, 225, 225), 1, cv2.LINE_AA)
                    draw_pill(frame, labels.get(pid, ""), p1[0], p1[1] - 16, (40, 40, 40), 0.35, 0.65)
            draw_pill(frame, f"t {t:.1f}s   in view {len(seen.get(fid, []))}   browsing now {now_browsing}",
                      8, 8, (30, 30, 30), 0.45, 0.6)
            writer.write(frame)
            if on_progress and total and fid % (stride * 10) == 0:
                on_progress(fid / total)
        fid += 1
    cap.release()
    writer.release()


def analyze_stalls_job(job_id: str, video_path: str, job_dir: str, zones: list, data: dict, browse_sec: float,
                       view: str, settings: dict, stats: dict, jobs: JobStore):
    """Everything after the people are tracked. Runs when tracking finishes and again when the areas are adjusted."""
    W, H, FPS, stride = data["width"], data["height"], data["fps"], data["stride"]
    jobs.update(job_id, {"phase": "finding browsers", "progress": 90, "preview_frame": None})
    res = stalls_mod.analyze(data["tracks"], zones, W, H, FPS, stride, data["last_fid"], browse_sec, view)

    out_dir = Path(job_dir)
    tmp = {name: out_dir / f"tmp_{name}" for name in ("stall_events.csv", "stall_metrics.json", "annotated.mp4")}
    try:
        with open(tmp["stall_events.csv"], "w", newline="", encoding="utf-8-sig") as f:
            wr = csv.DictWriter(f, fieldnames=STALL_EVENT_FIELDS, extrasaction="ignore")
            wr.writeheader()
            wr.writerows({**e, "stall": csv_safe(e["stall"])} for e in res["events"])
        tmp["stall_metrics.json"].write_text(json.dumps({
            "zones": zones, "metrics": res["metrics"],
            "settings": {**settings, "browse_sec": browse_sec, "view": view},
        }, indent=2), encoding="utf-8")
        jobs.update(job_id, {"phase": "rendering video"})
        render_stalls_video(video_path, str(tmp["annotated.mp4"]), zones, res, data["tracks"], FPS, stride,
                            on_progress=lambda frac: jobs.update(job_id, {"progress": 90 + int(min(frac, 1.0) * 9)}))
        for name in ("annotated.mp4", "stall_events.csv", "stall_metrics.json"):
            replace_file(tmp[name], out_dir / name)
    except Exception:
        for path in tmp.values():
            path.unlink(missing_ok=True)
        raise
    (out_dir / "results.zip").unlink(missing_ok=True)

    summary = res["metrics"]["summary"]
    jobs.update(job_id, {
        "status": "done", "phase": "", "progress": 100,
        "stats": {**stats, "people": summary["people"], "browsers": summary["browsers"],
                  "browse_sec": browse_sec, "view": view},
        "stalls_result": {"zones": zones, "events": res["events"], "metrics": res["metrics"]},
    })


def process_stalls_job(job_id: str, video_path: str, job_dir: str, config: dict, jobs: JobStore):
    """Open stalls: read -> detect + track -> browsers per stall -> result files and the tracking video."""
    try:
        from ultralytics import YOLO
        import torch

        zones = stalls_mod.parse_zones(config.get("zones"))
        view = stalls_mod.parse_view(config.get("view"))
        browse_sec = read_setting(config, "browse_sec", *stalls_mod.BROWSE_SEC)
        model_name = str(config.get("model", "yolov8m.pt"))
        if model_name not in MALL_MODELS:
            raise ValueError(f"Unknown model: {model_name}")
        confidence = read_setting(config, "confidence", 0.35, 0.05, 0.95)
        iou = read_setting(config, "iou", 0.6, 0.3, 0.9)
        imgsz = int(read_setting(config, "imgsz", 1280, 320, 1920))
        analysis_fps = read_setting(config, "analysis_fps", 12, 2, 30)
        device = "0" if torch.cuda.is_available() else "cpu"

        jobs.update(job_id, {"status": "processing", "phase": "loading model"})
        model = YOLO(model_name)
        _ = model(np.zeros((640, 640, 3), dtype=np.uint8), verbose=False, device=device)

        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            raise ValueError(f"Cannot open video: {video_path}")
        W, H = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        FPS = float(cap.get(cv2.CAP_PROP_FPS)) or 25.0
        TOTAL = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        stride = max(1, round(FPS / analysis_fps))
        jobs.update(job_id, {"phase": "tracking people", "total_frames": TOTAL, "resolution": f"{W}x{H}",
                             "source_fps": FPS})

        tracks: Dict[int, list] = {}
        fps_buf = deque(maxlen=30)
        preview_every = max(1, (TOTAL // stride) // 100) if TOTAL > 0 else 5
        fid = k = 0
        while cap.grab():
            if fid % stride:
                fid += 1
                continue
            ok, frame = cap.retrieve()
            if not ok:
                break
            t0 = time.time()
            try:
                results = model.track(frame, persist=True, classes=[0], conf=confidence, iou=iou, imgsz=imgsz,
                                      tracker=MALL_TRACKER, verbose=False, device=device)
            except Exception:
                fid += 1
                continue
            boxes = []
            r = results[0]
            if r.boxes is not None and r.boxes.id is not None:
                for box, tid in zip(r.boxes.xyxy.cpu().numpy(), r.boxes.id.cpu().numpy().astype(int)):
                    x1, y1, x2, y2 = (float(v) for v in box)
                    boxes.append((int(tid), x1, y1, x2, y2))
                    tracks.setdefault(int(tid), []).append((fid, x1, y1, x2, y2))
            fps_buf.append(1.0 / max(time.time() - t0, 1e-6))
            if k % preview_every == 0:
                jobs.update(job_id, {
                    "progress": min(89, int(fid / TOTAL * 90)) if TOTAL > 0 else 0,
                    "processed_frames": fid,
                    "fps": round(float(np.mean(fps_buf)), 1),
                    "preview_frame": preview_jpeg(frame, boxes, zones),
                    "frame_data": {"time_sec": round(fid / FPS, 1),
                                   "duration_sec": round(TOTAL / FPS, 1) if TOTAL and FPS else None,
                                   "people_now": len(boxes), "tracks": len(tracks),
                                   "fps": round(float(np.mean(fps_buf)), 1)},
                })
            fid += 1
            k += 1
        cap.release()

        save_tracks(job_dir, {"width": W, "height": H, "fps": FPS, "stride": stride, "last_fid": fid - 1,
                              "tracks": tracks, "signatures": {}})
        data = load_tracks(job_dir)
        jobs.update(job_id, {"processed_frames": fid})
        analyze_stalls_job(
            job_id, video_path, job_dir, zones, data, browse_sec, view,
            {"model": model_name, "imgsz": imgsz, "analysis_fps": round(FPS / stride, 1), "confidence": confidence},
            {"duration_sec": round(fid / max(FPS, 1), 1), "resolution": f"{W}x{H}", "source_fps": round(FPS, 1),
             "total_frames": fid, "tracks": len(tracks), "model": model_name, "analysis_fps": round(FPS / stride, 1)},
            jobs,
        )
    except Exception as e:
        jobs.update(job_id, {"status": "error",
                             "error": f"{type(e).__name__}: {str(e)}\n{traceback.format_exc()[-800:]}"})
