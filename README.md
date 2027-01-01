# GQAI Studio

GQAI Studio 提供本地剪辑工作台和视频执行层。

| 目录 | 功能 |
| --- | --- |
| [gqai-roughcut](gqai-roughcut/README.md) | 文稿粗剪、静音检测、素材库、批量混剪和音频混合 |
| [gqai-core](gqai-core/README.md) | 执行表校验、MCP、HyperFrames、Remotion、Blender 和达芬奇调色 |
| [gqai-core/algorithms](gqai-core/algorithms/README.md) | 本地人物抠像和视觉跟踪 |

## Windows 源码启动

准备 Python 3.12、Node.js 22+（含 npm）、Chrome，以及 PATH 上的 FFmpeg 和 ffprobe。在仓库根目录运行以下命令。

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\install-local.ps1 -SkipModels
.\start-gqai-studio.cmd --check
.\start-gqai-studio.cmd
```

浏览器打开 [本地剪辑工作台](http://127.0.0.1:8765)。安装时去掉 `-SkipModels` 可一并下载抠像模型。只使用粗剪或混剪时，可按 [剪辑模块说明](gqai-roughcut/README.md) 单独安装。

初次启动将运行数据写入 `gqai-roughcut/runtime/`。需要打开已有本地项目时，可在启动前把 `GQAI_ROUGHCUT_RUNTIME` 指向原运行目录。

字体许可和出处见 [字体目录](gqai-core/src/gqai_core/fonts)。执行器运行时集成的 MiMoType 说明见 [MiMoType 声明](gqai-core/src/gqai_core/backends/hyperframes/runtime/MIMOTYPE-NOTICE.md)。

项目源码采用 [MIT 许可证](LICENSE)。第三方组件及字体随附各自的许可或来源声明。
