"""Preview-first execution. An encoder success is never a visual QA pass."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import subprocess
import uuid
from typing import Callable

from .contracts import atomic_write_json, load_json, sha256, validate_execution_table
from .executor import execute
from .scheduler import schedule, video_clock
from .workspace import resolve_in_workspace, workspace_root


CHECKS = ('color', 'position', 'text', 'speech_timing', 'animation')


def preview_interval(table: dict) -> tuple[int, int]:
    """Choose a deterministic effect-rich five-second interval, not a fixed demo."""
    total, fps = table['project']['duration_frames'], table['project']['fps']
    length = min(total, 5 * fps)
    effects = table['effects']
    if not effects:
        raise ValueError('没有可验证的效果，不能把纯粗剪当成复现成功')
    candidates = {max(0, min(effect['range'][0], total - length)) for effect in effects}
    safe_candidates = {start for start in candidates if not any(
        effect['effect_id'] not in ('REFERENCE_TEXT@1', 'REFERENCE_DECORATION@1')
        and effect['range'][0] < start < effect['range'][1]
        for effect in effects)}
    if safe_candidates:
        candidates = safe_candidates
    def score(start: int) -> tuple[int, int]:
        value = 0
        for effect in effects:
            a, b = effect['range']
            overlap = max(0, min(b, start + length) - max(a, start))
            params = effect['params']
            colors = {run['fill'] for run in params.get('runs', [])}
            value += overlap * (1 + len(colors) + int(params.get('animation', 'static') != 'static'))
        return value, -start
    start = max(candidates, key=score)
    return start, start + length


def crop_table(table: dict, first: int, last: int, video: Path, root: Path) -> dict:
    result = deepcopy(table)
    result['project']['duration_frames'] = last - first
    result['assets']['base_video'] = {'uri': video.relative_to(root).as_posix(), 'sha256': sha256(video)}
    effects = []
    for effect in result['effects']:
        start, end = effect['range']
        if start >= last or end <= first:
            continue
        if start < first:
            if effect['effect_id'] not in ('REFERENCE_TEXT@1', 'REFERENCE_DECORATION@1'):
                raise ValueError('预览跨越非参考文字动画起点，当前无法无损裁切')
            effect['params']['elapsed_offset_ms'] = (first - start) * 1000 / result['project']['fps']
        effect['range'] = [max(start, first) - first, min(end, last) - first]
        effects.append(effect)
    result['effects'] = effects
    if result.get('subtitles') or result.get('audio', {}).get('sfx_events'):
        raise ValueError('当前自动复现预览仅接受配音交接包编译结果')
    return validate_execution_table(result)


def validate_qa(qa: object, preview: Path, table_path: Path) -> list[str]:
    """Reject stale, partial, malformed, or self-declared encoder-only reports."""
    if not isinstance(qa, dict):
        return ['校验器没有返回报告']
    failures = []
    if qa.get('preview_sha256') != sha256(preview) or qa.get('table_sha256') != sha256(table_path):
        failures.append('校验报告与本次预览或执行表不匹配')
    if qa.get('reference_compared') is not True:
        failures.append('尚未与参考画面对照')
    checks = qa.get('checks', {})
    for name in CHECKS:
        check = checks.get(name) if isinstance(checks, dict) else None
        if not isinstance(check, dict) or check.get('passed') is not True or not check.get('evidence'):
            failures.append(f'{name} 未通过或缺少检查证据')
    return failures


def reproduce(source: Path, video: Path, output: Path, *,
              verifier: Callable[[dict], dict] | None = None,
              progress: Callable[[dict], None] | None = None,
              backend: str = 'hyperframes') -> dict:
    """Persist an independent preview and refuse full rendering unless QA passes.

    The verifier is an actual comparison service, never a boolean 'approve' flag.
    Without one the preview remains available and status is verification_required.
    """
    root = workspace_root()
    source = resolve_in_workspace(str(source), must_exist=True, must_be_file=True)
    video = resolve_in_workspace(str(video), must_exist=True, must_be_file=True)
    output = resolve_in_workspace(str(output))
    if output.exists():
        raise ValueError('输出已存在，不会覆盖旧文件')
    if load_json(source).get('schema') != 'gqai-reference-voice-bundle-1.0':
        raise ValueError('自动复现需要最终配音交接包，不能使用旧式白字近似调度')
    directory = output.parent / f'{output.stem}-verification-{uuid.uuid4().hex[:12]}'
    directory.mkdir(parents=True, exist_ok=False)
    report_path = directory / 'verification-report.json'
    report = {'schema': 'gqai-reproduction-report-1.0', 'status': 'running',
              'report_path': str(report_path), 'source_sha256': sha256(source),
              'video_sha256': sha256(video), 'full_output': str(output)}
    def update(phase: str, percent: int, message: str) -> None:
        report.update(phase=phase, progress_percent=percent, message=message)
        atomic_write_json(report_path, report)
        if progress:
            progress(dict(report))
    try:
        update('compile', 5, '正在编译最终配音与参考效果')
        compiled = schedule(source, video, output, backend=backend)
        table_path = Path(compiled['execution_table'])
        table = load_json(table_path)
        first, last = preview_interval(table)
        fps = table['project']['fps']
        base = directory / 'preview-base.mp4'
        update('preview_base', 15, '正在生成独立 5 秒基础片')
        subprocess.run(['ffmpeg', '-v', 'error', '-nostdin', '-n', '-i', str(video),
                        '-ss', str(first / fps), '-t', str((last - first) / fps),
                        '-map', '0:v:0', '-map', '0:a:0?', '-c:v', 'libx264',
                        '-pix_fmt', 'yuv420p', '-r', str(fps), '-c:a', 'aac', str(base)],
                       capture_output=True, check=True,
                       creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        if video_clock(base)['duration_frames'] != last - first:
            raise ValueError('独立预览的实际帧数不匹配')
        preview_table = directory / 'preview-table.json'
        atomic_write_json(preview_table, crop_table(table, first, last, base, root))
        preview = directory / 'preview.mp4'
        update('preview_render', 30, '正在渲染效果预览')
        execute(preview_table, base, preview, backend=backend)
        if video_clock(preview)['duration_frames'] != last - first:
            raise ValueError('效果预览的实际帧数不匹配')
        report.update(preview=str(preview), preview_range=[first, last],
                      preview_table=str(preview_table), execution_table=str(table_path),
                      preview_sha256=sha256(preview), preview_table_sha256=sha256(preview_table),
                      execution_table_sha256=sha256(table_path))
        update('verify', 65, '正在检查预览；导出成功不代表效果通过')
        context = {'bundle': str(source), 'reference': load_json(source)['reference'],
                   'preview': str(preview), 'base': str(base), 'table': str(preview_table),
                   'source_range': [first, last], 'fps': fps}
        qa = verifier(context) if verifier else {'checks': {}, 'reference_compared': False}
        atomic_write_json(directory / 'qa.json', qa)
        failures = validate_qa(qa, preview, preview_table)
        if (sha256(preview) != report['preview_sha256']
                or sha256(preview_table) != report['preview_table_sha256']
                or sha256(table_path) != report['execution_table_sha256']):
            failures.append('校验期间预览或执行表已变化')
        if failures:
            report.update(status='verification_required' if verifier is None else 'verification_failed',
                          failures=failures)
            update('verify', 70, '预览已保留，效果校验未通过，未生成全片')
            return report
        if sha256(source) != report['source_sha256'] or sha256(video) != report['video_sha256']:
            raise ValueError('校验期间输入已变化，拒绝使用过期结果')
        if load_json(source).get('review', {}).get('status') == 'partial-not-approved-for-full-render':
            raise ValueError('输入仍是人工局部校正包，不能作为自动全片结果')
        update('full_render', 80, '效果校验通过，正在生成全片')
        report['execution'] = execute(table_path, video, output, backend=backend)
        report['status'] = 'rendered'
        update('complete', 100, '自动效果复现完成')
        return report
    except Exception as exc:
        report.update(status='failed', error=str(exc))
        atomic_write_json(report_path, report)
        raise


def main() -> None:
    import argparse
    import json
    from .scheduler import discover_config
    parser = argparse.ArgumentParser(description='自动预览、效果校验及全片生成')
    parser.add_argument('bundle', type=Path)
    parser.add_argument('video', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--config', type=Path)
    parser.add_argument('--verify-cloud', action='store_true',
                        help='上传参考/预览局部对照拼图进行收费校验，最多 8 次请求')
    args = parser.parse_args()
    verifier = None
    if args.verify_cloud:
        from .visual_qa import verify
        config = args.config or discover_config(args.bundle.resolve())
        if config is None:
            parser.error('缺少本机视觉校验配置')
        print('将上传参考/预览逐帧局部对照拼图，最多 8 次收费请求；未通过不生成全片。', flush=True)
        verifier = lambda context: verify(context, config)
    try:
        report = reproduce(args.bundle, args.video, args.output, verifier=verifier,
            progress=lambda value: print(value['message'], flush=True))
    except Exception as exc:
        parser.exit(2, f'{exc}\n')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report['status'] != 'rendered':
        parser.exit(3)


if __name__ == '__main__':
    main()
