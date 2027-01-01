# GQAI Core Studio

本地桌面测试器用于验证 `execution-table.json + base-video → MP4` 链路。

启动：

```powershell
.\start-studio.ps1
```

Windows 下也可以直接双击 `start-studio.cmd`。

或者安装项目后运行：

```powershell
gqai-studio
```

基本流程：

“DS 调度”可读取 `aperture-reference-analysis-1.0` 的文字图层，调用 DeepSeek 分配近似时序
和 MiMoType 动画，预检后自动加载新执行表。先选择基础视频、工作区和输出位置，再选择分析
JSON 与包含 `deepseek_api_key` 的配置文件（或设置 `DEEPSEEK_API_KEY`）。文字会发送到
DeepSeek，视频留在本地。输出位于工作区 `.gqai-schedules/<id>/`，含 proposal、执行表和报告。
粗剪软件 `runtime/downloads` 中的分析文件会自动使用同级 `runtime/config.json` 配置。
逐条时间和样式是推断，不代表参考精确还原；不支持的图层报错，不会静默跳过。
标准 `gqai-execution-table-1.0` 直接执行，效果和时间不会由模型改写。
`gqai-reference-voice-bundle-1.0` 可直接使用最终配音的帧级字幕时间和参考视频的文字样式，
不调用 DeepSeek。执行层校验基础视频 SHA-256、帧率、帧数、口播区间和样式引用；字幕文字
与时间不从参考事件推断。长句会在参考区域内缩排字号，并等比例缩放描边，避免裁切或糊字。
参考未提供动画时默认静态显示，不添加会让首帧发灰的淡入。
交接 JSON 的 `reference.styles[]` 提供 `id`、`bbox_norm`、`fill`、
`font_size_norm`（可带 `stroke` / `animation`）；`final.video` 提供最终基础视频
`sha256`、`fps`、`duration_frames`，`final.speech[]` 提供最终配音语句及帧区间，
`final.captions[]` 提供准确字幕 `text`、`range`、`speech_id`、
`reference_style_id`。帧区间统一使用 zero-based half-open `[start, end)`。
人工逐帧校正的混色标题可在 `reference.styles[]` 增加 `runs[]`（每段文字的填充色和描边），
在 `final.visual_layers[]` 给出最终配音对齐的画面范围、文字、`speech_id` 和样式 ID。
这类图层走独立的 `REFERENCE_TEXT@1`，不会被转成白色 MiMoType 字幕；
被图层覆盖的字幕可设置 `render:false`，保留最终配音交接数据而不重复叠字。
`review.status=partial-not-approved-for-full-render` 的交接包拒绝全片渲染；
独立五秒测试包使用 `5s-preview-only`，验收后再补齐其余时段。

CLI：`python -m gqai_core.scheduler <分析、交接包或执行表> <视频> <输出> --render`。
仅旧版参考分析调度需要 `--config <配置>` 或 `DEEPSEEK_API_KEY`。
可用 `--transcript <text-roughcut.json>` 加入口播时间轴；同一粗剪任务中的参考视频和分析文件
会自动发现该时间轴，并要求 DeepSeek 将每条文字落在对应的语音片段内。
用 `--proposal <proposal.json>` 可复用已经生成的调度结果，仍会重新验证全部时间、效果和素材。
省略 `--render` 只调度并预检。当基础视频与参考分析源视频的 SHA-256 一致时，
调度报告会标记原字幕重叠风险，`--render` 默认拒绝这类渲染。只做验证预览时可显式加
`--allow-captioned-reference`；正式成片应换用无字基础视频。Studio 会在生成前再次要求确认。

MCP：`gqai_schedule(source, video, output, render=false, backend="hyperframes")`，
使用环境变量中的 API Key；模型可由 `GQAI_DEEPSEEK_MODEL` 或配置 `deepseek_model` 指定。
验证性的带字参考片渲染同样需显式传入 `allow_captioned_reference=true`。
当前参考分析调度支持文字；固定执行表可调用 Core 已有效果和 Matte 资源管理器。

1. 选择工作区。执行表、基础视频和输出必须位于该目录内。
2. 选择已有执行表与视频；也可以只选视频，通过“生成测试 JSON”创建执行表。
3. 点击“先预检”，确认哈希、后端和运行时均可用。
4. 点击“开始生成”。完成后可直接打开成片或输出目录。

## Vision 人脸跟踪

点击“Vision 人脸跟踪…”可完成整条人脸效果链路：

1. 选择最终基础视频与内置 `algorithms/runtime/models` 模型目录；
2. 下载/校验固定版本模型，生成 `aperture-vision-tracks-1.0`；
3. 加载轨迹并显式选择 `face-*` 人物；
4. 选择锚点、颜色和相对大小；
5. 保存一个加入 `FACE_TRACKED_HEART@1` 的新执行表，再返回主窗口预检和渲染。

Studio 通过算法层的 `aperture-vision` 命令调用视觉层，不会把 MediaPipe 或检测逻辑
加载到 MCP 主进程。默认查找 `algorithms/.venv`；需要覆盖时可以设置
`GQAI_VISION_COMMAND` 为 `aperture-vision.exe` 的完整路径。轨迹 JSON 和基础视频必须
位于当前工作区，模型目录可以位于工作区外。

软件不会覆盖已有输出视频。需要重复测试时，请修改输出文件名或先自行移走旧文件。

## 达芬奇调色

执行预览区的“达芬奇调色…”可以使用最近的成片或工作区内其他视频，选择 `.cube` LUT
或 `.drx` 预设，连接并预检本机 Resolve，再创建独立工程导出 MP4 / MOV。
无需填写视觉执行表。完成后主窗口可直接打开调色结果。
Resolve 安装、Local 外部脚本配置、渲染预设和报告说明见 [达芬奇调色](DAVINCI.md)。

## 自动复现与质量门禁

通过“调度 / 载入”选择新版 `reference-voice-bundle.json` 后，“开始生成”会执行
`reproduction.reproduce`，不再直接渲染全片。普通固定执行表仍按原执行器工作。

程序自动选择效果密集的最多 5 秒片段，生成独立基础片和效果片，保留跨越裁切边界
图层的动画已播放时间。所有诊断输出写入新的 `*-verification-*` 文件夹。

选择收费校验前，界面明确提示将发送参考/成片局部逐帧对照拼图：16 组一张，
每请求最多 10 张，最多 8 请求，不自动重试。视觉模型逐项判断颜色、位置、文字、
动画；本地比较音频零延迟相关性。检查覆盖预览的每个可见参考文字图层帧。
这是模型评估，不是像素级等同保证。拒绝不完整响应、无证据检查和过期报告。

没有校验器、任何检查失败、参考视频证据不存在、存在未映射字幕或不支持效果时，
保留预览/错误报告，不生成全片。不会把“文件生成成功”显示成“效果验收成功”。
配音交接包仅包含本机参考视频证据路径和哈希；跨电脑使用时该参考视频须仍可访问。

命令行同一路径：`python -m gqai_core.reproduction BUNDLE VIDEO OUTPUT` 仅生成预览；
增加 `--verify-cloud --config CONFIG` 才允许收费校验并在通过后生成全片。
旧 `gqai-schedule --render` 对配音交接包只生成待校验预览，不能绕过质量门禁。

当前限制：改写后不能唯一匹配最终 ASR 的参考短语会报错；贴纸、火焰等未实现的
装饰不会自动换成普通文字。自动提取质量仍需真实参考片端到端验收，不以测试夹具
的渲染结果替代。
