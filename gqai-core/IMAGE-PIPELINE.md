# 通用图像处理链

`IMAGE_PIPELINE@1` 将已绑定的素材、滤镜、真实双输入转场、Mask 和混合连接为一个按帧执行的图。相同图也可作为 `LAYER_COMPOSITION@1` 的 `type="pipeline"` 图层，和人物、字幕等一起合成。新的视觉方案优先组合节点，不需要为每个教程增加专用 effect ID。

## 契约

参数为 `{"nodes": [...], "output": "节点ID"}`。1–64 个节点按数组顺序执行；输入只能引用前面已有的 ID，禁止循环、未知引用、重复 ID 和未知字段。ID 使用字母开头的字母、数字、下划线或短横线，最多 64 字符。

| op | 字段 | 语义 |
|---|---|---|
| `source` | `source`, `source_mode`, `source_start_frame` | 从执行表 `assets` 读取素材。`base_video` 默认 `project`，其他素材默认 `effect`，帧偏移默认 0。 |
| `solid` | `color` | `[r,g,b,a]` 四个 0–1 数值。 |
| `filter` | `input`, `filter`, `options`, `keyframes` | 对上游图像应用已安装的 Pixi 滤镜。 |
| `transition` | `from`, `to`, `name`, `params`, `keyframes` | 两个上游图像之间的 gl-transitions 转场，可来自真实视频或处理结果。 |
| `blend` | `base`, `overlay`, `mode`, `opacity`, `keyframes` | 混合两幅图像。`mode` 默认 `normal`，`opacity` 默认 1。 |
| `mask` | `input`, `mask`, `channel`, `invert` | 用上游图像作遮罩；`channel=luma` 或 `alpha`，默认 luma，可反转。 |
| `pixel-reveal` | `input`, `progress`, `cell_size`, `glow`, `seed`, `keyframes` | 黑白画面经像素闪光恢复彩色。默认像素大小 8、辉光 1、种子 1。 |

每个节点都需 `id` 和 `op`。`project` 使用全片绝对帧，`effect` 使用当前效果局部帧，之后加上 `source_start_frame`；视频帧不足明确失败，不自动补最后一帧或裁短效果。静态 PNG 等图像只提取一帧并重复使用，可作为带 Alpha 的 Mask；所有素材仍须在工作区内且绑定真实 SHA-256。

`keyframes` 为参数名到关键帧数组的映射，例如：

```json
{"saturation": [{"frame": 0, "value": 0}, {"frame": 23, "value": 1, "ease": "smooth"}]}
```

帧号相对效果起点，首点必须为 0，后续严格递增；允许末点落在效果长度上以兼容已有合成契约，但半开区间最后一个实际帧是 `duration-1`。支持 `linear`、`smooth`、`ease_out_cubic`、`hold`，支持同形数值向量。最后一个点后保持最终值。`transition.progress` 和未设置静态进度的 `pixel-reveal.progress` 默认使用 `local_frame / max(1, duration-1)`；一帧效果默认进度为 0。

滤镜的关键帧名直接对应其属性，如 `saturation`、`red`、`size`；转场对应 `progress` 和该转场声明的参数。Blend 仅支持 `opacity`；像素恢复支持 `progress`、`cell_size`、`glow`。Options/params 仅接受有限数字、布尔、数组和安全键对象；颜色使用数值或数值数组，不接收字符串脚本、GLSL、URL 或纹理对象。转场 Shader 只能由程序从本地安装的 `gl-transitions` Catalog 绑定。

## 滤镜发现与边界

`gqai_capabilities` → `backends.hyperframes.image_pipeline` 返回节点、混合模式和当前实际安装的 `pixi-filters` 类名映射。名称去掉 `Filter` 后转 kebab-case，例如 `RGBSplitFilter` → `rgb-split`，`HslAdjustmentFilter` → `hsl-adjustment`。没有安装依赖时发现结果带 `filter_catalog_status=unavailable` 和 diagnostics，不导致服务无法启动；执行时仍会预检运行依赖。

当前明确排除 `color-map`、`simple-lightmap`（需要额外纹理绑定）和 `tilt-shift-axis`（内部轴实现）。这不是完整 Pixi API；列出类名表示来源存在，不表示任意属性组合都已验证。无效参数和运行时创建错误应直接报告失败。`pixelate.options.size` 可用数值或 `[宽,高]`；`emboss.options.strength` 用数值。原有 `PIXI_FILTER@1` 也使用这份安装版列表。

Blend 支持 `normal`/`source-over`、`add`、`multiply`、`screen`、`overlay`、`darken`、`lighten`、`color-dodge`、`color-burn`、`hard-light`、`soft-light`、`difference`、`exclusion`、`hue`、`saturation`、`color`、`luminosity`。

## 可执行例子

在 Core 目录运行以下示例。先按仓库安装步骤准备源码 `.venv`、Node、FFmpeg 和 HyperFrames 依赖。下面在源码运行目录创建一个新的测试目录，生成真实的测试视频、计算哈希并写出执行表。第一次运行时目录必须不存在；再次运行请换目录名。

```powershell
$ErrorActionPreference = 'Stop'
$env:GQAI_WORKSPACE_ROOT = (Join-Path (Get-Location).Path 'runtime')
$demo = Join-Path $env:GQAI_WORKSPACE_ROOT 'image-pipeline-demo'
if (Test-Path -LiteralPath $demo) { throw '请更换新的测试目录名' }
New-Item -ItemType Directory -Path $demo | Out-Null
ffmpeg -v error -n -f lavfi -i 'testsrc2=size=320x180:rate=12' -t 4 -c:v libx264 -pix_fmt yuv420p (Join-Path $demo 'base.mp4')
if ($LASTEXITCODE) { throw '基础视频生成失败' }
ffmpeg -v error -n -f lavfi -i 'smptebars=size=320x180:rate=12' -t 2 -c:v libx264 -pix_fmt yuv420p (Join-Path $demo 'second.mp4')
if ($LASTEXITCODE) { throw '第二素材生成失败' }

$reveal = @{
  nodes = @(
    @{id='original'; op='source'; source='base_video'},
    @{id='reveal'; op='pixel-reveal'; input='original'; cell_size=8; glow=1; seed=7}
  )
  output = 'reveal'
}
$transition = @{
  nodes = @(
    @{id='original'; op='source'; source='base_video'; source_mode='project'},
    @{id='second'; op='source'; source='second_video'; source_mode='effect'},
    @{id='fade'; op='transition'; from='original'; to='second'; name='fade'; params=@{}},
    @{id='grade'; op='filter'; input='fade'; filter='adjustment'; options=@{saturation=0.6};
      keyframes=@{saturation=@(@{frame=0; value=0.0}, @{frame=23; value=1.0; ease='smooth'})}}
  )
  output = 'grade'
}
$table = @{
  schema = 'gqai-execution-table-1.0'
  project = @{width=320; height=180; fps=12; duration_frames=48; frame_contract='zero-based half-open [start, end)'}
  assets = @{
    base_video = @{uri='image-pipeline-demo/base.mp4'; sha256=(Get-FileHash -LiteralPath (Join-Path $demo 'base.mp4') -Algorithm SHA256).Hash.ToLowerInvariant()}
    second_video = @{uri='image-pipeline-demo/second.mp4'; sha256=(Get-FileHash -LiteralPath (Join-Path $demo 'second.mp4') -Algorithm SHA256).Hash.ToLowerInvariant()}
  }
  effects = @(
    @{effect_id='IMAGE_PIPELINE@1'; range=@(0,24); params=$reveal},
    @{effect_id='LAYER_COMPOSITION@1'; range=@(24,48); params=@{
      background='#101827'; layers=@(
        @{id='processed'; type='pipeline'; pipeline=$transition; opacity=1},
        @{id='caption'; type='text'; text='Real source transition'; x=0.05; y=0.75; font_size=18; color='#FFFFFF'}
      )
    }}
  )
  subtitles = @()
  audio = @{sfx_events=@()}
}
$execution = Join-Path $demo 'execution.json'
$table | ConvertTo-Json -Depth 30 | Set-Content -LiteralPath $execution -Encoding utf8
$python = '.\.venv\Scripts\python.exe'
& $python -m gqai_core.cli $execution (Join-Path $demo 'base.mp4') (Join-Path $demo 'output.mp4') --backend hyperframes --preflight
if ($LASTEXITCODE) { throw '预检失败' }
& $python -m gqai_core.cli $execution (Join-Path $demo 'base.mp4') (Join-Path $demo 'output.mp4') --backend hyperframes
```

第 0–2 秒执行全屏像素恢复；第 2–4 秒在多层合成里将基础视频真实帧过渡至第二素材，并按关键帧恢复饱和度。若更改目录名，同步修改资产 URI。使用自己的视频时绑定它们的真实哈希并匹配项目时钟；此例的合成不负责 ASR、选镜或自动理解参考。

## 旧接口兼容

`PIXI_FILTER@1.params` 保留 `filter`、`filter_options`，新增：

- `source`、`source_mode`、`source_start_frame`：选择滤镜输入，默认为基础视频全片帧。
- `keyframes`：直接按 `filter_options` 对应属性名动画，例如 `keyframes.saturation`；不是 `keyframes.filter_options.saturation`。
- `mask_source`、`mask_source_mode`、`mask_source_start_frame`、`mask_channel`、`mask_invert`：可选遮罩素材。遮罩默认 effect 时钟与 luma 通道；遮罩外保留原输入。

`GL_TRANSITION@1.params` 保留 `name`、`from_color`、`to_color`，新增：

- `from_source` / `to_source`：选择真实素材；未设置的一侧继续使用对应 RGBA 纯色。
- `from_source_mode` / `to_source_mode` 和 `from_source_start_frame` / `to_source_start_frame`：分别控制两侧时钟与帧偏移。基础视频默认 project，其他素材默认 effect。
- `transition_params`：安装 Catalog 声明的参数，例如 `{"direction":[1,0]}`；参数名及 GLSL 类型必须匹配具体转场。
- `keyframes`：`progress` 以及转场参数的曲线，默认进度覆盖当前效果长度。

这两个兼容入口在编译时转换为同一种图像处理链。旧调用不需要改 effect ID。跨效果需要确定先后处理顺序时，将算子放进同一条 pipeline；分开的全屏效果不是隐式串接。

## 原有画面编程入口

`gqai-picture-program-1.0` 也能使用同一处理链，格式为：

```json
{
  "schema": "gqai-picture-program-1.0",
  "renderer": "image-pipeline-v1",
  "requires_subject": false,
  "assets": [],
  "data": {
    "duration_frames": 48,
    "pipeline": {
      "nodes": [
        {"id": "design", "op": "source", "source": "original"},
        {"id": "grade", "op": "filter", "input": "design", "filter": "adjustment", "options": {"saturation": 0.5}}
      ],
      "output": "grade"
    }
  }
}
```

这里的 `duration_frames` 必须与项目总帧数一致，`renderer` 与 `code` 互斥。`original` 是已有完整设计，`source`/`base_video` 是当前底片，`captions` 是最终词钟对应的透明字幕，`subject` 要求真实人物资源及 `requires_subject=true`。独立素材沿原流程绑定文件和哈希；内置当前帧输入不接受帧偏移，独立视频素材可偏移且不足时失败。输出替换整帧，需要保留设计或字幕时显式选用对应输入并混合。

GQAI 主应用的详细执行规划、真实帧预检、草稿预览及正式导出均识别此 renderer。原有 Canvas/host-scenes 程序无需转换。

## 验收范围

检查真实双视频在转场中间帧同时存在；Mask 外原图保留、Alpha 边缘正确；关键帧和倒退寻帧结果一致。结构校验、成功编码和非空输出均不能代替视觉验收。密集滤镜/多层处理会产生额外画布、纹理和源帧缓存，先用短片验证画质与耗时。
