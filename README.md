# MP4 一拖修复

Windows 10/11 x64 离线视频工具。将视频或文件夹拖入窗口，程序按实际内容识别视频。能无损封装的文件优先无损封装，需要转码时输出 H.264/AAC MP4。

## v1.4.1 更新

- 五个功能页都提供独立的“使用首帧”按钮，也可从视频手动选帧或选择 JPG、PNG、WebP 图片。
- 视频转音频仍默认使用系统默认封面，主动选择“使用首帧”后才会自动取帧。
- 五个功能页统一使用“系统默认封面”文案。选择此项后，由资源管理器或播放器决定缩略图或图标的显示方式。
- v1.4 改善窄窗口布局、任务状态和主题切换，并提供包含媒体组件的免安装目录版。

## 下载与源码

v1.4.1 源码位于 [work/mp4_app](work/mp4_app)，可按下文构建 Windows x64 便携版。旧版二进制见 [v1.3.0 发布页](https://github.com/jack-114514/mp4-drag-repair/releases/tag/v1.3.0)。

## v1.3.0 更新

- 合并两个 v1.2.20 构建，统一五个功能页：一键修复、降低分辨率、视频等分、视频拼接及视频转音频。
- 视频等分优先无损分段，按数据写入量更新进度；视频转音频直接复制源音轨，按原编码选择输出格式。
- 保留全局资源档位及手动调整，统一正式版本号。

## v1.2.20 更新

- 视频转音频直接复制原音轨的编码数据，保持原有音质、编码、声道及采样率。
- 根据源音频编码自动选择 M4A、FLAC、MP3、Opus、WAV 等格式，文件主名保持一致。
- 视频等分优先无损分段，并增加按文件写入量更新的进度。

## v1.2.19 更新

- 新增视频转音频，支持批量生成同名 MP3。默认保留源视频，也可在音频验证成功并保存后回收源视频。
- 五个功能页共用全局资源限制，默认不限，支持 80%、50%、30% 档位或手动分别调整 CPU、内存和 GPU 目标。每个文件开始处理时读取最新设置。
- 视频等分的包扫描及硬件编码器测试也采用资源限制。

## v1.2.17 更新

- 新增视频等分和快速拼接。规格相容的片段优先无损合并，规格不同时自动统一格式。
- 拼接支持拖入多段视频、顺序调整、悬停预览和长文件名横向滚动。片段路径失效时，可以重新添加到原位置或忽略。
- 四个功能页共用可拖动的分隔线，保留分栏比例。优化连续缩放和拖动时的界面响应。
- 修复提示随主窗口收起和恢复。主窗口最小化时，后台提示等到窗口恢复后显示。

## v1.2.10 更新

- “资源限制”可设置视频处理进程的 CPU 上限、按总物理内存换算的内存上限，以及 GPU 平均占用目标。保存后应用于新提交或重试的任务。

## v1.2.9 更新

- 降分辨率时，兼容的视频优先使用 NVIDIA 显卡完成解码、缩放和编码。无法使用显卡缩放时自动回退。
- 降分辨率窗口默认使用“速度优先”，可改选“均衡”或“画质优先”。

## v1.2.8 更新

- 批次结束后列出修复失败原因，支持按建议切换模式或选择其他目录重试。
- “降分辨率”只提供低于源视频的档位，仅另存比原文件小的 MP4。

## v1.2.7 更新

- 同名输出自动加全角括号编号。比如已有 `旅行.mp4` 时依次尝试 `旅行（1）.mp4`、`旅行（2）.mp4`，批量替换模式也适用。
- MPEG-TS 数据包被标记异常时，保留数据包重试。转码遇到重复或倒退的视频时间戳时，修正时间戳后重试。两种重试结果均需通过全片解码验证。

## 功能

- 批量智能筛选会跳过通过检查的 MP4，并可按原名替换需要修复的文件。
- 可选择 GPU 加速、完整检查或快速替换验证。完整检查逐帧解码，快速检查只抽查关键位置。
- 任务列表支持重试失败项，并显示当前文件和队列的预计剩余时间。
- 处理日志写入程序目录下的 `日志` 文件夹，点击“查看日志”在资源管理器中打开。

详细用法见 [使用说明](work/mp4_app/使用说明.txt)。

## 从源码构建

1. 准备 Windows x64 和带 Tcl/Tk 的 64 位 Python 3.11。将 [Gyan.dev FFmpeg 9.0.1 Essentials](https://github.com/GyanD/codexffmpeg/releases/tag/9.0.1) 的 `ffmpeg.exe`、`ffprobe.exe`，以及 [mpv Windows 构建](https://github.com/shinchiro/mpv-winbuild-cmake/releases/tag/20261210) 的 `libmpv-2.dll` 放入 `work/mp4_app/tools/`。
2. 在仓库根目录运行以下命令。

```powershell
python -m pip install pyinstaller==6.22.3 tkinterdnd2==0.6.4 ttkbootstrap==1.20.3 pillow==12.3.0 av==16.1.0 python-mpv==1.0.8 mutagen==1.47.0
python work/mp4_app/build_app.py --folder
python -m PyInstaller --noconfirm --distpath outputs --workpath work/pyinstaller-build work/mp4_app/mp4_normalizer.spec
```

生成的目录版位于 `outputs/MP4一拖修复_v1.4.1/`。双击目录里的 EXE 启动，分发时请保留整个文件夹。安装 [Inno Setup 6](https://jrsoftware.org/isdl.php) 后可用 `ISCC work/mp4_app/installer.iss` 构建安装包。

开发时可直接运行 `python work/mp4_app/mp4_normalizer.py`。使用 `python work/mp4_app/test_smart_batch.py` 和 `python work/mp4_app/test_video_audio.py` 验证批量修复和音频提取。测试使用合成视频。

## 许可证

本项目代码采用 [MIT](LICENSE)。媒体处理通过独立进程调用 FFmpeg 和 FFprobe。安装包所用构建的许可证、编译选项与依赖版本见 [第三方许可目录](work/mp4_app/licenses)。[FFmpeg 对应源码](https://github.com/FFmpeg/FFmpeg/tree/bf1b838f2a)。
