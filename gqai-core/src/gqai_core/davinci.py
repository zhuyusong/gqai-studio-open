"""DaVinci Resolve color finishing, separate from the frame-table renderer."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from fractions import Fraction
import importlib.util
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
from typing import Any
import uuid

from .contracts import atomic_write_json, sha256
from .errors import (AssetMismatchError, CapabilityMissingError, CoreError,
                     OutputExistsError, RenderFailedError, RuntimeUnavailableError,
                     WorkspacePathError)
from .jobs import JobStore
from .workspace import workspace_root


_SESSION_LOCK = threading.Lock()


class ColorRequestError(CoreError, ValueError):
    code = "INVALID_COLOR_REQUEST"


def _support_directory() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("PROGRAMDATA", "C:/ProgramData")) / "Blackmagic Design/DaVinci Resolve/Support"
    if sys.platform == "darwin":
        return Path("/Library/Application Support/Blackmagic Design/DaVinci Resolve")
    return Path("/opt/resolve")


def resolve_paths() -> tuple[Path, Path]:
    support = _support_directory()
    return (Path(os.environ.get("RESOLVE_SCRIPT_API", str(support / "Developer/Scripting"))),
            Path(os.environ.get("GQAI_RESOLVE_LUT_DIR", str(support / "LUT"))))


def davinci_capabilities() -> dict[str, Any]:
    api, lut_dir = resolve_paths()
    return {"backend": "davinci-resolve", "role": "color-finishing",
            "status": "installed" if (api / "Modules/DaVinciResolveScript.py").is_file() else "runtime-unavailable",
            "api_directory": str(api), "lut_directory": str(lut_dir),
            "grade_formats": [".cube", ".drx"], "output_formats": [".mp4", ".mov"],
            "requires": "Running DaVinci Resolve with external scripting enabled (Local).",
            "tools": ["gqai_davinci_preflight", "gqai_davinci_grade"]}


def connect_resolve() -> Any:
    api, _ = resolve_paths()
    module_path = api / "Modules/DaVinciResolveScript.py"
    if not module_path.is_file():
        raise RuntimeUnavailableError(
            "未找到 DaVinci Resolve 脚本接口；请安装 Resolve，或设置 RESOLVE_SCRIPT_API。",
            phase="davinci-connect", details=davinci_capabilities())
    try:
        spec = importlib.util.spec_from_file_location("DaVinciResolveScript", module_path)
        if spec is None or spec.loader is None:
            raise ImportError("cannot load Resolve scripting module")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        resolve = module.scriptapp("Resolve")
    except Exception as exc:
        raise RuntimeUnavailableError(
            "无法加载 Resolve 脚本接口；检查 Python 兼容性及 RESOLVE_SCRIPT_LIB。",
            phase="davinci-connect", details={"reason": str(exc)}) from exc
    if resolve is None:
        raise RuntimeUnavailableError(
            "无法连接 DaVinci Resolve；请启动软件，并将 External scripting using 设为 Local。外部脚本通常需要 Studio 版。",
            phase="davinci-connect")
    return resolve


def _inside(value: str | Path, root: Path, *, required: bool = False) -> Path:
    path = Path(value)
    path = (path if path.is_absolute() else root / path).resolve()
    if not path.is_relative_to(root):
        raise WorkspacePathError("调色文件必须位于工作区内。", phase="davinci-preflight",
                                 details={"path": str(path), "workspace": str(root)})
    if required and not path.is_file():
        raise WorkspacePathError("调色输入文件不存在。", phase="davinci-preflight", details={"path": str(path)})
    return path


def probe_media(path: Path) -> dict[str, Any]:
    ffprobe = os.environ.get("GQAI_FFPROBE") or shutil.which("ffprobe")
    if not ffprobe:
        raise RuntimeUnavailableError("达芬奇调色需要 ffprobe 验证媒体。", phase="davinci-preflight")
    try:
        result = subprocess.run([ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)],
                                capture_output=True, text=True, encoding="utf-8", timeout=60, check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        import json
        data = json.loads(result.stdout)
        video = next(s for s in data["streams"] if s["codec_type"] == "video")
        fps = float(Fraction(video["avg_frame_rate"]))
        duration = float(video.get("duration") or data["format"]["duration"])
        width, height = int(video["width"]), int(video["height"])
        if result.returncode or not math.isfinite(fps) or not 0 < fps <= 240 or not math.isfinite(duration) or duration <= 0 or min(width, height) <= 0:
            raise ValueError("invalid video metadata")
        return {"width": width, "height": height, "fps": fps, "duration_seconds": duration,
                "has_audio": any(s["codec_type"] == "audio" for s in data["streams"])}
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, StopIteration, TypeError) as exc:
        raise ColorRequestError("无法探测调色视频。", phase="davinci-preflight", details={"path": str(path)}) from exc


@dataclass(frozen=True)
class ColorRequest:
    video: Path
    output: Path
    lut: Path | None
    grade: Path | None
    render_preset: str
    timeout_seconds: int
    media: dict[str, Any]
    hashes: dict[str, str]

    def verify_hashes(self) -> None:
        for name in self.hashes:
            path = getattr(self, name)
            if not path.is_file() or sha256(path) != self.hashes[name]:
                raise AssetMismatchError("调色输入在预检后发生变化。", phase="davinci-grade", details={"asset": name})


def _require(value: Any, message: str) -> Any:
    if not value:
        raise RenderFailedError(message, phase="davinci-grade")
    return value


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class DaVinciService:
    def __init__(self, workspace: Path | None = None) -> None:
        self.workspace = (workspace or workspace_root()).resolve()

    def _request(self, video: str | Path, output: str | Path, *, lut: str = "", grade: str = "",
                 render_preset: str = "", timeout_seconds: int = 3600) -> ColorRequest:
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, int) or not 1 <= timeout_seconds <= 86400:
            raise ColorRequestError("timeout_seconds 必须是 1 至 86400 的整数。", phase="davinci-preflight")
        if not all(isinstance(v, str) for v in (lut, grade, render_preset)):
            raise ColorRequestError("调色预设路径和名称必须是字符串。", phase="davinci-preflight")
        if not str(video).strip() or not str(output).strip():
            raise ColorRequestError("请选择输入视频及输出路径。", phase="davinci-preflight")
        source = _inside(video, self.workspace, required=True)
        target = _inside(output, self.workspace)
        if target.suffix.lower() not in {".mp4", ".mov"}:
            raise ColorRequestError("达芬奇输出仅支持 MP4 或 MOV。", phase="davinci-preflight")
        if target.exists() or target.with_suffix(".color-report.json").exists():
            raise OutputExistsError("调色输出或报告已经存在，请更换文件名。", phase="davinci-preflight")
        lut_path = _inside(lut, self.workspace, required=True) if lut.strip() else None
        grade_path = _inside(grade, self.workspace, required=True) if grade.strip() else None
        if lut_path is None and grade_path is None:
            raise ColorRequestError("请至少选择一个 .cube LUT 或 .drx 调色预设。", phase="davinci-preflight")
        if lut_path is not None and grade_path is not None:
            raise ColorRequestError("LUT 与 DRX 请二选一；组合调色请先在 Resolve 中保存为 DRX。", phase="davinci-preflight")
        for path, extension in ((lut_path, ".cube"), (grade_path, ".drx")):
            if path and (path.suffix.lower() != extension or path.stat().st_size == 0):
                raise ColorRequestError(f"调色文件必须是非空的 {extension} 文件。", phase="davinci-preflight")
        if target in {source, lut_path, grade_path}:
            raise ColorRequestError("输出路径不能与输入相同。", phase="davinci-preflight")
        hashes = {name: sha256(path) for name, path in (("video", source), ("lut", lut_path), ("grade", grade_path)) if path}
        return ColorRequest(source, target, lut_path, grade_path, render_preset.strip(), timeout_seconds,
                            probe_media(source), hashes)

    def _inspect(self, request: ColorRequest) -> tuple[Any, Any, dict[str, Any]]:
        resolve = connect_resolve()
        manager = _require(resolve.GetProjectManager(), "无法读取 Resolve 工程管理器。")
        current = manager.GetCurrentProject()
        if current and current.IsRenderingInProgress():
            raise CapabilityMissingError("Resolve 正在渲染，请等待当前任务完成。", phase="davinci-preflight")
        presets = (current.GetRenderPresetList() or []) if current else []
        preset_names = [item if isinstance(item, str) else item.get("Name", item.get("PresetName", ""))
                        for item in presets if isinstance(item, (str, dict))]
        if request.render_preset:
            if current is None:
                raise CapabilityMissingError("请先在 Resolve 打开一个工程，以便预检渲染预设。", phase="davinci-preflight")
            if request.render_preset not in preset_names:
                raise CapabilityMissingError("Resolve 渲染预设不存在。", phase="davinci-preflight", details={"presets": presets})
        return resolve, manager, {"version": resolve.GetVersionString(), "media": request.media,
                                  "render_presets": preset_names,
                                  "current_project": current.GetName() if current else None}

    def preflight(self, video: str | Path, output: str | Path, **options: Any) -> dict[str, Any]:
        request = self._request(video, output, **options)
        if not _SESSION_LOCK.acquire(blocking=False):
            raise CapabilityMissingError("另一个达芬奇任务正在执行。", phase="davinci-preflight")
        try:
            _, _, diagnostics = self._inspect(request)
            return {"schema": "gqai-color-preflight-1.0", "status": "ready", "backend": "davinci-resolve",
                    "video": str(request.video), "output": str(request.output), "input_sha256": request.hashes,
                    "grade_mode": "drx" if request.grade else "lut", "diagnostics": diagnostics}
        finally:
            _SESSION_LOCK.release()

    def _install_lut(self, request: ColorRequest, project: Any) -> Path:
        _, directory = resolve_paths()
        # Resolve only accepts LUTs discovered in its LUT directory. Use the full
        # content hash so different user LUTs never overwrite one another.
        directory = directory / "GQAI"
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / f"{request.hashes['lut']}.cube"
        try:
            with target.open("xb") as stream:
                stream.write(request.lut.read_bytes())
        except FileExistsError:
            pass
        if sha256(target) != request.hashes["lut"]:
            raise AssetMismatchError("Resolve LUT 缓存与输入不一致。", phase="davinci-grade")
        _require(project.RefreshLUTList(), "Resolve 无法刷新 LUT 列表。")
        return target

    def _configure_render(self, project: Any, request: ColorRequest, stage: Path) -> None:
        fmt = "mp4" if request.output.suffix.lower() == ".mp4" else "mov"
        if request.render_preset:
            _require(project.LoadRenderPreset(request.render_preset), "无法载入 Resolve 渲染预设。")
            selected = project.GetCurrentRenderFormatAndCodec() or {}
            if selected.get("format") != fmt:
                raise CapabilityMissingError("渲染预设的容器与输出扩展名不一致。", phase="davinci-grade",
                                             details={"requested_format": fmt, "preset": selected})
        else:
            codecs = project.GetRenderCodecs(fmt) or {}
            codec = next((name for description, name in codecs.items()
                          if "h264" in f"{description} {name}".lower().replace(".", "").replace(" ", "")), None)
            if codec is None:
                raise CapabilityMissingError("此 Resolve 版本没有可用的 H.264 编码器，请指定渲染预设。", phase="davinci-grade", details={"codecs": codecs})
            _require(project.SetCurrentRenderFormatAndCodec(fmt, codec), "无法设置 Resolve 输出编码器。")
        _require(project.SetCurrentRenderMode(1), "无法设置单片输出模式。")
        _require(project.SetRenderSettings({"SelectAllFrames": True, "TargetDir": str(stage),
                 "CustomName": "graded", "ExportVideo": True, "ExportAudio": request.media["has_audio"],
                 "FormatWidth": request.media["width"], "FormatHeight": request.media["height"],
                 "FrameRate": request.media["fps"]}), "无法设置 Resolve 渲染参数。")

    def execute(self, video: str | Path, output: str | Path, **options: Any) -> dict[str, Any]:
        request = self._request(video, output, **options)
        if not _SESSION_LOCK.acquire(blocking=False):
            raise CapabilityMissingError("另一个达芬奇任务正在执行。", phase="davinci-grade")
        project = manager = resolve = None
        previous_name = None
        previous_page = None
        report = None
        render_started = False
        try:
            resolve, manager, diagnostics = self._inspect(request)
            request.verify_hashes()
            current = manager.GetCurrentProject()
            previous_name = current.GetName() if current else None
            previous_page = resolve.GetCurrentPage()
            if current:
                _require(manager.SaveProject(), "请先保存当前 Resolve 工程，再开始调色。")
            job_id = uuid.uuid4().hex
            job_dir = JobStore(self.workspace).create(job_id)
            # Stage on the output filesystem; exclusive hard-link publication
            # cannot replace an output created by another process mid-render.
            request.output.parent.mkdir(parents=True, exist_ok=True)
            stage = _inside(request.output.parent / f".gqai-color-{job_id}", self.workspace)
            stage.mkdir(exist_ok=False)
            report = {"schema": "gqai-color-report-1.0", "job_id": job_id, "status": "rendering",
                      "backend": "davinci-resolve", "created_at": _now(), "video": str(request.video),
                      "output": str(request.output), "input_sha256": request.hashes, "media": request.media,
                      "lut": str(request.lut) if request.lut else None,
                      "grade": str(request.grade) if request.grade else None,
                      "render_preset": request.render_preset, "diagnostics": diagnostics,
                      "artifacts_directory": str(job_dir), "staging_directory": str(stage),
                      "resolve_project": f"GQAI-Color-{job_id}"}
            atomic_write_json(job_dir / "execution-report.json", report)
            project = _require(manager.CreateProject(report["resolve_project"]), "无法创建独立 Resolve 调色工程。")
            for key, value in {"timelineFrameRate": f"{request.media['fps']:.6g}",
                               "timelineResolutionWidth": str(request.media["width"]),
                               "timelineResolutionHeight": str(request.media["height"])}.items():
                _require(project.SetSetting(key, value), f"Resolve 无法设置 {key}。")
            pool = _require(project.GetMediaPool(), "无法读取 Resolve 媒体池。")
            clips = _require(pool.ImportMedia([str(request.video)]), "Resolve 无法导入视频。")
            timeline = _require(pool.CreateTimelineFromClips("GQAI Color", clips), "Resolve 无法创建时间线。")
            _require(project.SetCurrentTimeline(timeline), "无法选中调色时间线。")
            items = _require(timeline.GetItemListInTrack("video", 1), "调色时间线缺少视频片段。")
            if len(items) != 1:
                raise RenderFailedError("导入视频必须生成一个完整片段。", phase="davinci-grade")
            if request.grade:
                drx = job_dir / "grade.drx"
                shutil.copyfile(request.grade, drx)
                _require(timeline.ApplyGradeFromDRX(str(drx), 0, items), "Resolve 无法应用 DRX 调色预设。")
            if request.lut:
                installed = self._install_lut(request, project)
                _require(items[0].SetLUT(1, str(installed)), "Resolve 无法应用 LUT；请检查 LUT 格式和节点 1。")
                report["installed_lut"] = str(installed)
            request.verify_hashes()
            self._configure_render(project, request, stage)
            _require(manager.SaveProject(), "Resolve 调色工程保存失败。")
            render_job = _require(project.AddRenderJob(), "Resolve 无法创建渲染任务。")
            report["resolve_render_job"] = render_job
            atomic_write_json(job_dir / "execution-report.json", report)
            _require(project.StartRendering([render_job]), "Resolve 无法启动渲染。")
            render_started = True
            deadline = time.monotonic() + request.timeout_seconds
            while True:
                state = project.GetRenderJobStatus(render_job) or {}
                status = str(state.get("JobStatus", "")).lower()
                if status == "complete":
                    break
                if status in {"failed", "cancelled", "canceled"}:
                    raise RenderFailedError("Resolve 调色渲染失败或被取消。", phase="davinci-render", details=state)
                if time.monotonic() >= deadline:
                    raise RenderFailedError("Resolve 调色渲染超时。", phase="davinci-render", details={"timeout_seconds": request.timeout_seconds})
                if not project.IsRenderingInProgress():
                    raise RenderFailedError("Resolve 渲染已停止且没有完成状态。", phase="davinci-render", details=state)
                time.sleep(0.25)
            render_started = False
            staged = stage / f"graded{request.output.suffix.lower()}"
            if not staged.is_file() or staged.stat().st_size == 0:
                raise RenderFailedError("Resolve 未生成预期的输出视频。", phase="davinci-verify")
            actual = probe_media(staged)
            if (any(actual[key] != request.media[key] for key in ("width", "height", "has_audio"))
                    or abs(actual["fps"] - request.media["fps"]) > 0.01
                    or abs(actual["duration_seconds"] - request.media["duration_seconds"]) > 2 / request.media["fps"]):
                raise RenderFailedError("调色输出的尺寸、帧率、时长或音轨不匹配。", phase="davinci-verify", details={"actual": actual, "expected": request.media})
            request.verify_hashes()
            if request.output.with_suffix(".color-report.json").exists():
                raise OutputExistsError("调色报告已被其他任务创建。", phase="davinci-publish")
            try:
                os.link(staged, request.output)
            except FileExistsError as exc:
                raise OutputExistsError("调色输出已被其他任务创建。", phase="davinci-publish") from exc
            staged.unlink()
            report.update(status="completed", finished_at=_now(), output_sha256=sha256(request.output), output_media=actual)
            atomic_write_json(job_dir / "execution-report.json", report)
            atomic_write_json(request.output.with_suffix(".color-report.json"), report)
            # Keep diagnostic staging files on failures, remove only an empty
            # successful directory owned by this run.
            if not any(stage.iterdir()):
                stage.rmdir()
            return report
        except Exception as exc:
            if render_started and project:
                try:
                    project.StopRendering()
                except Exception:
                    pass
            error = exc if isinstance(exc, CoreError) else RenderFailedError(str(exc), phase="davinci-grade")
            if report is not None:
                report.update(status="failed", finished_at=_now(), error=error.to_dict())
                atomic_write_json(Path(report["artifacts_directory"]) / "execution-report.json", report)
            raise error from exc if error is not exc else None
        finally:
            if manager and project:
                try:
                    _require(manager.CloseProject(project), "无法关闭调色工程。")
                    if previous_name:
                        _require(manager.LoadProject(previous_name), "无法恢复此前 Resolve 工程。")
                    if previous_page:
                        _require(resolve.OpenPage(previous_page), "无法恢复此前 Resolve 页面。")
                except Exception as exc:
                    if report is not None:
                        report.setdefault("warnings", []).append(str(exc))
                        try:
                            atomic_write_json(Path(report["artifacts_directory"]) / "execution-report.json", report)
                            if report["status"] == "completed":
                                atomic_write_json(request.output.with_suffix(".color-report.json"), report)
                        except OSError:
                            pass
            _SESSION_LOCK.release()


def main() -> None:
    import argparse
    import json
    parser = argparse.ArgumentParser(prog="gqai-color", description="通过 DaVinci Resolve 应用 LUT/DRX 并导出视频。")
    parser.add_argument("video")
    parser.add_argument("output")
    parser.add_argument("--lut", default="")
    parser.add_argument("--grade", default="", help="Resolve Gallery 导出的 .drx 文件")
    parser.add_argument("--render-preset", default="")
    parser.add_argument("--timeout-seconds", type=int, default=3600)
    parser.add_argument("--preflight", action="store_true")
    args = parser.parse_args()
    try:
        service = DaVinciService()
        operation = service.preflight if args.preflight else service.execute
        result = operation(args.video, args.output, lut=args.lut, grade=args.grade,
                           render_preset=args.render_preset, timeout_seconds=args.timeout_seconds)
    except CoreError as exc:
        print(json.dumps({"status": "failed", "error": exc.to_dict()}, ensure_ascii=False, indent=2), file=sys.stderr)
        raise SystemExit(2) from exc
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
