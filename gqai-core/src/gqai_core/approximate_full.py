"""Explicit full-length approximate rendering, with no speech or cloud calls."""
from pathlib import Path
import json
from .contracts import load_json, atomic_write_json, sha256
from .reference_baseline import compile_reference
from .scheduler import video_clock
from .workspace import workspace_root, resolve_in_workspace
from .executor import execute


def run(analysis, reference_video, target_video, directory):
    root = workspace_root()
    analysis = resolve_in_workspace(str(analysis),must_exist=True,must_be_file=True)
    reference_video = resolve_in_workspace(str(reference_video),must_exist=True,must_be_file=True)
    target_video = resolve_in_workspace(str(target_video),must_exist=True,must_be_file=True)
    directory = resolve_in_workspace(str(directory))
    directory.mkdir(parents=True,exist_ok=False)
    report_path = directory/'baseline-report.json'
    report = {'status':'running','mode':'approximate_full','accepted':False,
              'message':'执行层正在按最终配音时间轴渲染完整片'}
    atomic_write_json(report_path,report)
    try:
        reference = load_json(analysis)
        if reference.get('scope') == 'preview-only' or reference.get('complete') is not True:
            raise ValueError('全片必须使用完整参考分析，不能把5秒局部结果当作全片')
        if reference.get('source',{}).get('sha256') != sha256(reference_video):
            raise ValueError('参考分析与原视频不匹配')
        project = video_clock(target_video)
        original_hash = sha256(target_video)
        if reference.get('timing_origin') != 'final_asr' or reference.get('target_video_sha256') != original_hash:
            raise ValueError('全片缺少与当前目标视频绑定的最终配音时间轴')
        report.update(timing_origin='final_asr',alignment_report=reference.get('alignment_report',{}))
        table = compile_reference(reference,project,{'uri':target_video.relative_to(root).as_posix(),'sha256':original_hash})
        table_path = directory/'execution.json'
        atomic_write_json(table_path,table)
        output = directory/'approximate-full.mp4'
        report.update(execution_table=str(table_path),effect_count=len(table['effects']),
                      duration_frames=project['duration_frames'],fps=project['fps'])
        atomic_write_json(report_path,report)
        execute(table_path,target_video,output,backend='hyperframes')
        actual = video_clock(output)
        if actual['fps'] != project['fps'] or actual['duration_frames'] != project['duration_frames']:
            raise ValueError('输出帧率或全片帧数与目标素材不一致')
        if sha256(target_video) != original_hash:
            raise ValueError('渲染期间目标素材变化')
        report.update(status='draft_ready',preview=str(output),output=str(output),
            message='近似完整片已生成，字幕和匹配效果使用最终配音时间轴',
            target_sha256=original_hash,output_sha256=sha256(output),
            warnings=['文字采用已保存的最终配音识别结果；无法可靠匹配的参考效果已跳过并记录。',
                      '保留现有目标音轨，不调用配音接口。',
                      '近似渲染不代表精准复刻；效果以本次自动生成的成片为准。'])
    except Exception as exc:
        report.update(status='failed',error=str(exc))
    atomic_write_json(report_path,report)
    return report


if __name__ == '__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('analysis',type=Path)
    parser.add_argument('reference',type=Path)
    parser.add_argument('directory',type=Path)
    parser.add_argument('--target-video',type=Path,required=True)
    args=parser.parse_args()
    result=run(args.analysis,args.reference,args.target_video,args.directory)
    print(json.dumps(result,ensure_ascii=False))
    raise SystemExit(0 if result['status']=='draft_ready' else 1)
