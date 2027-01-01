# 达芬奇调色

Core 可以通过本机 DaVinci Resolve，把粗剪视频或视觉成片导入独立调色工程，应用
`.cube` LUT 或 Resolve Gallery 导出的 `.drx` 调色预设，然后导出 MP4 / MOV。
Studio、CLI 和 MCP 使用同一条处理链。

## 准备

1. 安装并启动 DaVinci Resolve。外部脚本通常需要 Studio 版；以本机版本的脚本接口为准。
2. 在 Resolve 的 Preferences → System → General 中，将
   `External scripting using` 设置为 `Local`。
3. 输入视频、LUT / DRX 和输出路径都必须位于 `GQAI_WORKSPACE_ROOT` 内。
4. 本机须有 FFprobe，Core 使用它校验输入和导出媒体。

脚本接口默认查找 Windows 的
`C:\ProgramData\Blackmagic Design\DaVinci Resolve\Support\Developer\Scripting`。
非标准安装可以设置 `RESOLVE_SCRIPT_API`；原生脚本库位置可通过
`RESOLVE_SCRIPT_LIB` 指定。需要不同 Python 版本时，可以在兼容环境安装 Core 并调用同一命令。
本机安装自带的 `Developer/Scripting/README.txt` 是对应版本的 API 依据；
软件与官方手册入口见 [Blackmagic Design 支持](https://www.blackmagicdesign.com/support/family/davinci-resolve-and-fusion)。

LUT 会按完整内容 SHA-256 保存到 Resolve LUT 目录的 `GQAI/` 下，再刷新 Resolve
的 LUT 列表并应用到节点 1。已有同名内容不重复写入。若默认 LUT 目录不可写，可设置
`GQAI_RESOLVE_LUT_DIR` 为 Resolve 实际扫描且当前用户有权限写入的 LUT 根目录。
预检不安装 LUT、不创建工程、不保存已有工程，也不启动渲染。

## Studio

打开 `gqai-studio`，点击执行预览区的 **达芬奇调色…**：

1. 选择工作区内的视频，默认使用最近生成的成片。
2. 指定新的 MP4 / MOV 输出文件。
3. 选择 LUT 或 DRX 来源，并选择对应文件。
4. 点击 **连接并预检**；连接成功后可选择或填写 Resolve 渲染预设。
5. 点击 **开始调色并导出**。成功后主窗口的“打开成片”指向调色结果。

LUT 与 DRX 二选一，避免覆盖 DRX 的第一个节点。组合调色应先在 Resolve 中完成节点设计，
再保存成 DRX。项目不分发商业 LUT，也不自动推断相机 Log / HDR 的输入转换；
调色文件须与输入视频的色彩空间匹配。DRX 引用的外部 LUT / 插件须在 Resolve 中可用。

## 命令行

安装项目后可使用 `gqai-color`，也可以直接运行模块：

```powershell
$env:GQAI_WORKSPACE_ROOT='D:\GQAI-Workspace'
gqai-color base.mp4 graded.mp4 --lut looks\portrait.cube --preflight
gqai-color base.mp4 graded.mp4 --lut looks\portrait.cube
python -m gqai_core.davinci final.mp4 graded.mov --grade looks\portrait.drx --render-preset "My MOV Master"
```

留空渲染预设时选择本机可用的 H.264 编码器；需要 ProRes、不同码率或编码配置时，
在 Resolve 先保存对应渲染预设，再通过 `--render-preset` 指定。预设的容器必须与
输出扩展名一致。没有打开的 Resolve 工程时，先打开一个工程才能预检自定义渲染预设。
`--timeout-seconds` 默认 3600，范围为 1 至 86400。

## MCP 与报告

- `gqai_davinci_preflight(video, output, lut="", grade="", render_preset="", timeout_seconds=3600)`
- `gqai_davinci_grade(video, output, lut="", grade="", render_preset="", timeout_seconds=3600)`

能力查询的 `color_finishing` 返回脚本接口安装状态及路径；`installed` 只表示找到了接口，
连接是否可用由预检确认。达芬奇处理独立于 `gqai-execution-table-1.0`，不会改写视觉执行表。

正式处理先保存当前 Resolve 工程，再创建 `GQAI-Color-<job_id>` 工程。调色工程保留在
Resolve 项目库内供复查；完成后关闭调色工程，并尝试恢复原工程和原页面。恢复失败会在
报告的 `warnings` 中记录。Core 内的达芬奇任务串行执行，检测到当前工程正在渲染时拒绝启动。

每次处理写入工作区 `.gqai-core/jobs/<job_id>/execution-report.json`，可通过现有
`gqai_job_status` / `gqai_list_jobs` 查询。成功输出旁保存 `*.color-report.json`，
包含输入文件哈希、Resolve 版本、工程与渲染任务 ID、调色来源和输出媒体信息。
契约版本为 `gqai-color-preflight-1.0` 与 `gqai-color-report-1.0`。

只有 Resolve 报告完成、视频非空、尺寸与帧率匹配、时长误差不超过两帧、音轨存在性一致，
且输入哈希仍未变化时，才发布最终输出。输出文件或报告已存在时拒绝覆盖。
超时或失败时尝试停止本次调色工程的渲染，保留报告及暂存文件供诊断。
媒体结构验证不代表视觉调色验收；本机未连接 Resolve 时不能验证真实调色效果。
