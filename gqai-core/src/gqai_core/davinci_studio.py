"""Studio controls for the native DaVinci Resolve finishing service."""

from __future__ import annotations

import json
from pathlib import Path
import queue
import threading
from typing import Any

from .davinci import DaVinciService
from .studio import BG


class DaVinciDialog:
    def __init__(self, app: Any) -> None:
        self.app = app
        self.tk, self.ttk = app.tk, app.ttk
        self.window = self.tk.Toplevel(app.root)
        self.window.title("达芬奇调色｜DaVinci Resolve")
        self.window.geometry("760x740")
        self.window.minsize(680, 720)
        self.window.configure(bg=BG)
        self.events: queue.Queue[tuple[str, Any]] = queue.Queue()
        self.busy = False
        self.window.protocol("WM_DELETE_WINDOW", self._close)
        video = app.last_output or (Path(app.video_path.get()) if app.video_path.get().strip() else None)
        self.video = self.tk.StringVar(value=str(video) if video else "")
        self.output = self.tk.StringVar(value=str(video.with_name(f"{video.stem}-graded.mp4")) if video else "")
        self.mode = self.tk.StringVar(value="LUT (.cube)")
        self.grade = self.tk.StringVar()
        self.preset = self.tk.StringVar()
        self.timeout = self.tk.StringVar(value="3600")
        self.status = self.tk.StringVar(value="启动 Resolve 并启用 Local 外部脚本后，选择调色文件。")
        self._build()
        self.window.after(120, self._poll)

    def _build(self) -> None:
        panel = self.ttk.Frame(self.window, style="Panel.TFrame", padding=22)
        panel.pack(fill="both", expand=True, padx=18, pady=18)
        panel.columnconfigure(0, weight=1)
        self.ttk.Label(panel, text="DaVinci Resolve 调色", style="Section.TLabel").grid(row=0, column=0, sticky="w")
        self.ttk.Label(panel, text="新建独立调色工程，保留视频尺寸、帧率和音轨，导出 MP4 / MOV。",
                       style="Field.TLabel").grid(row=1, column=0, sticky="w", pady=(6, 10))
        row = self.app._path_field(panel, 2, "输入视频", self.video, self._choose_video, "浏览")
        row = self.app._path_field(panel, row, "输出视频", self.output, self._choose_output, "保存到")
        self.ttk.Label(panel, text="调色来源", style="Field.TLabel").grid(row=row, column=0, sticky="w", pady=(8, 5))
        combo = self.ttk.Combobox(panel, textvariable=self.mode, values=("LUT (.cube)", "Resolve 预设 (.drx)"),
                                  state="readonly", style="Studio.TCombobox")
        combo.grid(row=row + 1, column=0, sticky="ew")
        combo.bind("<<ComboboxSelected>>", lambda event: self.grade.set(""))
        row = self.app._path_field(panel, row + 2, "调色文件（位于工作区内）", self.grade, self._choose_grade, "浏览")
        self.ttk.Label(panel, text="渲染预设（可选；留空使用 H.264）", style="Field.TLabel").grid(row=row, column=0, sticky="w", pady=(8, 5))
        self.preset_combo = self.ttk.Combobox(panel, textvariable=self.preset, style="Studio.TCombobox")
        self.preset_combo.grid(row=row + 1, column=0, sticky="ew")
        row += 2
        self.ttk.Label(panel, text="最长渲染时间（秒）", style="Field.TLabel").grid(row=row, column=0, sticky="w", pady=(8, 5))
        self.ttk.Entry(panel, textvariable=self.timeout, style="Studio.TEntry").grid(row=row + 1, column=0, sticky="ew")
        row += 2
        actions = self.ttk.Frame(panel, style="Panel.TFrame")
        actions.grid(row=row, column=0, sticky="ew", pady=(16, 12))
        actions.columnconfigure((0, 1), weight=1)
        self.check = self.ttk.Button(actions, text="连接并预检", command=lambda: self._start(False), style="Secondary.TButton")
        self.check.grid(row=0, column=0, sticky="ew", padx=(0, 5))
        self.render = self.ttk.Button(actions, text="开始调色并导出", command=lambda: self._start(True), style="Primary.TButton")
        self.render.grid(row=0, column=1, sticky="ew", padx=(5, 0))
        self.progress = self.ttk.Progressbar(panel, mode="indeterminate", style="Studio.Horizontal.TProgressbar")
        self.progress.grid(row=row + 1, column=0, sticky="ew")
        self.ttk.Label(panel, textvariable=self.status, style="Field.TLabel", wraplength=660).grid(row=row + 2, column=0, sticky="ew", pady=(12, 0))

    def _choose_video(self) -> None:
        value = self.app.filedialog.askopenfilename(initialdir=self.app._initial_directory(),
                filetypes=(("视频", "*.mp4 *.mov *.mkv *.webm"), ("所有文件", "*.*")))
        if value:
            path = Path(value).resolve()
            self.video.set(str(path))
            self.output.set(str(path.with_name(f"{path.stem}-graded.mp4")))

    def _choose_output(self) -> None:
        value = self.app.filedialog.asksaveasfilename(initialdir=self.app._initial_directory(),
                initialfile=Path(self.output.get()).name or "graded.mp4", defaultextension=".mp4",
                filetypes=(("MP4", "*.mp4"), ("QuickTime MOV", "*.mov")))
        if value:
            self.output.set(str(Path(value).resolve()))

    def _choose_grade(self) -> None:
        extension = "*.cube" if self.mode.get().startswith("LUT") else "*.drx"
        value = self.app.filedialog.askopenfilename(initialdir=self.app._initial_directory(),
                filetypes=(("调色文件", extension),))
        if value:
            self.grade.set(str(Path(value).resolve()))

    def _start(self, render: bool) -> None:
        if self.busy or self.app.busy:
            self.status.set("请等待当前 Studio 任务完成。")
            return
        try:
            timeout = int(self.timeout.get())
            if not all(v.get().strip() for v in (self.video, self.output, self.grade)):
                raise ValueError("输入视频、输出视频和调色文件都必须填写。")
        except ValueError as exc:
            self.app.messagebox.showwarning("调色输入", str(exc), parent=self.window)
            return
        workspace = Path(self.app.workspace.get().strip()).resolve()
        video, output = self.video.get().strip(), self.output.get().strip()
        options = {"lut" if self.mode.get().startswith("LUT") else "grade": self.grade.get().strip(),
                   "render_preset": self.preset.get().strip(), "timeout_seconds": timeout}
        self.busy = self.app.busy = True
        self.check.configure(state="disabled")
        self.render.configure(state="disabled")
        self.status.set("Resolve 正在调色并导出…" if render else "正在连接 Resolve 并预检…")
        self.progress.start(12)

        def worker() -> None:
            try:
                service = DaVinciService(workspace)
                result = (service.execute if render else service.preflight)(video, output, **options)
                self.events.put(("rendered" if render else "checked", result))
            except Exception as exc:
                self.events.put(("error", exc))

        threading.Thread(target=worker, daemon=True).start()

    def _poll(self) -> None:
        if not self.window.winfo_exists():
            return
        try:
            kind, result = self.events.get_nowait()
        except queue.Empty:
            pass
        else:
            self.busy = self.app.busy = False
            self.progress.stop()
            self.check.configure(state="normal")
            self.render.configure(state="normal")
            if kind == "error":
                self.status.set(str(result))
                self.app._show_error(result)
            else:
                self.app._append_log(json.dumps(result, ensure_ascii=False, indent=2))
                if kind == "checked":
                    self.preset_combo.configure(values=("", *result["diagnostics"]["render_presets"]))
                    self.status.set(f"连接成功：Resolve {result['diagnostics']['version']}，可以开始调色。")
                else:
                    self.app.last_output = Path(result["output"])
                    self.app.output_path.set(result["output"])
                    self.status.set(f"调色完成：{result['output']}")
        self.window.after(120, self._poll)

    def _close(self) -> None:
        if self.busy:
            self.status.set("任务进行中，请等待完成；需要中止时可在 Resolve 取消渲染。")
            return
        self.window.destroy()
