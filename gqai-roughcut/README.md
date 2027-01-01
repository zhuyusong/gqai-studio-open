# GQAI Roughcut

在本地导入视频和文稿，检查自动剪点，导出 MP4、FCPXML 和主时间轴 JSON。素材库和批量混剪使用相同的本地素材索引。音频混音可在独立页面完成。

## 安装与启动

需要 Python 3.11+，以及 PATH 上的 FFmpeg 和 ffprobe。也可以分别通过 `GQAI_FFMPEG` 和 `GQAI_FFPROBE` 指定使用的程序。以下命令在本目录运行。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m gqai_roughcut serve
```

在 [本地剪辑工作台](http://127.0.0.1:8765) 导入视频，然后导入 SRT、Whisper JSON 或以下格式的 JSON。此入口使用已经带时间戳的文稿。

```json
{"segments": [{"start": 0.0, "end": 2.4, "text": "这是一句示例。"}]}
```

`start` 和 `end` 默认以秒计。工作台检测静音、相邻重复和疑似重说。可按句剪除或恢复、修改文字、调整自动剪点，并在导出前生成预览。导出文件保存在项目目录下的 `exports/`。原片容器或编码无法在当前浏览器播放时，可通过剪辑预览检查输出。

## 配音合成与音频混合

把已有配音和基础画面合成为视频和清单。

```powershell
.\.venv\Scripts\python.exe -m gqai_roughcut build .\speaker.mp4 .\work --voiceover .\voice.wav --duration-owner voice
```

混合自己提供的背景音乐时，启动音频工具，并在 [本地音频工具](http://127.0.0.1:8877) 导入视频和音轨。可设置音量、循环、淡入淡出和人声避让。

```powershell
.\.venv\Scripts\python.exe -m gqai_music
```

运行数据默认保存在 `runtime/`。可用 `GQAI_ROUGHCUT_RUNTIME` 指向既有项目目录，并用 `GQAI_MUSIC_RUNTIME` 单独设置音频工具的数据目录。
