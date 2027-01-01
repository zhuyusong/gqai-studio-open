"""Original-clock effect diagnostics, independent of new speech or new copy.

Render on a neutral canvas so burned-in source titles cannot masquerade as
reconstructed effects. This mode never certifies a full-video reproduction.
"""
from pathlib import Path
import json
import math
import subprocess

from .contracts import atomic_write_json, load_json, sha256, validate_execution_table
from .voice_bundle import _style
from .scheduler import video_clock
from .reproduction import preview_interval, crop_table
from .executor import execute
from .workspace import workspace_root, resolve_in_workspace


def compile_reference(reference: dict, project: dict, asset: dict) -> dict:
    if reference.get('complete') is not True:
        raise ValueError('原样验证需要完整参考分析')
    effects = []
    for event in reference.get('events', []):
        start, end = event.get('start_sec'), event.get('end_sec')
        if (type(start) not in (int, float) or type(end) not in (int, float)
                or not math.isfinite(start) or not math.isfinite(end) or not 0 <= start < end
                or end > project['duration_frames']/project['fps'] + 1/project['fps']):
            raise ValueError('参考事件时间无效')
        bounds = [math.floor(start*project['fps']), min(project['duration_frames'], math.ceil(end*project['fps']))]
        if event.get('rejected_layers'):
            raise ValueError('参考仍有无效图层坐标，不能跳过后验证')
        for layer in event.get('layers', []):
            if layer.get('type') == 'decoration':
                from .decoration_contract import validate_decorations
                decorations = validate_decorations(layer.get('decorations', []))
                if not decorations:
                    raise ValueError('独立装饰为空')
                effects.append({'effect_id':'REFERENCE_DECORATION@1','range':bounds,
                                'params':{'decorations':decorations}})
                continue
            if layer.get('type') != 'text':
                raise ValueError('存在尚未支持的独立图形图层，不能当空文字或静默丢弃')
            text = layer.get('content')
            raw = layer.get('style', {})
            if not isinstance(text, str) or not text.strip():
                raise ValueError('参考文字为空，需要原尺寸单帧复查')
            allowed = {'fill','font_size_norm','stroke','runs','animation','gradient','glow','rotation_deg','skew_deg','decorations'}
            if not isinstance(raw, dict) or set(raw)-allowed:
                raise ValueError('参考包含不支持的样式字段')
            style = _style({'id': 'observed', **raw, 'bbox_norm': layer.get('bbox_norm')}, project['height'])
            runs = style.get('runs') or [{'text': text, 'fill': style['color'],
                'stroke_color': style.get('stroke_color', '#000000'), 'stroke_width_px': style.get('stroke_width_px', 0)}]
            if ''.join(run['text'] for run in runs) != text:
                raise ValueError('混色文字与原文不一致')
            effect = {'effect_id':'REFERENCE_TEXT@1', 'range': bounds, 'params': {
                'text': text, 'runs': runs, 'bbox_norm': style['box'], 'font_size': style['font_size'],
                'animation': style.get('animation','static'), 'duration_ms': style.get('duration_ms',250),
                **{key:style[key] for key in ('gradient','glow','rotation_deg','skew_deg','decorations') if key in style}}}
            previous = next((item for item in reversed(effects) if item['params'] == effect['params']
                            and item['range'][1] == bounds[0]), None)
            if previous:
                previous['range'][1] = bounds[1]
            else:
                effects.append(effect)
    if not effects:
        raise ValueError('没有可验证的参考效果')
    return validate_execution_table({'schema':'gqai-execution-table-1.0','project':project,
        'assets':{'base_video':asset},'effects':effects,'subtitles':[],'audio':{'sfx_events':[]}})


def run(analysis: Path, video: Path, directory: Path, *, source_range=None, target_video=None) -> dict:
    root = workspace_root()
    analysis = resolve_in_workspace(str(analysis), must_exist=True, must_be_file=True)
    video = resolve_in_workspace(str(video), must_exist=True, must_be_file=True)
    target = resolve_in_workspace(str(target_video), must_exist=True, must_be_file=True) if target_video else None
    directory = resolve_in_workspace(str(directory))
    directory.mkdir(parents=True, exist_ok=False)
    report = {'status':'running','mode':'reference_baseline','accepted':False,
              'message':'原时间轴效果验证，不使用新配音，不自动生成全片'}
    report_path = directory/'baseline-report.json'
    atomic_write_json(report_path, report)
    try:
        reference = load_json(analysis)
        if reference.get('source',{}).get('sha256') != sha256(video):
            raise ValueError('参考分析与原视频不匹配')
        project = video_clock(video)
        table = compile_reference(reference, project, {'uri':video.relative_to(root).as_posix(),'sha256':sha256(video)})
        first,last = source_range if source_range is not None else preview_interval(table)
        if not (type(first) is int and type(last) is int and 0 <= first < last <= project['duration_frames']
                and last-first <= project['fps']*5):
            raise ValueError('原样对照区间无效')
        fps = project['fps']
        clip = directory/'reference-5s.mp4'
        canvas = directory/'neutral-base.mp4'
        def ffmpeg(args):
            subprocess.run(['ffmpeg','-v','error','-nostdin','-n',*args],capture_output=True,check=True,
                creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0),timeout=180)
        ffmpeg(['-ss',str(first/fps),'-i',str(video),'-t',str((last-first)/fps),
            '-map','0:v:0','-map','0:a:0?','-r',str(fps),'-c:v','libx264','-pix_fmt','yuv420p','-c:a','aac',str(clip)])
        # Replace pixels, retain original reference audio; do not overlay over burned-in titles.
        if target is None:
            ffmpeg(['-i',str(clip),'-vf','drawbox=x=0:y=0:w=iw:h=ih:color=0x202020:t=fill',
                '-c:v','libx264','-pix_fmt','yuv420p','-c:a','copy',str(canvas)])
        else:
            clock = video_clock(target)
            if clock['duration_frames']/clock['fps'] < last/fps:
                raise ValueError('目标素材不足以覆盖本次试片区间')
            w,h=project['width'],project['height']
            ffmpeg(['-ss',str(first/fps),'-i',str(target),'-t',str((last-first)/fps),
                '-map','0:v:0','-map','0:a:0?','-vf',f'scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2',
                '-r',str(fps),'-c:v','libx264','-pix_fmt','yuv420p','-c:a','aac',str(canvas)])
        cropped = crop_table(table,first,last,canvas,root)
        table_path = directory/'baseline-table.json'
        atomic_write_json(table_path,cropped)
        preview = directory/'effects-5s.mp4'
        execute(table_path,canvas,preview,backend='hyperframes')
        if video_clock(preview)['duration_frames'] != last-first:
            raise ValueError('验证预览帧数不匹配')
        comparison = directory/'comparison.png'
        at = min(1,(last-first-1)/fps)
        ffmpeg(['-ss',str(at),'-i',str(clip),'-ss',str(at),'-i',str(preview),
            '-filter_complex','[0:v][1:v]hstack=inputs=2,scale=720:-2',
            '-frames:v','1',str(comparison)])
        report.update(status='verification_required',preview=str(preview),reference_preview=str(clip),
            comparison=str(comparison),
            source_range=[first,last],fps=fps,reference_sha256=sha256(video),analysis_sha256=sha256(analysis),
            message='原时间轴双片预览已生成，尚未通过视觉验收；灰底仅用于检查重建效果')
        from .color_guard import compare
        color_check = compare(clip,preview,cropped)
        atomic_write_json(directory/'color-check.json',color_check)
        report['color_check'] = {'passed':color_check['passed'],'failed_layer_frames':len(color_check['failures'])}
        if not color_check['passed']:
            report.update(status='verification_failed',message='本地逐帧检查发现红黄颜色缺失，未通过画面验收')
        if target is not None:
            report.update(status='draft_ready',mode='approximate_visual_preview',target_sha256=sha256(target),
                message='近似效果试片已生成，保留现有素材声音；颜色位置差异仅提示，未做配音对齐',
                warnings=['仅使用参考原文与参考时间演示画面，不代表已对齐目标口播。',
                          '图形为现有执行层支持的近似效果，不宣称精准复刻。'])
    except Exception as exc:
        report.update(status='failed',error=str(exc))
    atomic_write_json(report_path,report)
    return report


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument('analysis',type=Path)
    parser.add_argument('video',type=Path)
    parser.add_argument('directory',type=Path)
    parser.add_argument('--source-range',type=int,nargs=2)
    parser.add_argument('--target-video',type=Path)
    args = parser.parse_args()
    result = run(args.analysis,args.video,args.directory,source_range=args.source_range,target_video=args.target_video)
    print(json.dumps(result,ensure_ascii=False))
    raise SystemExit(1 if result['status']=='failed' else 0)
