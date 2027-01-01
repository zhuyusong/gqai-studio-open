# gqai-core

光圈核心执行层，也是MCP层。它不做ASR，不理解口播，不识别参考视频。
常规执行链接收：

1. `gqai-execution-table-1.0` 项目执行表；
2. 已由 `gqai-roughcut` 处理好的基础视频；
3. 输出文件路径。

核心负责校验素材哈希、建立任务、路由执行器、运行渲染以及输出执行报告。

多图层与关键帧使用 `LAYER_COMPOSITION@1`，支持文字穿人、同素材动态画中画、人物辉光与分组移动。
可直接运行的 15 秒 JSON 与一条命令复现说明见 [多层合成](COMPOSITION.md)。

通用图像处理使用 `IMAGE_PIPELINE@1`，也可嵌入多层合成的 `pipeline` 图层；支持真实多素材转场、安装版 Pixi 滤镜、参数曲线、Mask、混合与像素恢复。旧 `PIXI_FILTER@1` / `GL_TRANSITION@1` 共用这条执行链。可执行示例、参数与支持边界见 [通用图像处理链](IMAGE-PIPELINE.md)。

达芬奇调色可在 Studio 的“达芬奇调色…”入口使用，也提供 `gqai-color` CLI 和
`gqai_davinci_preflight` / `gqai_davinci_grade` MCP 工具。通过本机 DaVinci Resolve
导入视频，应用 CUBE LUT 或 DRX 调色预设，再输出带媒体验证的 MP4 / MOV。
配置和操作见 [达芬奇调色](DAVINCI.md)。

`OBJECT_SELECTION_GLOW@1` 使用统一资源链：先检查 `aperture-matte-artifact-0.1`，
缺失时通过内置 `algorithms/` 目录的 `gqai-matte capabilities/generate` 请求逐帧 Mask，
然后由 HyperFrames 执行 `Mask 膨胀 → 外轮廓 → Gaussian Blur → 着色 → 合成`。
渲染器不导入具体分割模型，Matte 算法不实现 Glow。
默认 Matte 提供者使用本地 RVM MobileNetV3 ONNX 模型并复用视频时序状态；Windows
通过 DirectML 使用显卡。旧 GrabCut/CSRT 仍可用 `GQAI_MATTE_PROVIDER=opencv-grabcut-csrt`
显式启用，缓存身份包含提供者名称，不会误复用旧算法生成的 Mask。

要同时去掉背景，在 `OBJECT_SELECTION_GLOW@1` 参数中设置
`"background_mode": "transparent"`，并把输出路径写为 `.mov`（推荐，ProRes 4444）
或 `.webm`。普通 H.264 MP4 不支持 Alpha，执行层会在预检阶段拒绝把透明结果写成 `.mp4`。
`rim_strength` 和 `glow_strength` 都设为 `0` 时只保留 RVM 人物抠像；保留非零值则输出
“透明人物 + 发光轮廓”。

## 本地安装

```powershell
.\install-local.ps1
```

需要 Node.js 22+、npm、Python 3.11+、额外可用的 Python 3.12 和 FFmpeg/ffprobe。
安装脚本先用 `npm ci` 安装锁定的 HyperFrames 浏览器运行时，再安装 Python MCP
服务和 `algorithms/.venv` 中的 Vision、Matte 算法。已有 Core 主虚拟环境无需降级。
算法源码、依赖和模型位置见 [算法层说明](algorithms/README.md)。

## MCP启动

```powershell
$env:GQAI_WORKSPACE_ROOT='D:\GQAI-Workspace'
gqai-core
```

MCP工具：

- `gqai_capabilities`
- `gqai_validate_execution_table`
- `gqai_preflight`
- `gqai_execute`
- `gqai_job_status`
- `gqai_list_jobs`
- `gqai_hyperframes_catalog`
- `gqai_typography_sources`
- `gqai_reference_scenes`
- `gqai_davinci_preflight`
- `gqai_davinci_grade`

`gqai_preflight` 会校验执行表、工作区边界、素材 SHA-256、后端能力和运行时，
但不会创建任务或开始渲染。`gqai_execute` 接受可选的 `backend` 参数；默认值
`auto` 会优先选择 HyperFrames，也可显式传入 `hyperframes`、`hf`、
`blender` 或 `blender-compatibility`。只有 HyperFrames 不接受当前执行表或运行时不可用时，
自动路由才会回退到 Blender 兼容层。

`gqai_hyperframes_catalog` 可按关键词、`block/component` 类型和标签检索官方 Catalog。
执行表中的 `HYPERFRAMES_CATALOG@1` 会在任务目录内安装对应 block；需要手工粘贴源码的
component 当前会明确返回 `CAPABILITY_MISSING`，不会假装执行成功。
例如可用 `query="typography"`，或配合 `tag="captions"` 筛选文字类来源。
`gqai_typography_sources` 是给上游规划器使用的统一入口：返回 Catalog block 作为
优先来源，同时返回 MiMoType preset 作为基础动画补充，每条结果都携带可直接写入执行表的
`effect_id` 和 `params_template`。Catalog 暂时不可用时工具返回 `partial`，仍会交付本地
MiMoType 结果。

`gqai_reference_scenes` 提供三个固定 5 秒的参考画面 preset：

- `solid-lip-gloss`：新青年体风格、冰雪飘动、粉色白描边双行字幕、闪耀爱心；
- `autumn-milk-tea`：新青年体风格、羽化向右擦开、粉色白描边字幕、落叶；
- `diet-cutout`：新青年体风格、羽化向右擦开、白字黑描边、背景后拉与降色调、人物前景。

传入 preset、起始帧和 fps 后，MCP 会返回可直接插入执行表的
`GQAI_REFERENCE_SCENE@1` effect，范围严格等于 `5 × fps` 帧。这三个 preset 均采用
`no_added_audio`，不会添加叮铃、BGM 或扩音器。`diet-cutout` 可通过
`subject_asset_uri` 使用上游生成的透明人物视频；未提供时使用确定性的中心人物柔边遮罩。
三种 preset 都接受 `font_asset_uri`（`.ttf/.otf/.woff/.woff2`）以载入项目工作区内
已有授权的新青年体字体；未提供时依次尝试本机同名字体和系统中文字体回退，不随项目分发字体文件。

预期失败使用稳定错误码返回：

- `INVALID_EXECUTION_TABLE`
- `WORKSPACE_PATH_INVALID`
- `ASSET_HASH_MISMATCH`
- `CAPABILITY_MISSING`
- `RUNTIME_UNAVAILABLE`
- `OUTPUT_EXISTS`
- `RENDER_FAILED`
- `INVALID_JOB_ID`
- `INVALID_JOB_QUERY`
- `INVALID_CATALOG_QUERY`
- `JOB_NOT_FOUND`

执行任务先写入 `<工作区>/.gqai-core/jobs/<job_id>`，其中保存请求、渲染 IR、
渲染日志和状态报告。渲染成功并验证产物非空后才把暂存文件原子移动到最终输出，
同时生成 `*.execution-report.json`。任务目录是工作区级持久索引，MCP 客户端可用
`gqai_job_status` 按任务 ID 查询完整报告，或用 `gqai_list_jobs` 读取最近任务。

## CLI

```powershell
gqai-execute execution.json base.mp4 output.mp4 --preflight
gqai-execute execution.json base.mp4 output.mp4 --backend hyperframes
gqai-execute transparent-execution.json base.mp4 subject.mov --backend hyperframes
```

## HyperFrames 主执行器

HyperFrames 现在是第一代口播精剪主执行器，后接 FFmpeg 编码。首批六个集成及其
执行表 effect ID：

- HyperFrames Catalog：`HYPERFRAMES_CATALOG@1`
- gl-transitions：`GL_TRANSITION@1`
- PixiJS + pixi-filters：`PIXI_FILTER@1`
- tsParticles：`TSPARTICLES_OVERLAY@1`
- Anime.js：`ANIME_TEXT@1`
- Lottie-web：`LOTTIE_STICKER@1`
- Vision Runtime 轨迹：`FACE_TRACKED_HEART@1`

文字来源层另外接入 MiMoType：`MIMOTYPE_TEXT@1`。它固定到上游 revision
`8ee4346933cc701bb6f7920f1c69e1e2fe7852c2`，提供 `wave`、`bounce`、
`scramble`、`glitch`、`typewriter`、`slide-up`、`slide-left`、`rotate-in`、
`flip-in`、`fade-scale`、`shake`、`cascade` 十二种基础字符动画。执行参数支持
`text`、`animation`、`duration_ms`、`stagger_ms`、`font_size`、`color`、
`position_norm` 和 `loop`。

来源优先级是：先通过 HyperFrames Catalog 获取现成 Caption、Typography 和 Text Effects；
没有合适 block 时，再由 MiMoType 补基础字符动画。MiMoType CSS 随运行时本地分发，
不依赖 CDN。

版本被锁定在运行时 `package.json`/`package-lock.json` 中。渲染项目会复制依赖到任务目录，
运行官方 `hyperframes lint` 后再以 `--strict` 渲染。自定义运行时均响应 `hf-seek`，
Anime/Lottie 同时接入 HyperFrames 的帧适配器，因此任意帧寻址保持确定性；当前主后端固定
单 worker 渲染，先保证第一代执行器结果稳定。

现有 `keyword_pop`、`question_card`、`ability_list`、`keyword_stack`、
`illustration_overlay`、`crt`、`rounded_frame`、`local_hair_fx` 继续映射到新的网页执行层。
第一代 HyperFrames 后端暂不混合执行表中的 `sfx_events`；检测到这类任务时会显式拒绝，
`auto` 路由可继续尝试 Blender 兼容层，不会静默丢音效。
Remotion 已接入 `REMOTION_ANIMATION@1`，支持 `text-pop`、`slide-up`、`rotate-in` 和
`pulse-ring`。参数为 `preset`、`text`、`font_size`、`color`、`position_norm` 和 `strength`。
程序调用锁定的 Remotion 4.0.502 生成逐帧透明 PNG，再由 HyperFrames 按同一帧钟合成；
可与人物、文字、粒子和贴纸效果混用。默认 `hyperframes` / `auto` 和显式
`--backend remotion` 均可执行含该效果的表；后者要求至少一个 Remotion 效果。
安装脚本同时安装独立 Remotion Node 运行时，首跑自动下载其浏览器；也可通过
`GQAI_REMOTION_BROWSER` 指定已安装的兼容浏览器。输入是声明式预设，不接收 JSX 或脚本。
Pixi 滤镜现在使用基础视频的同帧图像作为输入；tsParticles 粒子以固定种子创建，按项目帧钟
计算漂移位置，因此倒退或随机寻帧不依赖浏览器运行了多久。

Canvas2D、独立 WebGL、FaceFX 仍处于待适配状态；显式选择时会返回
`CAPABILITY_MISSING`。FFmpeg 粗剪仍属于独立的 `gqai-roughcut`，本仓库不接管其职责。

`FACE_TRACKED_HEART@1` 消费内置算法层 Vision 生成的
`aperture-vision-tracks-1.0`，执行表必须显式提供 `tracks_asset_uri` 和 `track_id`。
HyperFrames 使用平滑关键点移动、bbox 缩放、头部 yaw/roll 旋转爱心；轨迹缺失时隐藏，
低置信度测量时按参数降低透明度。核心会校验轨迹对应基础视频的 SHA-256、尺寸、帧率、
帧数和契约策略，检测模块不会替执行层选择效果或人物。

商业口播还支持独立的 `gqai-commercial-composition-1.0` 固定设计计划，使用Core本地字形与逐帧合成CLI。字体、最终ASR绑定及Matte验证说明见 [COMMERCIAL.md](COMMERCIAL.md)。
