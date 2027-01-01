# JSON 多层合成测试

`examples/three-effects-15s.json` 是实际程序输入，不包含 HTML、JavaScript 或手工渲染产物。
将至少 15 秒的人物视频放到 Core 目录的 `runtime/base.mp4`，并将画中画素材放到 `runtime/material.mp4`。配置抠像模型后，在 Core 目录运行以下命令。

```powershell
$env:GQAI_WORKSPACE_ROOT = (Get-Location).Path
.\.venv\Scripts\python.exe -m gqai_core.composition_cli examples/three-effects-15s.json runtime/my-composition
```

输出目录必须不存在。更换主素材时修改 `source.uri`；第二素材放在 `assets` 中，
相对路径都以请求 JSON 所在目录为基准。
程序读取原素材，按 `source.start_seconds` 和项目长度截取，统一尺寸与帧率，生成执行表，
调用现有 ExecutionService。资源层自动生成或复用 RVM Mask；HyperFrames 合成并编码视频。
程序最后核验输出帧数、尺寸、帧率、时长和音轨存在性。

## 两份 JSON

- `request.json`：原始请求，使用 `gqai-composition-request-1.0`。
- `execution.json`：程序生成的 `gqai-execution-table-1.0`，绑定规范化素材 SHA-256。

执行表继续使用现有 `gqai-execute` / MCP 执行接口。新增效果为 `LAYER_COMPOSITION@1`。
标准任务目录保留渲染计划、资源来源和渲染日志。

## 图层与关键帧

`params.layers` 按数组顺序从底向上绘制，支持 `video`、`person`、`text`、`rect`、`group`。
`group.children` 支持嵌套变换。视频层可读取 `base_video`，也可读取请求 `assets` 中声明、
经哈希绑定的第二素材。`source_mode=project` 使用全片绝对帧，`source_mode=effect` 从该效果的
局部第 0 帧播放；`source_start_frame` 可增加非负素材帧偏移。人物 Matte 目前仍绑定
`base_video`；不支持变速或分组离屏混合，未知素材引用明确拒绝。
分组透明度作用于各子层，重叠子层不是预合成后整体透明的语义。

- `x`、`y` 是相对于项目宽、高的平移；`origin` 是相对于完整项目画布的变换原点。
- `scale` 为等比缩放，`rotation` 为角度，`opacity` 为 0 到 1。
- `scale_x`、`scale_y` 为额外横纵缩放，默认1，与`scale`相乘；支持独立关键帧。
- `clip_rect=[x,y,width,height]` 是图层局部画布的归一化裁切框，应用图层变换后裁切；组的裁切框约束全部子层，不影响兄弟图层。
- `brightness` 和 `blur` 支持动画，文字字号、描边宽度和圆角使用输出像素。
- 每条 `keyframes.<属性>` 从局部帧 0 开始，帧号严格递增；不超过效果长度。
- 关键帧帧号相对于该效果起点。例如第三段的局部帧 30 对应全片第 330 帧。
- 目标关键帧的 `ease` 定义前一个点到该点的插值，可选 `linear`、`smooth`、`ease_out_cubic`、`hold`。
- 最后一个关键帧之后保持最终值。效果范围仍为全片零基半开区间 `[start,end)`。
- 包含人物层的效果必须提供 `target.type=first_frame_bbox` 和 `bbox_norm`；Mask 缓存按素材与目标绑定。
- `person.glow` 控制基于 Mask 外扩轮廓的色彩、宽度和模糊；跟随其父组统一变换。

示例：

```json
{
  "id": "moving-person",
  "type": "group",
  "keyframes": {
    "scale": [{"frame": 0, "value": 1}, {"frame": 120, "value": 0.48, "ease": "smooth"}],
    "x": [{"frame": 0, "value": 0}, {"frame": 120, "value": 0.025, "ease": "smooth"}],
    "y": [{"frame": 0, "value": 0}, {"frame": 120, "value": 0.49, "ease": "smooth"}]
  },
  "children": [{"id": "person", "type": "person", "glow": {"color": "#FFD447", "rim_width": 7, "blur": 24, "strength": 1}}]
}
```

## 三段样例

1. 0–5 秒：压暗原视频 → 移动大字 → 同帧 RVM 人物前景 → 标题说明。
2. 5–10 秒：切入另一段资料视频作全屏背景 → 原口播缩成带边框小窗；小窗先缩至右上，再移向下方。
3. 10–15 秒：深色背景 → 标题 → 带黄色辉光的人物组；人物在四秒内缩小并移动至左下。

第三段使用纯色背景，不执行背景修复。示例目标框覆盖全画面，适用于该单人口播素材；
多人视频需要指定目标并检查分割结果。本示例证明 JSON 驱动执行，不代表系统已自动理解参考视频或自动选择效果。

## 按帧执行与复核

浏览器组件监听现有 `hf-seek` / `waitUntil` 同步机制，以绝对帧号读取程序提取的 JPEG 与对应灰度 Mask。
同一帧的多个视频层共用源图像；人物层用 Alpha 合成，辉光由灰度膨胀减原 Mask 得到外轮廓。
关键帧使用无状态的按帧插值器，支持倒退及随机跳帧；这条新路径不依赖 GSAP 或浏览器实时时钟。
当前选择 Canvas 2D，避免引入新运行依赖。帧缓存会占用额外磁盘，浏览器只保留有限图像缓存。

交付目录包括 `test-video.mp4`、`verification.json`、`source-provenance.json` 和两个 JSON。
`verification.json` 的媒体结构验证不等同于视觉验收，需要检查人物边缘、遮挡关系、动画及音画同步。
