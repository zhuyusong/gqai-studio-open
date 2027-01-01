"""Local, content-addressed user assets shared by the studio and library page."""
from __future__ import annotations

import json
import mimetypes
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
import uuid

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict
from typing import Literal

from .media import atomic_json, file_sha256, probe, prepare_browser_preview

router = APIRouter()
LOCK = threading.RLock()
IDENTITY = re.compile(r"[0-9a-f]{64}\Z")
VIDEOS = {'.mp4', '.mov', '.mkv', '.webm', '.m4v', '.avi'}
IMAGES = {'.png', '.jpg', '.jpeg', '.webp', '.gif'}
AUDIO = {'.mp3', '.wav', '.m4a', '.aac', '.flac', '.ogg'}
DOCUMENTS = {'.txt', '.json', '.srt', '.vtt'}
ALLOWED = VIDEOS | IMAGES | AUDIO | DOCUMENTS


def settings(root: Path) -> dict:
    path = root / 'material-library-settings.json'
    value = json.loads(path.read_text('utf-8')) if path.is_file() else {}
    return {'folder': str((root / 'material-library').resolve()), **value}


def set_folder(root: Path, folder: str) -> dict:
    path = Path(folder.strip()).expanduser()
    if not path.is_absolute() or not path.is_dir():
        raise ValueError('请选择已存在的文件夹，并填写完整路径')
    path = path.resolve()
    # Validate before saving so an unavailable folder never replaces the current one.
    with os.scandir(path):
        pass
    with LOCK:
        value = settings(root)
        folders = list(dict.fromkeys([*value.get('folders', []), value['folder'], str(path)]))
        value.update(folder=str(path), folders=folders)
        atomic_json(root / 'material-library-settings.json', value)
    return value


def _read_asset(record: Path, root: Path) -> dict | None:
    try:
        value = json.loads(record.read_text('utf-8'))
    except (OSError, ValueError):
        return None
    for location in [value, *value.get('locations', [])]:
        item = _read_location(record, root, {**value, **location})
        if item:
            return item
    return None


def _read_location(record: Path, root: Path, value: dict, *, check_stamp: bool = True) -> dict | None:
    try:
        if value.get('folder'):
            folder = Path(value['folder']).resolve()
            allowed = settings(root)
            if str(folder) not in [allowed['folder'], *allowed.get('folders', [])]:
                return None
            path = (folder / value['file']).resolve()
            if not path.is_relative_to(folder):
                return None
        else:
            path = (record.parent / value['file']).resolve()
            if path.parent != record.parent.resolve():
                return None
        stat = path.stat()
        if not path.is_file() or (check_stamp and value.get('stamp') and value['stamp'] != [stat.st_size, stat.st_mtime_ns]):
            return None
        return {**value, 'id': record.parent.name, 'path': path, 'kind': value.get('kind', 'video'),
                'size': stat.st_size, 'created_at': value.get('created_at', record.stat().st_mtime)}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _locations(previous: dict) -> list[dict]:
    current = {key: previous.get(key) for key in ('folder', 'file', 'stamp')}
    values = [*previous.get('locations', [])]
    if current['file'] and current not in values:
        values.append(current)
    return values


def _scan_folder(root: Path, folder: Path) -> list[dict]:
    records = root / 'material-library'
    existing = [_read_asset(p, root) for p in records.glob('*/asset.json') if IDENTITY.fullmatch(p.parent.name)]
    cached = {v['path']: v for v in existing if v}
    result = {}
    for directory, dirs, files in os.walk(folder, followlinks=False):
        dirs[:] = [name for name in dirs if not name.startswith('.') and not (Path(directory) / name).is_symlink()]
        for name in files:
            path = Path(directory) / name
            if path.suffix.lower() not in ALLOWED or path.is_symlink():
                continue
            # The legacy default folder also contains private metadata and previews.
            legacy = path.parent.parent == records and IDENTITY.fullmatch(path.parent.name)
            if (path.resolve() == (root / 'material-library-settings.json').resolve() or
                    (path.parent.resolve() == records.resolve() and name == 'imported-sources.json') or
                    (legacy and name in {'asset.json', 'preview.webm'})):
                continue
            try:
                stat = path.stat()
                if not stat.st_size:
                    continue
                path = path.resolve()
                prior = cached.get(path)
                stamp = [stat.st_size, stat.st_mtime_ns]
                if prior and prior.get('stamp') == stamp:
                    result[prior['id']] = prior
                    continue
                identity = file_sha256(path)
                record = records / identity / 'asset.json'
                previous = json.loads(record.read_text('utf-8')) if record.is_file() else {}
                suffix = path.suffix.lower()
                kind = 'video' if suffix in VIDEOS else 'image' if suffix in IMAGES else 'audio' if suffix in AUDIO else 'document'
                value = {**previous, 'folder': str(folder), 'file': path.relative_to(folder).as_posix(),
                         'name': previous.get('name', path.name) if legacy else path.name, 'kind': kind, 'size': stat.st_size, 'stamp': stamp,
                         'created_at': previous.get('created_at', stat.st_mtime),
                         'reusable': previous.get('reusable', kind in {'video', 'image'}),
                         'locations': _locations(previous)}
                if kind in {'video', 'audio'} and not value.get('media'):
                    value['media'] = probe(path)
                # A scan registers files in place; it never copies or moves them.
                record.parent.mkdir(parents=True, exist_ok=True)
                atomic_json(record, value)
                result[identity] = {**value, 'id': identity, 'path': path}
            except (OSError, ValueError, TypeError, subprocess.CalledProcessError):
                continue
    return sorted(result.values(), key=lambda v: v['created_at'], reverse=True)


def studio():
    from . import webapp
    return webapp


def add(root: Path, source: Path, name: str, *, media: dict | None = None,
        reusable: bool = False, source_material_id: str | None = None,
        processing: dict | None = None) -> dict:
    """Copy an already accepted upload; references are never automatic footage."""
    suffix = source.suffix.lower()
    if suffix not in ALLOWED or not source.is_file() or not source.stat().st_size:
        raise ValueError('请选择有效的素材文件')
    identity = file_sha256(source)
    directory = root / 'material-library' / identity
    kind = ('video' if suffix in VIDEOS else 'image' if suffix in IMAGES
            else 'audio' if suffix in AUDIO else 'document')
    with LOCK:
        directory.mkdir(parents=True, exist_ok=True)
        record = directory / 'asset.json'
        previous = json.loads(record.read_text('utf-8')) if record.exists() else {}
        folder = Path(settings(root)['folder'])
        external = folder.resolve() != (root / 'material-library').resolve()
        if external:
            if not folder.is_dir():
                raise ValueError('素材文件夹不可用，请在设置中重新选择')
            filename = Path(name).name[:200] or ('asset' + suffix)
            target = folder / filename
            attempt = 0
            while target.exists() and (not target.is_file() or file_sha256(target) != identity):
                attempt += 1
                tail = '-' + identity[:12] + (f'-{attempt}' if attempt > 1 else '')
                target = folder / (Path(filename).stem + tail + suffix)
        else:
            target = directory / (previous.get('file', 'asset' + suffix) if not previous.get('folder') else 'asset' + suffix)
        if target.resolve().parent != (folder if external else directory).resolve():
            raise ValueError('素材记录路径无效')
        if not target.exists():
            temporary = target.parent / (uuid.uuid4().hex + '.tmp')
            try:
                shutil.copyfile(source, temporary)
                temporary.replace(target)
            finally:
                temporary.unlink(missing_ok=True)
        value = {**{k:v for k,v in previous.items() if k not in {'folder', 'stamp'}}, 'file': target.name,
                 'name': previous.get('name') or Path(name).name[:200],
                 'kind': kind, 'size': target.stat().st_size,
                 'created_at': previous.get('created_at', time.time()),
                 'reusable': previous.get('reusable', bool(previous) and 'kind' not in previous) or reusable,
                 'locations': _locations(previous)}
        stat = target.stat()
        value['stamp'] = [stat.st_size, stat.st_mtime_ns]
        if external:
            stat = target.stat()
            value.update(folder=str(folder.resolve()), stamp=[stat.st_size, stat.st_mtime_ns])
        if media is not None:
            value['media'] = media
        if source_material_id is not None:
            if kind != 'video' or not IDENTITY.fullmatch(source_material_id):
                raise ValueError('粗剪素材来源无效')
            value.update(processed_for_roughcut=True, source_material_id=source_material_id,
                         processing=processing or {})
        atomic_json(record, value)
    return {**value, 'id': identity, 'path': target}


def assets(root: Path) -> list[dict]:
    with LOCK:
        folder = Path(settings(root)['folder']).resolve()
        if folder == (root / 'material-library').resolve():
            folder.mkdir(parents=True, exist_ok=True)
        if not folder.is_dir():
            raise ValueError('素材文件夹不可用，请在设置中重新选择')
        with os.scandir(folder):
            pass
        return _scan_folder(root, folder)


def selected(root: Path, identity: str) -> dict:
    if not IDENTITY.fullmatch(identity):
        raise HTTPException(404, '素材不存在')
    record = root / 'material-library' / identity / 'asset.json'
    value = _read_asset(record, root)
    if value is None:
        try:
            saved = json.loads(record.read_text('utf-8'))
            if any(_read_location(record, root, {**saved, **location}, check_stamp=False)
                   for location in [saved, *saved.get('locations', [])]):
                raise HTTPException(409, '素材文件已更改，请重新选择')
        except (OSError, ValueError, TypeError):
            pass
        raise HTTPException(404, '素材不存在')
    return value


def public(value: dict) -> dict:
    return {key: item for key, item in value.items() if key not in {'path', 'file', 'reusable', 'folder', 'stamp', 'locations'}} | {
        'url': f"/api/material-library/{value['id']}/file",
        'preview_url': f"/api/material-library/{value['id']}/playback" if value['kind'] == 'video' else f"/api/material-library/{value['id']}/file"}


def sync_existing(root: Path) -> int:
    """Archive known upload slots from older projects, without moving originals."""
    checkpoint = root / 'material-library' / 'imported-sources.json'
    with LOCK:
        seen = json.loads(checkpoint.read_text('utf-8')) if checkpoint.exists() else {}
        count = 0
        for pattern, fields in (
            ('jobs/*/job.json', [('video', 'filename', False), ('target_original_video', 'target_filename', True),
                                 ('target_video', 'target_filename', True), ('creative_material', 'creative_material_filename', True)]),
        ):
            for record in root.glob(pattern):
                try:
                    value = json.loads(record.read_text('utf-8'))
                    for field, label, reusable in fields:
                        relative = value.get(field)
                        if not isinstance(relative, str) or not relative:
                            continue
                        if field == 'target_video' and value.get('target_original_video'):
                            continue
                        path = (record.parent / relative).resolve()
                        if record.parent.resolve() not in path.parents or not path.is_file() or path.suffix.lower() not in ALLOWED:
                            continue
                        stat = path.stat()
                        key = str(path.relative_to(root.resolve()))
                        stamp = [stat.st_size, stat.st_mtime_ns]
                        if seen.get(key) == stamp:
                            continue
                        add(root, path, value.get(label) or path.name, reusable=reusable)
                        seen[key] = stamp
                        count += 1
                except (OSError, ValueError, TypeError):
                    continue
        checkpoint.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(checkpoint, seen)
        return count


@router.get('/materials', include_in_schema=False)
def library_page():
    return FileResponse(studio().WEB_ROOT / 'materials.html', headers={'Cache-Control': 'no-store'})


@router.get('/api/material-library')
def list_assets():
    try:
        return {'materials': [public(v) for v in assets(studio().RUNTIME_ROOT)],
                'settings': settings(studio().RUNTIME_ROOT)}
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get('/api/material-library/catalog', summary='查询当前素材库中的素材')
def catalog(kind: Literal['video', 'image', 'audio', 'document'] | None = None,
            search: str = '', offset: int = 0, limit: int = 100):
    if offset < 0 or not 1 <= limit <= 200 or len(search) > 200:
        raise HTTPException(400, '素材分页参数无效')
    try:
        values = [public(value) for value in assets(studio().RUNTIME_ROOT)
                  if (kind is None or value['kind'] == kind) and search.casefold() in value['name'].casefold()]
        return {'scope': 'material_library', 'materials': values[offset:offset + limit],
                'total': len(values), 'offset': offset, 'has_more': offset + limit < len(values)}
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc


class FolderInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    folder: str


@router.get('/api/material-library/settings')
def read_settings():
    return settings(studio().RUNTIME_ROOT)


@router.put('/api/material-library/settings')
def save_settings(body: FolderInput):
    try:
        return set_folder(studio().RUNTIME_ROOT, body.folder)
    except (ValueError, OSError) as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post('/api/material-library/sync')
async def sync_assets():
    return {'imported': await run_in_threadpool(sync_existing, studio().RUNTIME_ROOT)}


@router.post('/api/material-library/raw')
async def upload_asset(request: Request, filename: str):
    return await import_asset(request, filename, allowed=ALLOWED)


async def import_asset(request: Request, filename: str, *, allowed: set[str]):
    web = studio()
    suffix = Path(filename).suffix.lower()
    if suffix not in allowed:
        raise HTTPException(415, '不支持此素材格式')
    folder = web.RUNTIME_ROOT / 'material-library'
    folder.mkdir(parents=True, exist_ok=True)
    temporary = folder / (uuid.uuid4().hex + suffix)
    limit = 4 * 1024**3 if suffix in VIDEOS else 20 * 1024**2
    try:
        size = 0
        with temporary.open('wb') as output:
            async for chunk in request.stream():
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, '素材超过大小上限')
                output.write(chunk)
        media = None
        if suffix in VIDEOS | AUDIO:
            media = await run_in_threadpool(probe, temporary)
            if not media.get('has_video' if suffix in VIDEOS else 'has_audio'):
                raise ValueError('素材不包含有效的媒体轨道')
        elif suffix in IMAGES:
            from PIL import Image
            with Image.open(temporary) as image:
                image.verify()
        else:
            temporary.read_text('utf-8-sig')
        value = await run_in_threadpool(add, web.RUNTIME_ROOT, temporary, filename,
                                       media=media, reusable=suffix in VIDEOS | IMAGES)
        return public(value)
    except HTTPException:
        raise
    except Exception as exc:
        raise web._error(exc) from exc
    finally:
        temporary.unlink(missing_ok=True)


@router.get('/api/material-library/{identity}/file')
def asset_file(identity: str, download: bool = False):
    value = selected(studio().RUNTIME_ROOT, identity)
    mime = mimetypes.guess_type(value['path'].name)[0] or 'application/octet-stream'
    # HTML-like documents are downloads, never executable browser pages.
    return FileResponse(value['path'], media_type=mime,
                        filename=value['name'] if download or value['kind'] == 'document' else None,
                        headers={'X-Content-Type-Options': 'nosniff'})


@router.post('/api/material-library/{identity}/project', summary='用素材库视频创建制作项目')
def create_project(identity: str):
    web = studio()
    value = selected(web.RUNTIME_ROOT, identity)
    if value['kind'] != 'video':
        raise HTTPException(415, '请使用视频素材创建制作项目')
    media = probe(value['path'])
    if not media.get('has_video'):
        raise HTTPException(400, '素材不包含有效的视频轨道')
    job_id = uuid.uuid4().hex
    directory = web.RUNTIME_ROOT / 'jobs' / job_id
    directory.mkdir(parents=True)
    source = directory / ('source' + value['path'].suffix)
    shutil.copyfile(value['path'], source)
    metadata = {'job_id': job_id, 'created_at': time.time(), 'video': source.name,
                'filename': value['name'], 'media': media}
    atomic_json(directory / 'job.json', metadata)
    return {'job_id': job_id}


@router.get('/api/material-library/{identity}/playback')
def playable_asset(identity: str):
    value = selected(studio().RUNTIME_ROOT, identity)
    if value['kind'] != 'video':
        raise HTTPException(415, '此素材不是视频')
    preview = studio().RUNTIME_ROOT / 'material-library' / identity / 'preview.webm'
    with LOCK:
        if not preview.is_file():
            try:
                prepare_browser_preview(value['path'], preview)
            except Exception as exc:
                raise HTTPException(502, '视频预览转换失败，请检查 FFmpeg') from exc
    return FileResponse(preview, media_type='video/webm')
