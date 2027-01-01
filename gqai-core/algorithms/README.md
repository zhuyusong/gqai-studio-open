# GQAI 算法层

本目录属于 `gqai-core`，不是第三个顶层项目。人脸跟踪和对象 Matte 的算法实现、
资源契约及 CLI 均在这里；Core 仍只消费版本化的轨迹和 Mask 工件，不在渲染器中
直接运行 MediaPipe、RVM 或 GrabCut。

运行 `../install-local.ps1` 会使用 Python 3.12 创建本目录的 `.venv`，安装算法依赖，
并下载固定哈希的官方 RVM MobileNetV3 ONNX 模型。
Core 主环境可以继续使用较新的 Python。模型放在本地 `runtime/models/`，不进入 Git。
Core 从这里的 Python 运行算法模块，而不依赖旧顶层项目或全局 CLI。

算法命令保持原契约：

```powershell
$env:PYTHONPATH=(Resolve-Path .\src).Path
.\.venv\Scripts\python.exe -m aperture_vision.cli fetch-models .\runtime\models
.\.venv\Scripts\python.exe -m aperture_vision.cli track <video> <tracks.json> --models .\runtime\models
.\.venv\Scripts\python.exe -m gqai_matte.cli fetch-models .\runtime\models
.\.venv\Scripts\python.exe -m gqai_matte.cli capabilities
.\.venv\Scripts\python.exe -m gqai_matte.cli generate <video> <artifact-dir> --bbox X Y W H
```

`aperture-vision-tracks-1.0` 和 `aperture-matte-artifact-0.1` 的格式不变。
Matte 默认提供者为 `rvm-mobilenetv3-onnx`：Windows 使用 DirectML GPU，其他平台使用
ONNX Runtime CPU；也可通过 `GQAI_MATTE_PROVIDER=opencv-grabcut-csrt` 显式回退旧实现。
RVM 会逐帧复用循环状态，遇到多个分离人物时使用首帧框选择目标人物。
