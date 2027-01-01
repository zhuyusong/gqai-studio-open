"""Small Windows desktop shell for testing JSON-to-video execution."""

from __future__ import annotations

import json
import os
from pathlib import Path
import queue
import threading
import traceback
from typing import Any, Callable

from .errors import CoreError
from .contracts import load_json
from .executor import ExecutionService
from .studio_model import (
    DEMO_PRESETS,
    default_vision_models_dir,
    execution_summary,
    fetch_vision_models,
    run_vision_tracking,
    vision_track_options,
    write_demo_table,
    write_face_tracked_table,
)


BG = "#10131a"
PANEL = "#171c25"
PANEL_2 = "#202734"
TEXT = "#f4f7fb"
MUTED = "#9ca8b8"
ACCENT = "#57d6b1"
ACCENT_DARK = "#194b42"
ERROR = "#ff707d"


class StudioApp:
    def __init__(self, root: Any, tk: Any, ttk: Any, filedialog: Any, messagebox: Any) -> None:
        self.root = root
        self.tk = tk
        self.ttk = ttk
        self.filedialog = filedialog
        self.messagebox = messagebox
        self.events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.last_output: Path | None = None
        self.captioned_reference_risk = False
        self.voice_bundle_source: Path | None = None
        self.voice_bundle_table: Path | None = None
        self.qa_config: Path | None = None
        self.qa_enabled = False
        self.busy = False

        self.workspace = tk.StringVar(value=str(Path.cwd()))
        self.table_path = tk.StringVar()
        self.video_path = tk.StringVar()
        self.output_path = tk.StringVar()
        self.backend = tk.StringVar(value="hyperframes")
        self.demo_label = tk.StringVar(value=next(iter(DEMO_PRESETS)))
        self.status = tk.StringVar(value="等待输入")

        root.title("GQAI Core Studio")
        root.geometry("1180x760")
        root.minsize(980, 660)
        root.configure(bg=BG)
        self._configure_styles()
        self._build()
        root.after(120, self._poll_events)

    def _configure_styles(self) -> None:
        style = self.ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except self.tk.TclError:
            pass
        style.configure("Studio.TFrame", background=BG)
        style.configure("Panel.TFrame", background=PANEL)
        style.configure("Panel2.TFrame", background=PANEL_2)
        style.configure("Title.TLabel", background=BG, foreground=TEXT, font=("Microsoft YaHei UI", 22, "bold"))
        style.configure("Subtitle.TLabel", background=BG, foreground=MUTED, font=("Microsoft YaHei UI", 10))
        style.configure("Section.TLabel", background=PANEL, foreground=TEXT, font=("Microsoft YaHei UI", 12, "bold"))
        style.configure("Field.TLabel", background=PANEL, foreground=MUTED, font=("Microsoft YaHei UI", 9))
        style.configure("Status.TLabel", background=BG, foreground=ACCENT, font=("Microsoft YaHei UI", 9, "bold"))
        style.configure("Studio.TEntry", fieldbackground=PANEL_2, foreground=TEXT, insertcolor=TEXT, bordercolor="#313b4c", padding=8)
        style.configure("Studio.TCombobox", fieldbackground=PANEL_2, foreground=TEXT, arrowcolor=TEXT, padding=7)
        style.map("Studio.TCombobox", fieldbackground=[("readonly", PANEL_2)], foreground=[("readonly", TEXT)])
        style.configure("Primary.TButton", background=ACCENT, foreground="#07110e", borderwidth=0, padding=(16, 10), font=("Microsoft YaHei UI", 10, "bold"))
        style.map("Primary.TButton", background=[("active", "#72e6c4"), ("disabled", "#355249")])
        style.configure("Secondary.TButton", background=PANEL_2, foreground=TEXT, borderwidth=0, padding=(12, 9), font=("Microsoft YaHei UI", 9))
        style.map("Secondary.TButton", background=[("active", "#2d3747")])
        style.configure("Studio.Horizontal.TProgressbar", troughcolor=PANEL_2, background=ACCENT, bordercolor=PANEL_2)
        style.configure("Treeview", background=PANEL_2, fieldbackground=PANEL_2, foreground=TEXT, rowheight=28, borderwidth=0)
        style.configure("Treeview.Heading", background="#293243", foreground=TEXT, relief="flat", font=("Microsoft YaHei UI", 9, "bold"))

    def _build(self) -> None:
        shell = self.ttk.Frame(self.root, style="Studio.TFrame", padding=24)
        shell.pack(fill="both", expand=True)
        shell.columnconfigure(1, weight=1)
        shell.rowconfigure(1, weight=1)

        header = self.ttk.Frame(shell, style="Studio.TFrame")
        header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 20))
        header.columnconfigure(0, weight=1)
        self.ttk.Label(header, text="GQAI Core Studio", style="Title.TLabel").grid(row=0, column=0, sticky="w")
        self.ttk.Label(
            header,
            text="执行表 JSON → HyperFrames → MP4｜本地测试控制台",
            style="Subtitle.TLabel",
        ).grid(row=1, column=0, sticky="w", pady=(4, 0))
        self.ttk.Label(header, textvariable=self.status, style="Status.TLabel").grid(row=0, column=1, rowspan=2, sticky="e")

        left = self.ttk.Frame(shell, style="Panel.TFrame", padding=20, width=430)
        left.grid(row=1, column=0, sticky="nsw", padx=(0, 18))
        left.grid_propagate(False)
        left.columnconfigure(0, weight=1)
        self.ttk.Label(left, text="渲染任务", style="Section.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 16))

        row = 1
        row = self._path_field(left, row, "工作区", self.workspace, self._choose_workspace, "选择")
        row = self._path_field(left, row, "执行表 JSON", self.table_path, self._choose_table, "浏览")
        row = self._path_field(left, row, "基础视频", self.video_path, self._choose_video, "浏览")
        row = self._path_field(left, row, "输出视频", self.output_path, self._choose_output, "保存到")

        self.ttk.Label(left, text="执行后端", style="Field.TLabel").grid(row=row, column=0, sticky="w", pady=(10, 5))
        row += 1
        backend = self.ttk.Combobox(
            left,
            textvariable=self.backend,
            values=("hyperframes", "auto", "blender"),
            state="readonly",
            style="Studio.TCombobox",
        )
        backend.grid(row=row, column=0, sticky="ew")
        row += 1

        separator = self.ttk.Separator(left, orient="horizontal")
        separator.grid(row=row, column=0, sticky="ew", pady=18)
        row += 1
        self.ttk.Label(left, text="快速测试", style="Section.TLabel").grid(row=row, column=0, sticky="w")
        row += 1
        self.ttk.Label(left, text="选择视频后可自动生成合法测试 JSON", style="Field.TLabel").grid(row=row, column=0, sticky="w", pady=(4, 8))
        row += 1
        self.ttk.Combobox(
            left,
            textvariable=self.demo_label,
            values=tuple(DEMO_PRESETS),
            state="readonly",
            style="Studio.TCombobox",
        ).grid(row=row, column=0, sticky="ew")
        row += 1
        self.ttk.Button(left, text="生成测试 JSON", command=self._create_demo, style="Secondary.TButton").grid(row=row, column=0, sticky="ew", pady=(8, 18))
        row += 1

        self.ttk.Button(
            left,
            text="Vision 人脸跟踪…",
            command=self._open_vision,
            style="Secondary.TButton",
        ).grid(row=row, column=0, sticky="ew", pady=(0, 18))
        row += 1

        actions = self.ttk.Frame(left, style="Panel.TFrame")
        actions.grid(row=row, column=0, sticky="ew")
        actions.columnconfigure((0, 1), weight=1)
        self.preflight_button = self.ttk.Button(actions, text="先预检", command=self._preflight, style="Secondary.TButton")
        self.preflight_button.grid(row=0, column=0, sticky="ew", padx=(0, 5))
        self.render_button = self.ttk.Button(actions, text="开始生成", command=self._render, style="Primary.TButton")
        self.render_button.grid(row=0, column=1, sticky="ew", padx=(5, 0))
        row += 1
        self.progress = self.ttk.Progressbar(left, mode="indeterminate", style="Studio.Horizontal.TProgressbar")
        self.progress.grid(row=row, column=0, sticky="ew", pady=(14, 0))

        right = self.ttk.Frame(shell, style="Panel.TFrame", padding=20)
        right.grid(row=1, column=1, sticky="nsew")
        right.columnconfigure(0, weight=1)
        right.rowconfigure(2, weight=1)
        toolbar = self.ttk.Frame(right, style="Panel.TFrame")
        toolbar.grid(row=0, column=0, sticky="ew")
        toolbar.columnconfigure(0, weight=1)
        self.ttk.Label(toolbar, text="执行预览", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        self.ttk.Button(toolbar, text="打开成片", command=self._open_output, style="Secondary.TButton").grid(row=0, column=1, padx=(8, 0))
        self.ttk.Button(toolbar, text="打开目录", command=self._open_output_folder, style="Secondary.TButton").grid(row=0, column=2, padx=(8, 0))
        self.schedule_button = self.ttk.Button(
            toolbar, text="调度 / 载入", command=self._schedule_reference,
            style="Secondary.TButton",
        )
        self.schedule_button.grid(row=0, column=3, padx=(8, 0))
        self.ttk.Button(
            toolbar, text="达芬奇调色…", command=self._open_davinci,
            style="Secondary.TButton",
        ).grid(row=1, column=1, columnspan=3, sticky="e", pady=(8, 0))

        self.summary_text = self.tk.StringVar(value="选择执行表后显示项目概况。")
        self.ttk.Label(right, textvariable=self.summary_text, style="Field.TLabel", justify="left").grid(row=1, column=0, sticky="ew", pady=(10, 12))

        pane = self.ttk.Panedwindow(right, orient="vertical")
        pane.grid(row=2, column=0, sticky="nsew")
        tree_frame = self.ttk.Frame(pane, style="Panel2.TFrame", padding=1)
        log_frame = self.ttk.Frame(pane, style="Panel2.TFrame", padding=1)
        pane.add(tree_frame, weight=2)
        pane.add(log_frame, weight=3)

        self.tree = self.ttk.Treeview(tree_frame, columns=("effect", "start", "duration"), show="headings")
        self.tree.heading("effect", text="效果 ID")
        self.tree.heading("start", text="开始")
        self.tree.heading("duration", text="时长")
        self.tree.column("effect", width=330, anchor="w")
        self.tree.column("start", width=90, anchor="center")
        self.tree.column("duration", width=90, anchor="center")
        self.tree.pack(fill="both", expand=True)

        self.log = self.tk.Text(
            log_frame,
            bg="#0c0f15",
            fg="#c9d4e3",
            insertbackground=TEXT,
            relief="flat",
            padx=14,
            pady=12,
            wrap="word",
            font=("Cascadia Mono", 9),
        )
        self.log.pack(fill="both", expand=True)
        self.log.insert("end", "GQAI Core Studio 已启动。\n")
        self.log.configure(state="disabled")

    def _path_field(self, parent: Any, row: int, label: str, variable: Any, command: Callable[[], None], button: str) -> int:
        self.ttk.Label(parent, text=label, style="Field.TLabel").grid(row=row, column=0, sticky="w", pady=(8, 5))
        row += 1
        line = self.ttk.Frame(parent, style="Panel.TFrame")
        line.grid(row=row, column=0, sticky="ew")
        line.columnconfigure(0, weight=1)
        self.ttk.Entry(line, textvariable=variable, style="Studio.TEntry").grid(row=0, column=0, sticky="ew")
        self.ttk.Button(line, text=button, command=command, style="Secondary.TButton").grid(row=0, column=1, padx=(7, 0))
        return row + 1

    def _initial_directory(self) -> str:
        value = Path(self.workspace.get().strip() or Path.cwd())
        return str(value if value.is_dir() else Path.cwd())

    def _choose_workspace(self) -> None:
        value = self.filedialog.askdirectory(initialdir=self._initial_directory())
        if value:
            self.workspace.set(str(Path(value).resolve()))
            self._append_log(f"工作区：{self.workspace.get()}")

    def _choose_table(self) -> None:
        value = self.filedialog.askopenfilename(
            initialdir=self._initial_directory(),
            filetypes=(("JSON 执行表", "*.json"), ("所有文件", "*.*")),
        )
        if not value:
            return
        path = Path(value).resolve()
        self.table_path.set(str(path))
        self.captioned_reference_risk = False
        if not self.workspace.get().strip():
            self.workspace.set(str(path.parent))
        if not self.output_path.get().strip():
            self.output_path.set(str(path.with_name(f"{path.stem}-rendered.mp4")))
        self._refresh_summary()

    def _choose_video(self) -> None:
        value = self.filedialog.askopenfilename(
            initialdir=self._initial_directory(),
            filetypes=(("视频文件", "*.mp4 *.mov *.mkv *.webm"), ("所有文件", "*.*")),
        )
        if not value:
            return
        path = Path(value).resolve()
        self.video_path.set(str(path))
        if not self.table_path.get().strip():
            self.workspace.set(str(path.parent))
        if not self.output_path.get().strip():
            self.output_path.set(str(path.with_name(f"{path.stem}-gqai.mp4")))

    def _choose_output(self) -> None:
        value = self.filedialog.asksaveasfilename(
            initialdir=self._initial_directory(),
            defaultextension=".mp4",
            filetypes=(("MP4 视频", "*.mp4"),),
        )
        if value:
            self.output_path.set(str(Path(value).resolve()))

    def _create_demo(self) -> None:
        video_value = self.video_path.get().strip()
        if not video_value:
            self.messagebox.showwarning("缺少视频", "请先选择一段基础视频。")
            return
        target = self.filedialog.asksaveasfilename(
            initialdir=self._initial_directory(),
            initialfile="gqai-test-execution.json",
            defaultextension=".json",
            filetypes=(("JSON 执行表", "*.json"),),
        )
        if not target:
            return
        try:
            table, info = write_demo_table(
                Path(target),
                Path(video_value),
                Path(self.workspace.get().strip()),
                DEMO_PRESETS[self.demo_label.get()],
            )
        except Exception as exc:
            self._show_error(exc)
            return
        self.table_path.set(str(Path(target).resolve()))
        self.output_path.set(str(Path(target).with_suffix(".mp4").resolve()))
        self._append_log(
            f"已生成测试执行表：{target}\n"
            f"视频：{info.width}×{info.height} / {info.fps}fps / {info.duration_seconds:.2f}s\n"
            f"效果数：{len(table['effects'])}"
        )
        self._refresh_summary()

    def _refresh_summary(self) -> None:
        try:
            value = execution_summary(Path(self.table_path.get().strip()))
        except Exception as exc:
            self.summary_text.set("执行表读取失败。")
            self._show_error(exc)
            return
        self.summary_text.set(
            f"{value['resolution']}  ·  {value['fps']} fps  ·  "
            f"{value['duration_seconds']} 秒  ·  {len(value['effects'])} 个效果  ·  "
            f"{value['subtitles']} 条字幕"
        )
        for item in self.tree.get_children():
            self.tree.delete(item)
        for effect in value["effects"]:
            self.tree.insert(
                "",
                "end",
                values=(
                    effect["effect_id"],
                    f'{effect["start_seconds"]}s',
                    f'{effect["duration_seconds"]}s',
                ),
            )
        self._append_log(f"执行表有效：{self.table_path.get()}")

    def _open_vision(self) -> None:
        VisionDialog(self)

    def _open_davinci(self) -> None:
        from .davinci_studio import DaVinciDialog
        DaVinciDialog(self)

    def _paths(self) -> tuple[Path, Path, Path, Path]:
        values = (
            self.workspace.get().strip(),
            self.table_path.get().strip(),
            self.video_path.get().strip(),
            self.output_path.get().strip(),
        )
        if not all(values):
            raise ValueError("工作区、执行表、基础视频和输出视频都必须填写。")
        return tuple(Path(item).resolve() for item in values)  # type: ignore[return-value]

    def _preflight(self) -> None:
        self._start_operation("preflight")

    def _schedule_reference(self) -> None:
        if self.busy:
            return
        if not self.video_path.get().strip() or not self.output_path.get().strip():
            self.messagebox.showwarning("缺少输入", "请先选择工作区、基础视频及输出路径。")
            return
        source = self.filedialog.askopenfilename(initialdir=self._initial_directory(),
            title="选择参考分析或固定执行表", filetypes=(("JSON", "*.json"),))
        if not source:
            return
        from .scheduler import discover_config, schedule
        source_path = Path(source)
        try:
            source_schema = load_json(source_path).get('schema')
        except Exception as exc:
            self._show_error(exc)
            return
        fixed_table = source_schema == 'gqai-execution-table-1.0'
        voice_bundle = source_schema == 'gqai-reference-voice-bundle-1.0'
        config = discover_config(source_path)
        if not fixed_table and not voice_bundle and not os.environ.get('DEEPSEEK_API_KEY') and config is None:
            config_value = self.filedialog.askopenfilename(initialdir=self._initial_directory(),
                title="选择 DeepSeek 配置", filetypes=(("JSON", "*.json"),))
            config = Path(config_value) if config_value else None
        workspace = self.workspace.get().strip()
        video, output = Path(self.video_path.get()), Path(self.output_path.get())
        self.busy = True
        self.progress.start(12)
        self.preflight_button.configure(state="disabled")
        self.render_button.configure(state="disabled")
        self.schedule_button.configure(state="disabled")
        self.status.set("正在载入配音交接包…" if voice_bundle else
                        "正在载入固定执行表…" if fixed_table else "DeepSeek 正在调度…")
        def worker() -> None:
            try:
                os.environ['GQAI_WORKSPACE_ROOT'] = workspace
                result = schedule(source_path, video, output, config=config,
                                  backend=self.backend.get())
                result['voice_bundle_source'] = str(source_path) if voice_bundle else None
                result['qa_config'] = str(config) if voice_bundle and config else None
                self.events.put(('scheduled', result))
            except Exception as exc:
                self.events.put(('error', exc))
        threading.Thread(target=worker, daemon=True).start()

    def _render(self) -> None:
        self.qa_enabled = False
        if (self.voice_bundle_source is not None
                and Path(self.table_path.get()).resolve() == self.voice_bundle_table):
            self.qa_enabled = self.messagebox.askyesno('自动效果校验会调用收费接口',
                '程序将先生成 5 秒预览，再上传参考/预览逐帧局部对照图到 DeepSeek。\n'
                '每张图 16 组对照，每批最多 10 张，最多 8 次请求，不自动重试。\n'
                '检查颜色、位置、文字、动画及本地音轨时序；全部通过才生成全片。\n\n'
                '选择“否”只生成本地预览，不调用收费校验。是否继续自动校验？')
        if self.captioned_reference_risk and not self.messagebox.askyesno(
            "字幕可能重叠",
            "基础视频与参考分析的源视频一致，画面可能已烧录原字幕。\n\n"
            "继续只适合验证预览，正式成片请换用无字基础视频。仍要生成吗？",
        ):
            return
        self._start_operation("render")

    def _start_operation(self, operation: str) -> None:
        if self.busy:
            return
        try:
            workspace, table, video, output = self._paths()
        except Exception as exc:
            self._show_error(exc)
            return
        if operation == "render" and output.exists():
            self.messagebox.showwarning("输出已存在", "请更换输出文件名，避免覆盖已有视频。")
            return
        self.busy = True
        self.status.set("正在预检…" if operation == "preflight" else "正在渲染…")
        self.progress.start(12)
        self.preflight_button.configure(state="disabled")
        self.render_button.configure(state="disabled")
        self.schedule_button.configure(state="disabled")
        self._append_log(f"\n开始{('预检' if operation == 'preflight' else '渲染')}：{table.name}")
        threading.Thread(
            target=self._worker,
            args=(operation, workspace, table, video, output, self.backend.get()),
            daemon=True,
        ).start()

    def _worker(self, operation: str, workspace: Path, table: Path, video: Path, output: Path, backend: str) -> None:
        try:
            os.environ["GQAI_WORKSPACE_ROOT"] = str(workspace)
            service = ExecutionService()
            if operation == "preflight":
                result = service.preflight(table, video, output, backend=backend)
            else:
                if self.voice_bundle_source is not None and table == self.voice_bundle_table:
                    from .reproduction import reproduce
                    from .visual_qa import verify
                    if self.qa_enabled and self.qa_config is None:
                        raise ValueError('找不到交接包附近的 runtime/config.json，无法读取视觉校验配置')
                    result = reproduce(self.voice_bundle_source, video, output, backend=backend,
                        verifier=(lambda context: verify(context, self.qa_config)) if self.qa_enabled else None,
                        progress=lambda value: self.events.put(('reproduction_progress', value)))
                else:
                    result = service.execute(table, video, output, backend=backend)
            self.events.put(("success", (operation, result, output)))
        except Exception as exc:
            self.events.put(("error", exc))

    def _poll_events(self) -> None:
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == 'reproduction_progress':
                    self.progress.stop()
                    self.progress.configure(mode='determinate', value=payload['progress_percent'])
                    self.status.set(payload['message'])
                    self._append_log(f"{payload['progress_percent']}% {payload['message']}")
                    continue
                self._finish_busy()
                if kind == "scheduled":
                    self.table_path.set(payload['execution_table'])
                    self.voice_bundle_source = (Path(payload['voice_bundle_source'])
                                                if payload.get('voice_bundle_source') else None)
                    self.voice_bundle_table = Path(payload['execution_table']).resolve() if self.voice_bundle_source else None
                    self.qa_config = Path(payload['qa_config']) if payload.get('qa_config') else None
                    self.captioned_reference_risk = bool(payload.get('base_matches_reference'))
                    self._refresh_summary()
                    self._append_log(json.dumps(payload, ensure_ascii=False, indent=2))
                    if payload.get('provider') == 'fixed-table':
                        self.status.set("固定执行表已原样载入，预检通过")
                    else:
                        self.status.set("调度及预检通过，可开始生成")
                    if payload.get('warnings'):
                        self.messagebox.showwarning("调度提示", "\n\n".join(payload['warnings']))
                elif kind == "success":
                    operation, result, output = payload
                    self._append_log(json.dumps(result, ensure_ascii=False, indent=2))
                    if operation == 'render' and result.get('status') in ('verification_required', 'verification_failed'):
                        self.last_output = Path(result['preview'])
                        self.status.set('预览已生成，校验未通过，未生成全片')
                        self.messagebox.showwarning('效果尚未通过',
                            f"预览：{result['preview']}\n报告：{result['report_path']}\n"
                            + '\n'.join(result.get('failures', [])))
                    elif operation == "render":
                        self.last_output = output
                        self.status.set("生成完成")
                        self.messagebox.showinfo("生成完成", f"视频已生成：\n{output}")
                    else:
                        self.status.set("预检通过")
                        self.messagebox.showinfo("预检通过", f"后端：{result.get('backend')}\n可以开始生成视频。")
                else:
                    self.status.set("执行失败")
                    self._show_error(payload)
        except queue.Empty:
            pass
        self.root.after(120, self._poll_events)

    def _finish_busy(self) -> None:
        self.busy = False
        self.progress.stop()
        self.progress.configure(mode='indeterminate', value=0)
        self.preflight_button.configure(state="normal")
        self.render_button.configure(state="normal")
        self.schedule_button.configure(state="normal")

    def _show_error(self, exc: Exception) -> None:
        if isinstance(exc, CoreError):
            detail = exc.to_dict()
        else:
            detail = {"code": exc.__class__.__name__, "message": str(exc)}
        rendered = json.dumps(detail, ensure_ascii=False, indent=2)
        self._append_log(rendered)
        self.messagebox.showerror("操作失败", f"{detail.get('code')}\n{detail.get('message')}")

    def _append_log(self, value: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", value.rstrip() + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _open_output(self) -> None:
        candidate = self.last_output or (Path(self.output_path.get()) if self.output_path.get().strip() else None)
        if not candidate or not candidate.is_file():
            self.messagebox.showwarning("没有成片", "尚未找到可打开的输出视频。")
            return
        os.startfile(candidate)  # type: ignore[attr-defined]

    def _open_output_folder(self) -> None:
        candidate = Path(self.output_path.get()).resolve() if self.output_path.get().strip() else Path(self.workspace.get()).resolve()
        folder = candidate if candidate.is_dir() else candidate.parent
        if folder.is_dir():
            os.startfile(folder)  # type: ignore[attr-defined]


class VisionDialog:
    """Non-modal Vision Runtime control panel owned by the Studio window."""

    def __init__(self, app: StudioApp) -> None:
        self.app = app
        self.tk = app.tk
        self.ttk = app.ttk
        self.window = self.tk.Toplevel(app.root)
        self.window.title("Vision Runtime｜人脸轨迹")
        self.window.geometry("720x650")
        self.window.minsize(640, 580)
        self.window.configure(bg=BG)
        self.events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.busy = False

        workspace = Path(app.workspace.get().strip() or Path.cwd()).resolve()
        video = Path(app.video_path.get().strip()).resolve() if app.video_path.get().strip() else None
        default_tracks = workspace / (f"{video.stem}.tracks.json" if video else "face-tracks.json")
        self.video = self.tk.StringVar(value=str(video) if video else "")
        self.models = self.tk.StringVar(value=str(default_vision_models_dir()))
        self.tracks = self.tk.StringVar(value=str(default_tracks))
        self.track_id = self.tk.StringVar()
        self.anchor = self.tk.StringVar(value="forehead")
        self.color = self.tk.StringVar(value="#ff477e")
        self.size = self.tk.StringVar(value="0.48")
        self.status = self.tk.StringVar(value="先生成或加载人脸轨迹")
        self._build()
        self.window.after(120, self._poll)

    def _build(self) -> None:
        panel = self.ttk.Frame(self.window, style="Panel.TFrame", padding=22)
        panel.pack(fill="both", expand=True, padx=18, pady=18)
        panel.columnconfigure(0, weight=1)
        self.ttk.Label(panel, text="Vision Runtime", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        self.ttk.Label(
            panel,
            text="对最终基础视频逐帧测量；轨迹生成后再选择人物和效果。",
            style="Field.TLabel",
        ).grid(row=1, column=0, sticky="w", pady=(4, 12))

        row = 2
        row = self._field(panel, row, "基础视频", self.video, self._choose_video, "浏览")
        row = self._field(panel, row, "模型目录", self.models, self._choose_models, "选择")
        row = self._field(panel, row, "轨迹 JSON", self.tracks, self._choose_tracks, "浏览")

        buttons = self.ttk.Frame(panel, style="Panel.TFrame")
        buttons.grid(row=row, column=0, sticky="ew", pady=(12, 14))
        buttons.columnconfigure((0, 1, 2), weight=1)
        self.fetch_button = self.ttk.Button(buttons, text="下载/校验模型", command=self._fetch, style="Secondary.TButton")
        self.fetch_button.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.track_button = self.ttk.Button(buttons, text="生成轨迹", command=self._track, style="Primary.TButton")
        self.track_button.grid(row=0, column=1, sticky="ew", padx=4)
        self.load_button = self.ttk.Button(buttons, text="加载轨迹", command=self._load_tracks, style="Secondary.TButton")
        self.load_button.grid(row=0, column=2, sticky="ew", padx=(4, 0))
        row += 1

        self.progress = self.ttk.Progressbar(panel, mode="indeterminate", style="Studio.Horizontal.TProgressbar")
        self.progress.grid(row=row, column=0, sticky="ew", pady=(0, 12))
        row += 1
        self.ttk.Label(panel, textvariable=self.status, style="Field.TLabel").grid(row=row, column=0, sticky="w", pady=(0, 12))
        row += 1

        settings = self.ttk.Frame(panel, style="Panel2.TFrame", padding=14)
        settings.grid(row=row, column=0, sticky="ew")
        settings.columnconfigure((0, 1), weight=1)
        self.ttk.Label(settings, text="追踪人物", style="Field.TLabel").grid(row=0, column=0, sticky="w")
        self.ttk.Label(settings, text="锚点", style="Field.TLabel").grid(row=0, column=1, sticky="w", padx=(10, 0))
        self.track_combo = self.ttk.Combobox(settings, textvariable=self.track_id, values=(), state="readonly", style="Studio.TCombobox")
        self.track_combo.grid(row=1, column=0, sticky="ew", pady=(5, 10))
        self.ttk.Combobox(
            settings,
            textvariable=self.anchor,
            values=("forehead", "nose_tip", "chin", "bbox_center"),
            state="readonly",
            style="Studio.TCombobox",
        ).grid(row=1, column=1, sticky="ew", padx=(10, 0), pady=(5, 10))
        self.ttk.Label(settings, text="颜色", style="Field.TLabel").grid(row=2, column=0, sticky="w")
        self.ttk.Label(settings, text="相对人脸大小", style="Field.TLabel").grid(row=2, column=1, sticky="w", padx=(10, 0))
        self.ttk.Entry(settings, textvariable=self.color, style="Studio.TEntry").grid(row=3, column=0, sticky="ew", pady=(5, 0))
        self.ttk.Entry(settings, textvariable=self.size, style="Studio.TEntry").grid(row=3, column=1, sticky="ew", padx=(10, 0), pady=(5, 0))
        row += 1

        self.add_button = self.ttk.Button(
            panel,
            text="保存带人脸爱心效果的执行表…",
            command=self._save_effect_table,
            style="Primary.TButton",
        )
        self.add_button.grid(row=row, column=0, sticky="ew", pady=(16, 0))

    def _field(self, parent: Any, row: int, label: str, variable: Any, command: Callable[[], None], button: str) -> int:
        self.ttk.Label(parent, text=label, style="Field.TLabel").grid(row=row, column=0, sticky="w", pady=(7, 4))
        row += 1
        line = self.ttk.Frame(parent, style="Panel.TFrame")
        line.grid(row=row, column=0, sticky="ew")
        line.columnconfigure(0, weight=1)
        self.ttk.Entry(line, textvariable=variable, style="Studio.TEntry").grid(row=0, column=0, sticky="ew")
        self.ttk.Button(line, text=button, command=command, style="Secondary.TButton").grid(row=0, column=1, padx=(7, 0))
        return row + 1

    def _choose_video(self) -> None:
        value = self.app.filedialog.askopenfilename(
            initialdir=self.app._initial_directory(),
            filetypes=(("视频文件", "*.mp4 *.mov *.mkv *.webm"), ("所有文件", "*.*")),
        )
        if value:
            path = Path(value).resolve()
            self.video.set(str(path))
            self.app.video_path.set(str(path))
            self.tracks.set(str(Path(self.app.workspace.get()).resolve() / f"{path.stem}.tracks.json"))

    def _choose_models(self) -> None:
        value = self.app.filedialog.askdirectory(initialdir=str(default_vision_models_dir().parent))
        if value:
            self.models.set(str(Path(value).resolve()))

    def _choose_tracks(self) -> None:
        value = self.app.filedialog.askopenfilename(
            initialdir=self.app._initial_directory(),
            filetypes=(("Vision 轨迹", "*.json"),),
        )
        if value:
            self.tracks.set(str(Path(value).resolve()))
            self._load_tracks()

    def _fetch(self) -> None:
        self._start("fetch", lambda: fetch_vision_models(Path(self.models.get().strip())))

    def _track(self) -> None:
        values = (self.video.get().strip(), self.tracks.get().strip(), self.models.get().strip())
        if not all(values):
            self.app.messagebox.showwarning("缺少输入", "基础视频、模型目录和轨迹 JSON 都必须填写。")
            return
        workspace = Path(self.app.workspace.get().strip()).resolve()
        self._start(
            "track",
            lambda: run_vision_tracking(
                Path(values[0]), Path(values[1]), Path(values[2]), workspace,
            ),
        )

    def _start(self, action: str, operation: Callable[[], Any]) -> None:
        if self.busy:
            return
        self.busy = True
        self.status.set("正在下载并校验模型…" if action == "fetch" else "正在逐帧分析人脸…")
        self.progress.start(12)
        for button in (self.fetch_button, self.track_button, self.load_button, self.add_button):
            button.configure(state="disabled")

        def worker() -> None:
            try:
                self.events.put((f"{action}_success", operation()))
            except Exception as exc:
                self.events.put(("error", exc))

        threading.Thread(target=worker, daemon=True).start()

    def _load_tracks(self) -> None:
        try:
            options = vision_track_options(Path(self.tracks.get().strip()))
        except Exception as exc:
            self.app._show_error(exc)
            return
        self._set_tracks(options)

    def _set_tracks(self, options: list[dict[str, Any]]) -> None:
        ids = tuple(item["track_id"] for item in options)
        self.track_combo.configure(values=ids)
        self.track_id.set(ids[0] if ids else "")
        if options:
            details = "；".join(
                f"{item['track_id']} 可见 {item['visible_frames']}/{item['samples']} 帧"
                for item in options
            )
            self.status.set(f"发现 {len(options)} 条人脸轨迹：{details}")
        else:
            self.status.set("没有检测到可用人脸轨迹")

    def _save_effect_table(self) -> None:
        source_value = self.app.table_path.get().strip()
        if not source_value:
            self.app.messagebox.showwarning("缺少执行表", "请先在主窗口选择或生成执行表。")
            return
        if not self.track_id.get():
            self.app.messagebox.showwarning("未选择人物", "请先生成或加载轨迹，然后选择一个 track_id。")
            return
        source = Path(source_value).resolve()
        target = self.app.filedialog.asksaveasfilename(
            initialdir=self.app._initial_directory(),
            initialfile=f"{source.stem}-vision.json",
            defaultextension=".json",
            filetypes=(("JSON 执行表", "*.json"),),
        )
        if not target:
            return
        try:
            table = write_face_tracked_table(
                source,
                Path(target),
                Path(self.tracks.get().strip()),
                Path(self.app.workspace.get().strip()),
                self.track_id.get(),
                anchor_landmark=self.anchor.get(),
                color=self.color.get().strip(),
                size_bbox_ratio=float(self.size.get()),
            )
        except Exception as exc:
            self.app._show_error(exc)
            return
        self.app.table_path.set(str(Path(target).resolve()))
        self.app._append_log(
            f"已生成 Vision 执行表：{target}\n"
            f"人物：{self.track_id.get()}｜效果：FACE_TRACKED_HEART@1｜效果数：{len(table['effects'])}"
        )
        self.app._refresh_summary()
        self.status.set("执行表已生成，可返回主窗口预检")

    def _poll(self) -> None:
        try:
            exists = self.window.winfo_exists()
        except self.tk.TclError:
            return
        if not exists:
            return
        try:
            while True:
                kind, payload = self.events.get_nowait()
                self.busy = False
                self.progress.stop()
                for button in (self.fetch_button, self.track_button, self.load_button, self.add_button):
                    button.configure(state="normal")
                if kind == "fetch_success":
                    self.status.set("模型下载并校验完成")
                    self.app._append_log(payload or "Vision 模型已准备。")
                elif kind == "track_success":
                    options, output_text = payload
                    self._set_tracks(options)
                    self.app._append_log(output_text or f"Vision 轨迹已生成：{self.tracks.get()}")
                else:
                    self.status.set("Vision 操作失败")
                    self.app._show_error(payload)
        except queue.Empty:
            pass
        self.window.after(120, self._poll)


def main() -> None:
    try:
        import tkinter as tk
        from tkinter import filedialog, messagebox, ttk
    except ImportError as exc:
        raise SystemExit("GQAI Core Studio requires Python with tkinter support.") from exc
    root = tk.Tk()
    try:
        root.call("tk", "scaling", 1.15)
    except tk.TclError:
        pass
    StudioApp(root, tk, ttk, filedialog, messagebox)
    root.mainloop()


if __name__ == "__main__":
    main()
