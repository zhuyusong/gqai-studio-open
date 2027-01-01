"""Loopback web interface for local video editing."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
from threading import RLock
import time
import uuid
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from . import feed_mix_api, material_library
from .media import atomic_json, probe
from .roughcut import (
    RoughcutError, create_timeline, detect_silences, kept_ranges, load_timeline,
    master_timeline, normalize_transcript, public_timeline, render_video,
    save_timeline, undo, update_cut, update_segment, write_fcpxml,
)

WEB_ROOT = Path(__file__).parent / "web"
RUNTIME_ROOT = Path(os.environ.get("GQAI_ROUGHCUT_RUNTIME", "runtime")).resolve()
JOB_ID = re.compile(r"[0-9a-f]{32}")
EDIT_LOCKS = tuple(RLock() for _ in range(32))

app = FastAPI(title="GQAI Roughcut")


def _check_local_request(request: Request) -> None:
    if request.url.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise HTTPException(403, "请从本机访问剪辑工作台")
    if request.method in {"GET", "HEAD"}:
        return
    origin = request.headers.get("origin", "")
    try:
        supplied = urlsplit(origin)
        expected = urlsplit(str(request.base_url))
        valid = (
            supplied.scheme == expected.scheme and supplied.netloc == expected.netloc
            and supplied.path in {"", "/"} and not supplied.query and not supplied.fragment
            and request.headers.get("sec-fetch-site") in {None, "same-origin"}
        )
    except ValueError:
        valid = False
    if not valid:
        raise HTTPException(403, "请从本机工作台发起编辑请求")


@app.middleware("http")
async def local_requests(request: Request, call_next):
    try:
        _check_local_request(request)
    except HTTPException as exc:
        return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
    return await call_next(request)


def _error(exc: Exception) -> HTTPException:
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, RoughcutError):
        return HTTPException(409, str(exc))
    if isinstance(exc, subprocess.CalledProcessError):
        return HTTPException(400, "无法处理此媒体，请检查文件和 FFmpeg")
    return HTTPException(400, str(exc))


@app.exception_handler(RoughcutError)
@app.exception_handler(subprocess.CalledProcessError)
@app.exception_handler(ValueError)
async def editing_error(request: Request, exc: Exception):
    error = _error(exc)
    return JSONResponse({"detail": error.detail}, status_code=error.status_code)


def _job_meta(job_id: str) -> tuple[Path, dict]:
    jobs = (RUNTIME_ROOT / "jobs").resolve()
    directory = (jobs / job_id).resolve()
    if not JOB_ID.fullmatch(job_id) or directory.parent != jobs:
        raise HTTPException(404, "项目不存在")
    try:
        value = json.loads((directory / "job.json").read_text(encoding="utf-8-sig"))
    except FileNotFoundError as exc:
        raise HTTPException(404, "项目不存在") from exc
    except (OSError, ValueError) as exc:
        raise HTTPException(500, "项目数据无法读取") from exc
    if not isinstance(value, dict):
        raise HTTPException(500, "项目数据格式无效")
    return directory, value


def _file(directory: Path, relative: str) -> Path:
    target = (directory / relative).resolve()
    if directory not in target.parents or not target.is_file():
        raise HTTPException(404, "文件不存在")
    return target


def _source(directory: Path, metadata: dict) -> Path:
    relative = metadata.get("video")
    if not isinstance(relative, str) or Path(relative).suffix.lower() not in material_library.VIDEOS:
        raise HTTPException(404, "原片不存在")
    return _file(directory, relative)


def _job_view(directory: Path, metadata: dict) -> dict:
    return {"job_id": directory.name, "filename": metadata.get("filename", "原片")}


def _edit_lock(job_id: str):
    return EDIT_LOCKS[hash(job_id) % len(EDIT_LOCKS)]


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(WEB_ROOT / "index.html", headers={"Cache-Control": "no-store"})


@app.get("/api/health")
def health():
    return {"status": "ok"}


@app.get("/api/jobs")
def list_jobs():
    entries = []
    for record in (RUNTIME_ROOT / "jobs").glob("*/job.json"):
        try:
            directory, value = _job_meta(record.parent.name)
            _source(directory, value)
            entries.append((record.stat().st_mtime, _job_view(directory, value)))
        except (HTTPException, OSError):
            continue
    return {"jobs": [entry for _, entry in sorted(entries, key=lambda pair: pair[0], reverse=True)]}


@app.post("/api/jobs/raw")
async def upload_project(request: Request, filename: str):
    asset = await material_library.import_asset(request, filename, allowed=material_library.VIDEOS)
    return await run_in_threadpool(material_library.create_project, asset["id"])


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str):
    directory, metadata = _job_meta(job_id)
    _source(directory, metadata)
    return _job_view(directory, metadata) | {
        "source_url": f"/api/jobs/{job_id}/source",
        "has_timeline": (directory / "text-roughcut.json").is_file(),
    }


@app.get("/api/jobs/{job_id}/source")
def source_file(job_id: str):
    directory, metadata = _job_meta(job_id)
    return FileResponse(_source(directory, metadata))


@app.post("/api/jobs/{job_id}/transcript")
def import_transcript(job_id: str, transcript: dict):
    with _edit_lock(job_id):
        directory, metadata = _job_meta(job_id)
        if (directory / "text-roughcut.json").is_file():
            raise HTTPException(409, "项目已有时间轴。请新建项目后导入另一份文稿")
        source = _source(directory, metadata)
        media = probe(source)
        segments = normalize_transcript(transcript, media["duration_seconds"])
        if not segments:
            raise HTTPException(422, "文稿需要包含可用的文本片段")
        silences = detect_silences(source) if media["has_audio"] else []
        timeline = create_timeline(media, segments, silences)
        view = public_timeline(timeline)
        save_timeline(directory, timeline)
        return view


@app.get("/api/jobs/{job_id}/timeline")
def get_timeline(job_id: str):
    directory, _ = _job_meta(job_id)
    return public_timeline(load_timeline(directory))


class Revision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_revision: int | None = Field(default=None, ge=1)


class SegmentPatch(Revision):
    text: str | None = Field(default=None, max_length=5000)
    included: bool | None = None


class CutPatch(Revision):
    enabled: bool


def _change_timeline(job_id, expected_revision, change, *args, **kwargs):
    with _edit_lock(job_id):
        directory, _ = _job_meta(job_id)
        timeline = load_timeline(directory)
        if expected_revision is not None and expected_revision != timeline["revision"]:
            raise HTTPException(409, "时间轴已更新，请重新打开项目")
        change(timeline, *args, **kwargs)
        view = public_timeline(timeline)
        save_timeline(directory, timeline)
        return view


@app.patch("/api/jobs/{job_id}/timeline/segments/{segment_id}")
def patch_timeline_segment(job_id: str, segment_id: str, request: SegmentPatch):
    if request.text is None and request.included is None:
        raise HTTPException(422, "没有需要修改的字段")
    return _change_timeline(job_id, request.expected_revision, update_segment, segment_id,
                            text=request.text, included=request.included)


@app.patch("/api/jobs/{job_id}/timeline/cuts/{cut_id}")
def patch_timeline_cut(job_id: str, cut_id: str, request: CutPatch):
    return _change_timeline(job_id, request.expected_revision, update_cut, cut_id,
                            enabled=request.enabled)


@app.post("/api/jobs/{job_id}/timeline/undo")
def undo_timeline(job_id: str, request: Revision | None = None):
    return _change_timeline(job_id, request.expected_revision if request else None, undo)


def _render_timeline(job_id: str, *, preview: bool):
    with _edit_lock(job_id):
        directory, metadata = _job_meta(job_id)
        source = _source(directory, metadata)
        timeline = load_timeline(directory)
        revision = timeline["revision"]
        ranges = kept_ranges(timeline)
        if preview:
            video = directory / "previews" / f"roughcut-r{revision}.mp4"
        else:
            export_dir = directory / "exports" / (
                f"text-{time.strftime('%Y%m%d-%H%M%S')}-r{revision}-{uuid.uuid4().hex[:6]}"
            )
            video = export_dir / "roughcut.mp4"
        media = render_video(source, video, ranges, preview=preview)
        base = f"/api/jobs/{job_id}/files/"
        result = {"video_url": base + video.relative_to(directory).as_posix(),
                  "revision": revision, "media": media, "summary": public_timeline(timeline)["summary"]}
        if not preview:
            xml = export_dir / "roughcut.xml"
            master_path = export_dir / "master-timeline.json"
            master = master_timeline(timeline)
            master.write_json(master_path)
            write_fcpxml(source, xml, timeline, master)
            atomic_json(export_dir / "text-roughcut.json", timeline)
            metadata.update(
                latest_export=video.relative_to(directory).as_posix(),
                latest_xml=xml.relative_to(directory).as_posix(),
                latest_master_timeline=master_path.relative_to(directory).as_posix(),
                latest_export_kind="timeline",
                latest_export_revision=revision,
            )
            atomic_json(directory / "job.json", metadata)
            result.update(xml_url=base + metadata["latest_xml"],
                          master_timeline_url=base + metadata["latest_master_timeline"])
        return result


@app.post("/api/jobs/{job_id}/preview")
def render_timeline_preview(job_id: str):
    return _render_timeline(job_id, preview=True)


@app.post("/api/jobs/{job_id}/timeline/export")
def export_text_timeline(job_id: str):
    return _render_timeline(job_id, preview=False)


@app.get("/api/jobs/{job_id}/files/{relative:path}")
def rendered_file(job_id: str, relative: str):
    pattern = r"(?:previews/roughcut-r\d+\.mp4|exports/text-[0-9-]+-r\d+-[0-9a-f]{6}/(?:roughcut\.(?:mp4|xml)|master-timeline\.json))"
    if not re.fullmatch(pattern, relative):
        raise HTTPException(404, "文件不存在")
    directory, _ = _job_meta(job_id)
    return FileResponse(_file(directory, relative))


app.include_router(material_library.router)
app.include_router(feed_mix_api.router)
app.mount("/assets", StaticFiles(directory=WEB_ROOT), name="assets")
