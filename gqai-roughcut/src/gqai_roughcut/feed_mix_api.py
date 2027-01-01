"""HTTP and background-task boundary for the local feed mixer."""
from pathlib import Path
import threading
from typing import Literal
import zipfile

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from . import feed_mix as mix
from .media import atomic_json, prepare_browser_preview


def studio():
    from . import webapp
    return webapp


router = APIRouter()

class PlanInput(BaseModel):
    model_config = ConfigDict(extra='forbid', allow_inf_nan=False)
    material_ids: list[str] = Field(min_length=1, max_length=200)
    duration: float = Field(default=20, ge=3, le=180)
    count: int = Field(default=3, ge=1, le=30)
    clip_duration: float = Field(default=3, ge=.5, le=10)
    max_source_ratio: float = Field(default=.6, ge=.1, le=1)
    similarity_limit: float = Field(default=.85, ge=.5, le=.95)
    orientation: Literal['portrait', 'landscape'] = 'portrait'
    fit: Literal['contain', 'cover'] = 'contain'
    keep_audio: bool = False
    bgm_id: str | None = None
    bgm_volume: float = Field(default=.18, ge=0, le=1)
    titles: list[str] = Field(default_factory=list, max_length=30)
    captions: list[str] = Field(default_factory=list, max_length=100)
    seed: int | None = Field(default=None, ge=0, le=2**31 - 1)


class GroupInput(BaseModel):
    group: Literal['hook', 'selling', 'proof', 'cta', 'general']


@router.get('/feed-mix', include_in_schema=False)
def page():
    return FileResponse(studio().WEB_ROOT / 'feed-mix.html', headers={'Cache-Control': 'no-store'})


@router.get('/api/feed-mix', summary='查询混剪素材分组和历史批次')
def overview():
    with mix.LOCK:
        root = studio().RUNTIME_ROOT
        return {'materials': mix.library(root), 'groups': mix.GROUPS,
                'batches': [mix.public_batch(b) for b in mix.batches(root)]}


@router.put('/api/feed-mix/materials/{identity}', summary='设置视频素材的混剪分组')
def group(identity: str, body: GroupInput):
    try:
        mix.set_group(studio().RUNTIME_ROOT, identity, body.group)
        return {'ok': True}
    except mix.MixError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.post('/api/feed-mix/plans', summary='按用户设置生成批量混剪方案')
async def plan(body: PlanInput):
    if any(not line.strip() or len(line) > 160 for line in body.titles + body.captions):
        raise HTTPException(400, '标题和字幕每行需为 1～160 字')
    try:
        value = await run_in_threadpool(mix.create_plan, studio().RUNTIME_ROOT, body.model_dump())
        return mix.public_batch(value)
    except mix.MixError as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get('/api/feed-mix/batches/{identity}', summary='查询混剪方案、进度和成片')
def batch(identity: str):
    root = studio().RUNTIME_ROOT
    try:
        with mix.LOCK:
            mix.batch_path(root, identity)
            value = next(b for b in mix.batches(root) if b['id'] == identity)
            return mix.public_batch(value)
    except (mix.MixError, StopIteration) as exc:
        raise HTTPException(404, '混剪批次不存在') from exc


@router.post('/api/feed-mix/batches/{identity}/render', summary='导出混剪方案或重试未完成条目')
def render(identity: str):
    root = studio().RUNTIME_ROOT
    try:
        path = mix.batch_path(root, identity)
    except mix.MixError as exc:
        raise HTTPException(404, str(exc)) from exc
    with mix.LOCK:
        key = str(root.resolve())
        if key in mix.ACTIVE:
            raise HTTPException(409, '已有混剪任务正在导出，请等待完成或取消')
        value = mix.load(path)
        if all(item['status'] == 'ready' for item in value['items']):
            return mix.public_batch(value)
        cancel = threading.Event()
        value.update(status='queued', message='等待本机导出')
        atomic_json(path, value)
        mix.ACTIVE[key] = (identity, cancel)

        def worker():
            try:
                mix.render_batch(root, identity, cancel)
            finally:
                with mix.LOCK:
                    mix.ACTIVE.pop(key, None)
        try:
            threading.Thread(target=worker, name='feed-mix-render', daemon=True).start()
        except Exception:
            mix.ACTIVE.pop(key, None)
            raise
    return mix.public_batch(value)


@router.post('/api/feed-mix/batches/{identity}/cancel', summary='取消正在导出的混剪批次')
def cancel(identity: str):
    root = studio().RUNTIME_ROOT
    try:
        with mix.LOCK:
            value = mix.load(mix.batch_path(root, identity))
            if value['status'] in {'queued', 'rendering'}:
                active = mix.ACTIVE.get(str(root.resolve()))
                if active and active[0] == identity:
                    active[1].set()
            return {'ok': True}
    except mix.MixError as exc:
        raise HTTPException(404, str(exc)) from exc


def ready_video(root: Path, identity: str, video_id: str):
    try:
        path = mix.batch_path(root, identity)
        value = mix.load(path)
        item = next((i for i in value['items'] if i['id'] == video_id and i['status'] == 'ready'), None)
        if item is None or item.get('file') != video_id + '.mp4':
            raise mix.MixError('成片尚未完成或不存在')
        target = path.parent / item['file']
        if not target.is_file():
            raise mix.MixError('成片文件不存在')
        return target, item
    except mix.MixError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get('/api/feed-mix/batches/{identity}/videos/{video_id}')
def video(identity: str, video_id: str, download: bool = False):
    path, item = ready_video(studio().RUNTIME_ROOT, identity, video_id)
    return FileResponse(path, media_type='video/mp4',
                        filename=f"信息流混剪-{item['index']:02d}.mp4" if download else None)


@router.get('/api/feed-mix/batches/{identity}/videos/{video_id}/playback')
def playback(identity: str, video_id: str):
    path, _ = ready_video(studio().RUNTIME_ROOT, identity, video_id)
    preview = path.with_suffix('.webm')
    with mix.LOCK:
        if not preview.is_file():
            prepare_browser_preview(path, preview)
    return FileResponse(preview, media_type='video/webm')


@router.get('/api/feed-mix/batches/{identity}/archive')
def archive(identity: str):
    root = studio().RUNTIME_ROOT
    with mix.LOCK:
        value = batch(identity)
        if value['status'] in {'queued', 'rendering'}:
            raise HTTPException(409, '请等待导出完成后下载合集')
        ready = [i for i in value['items'] if i['status'] == 'ready']
        if not ready:
            raise HTTPException(404, '暂无已完成视频')
        output = mix.batch_path(root, identity).parent / 'videos.zip'
        with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_STORED) as bundle:
            for item in ready:
                target, _ = ready_video(root, identity, item['id'])
                bundle.write(target, f"信息流混剪-{item['index']:02d}.mp4")
    return FileResponse(output, filename='信息流混剪合集.zip', media_type='application/zip')
